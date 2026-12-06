"""Interactive 10-band log-frequency Parametric EQ Canvas & Band Inspector for Tkinter."""

from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from ..dsp import compute_eq_curve
from ..models import DEFAULT_EQ_FREQS, FilterType, VirtualAudioDevice, clamp, default_eq_dict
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
    ROLE_COLORS,
    TEXT,
    HorizontalSliderCanvas,
    _is_modifier_held,
)

FILTER_OPTIONS = [(f.value, f.value) for f in FilterType]


class ParametricEQPanel(tk.Frame):
    """10-band log-frequency EQ canvas + band inspector calling DSP curve math directly."""

    def __init__(
        self,
        parent: tk.Widget,
        on_change: Callable[[], None],
        role: str = VirtualAudioDevice.GAME.value,
    ) -> None:
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        self.on_change = on_change
        self.role = role
        self._config: dict[str, Any] = {}
        self._selected_band: int = 1
        self._drag_band: int | None = None
        self._suppress_inspector_cb = False

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", pady=(0, 6))
        tk.Label(head, text="10-Band Equalizer", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(side="left")

        right_head = tk.Frame(head, bg=CARD)
        right_head.pack(side="right")
        self.var_eq_en = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            right_head,
            text="EQ Enabled",
            variable=self.var_eq_en,
            style="Dark.TCheckbutton",
            command=self._on_eq_enable,
        ).pack(side="left", padx=(0, 10))
        ttk.Button(right_head, text="Reset Flat", style="Dark.TButton", command=self.reset_flat).pack(side="left")

        tk.Label(
            self,
            text="Drag node 1-10 for Frequency & Gain  •  Hold Ctrl+Scroll on node to adjust Q (scroll normal = scroll page)",
            bg=CARD,
            fg=MUTED,
            font=FONT_TINY,
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        self.canvas = tk.Canvas(self, height=235, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1, cursor="crosshair")
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self.redraw())
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_motion)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<MouseWheel>", self._on_ctrl_wheel)

        # Band selector row (1..10)
        self.band_bar = tk.Frame(self, bg=CARD)
        self.band_bar.pack(fill="x", pady=(8, 6))
        self._band_btns: dict[int, tk.Button] = {}
        for idx in range(1, 11):
            btn = tk.Button(
                self.band_bar,
                text=f"B{idx}",
                width=4,
                bg=INPUT_BG,
                fg=TEXT,
                relief="flat",
                bd=0,
                font=FONT_SMALL,
                cursor="hand2",
                command=lambda b=idx: self.select_band(b),
            )
            btn.pack(side="left", padx=2)
            self._band_btns[idx] = btn

        # Inspector controls
        insp = tk.Frame(self, bg=CARD)
        insp.pack(fill="x", pady=(2, 0))
        for col in range(5):
            insp.columnconfigure(col, weight=1 if col in (2, 3, 4) else 0)

        self.var_band_en = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            insp,
            text="Band On",
            variable=self.var_band_en,
            style="Dark.TCheckbutton",
            command=self._on_inspector_change,
        ).grid(row=0, column=0, padx=(0, 8), sticky="w")

        type_wrap = tk.Frame(insp, bg=CARD)
        type_wrap.grid(row=0, column=1, padx=(0, 10), sticky="w")
        tk.Label(type_wrap, text="Filter Type", bg=CARD, fg=MUTED, font=FONT_TINY, anchor="w").pack(anchor="w")
        self.var_type = tk.StringVar(value=FilterType.PEAKING_EQ.value)
        self.cmb_type = ttk.Combobox(
            type_wrap,
            textvariable=self.var_type,
            values=[v for v, _ in FILTER_OPTIONS],
            state="readonly",
            width=16,
        )
        self.cmb_type.pack()
        self.cmb_type.bind("<<ComboboxSelected>>", lambda _e: self._on_inspector_change())

        self.sl_freq = HorizontalSliderCanvas(
            insp, "Frequency", 20.0, 20000.0, 1000.0, step=1.0, unit="Hz", color=ACCENT,
            on_change=lambda _v: self._on_inspector_change(),
        )
        self.sl_freq.grid(row=0, column=2, padx=6, sticky="ew")

        self.sl_gain = HorizontalSliderCanvas(
            insp, "Gain", -12.0, 12.0, 0.0, step=0.1, unit="dB", color=ACCENT,
            on_change=lambda _v: self._on_inspector_change(),
        )
        self.sl_gain.grid(row=0, column=3, padx=6, sticky="ew")

        self.sl_q = HorizontalSliderCanvas(
            insp, "Q-Factor", 0.1, 10.0, 0.71, step=0.05, unit="", color="#38bdf8",
            on_change=lambda _v: self._on_inspector_change(),
        )
        self.sl_q.grid(row=0, column=4, padx=(6, 0), sticky="ew")

    def bind_config(self, role: str, cfg_data: dict[str, Any]) -> None:
        self.role = role
        self._config = cfg_data
        eq = cfg_data.setdefault("parametricEQ", default_eq_dict())
        self.var_eq_en.set(bool(eq.get("enabled", True)))
        accent = ROLE_COLORS.get(role, ACCENT)
        self.sl_freq.color = accent
        self.sl_gain.color = accent
        self.select_band(self._selected_band)
        self.redraw()

    def select_band(self, band_idx: int) -> None:
        self._selected_band = max(1, min(10, int(band_idx)))
        accent = ROLE_COLORS.get(self.role, ACCENT)
        for i, btn in self._band_btns.items():
            if i == self._selected_band:
                btn.configure(bg=accent, fg="#0c0f14", font=FONT_BOLD)
            else:
                btn.configure(bg=INPUT_BG, fg=TEXT, font=FONT_SMALL)

        flt = self._current_filter()
        self._suppress_inspector_cb = True
        try:
            self.var_band_en.set(bool(flt.get("enabled", True)))
            self.var_type.set(str(flt.get("type", FilterType.PEAKING_EQ.value)))
            self.sl_freq.set_value(float(flt.get("frequency", 1000.0)), notify=False)
            self.sl_gain.set_value(float(flt.get("gain", 0.0)), notify=False)
            self.sl_q.set_value(float(flt.get("qFactor", 0.707)), notify=False)
        finally:
            self._suppress_inspector_cb = False
        self.redraw()

    def _current_filter(self) -> dict[str, Any]:
        eq = self._config.setdefault("parametricEQ", default_eq_dict())
        key = f"filter{self._selected_band}"
        if key not in eq:
            eq[key] = {
                "enabled": True,
                "frequency": DEFAULT_EQ_FREQS[self._selected_band - 1],
                "gain": 0.0,
                "qFactor": 0.707,
                "type": FilterType.PEAKING_EQ.value,
            }
        return eq[key]

    def _on_eq_enable(self) -> None:
        if not self._config:
            return
        self._config.setdefault("parametricEQ", {})["enabled"] = bool(self.var_eq_en.get())
        self.redraw()
        self.on_change()

    def _on_inspector_change(self) -> None:
        if self._suppress_inspector_cb or not self._config:
            return
        flt = self._current_filter()
        flt["enabled"] = bool(self.var_band_en.get())
        flt["type"] = self.var_type.get()
        flt["frequency"] = clamp(self.sl_freq.get_value(), 20.0, 20000.0)
        flt["gain"] = clamp(self.sl_gain.get_value(), -12.0, 12.0)
        flt["qFactor"] = clamp(self.sl_q.get_value(), 0.1, 10.0)
        self.redraw()
        self.on_change()

    def reset_flat(self) -> None:
        if not self._config:
            return
        eq = self._config.setdefault("parametricEQ", default_eq_dict())
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if isinstance(flt, dict):
                flt["gain"] = 0.0
        self.select_band(self._selected_band)
        self.on_change()

    def _plot_bounds(self) -> tuple[float, float, float, float]:
        w = max(240, self.canvas.winfo_width() if self.canvas.winfo_width() > 2 else 740)
        h = max(160, self.canvas.winfo_height() if self.canvas.winfo_height() > 2 else 235)
        return 40.0, 16.0, float(w - 16), float(h - 24)

    def _freq_to_x(self, freq: float) -> float:
        x0, _y0, x1, _y1 = self._plot_bounds()
        f = clamp(freq, 20.0, 20000.0)
        norm = (math.log10(f) - math.log10(20.0)) / (math.log10(20000.0) - math.log10(20.0))
        return x0 + norm * (x1 - x0)

    def _x_to_freq(self, x: float) -> float:
        x0, _y0, x1, _y1 = self._plot_bounds()
        norm = clamp((x - x0) / max(1.0, x1 - x0), 0.0, 1.0)
        return 20.0 * (1000.0 ** norm)

    def _db_to_y(self, db: float) -> float:
        _x0, y0, _x1, y1 = self._plot_bounds()
        norm = (12.0 - clamp(db, -12.0, 12.0)) / 24.0
        return y0 + norm * (y1 - y0)

    def _y_to_db(self, y: float) -> float:
        _x0, y0, _x1, y1 = self._plot_bounds()
        norm = clamp((y - y0) / max(1.0, y1 - y0), 0.0, 1.0)
        return 12.0 - norm * 24.0

    def _on_press(self, event: tk.Event) -> None:
        if not self._config:
            return
        eq = self._config.get("parametricEQ", {})
        best_idx = self._selected_band
        best_d2 = float("inf")
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if not flt:
                continue
            nx = self._freq_to_x(float(flt.get("frequency", 1000.0)))
            ny = self._db_to_y(float(flt.get("gain", 0.0)))
            d2 = (nx - event.x) ** 2 + (ny - event.y) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_idx = idx
        self._drag_band = best_idx if best_d2 <= 26.0 ** 2 else self._selected_band
        self.select_band(self._drag_band)
        if best_d2 <= 26.0 ** 2:
            self._apply_drag_xy(event.x, event.y)

    def _on_motion(self, event: tk.Event) -> None:
        if self._drag_band is not None:
            self._apply_drag_xy(event.x, event.y)

    def _on_release(self, _event: tk.Event) -> None:
        self._drag_band = None

    def _apply_drag_xy(self, x: float, y: float) -> None:
        flt = self._current_filter()
        flt["frequency"] = round(self._x_to_freq(x), 1)
        flt["gain"] = round(self._y_to_db(y), 2)
        self.select_band(self._selected_band)
        self.on_change()

    def _on_ctrl_wheel(self, event: tk.Event) -> None:
        if not _is_modifier_held(event) or not self._config:
            return
        flt = self._current_filter()
        q_cur = float(flt.get("qFactor", 0.707))
        delta = 0.1 if event.delta > 0 else -0.1
        flt["qFactor"] = round(clamp(q_cur + delta, 0.1, 10.0), 2)
        self.select_band(self._selected_band)
        self.on_change()

    def redraw(self) -> None:
        c = self.canvas
        c.delete("all")
        x0, y0, x1, y1 = self._plot_bounds()

        # Frequency log grid
        for f in (30, 50, 100, 200, 500, 1000, 2000, 5000, 10000):
            gx = self._freq_to_x(f)
            c.create_line(gx, y0, gx, y1, fill="#1d2534", width=1)
            lbl = f"{f // 1000}k" if f >= 1000 else str(f)
            c.create_text(gx, y1 + 11, text=lbl, fill=MUTED, font=FONT_TINY)

        # dB horizontal grid
        for db in (-12, -6, 0, 6, 12):
            gy = self._db_to_y(db)
            c.create_line(x0, gy, x1, gy, fill="#35435c" if db == 0 else "#1d2534", width=1 if db != 0 else 2)
            c.create_text(x0 - 20, gy, text=f"{db:+d}" if db else "0 dB", fill=MUTED, font=FONT_TINY)

        if not self._config:
            return

        is_cap = self.role == VirtualAudioDevice.CHAT_CAPTURE.value
        curve = compute_eq_curve(self._config, fs=48000.0, points=180, is_capture=is_cap)
        freqs = curve.get("freqs", [])
        dbs = curve.get("compositeDb", [])
        accent = ROLE_COLORS.get(self.role, ACCENT)
        eq = self._config.get("parametricEQ", {})
        eq_on = bool(eq.get("enabled", True)) and bool(self._config.get("globalEnableState", True))

        if freqs and dbs:
            pts: list[float] = []
            for f, db in zip(freqs, dbs):
                pts.extend([self._freq_to_x(f), self._db_to_y(db)])
            if len(pts) >= 4:
                c.create_line(*pts, fill=accent if eq_on else "#5a667a", width=2.5, smooth=True)

        # Draw 10 filter handles
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if not isinstance(flt, dict):
                continue
            nx = self._freq_to_x(float(flt.get("frequency", 1000.0)))
            ny = self._db_to_y(float(flt.get("gain", 0.0)))
            sel = idx == self._selected_band
            en = bool(flt.get("enabled", True))
            r = 10 if sel else 7
            fill_c = accent if sel else (CARD if en else INPUT_BG)
            out_c = "#ffffff" if sel else (accent if en else "#475569")
            c.create_oval(nx - r, ny - r, nx + r, ny + r, fill=fill_c, outline=out_c, width=2)
            c.create_text(nx, ny, text=str(idx), fill=BG if sel else TEXT, font=FONT_TINY)
