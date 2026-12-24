import sys
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHeaderView,
    QLineEdit,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..diagnostics import failure
from ..i18n import job_title, tr
from ..services.discovery import SOURCE_NAMES, discover
from .widgets import bind, label, row

_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="devam-scan")
HEADERS = {
    "all": ["İş", "Kaynak", "Ayrıntı", "Durum"],
    "process": ["İşlem", "PID", "Durum"],
    "media": ["Başlık", "Oynatıcı", "Durum"],
}


def search_text(value):
    # Turkish capital İ case-folds to an i followed by a combining dot.
    return value.casefold().replace("i\u0307", "i")


class Sources(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.tabs = QTabBar()
        self.tabs.setDrawBase(False)
        self.tab_names = [
            ("all", "Tüm işler"),
            ("process", "Çalışan işlemler"),
            ("media", "Medya"),
            ("command", "Komut"),
        ]
        for key, name in self.tab_names:
            self.tabs.setTabData(self.tabs.addTab(tr(name)), key)
        self.quicktime = bind(QCheckBox(), "Bu oturumda QuickTime Player’daki dosyaları izle")
        layout.addWidget(self.quicktime)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.table = QTreeWidget()
        self.updating = False
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.itemClicked.connect(self.selection_changed)
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setMinimumHeight(120)
        self.table.setColumnCount(3)
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        layout.addWidget(self.table, 1)
        self.compact = False
        self.summary = label("")
        self.summary.setWordWrap(True)
        self.live = label("", "success")
        row(layout, self.summary, None, self.live)
        self.rows = []
        self.future = None
        self.generation = 0
        self.clock = QTimer(self)
        self.clock.setInterval(2000)
        self.clock.timeout.connect(self.request)
        self.collect = QTimer(self)
        self.collect.setInterval(60)
        self.collect.timeout.connect(self.receive)
        self.search.textChanged.connect(self.filter_rows)
        self.tabs.currentChanged.connect(self.change)
        self.quicktime.toggled.connect(self.change)
        self.change()

    @property
    def kind(self):
        return self.tabs.tabData(self.tabs.currentIndex())

    @property
    def name(self):
        return self.tabs.tabText(self.tabs.currentIndex())

    def translate(self):
        for i, (_, name) in enumerate(self.tab_names):
            self.tabs.setTabText(i, tr(name))
        self.search.setPlaceholderText(
            tr("İş, tür, kaynak veya PID ara" if self.kind == "all" else "İşlem, tür veya PID ara")
        )
        if self.kind in HEADERS:
            self.table.setHeaderLabels([tr(c) for c in HEADERS[self.kind]])
            self.display(self.rows, force=True)
            self.schedule()

    def change(self):
        self.generation += 1
        self.quicktime.setVisible(sys.platform == "darwin" and self.kind == "media")
        self.search.clear()
        self.table.clear()
        self.rows = []
        self.auto_pick = self.kind == "media" and sys.platform in ("linux", "win32")
        self.suggested = None
        self.search.setVisible(self.kind in ("all", "process"))
        self.search.setPlaceholderText(
            tr("İş, tür, kaynak veya PID ara")
            if self.kind == "all"
            else tr("İşlem, tür veya PID ara")
        )
        self.table.setVisible(self.kind != "command")
        self.summary.setVisible(self.kind != "command")
        self.live.setVisible(self.kind != "command")
        if self.kind != "command":
            columns = HEADERS[self.kind]
            self.table.setColumnCount(len(columns))
            self.table.setHeaderLabels([tr(c) for c in columns])
            widths = (100, 140, 135) if self.kind == "all" else (145, 145)
            for index, width in enumerate(widths, 1):
                self.table.setColumnWidth(index, width)
            self.set_columns()
            self.summary.setText(tr("İşler aranıyor…"))
        self.schedule()

    def set_columns(self):
        self.table.setHeaderHidden(self.compact)
        for column in range(1, self.table.columnCount()):
            self.table.setColumnHidden(column, self.compact)
        self.table.setStyleSheet("QTreeWidget::item {height:52px;}" if self.compact else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 600
        if self.compact != compact:
            self.compact = compact
            self.set_columns()
            for index in range(len(self.rows)):
                self.format_item(index)

    @staticmethod
    def entry_name(entry):
        if not entry.key:
            return tr(entry.name)
        if entry.source == "process":
            return job_title(entry.name)
        if entry.source == "media" and entry.key[0] == "audio" and entry.name == "Tarayıcı sesi":
            return tr(entry.name)
        return entry.name

    def format_item(self, index):
        item = self.table.topLevelItem(index)
        title = self.entry_name(self.rows[index])
        if self.compact:
            title += "\n" + "  ·  ".join(item.text(i) for i in range(1, item.columnCount()))
        item.setText(0, title)

    def showEvent(self, event):
        super().showEvent(event)
        self.schedule()

    def hideEvent(self, event):
        self.clock.stop()
        super().hideEvent(event)

    def schedule(self):
        self.clock.stop()
        if self.kind == "media" and sys.platform == "darwin" and not self.quicktime.isChecked():
            self.live.clear()
            self.summary.setText(tr("Medya takibini açtığında macOS izin isteyebilir."))
            return
        if self.kind != "command" and self.isVisible():
            self.live.setText(tr("●  Otomatik · 2 sn"))
            self.clock.start()
            self.request()

    def request(self):
        if self.future is not None or not self.clock.isActive():
            return
        self.source_generation = self.generation
        self.future = _workers.submit(discover, self.kind, quicktime=self.quicktime.isChecked())
        self.collect.start()

    def receive(self):
        if not self.future or not self.future.done():
            return
        self.collect.stop()
        future, self.future = self.future, None
        if self.source_generation != self.generation:
            self.request()
            return
        if not self.clock.isActive():
            return
        try:
            self.display(future.result())
        except Exception as error:
            failure("source scan", error)
            self.table.clear()
            self.rows = []
            self.summary.setText(tr("Tarama başarısız · ") + str(error)[:65])

    def selection_changed(self, *args):
        if not self.updating:
            self.auto_pick = False
            self.suggested = None

    def media_selection(self, entries, selected):
        # Suggest only once. Refreshes must never transfer an existing choice
        # to a new video, even if its title or browser is the same.
        playing = [r for r in entries if r.status == "Oynatılıyor"]
        if self.suggested is not None:
            if len(playing) != 1 or playing[0].identity != self.suggested or not playing[0].args:
                selected.discard(self.suggested)
                self.suggested = None
        elif self.auto_pick and playing:
            self.auto_pick = False
            if len(playing) == 1 and playing[0].browser_media and playing[0].args:
                self.suggested = playing[0].identity
                selected.add(self.suggested)
        return selected

    def display(self, entries, force=False):
        if self.rows == entries and entries and not force:
            return
        if force or self.rows != entries:
            selected = {entry.identity for entry in self.selected()}
            if self.kind == "media":
                selected = self.media_selection(entries, selected)
            scroll = self.table.verticalScrollBar()
            position = scroll.value()
            self.updating = True
            self.table.setUpdatesEnabled(False)
            try:
                self.table.clear()
                self.rows = entries
                for entry in entries:
                    fields = [
                        self.entry_name(entry),
                        tr(entry.detail) if entry.source == "download" else entry.detail,
                        tr(entry.status),
                    ]
                    if self.kind == "all":
                        fields.insert(1, tr(SOURCE_NAMES[entry.source]))
                        if entry.source == "process" and entry.args is not None:
                            fields[2] = "PID " + entry.detail
                    item = QTreeWidgetItem(self.table, fields)
                    self.format_item(self.table.topLevelItemCount() - 1)
                    tip = (
                        tr(entry.tooltip)
                        if entry.source in ("download", "media")
                        else entry.tooltip
                    )
                    item.setToolTip(0, tip or self.entry_name(entry))
                    if entry.tooltip and entry.source == "media":
                        item.setToolTip(len(fields) - 1, tip)
                    if entry.args is None:
                        item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
                        for col in range(len(fields)):
                            item.setForeground(col, QColor("#98a0bd"))
                    else:
                        item.setForeground(len(fields) - 1, QColor("#76e2bf"))
                        if entry.identity in selected:
                            item.setSelected(True)
                scroll.setValue(position)
            finally:
                self.updating = False
                self.table.setUpdatesEnabled(True)
        self.filter_rows()

    def filter_rows(self):
        term = search_text(self.search.text()).strip()
        count = 0
        partial = 0
        media_info = 0
        for i, entry in enumerate(self.rows):
            hidden = term not in search_text(
                " ".join(
                    (
                        self.entry_name(entry),
                        entry.name,
                        tr(SOURCE_NAMES[entry.source]),
                        entry.detail,
                    )
                )
            )
            item = self.table.topLevelItem(i)
            if hidden:
                item.setSelected(False)
            item.setHidden(hidden)
            count += int(not hidden and entry.args is not None)
            media_info += int(
                not hidden and entry.source == "media" and entry.args is None and bool(entry.key)
            )
            partial += int(not hidden and entry.source == "download")
        text = (
            tr("{count} izlenebilir iş", count=count) if count else tr("İzlenebilir iş bulunamadı.")
        )
        if partial:
            text += " · " + tr("{count} kısmi indirme yalnızca bilgi amaçlı", count=partial)
        if media_info:
            text = (tr("{count} izlenebilir iş", count=count) + " · " if count else "") + tr(
                "{count} medya satırında bitiş izlenemiyor.", count=media_info
            )
        elif self.kind == "media" and not self.rows and sys.platform == "win32":
            text = tr(
                "Windows medya oturumu bulunamadı. Oynatıcı medya denetimlerini paylaşmalıdır."
            )
        elif self.kind == "media" and not self.rows and sys.platform == "linux":
            text = tr("Medya bulunamadı. Oynatmayı başlat veya YouTube sekmesini öne getir.")
        if self.kind == "media" and self.suggested is not None:
            text = tr("Oynatılan video seçildi. İzlemeyi başlatmadan önce başlığı kontrol et.")
        elif self.kind == "media" and count > 1 and not self.selected():
            text = tr("Birden fazla medya bulundu. İzlemek istediğini seç.")
        self.summary.setText(text)

    def selected(self):
        return [
            self.rows[self.table.indexOfTopLevelItem(item)]
            for item in self.table.selectedItems()
            if not item.isHidden()
            and self.rows[self.table.indexOfTopLevelItem(item)].args is not None
        ]
