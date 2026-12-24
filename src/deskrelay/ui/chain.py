"""Arrange and confirm the queued commands before running them in sequence."""

import os
import shlex
import subprocess

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QListWidget, QVBoxLayout

from ..i18n import tr
from ..services.chain import Chain
from .action_review import ACTIONS
from .widgets import ComboBox, button, label, row


def display(task):
    return subprocess.list2cmdline(task["argv"]) if os.name == "nt" else shlex.join(task["argv"])


class ChainDialog(QDialog):
    def __init__(self, monitor, tasks):
        super().__init__(monitor)
        self.setWindowTitle(tr("Görev zinciri"))
        self.resize(740, 550)
        self.tasks = list(tasks)
        self.preview = monitor.preview.isChecked()
        self.delay = monitor.delay.value()
        self.plan = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(10)
        row(
            layout,
            label("Görev zinciri", "section"),
            None,
            button("Yukarı", lambda: self.move(-1)),
            button("Aşağı", lambda: self.move(1)),
        )
        note = label("Komutlar sırayla çalışır. Bir adım başarısız olursa zincir durur.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.items = QListWidget()
        self.items.setObjectName("queue")
        self.items.setTextElideMode(Qt.ElideNone)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.items.setAlternatingRowColors(True)
        self.items.setAccessibleName(tr("Görev zinciri"))
        layout.addWidget(self.items, 1)
        self.split = ComboBox()
        self.split.addItem(tr("Yeniden başlatma yok"), 0)
        for index in range(1, len(tasks)):
            self.split.addItem(tr("{n}. adımdan sonra", n=index), index)
        row(layout, label("Yeniden başlat"), None, self.split)
        self.success = ComboBox()
        for action, title in ACTIONS.items():
            if action != "restart":
                self.success.addItem(tr(title), action)
        index = self.success.findData(monitor.action.key)
        if index >= 0:
            self.success.setCurrentIndex(index)
        self.failure = ComboBox()
        self.failure.addItem(tr("Durdur ve bildir"), True)
        self.failure.addItem(tr("Yalnızca durdur"), False)
        row(layout, label("Başarılıysa"), self.success, None, label("Hata olursa"), self.failure)
        self.summary = label("", "warning")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        back = button("Geri dön", self.reject)
        back.setDefault(True)
        self.start = button(
            "Zinciri dene" if self.preview else "Onayla ve zinciri başlat", self.confirm, "primary"
        )
        self.start.setAutoDefault(False)
        row(layout, back, None, self.start)
        self.split.currentIndexChanged.connect(self.refresh)
        self.success.currentIndexChanged.connect(self.refresh)
        self.refresh()
        back.setFocus()

    def move(self, direction):
        index = self.items.currentRow()
        target = index + direction
        if index < 0 or not 0 <= target < len(self.tasks):
            return
        self.tasks[index], self.tasks[target] = self.tasks[target], self.tasks[index]
        self.refresh()
        self.items.setCurrentRow(target)

    def refresh(self):
        split = self.split.currentData()
        current = self.items.currentRow()
        self.items.clear()
        for number, task in enumerate(self.tasks, 1):
            text = f"{number}.  {display(task)}\n{tr('Klasör')}  ·  {task['cwd']}"
            if split == number:
                text += "\n↳  " + tr("Yeniden başlat")
            self.items.addItem(text)
            self.items.item(number - 1).setToolTip(text)
        self.items.setCurrentRow(max(0, current))
        if self.preview:
            message = (
                tr(
                    "Deneme modu · İlk {n} komut çalışır. Yeniden başlatma ve sonraki adımlar atlanır.",
                    n=split,
                )
                if split
                else tr("Deneme modu · Komutlar çalışır, bitiş eylemi uygulanmaz.")
            )
        else:
            message = tr(
                "Tüm adımlar başarılıysa {delay} sn sonra uygulanacak eylem · {action}",
                delay=self.delay,
                action=self.success.currentText(),
            )
            if split:
                message = (
                    tr(
                        "{n}. adımdan {delay} sn sonra bilgisayar yeniden başlar. Oturum açınca zincir devam eder.",
                        n=split,
                        delay=self.delay,
                    )
                    + "\n"
                    + message
                )
            if split or self.success.currentData() == "shutdown":
                message += "\n" + tr("Çalışmanı kaydet. Komutlara parola ekleme.")
        self.summary.setText(message)

    def confirm(self):
        if (
            self.split.currentData()
            and not self.preview
            and not self.parent().window.desktop.enabled()
        ):
            self.summary.setText(tr("Önce Ayarlar’dan oturum açıldığında başlatmayı etkinleştir."))
            return
        try:
            self.plan = Chain(
                tuple(self.tasks),
                self.success.currentData(),
                self.failure.currentData(),
                self.delay,
                self.split.currentData(),
            )
        except (ValueError, OSError, RuntimeError):
            self.summary.setText(tr("Komutu ve çalışma klasörünü kontrol et."))
            return
        self.accept()
