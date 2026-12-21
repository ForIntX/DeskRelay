import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QLockFile, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from . import diagnostics
from .core.store import Store
from .i18n import set_language, tr
from .platforms import desktop
from .ui.window import Window


def main():
    app = QApplication(sys.argv)
    if sys.platform != "win32":
        return launch(app)
    try:
        diagnostics.start()
        return launch(app)
    except Exception as error:
        diagnostics.failure("startup", error)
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
    app.setStyle("Fusion")
    # Keep both the database and single-instance lock for existing installations.
    legacy_root = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    app.setApplicationName("DeskRelay")
    app.setApplicationDisplayName("DeskRelay")
    root = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
    if (legacy_root / "devam.sqlite3").is_file():
        root = legacy_root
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
        window = Window(
            db, backend, login=not smoke and fresh and "--login" in sys.argv and backend.enabled()
        )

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
        show_page(page)
        window.show()
        if smoke:
            if sys.platform == "win32":
                from .platforms.windows_media import check_runtime

                check_runtime()
                backend.scan()
                if sys.maxsize <= 2**32:
                    raise RuntimeError("Expected a 64-bit build")
            for index in (0, 1, 2, 3, 0):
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
