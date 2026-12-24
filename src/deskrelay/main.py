import os
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil
from PySide6.QtCore import QCoreApplication, QLockFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from . import diagnostics
from .core import memory
from .core.store import Store
from .i18n import set_language, tr
from .platforms import desktop
from .services import restart
from .ui.window import Window


def main():
    # Keep submitted program arguments away from Qt and normal application flags.
    arg1 = sys.argv[1] if len(sys.argv) > 1 else ""
    request = arg1 in (*restart.FLAGS, *memory.FLAGS, "--mcp", "--autonomous-runner", "--autonomy")
    # CLI/MCP/headless runner use from a local agent may have no graphical display.
    app = QCoreApplication(sys.argv[:1]) if request else QApplication(sys.argv)
    try:
        diagnostics.start()
        return launch(app)
    except Exception as error:
        diagnostics.failure("startup", error)
        if request:
            return 2
        if "--smoke-test" in sys.argv:
            raise
        QMessageBox.critical(
            None,
            "DeskRelay",
            tr("DeskRelay başlatılamadı. Günlük klasörünü kontrol edin.")
            + "\n"
            + str(diagnostics.folder())
            + "\n"
            + type(error).__name__,
        )
        return 1


def launch(app):
    app.setApplicationName("Devam2")
    if isinstance(app, QApplication):
        app.setStyle("Fusion")
    # Keep both the database and single-instance lock for existing installations.
    legacy_root = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    app.setApplicationName("DeskRelay")
    if isinstance(app, QApplication):
        app.setApplicationDisplayName("DeskRelay")
    root = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    if (legacy_root / "devam.sqlite3").is_file():
        root = legacy_root
    arg1 = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg1 == "--mcp":
        from .services import mcp_server

        return mcp_server.serve_stdio(root)
    if arg1 == "--autonomous-runner":
        from .services import runner

        once = "--once" in sys.argv[2:]
        return runner.run_autonomous_runner(root, once=once)
    if arg1 in (*restart.FLAGS, *memory.FLAGS, "--autonomy"):
        db = Store(root)
        try:
            if arg1 == "--autonomy":
                from .services import autonomy_cli

                return autonomy_cli.cli(db, sys.argv[2:])
            if arg1 in memory.FLAGS:
                return memory.cli(db, sys.argv[1:])
            return 0 if restart.submit(db, sys.argv[1:]) else 2
        except (
            OSError,
            ValueError,
            PermissionError,
            RuntimeError,
            OverflowError,
            sqlite3.Error,
            psutil.Error,
        ) as error:
            diagnostics.failure("local request rejected", error)
            return 2
        finally:
            db.db.close()
    if "--smoke-test" in sys.argv:
        with TemporaryDirectory(prefix="deskrelay-test-") as temp:
            return run(app, Path(temp), smoke=True)
    return run(app, root)


def run(app, root, smoke=False):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = QLockFile(str(root / "instance.lock"))
    marker = root / "activate"
    page = "media" if "--media" in sys.argv else "monitor" if "--monitor" in sys.argv else "home"
    if not lock.tryLock(100):
        if lock.error() == QLockFile.LockFailedError:
            marker.write_text(page)
            return 0
        raise OSError(tr("Uygulama kilidi oluşturulamadı."))
    db = Store(root)
    try:
        set_language(db.get("language"))
        diagnostics.detailed(db.get("diagnostics", False))
        backend = desktop()
        diagnostics.log.info("platform=%s initialized", type(backend).__name__)
        session = backend.session()
        if sys.platform == "linux" and not smoke:
            old = (
                Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share")
                / "kaldigim-yer/oturum.json"
            )
            prefs = (
                Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
                / "is-bitince-kapat/settings.json"
            )
            try:
                boot = Path("/proc/sys/kernel/random/boot_id")
                legacy = (
                    boot.read_text().strip() + os.getenv("XDG_SESSION_ID", "")
                    if boot.is_file()
                    else None
                )
                db.migrate(old, prefs, legacy_session=legacy, session=session)
            except (ValueError, TypeError, OSError, AttributeError) as error:
                QMessageBox.warning(None, tr("Eski kayıtlar okunamadı"), str(error))
                db.save(migrated=True)
        interrupted = db.recover()
        fresh = db.begin(session)
        diagnostics.log.info("session fresh=%s interrupted=%s", fresh, bool(interrupted))
        login = not smoke and "--login" in sys.argv and backend.enabled()
        window = Window(db, backend, login=login and fresh)
        if not smoke and db.get("restart_once"):
            child = restart.resume(db, login, start_chain=window.monitor.resume_chain)
            if not window.monitor.timer:
                window.status.setText(tr(db.history()[0][2]))
            if child is not None:
                watch = QTimer(window)

                def check_command():
                    result = restart.outcome(db, child)
                    if result:
                        watch.stop()
                        if not window.monitor.timer:
                            window.status.setText(result)
                        if window.stack.currentIndex() == 2:
                            window.goto(2)
                        window.alert(result)

                watch.timeout.connect(check_command)
                watch.start(750)

        if not smoke and db.get("autonomy_enabled", False) and not db.get("autonomy_emergency_stop", False):
            from .services.lifecycle import ContinuationManager
            from .services.notifications import NotificationService

            auto_mgr = ContinuationManager(
                db, notifier=NotificationService(db, local_callback=lambda t, m: window.alert(m))
            )
            launched_runs = auto_mgr.process_post_boot(
                interactive_session=True,
                desktop_available=not bool(backend.unavailable),
                test_mode=bool(db.get("test_mode", True)),
            )
            for run, auto_child in launched_runs:
                if auto_child is not None:
                    watch_auto = QTimer(window)

                    def _check_auto(rid=run["id"], proc=auto_child, t=watch_auto):
                        done = auto_mgr.poll_run(rid, proc)
                        if done is not None:
                            t.stop()
                            if window.stack.currentIndex() == 4:
                                window.autonomy.refresh()

                    watch_auto.timeout.connect(_check_auto)
                    watch_auto.start(1000)

        if interrupted:
            window.status.setText(tr("Önceki izleme kesildi. Geçmişe bakabilirsin."))

        def show_page(target):
            window.goto(int(target in ("monitor", "media")))
            if target == "media":
                window.monitor.sources.tabs.setCurrentIndex(2)

        def activate():
            if marker.exists():
                target = marker.read_text()
                marker.unlink(missing_ok=True)
                show_page(target)
                window.reveal()

        wake = QTimer()
        wake.timeout.connect(activate)
        wake.start(600)
        show_page("monitor" if window.monitor.timer else page)
        if not smoke and "--login" not in sys.argv and page == "home":
            window.guide.offer()
        window.show()
        if smoke:
            if getattr(sys, "frozen", False) and not window.build_code.text().strip():
                return 1
            if sys.platform == "win32":
                from .platforms.windows_media import check_runtime

                check_runtime()
                backend.scan()
                if sys.maxsize <= 2**32:
                    raise RuntimeError("Expected a 64-bit build")
            for index in (0, 1, 2, 3, 4, 0):
                window.goto(index)
                app.processEvents()
                if not window.isVisible() or window.stack.currentIndex() != index:
                    return 1
            if window.language.currentData() != "en" or window.monitor.timer:
                return 1
            QTimer.singleShot(400, app.quit)
        result = app.exec()
        db.save(running=False)
        if smoke and result == 0:
            diagnostics.log.info("smoke passed frozen=%s", bool(getattr(sys, "frozen", False)))
        return result
    finally:
        db.db.close()
        lock.unlock()
