"""Select one continuation, manage fixed local commands and review live requests."""

import json
from pathlib import Path

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QLineEdit,
    QPlainTextEdit,
    QVBoxLayout,
)

from ..core.autonomy import format_arguments_readable, format_command_parts
from ..i18n import tr
from ..services.restart import NAME, command, validate
from .widgets import ComboBox, button, label, row


def details(task):
    argv = task.get("argv") or []
    exe = argv[0] if argv else ""
    args_text = format_arguments_readable(argv)
    return (
        tr("Program")
        + "\n"
        + str(exe)
        + "\n\n"
        + tr("Argümanlar")
        + "\n"
        + args_text
        + "\n\n"
        + tr("Çalışma klasörü")
        + "\n"
        + str(task.get("cwd", ""))
    )


class Continuation(QDialog):
    def __init__(self, monitor):
        super().__init__(monitor)
        self.store = monitor.db
        self.saved = self.store.get("restart_saved", {})
        self.task = monitor.continuation
        self.setWindowTitle(tr("Yeniden başlatma sonrası"))
        self.resize(580, 410)
        layout = QVBoxLayout(self)
        note = label(
            "Oturum açınca bir kez çalışır. Ayarlar’dan otomatik başlatmayı aç. Komuta parola ekleme."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.mode = ComboBox()
        self.mode.addItem(tr("Komut yok"), "none")
        self.mode.addItem(tr("Tek seferlik komut"), "custom")
        self.mode.addItem(tr("Bu izleme için komut bekle"), "wait")
        for name in self.saved:
            self.mode.addItem(name, "saved")
        layout.addWidget(self.mode)
        self.line = QLineEdit()
        self.line.setPlaceholderText(tr("Komut"))
        self.folder = QLineEdit(str(Path.home()))
        self.browse = button("Klasör", self.choose)
        self.name = QLineEdit()
        self.name.setMaxLength(48)
        self.name.setPlaceholderText(tr("Onaylı komut adı"))
        self.save = button("Adıyla onayla ve kaydet", self.approve)
        self.save.setAutoDefault(False)
        layout.addWidget(self.line)
        row(layout, self.folder, self.browse)
        row(layout, self.name, self.save)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        layout.addWidget(self.view)
        self.error = label("", "warning")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.remove = button("Onayı kaldır", self.revoke)
        self.remove.setAutoDefault(False)
        self.apply = button("Uygula", self.select, "primary")
        row(layout, self.remove, None, button("Geri dön", self.reject), self.apply)
        self.mode.currentIndexChanged.connect(self.refresh)
        self.line.textChanged.connect(self.refresh)
        self.folder.textChanged.connect(self.refresh)
        if monitor.wait_for_task:
            self.mode.setCurrentIndex(2)
        elif self.task:
            self.mode.addItem(tr("Seçili komut"), "current")
            self.mode.setCurrentIndex(self.mode.count() - 1)
        self.refresh()

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Çalışma klasörü"), self.folder.text())
        if folder:
            self.folder.setText(folder)

    def refresh(self):
        mode = self.mode.currentData()
        self.error.clear()
        custom = mode == "custom"
        for w in (self.line, self.folder, self.browse, self.name, self.save):
            w.setVisible(custom)
        self.remove.setVisible(mode == "saved")
        self.apply.setEnabled(True)
        self.save.setEnabled(False)
        self.selection = None
        if mode == "wait":
            self.view.setPlainText(
                (
                    tr(
                        "Tam erişim açık. Seçtiğin araç tek bir açılış komutunu onay beklemeden gönderebilir. Diğer yeni komutlar onay ister."
                    )
                    if self.parent().full_access
                    else tr(
                        "Yerel araç izleme sırasında bir komut gönderebilir. Kayıtlı adlar doğrudan kabul edilir. Yeni komutlar onay ister. Komut gelmezse bilgisayar yeniden başlamaz."
                    )
                )
                + "\n\n--after-restart NAME\n--request-after-restart PROGRAM ARG..."
            )
        elif mode == "none":
            self.view.setPlainText(tr("Yalnızca yeniden başlat."))
        else:
            try:
                if custom:
                    self.selection = command(
                        QProcess.splitCommand(self.line.text()), self.folder.text()
                    )
                else:
                    self.selection = validate(
                        self.saved[self.mode.currentText()] if mode == "saved" else self.task
                    )
                self.view.setPlainText(details(self.selection))
                self.save.setEnabled(custom)
            except (ValueError, OSError, RuntimeError):
                self.view.setPlainText(tr("Komutu ve çalışma klasörünü kontrol et."))
                self.apply.setEnabled(False)

    def approve(self):
        name = self.name.text().strip()
        if not NAME.fullmatch(name) or name in self.saved:
            self.error.setText(tr("Benzersiz ad gir (1–48 karakter, A–Z, a–z, 0–9, - veya _)."))
            return
        if not self.selection:
            return
        saved = {**self.saved, name: self.selection}
        if self.parent().window.save_preference("restart_saved", saved):
            self.saved = saved
            self.mode.addItem(name, "saved")
            self.mode.setCurrentIndex(self.mode.count() - 1)

    def revoke(self):
        name = self.mode.currentText()
        saved = self.saved.copy()
        del saved[name]
        if self.parent().window.save_preference("restart_saved", saved):
            index = self.mode.currentIndex()
            self.saved = saved
            self.mode.setCurrentIndex(0)
            self.mode.removeItem(index)

    def select(self):
        self.task = self.selection
        self.wait = self.mode.currentData() == "wait"
        self.accept()


class Proposal(QDialog):
    def __init__(self, parent, task):
        super().__init__(parent)
        self.setWindowTitle(tr("Açılış komutunu onayla"))
        self.resize(600, 390)
        layout = QVBoxLayout(self)
        note = label(
            "Yerel bir araç bu komutu gönderdi. Onaylarsan işler bitince bilgisayar yeniden başlayacak ve oturum açınca komut bir kez çalışacak.",
            "warning",
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        header = ""
        if "checkpoint" in task:
            header = tr("AI hafızası") + f" · #{task['checkpoint'][0]}\n\n"
        view.setPlainText(header + details(task))
        layout.addWidget(view)
        tech_btn = button("Teknik ayrıntılar", lambda: tech.setVisible(not tech.isVisible()))
        tech = QPlainTextEdit()
        tech.setReadOnly(True)
        tech.setMaximumHeight(90)
        parts = format_command_parts({"argv": task.get("argv", []), "cwd": task.get("cwd", "")})
        tech.setPlainText(json.dumps(parts["technical_argv"], ensure_ascii=False, indent=2))
        tech.hide()
        layout.addWidget(tech_btn)
        layout.addWidget(tech)
        stop = button("İzlemeyi iptal et", self.reject)
        stop.setDefault(True)
        allow = button("Bir kez onayla", self.accept, "primary")
        allow.setAutoDefault(False)
        row(layout, stop, None, allow)
        stop.setFocus()
