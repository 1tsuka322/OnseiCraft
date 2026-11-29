# -*- coding: utf-8 -*-
"""界面样式（浅色清透日系二游 / 同人音声工房风格）。颜色集中在这里。"""
from pathlib import Path

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import QComboBox

BG = "#F5F7FB"
CARD = "rgba(255, 255, 255, 236)"
CARD_SOLID = "#FFFFFF"
CARD_ALT = "#EEF2F9"
BORDER = "#E2E8F0"
BORDER_STRONG = "#CBD5E1"
TEXT = "#252B3B"
MUTED = "#64748B"
ACCENT = "#EC4899"
ACCENT_SOFT = "#F472B6"
ACCENT_DARK = "#DB2777"
SECONDARY = "#0EA5E9"
OK = "#10B981"
WARN = "#F59E0B"
ERR = "#EF4444"
CHECKMARK = (Path(__file__).parent / "assets" / "checkbox-check.svg").as_posix()

QSS = """
QWidget {
    background: transparent;
    color: %(TEXT)s;
    font-family: "Microsoft YaHei UI", "Segoe UI", "PingFang SC", sans-serif;
    font-size: 13px;
}
QMainWindow, QDialog { background: %(BG)s; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
QLabel { background: transparent; }
QCheckBox { background: transparent; }

QLabel#H1 { font-size: 26px; font-weight: 700; color: %(TEXT)s; letter-spacing: 0.4px; }
QLabel#H2 { font-size: 16.5px; font-weight: 700; color: %(TEXT)s; }
QLabel#Muted { color: %(MUTED)s; }
QLabel#StepNum { color: %(MUTED)s; font-size: 12px; }
QLabel#WinTitle { font-size: 13px; font-weight: 700; color: %(TEXT)s; letter-spacing: 0.3px; }
QLabel#WinSub { font-size: 10px; color: %(MUTED)s; font-family: "Consolas", monospace; }

QLabel#StudioBadge {
    color: #0284C7;
    background: rgba(14, 165, 233, 22);
    border: 1px solid rgba(14, 165, 233, 90);
    border-radius: 7px;
    padding: 3px 10px;
    font-size: 10.5px;
    font-weight: 700;
    font-family: "Consolas", monospace;
    letter-spacing: 0.6px;
}
QLabel#CardTag {
    color: #DB2777;
    background: rgba(236, 72, 153, 18);
    border: 1px solid rgba(236, 72, 153, 75);
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 700;
    font-family: "Consolas", "Microsoft YaHei UI", sans-serif;
}
QLabel#HomeStep {
    color: #475569;
    font-size: 11.5px;
    font-weight: 600;
}
QFrame#HomeStepLine { background: #CBD5E1; border: none; }
QLabel#HomeDropTitle { color: #1E293B; font-size: 21px; font-weight: 700; }
QLabel#HomeToolTitle { color: #1E293B; font-size: 14px; font-weight: 700; }
QLabel#HomeToolTag { color: #64748B; font-size: 11px; }
QLabel#HomeToolArrow { color: #64748B; font-size: 19px; }
QLabel#HomeStatus { color: #0F766E; font-weight: 600; }

QFrame#HomeDropStage {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #F0F9FF, stop:0.48 #FFFFFF, stop:1 #FDF2F8);
    border: 2px dashed #A8C9E8;
    border-radius: 20px;
}
QFrame#HomeDropStage[drag="true"] { border: 2px solid #DB2777; }
QPushButton#HomePrimary {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0369A1, stop:1 #BE185D);
    color: #FFFFFF;
    border: 1px solid transparent;
    padding: 10px 22px;
    border-radius: 10px;
    font-weight: 700;
}
QPushButton#HomePrimary:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #075985, stop:1 #9D174D); }
QPushButton#HomePrimary:focus { border-color: #F9A8D4; }
QPushButton#HomeSecondary { padding: 6px 12px; }
QFrame#HomeDropStage QPushButton#HomeSecondary { padding: 10px 17px; }
QPushButton#HomeSecondary:focus, QPushButton#HomeTool:focus { border-color: #0284C7; }
QPushButton#HomeTool {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    border-radius: 13px;
    padding: 0;
}
QPushButton#HomeTool:hover { background: #F0F9FF; border-color: #93C5FD; }

QWidget#TitleBar {
    background: rgba(255, 255, 255, 225);
    border-bottom: 1px solid %(BORDER)s;
}
QWidget#DailyNav {
    background: rgba(255, 255, 255, 215);
    border-bottom: 1px solid %(BORDER)s;
}
QPushButton#DailyTab {
    padding: 6px 13px;
    background: transparent;
    border-color: transparent;
    color: %(MUTED)s;
}
QPushButton#DailyTab:hover { background: #F0F9FF; color: #0284C7; }
QPushButton#DailyTab:checked {
    color: %(ACCENT_DARK)s;
    background: rgba(236, 72, 153, 16);
    border-color: rgba(236, 72, 153, 75);
    font-weight: 600;
}
QToolButton#DailyRJ, QLabel#DailyTag {
    color: %(MUTED)s;
    background: %(CARD_ALT)s;
    border: 1px solid %(BORDER)s;
    border-radius: 6px;
    padding: 2px 5px;
    font-size: 11px;
}
QToolButton#DailyRJ:hover, QLabel#DailyTag:hover {
    color: %(ACCENT_DARK)s;
    border-color: rgba(236, 72, 153, 75);
}
QLineEdit#DailyFilterInput, QPlainTextEdit#SourceTextEdit {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    color: #1E293B;
    placeholder-text-color: #94A3B8;
    selection-background-color: #FCE7F3;
    selection-color: #1E293B;
}
QLineEdit#DailyFilterInput:focus, QPlainTextEdit#SourceTextEdit:focus { border-color: #EC4899; }
QMenu#DailyTagMenu, QAbstractItemView#DailyMenuList {
    background: #FFFFFF;
    border: 1px solid #E2E8F0;
    color: #252B3B;
    selection-background-color: #FCE7F3;
    selection-color: #9D174D;
}
QMenu#DailyTagMenu { padding: 4px; }
QMenu#DailyTagMenu::item { background: #FFFFFF; color: #252B3B; padding: 6px 14px; }
QMenu#DailyTagMenu::item:selected { background: #FCE7F3; color: #9D174D; }
QAbstractItemView#DailyMenuList::item { padding: 4px 8px; }
QAbstractItemView#DailyMenuList::item:selected { background: #FCE7F3; color: #9D174D; }
QPushButton#DailyChip {
    background: #FFF1F2;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    color: #BE123C;
    padding: 3px 9px;
    font-size: 11px;
}
QPushButton#DailyChip:hover, QPushButton#DailyChip:focus { background: #FFE4E6; border-color: #FDA4AF; }
QPushButton#DailyAgeOption, QLabel#DailyAgeBadge {
    background: #F8FAFC;
    border: 1px solid #E2E8F0;
    border-radius: 10px;
    color: #475569;
    padding: 3px 9px;
    font-weight: 600;
}
QLabel#DailyAgeBadge { padding: 2px 6px; font-size: 11px; }
QPushButton#DailyAgeOption:checked[age="general"], QLabel#DailyAgeBadge[age="general"] {
    background: #ECFDF5; border-color: #A7F3D0; color: #047857;
}
QPushButton#DailyAgeOption:checked[age="r15"], QLabel#DailyAgeBadge[age="r15"] {
    background: #FFFBEB; border-color: #FDE68A; color: #92400E;
}
QPushButton#DailyAgeOption:checked[age="adult"], QLabel#DailyAgeBadge[age="adult"] {
    background: #FFF1F2; border-color: #FECDD3; color: #BE123C;
}
QPushButton#DailyAgeOption:focus, QPushButton#DailyAgeOption:hover { border-color: #EC4899; }
QLabel#DailyTitle { font-weight: 600; }
QToolButton#WinBtn, QToolButton#WinClose {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
}
QToolButton#WinBtn:hover { background: #E2E8F0; }
QToolButton#WinClose:hover { background: #F43F5E; }

QFrame#DailyTagPlaceholder {
    background: #E8EDF3;
    border-radius: 9px;
}
QFrame#Card, QFrame#DailyCard {
    background: %(CARD)s;
    border: 1px solid %(BORDER)s;
    border-radius: 14px;
}
QFrame#Card:hover {
    border: 1px solid %(SECONDARY)s;
    background: #FFFFFF;
}
QFrame#DailyCard[preview="true"] {
    border-color: #E9A8CB;
    background: #FFFFFF;
}
QFrame#CardFlat {
    background: %(CARD)s;
    border: 1px solid %(BORDER)s;
    border-radius: 14px;
}
QFrame#DropZone {
    background: rgba(255, 255, 255, 226);
    border: 2px dashed #93C5FD;
    border-radius: 16px;
}
QFrame#DropZone:hover {
    border: 2px dashed %(SECONDARY)s;
    background: rgba(240, 249, 255, 245);
}
QFrame#DropZone[drag="true"] {
    border: 2px dashed %(ACCENT)s;
    background: rgba(253, 242, 248, 245);
}

QPushButton {
    background: #FFFFFF;
    border: 1px solid %(BORDER_STRONG)s;
    border-radius: 9px;
    padding: 7px 15px;
    color: %(TEXT)s;
    font-weight: 500;
}
QPushButton:hover { border-color: %(SECONDARY)s; color: #0284C7; background: #F0F9FF; }
QPushButton:disabled { color: #94A3B8; border-color: #E2E8F0; background: #F8FAFC; }

QPushButton#Primary {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 %(SECONDARY)s, stop:1 %(ACCENT)s);
    color: #FFFFFF;
    border: none;
    font-weight: 700;
    padding: 8px 20px;
}
QPushButton#Primary:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0284C7, stop:1 %(ACCENT_DARK)s);
    color: #FFFFFF;
}
QPushButton#Primary:disabled { background: #CBD5E1; color: #FFFFFF; }

QPushButton#Ghost {
    background: transparent;
    border: 1px solid transparent;
    color: %(MUTED)s;
    padding: 5px 11px;
}
QPushButton#Ghost:hover { color: #0284C7; background: rgba(14, 165, 233, 20); border-color: rgba(14, 165, 233, 60); }

QPushButton#Danger { color: %(ERR)s; border-color: #FECACA; background: #FEF2F2; }
QPushButton#Danger:hover { background: #FEE2E2; border-color: %(ERR)s; }

QProgressBar {
    background: #E2E8F0;
    border: none;
    border-radius: 7px;
    height: 12px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 %(SECONDARY)s, stop:1 %(ACCENT)s);
    border-radius: 6px;
}

QPlainTextEdit, QTextEdit, QListWidget, QTableWidget {
    background: #FFFFFF;
    border: 1px solid %(BORDER)s;
    border-radius: 10px;
    selection-background-color: #BAE6FD;
    selection-color: %(TEXT)s;
}
QPlainTextEdit#Log {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    color: #334155;
    background: #F8FAFC;
}
QHeaderView::section {
    background: #F1F5F9;
    border: none;
    border-bottom: 1px solid %(BORDER)s;
    padding: 7px 8px;
    color: %(MUTED)s;
    font-weight: 600;
}
QTableWidget { gridline-color: #F1F5F9; }
QTableWidget::item { padding: 5px; }
QGroupBox {
    background: %(CARD)s;
    border: 1px solid %(BORDER)s;
    border-radius: 12px;
    margin-top: 10px;
    padding-top: 10px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: %(TEXT)s;
}
QLineEdit, QComboBox, QSpinBox {
    background: #FFFFFF;
    border: 1px solid %(BORDER_STRONG)s;
    border-radius: 8px;
    padding: 6px 10px;
    color: %(TEXT)s;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: %(SECONDARY)s; }
QComboBox QAbstractItemView {
    background: #FFFFFF;
    border: 1px solid %(BORDER)s;
    selection-background-color: #E0F2FE;
    selection-color: %(TEXT)s;
}
QComboBox#SettingsCombo {
    background: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 8px;
    padding-right: 30px;
}
QComboBox#SettingsCombo:focus { border-color: #EC4899; }
QComboBox#SettingsCombo::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: center right;
    border: none;
    width: 28px;
}
QComboBox#SettingsCombo::down-arrow { image: none; }
QFrame#FeedbackTrackCard { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 13px; }
QCheckBox#FeedbackTrackCheck { color: #1E293B; font-weight: 600; }
QFrame#FeedbackDivider { background: #F1F5F9; border: none; }
QPlainTextEdit#FeedbackComment {
    border: 1px solid #CBD5E1;
    color: #1E293B;
    placeholder-text-color: #64748B;
    padding: 4px 6px;
}
QPlainTextEdit#FeedbackComment:focus { border-color: #0EA5E9; }
QPushButton#FeedbackRemove { color: #526278; padding: 0; font-size: 19px; font-weight: 600; }
QPushButton#FeedbackRemove:hover, QPushButton#FeedbackRemove:focus {
    background: #FFF1F2; color: #BE123C; border-color: #FDA4AF;
}
QWidget#FeedbackTrackBody QLabel:disabled { color: #64748B; }
QWidget#FeedbackTrackBody QLineEdit:disabled,
QWidget#FeedbackTrackBody QComboBox#SettingsCombo:disabled,
QWidget#FeedbackTrackBody QPlainTextEdit#FeedbackComment:disabled,
QWidget#FeedbackTrackBody QPushButton:disabled,
QWidget#FeedbackTrackBody QPushButton#FeedbackRemove:disabled {
    background: #F8FAFC; color: #64748B; border-color: #E2E8F0;
    placeholder-text-color: #64748B;
}
QCheckBox { spacing: 8px; }
QCheckBox::indicator {
    width: 16px; height: 16px;
    border: 1px solid #94A3B8; border-radius: 4px; background: #FFFFFF;
}
QCheckBox::indicator:checked {
    background: #0284C7; border-color: #0284C7; image: url("%(CHECKMARK)s");
}
QCheckBox::indicator:disabled { background: #F8FAFC; border-color: #CBD5E1; }
QCheckBox::indicator:checked:disabled {
    background: #64748B; border-color: #64748B; image: url("%(CHECKMARK)s");
}
QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
QScrollBar::handle:vertical { background: #CBD5E1; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: %(SECONDARY)s; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QToolTip {
    background: #FFFFFF; color: %(TEXT)s; border: 1px solid %(BORDER_STRONG)s; padding: 6px 9px; border-radius: 7px;
}
""" % {"BG": BG, "CARD": CARD, "CARD_ALT": CARD_ALT, "BORDER": BORDER, "BORDER_STRONG": BORDER_STRONG,
       "TEXT": TEXT, "MUTED": MUTED, "ACCENT": ACCENT, "ACCENT_DARK": ACCENT_DARK,
       "SECONDARY": SECONDARY, "ERR": ERR, "CHECKMARK": CHECKMARK}


def daily_palette(widget):
    palette = widget.palette()
    for role, color in ((QPalette.Base, "#FFFFFF"), (QPalette.Window, "#FFFFFF"),
                        (QPalette.Text, "#1E293B"), (QPalette.WindowText, "#252B3B"),
                        (QPalette.PlaceholderText, "#94A3B8"),
                        (QPalette.Highlight, "#FCE7F3"), (QPalette.HighlightedText, "#9D174D")):
        palette.setColor(role, QColor(color))
    widget.setPalette(palette)


class LightComboBox(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SettingsCombo")
        self.view().setObjectName("DailyMenuList")
        daily_palette(self)
        daily_palette(self.view())

    def paintEvent(self, event):
        super().paintEvent(event)
        x, y = self.width() - 15, self.height() / 2
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor(MUTED), 1.4))
            painter.drawLine(QPointF(x - 3.5, y - 1.5), QPointF(x, y + 2))
            painter.drawLine(QPointF(x, y + 2), QPointF(x + 3.5, y - 1.5))


def apply(app):
    app.setStyleSheet(QSS)
    fam = ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"]
    have = set(QFontDatabase.families())
    for f in fam:
        if f in have:
            f0 = app.font()
            f0.setFamily(f)
            app.setFont(f0)
            break
