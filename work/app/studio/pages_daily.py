"""Daily Picks widgets, local settings and page lifecycle."""
from datetime import date
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QTimer, QUrl, Signal, QVariantAnimation
from PySide6.QtGui import (QColor, QDesktopServices, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap,
                          QStandardItem, QStandardItemModel, QTextLayout)
from PySide6.QtWidgets import (QApplication, QCheckBox, QCompleter, QDialog,
                               QDialogButtonBox, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QPlainTextEdit,
                               QPushButton, QSizePolicy, QStackedWidget, QToolButton, QToolTip, QVBoxLayout, QWidget)

from . import daily_picks as picks, settings, theme
from .daily_http import Background, HttpTransport, fetch_cover
from .pages_wizard import Page

PREVIEW_PREFS = ("cover_blur", "protect_card_text")


def cache_root():
    return Path(settings.ROOT) / "data" / "daily_picks"


def load_config():
    try:
        raw = picks.read_json(cache_root() / "settings.json", {})
        # Previous releases persisted implicit defaults along with edited preferences.
        if isinstance(raw, dict) and raw.get("source_confirmed") is not True:
            raw.update(web_base="", api_bases=[], username="", token="", source_confirmed=False)
        return picks.configuration(raw)
    except picks.PicksError:
        return picks.configuration()


def save_config(cfg):
    picks.save_json(cache_root() / "settings.json", cfg)


def plain_label(text="", name=""):
    label = QLabel(text)
    label.setTextFormat(Qt.PlainText)
    if name:
        label.setObjectName(name)
    return label


def clear_grid(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()


def cover_mode_control(mode):
    combo = theme.LightComboBox()
    combo.setAccessibleName("安全预览")
    for key, label in picks.COVER_BLUR_MODES.items():
        combo.addItem(label, key)
    combo.setCurrentIndex(combo.findData(mode))
    return combo


class _BlacklistEditor(QWidget):
    def __init__(self, placeholder):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.input = QLineEdit()
        self.input.setObjectName("DailyFilterInput")
        theme.daily_palette(self.input)
        self.input.setPlaceholderText(placeholder)
        self.input.returnPressed.connect(self.add_pending)
        self.input.textEdited.connect(self._comma)
        layout.addWidget(self.input)
        self.grid = QGridLayout()
        self.grid.setSpacing(6)
        self.grid.setColumnStretch(4, 1)
        layout.addLayout(self.grid)
        self.names = []

    def _comma(self, value):
        if len(picks.split_names(value)) > 1:
            self.add_pending()

    def all_names(self):
        return picks.blacklist_names([*self.names, *picks.split_names(self.input.text())])

    def add_pending(self):
        self.set_names(self.all_names())

    def add_suggestion(self, name):
        self.set_names([*self.names, name])

        def clear_completion():
            if self.input.text() == name:
                self.input.clear()

        # The native line edit may insert the completed text after keyboard activation.
        QTimer.singleShot(0, self, clear_completion)

    def set_names(self, names):
        self.input.clear()
        self.names = picks.blacklist_names(names)
        self._render()

    def _remove(self, name):
        self.names.remove(name)
        self._render()

    def _render(self):
        clear_grid(self.grid)
        for index, name in enumerate(self.names):
            button = QPushButton(QFontMetrics(self.font()).elidedText(name, Qt.ElideRight, 116) + "  ×")
            button.setObjectName("DailyChip")
            button.setToolTip("移除 " + name)
            button.setAccessibleName("移除 " + name)
            button.clicked.connect(lambda checked=False, value=name: self._remove(value))
            self.grid.addWidget(button, index // 4, index % 4, Qt.AlignLeft)


class _TagCompleter(QCompleter):
    def pathFromIndex(self, index):
        return index.data(Qt.UserRole) or super().pathFromIndex(index)


class DailySettings(QFrame):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("CardFlat")
        self.jobs = Background(1, self)
        self.cfg = load_config()
        self.confirm_source = False
        form = QGridLayout(self)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        form.setColumnStretch(1, 1)

        self.mode = theme.LightComboBox()
        self.mode.addItem("粘贴 jwt-token", "token")
        self.mode.addItem("账号和密码", "password")
        self.mode.setCurrentIndex(self.mode.findData(self.cfg["auth_mode"]))
        form.addWidget(QLabel("鉴权方式"), 0, 0)
        form.addWidget(self.mode, 0, 1)

        self.account_row = QWidget()
        accounts = QHBoxLayout(self.account_row)
        accounts.setContentsMargins(0, 0, 0, 0)
        self.username = QLineEdit(self.cfg["username"])
        self.username.setPlaceholderText("账号")
        self.password = QLineEdit()
        self.password.setPlaceholderText("密码")
        self.password.setEchoMode(QLineEdit.Password)
        self.login_button = QPushButton("登录")
        self.login_button.clicked.connect(self._login)
        self.password.returnPressed.connect(self._login)
        accounts.addWidget(self.username, 1)
        accounts.addWidget(self.password, 1)
        accounts.addWidget(self.login_button)
        form.addWidget(self.account_row, 1, 1)

        self.token = QLineEdit(self.cfg["token"])
        self.token.setPlaceholderText("粘贴浏览器中的 jwt-token")
        self.token.setEchoMode(QLineEdit.Password)
        form.addWidget(self.token, 2, 1)
        self.auth_status = plain_label("", "Muted")
        self.auth_status.setWordWrap(True)
        form.addWidget(self.auth_status, 3, 1)
        logout = QPushButton("清除登录")
        logout.setObjectName("Ghost")
        logout.clicked.connect(self._logout)
        form.addWidget(logout, 3, 2)

        self.mirrors = QPlainTextEdit("\n".join(self.cfg["api_bases"]))
        self.mirrors.setPlaceholderText("https://api.example.com")
        self.mirrors.setToolTip("选填，每行一个 HTTPS 地址。留空时从主站地址按规则探测。")
        self.mirrors.setFixedHeight(78)
        self.web = QLineEdit(self.cfg["web_base"])
        self.web.setPlaceholderText("https://your-site.example")
        self.proxy = QLineEdit(self.cfg["proxy"])
        self.proxy.setPlaceholderText("http://proxy.example:8080")
        self.proxy.setToolTip("留空使用系统代理。也可填写 SOCKS5 代理。")
        for row, label, widget in ((4, "主站地址", self.web), (5, "API 地址列表", self.mirrors),
                                   (6, "网络代理", self.proxy)):
            widget.setObjectName("DailyFilterInput" if isinstance(widget, QLineEdit) else "SourceTextEdit")
            theme.daily_palette(widget)
            form.addWidget(QLabel(label), row, 0, Qt.AlignTop)
            form.addWidget(widget, row, 1, 1, 2)

        share = QHBoxLayout()
        for label, handler in (("导入源配置", self._import_source), ("导出源配置", self._export_source),
                               ("清空源配置", self._clear_source)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            share.addWidget(button)
        share.addStretch()
        form.addLayout(share, 7, 1, 1, 2)
        self.source_status = plain_label("", "Muted")
        self.source_status.setWordWrap(True)
        form.addWidget(self.source_status, 8, 1, 1, 2)

        self.age_buttons = {}
        age_bar = QHBoxLayout()
        age_bar.setSpacing(6)
        for age, label in picks.AGE_LABELS.items():
            button = QPushButton(label)
            button.setObjectName("DailyAgeOption")
            button.setProperty("age", age)
            button.setCheckable(True)
            button.setChecked(age in self.cfg["allowed_ages"])
            button.clicked.connect(self._age_clicked)
            age_bar.addWidget(button)
            self.age_buttons[age] = button
        age_bar.addStretch()
        form.addWidget(QLabel("年龄分级筛选"), 9, 0)
        form.addLayout(age_bar, 9, 1, 1, 2)
        self.age_hint = plain_label("至少保留一个分级。", "Muted")
        self.age_hint.hide()
        form.addWidget(self.age_hint, 10, 1, 1, 2)
        self.tag_editor = _BlacklistEditor("输入中文或日文 Tag，回车添加")
        form.addWidget(QLabel("题材 Tag 黑名单"), 11, 0, Qt.AlignTop)
        form.addWidget(self.tag_editor, 11, 1, 1, 2)
        self.tag_editor.set_names(self.cfg["blacklist"])
        self.tag_model = QStandardItemModel(self)
        self.tag_completer = _TagCompleter(self.tag_model, self.tag_editor.input)
        self.tag_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.tag_completer.setFilterMode(Qt.MatchContains)
        self.tag_completer.setMaxVisibleItems(7)
        popup = self.tag_completer.popup()
        popup.setObjectName("DailyMenuList")
        theme.daily_palette(popup)
        self.tag_editor.input.setCompleter(self.tag_completer)
        self.tag_completer.activated[str].connect(self.tag_editor.add_suggestion)
        self.tag_catalogue_attempted = False
        self.tag_catalogue_button = QPushButton("加载站内标签")
        self.tag_catalogue_button.clicked.connect(self._load_tag_catalogue)
        self.tag_editor.input.textEdited.connect(self._suggest_on_edit)
        tag_tools = QHBoxLayout()
        tag_tools.addWidget(self.tag_catalogue_button)
        self.tag_status = plain_label("", "Muted")
        tag_tools.addWidget(self.tag_status, 1)
        form.addLayout(tag_tools, 12, 1, 1, 2)
        self._restore_tag_catalogue()
        self.title_editor = _BlacklistEditor("输入标题关键词，回车或逗号添加")
        self.title_editor.set_names(self.cfg["title_blacklist"])
        form.addWidget(QLabel("标题关键词屏蔽"), 13, 0, Qt.AlignTop)
        form.addWidget(self.title_editor, 13, 1, 1, 2)
        self.filter_library = QCheckBox("同时过滤「收藏与歌单重温」")
        self.filter_library.setChecked(self.cfg["filter_library"])
        form.addWidget(self.filter_library, 14, 1, 1, 2)
        self.cover_mode = cover_mode_control(self.cfg["cover_blur"])
        form.addWidget(QLabel("安全预览"), 15, 0)
        form.addWidget(self.cover_mode, 15, 1, Qt.AlignLeft)
        self.protect_card_text = QCheckBox("同时隐藏标题与标签")
        self.protect_card_text.setChecked(self.cfg["protect_card_text"])
        form.addWidget(self.protect_card_text, 16, 1, 1, 2)
        self.mode.currentIndexChanged.connect(self._show_auth_mode)
        self._show_auth_mode()
        self._set_auth_status()
        self._set_source_status()

    def _source_fields(self):
        return self.web.text(), self.mirrors.toPlainText().splitlines()

    def _set_source_status(self):
        if picks.has_source(self.cfg):
            self.source_status.setText("外部源已启用。")
        else:
            self.source_status.setText("保存有效地址后即可使用每日推荐。")

    def _import_source(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("导入源配置")
        dialog.resize(540, 250)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit()
        editor.setObjectName("SourceTextEdit")
        editor.setPlaceholderText('粘贴 Base64 配置串或 JSON，例如\n'
                                  '{"web_base":"https://your-site.example","api_bases":[]}')
        theme.daily_palette(editor)
        layout.addWidget(editor)
        error = plain_label("", "Muted")
        layout.addWidget(error)
        buttons = QDialogButtonBox()
        apply_button = buttons.addButton("导入", QDialogButtonBox.AcceptRole)
        apply_button.setObjectName("Primary")
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def apply():
            try:
                addresses = picks.decode_source(editor.toPlainText())
            except picks.PicksError as exc:
                error.setText(str(exc))
                return
            self.web.setText(addresses["web_base"])
            self.mirrors.setPlainText("\n".join(addresses["api_bases"]))
            self.confirm_source = True
            self.source_status.setText("地址已回填，保存后生效。")
            dialog.accept()

        buttons.accepted.connect(apply)
        editor.setFocus()
        dialog.exec()
        dialog.deleteLater()

    def _export_source(self):
        try:
            value = picks.encode_source(*self._source_fields())
        except picks.PicksError as exc:
            self.source_status.setText(str(exc))
            return
        QApplication.clipboard().setText(value)
        self.source_status.setText("源配置串已复制，仅包含地址。")

    def _clear_source(self):
        cfg = dict(load_config(), web_base="", api_bases=[], source_confirmed=False,
                   username="", token="", auth_mode="token")
        try:
            self._persist(cfg, force=True)
        except OSError:
            self.source_status.setText("无法清空本地源配置。")
            return
        self.jobs.reset()
        self.login_button.setEnabled(True)
        self.web.clear()
        self.mirrors.clear()
        self.username.clear()
        self.password.clear()
        self.mode.setCurrentIndex(self.mode.findData(cfg["auth_mode"]))
        self.source_status.setText("已清空源地址和本地登录信息。")

    def _show_auth_mode(self):
        password = self.mode.currentData() == "password"
        self.token.setVisible(not password)
        self.account_row.setVisible(password)

    def _set_auth_status(self):
        status = "已在本机保存 JWT" if self.cfg["token"] else "未登录"
        self.auth_status.setText(status)

    def _age_clicked(self, checked):
        refused = not checked and not any(button.isChecked() for button in self.age_buttons.values())
        if refused:
            self.sender().setChecked(True)
        self.age_hint.setVisible(refused)

    def _tag_cache(self, cfg):
        return picks.DailyCache(cache_root(), dict(cfg, token="")).folder / "tag_catalogue.json"

    def _restore_tag_catalogue(self):
        self.tag_catalogue_attempted = False
        enabled = picks.has_source(self.cfg)
        self.tag_catalogue_button.setEnabled(enabled)
        self._set_tag_catalogue(picks.read_json(self._tag_cache(self.cfg), {}) if enabled else {})

    def _set_tag_catalogue(self, catalogue):
        self.tag_model.clear()
        rows = catalogue.get("names", []) if isinstance(catalogue, dict) else []
        for pair in rows if isinstance(rows, list) else []:
            if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(name, str) for name in pair):
                continue
            raw, zh = pair
            if raw:
                label = f"{zh}  ·  {raw}" if zh and zh != raw else raw
                item = QStandardItem(label)
                item.setData(raw, Qt.UserRole)
                self.tag_model.appendRow(item)
        count = self.tag_model.rowCount()
        self.tag_catalogue_button.setText("刷新站内标签" if count else "加载站内标签")
        source = "公开作品标签" if isinstance(catalogue, dict) and catalogue.get("source") == "works" else "站内标签目录"
        self.tag_status.setText(f"{source} · 已缓存 {count} 个" if count else "")

    def _suggest_on_edit(self, text):
        if text.strip() and not self.tag_model.rowCount() and not self.tag_catalogue_attempted:
            self._load_tag_catalogue()

    def _load_tag_catalogue(self):
        if not picks.has_source(self.cfg) or not self.tag_catalogue_button.isEnabled():
            return
        cfg = self.cfg
        path = self._tag_cache(cfg)
        self.tag_catalogue_attempted = True
        self.tag_catalogue_button.setEnabled(False)
        self.tag_status.setText("正在加载站内标签…")

        def run(stop):
            client = picks.KikoeruClient(cfg, HttpTransport(cfg["proxy"], stop))
            catalogue = client.tag_catalogue()
            if catalogue["names"]:
                picks.save_json(path, catalogue)
            return catalogue

        def done(catalogue, error):
            self.tag_catalogue_button.setEnabled(True)
            if path != self._tag_cache(self.cfg):
                return
            if error or not catalogue or not catalogue["names"]:
                self.tag_status.setText("标签目录暂不可用，可手动输入")
                return
            self._set_tag_catalogue(catalogue)
            editor = self.tag_editor.input
            if editor.hasFocus() and editor.text().strip():
                self.tag_completer.setCompletionPrefix(editor.text())
                if self.tag_completer.completionCount():
                    self.tag_completer.complete()

        self.jobs.start(run, done)

    def reload_blacklist(self):
        previous = self.cfg["blacklist"]
        self.cfg = load_config()
        added = [name for name in self.cfg["blacklist"] if name not in previous]
        self.tag_editor.set_names([*self.tag_editor.all_names(), *added])

    def _values(self):
        source = picks.source_addresses(*self._source_fields())
        changed = source != {key: self.cfg[key] for key in source}
        token = self.token.text() if self.mode.currentData() == "token" else self.cfg["token"]
        if changed and token == self.cfg["token"]:
            token = ""
        return picks.configuration({
            **source, "proxy": self.proxy.text(),
            "source_confirmed": self.cfg["source_confirmed"] or changed or self.confirm_source,
            "auth_mode": self.mode.currentData(), "username": self.username.text().strip(),
            "token": token,
            "blacklist": self.tag_editor.all_names(), "title_blacklist": self.title_editor.all_names(),
            "allowed_ages": [age for age, button in self.age_buttons.items() if button.isChecked()],
            "filter_library": self.filter_library.isChecked(),
            "cover_blur": self.cover_mode.currentData(),
            "protect_card_text": self.protect_card_text.isChecked(),
        })

    def _persist(self, cfg, *, force=False):
        new_catalogue = any(cfg[key] != self.cfg[key] for key in ("web_base", "api_bases", "source_confirmed"))
        if force or cfg != self.cfg:
            save_config(cfg)
            self.cfg = cfg
            self.changed.emit()
        self.token.setText(cfg["token"])
        self.tag_editor.set_names(cfg["blacklist"])
        self.title_editor.set_names(cfg["title_blacklist"])
        self.protect_card_text.setChecked(cfg["protect_card_text"])
        for age, button in self.age_buttons.items():
            button.setChecked(age in cfg["allowed_ages"])
        self.age_hint.hide()
        if new_catalogue:
            self.jobs.reset()
            self.login_button.setEnabled(True)
            self._restore_tag_catalogue()
        self.confirm_source = False
        self._set_auth_status()
        self._set_source_status()

    def reload_cover_mode(self, mode):
        self.cfg["cover_blur"] = mode
        self.cover_mode.setCurrentIndex(self.cover_mode.findData(mode))

    def save(self):
        try:
            self._persist(self._values())
        except (picks.PicksError, OSError) as exc:
            self.auth_status.setText(str(exc) if isinstance(exc, picks.PicksError) else "无法保存本地设置。")
            self.auth_status.setFocus()
            return False
        return True

    def _login(self):
        if not self.login_button.isEnabled():
            return
        try:
            cfg = picks.configuration(dict(self._values(), source_confirmed=True))
        except picks.PicksError as exc:
            self.auth_status.setText(str(exc))
            return
        password = self.password.text()
        if not picks.has_source(cfg):
            self.auth_status.setText("请先填写外部源地址。")
            return
        if not cfg["username"] or not password:
            self.auth_status.setText("请输入账号和密码。")
            return
        self.login_button.setEnabled(False)
        self.auth_status.setText("正在登录…")
        self.password.clear()

        def request(stop):
            client = picks.KikoeruClient(cfg, HttpTransport(cfg["proxy"], stop))
            return client.login(cfg["username"], password)

        def done(token, error):
            self.login_button.setEnabled(True)
            if error:
                self.auth_status.setText(error)
                return
            try:
                current = self._values()
                if any(current[key] != cfg[key] for key in ("web_base", "api_bases", "username", "auth_mode")):
                    self.auth_status.setText("源地址或账号已变更，请在当前设置下重新登录。")
                    return
                self._persist(dict(current, token=token, auth_mode="password", source_confirmed=True))
                self.mode.setCurrentIndex(self.mode.findData("password"))
            except (OSError, picks.PicksError):
                self.auth_status.setText("登录成功，当前设置无法保存，请检查地址后重试。")

        self.jobs.start(request, done)

    def _logout(self):
        if not self.login_button.isEnabled():
            return
        try:
            self._persist(dict(load_config(), token="", username=""))
            self.username.clear()
            self.password.clear()
        except OSError:
            self.auth_status.setText("无法清除本地登录。")


class _Title(QLabel):
    def __init__(self, title):
        super().__init__()
        self.setObjectName("DailyTitle")
        self.title = " ".join(title.split())
        self.masked = False
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedHeight(self.fontMetrics().lineSpacing() * 2 + 4)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def paintEvent(self, event):
        if self.masked:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#E3E9F1"))
                for row, width in enumerate((0.88, 0.61)):
                    painter.drawRoundedRect(QRectF(0, 4 + row * self.fontMetrics().lineSpacing(),
                                                   self.width() * width, 7), 3.5, 3.5)
            return
        layout = QTextLayout(self.title, self.font())
        layout.beginLayout()
        line = layout.createLine()
        if not line.isValid():
            layout.endLayout()
            return
        line.setLineWidth(self.width())
        layout.endLayout()
        metrics = self.fontMetrics()
        # Qt positions are UTF-16 offsets. The first line is drawn by Qt itself.
        tail = self.title.encode("utf-16-le")[line.textLength() * 2:].decode("utf-16-le", "replace")
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            line.draw(painter, QPointF(0, 0))
            painter.drawText(0, metrics.ascent() + metrics.lineSpacing(),
                             metrics.elidedText(tail.strip(), Qt.ElideRight, self.width()))

    def set_masked(self, masked):
        self.masked = masked
        self.setToolTip("" if masked else self.title)
        self.setAccessibleName("标题已隐藏" if masked else self.title)
        self.update()


class _Cover(QLabel):
    def __init__(self):
        super().__init__()
        self.image = QPixmap()
        self.blurred = QPixmap()
        self.pending = True
        self.masked = False
        self.preview = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedHeight(128)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)

    def set_image(self, images):
        self.pending = False
        if images is not None:
            original, blurred = images
            self.image = QPixmap.fromImage(original)
            self.blurred = QPixmap.fromImage(blurred)
        self.update()

    def set_preview(self, value):
        self.preview = value
        self.update()

    def _draw_cover(self, painter, pixmap):
        width, height = pixmap.width(), pixmap.height()
        scale = max(self.width() / width, self.height() / height)
        crop_w, crop_h = self.width() / scale, self.height() / scale
        painter.drawPixmap(QRectF(self.rect()), pixmap,
                           QRectF((width - crop_w) / 2, (height - crop_h) / 2, crop_w, crop_h))

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.rect()), 8, 8)
            painter.setClipPath(clip)
            if not self.image.isNull():
                painter.fillRect(self.rect(), QColor(theme.CARD_ALT))
                if not self.masked or self.preview == 1.0:
                    self._draw_cover(painter, self.image)
                    return
                if not self.blurred.isNull():
                    self._draw_cover(painter, self.blurred)
                painter.fillRect(self.rect(), QColor(248, 250, 252, 38))
                if self.preview > 0:
                    painter.setOpacity(self.preview)
                    self._draw_cover(painter, self.image)
                painter.setOpacity(1.0 - self.preview)
                painter.translate(self.width() - 29, 7)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 255, 255, 166))
                painter.drawEllipse(QRectF(0, 0, 22, 22))
                eye = QPainterPath(QPointF(5, 9))
                eye.quadTo(11, 15, 17, 9)
                for x, dx in ((7, -1), (11, 0), (15, 1)):
                    y = 11 if dx else 12
                    eye.moveTo(x, y)
                    eye.lineTo(x + dx, y + 2)
                painter.setPen(QPen(QColor("#475569"), 1.2, Qt.SolidLine, Qt.RoundCap))
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(eye)
            else:
                painter.fillRect(self.rect(), QColor(theme.CARD_ALT))
                if self.pending:
                    painter.fillRect(self.width() // 3, self.height() // 2 - 3,
                                     self.width() // 3, 6, QColor(theme.BORDER_STRONG))
                else:
                    painter.setPen(QColor(theme.MUTED))
                    painter.drawText(self.rect(), Qt.AlignCenter, "暂无封面")


class _WorkCard(QFrame):
    def __init__(self, work, web, copy_notice, blacklist, cover_mode="adult", protect_card_text=True):
        super().__init__()
        self.sid = str(work["source_id"])
        self.url = QUrl(web + "/work/" + self.sid) if web else None
        self.setObjectName("DailyCard")
        if self.url:
            self.setCursor(Qt.PointingHandCursor)
            self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 15)
        layout.setSpacing(5)
        ages = picks.age_options(work)
        self.adult = ages == {"adult"}
        self.cover = _Cover()
        layout.addWidget(self.cover)
        code = QToolButton()
        code.setObjectName("DailyRJ")
        code.setText(self.sid)
        code.setToolTip("复制作品号")
        code.clicked.connect(lambda: (QApplication.clipboard().setText(self.sid),
                                      copy_notice(f"已复制 {self.sid}")))
        info = QHBoxLayout()
        info.setSpacing(4)
        info.addWidget(code)
        info.addStretch()
        age = next(iter(ages)) if len(ages) == 1 else ""
        age_label = picks.AGE_LABELS.get(age, "分级未知" if ages == picks.AGE_LEVELS else "非 R18")
        badge = plain_label(age_label, "DailyAgeBadge")
        badge.setProperty("age", age)
        badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        info.addWidget(badge)
        layout.addLayout(info)
        self.reason = str(work.get("reason", ""))
        self.reason_label = plain_label("", "CardTag")
        self.reason_label.setFixedHeight(23)
        layout.addWidget(self.reason_label, 0, Qt.AlignLeft)
        self.title = _Title(str(work["title"]))
        layout.addWidget(self.title)
        voices = "、".join(picks.voice_names(work)) or "未标注声优"
        voice = plain_label(QFontMetrics(self.font()).elidedText(voices, Qt.ElideRight, 145), "Muted")
        voice.setToolTip(voices)
        voice.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        voice.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(voice)
        self.tags = []
        tags = QWidget()
        tags_layout = QGridLayout(tags)
        tags_layout.setContentsMargins(0, 0, 0, 0)
        tags_layout.setSpacing(4)
        tags_layout.setColumnStretch(0, 1)
        tags_layout.setColumnStretch(1, 1)
        tags_layout.setRowStretch(2, 1)
        for index, (raw, localized) in enumerate(list(picks.tags(work))[:4]):
            name = localized or raw
            label = plain_label(QFontMetrics(self.font()).elidedText(name, Qt.ElideRight, 63), "DailyTag")
            label.setToolTip(name)
            label.setFixedHeight(21)
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            label.setContextMenuPolicy(Qt.CustomContextMenu)
            label.customContextMenuRequested.connect(
                lambda point, tag=raw or localized, widget=label: self._tag_menu(widget, point, tag, blacklist))
            tags_layout.addWidget(label, index // 2, index % 2)
            self.tags.append((label, label.text(), name))
        placeholders = QWidget()
        placeholders_layout = QGridLayout(placeholders)
        placeholders_layout.setContentsMargins(0, 0, 0, 0)
        placeholders_layout.setSpacing(4)
        placeholders_layout.setRowStretch(2, 1)
        placeholders_layout.setColumnStretch(2, 1)
        for index, width in enumerate((47, 39, 55)):
            pill = QFrame()
            pill.setObjectName("DailyTagPlaceholder")
            pill.setFixedSize(width, 19)
            placeholders_layout.addWidget(pill, index // 2, index % 2)
        self.tag_box = QStackedWidget()
        self.tag_box.setFixedHeight(46)
        self.tag_box.addWidget(tags)
        self.tag_box.addWidget(placeholders)
        layout.addWidget(self.tag_box)

        self.revealed = False
        self.dwell = QTimer(self)
        self.dwell.setSingleShot(True)
        self.dwell.setTimerType(Qt.PreciseTimer)
        self.dwell.setInterval(180)
        self.dwell.timeout.connect(self._reveal)
        self.fade = QVariantAnimation(self)
        self.fade.setStartValue(0.0)
        self.fade.setEndValue(1.0)
        self.fade.setDuration(180)
        self.fade.setEasingCurve(QEasingCurve.InOutQuad)
        self.fade.valueChanged.connect(self.cover.set_preview)
        self.shadow = QGraphicsDropShadowEffect(self)
        self.shadow.setBlurRadius(12)
        self.shadow.setOffset(0, 2)
        self.shadow.setColor(QColor(157, 74, 120, 42))
        self.shadow.setEnabled(False)
        self.setGraphicsEffect(self.shadow)
        self.fade.finished.connect(lambda: self.shadow.setEnabled(self.revealed))
        self.set_mode(cover_mode, protect_card_text)

    def set_mode(self, mode, protect_card_text):
        self.cover.masked = mode == "all" or (mode == "adult" and self.adult)
        self.protect_card_text = protect_card_text
        self._conceal()

    def _update_text(self):
        masked = self.cover.masked and self.protect_card_text and not self.revealed
        self.title.set_masked(masked)
        self.setAccessibleName(self.sid if masked else self.title.title)
        reason = self.reason
        if masked and reason.startswith("偏好标签 · "):
            reason = "偏好推荐"
        self.reason_label.setText(QFontMetrics(self.font()).elidedText(reason, Qt.ElideRight, 140))
        self.reason_label.setToolTip(reason)
        for label, text, name in self.tags:
            label.setText("" if masked else text)
            label.setToolTip("" if masked else name)
        self.tag_box.setCurrentIndex(int(masked))

    def _conceal(self):
        self.dwell.stop()
        self.fade.stop()
        self.shadow.setEnabled(False)
        self.cover.set_preview(0.0)
        if self.revealed:
            QToolTip.hideText()
        self._set_revealed(False)

    def _set_revealed(self, revealed):
        self.revealed = revealed
        self._update_text()
        if self.property("preview") != revealed:
            self.setProperty("preview", revealed)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def _reveal(self):
        if self.cover.masked and self.underMouse() and self.isVisible():
            self._set_revealed(True)
            self.fade.start()

    def enterEvent(self, event):
        if self.cover.masked:
            self.dwell.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.interrupt_preview()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self.interrupt_preview()
        super().hideEvent(event)

    def interrupt_preview(self):
        if self.dwell.isActive() or self.revealed:
            self._conceal()

    def _tag_menu(self, widget, point, tag, blacklist):
        if self.title.masked:
            return
        menu = QMenu(widget)
        menu.setObjectName("DailyTagMenu")
        theme.daily_palette(menu)
        action = menu.addAction("屏蔽此 Tag")
        action.triggered.connect(lambda: blacklist(tag))
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(widget.mapToGlobal(point))

    def mouseReleaseEvent(self, event):
        if self.url and event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            QDesktopServices.openUrl(self.url)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.url and event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            QDesktopServices.openUrl(self.url)
            event.accept()
        else:
            super().keyPressEvent(event)


class DailyPage(Page):
    open_settings = Signal()
    blacklist_changed = Signal()
    cover_mode_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent=parent)
        margins = self.lay.contentsMargins()
        self.lay.setContentsMargins(margins.left(), 4, margins.right(), 44)
        self.jobs = Background(1, self)
        self.covers = Background(4, self)
        self.cfg = load_config()
        self.result = None
        self.running = False
        self.pending = None
        self.columns = 0
        self.cover_generation = 0
        self.cards = {"inside": [], "outside": []}
        self.notice = plain_label("", "Muted")
        self.notice.setWordWrap(True)
        self.tip = plain_label("", "Muted")
        self.tip.hide()
        self.clear_tip = QTimer(self)
        self.clear_tip.setSingleShot(True)
        self.clear_tip.timeout.connect(self.tip.hide)

        top = QHBoxLayout()
        top.setContentsMargins(margins.left(), margins.top(), margins.right(), 10)
        heading = QVBoxLayout()
        heading.setSpacing(3)
        heading.addWidget(plain_label("每日推荐", "H1"))
        self.summary = plain_label("", "Muted")
        heading.addWidget(self.summary)
        top.addLayout(heading, 1)
        filter_button = QPushButton("筛选设置")
        filter_button.setObjectName("Ghost")
        filter_button.clicked.connect(self.open_settings.emit)
        top.addWidget(filter_button)
        self.cover_mode = cover_mode_control(self.cfg["cover_blur"])
        self.cover_mode.activated.connect(self._change_cover_mode)
        top.addWidget(self.cover_mode)
        self.refresh_button = QPushButton("换一批")
        self.refresh_button.clicked.connect(lambda: self._request("refresh"))
        self.sync_button = QPushButton("同步收藏库")
        self.sync_button.setObjectName("Primary")
        self.sync_button.clicked.connect(lambda: self._request("sync"))
        top.addWidget(self.refresh_button)
        top.addWidget(self.sync_button)
        self.outer.insertLayout(0, top)
        self.add(self.notice)
        self.add(self.tip)

        self.add(plain_label("01 · 收藏与歌单重温", "H2"))
        self.sign_in = QFrame()
        self.sign_in.setObjectName("CardFlat")
        login = QHBoxLayout(self.sign_in)
        login.addWidget(plain_label("登录外部音声库后，即可从收藏与歌单中重温作品。", "Muted"), 1)
        configure = QPushButton("前往设置")
        configure.clicked.connect(self.open_settings.emit)
        login.addWidget(configure)
        self.add(self.sign_in)
        self.inside_status = plain_label("", "Muted")
        self.add(self.inside_status)
        self.inside_grid = self._new_grid()

        self.add(plain_label("02 · 站内发现 · 偏好 + 高分盲盒", "H2"))
        self.outside_status = plain_label("", "Muted")
        self.add(self.outside_status)
        self.outside_grid = self._new_grid()
        self.add_stretch()
        self.scroll.viewport().installEventFilter(self)
        self.scroll.verticalScrollBar().valueChanged.connect(self._interrupt_previews)
        self._render()

        self.clock = QTimer(self)
        self.clock.setInterval(15000)
        self.clock.timeout.connect(self._check_date)
        self.clock.start()

    def _new_grid(self):
        grid = QGridLayout()
        grid.setSpacing(10)
        self.lay.addLayout(grid)
        return grid

    def activate(self):
        self._request("open")

    @property
    def source_enabled(self):
        return picks.has_source(self.cfg)

    def _check_date(self):
        if self.isVisible() and not self.running and self.result and self.result["day"] != date.today().isoformat():
            self._request("open")

    def settings_changed(self):
        cfg = load_config()
        if cfg == self.cfg:
            return
        if all(cfg[key] == self.cfg[key] for key in cfg if key not in PREVIEW_PREFS):
            self.cfg = cfg
            self._apply_cover_mode()
            return
        new_library = any(cfg[k] != self.cfg[k] for k in ("token", "web_base", "api_bases", "source_confirmed"))
        new_policy = picks.policy(cfg) != picks.policy(self.cfg)
        self.cfg = cfg
        self._apply_cover_mode()
        if new_library:
            self.jobs.reset()
            self.covers.reset()
            self.running = False
            self.pending = None
            self.result = None
        self._render()
        if self.isVisible() or (new_policy and (self.running or self.result or picks.DailyCache(cache_root(), cfg).current())):
            self._request("open" if new_library else "filter")

    def _request(self, mode):
        if not self.source_enabled:
            return
        if self.running:
            self.pending = mode
            return
        cfg = self.cfg
        if mode == "sync" and not cfg["token"]:
            self.open_settings.emit()
            return
        cache = picks.DailyCache(cache_root(), cfg)
        cached = cache.current()
        if mode == "open" and cached and cached.get("policy") == picks.policy(cfg):
            if self.result != cached:
                self.result = cached
                self._render()
            return
        self.running = True
        self.notice.setText("正在同步收藏与歌单…" if mode == "sync" else "正在准备今日推荐…")
        self.notice.show()
        self._buttons()

        def run(stop):
            client = picks.KikoeruClient(cfg, HttpTransport(cfg["proxy"], stop))
            return picks.load_picks(cache, client, cfg, mode)

        def done(result, error):
            self.running = False
            if all(cfg[key] == self.cfg[key] for key in cfg if key not in PREVIEW_PREFS):
                if result:
                    self.result = result
                self._render()
                if error:
                    self.notice.setText(error)
                    self.notice.show()
            self._buttons()
            if self.pending:
                pending, self.pending = self.pending, None
                self._request(pending)

        self.jobs.start(run, done)

    def _change_cover_mode(self, index):
        cfg = load_config()
        cfg["cover_blur"] = self.cover_mode.itemData(index)
        try:
            save_config(cfg)
        except OSError:
            self._apply_cover_mode()
            self._notify("安全预览设置保存失败")
            return
        self.settings_changed()
        self.cover_mode_changed.emit(cfg["cover_blur"])

    def _apply_cover_mode(self):
        mode = self.cfg["cover_blur"]
        self.cover_mode.setCurrentIndex(self.cover_mode.findData(mode))
        for group in self.cards.values():
            for card in group:
                card.set_mode(mode, self.cfg["protect_card_text"])

    def _interrupt_previews(self):
        for group in self.cards.values():
            for card in group:
                card.interrupt_preview()

    def _buttons(self):
        self.refresh_button.setEnabled(not self.running)
        self.sync_button.setEnabled(not self.running)
        self.sync_button.setToolTip("" if self.cfg["token"] else "前往设置登录")

    def _notify(self, message):
        self.tip.setText(message)
        self.tip.show()
        self.clear_tip.start(2600)

    def _blacklist(self, name):
        cfg = load_config()
        names = picks.blacklist_names([*cfg["blacklist"], name])
        if cfg["blacklist"] == names:
            self._notify("此标签已在黑名单")
            return
        cfg["blacklist"] = names
        try:
            save_config(cfg)
        except OSError:
            self._notify("黑名单保存失败")
            return
        self.blacklist_changed.emit()
        self.settings_changed()
        self._notify("已加入黑名单")

    def _render(self):
        data = self.result or {}
        today = date.today().isoformat()
        self.summary.setText(f"{data.get('day', today)}   ·   收藏/标记 {data.get('review_count', 0)} 部"
                             f"   ·   歌单 {data.get('playlist_count', 0)} 个")
        self.sign_in.setVisible(not self.cfg["token"])
        self.notice.setText("；".join(data.get("warnings", [])))
        self.notice.setVisible(bool(self.notice.text()))
        screening = picks.Screening(self.cfg)
        inside = [work for work in data.get("inside", []) if self.cfg["token"] and (
            not self.cfg["filter_library"] or not screening.rejects(work))]
        outside = [work for work in data.get("outside", []) if not screening.rejects(work)]
        self.inside_status.setVisible(bool(self.cfg["token"] and data and len(inside) < 5))
        self.inside_status.setText(f"符合条件的库内作品 {len(inside)} / 5 部")
        self.outside_status.setVisible(bool(data and len(outside) < 5))
        self.outside_status.setText(f"符合条件的站内作品 {len(outside)} / 5 部")
        self.cover_generation += 1
        generation = self.cover_generation
        self.covers.pool.clear()
        self.covers.pending.clear()
        for key, grid, works in (("inside", self.inside_grid, inside), ("outside", self.outside_grid, outside)):
            clear_grid(grid)
            self.cards[key] = []
            for work in works:
                card = _WorkCard(work, self.cfg["web_base"], self._notify, self._blacklist,
                                 self.cfg["cover_blur"], self.cfg["protect_card_text"])
                self.cards[key].append(card)
                url = work.get("mainCoverUrl")
                if url:
                    proxy = self.cfg["proxy"]

                    def delivered(image, error, cover=card.cover):
                        if generation == self.cover_generation:
                            cover.set_image(image)

                    self.covers.start(lambda stop, address=url, via=proxy: fetch_cover(
                        cache_root(), address, via, stop), delivered)
                else:
                    card.cover.set_image(None)
        self._arrange()
        self._buttons()

    def _column_count(self):
        margins = self.lay.contentsMargins()
        width = self.scroll.viewport().width() - margins.left() - margins.right()
        return max(2, min(5, (width + self.inside_grid.spacing()) // 180))

    def _arrange(self):
        self.columns = self._column_count()
        for key, grid in (("inside", self.inside_grid), ("outside", self.outside_grid)):
            for column in range(5):
                grid.setColumnStretch(column, int(column < self.columns))
            for index, card in enumerate(self.cards[key]):
                grid.removeWidget(card)
                grid.addWidget(card, index // self.columns, index % self.columns)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Resize and watched is self.scroll.viewport()
                and self.columns != self._column_count()):
            self._arrange()
        return super().eventFilter(watched, event)

    def cancel(self):
        self.jobs.cancel()
        self.covers.cancel()
