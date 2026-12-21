from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyleOptionComboBox,
    QStyleOptionSpinBox,
    QVBoxLayout,
)

from ..i18n import tr


def bind(widget, source, prop="text"):
    """Remember only app-owned UI strings, never text typed by the user."""
    widget.setProperty("i18n_" + prop, source)
    widget.setProperty(prop, tr(source))
    return widget


def retranslate(root):
    from PySide6.QtCore import QObject

    for widget in root.findChildren(QObject):
        for key in widget.dynamicPropertyNames():
            name = bytes(key).decode()
            if name.startswith("i18n_"):
                widget.setProperty(name[5:], tr(widget.property(name)))


def label(text, style="muted"):
    w = bind(QLabel(), text)
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(style)
    return w


def button(text, callback, style=""):
    b = bind(QPushButton(), text)
    b.setObjectName(style)
    b.setCursor(Qt.PointingHandCursor)
    b.clicked.connect(lambda: callback())
    return b


def row(layout, *widgets):
    line = QHBoxLayout()
    line.setSpacing(10)
    for w in widgets:
        if w is None:
            line.addStretch()
        else:
            line.addWidget(w)
    layout.addLayout(line)
    return line


def card(layout):
    frame = QFrame()
    frame.setObjectName("card")
    box = QVBoxLayout(frame)
    box.setContentsMargins(17, 14, 17, 14)
    box.setSpacing(9)
    layout.addWidget(frame)
    return box


def draw_chevron(widget, rect, *, up=False, enabled=True):
    """Center the mark in the actual Qt hit area, in device-independent pixels."""
    if rect.isEmpty():
        return
    color = "#e5defe" if widget.isEnabled() and enabled else "#828ba6"
    with QPainter(widget) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.translate(QRectF(rect).center())
        if up:
            painter.rotate(180)
        painter.drawPolyline(QPolygonF([QPointF(-4, -2), QPointF(0, 2), QPointF(4, -2)]))


class ComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        rect = self.style().subControlRect(
            QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, self
        )
        draw_chevron(self, rect, up=self.view().isVisible())


class DelaySpinBox(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        for part, flag in (
            (QStyle.SC_SpinBoxUp, self.StepEnabledFlag.StepUpEnabled),
            (QStyle.SC_SpinBoxDown, self.StepEnabledFlag.StepDownEnabled),
        ):
            rect = self.style().subControlRect(QStyle.CC_SpinBox, option, part, self)
            draw_chevron(
                self, rect, up=part == QStyle.SC_SpinBoxUp, enabled=bool(option.stepEnabled & flag)
            )
