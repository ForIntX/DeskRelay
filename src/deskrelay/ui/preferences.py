"""Settings controls, interactive navigation guide and test-mode reminder."""

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox, QDialog, QFrame, QSizePolicy, QVBoxLayout

from .action_review import test_mode_notice
from .widgets import bind, button, label, row


class Switch(QCheckBox):
    """Keep native checkbox semantics, with a consistent high-DPI indicator."""

    def __init__(self, title):
        super().__init__()
        bind(self, title)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        return QSize(
            self.fontMetrics().horizontalAdvance(self.text()) + 80,
            max(36, self.fontMetrics().height() + 12),
        )

    def minimumSizeHint(self):
        return QSize(120, self.sizeHint().height())

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(0.55)
            p.setPen(QPen(QColor("#c4b7ff"), 1.5) if self.hasFocus() else Qt.NoPen)
            p.setBrush(QColor("#292e45") if self.underMouse() else Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)
            checked = self.isChecked()
            x, y = self.width() - 52, (self.height() - 22) / 2
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#baaaff" if checked else "#555e79"))
            p.drawRoundedRect(QRectF(x, y, 42, 22), 11, 11)
            p.setBrush(QColor("#211c36" if checked else "#f2f3ff"))
            p.drawEllipse(QRectF(x + (23 if checked else 3), y + 3, 16, 16))
            p.setPen(QColor("#f2f3ff"))
            area = self.rect().adjusted(10, 0, -62, 0)
            p.drawText(
                area,
                Qt.AlignVCenter | Qt.AlignLeft,
                self.fontMetrics().elidedText(self.text(), Qt.ElideRight, area.width()),
            )


class Guide(QFrame):
    steps = (
        (
            3,
            "Hangi ayarları açmak istersin? Seçimlerin hemen kaydedilir. Ardından Kaldığım yer’e tıkla.",
        ),
        (
            0,
            "Bitirdiğin işi ve sonraki adımı buraya yaz. Yeniden açmak istediğin uygulamaları seç. Şimdi İş bitince kapat’a tıkla.",
        ),
        (
            1,
            "Bir iş seç, listeye ekle ve bitiş eylemini belirle. İlk denemede deneme modunu açık tut. Geçmiş’e tıkla.",
        ),
        (
            2,
            "İzleme sonuçlarını ve hataları burada görebilirsin. Bu turu Ayarlar’dan tekrar açabilirsin.",
        ),
    )

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName("guide")
        layout = QVBoxLayout(self)
        self.counter = label("", "accent")
        self.hint = label("")
        self.hint.setWordWrap(True)
        self.exit = button("", self.finish)
        for widget in (self.counter, self.hint, self.exit):
            layout.addWidget(widget)
        self.hide()

    def offer(self):
        if not self.window.db.get("intro_seen", False):
            self.start()

    def start(self):
        self.window.goto(3)
        self.show()
        self.window.replay.hide()
        self.window.welcome.show()
        self.visit(3)

    def visit(self, index):
        if self.isHidden():
            return
        step = next((i for i, (page, _) in enumerate(self.steps) if page == index), None)
        if step is None:
            return
        self.counter.setText(f"DeskRelay   ·   {step + 1} / {len(self.steps)}")
        bind(self.hint, self.steps[step][1])
        last = step == len(self.steps) - 1
        bind(self.exit, "Turu bitir" if last else "Turu atla")
        self.highlight(None if last else self.steps[step + 1][0])

    def highlight(self, target):
        for index, nav in enumerate(self.window.nav):
            nav.setProperty("guideTarget", index == target)
            nav.style().unpolish(nav)
            nav.style().polish(nav)
            nav.update()

    def finish(self):
        if self.window.save_preference("intro_seen", True):
            self.highlight(None)
            self.hide()
            self.window.welcome.hide()
            self.window.replay.show()
            self.window.goto(0)


class TestNotice(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setWindowTitle("DeskRelay")
        self.setFixedWidth(420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        layout.addWidget(label("Deneme modu", "section"))
        self.message = label("")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.dismiss = button("Bir daha gösterme", self.suppress)
        ok = button("Tamam", self.accept, "primary")
        self.dismiss.setAutoDefault(False)
        ok.setDefault(True)
        ok.setFocus()
        row(layout, self.dismiss, None, ok)

    def present(self, action):
        self.message.setText(test_mode_notice(action))
        self.show()
        self.raise_()

    def suppress(self):
        window = self.parent()
        if window.save_preference("test_notice", False):
            window.options["test_notice"].setChecked(False)
            self.accept()
