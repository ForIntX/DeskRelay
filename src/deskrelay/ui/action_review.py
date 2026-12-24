"""Explicit action selection and a read-only check before system actions."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from ..core import memory
from ..i18n import tr
from ..services.discovery import SOURCE_NAMES
from ..services.restart import checkpoint_task
from .restart import details as task_details
from .widgets import ComboBox, bind, button, label, row

ACTIONS = {
    "notify": "Bildirim",
    "lock": "Kilitle",
    "sleep": "Uykuya al",
    "shutdown": "Bilgisayarı kapat",
    "restart": "Yeniden başlat",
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
            layout.addWidget(option)
            option.setChecked(key == "notify")

    @property
    def key(self):
        return self.group.checkedButton().objectName()


def test_mode_notice(key):
    messages = {
        "restart": "Deneme modu açık. Yeniden başlatma ve açılış komutu atlanacak.",
        "shutdown": "Deneme modu açık. Bilgisayarınız kapatılmayacak.",
        "sleep": "Deneme modu açık. Bilgisayarınız uykuya alınmayacak.",
        "lock": "Deneme modu açık. Ekranınız kilitlenmeyecek.",
        "notify": "Deneme modu açık. Komutlar çalışır, bilgisayarınız kapatılmayacak.",
    }
    return tr(messages[key])


def description(key, preview, delay):
    if preview and key == "restart":
        return test_mode_notice(key)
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
        if key in ("shutdown", "restart") and not preview:
            warning = label(
                "Bilgisayar yeniden başlayacak. Çalışmanı kaydet."
                if key == "restart"
                else "Bilgisayar kapanacak. Kaydedilmemiş değişiklikler kaybolabilir.",
                "warning",
            )
            warning.setWordWrap(True)
            layout.addWidget(warning)
        self.delegate = None
        full = key == "restart" and not preview and parent.wait_for_task and parent.full_access
        if full:
            warning = label(
                "Tam erişim · Anahtarı alan araç ve alt süreçleri, hesabının yetkileriyle bir komutu onay almadan çalıştırabilir. Yalnızca güvendiğin aracı seç.",
                "warning",
            )
            warning.setWordWrap(True)
            layout.addWidget(warning)
            if confirm:
                self.delegate = ComboBox()
                self.delegate.setAccessibleName(tr("Tam erişim verilecek araç"))
                self.delegate.addItem(tr("Anahtarı kendim aktaracağım"), None)
                for i, (kind, title, _) in enumerate(parent.queue):
                    if kind == "command":
                        self.delegate.addItem(f"{i + 1}.  {title}", i)
                row(layout, label("Tam erişim verilecek araç"), self.delegate)
        layout.addWidget(label(tr("Seçilen işler  ·  {count}", count=len(parent.queue)), "accent"))
        details = QPlainTextEdit()
        details.setReadOnly(True)
        details.setAccessibleName(tr("Seçilen işlerin ayrıntıları"))
        lines = []
        self.resume = self.resume_option = None
        contexts = [data for kind, _, data in parent.queue if kind == "context"]
        if (
            len(contexts) == 1
            and key in ("restart", "shutdown")
            and not preview
            and not parent.wait_for_task
            and not parent.continuation
        ):
            record = memory.current_record(parent.db, *contexts[0])
            if record and record.get("resume_argv"):
                self.resume = checkpoint_task(record)
                lines.append(
                    tr("AI aracının önerdiği açılış komutu")
                    + f" · #{record['id']} · {record['agent']}\n"
                    + task_details(self.resume)
                )
                if confirm:
                    self.resume_option = QCheckBox(
                        tr("Sonraki açılışta bu komutu hesabımla bir kez çalıştır")
                    )
                    layout.addWidget(self.resume_option)
        if key == "restart" and not preview:
            if parent.wait_for_task:
                lines.append(
                    tr(
                        "Tam erişim açık. Seçtiğin araç tek bir açılış komutunu onay beklemeden gönderebilir. Diğer yeni komutlar onay ister."
                        if full
                        else "Komut beklenecek. Kayıtlı adlar tekrar onay istemez. Yeni komutlar için onay gerekir."
                    )
                )
                for name, task in parent.db.get("restart_saved", {}).items():
                    lines.append(name + "\n" + task_details(task))
            elif parent.continuation:
                lines.append(tr("Tek seferlik komut") + "\n" + task_details(parent.continuation))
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
            start = button(
                "Tam erişimle başlat" if full else "Onayla ve izlemeyi başlat",
                self.accept,
                "primary",
            )
            start.setAutoDefault(False)
            row(layout, back, None, start)
        else:
            row(layout, None, back)
        back.setFocus()
