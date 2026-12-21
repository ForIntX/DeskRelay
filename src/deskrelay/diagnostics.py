"""Local structured diagnostics. Never log exception text, argv or user-provided strings."""

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

log = logging.getLogger("deskrelay")
log.addHandler(logging.NullHandler())
log.propagate = False


def folder():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "DeskRelay/logs"


def configure(directory=None):
    directory = directory or folder()
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        directory / "deskrelay.log", maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    return handler


def failure(stage, error):
    # Only code locations and types, even for subprocess errors containing secrets.
    tb = error.__traceback__
    while tb and tb.tb_next:
        tb = tb.tb_next
    log.error(
        "%s error=%s code=%s location=%s:%s",
        stage,
        type(error).__name__,
        getattr(error, "winerror", None)
        or getattr(error, "errno", None)
        or getattr(error, "returncode", None),
        tb.tb_frame.f_code.co_name if tb else "-",
        tb.tb_lineno if tb else "-",
    )
    if error.__cause__ is not None and error.__cause__ is not error:
        cause = error.__cause__
        log.error("cause=%s winerror=%s", type(cause).__name__, getattr(cause, "winerror", None))


def start():
    if sys.platform != "win32":
        return
    configure()
    log.info(
        "startup frozen=%s bits=%d",
        bool(getattr(sys, "frozen", False)),
        64 if sys.maxsize > 2**32 else 32,
    )
    old_hook = sys.excepthook

    def report(kind, error, tb):
        failure("unhandled", error)
        if sys.stderr is not None:
            old_hook(kind, error, tb)

    sys.excepthook = report
    threading.excepthook = lambda args: failure("worker", args.exc_value)
