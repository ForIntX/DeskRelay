"""Local, explicitly armed handoff. A CLI request alone never schedules a command."""

import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import psutil

from ..core import memory
from ..core.environment import external_env, external_program
from ..diagnostics import failure, log
from ..i18n import tr

FLAGS = ("--after-restart", "--request-after-restart", "--request-context-resume")
NAME = re.compile(r"[a-zA-Z0-9_-]{1,48}")
BOOT_WINDOW = 600
SHUTDOWN_WINDOW = 7 * 24 * 3600


def command(argv, directory):
    """Resolve once before review, never search PATH again at login."""
    if not directory or not isinstance(argv, list):
        raise ValueError("invalid command")
    cwd = Path(directory).expanduser().resolve(strict=True)
    if (
        not cwd.is_dir()
        or not argv
        or not argv[0]
        or not all(isinstance(arg, str) and (not arg or arg.isprintable()) for arg in argv)
    ):
        raise ValueError("invalid command")
    exe = Path(argv[0]).expanduser()
    if not exe.is_absolute():
        if os.path.dirname(argv[0]):
            exe = cwd / exe
        else:
            found = shutil.which(argv[0], path=external_env().get("PATH"))
            if not found:
                raise ValueError("missing executable")
            exe = Path(found).absolute()
    # Preserve a venv's python symlink. Batch files may implicitly invoke cmd.exe.
    if (
        not exe.is_file()
        or not os.access(exe, os.X_OK)
        or (os.name == "nt" and exe.suffix.lower() != ".exe")
    ):
        raise ValueError("invalid executable")
    result = {"argv": [str(exe), *argv[1:]], "cwd": str(cwd)}
    if len(json.dumps(result)) > 16384 or not all(
        value.isprintable() for value in (str(cwd), str(exe))
    ):
        raise ValueError("invalid command")
    return result


def validate(task):
    if task != command(task["argv"], task["cwd"]):
        raise ValueError("command changed")
    return task


def checkpoint_task(record):
    return {
        "argv": record["resume_argv"],
        "cwd": record["project"],
        "checkpoint": [record["id"], memory.fingerprint(record)],
    }


def validate_request(store, task):
    if "checkpoint" not in task:
        return validate(task)
    binding = task["checkpoint"]
    if not isinstance(binding, list) or len(binding) != 2 or type(binding[0]) is not int:
        raise ValueError("invalid checkpoint reference")
    record = memory.current_record(store, *binding)
    if not record or not record.get("resume_argv") or checkpoint_task(record) != task:
        raise RuntimeError(tr("AI kaydı değişti veya okunamadı. Bitiş eylemi iptal edildi."))
    validate({"argv": task["argv"], "cwd": task["cwd"]})
    return task


def _proof(key, task):
    # The single-use secret stays out of SQLite and command-line arguments.
    message = json.dumps(task, sort_keys=True).encode()
    return hmac.digest(key.encode(), message, "sha256").hex()


def submit(store, args):
    """Place one proposal in the current monitor's inbox, without changing its policy."""
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        inbox = store.get("restart_inbox")
        if not inbox or not store.get("monitoring") or inbox.get("proposal"):
            return False
        if psutil.Process(inbox["pid"]).create_time() != inbox["created"]:
            return False
        if args[0] == FLAGS[0]:
            if len(args) != 2 or args[1] not in store.get("restart_saved", {}):
                return False
            inbox["proposal"] = {"name": args[1]}
        elif args[0] in FLAGS[1:]:
            if args[0] == "--request-context-resume":
                latest = memory.records(store, Path.cwd(), limit=1)
                if (
                    not latest
                    or args[1:] != [str(latest[0]["id"])]
                    or not latest[0].get("resume_argv")
                ):
                    return False
                task = validate_request(store, checkpoint_task(latest[0]))
            else:
                task = command(args[1:], Path.cwd())
            inbox["proposal"] = {"task": task}
            key = os.getenv("DESKRELAY_RUN_KEY")
            if key:
                if any(key in arg for arg in [*task["argv"], task["cwd"]]):
                    return False
                inbox["proposal"]["proof"] = _proof(key, task)
        else:
            return False
        store.save(restart_inbox=inbox)
        return True


class Handoff:
    """Wait for a named task, a delegated request, or explicit user approval."""

    def __init__(self, store, *, full_access=False):
        self.store = store
        self.run_key = secrets.token_urlsafe(32) if full_access else None
        self.task = self.proposal = None
        process = psutil.Process()
        store.save(restart_inbox={"pid": process.pid, "created": process.create_time()})

    def poll(self):
        if not self.task and not self.proposal:
            inbox = self.store.get("restart_inbox")
            proposal = inbox.get("proposal")
            if proposal:
                self.store.save(restart_inbox=None)
                if "name" in proposal:
                    self.task = validate(self.store.get("restart_saved", {})[proposal["name"]])
                else:
                    task = validate_request(self.store, proposal["task"])
                    proof = proposal.get("proof", "")
                    if self.run_key and hmac.compare_digest(proof, _proof(self.run_key, task)):
                        self.task = task
                        log.info("one-time command accepted with run grant")
                    else:
                        self.proposal = task
                self.run_key = None
        if self.task and "checkpoint" in self.task:
            validate_request(self.store, self.task)
        return 0 if self.task else None


def boot_id():
    if sys.platform == "linux":
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return psutil.boot_time()


def schedule(store, desktop, task, *, shutdown=False):
    if not desktop.enabled():
        raise RuntimeError(tr("Önce Ayarlar’dan oturum açıldığında başlatmayı etkinleştir."))
    if shutdown and "checkpoint" not in task:
        raise ValueError("shutdown requires a reviewed checkpoint")
    if set(task) == {"chain"}:
        from .chain import Chain

        Chain.from_continuation(task["chain"])
    else:
        validate_request(store, task)
    pending = {"task": task, "boot": boot_id(), "requested": time.time()}
    if shutdown:
        pending["shutdown"] = True
    store.save(restart_once=pending)
    log.info("one-time command scheduled")


def resume(store, login, *, start_chain=None):
    """Consume durably before starting. A crash or failed launch cannot replay it."""
    try:
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            pending = store.get("restart_once")
            if not pending:
                return None
            store.db.execute("DELETE FROM state WHERE key='restart_once'")
        boot = boot_id()
        old = pending["boot"]
        same = old == boot or (isinstance(boot, (float, int)) and abs(boot - old) < 2)
        elapsed = psutil.boot_time() - pending["requested"]
        shutdown = pending.get("shutdown") is True
        if shutdown and "checkpoint" not in pending["task"]:
            raise ValueError("missing shutdown checkpoint")
        window = SHUTDOWN_WINDOW if shutdown else BOOT_WINDOW
        if not login or same or not -1 <= elapsed <= window:
            log.warning("one-time command expired or boot unverified")
            store.record("DeskRelay", "Açılış komutu atlandı", finish_monitor=False)
            return None
        if set(pending["task"]) == {"chain"}:
            from .chain import Chain

            plan = Chain.from_continuation(pending["task"]["chain"])
            if start_chain is None:
                raise ValueError("missing chain handler")
            start_chain(plan)
            return None
        task = validate_request(store, pending["task"])
        env = external_env()
        if "checkpoint" in task:
            env["DESKRELAY_CONTEXT_ID"] = str(task["checkpoint"][0])
            env["DESKRELAY_PROJECT"] = task["cwd"]
        with external_program():
            child = subprocess.Popen(
                task["argv"],
                cwd=task["cwd"],
                shell=False,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    except (
        ValueError,
        OSError,
        TypeError,
        KeyError,
        RuntimeError,
        OverflowError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as error:
        failure("one-time command", error)
        store.record("DeskRelay", "Açılış komutu başlatılamadı", finish_monitor=False)
        return None
    log.info("one-time command started")
    store.record("DeskRelay", "Açılış komutu başladı", finish_monitor=False)
    return child


def outcome(store, child):
    code = child.poll()
    if code is None:
        return None
    log.info("one-time command finished returncode=%s", code)
    result = "Açılış komutu tamamlandı" if code == 0 else "Açılış komutu başarısız"
    store.record("DeskRelay", result, finish_monitor=False)
    return tr(result)
