"""Main SteelSeries GG Sonar-inspired PyQt6 desktop application window for OpenSonar."""

from __future__ import annotations

import json
import locale
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import QObject, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QLinearGradient, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __version__
from ..audio_manager import AudioManager
from ..audio_samples import SAMPLE_IDS
from ..models import ALL_ROLES, LoudnessType, ModeId, PLAYBACK_ROLES, VirtualAudioDevice, clamp
from ..presets import export_sonar_payload, parse_sonar_import_payload
from ..pulse_meter import PulsePeakMeter
from ..store import SonarStore
from .backup_switch import BackupSwitchView
from .eq_widget import ParametricEQWidget
from .preset_dialog import PresetBrowserDialog, ask_dark_text
from .spatial_widget import SpatialAudioWidget
from .theme import (
    BG_BASE,
    BG_CARD,
    BG_ELEVATED,
    BG_HEADER,
    BG_HOVER,
    BG_INSET,
    BG_RAIL,
    BORDER_STRONG,
    BORDER_SUBTLE,
    DANGER,
    OK,
    ROLE_COLORS,
    ROLE_LABELS,
    SONAR_BLUE,
    SS_ORANGE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    WARN,
    best_text_on_gradient,
    build_qss,
    draw_vector_icon,
    make_icon,
    qss_gradient,
    role_gradient_pair,
    ui_font,
)
from .widgets import (
    AppRoutingBoard,
    ElidedButton,
    ElidedComboBox,
    ElidedLabel,
    SegmentedBar,
    SonarArcKnob,
    SonarChatMixWidget,
    SonarFaderStrip,
    SonarHorizontalSlider,
    SonarToggleSwitch,
)

SONAR_TABS = [
    ("mixer", "MIXER", SS_ORANGE),
    ("game", "GAME", ROLE_COLORS["game"]),
    ("chatRender", "CHAT", ROLE_COLORS["chatRender"]),
    ("media", "MEDIA", ROLE_COLORS["media"]),
    ("aux", "AUX", ROLE_COLORS["aux"]),
    ("chatCapture", "MIC", ROLE_COLORS["chatCapture"]),
    ("settings", "BACKUP", SONAR_BLUE),
]


class _AdaptiveStackedWidget(QStackedWidget):
    """Stacked widget sized to its active page so hidden tabs never force horizontal overflow."""

    def sizeHint(self):
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self):
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else super().minimumSizeHint()


class _LogoBadge(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(36, 36)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        draw_vector_icon(p, "logo", QRectF(0, 0, 36, 36), QColor("#FFFFFF"))
        p.end()


class _LevelMeterBar(QWidget):
    """Smooth anti-aliased horizontal LED meter bar for Mic Test Studio."""

    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self._level = 0.0
        self.setFixedHeight(10)

    def setLevel(self, val: float) -> None:
        nv = clamp(val, 0.0, 1.0)
        if abs(nv - self._level) > 0.01:
            self._level = nv
            self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#111319"))
        p.drawRoundedRect(QRectF(0, 0, w, h), 4.0, 4.0)
        if self._level > 0.01:
            fw = max(6.0, self._level * w)
            grad = QLinearGradient(0, 0, w, 0)
            grad.setColorAt(0.0, QColor(self._color))
            grad.setColorAt(0.75, QColor(WARN))
            grad.setColorAt(1.0, QColor(DANGER))
            p.setBrush(grad)
            p.drawRoundedRect(QRectF(0, 0, fw, h), 4.0, 4.0)
        p.end()


class _MainWindow(QMainWindow):
    def __init__(self, on_close_event: Callable[[Any], None]) -> None:
        super().__init__()
        self._on_close_event = on_close_event

    def closeEvent(self, event) -> None:
        handled = bool(self._on_close_event(event))
        if not handled:
            super().closeEvent(event)


class _IpcSignalBridge(QObject):
    showRequested = pyqtSignal()
    quitRequested = pyqtSignal()
    refreshRequested = pyqtSignal()
    deviceChangeRequested = pyqtSignal(object)


class OpenSonarQtApp:
    """SteelSeries GG Sonar-inspired PyQt6 UI wired directly to SonarStore & AudioManager."""

    def __init__(
        self,
        store: SonarStore,
        audio: AudioManager,
        on_quit_cb: Callable[[], None] | None = None,
        allow_background: bool = True,
    ) -> None:
        self.store = store
        self.audio = audio
        self._on_quit_cb = on_quit_cb
        self._allow_background = bool(allow_background)
        self._force_quit = False
        self._ui_visible = True
        self._notified_bg = False

        existing = QApplication.instance()
        self.app = existing if isinstance(existing, QApplication) else QApplication(["open-sonar"])
        try:
            locale.setlocale(locale.LC_NUMERIC, "C")
        except locale.Error:
            pass
        self.app.setApplicationName(__app_name__)
        self.app.setApplicationDisplayName(__app_name__)
        self.app.setDesktopFileName("open-sonar")
        if self._allow_background:
            self.app.setQuitOnLastWindowClosed(False)
        self.app.setStyleSheet(build_qss())

        self.root = _MainWindow(self._handle_close_event)
        self.root.setWindowTitle(f"{__app_name__} v{__version__} — Sonar Audio Studio")
        win_icon = QIcon()
        for sz in (16, 24, 32, 48, 64, 128):
            win_icon.addPixmap(make_icon("logo", SS_ORANGE, sz).pixmap(sz, sz))
        self._win_icon = win_icon
        self.app.setWindowIcon(win_icon)
        self.root.setWindowIcon(win_icon)
        self.root.resize(1220, 740)
        self.root.setMinimumSize(960, 620)

        self._ipc_bridge = _IpcSignalBridge(self.root)
        self._ipc_bridge.showRequested.connect(self.show_window, Qt.ConnectionType.QueuedConnection)
        self._ipc_bridge.quitRequested.connect(self.quit_app, Qt.ConnectionType.QueuedConnection)
        self._ipc_bridge.refreshRequested.connect(self.refresh_devices_and_virtual, Qt.ConnectionType.QueuedConnection)
        self._ipc_bridge.deviceChangeRequested.connect(self._on_audio_devices_changed, Qt.ConnectionType.QueuedConnection)

        self.active_tab = "mixer"
        self.active_role = VirtualAudioDevice.GAME.value
        self.selected_configs = self.store.get_selected_configs()
        self.devices: list[dict[str, Any]] = []
        self.virtual_status: dict[str, Any] = {}
        self.sessions: list[dict[str, Any]] = []

        self._meter_lock = threading.Lock()
        self._latest_meters: dict[str, Any] = {}
        self._meter_listener = self._on_meter_packet
        self.audio.add_meter_listener(self._meter_listener)
        self._device_listener = self._on_audio_device_event
        self.audio.add_device_listener(self._device_listener)

        self._activity_lock = threading.Lock()
        self._live_channels: dict[str, bool] = {}
        self._live_sessions: set[str] = set()
        self._activity_sessions_snap: list[dict[str, Any]] = []
        self._activity_tab_snap: str = self.active_tab
        self._ui_visible_event = threading.Event()
        self._ui_visible_event.set()
        self._smooth_ch: dict[str, float] = {}
        self._smooth_sess: dict[str, float] = {}
        self._anim_phase = 0.0
        self._pulse_meter = PulsePeakMeter()

        self._save_timer = QTimer(self.root)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(140)
        self._save_timer.timeout.connect(self._flush_config_save)

        self._meter_timer = QTimer(self.root)
        self._meter_timer.setInterval(50)
        self._meter_timer.timeout.connect(self._poll_meters)

        self._anim_timer = QTimer(self.root)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._tick_animations)

        self._session_timer = QTimer(self.root)
        self._session_timer.setInterval(1800)
        self._session_timer.timeout.connect(self._auto_poll_sessions)

        self._suppress_ui = False
        self._pending_save_role: str | None = None
        self._role_preset_counts: dict[str, int] = {}
        self._sample_playing: str | None = None
        self._sample_role: str = VirtualAudioDevice.GAME.value
        self._sample_bypass = False
        self._mic_rec_bypass = False
        self._closed = False
        self._last_session_sig: list[tuple[Any, ...]] = []

        self._build_shell()
        self._tray: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_retries = 0
        if self._allow_background:
            self._setup_tray()
            if self._tray is None:
                QTimer.singleShot(2500, self._retry_setup_tray)
        self.refresh_all_state()
        self._meter_timer.start()
        self._anim_timer.start()
        self._session_timer.start()
        self._activity_stop = threading.Event()
        self._activity_thread = threading.Thread(target=self._activity_poll_loop, daemon=True)
        self._activity_thread.start()

    def _retry_setup_tray(self) -> None:
        if self._closed or not self._allow_background or self._tray is not None:
            return
        self._setup_tray()
        self._tray_retries += 1
        if self._tray is None and self._tray_retries < 8:
            QTimer.singleShot(2500, self._retry_setup_tray)

    def _setup_tray(self) -> None:
        try:
            if self._tray is not None or not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray = QSystemTrayIcon(self._win_icon, self.app)
            tray.setToolTip(f"{__app_name__} v{__version__} — Running in background")
            menu = QMenu(self.root)
            act_open = QAction("Open OpenSonar", menu)
            act_open.triggered.connect(self.show_window)
            act_sinks = QAction("Refresh Virtual Sinks", menu)
            act_sinks.triggered.connect(self._toggle_bridge)
            act_quit = QAction("Quit OpenSonar", menu)
            act_quit.triggered.connect(self.quit_app)
            menu.addAction(act_open)
            menu.addAction(act_sinks)
            menu.addSeparator()
            menu.addAction(act_quit)
            tray.setContextMenu(menu)
            tray.activated.connect(
                lambda reason: self.show_window()
                if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
                else None
            )
            tray.show()
            self._tray_menu = menu
            self._tray = tray
        except Exception:
            self._tray = None
            self._tray_menu = None

    # ------------------------------------------------------------------ SteelSeries GG Shell
    def _build_shell(self) -> None:
        central = QWidget(self.root)
        self.root.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Far-Left GG Navigation Rail (58px)
        rail = QFrame(central)
        rail.setObjectName("Rail")
        rail.setFixedWidth(58)
        rlay = QVBoxLayout(rail)
        rlay.setContentsMargins(8, 12, 8, 12)
        rlay.setSpacing(10)
        rlay.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        rlay.addWidget(_LogoBadge(rail), alignment=Qt.AlignmentFlag.AlignHCenter)
        rlay.addSpacing(8)

        self._rail_btns: dict[str, QPushButton] = {}
        for key, icon_name, tip in (
            ("mixer", "mixer", "Sonar Audio Mixer & App Routing"),
            ("game", "game", "Game EQ & 7.1 Spatial Audio"),
            ("chatCapture", "mic", "Microphone ClearCast Studio"),
            ("settings", "backup", "Backup Device Switch & PipeWire"),
        ):
            rb = QPushButton(rail)
            rb.setFixedSize(40, 40)
            rb.setToolTip(tip)
            rb.setIcon(make_icon(icon_name, TEXT_SECONDARY, 20))
            rb.setCursor(Qt.CursorShape.PointingHandCursor)
            rb.clicked.connect(lambda _c=False, k=key: self.switch_tab(k))
            rlay.addWidget(rb, alignment=Qt.AlignmentFlag.AlignHCenter)
            self._rail_btns[key] = rb

        rlay.addStretch(1)

        self.btn_rail_bridge = QPushButton(rail)
        self.btn_rail_bridge.setFixedSize(40, 40)
        self.btn_rail_bridge.setToolTip("Activate / Refresh PipeWire Virtual Sinks")
        self.btn_rail_bridge.setIcon(make_icon("aux", WARN, 18))
        self.btn_rail_bridge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rail_bridge.clicked.connect(self._toggle_bridge)
        rlay.addWidget(self.btn_rail_bridge, alignment=Qt.AlignmentFlag.AlignHCenter)

        btn_rail_cfg = QPushButton(rail)
        btn_rail_cfg.setFixedSize(40, 40)
        btn_rail_cfg.setToolTip("Device Switch & Settings")
        btn_rail_cfg.setIcon(make_icon("settings", TEXT_SECONDARY, 18))
        btn_rail_cfg.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_rail_cfg.clicked.connect(lambda: self.switch_tab("settings"))
        rlay.addWidget(btn_rail_cfg, alignment=Qt.AlignmentFlag.AlignHCenter)

        btn_rail_quit = QPushButton(rail)
        btn_rail_quit.setFixedSize(40, 40)
        btn_rail_quit.setToolTip("Quit OpenSonar completely (closing window runs in background)")
        btn_rail_quit.setIcon(make_icon("power", TEXT_MUTED, 18))
        btn_rail_quit.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_rail_quit.clicked.connect(self.quit_app)
        rlay.addWidget(btn_rail_quit, alignment=Qt.AlignmentFlag.AlignHCenter)
        outer.addWidget(rail)

        # 2. Main Right Area: Top Sonar Bar + Tab Strip + Scroll Workspace + Footer
        main_col = QWidget(central)
        mlay = QVBoxLayout(main_col)
        mlay.setContentsMargins(0, 0, 0, 0)
        mlay.setSpacing(0)

        # Top Sonar Header & Horizontal Tab Bar
        top_hdr = QFrame(main_col)
        top_hdr.setObjectName("TopHeader")
        th_lay = QHBoxLayout(top_hdr)
        th_lay.setContentsMargins(8, 0, 8, 0)
        th_lay.setSpacing(4)

        brand_box = QHBoxLayout()
        brand_box.setSpacing(4)
        sonar_lbl = QLabel("SONAR", top_hdr)
        sonar_lbl.setFont(ui_font(12, bold=True))
        sonar_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.8px;")
        ver_lbl = QLabel(f"v{__version__}", top_hdr)
        ver_lbl.setFont(ui_font(8, bold=True, mono=True))
        ver_lbl.setToolTip(f"{__app_name__} v{__version__} — Linux PipeWire / PulseAudio Studio")
        ver_lbl.setStyleSheet(
            f"background-color: {qss_gradient('rgba(255, 30, 122, 0.20)', 'rgba(255, 154, 0, 0.20)')}; color: #FF8B54; "
            f"border: 1px solid rgba(255, 107, 43, 0.45); border-radius: 4px; padding: 1px 5px;"
        )
        brand_box.addWidget(sonar_lbl)
        brand_box.addWidget(ver_lbl)
        th_lay.addLayout(brand_box)

        # Horizontal Sonar Tabs (MIXER | GAME | CHAT | MEDIA | AUX | MIC | BACKUP)
        tabs_wrap = QHBoxLayout()
        tabs_wrap.setSpacing(0)
        self._tab_btns: dict[str, tuple[QPushButton, QFrame, str]] = {}
        for key, label, accent in SONAR_TABS:
            t_col = QWidget(top_hdr)
            t_v = QVBoxLayout(t_col)
            t_v.setContentsMargins(0, 6, 0, 0)
            t_v.setSpacing(0)

            btn = QPushButton(f" {label}", t_col)
            btn.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            btn.setIcon(make_icon(key if key != "settings" else "backup", TEXT_SECONDARY, 12))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self.switch_tab(k))

            underline = QFrame(t_col)
            underline.setFixedHeight(3)
            t_v.addWidget(btn)
            t_v.addWidget(underline)
            tabs_wrap.addWidget(t_col)
            self._tab_btns[key] = (btn, underline, accent)

        th_lay.addLayout(tabs_wrap)
        th_lay.addStretch(1)

        # Compact Audition + PipeWire Bridge Toolbar on Top Right
        aud_frame = QFrame(top_hdr)
        aud_frame.setObjectName("InsetCard")
        aud_lay = QHBoxLayout(aud_frame)
        aud_lay.setContentsMargins(4, 3, 4, 3)
        aud_lay.setSpacing(3)

        self.cmb_sample = QComboBox(aud_frame)
        self.cmb_sample.addItems(list(SAMPLE_IDS))
        self.cmb_sample.setMinimumWidth(68)
        self.cmb_sample.setMaximumWidth(86)
        self.cmb_sample.setToolTip("Built-in test audio clip")

        self.btn_sample_play = QPushButton(" Play", aud_frame)
        self.btn_sample_play.setObjectName("AccentBtn")
        self.btn_sample_play.setIcon(make_icon("play", "#FFFFFF", 11))
        self.btn_sample_play.setStyleSheet("padding: 4px 6px; font-size: 11px;")
        self.btn_sample_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sample_play.clicked.connect(self._toggle_sample_play)

        self.btn_sample_byp = QPushButton("DSP: ON", aud_frame)
        self.btn_sample_byp.setStyleSheet("padding: 4px 6px; font-size: 11px;")
        self.btn_sample_byp.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sample_byp.clicked.connect(self._toggle_sample_bypass)

        aud_lay.addWidget(self.cmb_sample)
        aud_lay.addWidget(self.btn_sample_play)
        aud_lay.addWidget(self.btn_sample_byp)
        th_lay.addWidget(aud_frame)

        self.btn_bridge_top = QPushButton("○ Sinks 0/5", top_hdr)
        self.btn_bridge_top.setStyleSheet("padding: 4px 7px; font-size: 11px;")
        self.btn_bridge_top.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bridge_top.clicked.connect(self._toggle_bridge)
        th_lay.addWidget(self.btn_bridge_top)
        mlay.addWidget(top_hdr)

        # Scrollable Central Workspace
        self.scroll = QScrollArea(main_col)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)

        scroll_body = QWidget()
        s_lay = QVBoxLayout(scroll_body)
        s_lay.setContentsMargins(12, 8, 12, 10)
        s_lay.setSpacing(8)

        self.stack = _AdaptiveStackedWidget(scroll_body)
        s_lay.addWidget(self.stack)
        self.scroll.setWidget(scroll_body)
        mlay.addWidget(self.scroll, stretch=1)

        self.view_mixer = QWidget()
        self.view_channel = QWidget()
        self.view_mic = QWidget()
        self.view_backup = BackupSwitchView()

        self._build_mixer_view()
        self._build_channel_view()
        self._build_mic_view()
        self._wire_backup_view()

        self.stack.addWidget(self.view_mixer)
        self.stack.addWidget(self.view_channel)
        self.stack.addWidget(self.view_mic)
        self.stack.addWidget(self.view_backup)

        # Footer Bar
        foot = QFrame(main_col)
        foot.setObjectName("FooterBar")
        flay = QHBoxLayout(foot)
        flay.setContentsMargins(16, 6, 16, 6)
        self.lbl_toast = ElidedLabel("Ready — OpenSonar Linux Native Engine (SteelSeries GG Sonar Layout)", foot)
        self.lbl_toast.setFont(ui_font(9))
        self.lbl_toast.setStyleSheet(f"color: {TEXT_SECONDARY};")
        lbl_sig = QLabel(f"OpenSonar v{__version__} • PipeWire / PulseAudio Native DSP", foot)
        lbl_sig.setFont(ui_font(9, mono=True))
        lbl_sig.setStyleSheet(f"color: {TEXT_MUTED};")
        flay.addWidget(self.lbl_toast, stretch=1)
        flay.addWidget(lbl_sig)
        mlay.addWidget(foot)

        outer.addWidget(main_col, stretch=1)

    # ------------------------------------------------------------------ Mixer View
    def _build_mixer_view(self) -> None:
        lay = QVBoxLayout(self.view_mixer)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # Top Control Card: Classic / Streamer Mode + ChatMix + Quick Virtual Status
        ctrl_card = QFrame(self.view_mixer)
        ctrl_card.setObjectName("Card")
        clay = QHBoxLayout(ctrl_card)
        clay.setContentsMargins(12, 8, 12, 8)
        clay.setSpacing(12)

        mode_col = QVBoxLayout()
        mode_col.setSpacing(4)
        mlbl = QLabel("MIXER MODE", ctrl_card)
        mlbl.setFont(ui_font(9, bold=True))
        mlbl.setStyleSheet(f"color: {TEXT_MUTED}; letter-spacing: 0.6px;")
        self.seg_mode = SegmentedBar(
            [(ModeId.CLASSIC.value, "CLASSIC"), (ModeId.STREAM.value, "STREAMER")],
            selected=ModeId.CLASSIC.value,
            accent=SS_ORANGE,
            parent=ctrl_card,
        )
        self.seg_mode.changed.connect(self._set_mode)
        self.lbl_mode_desc = QLabel("Unified personal audio output", ctrl_card)
        self.lbl_mode_desc.setFont(ui_font(9))
        self.lbl_mode_desc.setStyleSheet(f"color: {TEXT_SECONDARY};")
        mode_col.addWidget(mlbl)
        mode_col.addWidget(self.seg_mode)
        mode_col.addWidget(self.lbl_mode_desc)
        clay.addLayout(mode_col)

        self.chatmix_dial = SonarChatMixWidget(0.0, parent=ctrl_card)
        self.chatmix_dial.balanceChanged.connect(self._on_chatmix_change)
        clay.addWidget(self.chatmix_dial, stretch=1)
        lay.addWidget(ctrl_card)

        # Classic 6-Channel Console
        self.classic_frame = QWidget(self.view_mixer)
        cf_lay = QHBoxLayout(self.classic_frame)
        cf_lay.setContentsMargins(0, 0, 0, 0)
        cf_lay.setSpacing(8)
        self.classic_faders: dict[str, SonarFaderStrip] = {}
        strips = [("master", "Master")] + [(r.value, ROLE_LABELS[r.value]) for r in ALL_ROLES]
        for rkey, rlbl in strips:
            st = SonarFaderStrip(
                rkey,
                rlbl,
                accent=ROLE_COLORS.get(rkey, SS_ORANGE),
                compact=False,
                show_enable=False,
                show_preset=(rkey != "master"),
                show_device_combo=True,
                parent=self.classic_frame,
            )
            st.volumeChanged.connect(lambda v, m, rk=rkey: self._on_classic_fader(rk, v, m))
            st.presetClicked.connect(lambda rk: self.switch_tab(rk))
            if rkey == "master":
                st.deviceIdSelected.connect(lambda did: self._on_select_device_id("render", did))
            else:
                st.deviceIdSelected.connect(lambda did, rk=rkey: self._on_channel_device_selected(rk, did))
            cf_lay.addWidget(st, stretch=1)
            self.classic_faders[rkey] = st
        lay.addWidget(self.classic_frame)

        # Streamer Mode Dual-Bus Console (Personal Mix stacked over Stream Mix so strips stay full-width)
        self.stream_frame = QWidget(self.view_mixer)
        sf_lay = QVBoxLayout(self.stream_frame)
        sf_lay.setContentsMargins(0, 0, 0, 0)
        sf_lay.setSpacing(8)
        self.stream_faders: dict[tuple[str, str], SonarFaderStrip] = {}

        for bus, btitle, b_icon, b_acc in (
            ("monitoring", "PERSONAL MIX  (HEADPHONES)", "headphones", SONAR_BLUE),
            ("streaming", "STREAM MIX  (BROADCAST)", "stream", SS_ORANGE),
        ):
            bus_card = QFrame(self.stream_frame)
            bus_card.setObjectName("Card")
            b_lay = QVBoxLayout(bus_card)
            b_lay.setContentsMargins(8, 8, 8, 8)
            b_lay.setSpacing(6)

            bh = QHBoxLayout()
            bi = QLabel(bus_card)
            bi.setPixmap(make_icon(b_icon, b_acc, 15).pixmap(15, 15))
            bt = QLabel(btitle, bus_card)
            bt.setFont(ui_font(10, bold=True))
            bt.setStyleSheet(f"color: {b_acc}; letter-spacing: 0.5px;")
            bh.addWidget(bi)
            bh.addWidget(bt)
            bh.addStretch(1)
            b_lay.addLayout(bh)

            row_f = QHBoxLayout()
            row_f.setSpacing(6)
            for rkey, rlbl in strips:
                st = SonarFaderStrip(
                    rkey,
                    rlbl,
                    accent=ROLE_COLORS.get(rkey, b_acc),
                    compact=True,
                    show_enable=(rkey != "master"),
                    show_preset=False,
                    show_device_combo=(rkey == "master"),
                    parent=bus_card,
                )
                st.volumeChanged.connect(lambda v, m, b=bus, rk=rkey: self._on_stream_fader(b, rk, v, m))
                st.enableChanged.connect(lambda en, b=bus, rk=rkey: self._on_stream_enable(b, rk, en))
                if rkey == "master":
                    flow = "render" if bus == "monitoring" else "stream"
                    st.deviceIdSelected.connect(lambda did, fl=flow: self._on_select_device_id(fl, did))
                row_f.addWidget(st, stretch=1)
                self.stream_faders[(bus, rkey)] = st
            b_lay.addLayout(row_f)
            sf_lay.addWidget(bus_card, stretch=1)
        lay.addWidget(self.stream_frame)

        # Drag & Drop App Routing Board
        self.routing_board = AppRoutingBoard(self.view_mixer)
        self.routing_board.refreshRequested.connect(self.refresh_sessions)
        self.routing_board.routeRequested.connect(self._on_route_app)
        self.routing_board.volumeChanged.connect(self._on_app_volume)
        self.routing_board.muteToggled.connect(self._on_app_mute)
        lay.addWidget(self.routing_board)
        lay.addStretch(1)

    # ------------------------------------------------------------------ Playback Channel View
    def _build_channel_view(self) -> None:
        lay = QVBoxLayout(self.view_channel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # Card 1: Configuration / Preset Header + Quick Favorite Chips
        hero = QFrame(self.view_channel)
        hero.setObjectName("Card")
        hlay = QVBoxLayout(hero)
        hlay.setContentsMargins(14, 12, 14, 12)
        hlay.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        c1_g, c2_g = role_gradient_pair("game")
        self.lbl_chan_badge = QLabel("GAME", hero)
        self.lbl_chan_badge.setFont(ui_font(10, bold=True))
        self.lbl_chan_badge.setStyleSheet(
            f"background-color: {qss_gradient(c1_g, c2_g)}; color: #091018; border-radius: 6px; padding: 5px 12px;"
        )
        top_row.addWidget(self.lbl_chan_badge)

        self.btn_chan_preset = ElidedButton("Preset: Flat (Reference)  (360) ▾", hero)
        self.btn_chan_preset.setObjectName("AccentBtn")
        self.btn_chan_preset.setMinimumWidth(160)
        self.btn_chan_preset.setMaximumWidth(370)
        self.btn_chan_preset.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.btn_chan_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_chan_preset.clicked.connect(self._open_preset_modal)
        top_row.addWidget(self.btn_chan_preset)

        self.btn_chan_fav = QPushButton("☆", hero)
        self.btn_chan_fav.setFixedSize(34, 30)
        self.btn_chan_fav.setStyleSheet("padding: 0px; font-size: 14px;")
        self.btn_chan_fav.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_chan_fav.setToolTip("Pin / Unpin preset to Quick Favorites")
        self.btn_chan_fav.clicked.connect(self._toggle_current_favorite)
        top_row.addWidget(self.btn_chan_fav)

        self.sw_chan_en = SonarToggleSwitch("DSP Active", checked=True, accent=ROLE_COLORS["game"], parent=hero)
        self.sw_chan_en.toggled.connect(self._on_chan_global_toggle)
        top_row.addWidget(self.sw_chan_en)
        top_row.addStretch(1)

        for label, cb in (
            ("Save Copy", self._save_preset_copy),
            ("Import", self._import_preset),
            ("Export", self._export_preset),
            ("PipeWire", self._export_dsp_config),
        ):
            b = QPushButton(label, hero)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(cb)
            top_row.addWidget(b)
        hlay.addLayout(top_row)

        # Quick Favorite Picks + Individual Physical Output Row
        qrow = QHBoxLayout()
        qrow.setSpacing(6)
        qlbl = QLabel("Quick Presets:", hero)
        qlbl.setFont(ui_font(9))
        qlbl.setStyleSheet(f"color: {TEXT_MUTED};")
        qrow.addWidget(qlbl)
        self.quick_chips_wrap = QWidget(hero)
        self.quick_chips_lay = QHBoxLayout(self.quick_chips_wrap)
        self.quick_chips_lay.setContentsMargins(0, 0, 0, 0)
        self.quick_chips_lay.setSpacing(6)
        qrow.addWidget(self.quick_chips_wrap)
        qrow.addStretch(1)

        out_lbl = QLabel("Physical Output:", hero)
        out_lbl.setFont(ui_font(9))
        out_lbl.setStyleSheet(f"color: {TEXT_MUTED};")
        self.cmb_chan_device = ElidedComboBox(hero)
        self.cmb_chan_device.setMinimumWidth(140)
        self.cmb_chan_device.setMaximumWidth(230)
        self.cmb_chan_device.currentIndexChanged.connect(self._on_chan_device_combo)
        qrow.addWidget(out_lbl)
        qrow.addWidget(self.cmb_chan_device)
        hlay.addLayout(qrow)
        lay.addWidget(hero)

        # Card 2: Hero 10-Band Parametric EQ
        self.chan_eq = ParametricEQWidget(VirtualAudioDevice.GAME.value, parent=self.view_channel)
        self.chan_eq.configChanged.connect(self._schedule_config_save)
        lay.addWidget(self.chan_eq)

        # Card Row 3: Quick Tone Arc Dials + Smart Volume (Left) | 7.1 Spatial Audio (Right)
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(12)

        # Left Card: Tone Dials + Smart Volume
        tone_card = QFrame(self.view_channel)
        tone_card.setObjectName("Card")
        tlay = QVBoxLayout(tone_card)
        tlay.setContentsMargins(14, 12, 14, 12)
        tlay.setSpacing(10)

        tlbl = QLabel("TONE ENHANCERS  &  SMART VOLUME", tone_card)
        tlbl.setFont(ui_font(11, bold=True))
        tlbl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        tlay.addWidget(tlbl)

        dials_grid = QGridLayout()
        dials_grid.setSpacing(8)
        self.knob_gain = SonarArcKnob("Output Gain", -12.0, 12.0, step=0.5, accent=SS_ORANGE, has_toggle=False, parent=tone_card)
        self.knob_gain.changed.connect(lambda _en, val: self._set_cfg_val("generalGain", val))
        dials_grid.addWidget(self.knob_gain, 0, 0)

        self._tone_knobs: dict[str, SonarArcKnob] = {}
        for idx, (tkey, tlabel) in enumerate(
            (("bassBoostState", "Bass"), ("voiceClarityState", "Voice Clarity"), ("trebleBoostState", "Treble")),
            start=1,
        ):
            kn = SonarArcKnob(tlabel, -12.0, 12.0, step=0.5, accent=SONAR_BLUE, has_toggle=True, parent=tone_card)
            kn.changed.connect(lambda en, val, k=tkey: self._on_tone_knob(k, en, val))
            dials_grid.addWidget(kn, idx // 2, idx % 2)
            self._tone_knobs[tkey] = kn
        tlay.addLayout(dials_grid)

        # Smart Volume box
        sv_box = QFrame(tone_card)
        sv_box.setObjectName("InsetCard")
        sv_lay = QVBoxLayout(sv_box)
        sv_lay.setContentsMargins(10, 10, 10, 10)
        sv_lay.setSpacing(8)

        sv_top = QHBoxLayout()
        self.sw_sv = SonarToggleSwitch("Smart Volume (Auto Leveler)", checked=False, accent=SONAR_BLUE, parent=sv_box)
        self.sw_sv.toggled.connect(lambda _v: self._on_smart_vol_change())
        sv_top.addWidget(self.sw_sv)
        sv_top.addStretch(1)
        sv_lay.addLayout(sv_top)

        self.seg_sv_loud = SegmentedBar(
            [
                (LoudnessType.SOFT.value, "Soft (-27dB)"),
                (LoudnessType.BALANCED.value, "Balanced (-18dB)"),
                (LoudnessType.EXTREME.value, "Extreme (-9dB)"),
            ],
            selected=LoudnessType.BALANCED.value,
            accent=SONAR_BLUE,
            parent=sv_box,
        )
        self.seg_sv_loud.changed.connect(lambda _v: self._on_smart_vol_change())
        sv_lay.addWidget(self.seg_sv_loud)

        self.sl_sv_lvl = SonarHorizontalSlider(
            "Smart Volume Trim", -12.0, 12.0, 0.0, step=0.5, unit="dB", accent=SONAR_BLUE, default_val=0.0, parent=sv_box
        )
        self.sl_sv_lvl.valueChanged.connect(lambda _v: self._on_smart_vol_change())
        sv_lay.addWidget(self.sl_sv_lvl)
        tlay.addWidget(sv_box)
        tlay.addStretch(1)

        bottom_row.addWidget(tone_card, stretch=2)

        # Right Card: 7.1 Spatial Audio
        self.spatial_panel = SpatialAudioWidget(self.view_channel)
        self.spatial_panel.configChanged.connect(self._schedule_config_save)
        bottom_row.addWidget(self.spatial_panel, stretch=3)

        lay.addLayout(bottom_row)
        lay.addStretch(1)

    # ------------------------------------------------------------------ Microphone View
    def _build_mic_view(self) -> None:
        lay = QVBoxLayout(self.view_mic)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        mic_accent = ROLE_COLORS["chatCapture"]

        # Header Preset Card (2 clean rows matching Channel View so nothing clips at narrow widths)
        hdr = QFrame(self.view_mic)
        hdr.setObjectName("Card")
        hvlay = QVBoxLayout(hdr)
        hvlay.setContentsMargins(14, 12, 14, 12)
        hvlay.setSpacing(10)

        hrow1 = QHBoxLayout()
        hrow1.setSpacing(8)
        c1_m, c2_m = role_gradient_pair("chatCapture", mic_accent)
        badge = QLabel("MICROPHONE", hdr)
        badge.setFont(ui_font(10, bold=True))
        badge.setStyleSheet(
            f"background-color: {qss_gradient(c1_m, c2_m)}; color: #FFFFFF; border-radius: 6px; padding: 5px 12px;"
        )
        hrow1.addWidget(badge)

        self.btn_mic_preset = ElidedButton("Mic Preset ▾", hdr)
        self.btn_mic_preset.setObjectName("AccentBtn")
        self.btn_mic_preset.setMinimumWidth(160)
        self.btn_mic_preset.setMaximumWidth(370)
        self.btn_mic_preset.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.btn_mic_preset.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_preset.clicked.connect(self._open_preset_modal)
        hrow1.addWidget(self.btn_mic_preset)

        self.sw_mic_en = SonarToggleSwitch("Mic DSP Active", checked=True, accent=mic_accent, parent=hdr)
        self.sw_mic_en.toggled.connect(self._on_mic_global_toggle)
        hrow1.addWidget(self.sw_mic_en)
        hrow1.addStretch(1)

        for label, cb in (
            ("Save Copy", self._save_preset_copy),
            ("Import", self._import_preset),
            ("Export JSON", self._export_preset),
        ):
            b = QPushButton(label, hdr)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(cb)
            hrow1.addWidget(b)
        hvlay.addLayout(hrow1)

        hrow2 = QHBoxLayout()
        hrow2.setSpacing(8)
        mic_sub = QLabel("Real-time ClearCast voice cleanup & 10-band mic EQ", hdr)
        mic_sub.setFont(ui_font(9))
        mic_sub.setStyleSheet(f"color: {TEXT_MUTED};")
        hrow2.addWidget(mic_sub)
        hrow2.addStretch(1)

        mic_dev_lbl = QLabel("Physical Mic:", hdr)
        mic_dev_lbl.setFont(ui_font(9))
        mic_dev_lbl.setStyleSheet(f"color: {TEXT_MUTED};")
        self.cmb_mic_device = ElidedComboBox(hdr)
        self.cmb_mic_device.setMinimumWidth(180)
        self.cmb_mic_device.setMaximumWidth(280)
        self.cmb_mic_device.currentIndexChanged.connect(self._on_mic_device_combo)
        hrow2.addWidget(mic_dev_lbl)
        hrow2.addWidget(self.cmb_mic_device)
        hvlay.addLayout(hrow2)
        lay.addWidget(hdr)

        # Split Row: ClearCast Noise Suite (Left) + Mic Test Studio (Right)
        top_split = QHBoxLayout()
        top_split.setSpacing(12)

        dsp_card = QFrame(self.view_mic)
        dsp_card.setObjectName("Card")
        dlay = QVBoxLayout(dsp_card)
        dlay.setContentsMargins(14, 12, 14, 12)
        dlay.setSpacing(10)

        dtl = QLabel("CLEARCAST AI  &  VOICE PROCESSING CHAIN", dsp_card)
        dtl.setFont(ui_font(11, bold=True))
        dtl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        dlay.addWidget(dtl)

        mgrid = QGridLayout()
        mgrid.setSpacing(8)
        mgrid.setColumnStretch(0, 1)
        mgrid.setColumnStretch(1, 1)
        self._mic_controls: dict[str, tuple[SonarToggleSwitch, SonarHorizontalSlider]] = {}
        mic_specs = [
            ("noiseCancelingState", "ClearCast Noise Cancellation", 0.0, 1.0, 0.05, "%"),
            ("impactNoiseReductionState", "Keyboard & Click Removal", 0.0, 1.0, 0.05, "%"),
            ("noiseGateState", "Noise Gate Threshold", -85.0, -5.0, 1.0, "dB"),
            ("volumeStabilizerState", "Compressor / Volume Stabilizer", 0.0, 1.0, 0.05, "%"),
            ("noiseReductionState", "Background Hum Reduction", 0.0, 1.0, 0.05, "%"),
            ("automaticNoiseGateState", "Auto Gate Sensitivity", -12.0, 12.0, 0.5, "dB"),
        ]
        for idx, (mkey, mlabel, lo, hi, stp, unit) in enumerate(mic_specs):
            box = QFrame(dsp_card)
            box.setObjectName("InsetCard")
            blay = QVBoxLayout(box)
            blay.setContentsMargins(10, 8, 10, 8)
            blay.setSpacing(4)
            sw = SonarToggleSwitch(mlabel, checked=False, accent=mic_accent, parent=box)
            sw.toggled.connect(lambda _v, k=mkey: self._on_mic_dsp_change(k))
            sl = SonarHorizontalSlider("Strength", lo, hi, lo, step=stp, unit=unit, accent=mic_accent, parent=box)
            sl.valueChanged.connect(lambda _v, k=mkey: self._on_mic_dsp_change(k))
            blay.addWidget(sw)
            blay.addWidget(sl)
            mgrid.addWidget(box, idx // 2, idx % 2)
            self._mic_controls[mkey] = (sw, sl)
        dlay.addLayout(mgrid)

        self.sw_aec = SonarToggleSwitch("Acoustic Echo Cancellation (AEC)", checked=False, accent=mic_accent, parent=dsp_card)
        self.sw_aec.toggled.connect(self._on_aec_change)
        dlay.addWidget(self.sw_aec)
        top_split.addWidget(dsp_card, stretch=2)

        # Right: Mic Test A/B Studio
        studio = QFrame(self.view_mic)
        studio.setObjectName("Card")
        slay = QVBoxLayout(studio)
        slay.setContentsMargins(14, 12, 14, 12)
        slay.setSpacing(8)

        stl = QLabel("MIC TEST  (A/B COMPARISON)", studio)
        stl.setFont(ui_font(11, bold=True))
        stl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        slay.addWidget(stl)

        self.btn_mic_rec = QPushButton("●  1. Record 6s Sample", studio)
        self.btn_mic_rec.setObjectName("AccentBtn")
        self.btn_mic_rec.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_rec.clicked.connect(self._toggle_mic_record)

        self.btn_mic_play = QPushButton("▶  2. Play Recording Loop", studio)
        self.btn_mic_play.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_play.clicked.connect(self._play_mic_recording)

        self.seg_mic_ab = SegmentedBar(
            [("proc", "Processed"), ("raw", "Raw Bypass")],
            selected="proc",
            accent=mic_accent,
            parent=studio,
        )
        self.seg_mic_ab.changed.connect(self._on_mic_ab_changed)

        self.btn_mic_mon = QPushButton("Live Sidetone Monitor: OFF", studio)
        self.btn_mic_mon.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mic_mon.clicked.connect(self._toggle_mic_monitor)

        slay.addWidget(self.btn_mic_rec)
        slay.addWidget(self.btn_mic_play)
        slay.addWidget(self.seg_mic_ab)
        slay.addWidget(self.btn_mic_mon)
        slay.addSpacing(4)

        lbl_r = QLabel("Raw Input Level", studio)
        lbl_r.setFont(ui_font(8))
        lbl_r.setStyleSheet(f"color: {TEXT_MUTED};")
        self.meter_mic_raw = _LevelMeterBar(mic_accent, studio)
        lbl_p = QLabel("Processed Voice Level", studio)
        lbl_p.setFont(ui_font(8))
        lbl_p.setStyleSheet(f"color: {TEXT_MUTED};")
        self.meter_mic_proc = _LevelMeterBar(OK, studio)

        slay.addWidget(lbl_r)
        slay.addWidget(self.meter_mic_raw)
        slay.addWidget(lbl_p)
        slay.addWidget(self.meter_mic_proc)
        slay.addStretch(1)

        top_split.addWidget(studio, stretch=1)
        lay.addLayout(top_split)

        # Bottom: Microphone 10-Band Parametric EQ
        self.mic_eq = ParametricEQWidget(VirtualAudioDevice.CHAT_CAPTURE.value, parent=self.view_mic)
        self.mic_eq.configChanged.connect(self._schedule_config_save)
        lay.addWidget(self.mic_eq)
        lay.addStretch(1)

    # ------------------------------------------------------------------ Backup Switch Wiring
    def _wire_backup_view(self) -> None:
        self.view_backup.deviceSelected.connect(self._on_select_device_id)
        self.view_backup.channelTargetChanged.connect(self._on_channel_device_selected)
        self.view_backup.fallbackChanged.connect(self._on_fallback_lists_changed)
        self.view_backup.activateBridgeRequested.connect(self._toggle_bridge)
        self.view_backup.setOsDefaultRequested.connect(self._set_os_default_output)
        self.view_backup.exportPipewireRequested.connect(self._export_dsp_config)
        self.view_backup.openSoundSettingsRequested.connect(self._open_os_sound_settings)
        self.view_backup.kvBoolChanged.connect(self._on_backup_kv_bool_changed)

    # ------------------------------------------------------------------ Navigation & State Sync
    def switch_tab(self, tab_key: str) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        self.active_tab = tab_key
        with self._activity_lock:
            self._activity_tab_snap = tab_key
        for key, (btn, underline, accent) in self._tab_btns.items():
            active = key == tab_key
            icon_key = key if key != "settings" else "backup"
            btn.setIcon(make_icon(icon_key, TEXT_PRIMARY if active else TEXT_MUTED, 14))
            btn.setStyleSheet(
                f"QPushButton {{ background-color: transparent; color: {TEXT_PRIMARY if active else TEXT_SECONDARY}; "
                f"border: none; padding: 7px 4px; font-size: 10px; font-weight: {'700' if active else '600'}; }}"
                f"QPushButton:hover {{ color: {TEXT_PRIMARY}; }}"
            )
            c1, c2 = role_gradient_pair(key, accent)
            underline.setStyleSheet(
                f"background-color: {qss_gradient(c1, c2) if active else 'transparent'}; border-radius: 1px; border: none;"
            )

        for rkey, rbtn in self._rail_btns.items():
            is_act = (rkey == tab_key) or (rkey == "game" and tab_key in ("game", "chatRender", "media", "aux"))
            rbtn.setStyleSheet(
                f"QPushButton {{ background-color: {qss_gradient('rgba(255, 30, 122, 0.20)', 'rgba(255, 154, 0, 0.20)') if is_act else 'transparent'}; "
                f"border: 1px solid {'#FF6B2B' if is_act else 'transparent'}; border-radius: 9px; }}"
                f"QPushButton:hover {{ background-color: {BG_ELEVATED}; }}"
            )

        if tab_key == "mixer":
            self.stack.setCurrentWidget(self.view_mixer)
            self.render_mixer()
        elif tab_key in ("game", "chatRender", "media", "aux"):
            self.active_role = tab_key
            self.stack.setCurrentWidget(self.view_channel)
            self.render_channel_view()
        elif tab_key == "chatCapture":
            self.active_role = VirtualAudioDevice.CHAT_CAPTURE.value
            self.stack.setCurrentWidget(self.view_mic)
            self.render_mic_view()
        elif tab_key == "settings":
            self.stack.setCurrentWidget(self.view_backup)
            self._sync_backup_view()

        self.stack.updateGeometry()
        self.scroll.verticalScrollBar().setValue(0)
        self._pulse_meter.sync_targets(
            self.sessions,
            include_mic=(tab_key == VirtualAudioDevice.CHAT_CAPTURE.value),
        )

    def refresh_all_state(self) -> None:
        self.selected_configs = self.store.get_selected_configs()
        self.refresh_devices_and_virtual()
        self.audio._refresh_device_baseline()
        self.refresh_sessions()
        self.switch_tab(self.active_tab)

    def _on_audio_device_event(self, payload: dict[str, Any]) -> None:
        if not self._closed:
            self._ipc_bridge.deviceChangeRequested.emit(payload)

    def _on_audio_devices_changed(self, payload: Any) -> None:
        if self._closed:
            return
        self.refresh_devices_and_virtual()
        if isinstance(payload, dict) and payload.get("virtualRecreated"):
            self._pulse_meter.reset_channels()
            self.refresh_sessions()
        elif self._ui_visible:
            self._pulse_meter.sync_targets(
                self.sessions,
                force_channels=True,
                include_mic=(self.active_tab == VirtualAudioDevice.CHAT_CAPTURE.value),
            )
        if self._ui_visible and isinstance(payload, dict):
            def_out = str(payload.get("defaultRender") or "")
            def_cap = str(payload.get("defaultCapture") or "")
            out_name = next((d["name"] for d in self.devices if d["id"] == def_out), def_out)
            cap_name = next((d["name"] for d in self.devices if d["id"] == def_cap), def_cap)
            if out_name:
                self.show_toast(f"Audio device active: {out_name}")
            elif cap_name:
                self.show_toast(f"Microphone active: {cap_name}")

    def _on_backup_kv_bool_changed(self, key: str, val: bool) -> None:
        self.store.set_kv(key, "true" if val else "false")
        if key == "IS_FALLBACK_ENABLED":
            self.audio._on_dsp_topology_event("fallback_toggle")

    def refresh_devices_and_virtual(self) -> None:
        self.devices = [d.to_dict() for d in self.audio.backend.list_devices(include_virtual=True)]
        self.virtual_status = self.audio.get_virtual_status()
        self._render_device_combos()
        self._render_virtual_status()
        self._sync_backup_view()

    def _physical_device_pools(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        renders = [
            d for d in self.devices
            if d["data_flow"] == "render" and not d.get("is_virtual") and not str(d.get("id", "")).startswith("lordos_voice_")
        ]
        if not renders:
            renders = [d for d in self.devices if d["data_flow"] == "render" and not d.get("is_virtual")]
        if not renders:
            renders = [d for d in self.devices if d["data_flow"] == "render"]
        captures = [
            d for d in self.devices
            if d["data_flow"] == "capture" and not d.get("is_virtual") and not str(d.get("id", "")).startswith("lordos_voice_")
        ]
        if not captures:
            captures = [d for d in self.devices if d["data_flow"] == "capture" and not d.get("is_virtual")]
        if not captures:
            captures = [d for d in self.devices if d["data_flow"] == "capture"]
        return renders, captures

    def _render_device_combos(self) -> None:
        renders, captures = self._physical_device_pools()
        sel_out = self.store.get_kv("SELECTED_OUTPUT_DEVICE", "")
        sel_str = self.store.get_kv("SELECTED_STREAM_OUTPUT_DEVICE", "")

        def _pick_id(wanted_id: str, devs: list[dict[str, Any]], flow: str) -> str:
            if any(d["id"] == wanted_id for d in devs):
                return wanted_id
            eff_fb = self.audio._default_physical_device(flow) or ""
            if any(d["id"] == eff_fb for d in devs):
                return eff_fb
            def_dev = next((d for d in devs if d.get("is_default")), devs[0] if devs else None)
            return def_dev["id"] if def_dev else ""

        eff_out_id = _pick_id(sel_out, renders, "render")
        eff_str_id = _pick_id(sel_str or sel_out, renders, "render")
        render_opts = [(d["name"], d["id"]) for d in renders]
        stream_opts = [(f"{d['name']} [{d['sample_rate']}Hz]", d["id"]) for d in renders]
        cap_opts = [(d["name"], d["id"]) for d in captures]

        self.classic_faders["master"].setDeviceOptions(render_opts, eff_out_id)
        for r in PLAYBACK_ROLES:
            tgt = self.audio.get_effective_channel_target(r.value) or eff_out_id
            self.classic_faders[r.value].setDeviceOptions(render_opts, tgt)
        mic_tgt = self.audio.get_effective_channel_target(VirtualAudioDevice.CHAT_CAPTURE.value) or _pick_id(
            self.store.get_kv("SELECTED_CAPTURE_DEVICE", ""), captures, "capture"
        )
        self.classic_faders["chatCapture"].setDeviceOptions(cap_opts, mic_tgt)

        self.stream_faders[("monitoring", "master")].setDeviceOptions(stream_opts, eff_out_id)
        self.stream_faders[("streaming", "master")].setDeviceOptions(stream_opts, eff_str_id)
        self._sync_channel_device_combos()

    def _sync_channel_device_combos(self) -> None:
        renders, captures = self._physical_device_pools()
        prev_sup = self._suppress_ui
        self._suppress_ui = True
        try:
            # Playback channel tab combo (direct physical devices only)
            chan_tgt = self.audio.get_effective_channel_target(self.active_role) or ""
            chan_opts = [(d["name"], d["id"]) for d in renders]
            cur_chan_opts = [(self.cmb_chan_device.itemText(i), self.cmb_chan_device.itemData(i)) for i in range(self.cmb_chan_device.count())]
            cur_chan_sel = self.cmb_chan_device.currentData() if self.cmb_chan_device.currentIndex() >= 0 else None
            if cur_chan_opts != chan_opts or cur_chan_sel != chan_tgt:
                self.cmb_chan_device.clear()
                sel_idx = 0
                for idx, (dname, did) in enumerate(chan_opts):
                    self.cmb_chan_device.addItem(dname, did)
                    if did == chan_tgt:
                        sel_idx = idx
                if chan_opts:
                    self.cmb_chan_device.setCurrentIndex(sel_idx)

            # Mic tab combo (direct physical microphones only)
            mic_tgt = self.audio.get_effective_channel_target(VirtualAudioDevice.CHAT_CAPTURE.value) or ""
            mic_opts = [(d["name"], d["id"]) for d in captures]
            cur_mic_opts = [(self.cmb_mic_device.itemText(i), self.cmb_mic_device.itemData(i)) for i in range(self.cmb_mic_device.count())]
            cur_mic_sel = self.cmb_mic_device.currentData() if self.cmb_mic_device.currentIndex() >= 0 else None
            if cur_mic_opts != mic_opts or cur_mic_sel != mic_tgt:
                self.cmb_mic_device.clear()
                mic_idx = 0
                for idx, (dname, did) in enumerate(mic_opts):
                    self.cmb_mic_device.addItem(dname, did)
                    if did == mic_tgt:
                        mic_idx = idx
                if mic_opts:
                    self.cmb_mic_device.setCurrentIndex(mic_idx)
        finally:
            self._suppress_ui = prev_sup

    def _render_virtual_status(self) -> None:
        vs = self.virtual_status
        ready = int(vs.get("readyChannels", 0))
        total = int(vs.get("totalChannels", 5))
        active = bool(vs.get("bridgeActive")) or ready == total
        if active:
            self.btn_bridge_top.setText(f"● Sinks {ready}/{total}")
            self.btn_bridge_top.setToolTip("PipeWire Virtual Sinks active — click to refresh routing")
            self.btn_bridge_top.setStyleSheet(
                f"QPushButton {{ background-color: {qss_gradient('rgba(16, 185, 129, 0.20)', 'rgba(6, 182, 212, 0.20)')}; color: #86EFAC; "
                f"border: 1px solid rgba(34, 197, 94, 0.45); border-radius: 6px; padding: 5px 9px; font-size: 11px; font-weight: 700; }}"
            )
            self.btn_rail_bridge.setIcon(make_icon("aux", OK, 18))
        else:
            self.btn_bridge_top.setText(f"○ Sinks {ready}/{total}")
            self.btn_bridge_top.setToolTip("Click to activate PipeWire Virtual Sinks")
            self.btn_bridge_top.setStyleSheet(
                f"QPushButton {{ background-color: {qss_gradient('rgba(245, 158, 11, 0.18)', 'rgba(255, 94, 43, 0.18)')}; color: {WARN}; "
                f"border: 1px solid rgba(245, 158, 11, 0.45); border-radius: 6px; padding: 5px 9px; font-size: 11px; font-weight: 700; }}"
            )
            self.btn_rail_bridge.setIcon(make_icon("aux", WARN, 18))
        self.view_backup.update_virtual_status(vs)

    def _sync_backup_view(self) -> None:
        self.view_backup.bind_state(
            devices=self.devices,
            sel_out=self.store.get_kv("SELECTED_OUTPUT_DEVICE", ""),
            sel_cap=self.store.get_kv("SELECTED_CAPTURE_DEVICE", ""),
            sel_stream=self.store.get_kv("SELECTED_STREAM_OUTPUT_DEVICE", ""),
            prio_render=self.store.get_json("FALLBACK_DEVICES_RENDER", []),
            prio_capture=self.store.get_json("FALLBACK_DEVICES_CAPTURE", []),
            excluded=self.store.get_json("EXCLUDED_DEVICES", []),
            fb_en=self.store.get_bool("IS_FALLBACK_ENABLED", True),
            fb_boot=self.store.get_bool("IS_FALLBACK_ON_REBOOT_ENABLED", True),
            link_all=self.store.get_bool("IS_RENDER_LINK_ALL_ENABLED", False),
            virtual_status=self.virtual_status,
            eff_out=self.audio._default_physical_device("render") or "",
            eff_cap=self.audio._default_physical_device("capture") or "",
        )

    @staticmethod
    def _session_sig(sessions: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [
            (
                str(s.get("id")),
                str(s.get("displayName")),
                str(s.get("channel")),
                bool(s.get("muted")),
                bool(s.get("playing", False)),
                round(float(s.get("volume", 1.0)), 2),
            )
            for s in sessions
        ]

    def refresh_sessions(self) -> None:
        bindings = self.store.get_json("VIRTUAL_BINDINGS", {})
        self.sessions = self.audio.backend.list_sessions(bindings)
        self._last_session_sig = self._session_sig(self.sessions)
        self.routing_board.render(self.sessions, self.virtual_status.get("channels", {}))
        self._pulse_meter.sync_targets(
            self.sessions,
            force_channels=True,
            include_mic=(self.active_tab == VirtualAudioDevice.CHAT_CAPTURE.value),
        )
        with self._activity_lock:
            self._activity_sessions_snap = list(self.sessions)
            self._live_sessions = {str(s["id"]) for s in self.sessions if s.get("playing")}

    def _auto_poll_sessions(self) -> None:
        if self._closed or self.active_tab != "mixer" or self.routing_board.is_interacting():
            return
        bindings = self.store.get_json("VIRTUAL_BINDINGS", {})
        new_sessions = self.audio.backend.list_sessions(bindings)
        sig = self._session_sig(new_sessions)
        if sig != self._last_session_sig:
            self.sessions = new_sessions
            self._last_session_sig = sig
            self.routing_board.render(self.sessions, self.virtual_status.get("channels", {}))
        self._pulse_meter.sync_targets(
            new_sessions,
            include_mic=(self.active_tab == VirtualAudioDevice.CHAT_CAPTURE.value),
        )
        with self._activity_lock:
            self._activity_sessions_snap = list(new_sessions)
            self._live_sessions = {str(s["id"]) for s in new_sessions if s.get("playing")}

    # ------------------------------------------------------------------ Mixer Handlers
    def render_mixer(self) -> None:
        vols = self.store.get_volume_snapshot()
        is_stream = vols["mode"] == ModeId.STREAM.value
        self.seg_mode.setValue(vols["mode"])
        self.lbl_mode_desc.setText(
            "Dual-bus: Personal Monitoring + OBS Stream Output" if is_stream else "Unified personal audio output"
        )
        self.chatmix_dial.setBalance(vols["chatMix"])

        for role in ALL_ROLES:
            cfg = self.selected_configs.get(role.value)
            if cfg:
                self.classic_faders[role.value].setPresetName(cfg["name"])

        if is_stream:
            self.classic_frame.hide()
            self.stream_frame.show()
            for bus in ("monitoring", "streaming"):
                bdata = vols["stream"][bus]
                self.stream_faders[(bus, "master")].sync(bdata["master"]["volume"], bdata["master"]["muted"])
                for r in ALL_ROLES:
                    cd = bdata["channels"][r.value]
                    self.stream_faders[(bus, r.value)].sync(cd["volume"], cd["muted"], cd["enabled"])
        else:
            self.stream_frame.hide()
            self.classic_frame.show()
            c = vols["classic"]
            self.classic_faders["master"].sync(c["master"]["volume"], c["master"]["muted"])
            for r in ALL_ROLES:
                cd = c["channels"][r.value]
                self.classic_faders[r.value].sync(cd["volume"], cd["muted"])
        self.view_mixer.updateGeometry()
        self.stack.updateGeometry()

    def _set_mode(self, mode: str) -> None:
        self.store.set_kv("MODE", mode)
        self.audio.queue_channel_volume({})
        self.render_mixer()
        self.show_toast(f"Switched to {mode.title()} mixer mode")

    def _on_chatmix_change(self, bal: float) -> None:
        self.store.set_kv("CHATMIX_BALANCE", f"{bal:.3f}")
        self.audio.queue_channel_volume({})

    def _on_classic_fader(self, role: str, vol: float, muted: bool) -> None:
        if role == "master":
            self.store.set_kv_many({
                "CLASSIC_MASTER_VOLUME": f"{clamp(vol, 0.0, 1.0):.3f}",
                "CLASSIC_MASTER_MUTE": "true" if muted else "false",
            })
            self.audio.queue_channel_volume({})
            return
        linked = self.audio.adjust_linked_render_volumes("classic", role, vol, muted)
        for other_rk, other_vol in linked.items():
            if other_rk != role and other_rk in self.classic_faders:
                other_strip = self.classic_faders[other_rk]
                other_strip.sync(other_vol, other_strip._muted)

    def _on_stream_fader(self, bus: str, role: str, vol: float, muted: bool) -> None:
        if role == "master":
            self.store.set_kv_many({
                f"STREAM_{bus}_MASTER_VOLUME": f"{clamp(vol, 0.0, 1.0):.3f}",
                f"STREAM_{bus}_MASTER_MUTE": "true" if muted else "false",
            })
            self.audio.queue_channel_volume({})
            return
        linked = self.audio.adjust_linked_render_volumes("stream", role, vol, muted, bus=bus)
        for other_rk, other_vol in linked.items():
            if other_rk != role and (bus, other_rk) in self.stream_faders:
                other_strip = self.stream_faders[(bus, other_rk)]
                other_strip.sync(other_vol, other_strip._muted, other_strip._enabled)

    def _on_stream_enable(self, bus: str, role: str, enabled: bool) -> None:
        self.store.set_kv(f"STREAM_{bus}_{role}_ENABLED", "true" if enabled else "false")
        self.audio.queue_channel_volume({})

    def _on_route_app(self, sid: str, _pid: int, name: str, channel: str) -> None:
        ok = self.audio.backend.move_session_to_channel(sid, channel)
        if not ok:
            self.show_toast(f"Activate Virtual Sinks first before moving {name}")
            return
        if name:
            routes = self.store.get_json("APP_ROUTES", {})
            if not isinstance(routes, dict):
                routes = {}
            if channel == "unassigned":
                routes.pop(name, None)
            else:
                routes[name] = channel
            self.store.set_kv("APP_ROUTES", routes)
        for s in self.sessions:
            if str(s.get("id")) == str(sid):
                s["channel"] = channel
        with self._activity_lock:
            self._activity_sessions_snap = list(self.sessions)
        self._last_session_sig = self._session_sig(self.sessions)
        self.routing_board.render(self.sessions, self.virtual_status.get("channels", {}))
        self.show_toast(f"Moved {name} -> {ROLE_LABELS.get(channel, 'Default Output')}")

    def _on_app_volume(self, sid: str, _pid: int, vol: float) -> None:
        for s in self.sessions:
            if str(s.get("id")) == str(sid):
                s["volume"] = round(float(vol), 3)
        self._last_session_sig = self._session_sig(self.sessions)
        self.audio.queue_session_volume(sid, vol)

    def _on_app_mute(self, sid: str, _pid: int, muted: bool) -> None:
        self.audio.backend.set_session_volume(sid, muted=muted)
        self.refresh_sessions()

    # ------------------------------------------------------------------ Playback Channel View
    def _current_cfg_row(self) -> dict[str, Any]:
        return self.selected_configs[self.active_role]

    def _render_quick_preset_chips(self, role: str, active_id: str) -> None:
        while self.quick_chips_lay.count():
            item = self.quick_chips_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        cfgs = self.store.list_configs(role)
        favs = [c for c in cfgs if c.get("isFavorite")]
        active_cfgs = [c for c in cfgs if c["id"] == active_id]
        picks: list[dict[str, Any]] = []
        seen: set[str] = set()
        for src in (favs, active_cfgs, cfgs):
            for c in src:
                if c["id"] not in seen:
                    picks.append(c)
                    seen.add(c["id"])
                if len(picks) >= 5:
                    break
            if len(picks) >= 5:
                break

        accent = ROLE_COLORS.get(role, SONAR_BLUE)
        c1, c2 = role_gradient_pair(role, accent)
        fg_chip = best_text_on_gradient(c1, c2)
        for c in picks:
            active = c["id"] == active_id
            b = ElidedButton(c["name"], self.quick_chips_wrap)
            b.setMinimumWidth(44)
            b.setMaximumWidth(165)
            b.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if active:
                b.setToolTip(f"{c['name']} — click to restore original preset settings")
                b.setStyleSheet(
                    f"QPushButton {{ background-color: {qss_gradient(c1, c2)}; color: {fg_chip}; border: none; "
                    f"border-radius: 5px; padding: 4px 7px; font-size: 10px; font-weight: 700; }}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton {{ background-color: {BG_INSET}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                    f"border-radius: 5px; padding: 4px 7px; font-size: 10px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {TEXT_PRIMARY}; border-color: {accent}; }}"
                )
            b.clicked.connect(lambda _c=False, cid=c["id"]: self._activate_preset_id(cid))
            self.quick_chips_lay.addWidget(b)

    def _sync_preset_modified_label(self, role: str) -> None:
        row = self.selected_configs.get(role)
        if not row:
            return
        count = self._role_preset_counts.get(role)
        if count is None:
            count = len(self.store.list_configs(role))
            self._role_preset_counts[role] = count
        mod_suffix = " *" if row.get("isModified") else ""
        if role == VirtualAudioDevice.CHAT_CAPTURE.value:
            self.btn_mic_preset.setText(f"Mic Preset: {row['name']}{mod_suffix} ({count}) ▾")
        elif role == self.active_role:
            self.btn_chan_preset.setText(f"Preset: {row['name']}{mod_suffix}  ({count}) ▾")

    def render_channel_view(self) -> None:
        row = self._current_cfg_row()
        data = row["data"]
        role = self.active_role
        col = ROLE_COLORS.get(role, SS_ORANGE)
        c1, c2 = role_gradient_pair(role, col)
        fg_badge = best_text_on_gradient(c1, c2)
        all_cfgs = self.store.list_configs(role)
        self._role_preset_counts[role] = len(all_cfgs)

        self._suppress_ui = True
        try:
            self.lbl_chan_badge.setText(ROLE_LABELS.get(role, role).upper())
            self.lbl_chan_badge.setStyleSheet(
                f"background-color: {qss_gradient(c1, c2)}; color: {fg_badge}; border-radius: 6px; padding: 5px 12px;"
            )
            self.sw_chan_en.setAccent(col)
            self.sw_chan_en.setChecked(bool(data.get("globalEnableState", True)), emit=False)
            mod_suffix = " *" if row.get("isModified") else ""
            self.btn_chan_preset.setText(f"Preset: {row['name']}{mod_suffix}  ({len(all_cfgs)}) ▾")
            self.btn_chan_fav.setText("★" if row.get("isFavorite") else "☆")
            self._render_quick_preset_chips(role, row["id"])

            self.chan_eq.bind_config(role, data)
            self.knob_gain.setState(True, float(data.get("generalGain", 0.0)), accent=col)
            for tkey, knob in self._tone_knobs.items():
                st = data.get(tkey, {})
                knob.setState(bool(st.get("enabled", False)), float(st.get("value", 0.0)), accent=col)

            sv = data.get("smartVolume", {})
            self.sw_sv.setAccent(col)
            self.sw_sv.setChecked(bool(sv.get("enabled", False)), emit=False)
            self.seg_sv_loud.setValue(str(sv.get("loudness", LoudnessType.BALANCED.value)), accent=col)
            self.sl_sv_lvl.setAccent(col)
            self.sl_sv_lvl.setValue(float(sv.get("volumeLevel", 0.0)), notify=False)

            self.spatial_panel.bind_config(data, accent=col)
        finally:
            self._suppress_ui = False
        self._sync_channel_device_combos()

    def _schedule_config_save(self) -> None:
        if self._suppress_ui:
            return
        self._pending_save_role = self.active_role
        row = self._current_cfg_row()
        self.audio.sync_role_dsp(self.active_role, row["data"])
        self._save_timer.start()

    def _flush_config_save(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        role = self._pending_save_role or self.active_role
        self._pending_save_role = None
        row = self.selected_configs.get(role)
        if not row:
            return
        updated = self.store.save_active_config_data(role, row["data"])
        if updated:
            row["isModified"] = bool(updated.get("isModified", False))
            row["updatedAt"] = updated.get("updatedAt", row.get("updatedAt"))
            self._sync_preset_modified_label(role)

    def _set_cfg_val(self, key: str, val: float) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"][key] = round(float(val), 2)
        if key == "generalGain":
            self.chan_eq.redraw()
        self._schedule_config_save()

    def _on_chan_global_toggle(self, enabled: bool) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"]["globalEnableState"] = bool(enabled)
        self.chan_eq.redraw()
        self._schedule_config_save()

    def _on_tone_knob(self, key: str, enabled: bool, val: float) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"][key] = {"enabled": bool(enabled), "value": round(float(val), 2)}
        self.chan_eq.redraw()
        self._schedule_config_save()

    def _on_smart_vol_change(self) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"]["smartVolume"] = {
            "enabled": bool(self.sw_sv.isChecked()),
            "loudness": self.seg_sv_loud.value(),
            "volumeLevel": round(self.sl_sv_lvl.value(), 2),
        }
        self._schedule_config_save()

    # ------------------------------------------------------------------ Mic View Handlers
    def render_mic_view(self) -> None:
        row = self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]
        data = row["data"]
        all_cfgs = self.store.list_configs(VirtualAudioDevice.CHAT_CAPTURE.value)
        self._role_preset_counts[VirtualAudioDevice.CHAT_CAPTURE.value] = len(all_cfgs)
        self._suppress_ui = True
        try:
            self.sw_mic_en.setChecked(bool(data.get("globalEnableState", True)), emit=False)
            mod_suffix = " *" if row.get("isModified") else ""
            self.btn_mic_preset.setText(f"Mic Preset: {row['name']}{mod_suffix} ({len(all_cfgs)}) ▾")
            for mkey, (sw, sl) in self._mic_controls.items():
                st = data.get(mkey, {})
                sw.setChecked(bool(st.get("enabled", False)), emit=False)
                sl.setValue(float(st.get("value", sl.track.min_val)), notify=False)
            self.sw_aec.setChecked(bool(data.get("acousticEchoCancelingState", False)), emit=False)
            self.mic_eq.bind_config(VirtualAudioDevice.CHAT_CAPTURE.value, data)
        finally:
            self._suppress_ui = False
        self._sync_channel_device_combos()

    def _on_mic_global_toggle(self, enabled: bool) -> None:
        if self._suppress_ui:
            return
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"]["globalEnableState"] = bool(enabled)
        self.mic_eq.redraw()
        self._schedule_config_save()

    def _on_mic_dsp_change(self, key: str) -> None:
        if self._suppress_ui:
            return
        sw, sl = self._mic_controls[key]
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"][key] = {
            "enabled": bool(sw.isChecked()),
            "value": round(sl.value(), 3),
        }
        self._schedule_config_save()

    def _on_aec_change(self, enabled: bool) -> None:
        if self._suppress_ui:
            return
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"]["acousticEchoCancelingState"] = bool(enabled)
        self._schedule_config_save()

    def _sync_mic_studio_buttons(self) -> None:
        rec_txt = "■  1. Stop Recording" if self.audio._mic_recording else "●  1. Record 6s Sample"
        if self.btn_mic_rec.text() != rec_txt:
            self.btn_mic_rec.setText(rec_txt)
        play_txt = "■  2. Stop Loop" if self.audio._mic_playback_active else "▶  2. Play Recording Loop"
        if self.btn_mic_play.text() != play_txt:
            self.btn_mic_play.setText(play_txt)
        mon_txt = "Live Sidetone Monitor: ON" if self.audio._mic_monitoring else "Live Sidetone Monitor: OFF"
        if self.btn_mic_mon.text() != mon_txt:
            self.btn_mic_mon.setText(mon_txt)

    def _toggle_mic_monitor(self) -> None:
        if self.audio._mic_monitoring:
            self.audio.stop_mic_test()
        else:
            res = self.audio.set_mic_monitoring(True)
            if not res.get("monitoring"):
                self.show_toast(res.get("error") or "Mic monitor unavailable")
        self._sync_mic_studio_buttons()

    def _toggle_mic_record(self) -> None:
        if self.audio._mic_recording:
            res = self.audio.stop_mic_record_only()
            self._sync_mic_studio_buttons()
            self.show_toast(
                f"Recorded {res.get('durationSec', 0)}s sample — click Play Recording Loop"
                if res.get("hasRecording")
                else "Stopped microphone recording"
            )
            return
        res = self.audio.start_mic_record(6.0)
        self._sync_mic_studio_buttons()
        self.show_toast("Recording 6s microphone sample..." if res.get("recording") else (res.get("error") or "Mic record failed"))

    def _play_mic_recording(self) -> None:
        if self.audio._mic_playback_active:
            self.audio.stop_mic_test()
            self._sync_mic_studio_buttons()
            self.show_toast("Stopped microphone loop")
            return
        res = self.audio.stop_mic_record_and_play(bypass=self._mic_rec_bypass)
        self._sync_mic_studio_buttons()
        if res.get("playing"):
            self.show_toast(f"Playing {res.get('durationSec', 0)}s loop")
        else:
            self.show_toast(res.get("error") or "Record a sample first")

    def _on_mic_ab_changed(self, mode: str) -> None:
        self._mic_rec_bypass = mode == "raw"
        self.audio.set_mic_playback_bypass(self._mic_rec_bypass)

    # ------------------------------------------------------------------ Presets & Export
    def _activate_preset_id(self, cid: str) -> None:
        role = self.active_role
        if self._save_timer.isActive():
            self._save_timer.stop()
            if self._pending_save_role and self._pending_save_role != role:
                self._flush_config_save()
            else:
                self._pending_save_role = None
        row = self.store.select_config(cid)
        if row:
            target_role = row["vad"]
            self.selected_configs[target_role] = row
            self.audio.sync_dsps_from_store()
            if target_role in self.classic_faders:
                self.classic_faders[target_role].setPresetName(row["name"])
            if target_role == VirtualAudioDevice.CHAT_CAPTURE.value:
                self.render_mic_view()
            elif target_role == self.active_role:
                self.render_channel_view()
            self.show_toast(f"Preset applied: {row['name']}")

    def _open_preset_modal(self) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        role = self.active_role
        configs = self.store.list_configs(role)
        sel_row = self.selected_configs[role]
        sel_id = sel_row["id"]
        sel_mod = bool(sel_row.get("isModified", False))

        def _on_fav(cid: str) -> None:
            cur = next((c for c in self.store.list_configs(role) if c["id"] == cid), None)
            if cur:
                self.store.set_favorite(cid, not bool(cur.get("isFavorite")))
                self.selected_configs = self.store.get_selected_configs()
                cur_sel = self.selected_configs[role]
                dlg.update_configs(
                    self.store.list_configs(role),
                    cur_sel["id"],
                    selected_modified=bool(cur_sel.get("isModified", False)),
                )
                if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                    self.render_mic_view()
                else:
                    self.render_channel_view()

        def _on_del(cid: str) -> None:
            if self.store.delete_config(cid):
                self.selected_configs = self.store.get_selected_configs()
                self.audio.sync_dsps_from_store()
                if role in self.classic_faders and role in self.selected_configs:
                    self.classic_faders[role].setPresetName(self.selected_configs[role]["name"])
                if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                    self.render_mic_view()
                else:
                    self.render_channel_view()
                cur_sel = self.selected_configs[role]
                dlg.update_configs(
                    self.store.list_configs(role),
                    cur_sel["id"],
                    selected_modified=bool(cur_sel.get("isModified", False)),
                )
                self.show_toast("Deleted custom preset")

        dlg = PresetBrowserDialog(
            self.root,
            role,
            ROLE_LABELS.get(role, role),
            configs,
            sel_id,
            on_select=self._activate_preset_id,
            on_toggle_fav=_on_fav,
            on_delete=_on_del,
            selected_modified=sel_mod,
        )
        dlg.exec()

    def _toggle_current_favorite(self) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        row = self._current_cfg_row()
        upd = self.store.set_favorite(row["id"], not bool(row.get("isFavorite")))
        if upd:
            row["isFavorite"] = bool(upd.get("isFavorite"))
            row["favoritePosition"] = int(upd.get("favoritePosition", -1))
            self.render_channel_view()

    def _save_preset_copy(self) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        row = self._current_cfg_row()
        name = ask_dark_text(self.root, "Save Custom Preset", "Preset name:", f"{row['name']} (Custom)")
        if not name:
            return
        created = self.store.create_config(name=name, vad=self.active_role, data=row["data"], select=True)
        self.selected_configs[self.active_role] = created
        self.audio.sync_dsps_from_store()
        if self.active_role in self.classic_faders:
            self.classic_faders[self.active_role].setPresetName(created["name"])
        if self.active_role == VirtualAudioDevice.CHAT_CAPTURE.value:
            self.render_mic_view()
        else:
            self.render_channel_view()
        self.show_toast(f"Saved preset: {created['name']}")

    def _export_preset(self) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        row = self._current_cfg_row()
        path, _ = QFileDialog.getSaveFileName(self.root, "Export Sonar Preset", f"{row['name']}.json", "JSON preset (*.json)")
        if path:
            Path(path).write_text(json.dumps(export_sonar_payload(row), indent=2), encoding="utf-8")
            self.show_toast(f"Exported -> {Path(path).name}")

    def _import_preset(self) -> None:
        if self._save_timer.isActive():
            self._flush_config_save()
        path, _ = QFileDialog.getOpenFileName(self.root, "Import Sonar Preset", "", "JSON files (*.json)")
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            name, vad, cfg_data = parse_sonar_import_payload(payload, fallback_vad=self.active_role)
            created = self.store.create_config(name=name, vad=vad, data=cfg_data, select=True)
            self.selected_configs[vad] = created
            self.audio.sync_dsps_from_store()
            if vad in self.classic_faders:
                self.classic_faders[vad].setPresetName(created["name"])
            self.switch_tab(vad if vad in {k for k, *_ in SONAR_TABS} else self.active_tab)
            self.show_toast(f"Imported preset: {created['name']}")
        except Exception as exc:
            self.show_toast(f"Import failed: {exc}")

    def _export_dsp_config(self) -> None:
        playback_keys = {r.value for r in PLAYBACK_ROLES}
        role = self.active_role if self.active_role in playback_keys else VirtualAudioDevice.GAME.value
        sel = self.selected_configs.get(role) or self.selected_configs[VirtualAudioDevice.GAME.value]
        out_path = self.audio.backend.write_pipewire_filter_chain(sel["data"], role=role)
        self.show_toast(f"Exported PipeWire filter-chain: {out_path}")

    # ------------------------------------------------------------------ Device / Virtual Sinks / Audition
    def _on_chan_device_combo(self, idx: int) -> None:
        if self._suppress_ui or idx < 0:
            return
        did = str(self.cmb_chan_device.itemData(idx) or "")
        self._on_channel_device_selected(self.active_role, did)

    def _on_mic_device_combo(self, idx: int) -> None:
        if self._suppress_ui or idx < 0:
            return
        did = str(self.cmb_mic_device.itemData(idx) or "")
        self._on_channel_device_selected(VirtualAudioDevice.CHAT_CAPTURE.value, did)

    def _on_channel_device_selected(self, role: str, device_id: str) -> None:
        self.virtual_status = self.audio.set_channel_target_device(role, device_id)
        self._render_device_combos()
        self._render_virtual_status()
        self._sync_backup_view()
        label = ROLE_LABELS.get(role, role)
        if device_id:
            dev_name = next((d["name"] for d in self.devices if d["id"] == device_id), device_id)
            self.show_toast(f"Routed OpenSonar_{label} -> {dev_name}")
        else:
            self.show_toast(f"Routed OpenSonar_{label} -> Default Hardware")

    def _on_select_device_id(self, flow: str, did: str) -> None:
        if flow == "render":
            self.store.set_kv("SELECTED_OUTPUT_DEVICE", did)
            if self.audio._bridge_active:
                self.virtual_status = self.audio.start_virtual_bridge()
            self.show_toast(f"Master physical output set: {did}")
        elif flow == "capture":
            self.store.set_kv("SELECTED_CAPTURE_DEVICE", did)
            self.virtual_status = self.audio.set_channel_target_device(VirtualAudioDevice.CHAT_CAPTURE.value, did)
            self.show_toast(f"Default microphone set: {did}")
        elif flow == "stream":
            self.store.set_kv("SELECTED_STREAM_OUTPUT_DEVICE", did)
            self.show_toast(f"Stream output set: {did}")
        self._render_device_combos()
        self._render_virtual_status()
        self._sync_backup_view()

    def _on_fallback_lists_changed(self) -> None:
        pr, pc, exc = self.view_backup.export_fallback_lists()
        self.store.set_kv("FALLBACK_DEVICES_RENDER", pr)
        self.store.set_kv("FALLBACK_DEVICES_CAPTURE", pc)
        self.store.set_kv("EXCLUDED_DEVICES", exc)
        self.audio._on_dsp_topology_event("fallback_lists_changed")
        self.show_toast("Updated Backup Device Switch priority & exclusions")

    def _set_os_default_output(self) -> None:
        did = self.store.get_kv("SELECTED_OUTPUT_DEVICE", "") or (self.audio._default_physical_device("render") or "")
        if not did:
            self.show_toast("Select a playback device first")
            return
        res = self.audio.backend.set_default_endpoint(did)
        self.show_toast("Updated Linux default playback sink" if res.get("ok") else "Could not update default sink")

    def _open_os_sound_settings(self) -> None:
        ok = self.audio.backend.open_sound_settings()
        self.show_toast("Opened Sound Settings" if ok else "Install pavucontrol to launch mixer settings")

    def _toggle_bridge(self) -> None:
        self.virtual_status = self.audio.start_virtual_bridge()
        self.devices = [d.to_dict() for d in self.audio.backend.list_devices(include_virtual=True)]
        self._render_device_combos()
        self._render_virtual_status()
        self._sync_backup_view()
        self.refresh_sessions()
        self.show_toast(
            "Activated PipeWire virtual sinks (OpenSonar_Game/Chat/Media/Aux/Mic)"
            if self.virtual_status.get("bridgeActive")
            else (self.virtual_status.get("bridgeError") or "PipeWire/PulseAudio unavailable")
        )

    def _toggle_sample_play(self) -> None:
        if self._sample_playing:
            self.audio.stop_sample()
            self._sample_playing = None
            self.btn_sample_play.setText(" Play")
            self.btn_sample_play.setIcon(make_icon("play", "#FFFFFF", 13))
            self.show_toast("Stopped audio preview")
        else:
            sid = self.cmb_sample.currentText()
            role = self.active_role if self.active_tab not in ("mixer", "settings") else VirtualAudioDevice.GAME.value
            self.audio.play_sample(role=role, sample_id=sid, bypass=self._sample_bypass)
            self._sample_playing = sid
            self._sample_role = role
            self.btn_sample_play.setText(" Stop")
            self.btn_sample_play.setIcon(make_icon("stop", "#FFFFFF", 13))
            self.show_toast(f"Playing '{sid}' preview via {ROLE_LABELS.get(role, role)} DSP")

    def _toggle_sample_bypass(self) -> None:
        self._sample_bypass = not self._sample_bypass
        self.audio.set_sample_bypass(self._sample_bypass)
        self.btn_sample_byp.setText("DSP: BYPASS" if self._sample_bypass else "DSP: ON")

    # ------------------------------------------------------------------ Meters, Live Activity & Lifecycle
    def _activity_poll_loop(self) -> None:
        while not self._closed and not self._activity_stop.is_set():
            if not self._ui_visible_event.wait(timeout=1.0):
                continue
            if self._closed or self._activity_stop.is_set():
                break
            if self._ui_visible:
                try:
                    with self._activity_lock:
                        sess_snap = list(self._activity_sessions_snap)
                        tab_snap = self._activity_tab_snap
                    self._pulse_meter.sync_targets(
                        sess_snap,
                        include_mic=(tab_snap == VirtualAudioDevice.CHAT_CAPTURE.value),
                    )
                    act = self.audio.backend.get_active_audio_activity()
                    ch = dict(act.get("channels") or {})
                    sess = set(act.get("sessions") or set())
                    with self._activity_lock:
                        self._live_channels = ch
                        self._live_sessions = sess
                except Exception:
                    pass
            if self._activity_stop.wait(0.25):
                break

    def _tick_animations(self) -> None:
        if self._closed or self.active_tab != "mixer":
            return
        with self._activity_lock:
            live_ch = dict(self._live_channels)
            live_sess = set(self._live_sessions)
        with self._meter_lock:
            internal_meters = dict((self._latest_meters or {}).get("meters") or {})

        snap = self._pulse_meter.snapshot()
        snap_ready = bool(snap.get("ready"))
        snap_ch = snap.get("channels") or {}
        snap_sess = snap.get("sessions") or {}

        if self._sample_playing:
            live_ch[self._sample_role] = True
            live_ch["master"] = True
        if self.audio._mic_monitoring or self.audio._mic_recording or self.audio._mic_playback_active:
            live_ch[VirtualAudioDevice.CHAT_CAPTURE.value] = True

        # Smooth per-channel levels in real time (snappy attack, clean decay)
        ch_active: dict[str, bool] = {}
        ch_levels: dict[str, float] = {}
        ch_has_real: dict[str, bool] = {}
        for rk, fader in self.classic_faders.items():
            int_lvl = float(internal_meters.get(rk, 0.0))
            real_stream_ok = snap_ready and (
                self._pulse_meter.has_channel_stream(rk)
                or (rk == "master" and any(self._pulse_meter.has_channel_stream(r) for r in ("game", "chatRender", "media", "aux")))
            )
            raw_lvl = max(float(snap_ch.get(rk, 0.0)), int_lvl)
            if fader._muted or fader._volume <= 0.01:
                raw_lvl = 0.0
            prev = self._smooth_ch.get(rk, 0.0)
            s_lvl = (0.76 * raw_lvl + 0.24 * prev) if raw_lvl >= prev else (prev * 0.68)
            if s_lvl < 0.004:
                s_lvl = 0.0
            self._smooth_ch[rk] = s_lvl
            ch_levels[rk] = s_lvl
            ch_has_real[rk] = real_stream_ok or (int_lvl > 0.008)
            if real_stream_ok and not (self._sample_playing and rk in (self._sample_role, "master")) and not (
                rk == VirtualAudioDevice.CHAT_CAPTURE.value and (self.audio._mic_monitoring or self.audio._mic_recording or self.audio._mic_playback_active)
            ):
                # Synced directly to actual measured PipeWire PCM envelope (<40ms latency)
                ch_active[rk] = s_lvl > 0.008
            else:
                ch_active[rk] = bool(live_ch.get(rk, False))

        eff_sess: set[str] = set()
        eff_sess_lvls: dict[str, float] = {}
        all_sids = set(self.routing_board._card_controls.keys()) | set(live_sess) | set(snap_sess.keys())
        for sid in all_sids:
            has_mon = snap_ready and self._pulse_meter.has_session_stream(sid)
            raw_s = float(snap_sess.get(sid, 0.0))
            prev_s = self._smooth_sess.get(sid, 0.0)
            s_val = (0.76 * raw_s + 0.24 * prev_s) if raw_s >= prev_s else (prev_s * 0.68)
            if s_val < 0.004:
                s_val = 0.0
            self._smooth_sess[sid] = s_val
            if has_mon:
                eff_sess_lvls[sid] = s_val
                if s_val > 0.008:
                    eff_sess.add(sid)
            elif sid in live_sess:
                eff_sess.add(sid)

        any_active = any(ch_active.values()) or bool(eff_sess)
        if any_active:
            self._anim_phase = (self._anim_phase + 0.04) % 1.0

        for rk, fader in self.classic_faders.items():
            lvl_arg = ch_levels[rk] if ch_has_real[rk] else None
            fader.set_playing(ch_active[rk], self._anim_phase, level=lvl_arg)
        for (_bus, rk), fader in self.stream_faders.items():
            lvl_arg = ch_levels.get(rk) if ch_has_real.get(rk) else None
            fader.set_playing(ch_active.get(rk, False), self._anim_phase, level=lvl_arg)
        self.routing_board.set_live_playing(eff_sess, self._anim_phase, session_levels=eff_sess_lvls)

    def _on_meter_packet(self, payload: dict[str, Any]) -> None:
        with self._meter_lock:
            self._latest_meters = payload

    def _poll_meters(self) -> None:
        if self._closed:
            return
        with self._meter_lock:
            pkt = dict(self._latest_meters) if self._latest_meters else None

        meters = dict(pkt.get("meters", {})) if pkt else {}
        if self._pulse_meter.is_ready():
            snap_ch = self._pulse_meter.snapshot().get("channels") or {}
            for rk, val in snap_ch.items():
                if val > float(meters.get(rk, 0.0)):
                    meters[rk] = val

        if self.active_tab != "mixer":
            for rk, fader in self.classic_faders.items():
                fader.set_meter(float(meters.get(rk, 0.0)))
            for (_bus, rk), fader in self.stream_faders.items():
                fader.set_meter(float(meters.get(rk, 0.0)))
        if self.active_tab == "chatCapture":
            self._sync_mic_studio_buttons()
            self.meter_mic_raw.setLevel(float(meters.get("chatCapture", 0.0)))
            self.meter_mic_proc.setLevel(float(meters.get("micProcessed", 0.0)))

    def show_toast(self, msg: str) -> None:
        self.lbl_toast.setText(msg)

    def hide_to_background(self) -> None:
        self._ui_visible = False
        self._ui_visible_event.clear()
        self._pulse_meter.pause()
        self._meter_timer.stop()
        self._anim_timer.stop()
        self._session_timer.stop()
        if self._allow_background and self._tray is None:
            self._setup_tray()
        if self.root.isVisible():
            self.root.hide()
        if self._tray is not None and not self._notified_bg:
            self._notified_bg = True
            try:
                self._tray.showMessage(
                    __app_name__,
                    "OpenSonar continues running in the background. Re-open from dock or app drawer.",
                    self._win_icon,
                    3000,
                )
            except Exception:
                pass

    def request_show(self) -> None:
        self._ipc_bridge.showRequested.emit()

    def request_quit(self) -> None:
        self._ipc_bridge.quitRequested.emit()

    def request_refresh(self) -> None:
        self._ipc_bridge.refreshRequested.emit()

    def show_window(self) -> None:
        if self._closed:
            return
        self._ui_visible = True
        self._ui_visible_event.set()
        self._pulse_meter.start()
        self._pulse_meter.sync_targets(
            self.sessions,
            force_channels=True,
            include_mic=(self.active_tab == VirtualAudioDevice.CHAT_CAPTURE.value),
        )
        if not self._meter_timer.isActive():
            self._meter_timer.start()
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        if not self._session_timer.isActive():
            self._session_timer.start()
        self.root.show()
        self.root.showNormal()
        self.root.raise_()
        self.root.activateWindow()
        QTimer.singleShot(0, self.refresh_devices_and_virtual)
        QTimer.singleShot(0, self.refresh_sessions)

    def _handle_close_event(self, event) -> bool:
        if self._allow_background and not self._force_quit:
            event.ignore()
            self.hide_to_background()
            return True
        self.close()
        return False

    def quit_app(self) -> None:
        self._force_quit = True
        self.close()
        try:
            self.app.quit()
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._force_quit = True
        self._ui_visible = False
        self._activity_stop.set()
        self._ui_visible_event.set()
        if self._activity_thread.is_alive():
            self._activity_thread.join(timeout=1.5)
        self._pulse_meter.shutdown()
        self._meter_timer.stop()
        self._anim_timer.stop()
        self._session_timer.stop()
        self.audio.remove_meter_listener(self._meter_listener)
        self.audio.remove_device_listener(self._device_listener)
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._flush_config_save()
        if self._tray is not None:
            try:
                self._tray.hide()
            except Exception:
                pass
        if self._on_quit_cb:
            self._on_quit_cb()
        try:
            self.root.close()
        except Exception:
            pass

    def run(self, start_hidden: bool = False) -> int:
        if start_hidden and self._allow_background:
            self.hide_to_background()
        else:
            self._ui_visible = True
            self._ui_visible_event.set()
            self._pulse_meter.start()
            self._pulse_meter.sync_targets(
                self.sessions,
                force_channels=True,
                include_mic=(self.active_tab == VirtualAudioDevice.CHAT_CAPTURE.value),
            )
            self.root.show()
        return self.app.exec()
