import sys

from PySide6.QtCore import QLibraryInfo, Qt, QTimer, QTranslator, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import diagnostics
from ..build_info import BUILD_ID
from ..i18n import job_title, language, set_language, tr
from .autonomy import AutonomyPage
from .monitor import Monitor
from .preferences import Guide, Switch, TestNotice
from .session import SessionPage
from .style import STYLE, logo
from .widgets import ComboBox, bind, button, card, label, retranslate, row


class Window(QMainWindow):
    def __init__(self, db, desktop, login=False):
        super().__init__()
        self.db = db
        set_language(db.get("language"))
        self.desktop = desktop
        self.qt_translator = QTranslator(self)
        self.translate_qt()
        self.setWindowTitle("DeskRelay")
        self.setWindowIcon(logo())
        self.resize(1100, 740)
        self.setMinimumSize(920, 650)
        self.setStyleSheet(STYLE)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(225)
        layout.addWidget(rail)
        side = QVBoxLayout(rail)
        side.setContentsMargins(16, 26, 16, 18)
        mark = label("")
        mark.setPixmap(self.windowIcon().pixmap(40, 40))
        row(side, mark, label("DeskRelay", "brand"), None)
        side.addSpacing(26)
        self.status = label("İzleme kapalı", "accent")
        self.status.setWordWrap(True)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.stack.setContentsMargins(24, 22, 30, 25)
        self.home = SessionPage(self)
        self.options = {}
        self.notice = TestNotice(self)
        self.monitor = Monitor(self)
        self.history = QTreeWidget()
        self.history_page_widget = self.history_page()
        self.settings_page_widget = self.settings()
        self.autonomy = AutonomyPage(self)
        self.nav = []
        for index, (title, page) in enumerate(
            [
                ("⌂    Kaldığım yer", self.home),
                ("◷    İş bitince kapat", self.monitor),
                ("☷    Geçmiş", self.history_page_widget),
                ("⚙    Ayarlar", self.settings_page_widget),
                ("⚡    Otonomi", self.autonomy),
            ]
        ):
            b = button(title, lambda i=index: self.goto(i), "nav")
            b.setCheckable(True)
            side.addWidget(b)
            self.nav.append(b)
            self.stack.addWidget(page)
        self.guide = Guide(self)
        side.addWidget(self.guide)
        side.addStretch()
        side.addWidget(self.status)
        side.addSpacing(9)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.menu = QMenu(self)
        self.tray_status = self.menu.addAction(tr("İzleme kapalı"))
        self.tray_status.setEnabled(False)
        self.menu.addSeparator()
        bind(self.menu.addAction("", lambda: self.open_page(0)), "Kaldığım yer")
        bind(self.menu.addAction("", lambda: self.open_page(1)), "İş bitince kapat")
        self.tray_later = bind(self.menu.addAction("", self.monitor.postpone), "5 dk ertele")
        self.tray_stop = bind(self.menu.addAction("", self.monitor.cancel), "İzlemeyi iptal et")
        self.menu.addSeparator()
        bind(self.menu.addAction("", self.quit_app), "Çık")
        self.update_tray()
        if self.tray.isSystemTrayAvailable():
            self.tray.messageClicked.connect(lambda: self.open_page(1))
            self.tray.setContextMenu(self.menu)
            self.tray.activated.connect(
                lambda reason: self.reveal() if reason == QSystemTrayIcon.Trigger else None
            )
            self.tray.show()
            side.addWidget(button("Tepsiye al", self.hide))
        side.addWidget(label("2.0   /   Beta 2"))
        self.build_caption = label("Paket")
        self.build_code = label(BUILD_ID, "accent")
        self.build_code.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row(side, self.build_caption, self.build_code, None)
        self.goto(0)
        if login and db.get("restore", False):
            snap = db.get("previous") or {}
            apps = self.home.manual if desktop.unavailable else snap.get("apps", [])
            QTimer.singleShot(2000, lambda: self.home.open_selected(apps))

    def open_page(self, index):
        self.goto(index)
        self.reveal()

    def update_tray(self):
        timer = self.monitor.timer
        text = self.status.text()
        if self.tray_status.text() != text:
            self.tray_status.setText(text)
        self.tray.setToolTip("DeskRelay · " + text)
        self.tray_later.setEnabled(bool(timer and timer.deadline is not None))
        self.tray_stop.setEnabled(timer is not None)

    def reveal(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def goto(self, i):
        self.stack.setCurrentIndex(i)
        self.guide.visit(i)
        for j, b in enumerate(self.nav):
            b.setChecked(i == j)
        if i == 0:
            self.home.refresh_memory()
        if i == 4:
            self.autonomy.refresh()
        if i == 2:
            self.history.clear()
            for date, name, result in self.db.history():
                name = " + ".join(job_title(part) for part in name.split(" + "))
                item = QTreeWidgetItem(self.history, [name, date, tr(result)])
                for col in range(3):
                    item.setToolTip(col, item.text(col))
                if result in ("İşlem başarısız", "İzleme kesintiye uğradı"):
                    item.setForeground(2, QColor("#ffb49b"))
                elif result in ("İş tamamlandı", "Deneme tamamlandı"):
                    item.setForeground(2, QColor("#76e2bf"))
            self.history_empty.setVisible(not self.history.topLevelItemCount())
            self.history.setVisible(bool(self.history.topLevelItemCount()))

    def translate_history(self):
        self.history.setHeaderLabels([tr(name) for name in ("İş", "Tarih", "Sonuç")])

    def history_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(label("Geçmiş", "title"))
        layout.addWidget(label("Son 50 izleme sonucu ve sistem isteği"))
        self.history.setRootIsDecorated(False)
        self.translate_history()
        self.history.header().setStretchLastSection(False)
        self.history.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.history.setColumnWidth(1, 167)
        self.history.setColumnWidth(2, 236)
        self.history_empty = label("Henüz izleme kaydı yok. İlk sonucu burada göreceksin.")
        layout.addWidget(self.history_empty, 1)
        layout.addWidget(self.history, 1)
        return page

    def settings(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.replay = button("Tanıtımı tekrar izle", lambda: self.guide.start())
        row(layout, label("Ayarlar", "title"), None, self.replay)
        self.welcome = label(
            "DeskRelay’e hoş geldin. Çalışma alanını geri yükle ve işlerin bittiğinde ne olacağını seç.",
            "section",
        )
        self.welcome.setWordWrap(True)
        self.welcome.hide()
        layout.addWidget(self.welcome)
        languages = card(layout)
        self.language = ComboBox()
        bind(self.language, "Dil", "accessibleName")
        self.language.addItem("Türkçe", "tr")
        self.language.addItem("English", "en")
        self.language.setCurrentIndex(self.language.findData(language()))
        self.language.currentIndexChanged.connect(self.change_language)
        row(languages, label("Dil", "section"), None, self.language)
        box = card(layout)
        box.setSpacing(2)
        box.addWidget(label("Başlangıç ve pencere davranışı", "accent"))
        for key, title, default in [
            ("auto", "Oturum açıldığında DeskRelay’i başlat", self.desktop.enabled()),
            ("restore", "Otomatik başlangıçta seçili uygulamaları geri yükle", False),
            ("diagnostics", "Ayrıntılı tanılama günlükleri", False),
            ("tray", "Pencereyi kapatınca sistem tepsisinde çalış", True),
            ("test_mode", "Deneme moduyla başlat", True),
            ("test_notice", "Deneme modunda her başlangıçta uyar", True),
        ]:
            if key == "test_mode":
                box = card(layout)
                box.setSpacing(2)
                box.addWidget(label("Deneme modu", "accent"))
                note = label(
                    "Komutlar her zaman çalışır. Deneme modu kapalıyken onayladığın güç eylemi uygulanır."
                )
                note.setWordWrap(True)
                box.addWidget(note)
            check = self.options[key] = Switch(title)
            check.setChecked(default if key == "auto" else self.db.get(key, default))
            if key == "auto" and isinstance(getattr(self.desktop, "startup_error", None), str):
                check.setEnabled(False)
                check.setToolTip(self.desktop.startup_error)
            check.clicked.connect(lambda checked, k=key, w=check: self.option(w, k, checked))
            box.addWidget(check)
        # A temporary grant is never restored from the settings database.
        access = self.options["full_access"] = Switch("AI’a tam erişim · tek izleme")
        bind(access, "Yeniden başlat → Açılışta çalıştır → Komut bekle ile kullan.", "toolTip")
        access.toggled.connect(self.monitor.update_action)
        layout.addWidget(access)
        default_tip = self.desktop.unavailable or "Notlar, oturumlar ve geçmiş bu cihazda saklanır."
        tip = label(default_tip)
        access.toggled.connect(
            lambda enabled: bind(
                tip,
                "Yeniden başlat → Açılışta çalıştır → Komut bekle ile kullan."
                if enabled
                else default_tip,
            )
        )
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch()
        actions = row(layout, button("DeskRelay’den çık", self.quit_app), None)
        actions.addWidget(button("Günlük klasörünü aç", self.open_logs))
        return page

    def open_logs(self):
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(diagnostics.folder()))):
            diagnostics.log.error("open_logs failed")
            QMessageBox.warning(self, "DeskRelay", tr("Günlük klasörü açılamadı."))

    def translate_qt(self):
        app = QApplication.instance()
        app.removeTranslator(self.qt_translator)
        if language() == "tr" and self.qt_translator.load(
            "qtbase_tr", QLibraryInfo.path(QLibraryInfo.TranslationsPath)
        ):
            app.installTranslator(self.qt_translator)

    def change_language(self):
        code = self.language.currentData()
        if code == language():
            return
        try:
            self.db.save(language=code)
        except Exception as error:
            diagnostics.failure("language setting", error)
            self.language.setCurrentIndex(self.language.findData(language()))
            QMessageBox.warning(self, tr("Ayar kaydedilemedi"), str(error))
            return
        set_language(code)
        self.translate_qt()
        retranslate(self)
        self.home.fill_modes()
        self.home.update_date()
        self.home.render()
        self.monitor.translate()
        self.autonomy.translate()
        if self.notice.isVisible():
            self.notice.message.setText(self.monitor.summary.text())
        self.translate_history()
        if self.stack.currentIndex() == 2:
            self.goto(2)
        self.update_tray()

    def save_preference(self, key, value):
        try:
            self.db.save(**{key: value})
        except Exception as error:
            diagnostics.failure("settings", error)
            QMessageBox.warning(self, tr("Ayar kaydedilemedi"), str(error))
            return False
        return True

    def option(self, widget, key, value):
        try:
            if key == "auto":
                self.desktop.autostart(value)
            else:
                self.db.save(**{key: value})
                if key == "test_mode":
                    self.monitor.preview.setChecked(value)
                if key == "test_notice" and not value:
                    self.notice.close()
                if key == "diagnostics":
                    diagnostics.detailed(value)
        except Exception as error:
            diagnostics.failure("settings", error)
            widget.setChecked(not value)
            QMessageBox.warning(self, tr("Ayar kaydedilemedi"), str(error))

    def alert(self, message):
        if self.notice.isVisible() and self.notice.message.text() == message:
            return
        if self.tray.isVisible() and self.tray.supportsMessages():
            try:
                self.tray.showMessage("DeskRelay", message)
            except (RuntimeError, OSError) as error:
                diagnostics.failure("notification", error)
            else:
                diagnostics.log.info("notification submitted to Qt tray")
                return
        if not self.isVisible() or sys.platform == "win32":
            diagnostics.log.info("notification fallback=in_app")
            if not self.isVisible() or self.isMinimized():
                self.reveal()
            self.goto(1)
            if not self.monitor.timer and sys.platform == "win32":
                self.monitor.progress.setText(message)

    def quit_app(self):
        if self.monitor.timer:
            question = QMessageBox(
                QMessageBox.Question,
                "DeskRelay",
                tr("İzlemeyi iptal edip çıkmak istiyor musun?"),
                parent=self,
            )
            yes = question.addButton(tr("Evet"), QMessageBox.YesRole)
            no = question.addButton(tr("Hayır"), QMessageBox.NoRole)
            question.setDefaultButton(no)
            question.exec()
            if question.clickedButton() != yes:
                return
        self.monitor.cancel()
        self.tray.hide()
        QApplication.quit()

    def closeEvent(self, event):
        event.ignore()
        if self.tray.isVisible() and self.db.get("tray", True):
            self.hide()
        else:
            self.quit_app()
