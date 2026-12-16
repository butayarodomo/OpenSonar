"""OpenSonar Linux Native Desktop UI: sidebar navigation, quick-tune tone controls, EQ, spatial, mic & routing."""

from __future__ import annotations

import json
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from .. import __app_name__, __version__
from ..audio_manager import AudioManager
from ..audio_samples import SAMPLE_IDS
from ..models import ALL_ROLES, LoudnessType, ModeId, PLAYBACK_ROLES, VirtualAudioDevice, clamp
from ..presets import export_sonar_payload, parse_sonar_import_payload
from ..store import SonarStore
from .eq_canvas import ParametricEQPanel
from .preset_dialog import PresetModalDialog, ask_dark_string
from .routing_board import AppRoutingBoard
from .spatial_canvas import SpatialAudioPanel
from .theme import (
    ACCENT,
    BG,
    BORDER,
    CARD,
    DANGER,
    FONT_BOLD,
    FONT_SMALL,
    FONT_SUBTITLE,
    FONT_TINY,
    FONT_TITLE,
    INPUT_BG,
    MUTED,
    OK,
    PANEL,
    ROLE_COLORS,
    ROLE_LABELS,
    SIDEBAR_BG,
    TEXT,
    WARN,
    ChatMixBalanceCanvas,
    HorizontalSliderCanvas,
    ScrollableFrame,
    VerticalFaderStrip,
    apply_ttk_dark_theme,
)

SIDEBAR_TABS = [
    ("mixer", "Mixer & Apps", "Balance channels and drag apps onto virtual devices", ACCENT),
    ("game", "Gaming", "Footstep clarity, presets, EQ, and 7.1 surround", ROLE_COLORS["game"]),
    ("chatRender", "Chat", "Voice clarity for Discord, TeamSpeak, and calls", ROLE_COLORS["chatRender"]),
    ("media", "Media", "Warm music, movies, and browser playback tuning", ROLE_COLORS["media"]),
    ("aux", "Aux", "Secondary audio channel and custom routing", ROLE_COLORS["aux"]),
    ("chatCapture", "Microphone", "Noise cancel, de-clicker, gate, and mic A/B test", ROLE_COLORS["chatCapture"]),
    ("settings", "Settings", "Output hardware, PipeWire virtual sinks, and export", MUTED),
]


class OpenSonarApp:
    """Ergonomic Linux-native Tkinter audio hub connected directly in-process to SonarStore & AudioManager."""

    def __init__(
        self,
        store: SonarStore,
        audio: AudioManager,
        on_quit_cb=None,
        allow_background: bool = True,
    ) -> None:
        self.store = store
        self.audio = audio
        self._on_quit_cb = on_quit_cb
        self._allow_background = bool(allow_background)
        self._force_quit = False

        self.root = tk.Tk(className="open-sonar")
        self.root.title(f"{__app_name__} v{__version__} — Linux Native Audio")
        self.root.geometry("1280x860")
        self.root.minsize(920, 650)
        apply_ttk_dark_theme(self.root)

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

        self._save_timer: str | None = None
        self._meter_timer: str | None = None
        self._cmd_timer: str | None = None
        self._cmd_queue: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._ui_visible = True
        self._pending_save_role: str | None = None
        self._role_preset_counts: dict[str, int] = {}
        self._suppress_ui = False
        self._sample_playing: str | None = None
        self._sample_bypass = False
        self._mic_rec_bypass = False
        self._closed = False

        self._build_shell()
        self.refresh_all_state()
        self.root.protocol("WM_DELETE_WINDOW", self._handle_close)
        self._meter_timer = self.root.after(70, self._poll_meters)
        self._cmd_timer = self.root.after(100, self._drain_cmd_queue)

    # ------------------------------------------------------------------ App Shell (Sidebar + Header + Workspace)
    def _build_shell(self) -> None:
        container = tk.Frame(self.root, bg=BG)
        container.pack(fill="both", expand=True)

        # Left Navigation Sidebar
        sidebar = tk.Frame(container, width=215, bg=SIDEBAR_BG, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=14)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        brand = tk.Frame(sidebar, bg=SIDEBAR_BG)
        brand.pack(fill="x", pady=(0, 16))
        tk.Label(brand, text="◉ OpenSonar", bg=SIDEBAR_BG, fg=TEXT, font=FONT_TITLE).pack(anchor="w")
        tk.Label(brand, text=f"v{__version__}  •  Linux Pure Native", bg=SIDEBAR_BG, fg=MUTED, font=FONT_TINY).pack(anchor="w", pady=(2, 0))

        self._tab_btns: dict[str, tuple[tk.Frame, tk.Button]] = {}
        for key, label, _desc, dot_col in SIDEBAR_TABS:
            row = tk.Frame(sidebar, bg=SIDEBAR_BG, pady=2)
            row.pack(fill="x")
            accent_bar = tk.Frame(row, width=4, bg=SIDEBAR_BG)
            accent_bar.pack(side="left", fill="y", padx=(0, 4))
            btn = tk.Button(
                row,
                text=f"●  {label}",
                anchor="w",
                relief="flat",
                bd=0,
                padx=10,
                pady=8,
                font=FONT_BOLD,
                cursor="hand2",
                command=lambda k=key: self.switch_tab(k),
            )
            btn.pack(side="left", fill="x", expand=True)
            btn._dot_color = dot_col  # type: ignore[attr-defined]
            self._tab_btns[key] = (accent_bar, btn)

        # Bottom Virtual Sinks One-Click Status Card inside Sidebar
        v_box = tk.Frame(sidebar, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=10)
        v_box.pack(side="bottom", fill="x")
        tk.Label(v_box, text="VIRTUAL DEVICES", bg=CARD, fg=MUTED, font=FONT_TINY).pack(anchor="w")
        self.lbl_bridge = tk.Label(v_box, text="○ Checking PipeWire...", bg=CARD, fg=WARN, font=FONT_SMALL, anchor="w")
        self.lbl_bridge.pack(fill="x", pady=(3, 8))
        self.btn_bridge = ttk.Button(v_box, text="Activate Virtual Sinks", style="Accent.TButton", command=self._toggle_bridge)
        self.btn_bridge.pack(fill="x")

        # Main Right Column
        right_col = tk.Frame(container, bg=BG)
        right_col.pack(side="left", fill="both", expand=True)

        # Clean Slim Header Bar
        top = tk.Frame(right_col, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=10)
        top.pack(fill="x")

        title_wrap = tk.Frame(top, bg=PANEL)
        title_wrap.pack(side="left", fill="x", expand=True)
        self.lbl_page_title = tk.Label(title_wrap, text="Mixer & Apps", bg=PANEL, fg=TEXT, font=FONT_TITLE, anchor="w")
        self.lbl_page_title.pack(anchor="w")
        self.lbl_page_sub = tk.Label(title_wrap, text="", bg=PANEL, fg=MUTED, font=FONT_SMALL, anchor="w")
        self.lbl_page_sub.pack(anchor="w")

        # Compact Device + Audio Audition Toolbar
        tools = tk.Frame(top, bg=PANEL)
        tools.pack(side="right")

        tk.Label(tools, text="Headphones:", bg=PANEL, fg=MUTED, font=FONT_SMALL).pack(side="left", padx=(0, 4))
        self.var_quick_out = tk.StringVar()
        self.cmb_quick_out = ttk.Combobox(tools, textvariable=self.var_quick_out, state="readonly", width=22)
        self.cmb_quick_out.pack(side="left", padx=(0, 12))
        self.cmb_quick_out.bind("<<ComboboxSelected>>", lambda _e: self._on_select_device("render", self.var_quick_out.get()))

        tk.Label(tools, text="Audition:", bg=PANEL, fg=MUTED, font=FONT_SMALL).pack(side="left", padx=(0, 4))
        self.var_sample = tk.StringVar(value=SAMPLE_IDS[0])
        self.cmb_sample = ttk.Combobox(tools, textvariable=self.var_sample, values=list(SAMPLE_IDS), state="readonly", width=12)
        self.cmb_sample.pack(side="left", padx=(0, 4))
        self.btn_sample_play = ttk.Button(tools, text="▶ Play", style="Accent.TButton", command=self._toggle_sample_play)
        self.btn_sample_play.pack(side="left", padx=(0, 4))
        self.btn_sample_byp = ttk.Button(tools, text="DSP: ON", style="Dark.TButton", command=self._toggle_sample_bypass)
        self.btn_sample_byp.pack(side="left")

        # Scrollable Workspace
        self.scroll = ScrollableFrame(right_col, bg=BG)
        self.scroll.pack(fill="both", expand=True)
        self.body = tk.Frame(self.scroll.inner, bg=BG, padx=16, pady=14)
        self.body.pack(fill="both", expand=True)

        self.view_mixer = tk.Frame(self.body, bg=BG)
        self.view_channel = tk.Frame(self.body, bg=BG)
        self.view_mic = tk.Frame(self.body, bg=BG)
        self.view_settings = tk.Frame(self.body, bg=BG)

        self._build_mixer_view()
        self._build_channel_view()
        self._build_mic_view()
        self._build_settings_view()

        # Footer Status Strip
        foot = tk.Frame(right_col, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=5)
        foot.pack(fill="x", side="bottom")
        self.lbl_toast = tk.Label(foot, text="Ready — OpenSonar Linux Native Engine", bg=PANEL, fg=MUTED, font=FONT_SMALL, anchor="w")
        self.lbl_toast.pack(side="left", fill="x", expand=True)

    # ------------------------------------------------------------------ Mixer & Apps View
    def _build_mixer_view(self) -> None:
        # Step 1 Card: Mixer Mode + ChatMix
        top_card = tk.Frame(self.view_mixer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        top_card.pack(fill="x", pady=(0, 12))

        mode_row = tk.Frame(top_card, bg=CARD)
        mode_row.pack(fill="x", pady=(0, 10))
        tk.Label(mode_row, text="Volume Mixer", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(side="left")

        mode_pills = tk.Frame(mode_row, bg=CARD)
        mode_pills.pack(side="right")
        self.btn_mode_classic = tk.Button(
            mode_pills, text="Simple (Classic)", relief="flat", bd=0, padx=12, pady=5, cursor="hand2",
            command=lambda: self._set_mode(ModeId.CLASSIC.value),
        )
        self.btn_mode_classic.pack(side="left", padx=(0, 6))
        self.btn_mode_stream = tk.Button(
            mode_pills, text="Streamer (Dual Bus)", relief="flat", bd=0, padx=12, pady=5, cursor="hand2",
            command=lambda: self._set_mode(ModeId.STREAM.value),
        )
        self.btn_mode_stream.pack(side="left")

        self.chatmix_dial = ChatMixBalanceCanvas(top_card, 0.0, on_change=self._on_chatmix_change)
        self.chatmix_dial.pack(fill="x")

        # Classic & Streamer Faders
        strips = [("master", "Master")] + [(r.value, ROLE_LABELS[r.value]) for r in ALL_ROLES]
        self.classic_frame = tk.Frame(self.view_mixer, bg=BG)
        self.classic_faders: dict[str, VerticalFaderStrip] = {}
        for idx, (rkey, rlbl) in enumerate(strips):
            self.classic_frame.columnconfigure(idx, weight=1)
            st = VerticalFaderStrip(
                self.classic_frame,
                rlbl,
                color=ROLE_COLORS.get(rkey, ACCENT),
                on_change=lambda v, m, rk=rkey: self._on_classic_fader(rk, v, m),
            )
            st.grid(row=0, column=idx, padx=4, sticky="nsew")
            self.classic_faders[rkey] = st

        self.stream_frame = tk.Frame(self.view_mixer, bg=BG)
        self.stream_frame.columnconfigure(0, weight=1)
        self.stream_frame.columnconfigure(1, weight=1)
        self.stream_faders: dict[tuple[str, str], VerticalFaderStrip] = {}
        for b_idx, (bus, btitle) in enumerate((("monitoring", "My Headphones Mix"), ("streaming", "Stream Output Mix"))):
            bus_card = tk.Frame(self.stream_frame, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=10)
            bus_card.grid(row=0, column=b_idx, padx=(0 if b_idx == 0 else 5, 5 if b_idx == 0 else 0), sticky="nsew")
            tk.Label(bus_card, text=btitle, bg=CARD, fg=ACCENT, font=FONT_SUBTITLE).pack(anchor="w", pady=(0, 8))
            row_f = tk.Frame(bus_card, bg=CARD)
            row_f.pack(fill="x", expand=True)
            for c_idx, (rkey, rlbl) in enumerate(strips):
                row_f.columnconfigure(c_idx, weight=1)
                st = VerticalFaderStrip(
                    row_f, rlbl, color=ROLE_COLORS.get(rkey, ACCENT), compact=True, show_enable=(rkey != "master"),
                    on_change=lambda v, m, b=bus, rk=rkey: self._on_stream_fader(b, rk, v, m),
                    on_enable_change=lambda en, b=bus, rk=rkey: self._on_stream_enable(b, rk, en),
                )
                st.grid(row=0, column=c_idx, padx=2, sticky="nsew")
                self.stream_faders[(bus, rkey)] = st

        # Virtual Sink Summary Strip
        vcard = tk.Frame(self.view_mixer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=10)
        vcard.pack(fill="x", pady=(12, 12))
        vhead = tk.Frame(vcard, bg=CARD)
        vhead.pack(fill="x", pady=(0, 6))
        tk.Label(vhead, text="Linux Virtual Devices (PipeWire / PulseAudio)", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(side="left")
        ttk.Button(vhead, text="Rescan Devices", style="Dark.TButton", command=self.refresh_devices_and_virtual).pack(side="right")

        self.lbl_vguidance = tk.Label(vcard, text="", bg=CARD, fg=MUTED, font=FONT_SMALL, anchor="w", justify="left")
        self.lbl_vguidance.pack(fill="x", pady=(0, 6))

        vchips_row = tk.Frame(vcard, bg=CARD)
        vchips_row.pack(fill="x")
        self._vchip_labels: dict[str, tuple[tk.Label, tk.Label]] = {}
        for idx, r in enumerate(ALL_ROLES):
            vchips_row.columnconfigure(idx, weight=1)
            chip = tk.Frame(vchips_row, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=6)
            chip.grid(row=0, column=idx, padx=3, sticky="nsew")
            tk.Frame(chip, bg=ROLE_COLORS[r.value], height=2).pack(fill="x", pady=(0, 4))
            top_c = tk.Frame(chip, bg=INPUT_BG)
            top_c.pack(fill="x")
            tk.Label(top_c, text=ROLE_LABELS[r.value], bg=INPUT_BG, fg=TEXT, font=FONT_BOLD).pack(side="left")
            st_lbl = tk.Label(top_c, text="○ Off", bg=INPUT_BG, fg=WARN, font=FONT_TINY)
            st_lbl.pack(side="right")
            dev_lbl = tk.Label(chip, text=f"OpenSonar_{ROLE_LABELS[r.value]}", bg=INPUT_BG, fg=MUTED, font=FONT_TINY, anchor="w")
            dev_lbl.pack(fill="x", pady=(2, 0))
            self._vchip_labels[r.value] = (st_lbl, dev_lbl)

        # App Routing Board
        self.routing_board = AppRoutingBoard(
            self.view_mixer,
            on_refresh=self.refresh_sessions,
            on_route=self._on_route_app,
            on_volume=self._on_app_volume,
            on_mute=self._on_app_mute,
        )
        self.routing_board.pack(fill="x")

    # ------------------------------------------------------------------ Friendly Channel View
    def _build_channel_view(self) -> None:
        # Card 1: Preset & Quick Tone
        hero = tk.Frame(self.view_channel, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        hero.pack(fill="x", pady=(0, 12))

        top_row = tk.Frame(hero, bg=CARD)
        top_row.pack(fill="x", pady=(0, 10))
        self.lbl_chan_badge = tk.Label(top_row, text="GAME", bg=ACCENT, fg=BG, padx=12, pady=5, font=FONT_BOLD)
        self.lbl_chan_badge.pack(side="left", padx=(0, 10))

        self.btn_chan_preset = ttk.Button(top_row, text="Preset: Flat  (418) ▾", style="Accent.TButton", command=self._open_preset_modal)
        self.btn_chan_preset.pack(side="left", padx=(0, 8))

        self.var_chan_en = tk.BooleanVar(value=True)
        ttk.Checkbutton(top_row, text="DSP Enabled", variable=self.var_chan_en, style="Dark.TCheckbutton", command=self._on_chan_global_toggle).pack(side="left", padx=6)

        right_acts = tk.Frame(top_row, bg=CARD)
        right_acts.pack(side="right")
        self.btn_chan_fav = ttk.Button(right_acts, text="☆", style="Dark.TButton", command=self._toggle_current_favorite)
        self.btn_chan_fav.pack(side="left", padx=3)
        ttk.Button(right_acts, text="Save Copy", style="Dark.TButton", command=self._save_preset_copy).pack(side="left", padx=3)
        ttk.Button(right_acts, text="Import", style="Dark.TButton", command=self._import_preset).pack(side="left", padx=3)
        ttk.Button(right_acts, text="Export JSON", style="Dark.TButton", command=self._export_preset).pack(side="left", padx=3)
        ttk.Button(right_acts, text="Export PipeWire", style="Dark.TButton", command=self._export_dsp_config).pack(side="left", padx=(3, 0))

        # Quick Popular Picks Bar
        self.quick_presets_row = tk.Frame(hero, bg=CARD)
        self.quick_presets_row.pack(fill="x", pady=(0, 10))
        tk.Label(self.quick_presets_row, text="Quick Presets:", bg=CARD, fg=MUTED, font=FONT_SMALL).pack(side="left", padx=(0, 8))
        self.quick_preset_chips_wrap = tk.Frame(self.quick_presets_row, bg=CARD)
        self.quick_preset_chips_wrap.pack(side="left", fill="x", expand=True)

        # Quick Tone + Smart Volume Grid
        tgrid = tk.Frame(hero, bg=CARD)
        tgrid.pack(fill="x")
        for c in range(5):
            tgrid.columnconfigure(c, weight=1)

        f0 = tk.Frame(tgrid, bg=INPUT_BG, padx=10, pady=8)
        f0.grid(row=0, column=0, padx=3, sticky="nsew")
        self.sl_general_gain = HorizontalSliderCanvas(
            f0, "Output Gain", -12.0, 12.0, 0.0, step=0.5, unit="dB", color=ACCENT, bg=INPUT_BG,
            on_change=lambda v: self._set_cfg_val("generalGain", v),
        )
        self.sl_general_gain.pack(fill="x")

        self._tone_widgets: dict[str, tuple[tk.BooleanVar, HorizontalSliderCanvas]] = {}
        for col, (tkey, tlabel) in enumerate(
            (("bassBoostState", "Bass"), ("voiceClarityState", "Voice Clarity"), ("trebleBoostState", "Treble")),
            start=1,
        ):
            box = tk.Frame(tgrid, bg=INPUT_BG, padx=10, pady=8)
            box.grid(row=0, column=col, padx=3, sticky="nsew")
            var = tk.BooleanVar(value=False)
            ttk.Checkbutton(box, text=tlabel, variable=var, style="Dark.TCheckbutton", command=lambda k=tkey: self._on_tone_change(k)).pack(anchor="w")
            sl = HorizontalSliderCanvas(
                box, "Boost", -12.0, 12.0, 0.0, step=0.5, unit="dB", color=ACCENT, bg=INPUT_BG,
                on_change=lambda _v, k=tkey: self._on_tone_change(k),
            )
            sl.pack(fill="x", pady=(2, 0))
            self._tone_widgets[tkey] = (var, sl)

        sv_box = tk.Frame(tgrid, bg=INPUT_BG, padx=10, pady=8)
        sv_box.grid(row=0, column=4, padx=3, sticky="nsew")
        self.var_sv_en = tk.BooleanVar(value=False)
        ttk.Checkbutton(sv_box, text="Smart Volume", variable=self.var_sv_en, style="Dark.TCheckbutton", command=self._on_smart_vol_change).pack(anchor="w")
        self.var_sv_loud = tk.StringVar(value=LoudnessType.BALANCED.value)
        cmb_sv = ttk.Combobox(
            sv_box,
            textvariable=self.var_sv_loud,
            values=[LoudnessType.SOFT.value, LoudnessType.BALANCED.value, LoudnessType.EXTREME.value],
            state="readonly",
            width=12,
        )
        cmb_sv.pack(fill="x", pady=3)
        cmb_sv.bind("<<ComboboxSelected>>", lambda _e: self._on_smart_vol_change())
        self.sl_sv_lvl = HorizontalSliderCanvas(
            sv_box, "Level", -12.0, 12.0, 0.0, step=0.5, unit="dB", color="#38bdf8", bg=INPUT_BG,
            on_change=lambda _v: self._on_smart_vol_change(),
        )
        self.sl_sv_lvl.pack(fill="x")

        # Card 2: Interactive EQ
        self.chan_eq = ParametricEQPanel(self.view_channel, on_change=self._schedule_config_save)
        self.chan_eq.pack(fill="x", pady=(0, 12))

        # Card 3: 7.1 Spatial Surround
        self.spatial_panel = SpatialAudioPanel(self.view_channel, on_change=self._schedule_config_save)
        self.spatial_panel.pack(fill="x")

    # ------------------------------------------------------------------ Microphone View
    def _build_mic_view(self) -> None:
        tb = tk.Frame(self.view_mic, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=10)
        tb.pack(fill="x", pady=(0, 12))
        tk.Label(tb, text="Microphone Clarity Studio", bg=CARD, fg=ROLE_COLORS["chatCapture"], font=FONT_SUBTITLE).pack(side="left", padx=(0, 10))
        self.btn_mic_preset = ttk.Button(tb, text="Mic Preset ▾", style="Accent.TButton", command=self._open_preset_modal)
        self.btn_mic_preset.pack(side="left", padx=(0, 8))
        self.var_mic_en = tk.BooleanVar(value=True)
        ttk.Checkbutton(tb, text="Mic DSP Enabled", variable=self.var_mic_en, style="Dark.TCheckbutton", command=self._on_mic_global_toggle).pack(side="left", padx=6)
        ttk.Button(tb, text="Save Copy", style="Dark.TButton", command=self._save_preset_copy).pack(side="right", padx=3)
        ttk.Button(tb, text="Export JSON", style="Dark.TButton", command=self._export_preset).pack(side="right", padx=3)
        ttk.Button(tb, text="Import", style="Dark.TButton", command=self._import_preset).pack(side="right", padx=3)

        top_grid = tk.Frame(self.view_mic, bg=BG)
        top_grid.pack(fill="x", pady=(0, 12))
        top_grid.columnconfigure(0, weight=2)
        top_grid.columnconfigure(1, weight=1)

        dsp_card = tk.Frame(top_grid, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        dsp_card.grid(row=0, column=0, padx=(0, 6), sticky="nsew")
        tk.Label(dsp_card, text="Background Noise & Voice Cleanup", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(anchor="w", pady=(0, 8))

        mgrid = tk.Frame(dsp_card, bg=CARD)
        mgrid.pack(fill="x")
        mgrid.columnconfigure(0, weight=1)
        mgrid.columnconfigure(1, weight=1)

        self._mic_controls: dict[str, tuple[tk.BooleanVar, HorizontalSliderCanvas]] = {}
        mic_specs = [
            ("noiseCancelingState", "AI / Spectral Noise Cancel", 0.0, 1.0, 0.05, "%"),
            ("impactNoiseReductionState", "Keyboard & Click Removal", 0.0, 1.0, 0.05, "%"),
            ("noiseGateState", "Voice Gate Threshold", -85.0, -5.0, 1.0, "dB"),
            ("volumeStabilizerState", "Auto Volume Stabilizer", 0.0, 1.0, 0.05, "%"),
            ("noiseReductionState", "Steady Hum Reduction", 0.0, 1.0, 0.05, "%"),
            ("automaticNoiseGateState", "Auto Gate Sensitivity", -12.0, 12.0, 0.5, "dB"),
        ]
        for idx, (mkey, mlabel, lo, hi, stp, unit) in enumerate(mic_specs):
            box = tk.Frame(mgrid, bg=INPUT_BG, padx=10, pady=7)
            box.grid(row=idx // 2, column=idx % 2, padx=3, pady=3, sticky="nsew")
            var = tk.BooleanVar(value=False)
            ttk.Checkbutton(box, text=mlabel, variable=var, style="Dark.TCheckbutton", command=lambda k=mkey: self._on_mic_dsp_change(k)).pack(anchor="w")
            sl = HorizontalSliderCanvas(
                box, "Strength", lo, hi, lo, step=stp, unit=unit, color=ROLE_COLORS["chatCapture"], bg=INPUT_BG,
                on_change=lambda _v, k=mkey: self._on_mic_dsp_change(k),
            )
            sl.pack(fill="x")
            self._mic_controls[mkey] = (var, sl)

        self.var_aec = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            dsp_card, text="Acoustic Echo Cancellation (AEC)", variable=self.var_aec, style="Dark.TCheckbutton",
            command=self._on_aec_change,
        ).pack(anchor="w", pady=(8, 0))

        # Test Studio
        studio = tk.Frame(top_grid, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        studio.grid(row=0, column=1, padx=(6, 0), sticky="nsew")
        tk.Label(studio, text="Check Your Voice (A/B)", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(anchor="w", pady=(0, 8))

        self.btn_mic_rec = ttk.Button(studio, text="1. Record 6s Sample", style="Accent.TButton", command=self._toggle_mic_record)
        self.btn_mic_rec.pack(fill="x", pady=4)
        self.btn_mic_play = ttk.Button(studio, text="2. Play Recording Loop", style="Dark.TButton", command=self._play_mic_recording)
        self.btn_mic_play.pack(fill="x", pady=4)
        self.btn_mic_byp = ttk.Button(studio, text="Compare: Processed DSP", style="Dark.TButton", command=self._toggle_mic_bypass)
        self.btn_mic_byp.pack(fill="x", pady=4)
        self.btn_mic_mon = ttk.Button(studio, text="Live Sidetone Monitor: OFF", style="Dark.TButton", command=self._toggle_mic_monitor)
        self.btn_mic_mon.pack(fill="x", pady=4)

        tk.Label(studio, text="Raw Mic Level", bg=CARD, fg=MUTED, font=FONT_TINY).pack(anchor="w", pady=(10, 2))
        self.cnv_mic_raw = tk.Canvas(studio, height=10, bg=INPUT_BG, highlightthickness=0)
        self.cnv_mic_raw.pack(fill="x")
        tk.Label(studio, text="Processed Voice Level", bg=CARD, fg=MUTED, font=FONT_TINY).pack(anchor="w", pady=(8, 2))
        self.cnv_mic_proc = tk.Canvas(studio, height=10, bg=INPUT_BG, highlightthickness=0)
        self.cnv_mic_proc.pack(fill="x")

        self.mic_eq = ParametricEQPanel(self.view_mic, on_change=self._schedule_config_save, role=VirtualAudioDevice.CHAT_CAPTURE.value)
        self.mic_eq.pack(fill="x")

    # ------------------------------------------------------------------ Settings View
    def _build_settings_view(self) -> None:
        dev_card = tk.Frame(self.view_settings, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=14)
        dev_card.pack(fill="x", pady=(0, 12))
        tk.Label(dev_card, text="Audio Hardware & PipeWire Devices", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(anchor="w", pady=(0, 10))

        dgrid = tk.Frame(dev_card, bg=CARD)
        dgrid.pack(fill="x")
        dgrid.columnconfigure(1, weight=1)

        tk.Label(dgrid, text="Headphones / Output Device:", bg=CARD, fg=MUTED).grid(row=0, column=0, sticky="w", pady=5, padx=(0, 12))
        self.var_cfg_out = tk.StringVar()
        self.cmb_cfg_out = ttk.Combobox(dgrid, textvariable=self.var_cfg_out, state="readonly")
        self.cmb_cfg_out.grid(row=0, column=1, sticky="ew", pady=5)
        self.cmb_cfg_out.bind("<<ComboboxSelected>>", lambda _e: self._on_select_device("render", self.var_cfg_out.get()))
        ttk.Button(dgrid, text="Set OS Default", style="Dark.TButton", command=self._set_os_default_output).grid(row=0, column=2, padx=(8, 0), pady=5)

        tk.Label(dgrid, text="Microphone Input:", bg=CARD, fg=MUTED).grid(row=1, column=0, sticky="w", pady=5, padx=(0, 12))
        self.var_cfg_cap = tk.StringVar()
        self.cmb_cfg_cap = ttk.Combobox(dgrid, textvariable=self.var_cfg_cap, state="readonly")
        self.cmb_cfg_cap.grid(row=1, column=1, sticky="ew", pady=5)
        self.cmb_cfg_cap.bind("<<ComboboxSelected>>", lambda _e: self._on_select_device("capture", self.var_cfg_cap.get()))

        tk.Label(dgrid, text="Stream Broadcast Output:", bg=CARD, fg=MUTED).grid(row=2, column=0, sticky="w", pady=5, padx=(0, 12))
        self.var_cfg_stream = tk.StringVar()
        self.cmb_cfg_stream = ttk.Combobox(dgrid, textvariable=self.var_cfg_stream, state="readonly")
        self.cmb_cfg_stream.grid(row=2, column=1, sticky="ew", pady=5)
        self.cmb_cfg_stream.bind("<<ComboboxSelected>>", lambda _e: self._on_select_device("stream", self.var_cfg_stream.get()))

        act_row = tk.Frame(dev_card, bg=CARD)
        act_row.pack(fill="x", pady=(12, 0))
        ttk.Button(act_row, text="Activate OpenSonar_* Sinks", style="Accent.TButton", command=self._toggle_bridge).pack(side="left", padx=(0, 8))
        ttk.Button(act_row, text="Export PipeWire filter-chain", style="Dark.TButton", command=self._export_dsp_config).pack(side="left", padx=(0, 8))
        ttk.Button(act_row, text="Open pavucontrol / Sound Settings", style="Dark.TButton", command=self._open_os_sound_settings).pack(side="left")

        fb_card = tk.Frame(self.view_settings, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=16, pady=14)
        fb_card.pack(fill="x")
        tk.Label(fb_card, text="Automatic Device Fallback & Runtime", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(anchor="w", pady=(0, 8))
        self.var_fb_en = tk.BooleanVar(value=self.store.get_bool("IS_FALLBACK_ENABLED", True))
        self.var_fb_boot = tk.BooleanVar(value=self.store.get_bool("IS_FALLBACK_ON_REBOOT_ENABLED", True))
        self.var_link_all = tk.BooleanVar(value=self.store.get_bool("IS_RENDER_LINK_ALL_ENABLED", False))
        for var, label, kv_key in (
            (self.var_fb_en, "Automatically switch when headphones or mic are unplugged", "IS_FALLBACK_ENABLED"),
            (self.var_fb_boot, "Remember fallback priority across restarts", "IS_FALLBACK_ON_REBOOT_ENABLED"),
            (self.var_link_all, "Link render channel volume ratios", "IS_RENDER_LINK_ALL_ENABLED"),
        ):
            ttk.Checkbutton(
                fb_card, text=label, variable=var, style="Dark.TCheckbutton",
                command=lambda k=kv_key, v=var: self.store.set_kv(k, "true" if v.get() else "false"),
            ).pack(anchor="w", pady=3)

        tk.Label(
            fb_card,
            text=f"OpenSonar v{__version__} — Clean-room Linux clone of SteelSeries GG Sonar.",
            bg=CARD, fg=MUTED, font=FONT_SMALL, pady=8,
        ).pack(anchor="w")

    # ------------------------------------------------------------------ Navigation & State Sync
    def switch_tab(self, tab_key: str) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._flush_config_save()
        self.active_tab = tab_key
        for k, label, desc, dot_col in SIDEBAR_TABS:
            bar, btn = self._tab_btns[k]
            active = k == tab_key
            bar.configure(bg=dot_col if active else SIDEBAR_BG)
            btn.configure(bg=CARD if active else SIDEBAR_BG, fg=TEXT if active else MUTED)
            if active:
                self.lbl_page_title.configure(text=label)
                self.lbl_page_sub.configure(text=desc)

        for vf in (self.view_mixer, self.view_channel, self.view_mic, self.view_settings):
            vf.pack_forget()

        if tab_key == "mixer":
            self.view_mixer.pack(fill="both", expand=True)
            self.render_mixer()
        elif tab_key in ("game", "chatRender", "media", "aux"):
            self.active_role = tab_key
            self.view_channel.pack(fill="both", expand=True)
            self.render_channel_view()
        elif tab_key == "chatCapture":
            self.active_role = VirtualAudioDevice.CHAT_CAPTURE.value
            self.view_mic.pack(fill="both", expand=True)
            self.render_mic_view()
        elif tab_key == "settings":
            self.view_settings.pack(fill="both", expand=True)

        self.scroll.scroll_to_top()

    def refresh_all_state(self) -> None:
        self.selected_configs = self.store.get_selected_configs()
        self.refresh_devices_and_virtual()
        self.audio._refresh_device_baseline()
        self.refresh_sessions()
        self.switch_tab(self.active_tab)

    def _on_audio_device_event(self, _payload: dict[str, Any]) -> None:
        if not self._closed:
            self._cmd_queue.put("devices_changed")

    def request_show(self) -> None:
        if not self._closed:
            self._cmd_queue.put("show")

    def request_quit(self) -> None:
        if not self._closed:
            self._cmd_queue.put("quit")

    def request_refresh(self) -> None:
        if not self._closed:
            self._cmd_queue.put("refresh")

    def _drain_cmd_queue(self) -> None:
        self._cmd_timer = None
        if self._closed:
            return
        while True:
            try:
                cmd = self._cmd_queue.get_nowait()
            except queue.Empty:
                break
            if cmd == "show":
                self.show_window()
            elif cmd == "quit":
                self.quit_app()
                return
            elif cmd == "refresh":
                self.refresh_devices_and_virtual()
                self.refresh_sessions()
            elif cmd == "devices_changed":
                self._on_audio_devices_changed()
        if not self._closed:
            self._cmd_timer = self.root.after(100, self._drain_cmd_queue)

    def _on_audio_devices_changed(self) -> None:
        if not self._closed:
            self.refresh_devices_and_virtual()

    def refresh_devices_and_virtual(self) -> None:
        self.devices = [d.to_dict() for d in self.audio.backend.list_devices(include_virtual=True)]
        self.virtual_status = self.audio.get_virtual_status()
        self._render_device_combos()
        self._render_virtual_status()

    def _render_device_combos(self) -> None:
        renders = [d for d in self.devices if d["data_flow"] == "render"]
        captures = [d for d in self.devices if d["data_flow"] == "capture"]
        self._render_id_by_label = {f"{d['name']} [{d['sample_rate']}Hz]": d["id"] for d in renders}
        self._capture_id_by_label = {f"{d['name']} [{d['sample_rate']}Hz]": d["id"] for d in captures}
        r_labels = list(self._render_id_by_label.keys())
        c_labels = list(self._capture_id_by_label.keys())

        for cmb in (self.cmb_quick_out, self.cmb_cfg_out, self.cmb_cfg_stream):
            cmb.configure(values=r_labels)
        self.cmb_cfg_cap.configure(values=c_labels)

        sel_out = self.store.get_kv("SELECTED_OUTPUT_DEVICE", "")
        sel_cap = self.store.get_kv("SELECTED_CAPTURE_DEVICE", "")
        sel_str = self.store.get_kv("SELECTED_STREAM_OUTPUT_DEVICE", "")

        def _pick(mapping: dict[str, str], wanted_id: str, devs: list[dict[str, Any]], flow: str) -> str:
            for lbl, did in mapping.items():
                if did == wanted_id:
                    return lbl
            eff_fb = self.audio._default_physical_device(flow) or ""
            for lbl, did in mapping.items():
                if did == eff_fb:
                    return lbl
            def_dev = next((d for d in devs if d.get("is_default")), devs[0] if devs else None)
            if def_dev:
                for lbl, did in mapping.items():
                    if did == def_dev["id"]:
                        return lbl
            return next(iter(mapping), "")

        self.var_quick_out.set(_pick(self._render_id_by_label, sel_out, renders, "render"))
        self.var_cfg_out.set(self.var_quick_out.get())
        self.var_cfg_stream.set(_pick(self._render_id_by_label, sel_str or sel_out, renders, "render"))
        self.var_cfg_cap.set(_pick(self._capture_id_by_label, sel_cap, captures, "capture"))

    def _render_virtual_status(self) -> None:
        vs = self.virtual_status
        active = bool(vs.get("bridgeActive"))
        ready = int(vs.get("readyChannels", 0))
        total = int(vs.get("totalChannels", 5))
        if active or ready == total:
            self.lbl_bridge.configure(text=f"● {ready}/{total} Active", fg=OK)
            self.btn_bridge.configure(text="Refresh Virtual Sinks", style="Dark.TButton")
        else:
            self.lbl_bridge.configure(text=f"○ {ready}/{total} Created", fg=WARN)
            self.btn_bridge.configure(text="Activate Virtual Sinks", style="Accent.TButton")

        self.lbl_vguidance.configure(text=vs.get("bridgeError") or vs.get("guidance") or "")
        chans = vs.get("channels", {})
        for rk, (st_lbl, dev_lbl) in self._vchip_labels.items():
            info = chans.get(rk, {})
            ok = bool(info.get("bridgeReady"))
            st_lbl.configure(text="● Ready" if ok else "○ Off", fg=OK if ok else WARN)
            dev_lbl.configure(text=str(info.get("deviceId") or f"OpenSonar_{ROLE_LABELS[rk]}"))

    def refresh_sessions(self) -> None:
        bindings = self.store.get_json("VIRTUAL_BINDINGS", {})
        self.sessions = self.audio.backend.list_sessions(bindings)
        self.routing_board.render(self.sessions, self.virtual_status.get("channels", {}))

    # ------------------------------------------------------------------ Mixer Handlers
    def render_mixer(self) -> None:
        vols = self.store.get_volume_snapshot()
        is_stream = vols["mode"] == ModeId.STREAM.value
        self.btn_mode_classic.configure(bg=ACCENT if not is_stream else INPUT_BG, fg=BG if not is_stream else TEXT, font=FONT_BOLD if not is_stream else FONT_SMALL)
        self.btn_mode_stream.configure(bg=ACCENT if is_stream else INPUT_BG, fg=BG if is_stream else TEXT, font=FONT_BOLD if is_stream else FONT_SMALL)
        self.chatmix_dial.set_balance(vols["chatMix"], notify=False)

        if is_stream:
            self.classic_frame.pack_forget()
            self.stream_frame.pack(in_=self.view_mixer, fill="x", after=self.view_mixer.winfo_children()[0])
            for bus in ("monitoring", "streaming"):
                bdata = vols["stream"][bus]
                self.stream_faders[(bus, "master")].sync(bdata["master"]["volume"], bdata["master"]["muted"])
                for r in ALL_ROLES:
                    cd = bdata["channels"][r.value]
                    self.stream_faders[(bus, r.value)].sync(cd["volume"], cd["muted"], cd["enabled"])
        else:
            self.stream_frame.pack_forget()
            self.classic_frame.pack(in_=self.view_mixer, fill="x", after=self.view_mixer.winfo_children()[0])
            c = vols["classic"]
            self.classic_faders["master"].sync(c["master"]["volume"], c["master"]["muted"])
            for r in ALL_ROLES:
                cd = c["channels"][r.value]
                self.classic_faders[r.value].sync(cd["volume"], cd["muted"])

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
                other_st = self.classic_faders[other_rk]
                other_st.sync(other_vol, other_st._muted)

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
                other_st = self.stream_faders[(bus, other_rk)]
                other_st.sync(other_vol, other_st._muted, other_st._enabled)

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
        self.routing_board.render(self.sessions, self.virtual_status.get("channels", {}))
        self.show_toast(f"Moved {name} -> {ROLE_LABELS.get(channel, 'Default Output')}")

    def _on_app_volume(self, sid: str, _pid: int, vol: float) -> None:
        self.audio.queue_session_volume(sid, vol)

    def _on_app_mute(self, sid: str, _pid: int, muted: bool) -> None:
        self.audio.backend.set_session_volume(sid, muted=muted)
        self.refresh_sessions()

    # ------------------------------------------------------------------ Playback Channel View
    def _current_cfg_row(self) -> dict[str, Any]:
        return self.selected_configs[self.active_role]

    def _render_quick_preset_chips(self, role: str, active_id: str) -> None:
        for ch in self.quick_preset_chips_wrap.winfo_children():
            ch.destroy()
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
        for c in picks:
            active = c["id"] == active_id
            tk.Button(
                self.quick_preset_chips_wrap,
                text=c["name"][:20],
                bg=ACCENT if active else INPUT_BG,
                fg=BG if active else TEXT,
                relief="flat",
                bd=0,
                padx=8,
                pady=3,
                font=FONT_TINY,
                cursor="hand2",
                command=lambda cid=c["id"]: self._activate_preset_id(cid),
            ).pack(side="left", padx=2)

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
            self.btn_mic_preset.configure(text=f"Mic Preset: {row['name']}{mod_suffix} ({count}) ▾")
        elif role == self.active_role:
            self.btn_chan_preset.configure(text=f"Preset: {row['name']}{mod_suffix}  ({count}) ▾")

    def render_channel_view(self) -> None:
        row = self._current_cfg_row()
        data = row["data"]
        role = self.active_role
        col = ROLE_COLORS.get(role, ACCENT)
        all_cfgs = self.store.list_configs(role)
        self._role_preset_counts[role] = len(all_cfgs)

        self._suppress_ui = True
        try:
            self.lbl_chan_badge.configure(text=ROLE_LABELS.get(role, role).upper(), bg=col)
            self.var_chan_en.set(bool(data.get("globalEnableState", True)))
            mod_suffix = " *" if row.get("isModified") else ""
            self.btn_chan_preset.configure(text=f"Preset: {row['name']}{mod_suffix}  ({len(all_cfgs)}) ▾")
            self.btn_chan_fav.configure(text="★" if row.get("isFavorite") else "☆")
            self._render_quick_preset_chips(role, row["id"])

            self.chan_eq.bind_config(role, data)
            self.sl_general_gain.set_value(float(data.get("generalGain", 0.0)), notify=False)
            for tkey, (var, sl) in self._tone_widgets.items():
                st = data.get(tkey, {})
                var.set(bool(st.get("enabled", False)))
                sl.set_value(float(st.get("value", 0.0)), notify=False)

            sv = data.get("smartVolume", {})
            self.var_sv_en.set(bool(sv.get("enabled", False)))
            self.var_sv_loud.set(str(sv.get("loudness", LoudnessType.BALANCED.value)))
            self.sl_sv_lvl.set_value(float(sv.get("volumeLevel", 0.0)), notify=False)

            self.spatial_panel.bind_config(data)
        finally:
            self._suppress_ui = False

    def _schedule_config_save(self) -> None:
        if self._suppress_ui:
            return
        self._pending_save_role = self.active_role
        row = self._current_cfg_row()
        self.audio.sync_role_dsp(self.active_role, row["data"])

        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
        self._save_timer = self.root.after(140, self._flush_config_save)

    def _flush_config_save(self) -> None:
        self._save_timer = None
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

    def _on_chan_global_toggle(self) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"]["globalEnableState"] = bool(self.var_chan_en.get())
        self.chan_eq.redraw()
        self._schedule_config_save()

    def _on_tone_change(self, key: str) -> None:
        if self._suppress_ui:
            return
        var, sl = self._tone_widgets[key]
        val = round(sl.get_value(), 2)
        if abs(val) > 0.05 and not var.get():
            var.set(True)
        self._current_cfg_row()["data"][key] = {"enabled": bool(var.get()), "value": val}
        self.chan_eq.redraw()
        self._schedule_config_save()

    def _on_smart_vol_change(self) -> None:
        if self._suppress_ui:
            return
        self._current_cfg_row()["data"]["smartVolume"] = {
            "enabled": bool(self.var_sv_en.get()),
            "loudness": self.var_sv_loud.get(),
            "volumeLevel": round(self.sl_sv_lvl.get_value(), 2),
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
            self.var_mic_en.set(bool(data.get("globalEnableState", True)))
            mod_suffix = " *" if row.get("isModified") else ""
            self.btn_mic_preset.configure(text=f"Mic Preset: {row['name']}{mod_suffix} ({len(all_cfgs)}) ▾")
            for mkey, (var, sl) in self._mic_controls.items():
                st = data.get(mkey, {})
                var.set(bool(st.get("enabled", False)))
                sl.set_value(float(st.get("value", sl.min_val)), notify=False)
            self.var_aec.set(bool(data.get("acousticEchoCancelingState", False)))
            self.mic_eq.bind_config(VirtualAudioDevice.CHAT_CAPTURE.value, data)
        finally:
            self._suppress_ui = False

    def _on_mic_global_toggle(self) -> None:
        if self._suppress_ui:
            return
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"]["globalEnableState"] = bool(self.var_mic_en.get())
        self.mic_eq.redraw()
        self._schedule_config_save()

    def _on_mic_dsp_change(self, key: str) -> None:
        if self._suppress_ui:
            return
        var, sl = self._mic_controls[key]
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"][key] = {
            "enabled": bool(var.get()),
            "value": round(sl.get_value(), 3),
        }
        self._schedule_config_save()

    def _on_aec_change(self) -> None:
        if self._suppress_ui:
            return
        self.selected_configs[VirtualAudioDevice.CHAT_CAPTURE.value]["data"]["acousticEchoCancelingState"] = bool(self.var_aec.get())
        self._schedule_config_save()

    def _sync_mic_studio_buttons(self) -> None:
        self.btn_mic_rec.configure(
            text="1. Stop Recording" if self.audio._mic_recording else "1. Record 6s Sample"
        )
        self.btn_mic_play.configure(
            text="2. Stop Playback Loop" if self.audio._mic_playback_active else "2. Play Recording Loop"
        )
        self.btn_mic_mon.configure(
            text="Live Sidetone Monitor: ON" if self.audio._mic_monitoring else "Live Sidetone Monitor: OFF"
        )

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
        self.show_toast(
            f"Playing {res.get('durationSec', 0)}s loop"
            if res.get("playing")
            else (res.get("error") or "Record a sample first")
        )

    def _toggle_mic_bypass(self) -> None:
        self._mic_rec_bypass = not self._mic_rec_bypass
        self.audio.set_mic_playback_bypass(self._mic_rec_bypass)
        self.btn_mic_byp.configure(text="Compare: Raw (Bypass)" if self._mic_rec_bypass else "Compare: Processed DSP")

    # ------------------------------------------------------------------ Presets & Export
    def _activate_preset_id(self, cid: str) -> None:
        role = self.active_role
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._save_timer = None
            if self._pending_save_role and self._pending_save_role != role:
                self._flush_config_save()
            else:
                self._pending_save_role = None
        row = self.store.select_config(cid)
        if row:
            target_role = row["vad"]
            self.selected_configs[target_role] = row
            self.audio.sync_dsps_from_store()
            if target_role == VirtualAudioDevice.CHAT_CAPTURE.value:
                self.render_mic_view()
            elif target_role == self.active_role:
                self.render_channel_view()
            self.show_toast(f"Preset applied: {row['name']}")

    def _open_preset_modal(self) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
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

        dlg = PresetModalDialog(
            self.root, ROLE_LABELS.get(role, role), configs, sel_id,
            on_select=self._activate_preset_id,
            on_toggle_fav=_on_fav,
            on_delete=_on_del,
            selected_modified=sel_mod,
        )

    def _toggle_current_favorite(self) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._flush_config_save()
        row = self._current_cfg_row()
        upd = self.store.set_favorite(row["id"], not bool(row.get("isFavorite")))
        if upd:
            row["isFavorite"] = bool(upd.get("isFavorite"))
            row["favoritePosition"] = int(upd.get("favoritePosition", -1))
            self.render_channel_view()

    def _save_preset_copy(self) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._flush_config_save()
        row = self._current_cfg_row()
        name = ask_dark_string(self.root, "Save Custom Preset", "Preset name:", f"{row['name']} (Custom)")
        if not name:
            return
        created = self.store.create_config(name=name, vad=self.active_role, data=row["data"], select=True)
        self.selected_configs[self.active_role] = created
        self.audio.sync_dsps_from_store()
        if self.active_role == VirtualAudioDevice.CHAT_CAPTURE.value:
            self.render_mic_view()
        else:
            self.render_channel_view()
        self.show_toast(f"Saved preset: {created['name']}")

    def _export_preset(self) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._flush_config_save()
        row = self._current_cfg_row()
        path = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".json", initialfile=f"{row['name']}.json",
            filetypes=[("JSON preset", "*.json")],
        )
        if path:
            Path(path).write_text(json.dumps(export_sonar_payload(row), indent=2), encoding="utf-8")
            self.show_toast(f"Exported -> {Path(path).name}")

    def _import_preset(self) -> None:
        if self._save_timer is not None:
            self.root.after_cancel(self._save_timer)
            self._flush_config_save()
        path = filedialog.askopenfilename(parent=self.root, filetypes=[("JSON files", "*.json")])
        if not path:
            return
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            name, vad, cfg_data = parse_sonar_import_payload(payload, fallback_vad=self.active_role)
            created = self.store.create_config(name=name, vad=vad, data=cfg_data, select=True)
            self.selected_configs[vad] = created
            self.audio.sync_dsps_from_store()
            self.switch_tab(vad if vad in {k for k, *_ in SIDEBAR_TABS} else self.active_tab)
            self.show_toast(f"Imported preset: {created['name']}")
        except Exception as exc:
            self.show_toast(f"Import failed: {exc}")

    def _export_dsp_config(self) -> None:
        playback_keys = {r.value for r in PLAYBACK_ROLES}
        role = self.active_role if self.active_role in playback_keys else VirtualAudioDevice.GAME.value
        sel = self.selected_configs.get(role) or self.selected_configs[VirtualAudioDevice.GAME.value]
        out_path = self.audio.backend.write_pipewire_filter_chain(sel["data"], role=role)
        self.show_toast(f"Exported PipeWire filter-chain: {out_path}")

    # ------------------------------------------------------------------ Device / Virtual Sinks / Audio Audition
    def _on_select_device(self, flow: str, label: str) -> None:
        if flow == "render":
            did = getattr(self, "_render_id_by_label", {}).get(label, "")
            if did:
                self.store.set_kv("SELECTED_OUTPUT_DEVICE", did)
                self.var_quick_out.set(label)
                self.var_cfg_out.set(label)
                if self.audio._bridge_active:
                    self.audio.start_virtual_bridge()
                self.show_toast(f"Headphones/output set: {label}")
        elif flow == "capture":
            did = getattr(self, "_capture_id_by_label", {}).get(label, "")
            if did:
                self.store.set_kv("SELECTED_CAPTURE_DEVICE", did)
                self.var_cfg_cap.set(label)
                self.virtual_status = self.audio.set_channel_target_device(VirtualAudioDevice.CHAT_CAPTURE.value, did)
                self._render_virtual_status()
                self.show_toast(f"Microphone set: {label}")
        elif flow == "stream":
            did = getattr(self, "_render_id_by_label", {}).get(label, "")
            if did:
                self.store.set_kv("SELECTED_STREAM_OUTPUT_DEVICE", did)
                self.show_toast(f"Stream output set: {label}")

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
        self._render_virtual_status()
        self.show_toast(
            "Activated PipeWire virtual sinks (OpenSonar_Game/Chat/Media/Aux/Mic)"
            if self.virtual_status.get("bridgeActive")
            else (self.virtual_status.get("bridgeError") or "PipeWire/PulseAudio (pactl) unavailable")
        )

    def _toggle_sample_play(self) -> None:
        if self._sample_playing:
            self.audio.stop_sample()
            self._sample_playing = None
            self.btn_sample_play.configure(text="▶ Play")
            self.show_toast("Stopped audio preview")
        else:
            sid = self.var_sample.get()
            role = self.active_role if self.active_tab not in ("mixer", "settings") else VirtualAudioDevice.GAME.value
            self.audio.play_sample(role=role, sample_id=sid, bypass=self._sample_bypass)
            self._sample_playing = sid
            self.btn_sample_play.configure(text="■ Stop")
            self.show_toast(f"Playing '{sid}' preview via {ROLE_LABELS.get(role, role)} DSP")

    def _toggle_sample_bypass(self) -> None:
        self._sample_bypass = not self._sample_bypass
        self.audio.set_sample_bypass(self._sample_bypass)
        self.btn_sample_byp.configure(text="DSP: BYPASS" if self._sample_bypass else "DSP: ON")

    # ------------------------------------------------------------------ Live Meters & Lifecycle
    def _on_meter_packet(self, payload: dict[str, Any]) -> None:
        with self._meter_lock:
            self._latest_meters = payload

    def _poll_meters(self) -> None:
        self._meter_timer = None
        if self._closed or not self._ui_visible:
            return
        with self._meter_lock:
            pkt = dict(self._latest_meters) if self._latest_meters else None

        if pkt:
            meters = pkt.get("meters", {})
            for rk, fader in self.classic_faders.items():
                fader.set_meter(float(meters.get(rk, 0.0)))
            for (_bus, rk), fader in self.stream_faders.items():
                fader.set_meter(float(meters.get(rk, 0.0)))
            if self.active_tab == "chatCapture":
                self._sync_mic_studio_buttons()
                self._draw_bar(self.cnv_mic_raw, float(meters.get("chatCapture", 0.0)), ACCENT)
                self._draw_bar(self.cnv_mic_proc, float(meters.get("micProcessed", 0.0)), OK)
        elif self.active_tab == "chatCapture":
            self._sync_mic_studio_buttons()
        self._meter_timer = self.root.after(70, self._poll_meters)

    @staticmethod
    def _draw_bar(canvas: tk.Canvas, val: float, color: str) -> None:
        canvas.delete("all")
        w = max(20, canvas.winfo_width() if canvas.winfo_width() > 2 else 200)
        h = int(canvas["height"])
        canvas.create_rectangle(0, 0, clamp(val, 0.0, 1.0) * w, h, fill=color, outline="")

    def show_toast(self, msg: str) -> None:
        self.lbl_toast.configure(text=msg)

    def hide_to_background(self) -> None:
        self._ui_visible = False
        if self._meter_timer is not None:
            try:
                self.root.after_cancel(self._meter_timer)
            except Exception:
                pass
            self._meter_timer = None
        try:
            self.root.withdraw()
        except Exception:
            pass

    def show_window(self) -> None:
        if self._closed:
            return
        self._ui_visible = True
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            if self._meter_timer is None:
                self._meter_timer = self.root.after(70, self._poll_meters)
        except Exception:
            pass

    def _handle_close(self) -> None:
        if self._allow_background and not self._force_quit:
            self.hide_to_background()
            return
        self.close()

    def quit_app(self) -> None:
        self._force_quit = True
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._force_quit = True
        self._ui_visible = False
        self.audio.remove_meter_listener(self._meter_listener)
        self.audio.remove_device_listener(self._device_listener)
        for tid_attr in ("_meter_timer", "_cmd_timer"):
            tid = getattr(self, tid_attr, None)
            if tid is not None:
                try:
                    self.root.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, tid_attr, None)
        if self._save_timer is not None:
            try:
                self.root.after_cancel(self._save_timer)
            except Exception:
                pass
            self._flush_config_save()
        if self._on_quit_cb:
            self._on_quit_cb()
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self, start_hidden: bool = False) -> int:
        if start_hidden and self._allow_background:
            self.hide_to_background()
        self.root.mainloop()
        return 0
