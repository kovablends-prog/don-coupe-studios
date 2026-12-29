"""PyQt6 main window for Don Coupé Studios."""
from __future__ import annotations

import json
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME
from .config import pictures_dir
from .engine import StudioError
from .ffmpeg_cmd import ASPECTS, BITRATES
from .qr import qr_image

STYLESHEET = """
QMainWindow, QWidget { background: #101014; color: #ece9e2; font-size: 10pt; }
QGroupBox { border: 1px solid #2c2c36; border-radius: 8px; margin-top: 12px; padding: 10px 8px 8px 8px; font-weight: bold; color: #e0a43a; }
QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
QLineEdit, QComboBox, QPlainTextEdit { background: #1a1a21; border: 1px solid #30303b; border-radius: 5px; padding: 5px 6px; color: #f2f0ea; }
QLineEdit:focus, QComboBox:focus { border: 1px solid #e0a43a; }
QPushButton { background: #23232c; border: 1px solid #383844; border-radius: 6px; padding: 6px 10px; color: #f2f0ea; }
QPushButton:hover { background: #2c2c38; }
QPushButton:checked { background: #e0a43a; color: #101014; border-color: #e0a43a; font-weight: bold; }
QPushButton#aspectBtn { padding: 8px 6px; font-weight: bold; }
QPushButton#muteBtn:checked { background: #c0392b; color: #fff; border-color: #c0392b; }
QPushButton#goBtn { background: #1f7a3d; border-color: #1f7a3d; font-weight: bold; font-size: 11pt; padding: 10px; }
QPushButton#goBtn:hover { background: #24934a; }
QPushButton#goBtn[live="true"] { background: #b03024; border-color: #b03024; }
QPushButton#goBtn[live="true"]:hover { background: #c93a2d; }
QLabel#errLabel { color: #ff7b6b; }
QLabel#preview { background: #000000; border: 1px solid #2c2c36; border-radius: 8px; color: #8a8a96; }
QLabel#qrLabel { background: #ffffff; border-radius: 6px; padding: 6px; }
QLabel#muted { color: #8a8a96; }
QSlider::groove:horizontal { height: 6px; background: #2a2a34; border-radius: 3px; }
QSlider::sub-page:horizontal { background: #e0a43a; border-radius: 3px; }
QSlider::handle:horizontal { background: #f2f0ea; width: 14px; margin: -5px 0; border-radius: 7px; }
QStatusBar { background: #0b0b0e; color: #cfcbc2; }
QStatusBar QLabel { background: transparent; padding: 0 8px; }
QScrollArea { border: none; }
QDockWidget::title { background: #1a1a21; padding: 6px; }
"""


def fmt_uptime(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


class MainWindow(QMainWindow):
    def __init__(self, engine, remote):
        super().__init__()
        self.engine = engine
        self.remote = remote
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1040, 700)
        self.resize(1240, 820)
        self.setStyleSheet(STYLESHEET)

        self._loading = False
        self._live = False
        self._last_frame: bytes | None = None
        self._last_frame_size = None
        self._picture_cache_key = None
        self._picture_cache: QPixmap | None = None
        self._window_items: list[tuple[str, str]] = []
        self._picture_items: list[tuple[str, str]] = []
        self._chat_stamp = None
        self._qr_payload = None
        self._preview_active = False

        self._build_ui()
        self._build_chat_dock()

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._tick)
        self.timer.start()
        self._tick()

    # ================================================================== UI
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(10, 8, 10, 6)
        outer.setSpacing(8)

        # ---- top bar: aspect switch + low-RAM mode + chat toggle ----------
        top = QHBoxLayout()
        self.aspect_916 = QPushButton("9:16 Vertical · 720×1280")
        self.aspect_169 = QPushButton("16:9 Landscape · 1280×720")
        self.aspect_group = QButtonGroup(self)
        for btn in (self.aspect_916, self.aspect_169):
            btn.setObjectName("aspectBtn")
            btn.setCheckable(True)
            self.aspect_group.addButton(btn)
            top.addWidget(btn)
        self.aspect_916.clicked.connect(lambda: self._on_aspect("9:16"))
        self.aspect_169.clicked.connect(lambda: self._on_aspect("16:9"))
        top.addSpacing(12)
        self.low_ram_check = QCheckBox("Disable Preview / Low-RAM Mode")
        self.low_ram_check.toggled.connect(self._on_low_ram)
        top.addWidget(self.low_ram_check)
        top.addStretch(1)
        self.chat_button = QPushButton("Chat")
        self.chat_button.setCheckable(True)
        self.chat_button.toggled.connect(self._on_chat_toggle)
        top.addWidget(self.chat_button)
        outer.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(12)
        outer.addLayout(body, 1)

        # ---- left: preview ------------------------------------------------
        left = QVBoxLayout()
        self.preview_label = QLabel("Preview")
        self.preview_label.setObjectName("preview")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumSize(460, 420)
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        left.addWidget(self.preview_label, 1)
        self.preview_hint = QLabel("Preview runs at 5 FPS in a small helper process. Turn on Low-RAM Mode to stop it.")
        self.preview_hint.setObjectName("muted")
        self.preview_hint.setWordWrap(True)
        left.addWidget(self.preview_hint)
        body.addLayout(left, 5)

        # ---- right: controls ----------------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel = QWidget()
        right = QVBoxLayout(panel)
        right.setContentsMargins(0, 0, 6, 0)
        right.setSpacing(8)
        right.addWidget(self._build_stream_group())
        right.addWidget(self._build_scene_group())
        right.addWidget(self._build_audio_group())
        right.addWidget(self._build_remote_group())
        right.addStretch(1)
        scroll.setWidget(panel)
        scroll.setMinimumWidth(430)
        body.addWidget(scroll, 4)

        # ---- status bar ---------------------------------------------------
        sb = self.statusBar()
        self.sb_state = QLabel("OFFLINE")
        self.sb_state.setStyleSheet("font-weight: bold;")
        sb.addWidget(self.sb_state)
        self.sb_ram = QLabel("RAM —")
        self.sb_fps = QLabel("FPS —")
        self.sb_bitrate = QLabel("Bitrate —")
        self.sb_uptime = QLabel("Uptime 00:00:00")
        self.sb_remote = QLabel("Remote —")
        for w in (self.sb_ram, self.sb_fps, self.sb_bitrate, self.sb_uptime, self.sb_remote):
            sb.addPermanentWidget(w)

    def _build_stream_group(self) -> QGroupBox:
        box = QGroupBox("Stream Output · RTMP / RTMPS")
        form = QFormLayout(box)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setSpacing(6)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("rtmp://live.twitch.tv/app  or  rtmps://push.tiktok.com/live")
        self.url_edit.editingFinished.connect(self._save_credentials)
        form.addRow("Server URL", self.url_edit)

        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Stream key")
        self.key_edit.editingFinished.connect(self._save_credentials)
        key_row.addWidget(self.key_edit, 1)
        self.show_key = QCheckBox("Show")
        self.show_key.toggled.connect(lambda on: self.key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password))
        key_row.addWidget(self.show_key)
        form.addRow("Stream Key", key_row)

        self.bitrate_combo = QComboBox()
        for kbps in BITRATES:
            self.bitrate_combo.addItem(f"{kbps} kbps", kbps)
        self.bitrate_combo.activated.connect(self._on_bitrate)
        form.addRow("Bitrate", self.bitrate_combo)

        self.go_button = QPushButton("● Start Stream")
        self.go_button.setObjectName("goBtn")
        self.go_button.clicked.connect(self._on_start_stop)
        form.addRow("", self.go_button)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(2)
        self.st_encoder = QLabel("—")
        self.st_bridge = QLabel("—")
        self.st_uptime = QLabel("00:00:00")
        self.st_ram = QLabel("—")
        self.st_fps = QLabel("—")
        self.st_bitrate = QLabel("—")
        for i, (name, widget) in enumerate((("Encoder", self.st_encoder), ("Bridge", self.st_bridge),
                                            ("Uptime", self.st_uptime), ("PC RAM", self.st_ram),
                                            ("FPS", self.st_fps), ("Bitrate", self.st_bitrate))):
            grid.addWidget(QLabel(name), i // 2, (i % 2) * 2)
            grid.addWidget(widget, i // 2, (i % 2) * 2 + 1)
        form.addRow(grid)

        self.err_label = QLabel("")
        self.err_label.setObjectName("errLabel")
        self.err_label.setWordWrap(True)
        form.addRow(self.err_label)
        return box

    def _build_scene_group(self) -> QGroupBox:
        box = QGroupBox("Scene · hot-swappable while live")
        lay = QVBoxLayout(box)
        lay.setSpacing(6)

        row = QHBoxLayout()
        self.scene_desktop = QRadioButton("Desktop")
        self.scene_window = QRadioButton("App Window")
        self.scene_picture = QRadioButton("Picture")
        self.scene_group = QButtonGroup(self)
        for rb in (self.scene_desktop, self.scene_window, self.scene_picture):
            self.scene_group.addButton(rb)
            row.addWidget(rb)
        row.addStretch(1)
        self.cursor_check = QCheckBox("Show cursor")
        self.cursor_check.toggled.connect(self._on_cursor)
        row.addWidget(self.cursor_check)
        lay.addLayout(row)
        self.scene_desktop.clicked.connect(lambda: self._on_scene("desktop"))
        self.scene_window.clicked.connect(lambda: self._on_scene("window"))
        self.scene_picture.clicked.connect(lambda: self._on_scene("picture"))

        wrow = QHBoxLayout()
        self.window_combo = QComboBox()
        self.window_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.window_combo.setMinimumContentsLength(22)
        self.window_combo.activated.connect(self._on_window_chosen)
        wrow.addWidget(self.window_combo, 1)
        self.window_refresh = QPushButton("Refresh windows")
        self.window_refresh.clicked.connect(self._on_refresh_windows)
        wrow.addWidget(self.window_refresh)
        lay.addLayout(wrow)
        self.window_hint = QLabel("Pick a window: only that window's area is sent; the rest of the desktop stays private.")
        self.window_hint.setObjectName("muted")
        self.window_hint.setWordWrap(True)
        lay.addWidget(self.window_hint)

        prow = QHBoxLayout()
        self.picture_combo = QComboBox()
        self.picture_combo.setMinimumContentsLength(22)
        self.picture_combo.activated.connect(self._on_picture_chosen)
        prow.addWidget(self.picture_combo, 1)
        self.picture_browse = QPushButton("Browse…")
        self.picture_browse.clicked.connect(self._on_picture_browse)
        prow.addWidget(self.picture_browse)
        lay.addLayout(prow)
        return box

    def _build_audio_group(self) -> QGroupBox:
        box = QGroupBox("Audio Mixer · PulseAudio / pactl")
        grid = QGridLayout(box)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.desktop_slider, self.desktop_pct, self.desktop_mute = self._mixer_row(grid, 0, "Desktop / System", "desktop")
        self.mic_slider, self.mic_pct, self.mic_mute = self._mixer_row(grid, 1, "Microphone", "mic")
        return box

    def _mixer_row(self, grid: QGridLayout, row: int, label: str, target: str):
        grid.addWidget(QLabel(label), row, 0)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setMinimumWidth(140)
        grid.addWidget(slider, row, 1)
        pct = QLabel("—")
        pct.setMinimumWidth(38)
        grid.addWidget(pct, row, 2)
        mute = QPushButton("Mute")
        mute.setObjectName("muteBtn")
        mute.setCheckable(True)
        mute.setMinimumWidth(62)
        grid.addWidget(mute, row, 3)
        slider.valueChanged.connect(lambda v, t=target, p=pct: self._on_volume(t, v, p))
        mute.toggled.connect(lambda on, t=target: self._on_mute(t, on))
        return slider, pct, mute

    def _build_remote_group(self) -> QGroupBox:
        box = QGroupBox("Remote · Don Coupé Remote (same Wi-Fi)")
        lay = QHBoxLayout(box)
        lay.setSpacing(10)
        self.qr_label = QLabel("")
        self.qr_label.setObjectName("qrLabel")
        self.qr_label.setFixedSize(212, 212)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.qr_label)
        info = QVBoxLayout()
        self.remote_addr = QLabel("Starting…")
        f = QFont(self.font())
        f.setBold(True)
        f.setPointSize(11)
        self.remote_addr.setFont(f)
        self.remote_addr.setWordWrap(True)
        self.remote_addr.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info.addWidget(self.remote_addr)
        self.remote_hint = QLabel("Scan this QR code in Don Coupé Remote, or open the app on the same Wi-Fi: it finds this PC over UDP 8089 and connects to port 8080.")
        self.remote_hint.setObjectName("muted")
        self.remote_hint.setWordWrap(True)
        info.addWidget(self.remote_hint)
        info.addStretch(1)
        lay.addLayout(info, 1)
        return box

    def _build_chat_dock(self) -> None:
        self.chat_dock = QDockWidget("Chat · TikTok + Twitch (keeps last 50 messages)", self)
        self.chat_dock.setObjectName("chatDock")
        self.chat_dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea | Qt.DockWidgetArea.LeftDockWidgetArea)
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        self.chat_view = QPlainTextEdit()
        self.chat_view.setReadOnly(True)
        self.chat_view.setMaximumBlockCount(50)
        self.chat_view.setPlaceholderText("Chat messages appear here while live.")
        lay.addWidget(self.chat_view, 1)

        form = QFormLayout()
        self.chat_enabled = QCheckBox("Enable chat readers")
        form.addRow(self.chat_enabled)
        self.twitch_channel = QLineEdit()
        self.twitch_channel.setPlaceholderText("Twitch channel name (optional)")
        form.addRow("Twitch channel", self.twitch_channel)
        self.twitch_token = QLineEdit()
        self.twitch_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.twitch_token.setPlaceholderText("OAuth token (optional, read-only works without)")
        form.addRow("Twitch token", self.twitch_token)
        self.tiktok_user = QLineEdit()
        self.tiktok_user.setPlaceholderText("@username (optional)")
        form.addRow("TikTok user", self.tiktok_user)
        self.tiktok_key = QLineEdit()
        self.tiktok_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.tiktok_key.setPlaceholderText("Euler Stream API key (free at eulerstream.com)")
        form.addRow("TikTok API key", self.tiktok_key)
        lay.addLayout(form)
        self.chat_apply = QPushButton("Apply chat settings")
        self.chat_apply.clicked.connect(self._on_chat_apply)
        lay.addWidget(self.chat_apply)
        self.chat_status = QLabel("Chat off")
        self.chat_status.setObjectName("muted")
        self.chat_status.setWordWrap(True)
        lay.addWidget(self.chat_status)
        self.chat_dock.setWidget(w)
        self.chat_dock.setMinimumWidth(300)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.chat_dock)
        self.chat_dock.hide()
        self.chat_dock.visibilityChanged.connect(self._on_dock_visibility)

    # ============================================================= actions
    def _show_error(self, text: str, popup: bool = True) -> None:
        self.err_label.setText(text)
        if popup and text:
            QMessageBox.warning(self, APP_NAME, text)

    def _save_credentials(self) -> None:
        self.engine.update_settings(server_url=self.url_edit.text().strip(), stream_key=self.key_edit.text().strip())

    def _on_aspect(self, aspect: str) -> None:
        self.engine.update_settings(server_url=self.url_edit.text().strip(), stream_key=self.key_edit.text().strip())
        try:
            self.engine.set_aspect(aspect)
            if self._live:
                self.preview_hint.setText("Aspect ratio changed while live: the RTMP output reconnected at the new size.")
        except StudioError as exc:
            self._show_error(str(exc))
        self._tick()

    def _on_low_ram(self, checked: bool) -> None:
        if self._loading:
            return
        self.engine.set_low_ram(checked)
        self._tick()

    def _on_bitrate(self, _index: int) -> None:
        kbps = self.bitrate_combo.currentData()
        if kbps is None:
            return
        try:
            self.engine.set_bitrate(int(kbps))
        except StudioError as exc:
            self._show_error(str(exc))
        self._tick()

    def _on_start_stop(self) -> None:
        if self._live:
            self.engine.stop_stream()
        else:
            self.engine.update_settings(
                server_url=self.url_edit.text().strip(),
                stream_key=self.key_edit.text().strip(),
                bitrate=int(self.bitrate_combo.currentData() or self.engine.cfg["bitrate"]),
            )
            self.err_label.setText("")
            self.go_button.setEnabled(False)
            self.go_button.setText("Starting…")
            try:
                self.engine.start_stream()
            except StudioError as exc:
                self._show_error(str(exc))
        self._tick()

    def _on_scene(self, scene_type: str) -> None:
        self._set_scene(scene_type)

    def _set_scene(self, scene_type: str, **kwargs) -> bool:
        try:
            if scene_type == "window" and not kwargs:
                wid = self.window_combo.currentData()
                if not wid:
                    raise StudioError("No window selected. Press 'Refresh windows' and pick a window.")
                kwargs["window_id"] = wid
            if scene_type == "picture" and not kwargs:
                path = self.picture_combo.currentData()
                if path:
                    kwargs["picture"] = path
            self.engine.set_scene(scene_type, **kwargs)
            self.err_label.setText("")
            self._tick()
            return True
        except StudioError as exc:
            self._show_error(str(exc))
            self._tick()
            return False

    def _on_window_chosen(self, _index: int) -> None:
        wid = self.window_combo.currentData()
        if wid:
            self._set_scene("window", window_id=wid)

    def _on_refresh_windows(self) -> None:
        self.engine.refresh_windows()
        self._window_items = []
        self._tick()

    def _on_picture_chosen(self, _index: int) -> None:
        path = self.picture_combo.currentData()
        if path:
            self._set_scene("picture", picture=path)

    def _on_picture_browse(self) -> None:
        start = str(pictures_dir())
        path, _ = QFileDialog.getOpenFileName(self, "Choose a picture scene", start,
                                              "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self._set_scene("picture", picture=path)

    def _on_cursor(self, checked: bool) -> None:
        if self._loading:
            return
        self.engine.set_cursor(checked)
        self._tick()

    def _on_volume(self, target: str, value: int, pct_label: QLabel) -> None:
        pct_label.setText(f"{value}%")
        if self._loading:
            return
        self.engine.set_audio(target, volume=value)

    def _on_mute(self, target: str, muted: bool) -> None:
        if self._loading:
            return
        self.engine.set_audio(target, muted=muted)
        self._tick()

    def _on_chat_toggle(self, checked: bool) -> None:
        self.chat_dock.setVisible(checked)

    def _on_dock_visibility(self, _visible: bool) -> None:
        self.chat_button.blockSignals(True)
        self.chat_button.setChecked(not self.chat_dock.isHidden())
        self.chat_button.blockSignals(False)

    def _on_chat_apply(self) -> None:
        self.engine.update_settings(
            chat_enabled=self.chat_enabled.isChecked(),
            twitch_channel=self.twitch_channel.text().strip(),
            twitch_token=self.twitch_token.text().strip(),
            tiktok_user=self.tiktok_user.text().strip(),
            tiktok_api_key=self.tiktok_key.text().strip(),
        )
        self.engine.chat.configure(self.engine.cfg.data)
        self._chat_stamp = None
        self._tick()

    # ============================================================= refresh
    def _tick(self) -> None:
        self.engine.check_health()
        s = self.engine.state_snapshot()
        self._apply_state(s)
        self._update_preview(s)

    def _apply_state(self, s: dict) -> None:
        self._loading = True
        try:
            live = bool(s["live"])
            self._live = live
            # top bar
            self.aspect_916.setChecked(s["aspect"] == "9:16")
            self.aspect_169.setChecked(s["aspect"] == "16:9")
            self.low_ram_check.setChecked(bool(s["low_ram"]))
            # stream group
            if self.url_edit.text().strip() != s["server_url"] and not self.url_edit.hasFocus():
                self.url_edit.setText(s["server_url"])
            self.bitrate_combo.setCurrentIndex(max(0, self.bitrate_combo.findData(int(s["bitrate_kbps"]))))
            self.go_button.setText("■ Stop Stream" if live else "● Start Stream")
            self.go_button.setEnabled(True)
            self.go_button.setProperty("live", "true" if live else "false")
            self.go_button.style().unpolish(self.go_button)
            self.go_button.style().polish(self.go_button)
            self.st_encoder.setText(str(s["encoder"]).upper() if s["encoder"] else "—")
            self.st_bridge.setText(f"v4l2 {Path_basename(self.engine.v4l2_device)}" if s["bridge"] == "v4l2" else "udp relay")
            self.st_uptime.setText(fmt_uptime(s["status"]["uptime"]))
            self.st_ram.setText(f"{s['status']['ram_mb']:.0f} MB")
            self.st_fps.setText(f"{s['status']['fps']:.1f}" if live else f"target {s['fps_target']}")
            self.st_bitrate.setText(f"{s['status']['bitrate_kbps']:.0f} kbps" if live else f"target {s['bitrate_kbps']} kbps")
            self.err_label.setText(str(s.get("error") or ""))
            # scene group
            scene = s["scene"]
            self.scene_desktop.setChecked(scene.get("type") == "desktop")
            self.scene_window.setChecked(scene.get("type") == "window")
            self.scene_picture.setChecked(scene.get("type") == "picture")
            self.cursor_check.setChecked(bool(s["cursor"]))
            win_items = [(w["id"], w["title"]) for w in s["windows"]]
            if win_items != self._window_items:
                self._window_items = win_items
                current = scene.get("window_id") or self.window_combo.currentData()
                self.window_combo.blockSignals(True)
                self.window_combo.clear()
                for wid, title in win_items:
                    self.window_combo.addItem(title, wid)
                if current:
                    idx = self.window_combo.findData(current)
                    if idx >= 0:
                        self.window_combo.setCurrentIndex(idx)
                self.window_combo.blockSignals(False)
            pic_items = [(p["path"], p["name"]) for p in s["pictures"]]
            if pic_items != self._picture_items:
                self._picture_items = pic_items
                self.picture_combo.blockSignals(True)
                self.picture_combo.clear()
                for path, name in pic_items:
                    self.picture_combo.addItem(name, path)
                self.picture_combo.blockSignals(False)
            if pic_items:
                idx = self.picture_combo.findData(s.get("picture") or "")
                if idx >= 0:
                    self.picture_combo.setCurrentIndex(idx)
            # audio
            audio = s["audio"]
            self.desktop_slider.setValue(audio["desktop_volume"])
            self.desktop_pct.setText(f"{audio['desktop_volume']}%")
            self.desktop_mute.setChecked(audio["desktop_muted"])
            self.mic_slider.setValue(audio["mic_volume"])
            self.mic_pct.setText(f"{audio['mic_volume']}%")
            self.mic_mute.setChecked(audio["mic_muted"])
            # remote
            self._apply_remote(s["remote"])
            # chat
            self._apply_chat(s)
            # status bar
            st = s["status"]
            self.sb_state.setText("● LIVE" if live else "○ OFFLINE")
            self.sb_state.setStyleSheet("font-weight: bold; color: %s;" % ("#4ce85a" if live else "#ff7b6b"))
            self.sb_ram.setText(f"RAM {st['ram_mb']:.0f} MB")
            self.sb_fps.setText(f"FPS {st['fps']:.1f}" if live else "FPS 0.0")
            self.sb_bitrate.setText(f"Bitrate {st['bitrate_kbps']:.0f} kbps" if live else "Bitrate 0")
            self.sb_uptime.setText(f"Uptime {fmt_uptime(st['uptime'])}")
            r = s["remote"]
            self.sb_remote.setText(f"Remote {r['ip']}:{r['port']}" if r["running"] else "Remote offline")
            # chat settings fields (only when not focused)
            for edit, key in ((self.twitch_channel, "twitch_channel"), (self.tiktok_user, "tiktok_user")):
                if not edit.hasFocus():
                    edit.setText(str(self.engine.cfg[key]))
            self.chat_enabled.setChecked(bool(self.engine.cfg["chat_enabled"]))
            if not self.twitch_token.hasFocus():
                self.twitch_token.setText(str(self.engine.cfg["twitch_token"]))
            if not self.tiktok_key.hasFocus():
                self.tiktok_key.setText(str(self.engine.cfg["tiktok_api_key"]))
        finally:
            self._loading = False

    def _apply_remote(self, r: dict) -> None:
        if not r["running"]:
            self.remote_addr.setText("Remote server not running")
            self.remote_hint.setText(r.get("error") or "Check that port 8080 and UDP 8089 are free.")
            self.qr_label.setText("—")
            return
        self.remote_addr.setText(f"{r['ip']}:{r['port']}\nPair token: {self.engine.cfg['pair_token']}\nUDP discovery port {r['discovery_port']}")
        self.remote_hint.setText("Scan this QR code in Don Coupé Remote, or open the app on the same Wi-Fi: it finds this PC over UDP 8089 and connects to port 8080.")
        payload = json.dumps(self.remote.pair_payload(), separators=(",", ":"))
        if payload != self._qr_payload:
            self._qr_payload = payload
            self.qr_label.setPixmap(QPixmap.fromImage(qr_image(payload, 200)))

    def _apply_chat(self, s: dict) -> None:
        msgs = s["chat"]
        stamp = (len(msgs), msgs[-1]["ts"] if msgs else 0)
        if stamp != self._chat_stamp:
            self._chat_stamp = stamp
            lines = []
            for m in msgs:
                tag = "TW" if m["platform"] == "twitch" else "TT"
                lines.append(f"[{tag}] {m['user']}: {m['text']}")
            self.chat_view.setPlainText("\n".join(lines))
            self.chat_view.verticalScrollBar().setValue(self.chat_view.verticalScrollBar().maximum())
        cs = s["chat_status"]
        self.chat_status.setText(f"Twitch: {cs.get('twitch', 'off')}   ·   TikTok: {cs.get('tiktok', 'off')}   ·   {len(msgs)}/50 messages kept")

    def _update_preview(self, s: dict) -> None:
        """Preview: 5 fps MJPEG helper for desktop/window, bundled pixmap for pictures."""
        low_ram = bool(s["low_ram"])
        label_size = self.preview_label.size()
        if low_ram:
            self._preview_active = False
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("Preview off — Low-RAM Mode\n\nNo local video rendering. The stream keeps running.\nUncheck “Disable Preview / Low-RAM Mode” to show the preview.")
            return
        scene = s["scene"]
        if scene.get("type") == "picture":
            self._preview_active = False
            path = s.get("picture") or ""
            if not path:
                self.preview_label.setText("No picture selected")
                return
            if path != self._picture_cache_key:
                pm = QPixmap(path)
                self._picture_cache_key = path
                self._picture_cache = pm if not pm.isNull() else None
            if self._picture_cache is None:
                self.preview_label.setText("Picture cannot be shown")
                return
            self.preview_label.setPixmap(self._picture_cache.scaled(
                label_size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            return
        # desktop or window: PreviewSource through FFmpeg
        active = self.engine.preview_update(self.isVisible())
        self._preview_active = active
        if not active or self.engine.preview is None:
            self.preview_label.setPixmap(QPixmap())
            frame = self.engine.preview.latest() if self.engine.preview else None
            if frame is None:
                self.preview_label.setText("Preview unavailable\n(capture starts when the display can be read)")
                return
        frame = self.engine.preview.latest() if self.engine.preview else None
        if frame is not None and (frame is not self._last_frame or label_size != self._last_frame_size):
            pm = QPixmap()
            if pm.loadFromData(frame, "JPEG"):
                self.preview_label.setPixmap(pm.scaled(
                    label_size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                self._last_frame = frame
                self._last_frame_size = label_size

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        self.engine.preview_stop()
        super().closeEvent(event)


def Path_basename(path: str) -> str:
    return path.rsplit("/", 1)[-1] if path else ""
