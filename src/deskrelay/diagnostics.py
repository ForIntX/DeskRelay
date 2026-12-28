"""Local structured diagnostics. Never log exception text, argv or user-provided strings."""

import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .build_info import BUILD_ID, VERSION

log = logging.getLogger("deskrelay")
log.addHandler(logging.NullHandler())
log.propagate = False


def folder():
    if sys.platform == "darwin":
        return Path.home() / "Library/Logs/DeskRelay"
    if sys.platform != "win32":
        return Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "deskrelay/logs"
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
    tb = error.__traceback__
    while tb:
        log.debug("frame=%s:%d", tb.tb_frame.f_code.co_name, tb.tb_lineno)
        tb = tb.tb_next
    if error.__cause__ is not None and error.__cause__ is not error:
        cause = error.__cause__
        log.error("cause=%s winerror=%s", type(cause).__name__, getattr(cause, "winerror", None))


def start():
    configure()
    import psutil
    from PySide6 import __version__

    log.info(
        f"version={VERSION} platform=%s python=%s qt=%s psutil=%s build=%s",
        sys.platform,
        sys.version.split()[0],
        __version__,
        psutil.__version__,
        BUILD_ID,
    )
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


def detailed(enabled):
    log.setLevel(logging.DEBUG if enabled else logging.INFO)
    log.info("detailed diagnostics=%s", enabled)


def recent_summary(limit: int = 50) -> list[str]:
    """Return the last N redacted log lines without exposing full paths or tokens."""
    from .core.autonomy import redact_text

    path = folder() / "deskrelay.log"
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return [redact_text(line)[:300] for line in lines[-max(1, min(200, int(limit))):]]
    except OSError:
        return []
