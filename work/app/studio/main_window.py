# -*- coding: utf-8 -*-
"""主窗口：无边框浅色 ACGN 标题栏 + 页面路由 + 向导状态。"""
import json
import os

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QPushButton,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import pages_tools as T
from . import pages_wizard as W
from . import diagnose, runner as R, settings, theme, widgets as Wd
from .branding import WAVE_LOGO
from .pages_daily import DailyPage


def _win_glyph(kind, hover=False):
    pm = QPixmap(32, 32)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(2)
    with QPainter(pm) as p:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor("#FFFFFF" if hover and kind == "close" else "#475569"), 1.35,
                      Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if kind == "min":
            p.drawLine(QPointF(4, 8.5), QPointF(12, 8.5))
        elif kind == "max":
            p.drawRoundedRect(QRectF(4.2, 4.2, 7.6, 7.6), 1.5, 1.5)
        elif kind == "settings":
            p.drawEllipse(QPointF(8, 8), 3.9, 3.9)
            p.drawEllipse(QPointF(8, 8), 1.25, 1.25)
            for dx, dy in ((0, 1), (0.7, 0.7), (1, 0), (0.7, -0.7),
                           (0, -1), (-0.7, -0.7), (-1, 0), (-0.7, 0.7)):
                p.drawLine(QPointF(8 + 4 * dx, 8 + 4 * dy), QPointF(8 + 5.8 * dx, 8 + 5.8 * dy))
        elif kind == "close":
            p.drawLine(QPointF(4.5, 4.5), QPointF(11.5, 11.5))
            p.drawLine(QPointF(11.5, 4.5), QPointF(4.5, 11.5))
    return QIcon(pm)


def _settings_button(action):
    button = QPushButton(_win_glyph("settings"), "设置")
    button.setObjectName("Ghost")
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(action)
    return button


class _WaveLogo(QWidget):
    def __init__(self, parent=None):
        super(_WaveLogo, self).__init__(parent)
        self.setFixedSize(26, 26)
        self.logo = QSvgRenderer(str(WAVE_LOGO), self)

    def paintEvent(self, e):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing, True)
            self.logo.render(p, QRectF(self.rect()))


class _TitleBar(QWidget):
    def __init__(self, win):
        super(_TitleBar, self).__init__(win)
        self.setObjectName("TitleBar")
        self.setFixedHeight(44)
        self._win = win
        self._drag = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 0, 10, 0)
        lay.setSpacing(9)
        lay.addWidget(_WaveLogo(self))
        t = QLabel("OnseiCraft")
        t.setObjectName("WinTitle")
        lay.addWidget(t)
        sub = QLabel("// 音声字幕工房")
        sub.setObjectName("WinSub")
        lay.addWidget(sub)

        self.btn_back = QPushButton("← 返回首页")
        self.btn_back.setObjectName("Ghost")
        self.btn_back.setCursor(Qt.PointingHandCursor)
        self.btn_back.clicked.connect(win.go_home)
        self.btn_back.hide()
        lay.addSpacing(10)
        lay.addWidget(self.btn_back)

        lay.addStretch(1)
        self.crumb = QLabel("")
        self.crumb.setObjectName("Muted")
        lay.addWidget(self.crumb)
        self.settings_button = _settings_button(lambda: win.go_settings())
        lay.addWidget(self.settings_button)
        lay.addSpacing(8)

        for kind, tip, obj, slot in (
            ("min", "最小化", "WinBtn", win.showMinimized),
            ("max", "最大化 / 还原", "WinBtn", win.toggle_maximize),
            ("close", "关闭", "WinClose", win.close),
        ):
            b = QToolButton()
            b.setObjectName(obj)
            b.setIcon(_win_glyph(kind))
            b.setToolTip(tip)
            b.setFixedSize(30, 28)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(slot)
            lay.addWidget(b)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not self._win.isMaximized():
            self._drag = e.globalPosition().toPoint() - self._win.frameGeometry().topLeft()
            e.accept()

    def mouseMoveEvent(self, e):
        if self._drag is not None and e.buttons() & Qt.LeftButton:
            self._win.move(e.globalPosition().toPoint() - self._drag)
            e.accept()

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._win.toggle_maximize()


class _Canvas(QWidget):
    """浅云灰白画布 + 极淡细密点阵几何底纹。"""

    def paintEvent(self, e):
        with QPainter(self) as p:
            p.fillRect(self.rect(), QColor(theme.BG))
            # Soft sky-blue & sakura corner ambient wash
            g1 = QLinearGradient(0, 0, self.width(), self.height())
            g1.setColorAt(0.0, QColor(14, 165, 233, 14))
            g1.setColorAt(0.5, QColor(245, 247, 251, 0))
            g1.setColorAt(1.0, QColor(236, 72, 153, 14))
            p.fillRect(self.rect(), g1)
            # Subtle dot matrix
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(148, 163, 184, 38))
            step = 24
            for x in range(12, self.width(), step):
                for y in range(12, self.height(), step):
                    p.drawEllipse(x, y, 2, 2)


class MainWindow(QMainWindow):
    def __init__(self):
        super(MainWindow, self).__init__()
        self.setWindowTitle("OnseiCraft")
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.resize(1120, 800)
        self.setMinimumSize(940, 680)

        root = _Canvas()
        self.setCentralWidget(root)
        lay = QVBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.topbar = _TitleBar(self)
        self.btn_back = self.topbar.btn_back
        self.crumb = self.topbar.crumb
        lay.addWidget(self.topbar)

        self.navigation = QWidget()
        self.navigation.setObjectName("DailyNav")
        nav = QHBoxLayout(self.navigation)
        nav.setContentsMargins(16, 5, 16, 5)
        nav.setSpacing(6)
        tabs = QButtonGroup(self)
        self.studio_tab = QPushButton("字幕工房")
        self.daily_tab = QPushButton("每日推荐")
        for tab in (self.studio_tab, self.daily_tab):
            tab.setObjectName("DailyTab")
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
            tabs.addButton(tab)
            nav.addWidget(tab)
        nav.addStretch(1)
        self.settings_button = _settings_button(self._open_global_settings)
        nav.addWidget(self.settings_button)
        self.studio_tab.setChecked(True)
        self.studio_tab.clicked.connect(self.go_studio)
        self.daily_tab.clicked.connect(self.go_daily)
        lay.addWidget(self.navigation)

        self.pages = QStackedWidget()
        lay.addWidget(self.pages, 1)
        self.stack = QStackedWidget()
        self.pages.addWidget(self.stack)
        self._studio_crumb = ""
        self._from_daily_settings = False

        self.home = T.HomePage()
        self.audio = W.AudioPage()
        self.script = W.ScriptPage()
        self.run_page = W.RunPage()
        self.done = W.DonePage()
        self.feedback = T.FeedbackPage()
        self.store = T.StorePage()
        self.settings = T.SettingsPage()
        self.daily = DailyPage()
        self.pages.addWidget(self.daily)
        self.pages.addWidget(self.settings)
        for p in (self.home, self.audio, self.script, self.run_page, self.done,
                  self.feedback, self.store):
            self.stack.addWidget(p)

        self.home.dropped_audio.connect(self.go_audio_with_paths)
        self.home.open_feedback.connect(self.go_feedback)
        self.home.open_store.connect(self.go_store)
        self.home.open_settings.connect(self.go_settings)
        self.audio.next_ready.connect(self.go_script)
        self.script.done.connect(self.on_script_done)
        self.run_page.finished.connect(self.on_run_finished)
        self.settings.saved.connect(self.home.refresh)
        self.settings.daily.changed.connect(self._external_source_changed)
        self.daily.open_settings.connect(lambda: self.go_settings(daily=True))
        self.daily.blacklist_changed.connect(self.settings.daily.reload_blacklist)
        self.daily.cover_mode_changed.connect(self.settings.daily.reload_cover_mode)

        self.job = {}
        self._last_run = ""
        self._last_error = ""
        self.toast = Wd.Toast(self, "运行失败", "导出日志")
        self.toast.action.connect(self.export_diag)
        self._show(0, "首页")
        QTimer.singleShot(0, self._show_update_notes)

    def toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    # ---- 路由 ----
    def _show(self, idx, crumb=""):
        self.stack.setCurrentIndex(idx)
        self._studio_crumb = crumb if idx != 0 else ""
        if self.pages.currentWidget() is self.stack:
            self._update_route()

    def _update_route(self):
        self.navigation.setVisible(self.daily.source_enabled)
        page = self.pages.currentWidget()
        is_settings = page is self.settings
        self.topbar.settings_button.setVisible(not self.daily.source_enabled and not is_settings)
        self.settings_button.setEnabled(not is_settings)
        is_daily = self.daily.source_enabled and (page is self.daily or (is_settings and self._from_daily_settings))
        (self.daily_tab if is_daily else self.studio_tab).setChecked(True)
        self.crumb.setText("设置" if is_settings else "" if is_daily else self._studio_crumb)
        self.btn_back.setText("← 返回每日推荐" if is_settings and is_daily else
                              "← 返回字幕工房" if is_settings else "← 返回首页")
        self.btn_back.setVisible(is_settings or (not is_daily and self.stack.currentIndex() != 0))

    def go_studio(self):
        self.pages.setCurrentWidget(self.stack)
        self._update_route()

    def go_daily(self):
        if not self.daily.source_enabled:
            self.go_studio()
            return
        self.pages.setCurrentWidget(self.daily)
        self._update_route()
        self.daily.activate()

    def _external_source_changed(self):
        self.daily.settings_changed()
        if not self.daily.source_enabled and self.pages.currentWidget() is self.daily:
            self.go_studio()
        else:
            self._update_route()

    def go_home(self):
        if self.pages.currentWidget() is self.settings:
            (self.go_daily if self._from_daily_settings else self.go_studio)()
            return
        self.home.refresh()
        self._show(0)

    def go_audio(self):
        miss = settings.missing_models()
        if miss:
            r = QMessageBox.question(
                self, "模型还没配好",
                "检测到 %d 个模型路径无效：\n%s\n\n"
                "不配模型可以跑完「纠错 / 术语 / 门禁」这些不调模型的阶段，"
                "但识别和翻译会失败。要先设置吗？"
                % (len(miss), "\n".join("· " + m[1] for m in miss)),
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if r == QMessageBox.Yes:
                self.go_settings()
                return False
        self.script.reset()
        self._show(1, "新建字幕 · 第 1 步 / 共 3 步")
        return True

    def go_audio_with_paths(self, paths):
        if self.go_audio():
            self.audio.on_drop(paths)

    def go_script(self, info):
        self.job.update(info)
        self.script.project = info.get("project", "")
        self._show(2, "新建字幕 · 第 2 步 / 共 3 步")

    def on_script_done(self, script_dir):
        if script_dir == "__back__":
            self._show(1, "新建字幕 · 第 1 步 / 共 3 步")
            return
        cfg = settings.load_app()
        dev, compute = R.detect_device()
        job = {
            "source": self.job["source"],
            "project": self.job["project"],
            "script_dir": script_dir,
            "minutes": self.job.get("minutes", 10),
            "n_files": self.job.get("n_files", 1),
            "out_dir": cfg["prod_dir"],
            "device": dev,
            "compute": compute,
            "rate01": cfg.get("rate_01", 0.18),
            "rate03": cfg.get("rate_03", 0.12),
            "tail": cfg.get("fixed_tail_sec", 54.0),
            "note": "studio",
        }
        self.job["job"] = job
        self._show(3, "新建字幕 · 第 3 步 / 共 3 步")
        self.run_page.start(job)

    def on_run_finished(self, ok, run_id, msg, lrc_dir):
        self._last_run = run_id
        self._last_error = "" if ok else msg
        self.done.show_result(ok, run_id, msg, lrc_dir,
                              self.job.get("project", ""), self.job.get("source", ""))
        self._show(4, "完成")
        self.home.refresh()
        if ok:
            self.toast.hide()
        else:
            self.toast.set_text("运行失败 · 可以导出日志给开发者", "导出日志")
            self.toast.popup()

    def export_diag(self):
        try:
            text = diagnose.build(run_id=getattr(self, "_last_run", ""),
                                  error=getattr(self, "_last_error", ""),
                                  logs=self.run_page.logs,
                                  job=getattr(self, "job", None))
            p = diagnose.save(text)
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return
        self.toast.set_text("日志已保存", "打开所在文件夹")
        self.toast.action.disconnect()
        self.toast.action.connect(lambda: Wd.open_path(p))
        QMessageBox.information(
            self, "已导出",
            "诊断日志已保存到：\n%s\n\n直接把这个文件发给开发者即可。" % p)

    def go_feedback(self):
        self.feedback.reload()
        self._show(5, "反馈日志")

    def go_store(self):
        self.store.reload()
        self._show(6, "ASR 暂存管理")

    def go_settings(self, daily=False):
        self._from_daily_settings = daily
        self.pages.setCurrentWidget(self.settings)
        self._update_route()
        if daily:
            QTimer.singleShot(0, self.settings.reveal_daily)
        else:
            self.settings.scroll.verticalScrollBar().setValue(0)

    def _open_global_settings(self):
        self.go_settings(daily=self.pages.currentWidget() is self.daily)

    def resizeEvent(self, e):
        super(MainWindow, self).resizeEvent(e)
        if hasattr(self, "toast"):
            self.toast.reposition()

    def _show_update_notes(self):
        p = os.path.join(settings.ROOT, "data", "update_pending.json")
        if not os.path.exists(p):
            return
        try:
            d = json.load(open(p, encoding="utf-8"))
            os.remove(p)
        except Exception:
            return
        T.show_notes_dialog(
            self, "已更新到 %s" % d.get("to", ""),
            "OnseiCraft 已从 %s 更新到 %s。\n本次更新内容：" % (
                d.get("from", "?"), d.get("to", "?")),
            d.get("notes", ""), ok_text="知道了")

    def closeEvent(self, e):
        if self.run_page.runner and self.run_page.runner.isRunning():
            r = QMessageBox.question(
                self, "还在生成中",
                "管线还在跑。现在退出会中断这次运行（已完成的阶段会保留，下次可续跑）。确定退出？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.run_page.runner.stop()
            self.run_page.runner.wait(5000)
        self.daily.cancel()
        self.settings.daily.jobs.cancel()
        e.accept()
