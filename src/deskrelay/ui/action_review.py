"""Explicit action selection and a read-only check before system actions."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from ..services.discovery import SOURCE_NAMES
from .widgets import bind, button, label, row

ACTIONS = {
    "notify": "Bildirim gönder",
    "lock": "Ekranı kilitle",
    "sleep": "Uykuya al",
    "shutdown": "Bilgisayarı kapat",
}


class ActionOption(QRadioButton):
    def hitButton(self, point):
        return self.rect().contains(point)


class ActionPicker(QWidget):
    def __init__(self):
        super().__init__()
        self.group = QButtonGroup(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        for key, text in ACTIONS.items():
            option = bind(ActionOption(), text)
            option.setObjectName(key)
            option.setCursor(Qt.PointingHandCursor)
            self.group.addButton(option)
            layout.addWidget(option, 1)
            option.setChecked(key == "notify")

    @property
    def key(self):
        return self.group.checkedButton().objectName()


def test_mode_notice(key):
    messages = {
        "shutdown": "Deneme modu açık. Bilgisayarınız kapatılmayacak.",
        "sleep": "Deneme modu açık. Bilgisayarınız uykuya alınmayacak.",
        "lock": "Deneme modu açık. Ekranınız kilitlenmeyecek.",
        "notify": "Deneme modu açık. Komutlar çalışır, bilgisayarınız kapatılmayacak.",
    }
    return tr(messages[key])


def description(key, preview, delay):
    if preview:
        return tr("Deneme modu · Komutlar çalışır, bitiş eylemi uygulanmaz.")
    when = (
        tr("İşler bittikten {delay} sn sonra", delay=delay) if delay else tr("İşler biter bitmez")
    )
    return f"{tr(ACTIONS[key])} · {when}"


class Review(QDialog):
    def __init__(self, parent, confirm):
        super().__init__(parent)
        self.setWindowTitle(tr("İşleri ve bitiş eylemini kontrol et"))
        self.setMinimumSize(500, 340)
        self.resize(680, 460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        key = parent.action.key
        preview = parent.preview.isChecked()
        summary = label(description(key, preview, parent.delay.value()), "section")
        summary.setWordWrap(True)
        layout.addWidget(summary)
        if key == "shutdown" and not preview:
            warning = label(
                "Bilgisayar kapanacak. Kaydedilmemiş değişiklikler kaybolabilir.", "warning"
            )
            warning.setWordWrap(True)
            layout.addWidget(warning)
        layout.addWidget(label(tr("Seçilen işler  ·  {count}", count=len(parent.queue)), "accent"))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setAccessibleName(tr("Seçilen işlerin ayrıntıları"))
        lines = []
        for index, (kind, title, data) in enumerate(parent.queue):
            item = parent.items.item(index)
            text = item.text()
            if kind == "command":
                text = f"{tr(SOURCE_NAMES[kind])}    /    {item.toolTip()}\n{tr('Klasör')}    /    {data[1]}"
            elif item.toolTip() and item.toolTip() != title:
                text += "\n" + item.toolTip()
            lines.append(f"{index + 1}.  {text}")
        details.setPlainText("\n\n".join(lines))
        layout.addWidget(details)
        back = button("Geri dön" if confirm else "Kapat", self.reject)
        back.setDefault(True)
        if confirm:
            start = button("Onayla ve izlemeyi başlat", self.accept, "primary")
            start.setAutoDefault(False)
            row(layout, back, None, start)
        else:
            row(layout, None, back)
        back.setFocus()
