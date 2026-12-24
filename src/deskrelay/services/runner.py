"""Headless autonomous runner (`DeskRelay --autonomous-runner`).

Operates without Qt GUI or X11 display, acquires an exclusive runner lock,
respects Test Mode and Emergency Stop, recovers interrupted runs, and executes
eligible continuations and workflows.
"""

from __future__ import annotations

import os
import signal
import time
from pathlib import Path

from ..core.store import Store
from ..diagnostics import failure, log
from ..platforms.background import background_manager
from .lifecycle import ContinuationManager
from .notifications import NotificationService


class _RunnerLock:
    """Cross-platform non-blocking exclusive lock file."""

    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.handle = open(self.path, "a+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.handle.seek(0)
            self.handle.truncate()
            self.handle.write(str(os.getpid()))
            self.handle.flush()
            return True
        except OSError:
            self.handle.close()
            self.handle = None
            return False

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self.handle.close()
            self.handle = None


def run_autonomous_runner(
    root: Path,
    *,
    once: bool = False,
    poll_interval: float = 5.0,
    interactive_session: bool | None = None,
    desktop_available: bool | None = None,
) -> int:
    """Run the headless continuation & workflow loop until idle (`once=True`) or stopped."""
    lock = _RunnerLock(root / "runner.lock")
    if not lock.acquire():
        log.info("autonomous runner already active; exiting")
        return 0

    stop = False

    def _handle_stop(signum, frame):
        nonlocal stop
        stop = True

    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, _handle_stop)
            except (ValueError, OSError):
                pass

    store = Store(root)
    active_children: dict[int, object] = {}
    try:
        bg = background_manager()
        status = bg.status()
        is_interactive = status.user_logged_in if interactive_session is None else interactive_session
        has_desktop = status.desktop_available if desktop_available is None else desktop_available
        notifier = NotificationService(store)
        manager = ContinuationManager(store, notifier=notifier)

        from .workflows import WorkflowEngine

        engine = WorkflowEngine(store, manager, notifier=notifier)

        while not stop:
            test_mode = bool(store.get("test_mode", True))
            if store.get("autonomy_emergency_stop", False) or not store.get("autonomy_enabled", False):
                log.info("autonomous runner idle: disabled or emergency stop active")
                if once:
                    return 0
                time.sleep(max(1.0, poll_interval))
                continue

            if test_mode:
                log.info("autonomous runner skipped real execution (test_mode=True)")
                if once:
                    return 0
                time.sleep(max(1.0, poll_interval))
                continue

            # Poll active continuation subprocesses
            for run_id, child in list(active_children.items()):
                done = manager.poll_run(run_id, child)
                if done is not None:
                    active_children.pop(run_id, None)

            # Evaluate boot / waiting continuations
            launched = manager.process_post_boot(
                interactive_session=is_interactive,
                desktop_available=has_desktop,
                test_mode=test_mode,
            )
            for run, child in launched:
                if child is not None:
                    active_children[run["id"]] = child

            # Advance any active workflows
            try:
                engine.tick_active(
                    interactive_session=is_interactive,
                    desktop_available=has_desktop,
                    test_mode=test_mode,
                )
            except Exception as error:
                failure("workflow runner tick", error)

            if once and not active_children:
                return 0

            time.sleep(max(0.25, poll_interval))
        return 0
    finally:
        store.db.close()
        lock.release()
