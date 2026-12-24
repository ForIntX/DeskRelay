from math import sin
from random import Random

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

STYLE = """
QWidget { color:#f2f3ff; font-size:14px; }
QDialog, QMainWindow, QStackedWidget {background:#121420;}
QFrame#rail {background:#191c2b;border-right:1px solid #292c42;}
QFrame#card {background:#1e2132;border:1px solid #32374d;border-radius:13px;}
QLabel#brand {font-weight:700; font-size:21px;}
QLabel#title {font-weight:700;font-size:29px;}
QLabel#section {font-weight:600;font-size:16px;}
QLabel#muted {color:#aab1cc;font-size:13px;}
QLabel#accent {color:#c4b7ff;font-size:13px;font-weight:600;}
QLabel#success {color:#76e2bf;font-weight:600;}
QPushButton,QComboBox,QSpinBox {background:#292e45;border:1px solid #383d57;border-radius:8px;padding:9px 14px;font-weight:600;}
QPushButton:hover,QComboBox:hover {background:#373c56;}
QComboBox::drop-down,QSpinBox::up-button,QSpinBox::down-button {
 subcontrol-origin:padding; width:30px; border:0; border-left:1px solid #434962;
 background:#303650;
}
QComboBox::drop-down {subcontrol-position:right center;border-top-right-radius:7px;border-bottom-right-radius:7px;}
QSpinBox::up-button {subcontrol-position:top right;border-top-right-radius:7px;}
QSpinBox::down-button {subcontrol-position:bottom right;border-bottom-right-radius:7px;border-top:1px solid #434962;}
QComboBox::drop-down:hover,QSpinBox::up-button:hover,QSpinBox::down-button:hover {background:#48436b;}
QSpinBox::up-button:pressed,QSpinBox::down-button:pressed {background:#5a5086;}
QComboBox::down-arrow,QSpinBox::up-arrow,QSpinBox::down-arrow {image:none;border:none;background:transparent;}
QPushButton#primary {background:#baaaff;color:#15132a;border-color:#baaaff;}
QPushButton#primary:hover {background:#d2c8ff;}
QPushButton#viewControl {padding:10px 9px;font-size:13px;}
QPushButton#showQueue {background:#393459;color:#e4dbff;border-color:#7667ab;}
QPushButton#showQueue:hover {background:#4b4373;}
QPushButton#nav {text-align:left;padding:13px 12px;background:transparent;color:#b6bed7;border:0;}
QPushButton#nav:hover {background:#24283a;}
QPushButton#nav:checked {background:#373256;color:#d4caff;}
QPushButton:disabled,QPushButton#primary:disabled {background:#222638;color:#8089a5;border-color:#2b3147;}
QPlainTextEdit,QLineEdit,QListWidget,QComboBox QAbstractItemView {background:#1b1e2e;border:1px solid #30354d;border-radius:9px;padding:9px;selection-background-color:#443e6a;}
QPlainTextEdit {background:transparent;border:0;padding:0;}
QLineEdit:focus,QSpinBox:focus,QComboBox:focus,QPushButton:focus {border:1px solid #b8a5ff;}
QListWidget::item {padding:10px;border-radius:6px;}
QListWidget::item:selected {background:#33304e;color:white;}
QListWidget::item:hover {background:#292c43;}
QListWidget#queue {padding:4px;alternate-background-color:#202437;font-size:14px;}
QListWidget#queue::item {padding:5px 9px;border:1px solid transparent;}
QListWidget#queue::item:selected {background:#393459;border-color:#baaaff;}
QListWidget#queue::item:hover:!selected {background:#292c43;}
QLabel#warning {color:#ffb49b;font-weight:600;}
QRadioButton {background:#292e45;border:1px solid #414661;border-radius:8px;padding:10px 5px;spacing:5px;font-size:13px;font-weight:600;}
QRadioButton:hover {background:#373c56;}
QRadioButton:checked {background:#393459;border-color:#baaaff;color:#ece6ff;}
QRadioButton#shutdown:checked {background:#512e3d;border-color:#ff988e;color:#ffd8d2;}
QRadioButton::indicator {width:12px;height:12px;border-radius:7px;border:1px solid #989fbc;background:#191c2b;}
QRadioButton::indicator:checked {background:#baaaff;border-color:#e5dcff;}
QRadioButton#shutdown::indicator:checked {background:#ff988e;border-color:#ffe3da;}
QFrame#guide {background:#222638;border:1px solid #434962;border-radius:10px;}
QPushButton#nav[guideTarget="true"] {border:1px solid #76e2bf;color:#95efd1;padding:12px 11px;}
QCheckBox {spacing:9px;padding:5px 0;}
QTabBar::tab {background:#202338;border-radius:7px;color:#bac2db;padding:10px 12px;margin-right:4px;font-weight:600;}
QTabBar::tab:selected {background:#393459;color:#d6caff;}
QTabBar::tab:hover {background:#343952;}
QTreeWidget {background:#1b1e2e;border:1px solid #30354d;border-radius:8px;outline:none;}
QTreeWidget::item {height:36px;padding-left:9px;}
QTreeWidget::item:selected {background:#393459;color:#eae5ff;}
QTreeWidget::item:hover {background:#2a3048;}
QHeaderView::section {background:#252a40;color:#b1b9d8;border:0;padding:9px 10px;font-size:13px;font-weight:600;}
QMenu {background:#21253a;padding:5px;}
QMenu::item {padding:8px 18px;}
QMenu::item:selected {background:#373256;}
QProgressBar {background:#30354d;border:0;border-radius:4px;}
QProgressBar::chunk {background:#76e2bf;border-radius:4px;}
QToolTip {background:#272a40;color:white;}
"""


def logo():
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("#b5a6ff"), 7, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(7, 7, 50, 50, 35 * 16, 290 * 16)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#b5a6ff"))
    p.drawPolygon(QPolygonF([QPointF(26, 19), QPointF(46, 32), QPointF(26, 45)]))
    p.end()
    return QIcon(pix)


class Sky(QWidget):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setClipRect(self.rect())
        w, h = self.width(), self.height()
        sky = QLinearGradient(0, 0, 0, h)
        for t, c in [(0, "#302b61"), (0.58, "#a585d3"), (1, "#ffb790")]:
            sky.setColorAt(t, QColor(c))
        p.fillRect(self.rect(), sky)
        rng = Random(7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#f4efff"))
        for _ in range(50):
            r = rng.uniform(0.35, 1.15)
            p.drawEllipse(QPointF(rng.random() * w, rng.random() * 0.55 * h), r, r)
        p.setBrush(QColor("#ffe4bc"))
        p.drawEllipse(QPointF(w * 0.69, h * 0.47), h * 0.20, h * 0.20)
        for i, c in enumerate(("#735795", "#503c7c", "#322a56", "#201f38")):
            points = [QPointF(0, h)]
            for x in range(0, w + 3, 2):
                y = h * (
                    0.49 + 0.115 * i + 0.09 * sin(x / w * 11 + i) + 0.04 * sin(x / w * 27 + i)
                ) + rng.uniform(-2, 2)
                points.append(QPointF(x, y))
            points.append(QPointF(w, h))
            p.setBrush(QColor(c))
            p.drawPolygon(QPolygonF(points))
        fade = QLinearGradient(0, 0, w * 0.78, 0)
        fade.setColorAt(0, QColor("#121420"))
        fade.setColorAt(0.25, QColor("#121420"))
        fade.setColorAt(1, QColor("#00121420"))
        p.fillRect(QRectF(self.rect()), fade)
        p.end()
