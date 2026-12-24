"""View or write a project handoff without changing the user's workspace notes."""

import json
import sqlite3
from html import escape
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTextEdit,
    QVBoxLayout,
)

from ..core import memory
from ..core.autonomy import format_command_parts
from ..diagnostics import failure
from ..i18n import tr
from .widgets import ComboBox, button, label, row

FIELDS = {
    "project": "Proje klasörü",
    "name": "Proje adı",
    "agent": "AI aracı",
    "reference": "Oturum referansı",
    "done": "Tamamlanan işler",
    "current": "Kaldığım nokta",
    "next": "Sonraki adımlar",
    "issues": "Sorunlar ve notlar",
}


ORDER = ("current", "next", "done", "issues", "project", "name", "agent", "reference")


def summary(record):
    lines = [tr("Proje notları · {time}", time=record["saved"])]
    for key in ORDER:
        if record[key]:
            lines.append(tr(FIELDS[key]) + "\n" + record[key])
    return "\n\n".join(lines)


class Editor(QDialog):
    def __init__(self, parent, data):
        super().__init__(parent)
        self.setWindowTitle(tr("Yeni AI kaydı"))
        self.resize(680, 580)
        layout = QVBoxLayout(self)
        note = label(
            "Klasör, kaldığın nokta ve sonraki adımlar gerekli. Parola veya erişim anahtarı ekleme."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        if data.get("resume_argv"):
            warning = label("Yeni kayda önceki açılış komutu aktarılmaz.", "warning")
            warning.setWordWrap(True)
            layout.addWidget(warning)
        fields = QFormLayout()
        layout.addLayout(fields, 1)
        self.inputs = {}
        for key, title in FIELDS.items():
            widget = (
                QPlainTextEdit() if key in ("done", "current", "next", "issues") else QLineEdit()
            )
            widget.setAccessibleName(tr(title))
            if isinstance(widget, QLineEdit):
                widget.setText(data.get(key, ""))
            else:
                widget.setPlainText(data.get(key, ""))
                widget.setMinimumHeight(48)
                widget.setStyleSheet(
                    "QPlainTextEdit { background:#1b1e2e; border:1px solid #383d57; border-radius:8px; padding:6px; } QPlainTextEdit:focus {border-color:#baaaff;}"
                )
            self.inputs[key] = widget
            if key == "project":
                row_layout = QVBoxLayout()
                fields.addRow(label(title), row_layout)
                row(row_layout, widget, button("Klasör seç", self.browse))
            else:
                fields.addRow(label(title), widget)
        self.error = label("", "warning")
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        row(
            layout,
            button("Geri dön", self.reject),
            None,
            button("Yeni kayıt olarak kaydet", self.save, "primary"),
        )

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, tr("Proje klasörü"))
        if folder:
            self.inputs["project"].setText(folder)

    def save(self):
        values = {
            key: field.text() if isinstance(field, QLineEdit) else field.toPlainText()
            for key, field in self.inputs.items()
        }
        try:
            memory.save(self.parent().db, values)
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as error:
            failure("save project context", error)
            self.error.setText(
                tr("Kaydedilemedi. Klasörü, gerekli alanları ve kayıt boyutunu kontrol et.")
            )
            return
        self.accept()


class MemoryDialog(QDialog):
    def __init__(self, home):
        super().__init__(home)
        self.home = home
        self.db = home.db
        self.setWindowTitle(tr("AI hafızası"))
        self.resize(720, 535)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        row(
            layout,
            label("AI hafızası", "section"),
            None,
            button("Yenile", self.refresh),
            button("Yeni kayıt", lambda: self.edit(False)),
        )
        self.selector = ComboBox()
        self.selector.setAccessibleName(tr("Proje kayıtları"))
        self.selector.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.currentIndexChanged.connect(self.show_record)
        layout.addWidget(self.selector)
        self.body = QTextEdit()
        self.body.setStyleSheet(
            "QTextEdit { background:#191c2b; border:1px solid #30354d; border-radius:9px; padding:10px; }"
        )
        self.body.setReadOnly(True)
        self.body.setAccessibleName(tr("Proje notları"))
        layout.addWidget(self.body, 1)
        self.info = label(
            "Kayıtlar yalnızca bu cihazda saklanır. AI aracına aktarmadan önce içeriği kontrol et."
        )
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.remove_button = button("Sil", self.remove)
        self.edit_button = button("Güncelle", lambda: self.edit(True))
        self.export_button = button("Dışa aktar", self.export_record)
        self.import_button = button("İçe aktar", self.import_record)
        self.tech_button = button("Teknik ayrıntılar", self.toggle_tech)
        self.copy_button = button("Notları kopyala", self.copy)
        self.verify_button = button("Doğrulamayı listeye ekle", self.queue_check, "primary")
        self.tech_view = QTextEdit()
        self.tech_view.setReadOnly(True)
        self.tech_view.setMaximumHeight(95)
        self.tech_view.setStyleSheet(
            "QTextEdit { background:#141724; border:1px solid #30354d; border-radius:8px; padding:8px; }"
        )
        self.tech_view.hide()
        layout.addWidget(self.tech_view)
        row(
            layout,
            self.remove_button,
            self.edit_button,
            self.export_button,
            self.import_button,
            self.tech_button,
            None,
            self.copy_button,
            self.verify_button,
        )
        self.refresh()

    def refresh(self):
        self.selector.blockSignals(True)
        self.selector.clear()
        try:
            self.entries = memory.records(self.db, limit=-1)
        except (sqlite3.Error, ValueError, TypeError) as error:
            failure("load project context", error)
            self.entries = []
            self.info.setText(tr("AI kayıtları okunamadı."))
        for data in self.entries:
            title = data["name"] or Path(data["project"]).name
            self.selector.addItem(
                f"#{data['id']}    {title}    ·    {data['saved']}    {data['agent']}"
            )
        self.selector.blockSignals(False)
        self.show_record()

    def show_record(self):
        i = self.selector.currentIndex()
        self.record = self.entries[i] if i >= 0 else None
        for w in (self.remove_button, self.edit_button, self.copy_button, self.verify_button):
            w.setEnabled(bool(self.record))
        if not self.record:
            self.body.setPlainText(
                tr(
                    "Henüz AI kaydı yok. Yeni kayıt oluşturabilir veya AI aracından kayıt gönderebilirsin."
                )
            )
            return
        sections = []
        for key in ORDER:
            value = self.record[key]
            if value:
                title = escape(tr(FIELDS[key]))
                text = escape(value).replace("\n", "<br>")
                color = "#76e2bf" if key == "next" else "#c4b7ff"
                sections.append(
                    f'<p style="margin:0 0 14px"><b style="color:{color}">{title}</b><br>{text}</p>'
                )
        if self.record.get("resume_argv"):
            parts = format_command_parts(
                {
                    "agent_name": self.record.get("agent", ""),
                    "session_id": self.record.get("reference", ""),
                    "argv": self.record["resume_argv"],
                    "project_path": self.record.get("project", ""),
                    "working_dir": self.record.get("project", ""),
                    "status": tr("Önerilen komut"),
                }
            )
            card_html = (
                "<div style='background:#1f2336;border:1px solid #3e4566;border-radius:8px;padding:10px;margin:0 0 14px'>"
                f"<b style='color:#76e2bf'>{escape(tr('AI aracının önerdiği açılış komutu'))} · {escape(parts['status'])}</b><br><br>"
                f"<b>{escape(tr('AI aracı'))}:</b> {escape(parts['agent_name'] or '-')} &nbsp;·&nbsp; "
                f"<b>{escape(tr('Oturum referansı'))}:</b> {escape(parts['session_id'] or '-')}<br>"
                f"<b>{escape(tr('Program'))}:</b> {escape(parts['executable'])}<br>"
                f"<b>{escape(tr('Argümanlar'))}:</b> {escape(parts['arguments_display'])}<br>"
                f"<b>{escape(tr('Çalışma klasörü'))}:</b> {escape(parts['working_dir'])}"
                "</div>"
            )
            sections.insert(0, card_html)
            self.tech_view.setPlainText(
                json.dumps(parts["technical_argv"], ensure_ascii=False, indent=2)
                + "\nSHA-256: "
                + memory.fingerprint(self.record)
            )
        else:
            self.tech_view.setPlainText("SHA-256: " + memory.fingerprint(self.record))
        self.body.setHtml("".join(sections))
        latest = all(r["project"] != self.record["project"] for r in self.entries[:i])
        self.verify_button.setEnabled(latest and not self.home.window.monitor.timer)
        self.export_button.setEnabled(True)
        if self.record.get("resume_argv"):
            self.info.setText(
                tr(
                    "Komut için kaydı listeye ekle. Kapatma veya yeniden başlatma onayında tek seferlik izni seç."
                )
            )
        else:
            self.info.setText(
                tr(
                    "Kayıtlar yalnızca bu cihazda saklanır. AI aracına aktarmadan önce içeriği kontrol et."
                )
            )

    def toggle_tech(self):
        self.tech_view.setVisible(not self.tech_view.isVisible())

    def export_record(self):
        if not self.record:
            return
        dest, _ = QFileDialog.getSaveFileName(self, tr("Dışa aktar"), "checkpoint.json", "JSON (*.json)")
        if not dest:
            return
        try:
            cps = memory.list_checkpoints(self.db, self.record["project"], limit=1)
            if cps:
                memory.export_checkpoint(self.db, cps[0]["id"], dest)
            else:
                Path(dest).write_bytes(memory.encode(self.record))
            self.info.setText(tr("AI kaydı dışa aktarıldı."))
        except (OSError, ValueError) as error:
            failure("export checkpoint", error)
            self.info.setText(tr("Dışa aktarma başarısız."))

    def import_record(self):
        src, _ = QFileDialog.getOpenFileName(self, tr("İçe aktar"), "", "JSON (*.json)")
        if not src:
            return
        try:
            memory.import_checkpoint(self.db, src)
            self.info.setText(tr("Notlar içe aktarıldı (komutlar güvenlik için alınmadı)."))
            self.refresh()
        except (OSError, ValueError) as error:
            failure("import checkpoint", error)
            self.info.setText(tr("İçe aktarma başarısız."))

    def edit(self, existing):
        editor = Editor(self, self.record if existing else {})
        if editor.exec() == QDialog.Accepted:
            self.refresh()
        editor.deleteLater()

    def copy(self):
        QApplication.clipboard().setText(summary(self.record))
        self.info.setText(tr("Proje notları panoya kopyalandı."))

    def remove(self):
        if (
            QMessageBox.question(
                self,
                "DeskRelay",
                tr("Bu AI kaydı silinsin mi?"),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            try:
                memory.delete(self.db, self.record["id"])
            except sqlite3.Error as error:
                failure("delete project context", error)
                self.info.setText(tr("Kayıt silinemedi."))
                return
            self.refresh()

    def queue_check(self):
        monitor = self.home.window.monitor
        if not self.record or monitor.timer:
            return
        monitor.add_context(self.record)
        self.accept()
        self.home.window.goto(1)
