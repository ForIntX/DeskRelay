import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QDate, QLocale, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core import memory
from ..diagnostics import failure, log
from ..i18n import language, tr
from ..platforms.windows import Windows
from .memory import MemoryDialog
from .style import Sky
from .widgets import ComboBox, bind, button, card, label, row

_scan_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="workspace")


class SessionPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.db = window.db
        self.desktop = window.desktop
        self.live = []
        self.pending = None
        self.excluded = set(self.db.get("excluded", []))
        self.manual = self.db.get("manual", [])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(15)
        hero = Sky()
        hero.setFixedHeight(121)
        box = QVBoxLayout(hero)
        box.setContentsMargins(0, 12, 0, 12)
        self.date = label("", "accent")
        box.addWidget(self.date)
        self.memory = button("AI hafızası", self.open_memory)
        row(box, label("Kaldığım yer", "title"), None, self.memory)
        box.addWidget(label("Notların bu cihazda otomatik kaydedilir."))
        layout.addWidget(hero)
        notes = QHBoxLayout()
        notes.setSpacing(14)
        layout.addLayout(notes)
        self.fields = {}
        for key, title, hint in [
            ("done", "✓   Tamamladıklarım", "Son çalışmanda neler bitti?"),
            ("next", "→   Sıradaki adım", "Nereden devam edeceksin?"),
        ]:
            box = card(notes)
            box.addWidget(label(title, "success" if key == "done" else "accent"))
            field = QPlainTextEdit()
            bind(field, title, "accessibleName")
            bind(field, hint, "placeholderText")
            field.setPlainText(self.db.get(key, ""))
            field.setFixedHeight(72)
            field.textChanged.connect(lambda k=key, w=field: self.save_note(k, w))
            box.addWidget(field)
            self.fields[key] = field
        self.mode = ComboBox()
        self.mode.setSizeAdjustPolicy(ComboBox.AdjustToContents)
        self.archive = self.db.get("archive", [])
        self.fill_modes()
        if self.desktop.unavailable:
            self.mode.setCurrentIndex(self.mode.count() - 1)
        elif self.db.get("previous") and not self.db.get("pinned"):
            self.mode.setCurrentIndex(1)
        self.stamp = label("")
        self.add = button("Uygulama ekle", self.add_app)
        self.remove = button("Kaldır", self.remove_app)
        self.folder = button("Klasör ekle", self.add_folder)
        row(layout, self.mode, self.stamp, None, self.folder, self.add, self.remove)
        self.list = QListWidget()
        self.list.setIconSize(QSize(23, 23))
        self.list.itemChanged.connect(self.select)
        layout.addWidget(self.list, 1)
        self.tip = label("")
        self.tip.setWordWrap(True)
        layout.addWidget(self.tip)
        self.pin = button("", self.freeze)
        self.restore = button("Seçilenleri aç", self.open_selected, "primary")
        row(layout, self.pin, None, self.restore)
        self.mode.currentIndexChanged.connect(self.render)
        self.render()
        self.scan_future = None
        self.poll()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(10000)

    def fill_modes(self):
        selected = self.mode.currentData()
        self.mode.blockSignals(True)
        self.mode.clear()
        self.mode.addItem(tr("Bu oturum"), "current")
        if self.db.get("previous"):
            self.mode.addItem(tr("Önceki oturum"), "previous")
        if self.db.get("recovered"):
            self.mode.addItem(tr("Kurtarılan oturum"), "recovered")
        for index, snap in enumerate(self.archive):
            self.mode.addItem(
                tr("{count} oturum önce · {date}", count=index + 2, date=snap["time"]), index
            )
        self.mode.addItem(tr("Kendi listem"), "manual")
        if selected is not None:
            self.mode.setCurrentIndex(self.mode.findData(selected))
        self.mode.blockSignals(False)

    def open_memory(self):
        dialog = MemoryDialog(self)
        dialog.exec()
        dialog.deleteLater()
        self.refresh_memory()

    def refresh_memory(self):
        try:
            rows = memory.records(self.db, limit=1)
            if rows:
                latest = rows[0]
                title = latest["name"] or Path(latest["project"]).name
                short = title if len(title) <= 22 else title[:21] + "…"
                self.memory.setText(tr("AI hafızası") + "  ·  " + short.replace("&", "&&"))
                self.memory.setToolTip(latest["saved"])
            else:
                self.memory.setText(tr("AI hafızası"))
                self.memory.setToolTip("")
        except (sqlite3.Error, ValueError, TypeError) as error:
            failure("load project context", error)
            self.memory.setText(tr("AI hafızası"))
            self.memory.setToolTip(tr("AI kayıtları okunamadı."))

    def update_date(self):
        self.refresh_memory()
        locale = QLocale("en_US" if language() == "en" else "tr_TR")
        self.date.setText(locale.toString(QDate.currentDate(), "d MMMM yyyy   /   dddd"))

    def save_note(self, key, field):
        try:
            self.db.save(**{key: field.toPlainText()})
        except Exception as error:
            failure("workspace note", error)
            self.window.status.setText(tr("Not kaydedilemedi · ") + str(error))

    def poll(self):
        self.update_date()
        if self.desktop.unavailable:
            return
        if isinstance(self.desktop, Windows):
            if self.scan_future is None:
                self.scan_future = _scan_pool.submit(self.desktop.scan)
                QTimer.singleShot(100, self, self.collect_scan)
            return
        self.collect_scan()

    def collect_scan(self):
        if self.scan_future and not self.scan_future.done():
            QTimer.singleShot(100, self, self.collect_scan)
            return
        task, self.scan_future = self.scan_future, None
        try:
            live = task.result() if task else self.desktop.scan()
            current = self.db.get("current")
            if (
                live
                and (self.pending == live or not current)
                and (not current or current["apps"] != live)
            ):
                self.db.capture(live)
            self.pending = live
            if self.live != live or self.snap != self.snapshot():
                self.live = live
                self.render()
        except Exception as error:
            failure("workspace", error)
            self.tip.setText(tr("Otomatik tarama yapılamadı · ") + str(error))

    def snapshot(self):
        if self.mode.currentData() == "manual":
            return {"apps": self.manual, "time": ""}
        if isinstance(self.mode.currentData(), int):
            return self.archive[self.mode.currentData()]
        return self.db.get(self.mode.currentData()) or {"apps": [], "time": ""}

    def render(self):
        self.snap = self.snapshot()
        manual = self.mode.currentData() == "manual"
        self.folder.setVisible(manual and isinstance(self.desktop, Windows))
        self.add.setVisible(manual)
        self.remove.setVisible(manual)
        self.pin.setVisible(self.mode.currentData() == "current" and not self.desktop.unavailable)
        self.pin.setText(
            tr("Otomatik takibe dön") if self.db.get("pinned") else tr("Bu oturumu sabitle")
        )
        self.stamp.setText(
            self.snap["time"] if not isinstance(self.mode.currentData(), int) else ""
        )
        self.list.blockSignals(True)
        self.list.clear()
        active = {a["id"] for a in self.live}
        for app in self.snap["apps"]:
            key = app["id"]
            folders = app.get("folders", [])
            name = app["name"]
            if folders:
                name += "   /   " + ", ".join(Path(f).name for f in folders)
            if key in active:
                name += tr("      •   Açık")
            item = QListWidgetItem(QIcon.fromTheme(app.get("icon", "")), name)
            item.setData(Qt.UserRole, key)
            item.setToolTip("\n".join([key, *folders]))
            item.setCheckState(Qt.Unchecked if key in self.excluded else Qt.Checked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.tip.setText(
            tr(self.desktop.unavailable)
            or (
                tr("Kaydedilen uygulamaları işaretle.")
                if self.list.count()
                else tr("Liste boş. Kendi listem bölümünden uygulama ekleyebilirsin.")
            )
        )
        self.count()

    def count(self):
        n = sum(a["id"] not in self.excluded for a in self.snap["apps"])
        self.restore.setText(f"{tr('Seçilenleri aç')}   ({n})")
        self.restore.setEnabled(n > 0)

    def select(self, item):
        key = item.data(Qt.UserRole)
        if item.checkState() == Qt.Checked:
            self.excluded.discard(key)
        else:
            self.excluded.add(key)
        self.db.save(excluded=sorted(self.excluded))
        self.count()

    def add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Klasör seç"))
        if not folder:
            return
        path = Path(folder)
        key = "folder:" + str(path)
        if not any(a["id"].casefold() == key.casefold() for a in self.manual):
            self.manual.append({"id": key, "name": path.name or str(path)})
            self.db.save(manual=self.manual)
            self.render()

    def add_app(self):
        directory, pattern = {"win32": ("", "*.exe"), "darwin": ("/Applications", "*.app")}.get(
            sys.platform, ("/usr/share/applications", "*.desktop")
        )
        file, _ = QFileDialog.getOpenFileName(self, tr("Uygulama seç"), directory, pattern)
        if file:
            try:
                entry = self.desktop.manual(Path(file))
                if entry["id"] not in {a["id"] for a in self.manual}:
                    self.manual.append(entry)
                    self.db.save(manual=self.manual)
                    self.render()
            except Exception as error:
                failure("manual app", error)
                self.tip.setText(str(error))

    def remove_app(self):
        i = self.list.currentRow()
        if i >= 0:
            self.manual.pop(i)
            self.db.save(manual=self.manual)
            self.render()

    def freeze(self):
        try:
            if self.db.get("pinned"):
                self.db.save(pinned=False)
            else:
                apps = self.desktop.scan()
                if not apps:
                    self.tip.setText(tr("Sabitlemek için açık bir uygulama bulunamadı."))
                    return
                self.db.capture(apps, True)
            self.mode.setCurrentIndex(0)
            self.render()
        except Exception as error:
            failure("workspace", error)
            self.tip.setText(str(error))

    def open_selected(self, apps=None):
        try:
            chosen = self.snap["apps"] if apps is None else apps
            n, failed = self.desktop.restore(chosen, self.excluded)
            if n and sys.platform == "win32":
                pending = [
                    a
                    for a in chosen
                    if a["id"] not in self.excluded
                    and a["name"] not in failed
                    and not a["id"].startswith("folder:")
                ]
                QTimer.singleShot(8000, self, lambda: self.verify_launch(pending))
            self.tip.setText(
                tr("Açılamadı · ")
                + ", ".join(
                    f"{a} ({self.desktop.restore_errors[a]})"
                    if isinstance(self.desktop, Windows)
                    else a
                    for a in failed
                )
                if failed
                else tr("Açılış istendi · {count}", count=n)
                if n and sys.platform == "win32"
                else tr("{count} uygulama açıldı.", count=n)
                if n
                else tr("Açılacak yeni uygulama yok.")
            )
        except Exception as error:
            failure("workspace", error)
            self.tip.setText(str(error))

    def verify_launch(self, apps):

        try:
            live = {a["id"].casefold() for a in self.desktop.scan()}
            missing = [a["name"] for a in apps if a["id"].casefold() not in live]
            log.info("restore checked=%d unverified=%d", len(apps), len(missing))
            if missing:
                self.tip.setText(tr("Açılış doğrulanamadı · ") + ", ".join(missing))
        except Exception as error:
            failure("restore verification", error)
            self.tip.setText(tr("Açılış doğrulanamadı · ") + str(error))
