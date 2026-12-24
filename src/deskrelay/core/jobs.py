"""Codex, süreç ve komut izleyicileri ile ortak geri sayım."""

import heapq
import json
import math
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import psutil

from ..diagnostics import log
from ..i18n import tr
from .environment import external_env, external_program
from .process_labels import process_label

DELAY = 120
MAX_DELAY_MINUTES = 99
POSTPONE_SECONDS = 300
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
TURN_EVENTS = {b'"task_started"', b'"task_complete"', b'"turn_aborted"'}


def turn_event(line):
    if not any(event in line for event in TURN_EVENTS):
        return None
    try:
        record = json.loads(line)
    except (ValueError, UnicodeError):
        return None
    if not isinstance(record, dict) or record.get("type") != "event_msg":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return None
    event, turn = payload.get("type"), payload.get("turn_id")
    if event in ("task_started", "task_complete", "turn_aborted") and turn:
        if payload.get("root_turn_id") in (None, turn):
            return event, turn
    return None


def codex_snapshot(log):
    """Find the latest turn event and the start of any unfinished JSONL line."""
    size = end = log.seek(0, os.SEEK_END)
    complete_end = None
    carry = b""
    while end:
        start = max(0, end - 65536)
        log.seek(start)
        lines = (log.read(end - start) + carry).split(b"\n")
        if complete_end is None and len(lines) > 1:
            complete_end = size - len(lines.pop())
        carry = lines.pop(0) if start else b""
        if complete_end is not None:
            for line in reversed(lines):
                event = turn_event(line)
                if event:
                    return complete_end, event
        end = start
    return complete_end or 0, None


class CodexTurn:
    def __init__(self, path, selected_turn):
        self.path = path
        with path.open("rb") as log:
            info = os.fstat(log.fileno())
            self.file_id = info.st_dev, info.st_ino
            self.offset, event = codex_snapshot(log)
        if event is None or event[1] != selected_turn or event[0] == "turn_aborted":
            raise RuntimeError(tr("Seçilen Codex işi değişti. Listeden tekrar seç."))
        self.event = event

    def poll(self):
        with self.path.open("rb") as log:
            info = os.fstat(log.fileno())
            if (info.st_dev, info.st_ino) != self.file_id or info.st_size < self.offset:
                raise RuntimeError(tr("Codex oturum kaydı değişti."))
            log.seek(self.offset)
            for line in log:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                event = turn_event(line)
                if event is None:
                    continue
                kind, turn = event
                if kind == "task_started":
                    self.event = event
                elif turn == self.event[1]:
                    if kind == "turn_aborted":
                        raise RuntimeError(tr("İzlenen Codex işi durduruldu."))
                    self.event = event
        kind, turn = self.event
        return turn if kind == "task_complete" else None


def process_state(pid):
    try:
        p = psutil.Process(int(pid))
        if p.status() != psutil.STATUS_ZOMBIE:
            return p.create_time()
    except psutil.NoSuchProcess:
        return None
    except psutil.Error as error:
        raise RuntimeError(tr("İşlem durumu belirlenemedi.")) from error


def windows_tree(pid, started=None):
    if os.name == "nt":
        from ..platforms.windows_jobs import ProcessTree

        return ProcessTree(pid, started)
    return None


class ExistingProcess:
    def __init__(self, pid, start_time):
        self.tree = windows_tree(pid, start_time)
        self.finished = False
        if self.tree is None and process_state(pid) != start_time:
            raise RuntimeError(tr("Seçilen işlem kapanmış. Listeden tekrar seç."))
        self.pid = pid
        self.start_time = start_time

    def poll(self):
        if not self.finished:
            if self.tree is not None:
                self.finished = self.tree.poll()
            else:
                current = process_state(self.pid)
                if current is not None and current != self.start_time:
                    raise RuntimeError(tr("İşlem kimliği değişti. Eylem iptal edildi."))
                self.finished = current is None
        return self.start_time if self.finished else None


class JobCommand:
    def __init__(self, args, directory, *, run_key=None):
        env = external_env()
        self.delegated = bool(run_key)
        if run_key:
            env["DESKRELAY_RUN_KEY"] = run_key
        self.output = tempfile.TemporaryFile()
        try:
            with external_program():
                self.process = subprocess.Popen(
                    args,
                    cwd=Path(directory).expanduser(),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL if self.delegated else self.output,
                    stderr=subprocess.STDOUT,
                    start_new_session=os.name != "nt",
                    env=env,
                )
        except (OSError, ValueError):
            self.output.close()
            raise
        threading.Thread(target=self.process.wait, daemon=True).start()
        try:
            self.tree = windows_tree(self.process.pid)
        except Exception:
            self.output.close()
            raise

    def poll(self):
        status = self.process.poll()
        if not status and self.tree is not None and not self.tree.poll():
            return None
        if status is None:
            return None
        if status:
            size = self.output.seek(0, os.SEEK_END)
            self.output.seek(max(0, size - 1500))
            detail = self.output.read().decode(errors="replace").strip()
            raise RuntimeError(
                tr("Komut başarısız oldu (çıkış kodu {status}).", status=status) + "\n" + detail
            )
        return status


class CompletionTimer:
    def __init__(self, jobs, now=time.monotonic, delay=DELAY):
        self.jobs = jobs
        self.now = now
        self.delay = delay
        self.completed = None
        self.deadline = None
        self.progress = ()
        self.span = delay

    def remaining(self):
        completed = tuple(job.poll() for job in self.jobs)
        if completed != self.progress:
            log.info(
                "monitor completed=%d total=%d",
                sum(item is not None for item in completed),
                len(completed),
            )
        self.progress = completed
        if None in completed:
            self.completed = self.deadline = None
            return None
        now = self.now()
        if completed != self.completed:
            self.completed = completed
            log.info("countdown started delay=%d", self.delay)
            self.deadline = now + self.delay
            self.span = self.delay
        return max(0, math.ceil(self.deadline - now))

    def postpone(self):
        if self.deadline is not None:
            now = self.now()
            self.deadline = max(self.deadline, now) + POSTPONE_SECONDS
            log.info("countdown snoozed seconds=%d", POSTPONE_SECONDS)
            self.span = math.ceil(self.deadline - now)


@dataclass(frozen=True)
class JobSelection:
    source: str
    key: tuple
    title: str
    arguments: tuple


def log_files():
    for path in (CODEX_HOME / "sessions").glob("*/*/*/rollout-*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue
        yield stat.st_mtime_ns, path, stat.st_size, stat.st_dev, stat.st_ino


@lru_cache(maxsize=64)
def log_summary(path, modified_ns, size, device, inode):
    # Cache only discovery metadata. CodexTurn independently verifies the live file.
    with path.open("rb") as log:
        meta = json.loads(log.readline())
        _, event = codex_snapshot(log)
    return meta.get("payload", {}).get("cwd") or path.stem, event


def read_codex_entries():
    entries = []
    home_prefix = f"{Path.home()}/"
    for modified, path, size, device, inode in heapq.nlargest(30, log_files()):
        try:
            project, event = log_summary(path, modified, size, device, inode)
        except (OSError, ValueError, AttributeError):
            continue
        if event is None:
            continue
        if project.startswith(home_prefix):
            project = "~/" + project[len(home_prefix) :]
        updated = datetime.fromtimestamp(modified / 1_000_000_000).strftime("%d.%m %H:%M")
        entries.append((path, project, updated, event))
    return entries


def read_process_entries():
    user = psutil.Process().username()
    now = time.time()
    rows = []
    for p in psutil.process_iter(["pid", "name", "create_time", "username"]):
        info = p.info
        if (
            p.pid != os.getpid()
            and info["name"]
            and info["create_time"]
            and info["username"] == user
        ):
            label = process_label(p, info["name"], now - info["create_time"])
            rows.append((p.pid, info["name"], info["create_time"], label))
    return sorted(rows, key=lambda x: (not x[3], -x[2]))
