"""Non-overlapping 7.1 Virtual Surround Radar & Speaker Gain panel for Tkinter."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from ..models import DEFAULT_SURROUND_CHANNELS, FormFactor, clamp
from .theme import (
    ACCENT,
    BG,
    BORDER,
    CARD,
    FONT_BOLD,
    FONT_SMALL,
    FONT_SUBTITLE,
    FONT_TINY,
    INPUT_BG,
    MUTED,
    TEXT,
    HorizontalSliderCanvas,
)

SURROUND_KEYS = [
    ("frontLeft", "FL"),
    ("frontRight", "FR"),
    ("center", "C"),
    ("subWoofer", "LFE"),
    ("sideLeft", "SL"),
    ("sideRight", "SR"),
    ("rearLeft", "RL"),
    ("rearRight", "RR"),
]


class SpatialAudioPanel(tk.Frame):
    """Full-width two-column 7.1 Virtual Surround panel guaranteed never to overlap controls."""

    def __init__(self, parent: tk.Widget, on_change: Callable[[], None]) -> None:
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        self.on_change = on_change
        self._config: dict[str, Any] = {}
        self._drag_speaker: str | None = None
        self._suppress_cb = False

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text="7.1 Spatial Audio & Room Size", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(side="left")

        self.var_enabled = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            head,
            text="Spatial Surround Enabled",
            variable=self.var_enabled,
            style="Dark.TCheckbutton",
            command=self._on_toggle,
        ).pack(side="right")

        body = tk.Frame(self, bg=CARD)
        body.pack(fill="x", expand=True)
        body.columnconfigure(0, weight=0, minsize=310)
        body.columnconfigure(1, weight=1)

        # Left column: Dedicated 7.1 Radar Canvas
        self.radar = tk.Canvas(body, width=300, height=255, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1, cursor="hand2")
        self.radar.grid(row=0, column=0, padx=(0, 14), sticky="nw")
        self.radar.bind("<Button-1>", self._on_press)
        self.radar.bind("<B1-Motion>", self._on_motion)
        self.radar.bind("<ButtonRelease-1>", lambda _e: setattr(self, "_drag_speaker", None))

        # Right column: Non-overlapping Form Factor, Reverb & 8 Speaker Gain Sliders
        right = tk.Frame(body, bg=CARD)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.columnconfigure(1, weight=1)

        top_ctrl = tk.Frame(right, bg=CARD)
        top_ctrl.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        top_ctrl.columnconfigure(1, weight=1)

        ff_box = tk.Frame(top_ctrl, bg=CARD)
        ff_box.grid(row=0, column=0, padx=(0, 12), sticky="w")
        tk.Label(ff_box, text="Form Factor", bg=CARD, fg=MUTED, font=FONT_TINY).pack(anchor="w")
        ff_btns = tk.Frame(ff_box, bg=CARD)
        ff_btns.pack(pady=(2, 0))
        self.btn_hp = tk.Button(
            ff_btns, text="Headphones", relief="flat", bd=0, padx=10, pady=4, font=FONT_SMALL, cursor="hand2",
            command=lambda: self._set_form_factor(FormFactor.HEADPHONES.value),
        )
        self.btn_hp.pack(side="left", padx=(0, 4))
        self.btn_spk = tk.Button(
            ff_btns, text="Speakers", relief="flat", bd=0, padx=10, pady=4, font=FONT_SMALL, cursor="hand2",
            command=lambda: self._set_form_factor(FormFactor.SPEAKERS.value),
        )
        self.btn_spk.pack(side="left")

        self.sl_reverb = HorizontalSliderCanvas(
            top_ctrl, "Room Reverb Distance", -24.0, 0.0, -6.0, step=0.5, unit="dB", color="#38bdf8",
            on_change=self._on_reverb,
        )
        self.sl_reverb.grid(row=0, column=1, sticky="ew")

        self.speaker_sliders: dict[str, HorizontalSliderCanvas] = {}
        for idx, (skey, slabel) in enumerate(SURROUND_KEYS):
            r = 1 + (idx // 2)
            col = idx % 2
            sl = HorizontalSliderCanvas(
                right,
                slabel,
                -12.0,
                12.0,
                0.0,
                step=0.5,
                unit="dB",
                color=ACCENT,
                width=140,
                on_change=lambda v, k=skey: self._on_speaker_gain(k, v),
            )
            sl.grid(row=r, column=col, padx=(0 if col == 0 else 8, 8 if col == 0 else 0), pady=2, sticky="ew")
            self.speaker_sliders[skey] = sl

    def bind_config(self, cfg_data: dict[str, Any]) -> None:
        self._config = cfg_data
        self._suppress_cb = True
        try:
            self.var_enabled.set(bool(cfg_data.get("virtualSurroundState", False)))
            self.sl_reverb.set_value(float(cfg_data.get("reverbGainDB", -6.0)), notify=False)
            self._update_ff_buttons(str(cfg_data.get("formFactor", FormFactor.HEADPHONES.value)))
            chans = cfg_data.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
            for skey, _ in SURROUND_KEYS:
                g = float(chans.get(skey, {}).get("gain", 0.0))
                self.speaker_sliders[skey].set_value(g, notify=False)
        finally:
            self._suppress_cb = False
        self.redraw_radar()

    def _update_ff_buttons(self, ff: str) -> None:
        is_hp = ff != FormFactor.SPEAKERS.value
        self.btn_hp.configure(bg=ACCENT if is_hp else INPUT_BG, fg=BG if is_hp else TEXT, font=FONT_BOLD if is_hp else FONT_SMALL)
        self.btn_spk.configure(bg=ACCENT if not is_hp else INPUT_BG, fg=BG if not is_hp else TEXT, font=FONT_BOLD if not is_hp else FONT_SMALL)

    def _on_toggle(self) -> None:
        if not self._config or self._suppress_cb:
            return
        self._config["virtualSurroundState"] = bool(self.var_enabled.get())
        self.redraw_radar()
        self.on_change()

    def _set_form_factor(self, ff: str) -> None:
        if not self._config:
            return
        self._config["formFactor"] = ff
        self._update_ff_buttons(ff)
        self.on_change()

    def _on_reverb(self, val: float) -> None:
        if not self._config or self._suppress_cb:
            return
        self._config["reverbGainDB"] = round(float(val), 2)
        self.on_change()

    def _on_speaker_gain(self, key: str, val: float) -> None:
        if not self._config or self._suppress_cb:
            return
        chans = self._config.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
        chans.setdefault(key, {"position": DEFAULT_SURROUND_CHANNELS[key]["position"], "gain": 0.0})["gain"] = round(float(val), 2)
        self.redraw_radar()
        self.on_change()

    def _speaker_xy(self, key: str, info: dict[str, Any]) -> tuple[float, float]:
        cx, cy = 150.0, 128.0
        deg = float(info.get("position", 0.0))
        rad = math.radians(deg)
        gain = clamp(float(info.get("gain", 0.0)), -12.0, 12.0)
        dist = 32.0 if key == "subWoofer" else (82.0 + gain * 1.8)
        return cx + dist * math.sin(rad), cy - dist * math.cos(rad)

    def _on_press(self, event: tk.Event) -> None:
        if not self._config:
            return
        chans = self._config.get("virtualSurroundChannels", DEFAULT_SURROUND_CHANNELS)
        best_k = None
        best_d2 = float("inf")
        for skey, _lbl in SURROUND_KEYS:
            px, py = self._speaker_xy(skey, chans.get(skey, DEFAULT_SURROUND_CHANNELS[skey]))
            d2 = (px - event.x) ** 2 + (py - event.y) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_k = skey
        if best_k and best_d2 <= 22.0 ** 2:
            self._drag_speaker = best_k

    def _on_motion(self, event: tk.Event) -> None:
        if not self._drag_speaker or not self._config:
            return
        cx, cy = 150.0, 128.0
        dx, dy = event.x - cx, cy - event.y
        deg = math.degrees(math.atan2(dx, dy))
        dist = math.hypot(dx, dy)
        gain = clamp((dist - 82.0) / 1.8, -12.0, 12.0) if self._drag_speaker != "subWoofer" else 0.0
        chans = self._config.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
        chans.setdefault(self._drag_speaker, {})["position"] = round(deg, 1)
        chans[self._drag_speaker]["gain"] = round(gain, 2)
        self.speaker_sliders[self._drag_speaker].set_value(gain, notify=False)
        self.redraw_radar()
        self.on_change()

    def redraw_radar(self) -> None:
        r = self.radar
        r.delete("all")
        cx, cy = 150.0, 128.0
        on = bool(self._config.get("virtualSurroundState", False)) if self._config else False

        for radius in (38, 74, 108):
            r.create_oval(cx - radius, cy - radius, cx + radius, cy + radius, outline="#263245", width=1, dash=(3, 3))
        r.create_line(cx, 12, cx, 244, fill="#1e2738")
        r.create_line(24, cy, 276, cy, fill="#1e2738")

        # Listener head icon
        r.create_oval(cx - 14, cy - 14, cx + 14, cy + 14, fill="#222b3a", outline=ACCENT if on else MUTED, width=2)
        r.create_text(cx, cy, text="HEAD", fill=TEXT, font=FONT_TINY)

        chans = (self._config or {}).get("virtualSurroundChannels", DEFAULT_SURROUND_CHANNELS)
        for skey, slabel in SURROUND_KEYS:
            info = chans.get(skey, DEFAULT_SURROUND_CHANNELS[skey])
            px, py = self._speaker_xy(skey, info)
            r.create_line(cx, cy, px, py, fill="#2a3548", width=1)
            fill_col = ACCENT if on else "#475569"
            r.create_oval(px - 14, py - 11, px + 14, py + 11, fill=CARD, outline=fill_col, width=2)
            r.create_text(px, py, text=slabel, fill=TEXT, font=FONT_TINY)
