"""Shared visual style and contextual help for the Setup windows."""
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

ART_DIR = Path(__file__).with_name("setup_art")

STYLE = """
QMainWindow, QDialog, QWidget#SetupSurface { background: #151613; }
QWidget { color: #e6deca; }
QLabel { background: transparent; }
QLabel#Heading { color: #f0e3c4; font-size: 23px; }
QLabel#Section { color: #e4c995; font-size: 15px; font-weight: 600; }
QLabel#Muted { color: #b9b19f; }
QLabel#Gold { color: #dfc188; }
QLabel#PermissionText { color: #f1d5a6; }
QFrame#PermissionNotice { background: #35291d; border-bottom: 1px solid #836344; }
QLabel#Value { color: #edd7a8; font-size: 18px; font-weight: 600; }
QFrame#Panel, QDialog#HelpPopup { background: #20211b; border: 1px solid #423c2d; }
QFrame#Inset { background: #191a16; border: 1px solid #393629; }
QFrame#Rule { background: #403a2b; max-height: 1px; min-height: 1px; }
QPushButton, QComboBox, QLineEdit {
    min-height: 23px; padding: 5px 10px;
    border: 1px solid #4a4333; border-radius: 2px; background: #25251e;
}
QLineEdit { background: #191a16; selection-background-color: #78613c; }
QComboBox { padding-right: 28px; }
QComboBox::drop-down { width: 23px; border: 0; }
QComboBox::down-arrow { image: url("ART_DIR/caret.png"); width: 12px; height: 12px; }
QComboBox::down-arrow:disabled { image: url("ART_DIR/caret-disabled.png"); }
QComboBox QAbstractItemView { background: #22231d; border: 1px solid #635337; outline: 0; }
QPushButton:hover, QComboBox:hover, QLineEdit:hover { border-color: #91764b; background: #302c22; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border-color: #d7b87b; }
QPushButton:pressed { background: #3a3020; }
QPushButton:disabled, QComboBox:disabled, QLineEdit:disabled {
    color: #888171; background: #1d1e19; border-color: #373429;
}
QPushButton#Primary {
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #dcc087,stop:1 #b5975d);
    border-color: #e1c58d; color: #211a10; font-weight: 700;
}
QPushButton#Primary:hover { background: #e9cb91; }
QPushButton#Primary:focus { border: 2px solid #fff0ca; padding: 4px 9px; }
QPushButton#Primary:pressed { background: #a88953; }
QPushButton#Primary:disabled { background: #373125; border-color: #504331; color: #b3a68b; }
QPushButton#Danger { color: #e2ada1; }
QPushButton#Danger:disabled { color: #888171; }
QPushButton#Help { padding: 0; min-height: 21px; border-radius: 11px; color: #e0c18a; font-weight: 700; }
QTabWidget::pane { border: 0; border-top: 1px solid #514632; }
QTabBar { border: 0; }
QTabBar::tab {
    padding: 9px 19px; color: #bcb39e; border-bottom: 2px solid transparent;
    margin-right: 4px;
}
QTabBar::tab:selected { color: #f1d49a; border-bottom: 2px solid #cbaa70; background: #242219; }
QTabBar::tab:hover { color: #f6e5c3; background: #2d291e; }
QTabBar::tab:focus { color: #fff0ca; }
QTableView, QListView, QPlainTextEdit, QTextBrowser {
    background-color: #191a16; alternate-background-color: #1e1f1a;
    border: 1px solid #40392b; outline: 0; selection-color: #fff1d3;
    selection-background-color: #4b3c27;
}
QTableView, QListView { gridline-color: #333125; }
QTableView::item, QListView::item { padding: 4px 8px; }
QTableView::item:focus, QListView::item:focus { border: 1px solid #977a4c; }
QTableView::indicator, QCheckBox::indicator {
    width: 12px; height: 12px; border: 1px solid #8d784f; background-color: #25251b;
}
QTableView::indicator:checked, QCheckBox::indicator:checked {
    border: 0; width: 14px; height: 14px; image: url("ART_DIR/checked.png");
}
QCheckBox::indicator:indeterminate {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0.40 #25251b,
        stop:0.41 #c8a871, stop:0.58 #c8a871, stop:0.59 #25251b);
}
QTableView::indicator:hover, QCheckBox::indicator:hover { border-color: #e5cb91; }
QTableView::indicator:disabled, QCheckBox::indicator:disabled { border-color: #4c4435; }
QCheckBox { spacing: 8px; }
QHeaderView { background: #26251e; }
QHeaderView::section {
    border: 0; border-bottom: 1px solid #4a4231; padding: 7px 9px;
    background: #26251e; color: #dfc38d; font-weight: 600;
}
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: 0; }
QScrollBar:vertical, QScrollBar:horizontal { background: #1a1b16; border: 0; margin: 0; }
QScrollBar:vertical { width: 10px; }
QScrollBar:horizontal { height: 10px; }
QScrollBar::handle { background: #5f5138; min-height: 26px; min-width: 26px; }
QScrollBar::handle:hover { background: #9b8051; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QProgressBar {
    background: #191a16; border: 1px solid #4a4333;
    min-height: 6px; max-height: 6px;
}
QProgressBar::chunk { background: #c8a871; }
QStatusBar { background: #191a16; color: #c5bba6; border-top: 1px solid #353125; }
QToolTip { background: #29261e; border: 1px solid #756142; color: #f5e7c9; padding: 5px; }
QMenu { background: #22221b; border: 1px solid #766244; padding: 4px; }
QMenu::item { padding: 7px 24px 7px 12px; }
QMenu::item:selected { background: #4b3c27; color: #fff1d3; }
QMenu::separator { background: #514632; height: 1px; margin: 3px 7px; }
"""


def install(app: QApplication, language: str):
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(ART_DIR / "echo.ico")))
    palette = app.palette()
    for role, color in {
        QPalette.Window: "#151613", QPalette.WindowText: "#e6deca",
        QPalette.Base: "#191a16", QPalette.AlternateBase: "#22221c",
        QPalette.Text: "#e6deca", QPalette.Button: "#2b291f", QPalette.ButtonText: "#e6deca",
        QPalette.Highlight: "#685232", QPalette.HighlightedText: "#fff1d3",
        QPalette.PlaceholderText: "#a29a87",
    }.items():
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#888171"))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#888171"))
    app.setPalette(palette)
    set_language(app, language)
    app.setStyleSheet(STYLE.replace("ART_DIR", ART_DIR.as_posix()))


def set_language(app: QApplication, language: str):
    app.setFont(QFont("Microsoft YaHei UI" if language == "zh" else "Segoe UI", 10))


def label(role, text=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setObjectName(role)
    return widget


def panel(role="Panel"):
    frame = QFrame()
    frame.setObjectName(role)
    return frame


def primary(button, enabled=True):
    name = "Primary" if enabled else ""
    if button.objectName() != name:
        button.setObjectName(name)
        style = button.style()
        style.unpolish(button)
        style.polish(button)


class Masthead(QFrame):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(156)
        self.art = QPixmap(str(ART_DIR / "abbey.jpg"))
        row = QHBoxLayout(self)
        row.setContentsMargins(30, 15, 24, 15)
        self.title = label("Brand")
        self.title.setStyleSheet("color: #f3e6c6")
        self.subtitle = label("Gold")
        left = QVBoxLayout()
        left.setSpacing(0)
        left.addStretch()
        left.addWidget(self.title)
        left.addWidget(self.subtitle)
        left.addStretch()
        row.addLayout(left)
        row.addStretch()
        self.controls = QHBoxLayout()
        row.addLayout(self.controls, 0)
        row.setAlignment(self.controls, Qt.AlignmentFlag.AlignTop)

    def set_brand(self, name: str, language: str):
        self.title.setText(name)
        if language == "zh":
            self.title.setFont(QFont("Microsoft YaHei UI", 30, QFont.Weight.DemiBold))
        else:
            self.title.setFont(QFont("Georgia", 34))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor("#262318"))
        if not self.art.isNull():
            width = self.art.width()
            height = min(self.art.height(), width * rect.height() / rect.width())
            source = QRectF(0, (self.art.height() - height) * .47, width, height)
            painter.drawPixmap(rect, self.art, source)
        shade = QLinearGradient(0, 0, rect.width(), 0)
        shade.setColorAt(0, QColor(15, 16, 13, 225))
        shade.setColorAt(.57, QColor(15, 16, 13, 40))
        shade.setColorAt(1, QColor(15, 16, 13, 15))
        painter.fillRect(rect, shade)
        painter.fillRect(QRectF(0, rect.bottom() - 1, rect.width(), 1), QColor("#8b7249"))


class HelpButton(QPushButton):
    def __init__(self, content):
        super().__init__("?")
        self.content = content
        self.setObjectName("Help")
        self.setFixedSize(QSize(24, 24))
        self.clicked.connect(self.open_help)

    def open_help(self):
        heading, description = self.content()
        popup = QDialog(self, Qt.WindowType.Popup)
        popup.setObjectName("HelpPopup")
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        popup.setAccessibleName(heading)
        body = QVBoxLayout(popup)
        body.setContentsMargins(16, 12, 16, 15)
        body.setSpacing(8)
        body.addWidget(label("Section", heading))
        details = label("", description)
        details.setWordWrap(True)
        details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(details)
        screen = self.screen().availableGeometry()
        popup.setFixedWidth(min(440, screen.width()))
        popup.adjustSize()
        anchor = self.mapToGlobal(self.rect().bottomRight())
        x = max(screen.left(), min(anchor.x() - popup.width(), screen.right() - popup.width()))
        y = anchor.y() + 5
        if y + popup.height() > screen.bottom():
            y = max(screen.top(), y - self.height() - popup.height() - 10)
        popup.move(x, y)
        popup.show()
