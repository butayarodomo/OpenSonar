"""Modern minimalist dark theme, scrollable container, and custom pro-audio Canvas widgets."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

from ..models import clamp, fader_dot_rgb

BG = "#0e1018"
SIDEBAR_BG = "#0b0d14"
PANEL = "#121520"
CARD = "#191d2b"
INPUT_BG = "#11141e"
BORDER = "#283044"
TEXT = "#f1f5f9"
MUTED = "#94a3b8"
ACCENT = "#ff6b1a"
OK = "#22c55e"
WARN = "#f59e0b"
DANGER = "#ef4444"

ROLE_COLORS = {
    "master": ACCENT,
    "game": "#00c4ff",
    "chatRender": "#a855f7",
    "media": "#22c55e",
    "aux": "#f59e0b",
    "chatCapture": "#ef4444",
}

ROLE_LABELS = {
    "master": "Master",
    "game": "Game",
    "chatRender": "Chat",
    "media": "Media",
    "aux": "Aux",
    "chatCapture": "Mic",
}

FONT_BASE = ("Sans", 10)
FONT_BOLD = ("Sans", 10, "bold")
FONT_TITLE = ("Sans", 14, "bold")
FONT_SUBTITLE = ("Sans", 11, "bold")
FONT_SMALL = ("Sans", 9)
FONT_TINY = ("Sans", 8)


def apply_ttk_dark_theme(root: tk.Tk) -> None:
    """Configure crisp dark palette across ttk widgets for Linux desktop."""
    root.configure(bg=BG)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(".", background=PANEL, foreground=TEXT, fieldbackground=INPUT_BG, font=FONT_BASE, borderwidth=0)
    style.configure("TFrame", background=BG)
    style.configure("Panel.TFrame", background=PANEL)
    style.configure("Card.TFrame", background=CARD, relief="flat")
    style.configure("TLabel", background=CARD, foreground=TEXT, font=FONT_BASE)
    style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=FONT_SMALL)
    style.configure("Title.TLabel", background=CARD, foreground=TEXT, font=FONT_TITLE)

    style.configure(
        "Dark.TButton",
        background="#222b3b",
        foreground=TEXT,
        bordercolor=BORDER,
        focuscolor="none",
        padding=(12, 6),
        font=FONT_BOLD,
    )
    style.map("Dark.TButton", background=[("active", "#2d384d"), ("pressed", "#1a2230")])

    style.configure(
        "Accent.TButton",
        background=ACCENT,
        foreground="#ffffff",
        focuscolor="none",
        padding=(14, 7),
        font=FONT_BOLD,
    )
    style.map("Accent.TButton", background=[("active", "#ff813b"), ("pressed", "#dc540c")])

    style.configure(
        "Danger.TButton",
        background="#8b2222",
        foreground="#ffffff",
        focuscolor="none",
        padding=(12, 6),
        font=FONT_BOLD,
    )
    style.map("Danger.TButton", background=[("active", "#ac2a2a")])

    style.configure(
        "TCombobox",
        fieldbackground=INPUT_BG,
        background="#222b3b",
        foreground=TEXT,
        arrowcolor=TEXT,
        bordercolor=BORDER,
        padding=5,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", INPUT_BG)],
        foreground=[("readonly", TEXT)],
        selectbackground=[("readonly", INPUT_BG)],
        selectforeground=[("readonly", TEXT)],
    )
    style.configure(
        "Dark.TCheckbutton",
        background=CARD,
        foreground=TEXT,
        indicatorcolor=INPUT_BG,
        font=FONT_BASE,
    )
    style.map("Dark.TCheckbutton", indicatorcolor=[("selected", ACCENT)])
    style.configure(
        "Vertical.TScrollbar",
        background="#242e40",
        troughcolor=BG,
        arrowcolor=MUTED,
        bordercolor=BG,
    )


def _is_modifier_held(event: tk.Event) -> bool:
    """Return True if Ctrl (0x4) or Alt (0x8 / 0x20000) modifier bit is held."""
    state = int(getattr(event, "state", 0) or 0)
    return bool(state & (0x0004 | 0x0008 | 0x20000))


class ScrollableFrame(tk.Frame):
    """Vertically scrollable container whose mousewheel scrolls the page smoothly without widget hijacking."""

    def __init__(self, parent: tk.Widget, bg: str = BG) -> None:
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style="Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self._win_id, width=e.width))
        self.bind_all("<MouseWheel>", self._on_global_wheel, add="+")
        self.bind_all("<Button-4>", self._on_global_wheel_linux, add="+")
        self.bind_all("<Button-5>", self._on_global_wheel_linux, add="+")

    def _pointer_inside(self, event: tk.Event) -> bool:
        w = getattr(event, "widget", None)
        if w is None:
            return False
        try:
            top = self.winfo_toplevel()
            return str(w).startswith(str(top)) and (w.winfo_toplevel() is top)
        except tk.TclError:
            return False

    def _on_global_wheel(self, event: tk.Event) -> None:
        if _is_modifier_held(event) or not self._pointer_inside(event) or not self.winfo_ismapped():
            return
        delta = -1 * int(event.delta / 120) if abs(event.delta) >= 120 else (-1 if event.delta > 0 else 1)
        self.canvas.yview_scroll(delta * 3, "units")

    def _on_global_wheel_linux(self, event: tk.Event) -> None:
        if _is_modifier_held(event) or not self._pointer_inside(event) or not self.winfo_ismapped():
            return
        self.canvas.yview_scroll(-3 if event.num == 4 else 3, "units")

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0.0)


class HorizontalSliderCanvas(tk.Frame):
    """Dark pro-audio horizontal slider supporting click-hold-drag and Ctrl+Scroll fine tuning."""

    def __init__(
        self,
        parent: tk.Widget,
        label: str,
        min_val: float,
        max_val: float,
        value: float = 0.0,
        step: float = 0.1,
        unit: str = "",
        color: str = ACCENT,
        width: int = 180,
        on_change: Callable[[float], None] | None = None,
        bg: str = CARD,
    ) -> None:
        super().__init__(parent, bg=bg)
        self.min_val = float(min_val)
        self.max_val = float(max_val)
        self.step = float(step)
        self.unit = unit
        self.color = color
        self.on_change = on_change
        self._value = clamp(value, self.min_val, self.max_val)

        head = tk.Frame(self, bg=bg)
        head.pack(fill="x")
        self.lbl_name = tk.Label(head, text=label, bg=bg, fg=MUTED, font=FONT_SMALL, anchor="w")
        self.lbl_name.pack(side="left")
        self.lbl_val = tk.Label(head, text="", bg=bg, fg=TEXT, font=FONT_BOLD, anchor="e")
        self.lbl_val.pack(side="right")

        self.canvas = tk.Canvas(self, width=width, height=22, bg=bg, highlightthickness=0, cursor="hand2")
        self.canvas.pack(fill="x", pady=(2, 4))
        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_drag)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<MouseWheel>", self._on_ctrl_wheel)
        self._redraw()

    def _format_val(self, v: float) -> str:
        if self.unit == "%":
            return f"{int(round(v * 100))}%"
        if self.unit == "Hz":
            return f"{int(round(v))} Hz" if v < 1000 else f"{v / 1000.0:.2f} kHz"
        if abs(self.step) >= 1.0:
            return f"{int(round(v))}{(' ' + self.unit) if self.unit else ''}"
        return f"{v:.2f}{(' ' + self.unit) if self.unit else ''}"

    def set_value(self, v: float, notify: bool = False) -> None:
        nv = clamp(v, self.min_val, self.max_val)
        if self.step > 0:
            nv = round(nv / self.step) * self.step
            nv = clamp(nv, self.min_val, self.max_val)
        self._value = nv
        self._redraw()
        if notify and self.on_change:
            self.on_change(self._value)

    def get_value(self) -> float:
        return self._value

    def _on_drag(self, event: tk.Event) -> None:
        w = max(40, self.canvas.winfo_width())
        pad = 10
        ratio = clamp((event.x - pad) / max(1, w - 2 * pad), 0.0, 1.0)
        self.set_value(self.min_val + ratio * (self.max_val - self.min_val), notify=True)

    def _on_ctrl_wheel(self, event: tk.Event) -> None:
        if not _is_modifier_held(event):
            return
        direction = 1 if event.delta > 0 else -1
        delta = self.step if self.step > 0 else (self.max_val - self.min_val) / 50.0
        self.set_value(self._value + direction * delta, notify=True)

    def _redraw(self) -> None:
        self.lbl_val.configure(text=self._format_val(self._value))
        c = self.canvas
        c.delete("all")
        w = max(60, c.winfo_width() if c.winfo_width() > 2 else 180)
        pad = 10
        mid_y = 11
        c.create_line(pad, mid_y, w - pad, mid_y, fill=BORDER, width=6, capstyle="round")
        span = max(1e-9, self.max_val - self.min_val)
        ratio = clamp((self._value - self.min_val) / span, 0.0, 1.0)
        kx = pad + ratio * (w - 2 * pad)
        c.create_line(pad, mid_y, kx, mid_y, fill=self.color, width=6, capstyle="round")
        c.create_oval(kx - 7, mid_y - 7, kx + 7, mid_y + 7, fill="#ffffff", outline=self.color, width=2)


class VerticalFaderStrip(tk.Frame):
    """Mixer channel fader strip with click-hold-drag thumb, live meter bar, and Mute toggle."""

    def __init__(
        self,
        parent: tk.Widget,
        title: str,
        color: str = ACCENT,
        volume: float = 1.0,
        muted: bool = False,
        on_change: Callable[[float, bool], None] | None = None,
        show_enable: bool = False,
        enabled: bool = True,
        on_enable_change: Callable[[bool], None] | None = None,
        compact: bool = False,
    ) -> None:
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=10)
        self.color = color
        self._volume = clamp(volume, 0.0, 1.0)
        self._muted = bool(muted)
        self._enabled = bool(enabled)
        self._meter = 0.0
        self.on_change = on_change
        self.on_enable_change = on_enable_change

        tk.Frame(self, bg=color, height=3).pack(fill="x", pady=(0, 6))
        tk.Label(self, text=title, bg=CARD, fg=TEXT, font=FONT_BOLD).pack()

        self.lbl_pct = tk.Label(self, text="100%", bg=CARD, fg=color, font=FONT_SMALL)
        self.lbl_pct.pack(pady=(2, 4))

        h = 122 if compact else 156
        self.canvas = tk.Canvas(self, width=64, height=h, bg=CARD, highlightthickness=0, cursor="sb_v_double_arrow")
        self.canvas.pack(pady=2)
        self.canvas.bind("<Button-1>", self._on_pointer)
        self.canvas.bind("<B1-Motion>", self._on_pointer)
        self.canvas.bind("<MouseWheel>", self._on_ctrl_wheel)

        self.btn_mute = tk.Button(
            self,
            text="Mute",
            bg="#232c3c",
            fg=MUTED,
            activebackground=DANGER,
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            font=FONT_TINY,
            cursor="hand2",
            command=self._toggle_mute,
        )
        self.btn_mute.pack(fill="x", pady=(6, 0))

        self.btn_enable: tk.Button | None = None
        if show_enable:
            self.btn_enable = tk.Button(
                self,
                text="Active",
                bg=OK if self._enabled else "#232c3c",
                fg="#08120c" if self._enabled else MUTED,
                relief="flat",
                bd=0,
                padx=6,
                pady=3,
                font=FONT_TINY,
                cursor="hand2",
                command=self._toggle_enable,
            )
            self.btn_enable.pack(fill="x", pady=(4, 0))

        self.sync(volume, muted, enabled)

    def _y_bounds(self) -> tuple[float, float]:
        h = max(90, int(self.canvas["height"]))
        return 12.0, float(h - 12)

    def _on_pointer(self, event: tk.Event) -> None:
        top, bot = self._y_bounds()
        ratio = clamp((bot - event.y) / max(1.0, bot - top), 0.0, 1.0)
        self._volume = round(ratio, 3)
        self._redraw()
        if self.on_change:
            self.on_change(self._volume, self._muted)

    def _on_ctrl_wheel(self, event: tk.Event) -> None:
        if not _is_modifier_held(event):
            return
        step = 0.03 if event.delta > 0 else -0.03
        self._volume = round(clamp(self._volume + step, 0.0, 1.0), 3)
        self._redraw()
        if self.on_change:
            self.on_change(self._volume, self._muted)

    def _toggle_mute(self) -> None:
        self._muted = not self._muted
        self._redraw()
        if self.on_change:
            self.on_change(self._volume, self._muted)

    def _toggle_enable(self) -> None:
        self._enabled = not self._enabled
        self._redraw()
        if self.on_enable_change:
            self.on_enable_change(self._enabled)

    def sync(self, volume: float, muted: bool, enabled: bool = True) -> None:
        self._volume = clamp(volume, 0.0, 1.0)
        self._muted = bool(muted)
        self._enabled = bool(enabled)
        self._redraw()

    def set_meter(self, level: float) -> None:
        lvl = clamp(level, 0.0, 1.0)
        if abs(lvl - self._meter) < 0.015:
            return
        self._meter = lvl
        self._redraw_meter_only()

    @staticmethod
    def _dot_hex(t: float) -> str:
        r, g, b = fader_dot_rgb(t)
        return f"#{r:02x}{g:02x}{b:02x}"

    def _redraw_meter_only(self) -> None:
        c = self.canvas
        c.delete("meter")
        top, bot = self._y_bounds()
        span = max(1.0, bot - top)
        cx = 20.0
        bar_x0, bar_x1 = 13.0, 27.0
        n_dots = 16
        r = 2.4
        c.create_oval(bar_x0, top - 6, bar_x1, top + 6, fill="#232430", outline="#383b4a", tags="meter")
        c.create_oval(bar_x0, bot - 6, bar_x1, bot + 6, fill="#232430", outline="#383b4a", tags="meter")
        c.create_rectangle(bar_x0, top, bar_x1, bot, fill="#232430", outline="#383b4a", tags="meter")
        c.create_rectangle(bar_x0 + 2, top - 2, bar_x1 - 2, bot + 2, fill="#14151d", outline="", tags="meter")

        eff_m = (0.0 if (self._muted or self._volume <= 0.01) else self._meter) * self._volume
        has_live = (not self._muted) and self._meter > 0.01
        denom = float(max(1, n_dots - 1))
        for i in range(n_dots):
            frac = i / denom
            dy = bot - frac * span
            in_vol = (self._volume > 0.01) and (frac <= self._volume + 0.025)
            if self._muted:
                col = "#4c5363" if in_vol else "#2b303c"
            elif not in_vol:
                col = "#788292"
            elif has_live:
                if eff_m >= (frac - 0.03):
                    col = self._dot_hex(frac)
                else:
                    r_d, g_d, b_d = (max(24, c // 2) for c in fader_dot_rgb(frac))
                    col = f"#{r_d:02x}{g_d:02x}{b_d:02x}"
            else:
                col = self._dot_hex(frac)
            c.create_oval(cx - r, dy - r, cx + r, dy + r, fill=col, outline="", tags="meter")
        c.tag_raise("handle")

    def _redraw(self) -> None:
        if self._muted:
            self.lbl_pct.configure(text="MUTED", fg=DANGER)
            self.btn_mute.configure(text="MUTED", bg=DANGER, fg="#ffffff")
        else:
            self.lbl_pct.configure(text=f"{int(round(self._volume * 100))}%", fg=self.color)
            self.btn_mute.configure(text="MUTE", bg="#232c3c", fg=MUTED)
        if self.btn_enable is not None:
            if self._enabled:
                self.btn_enable.configure(text="ROUTED", bg="#14532d", fg="#bbf7d0")
            else:
                self.btn_enable.configure(text="OFF", bg="#232c3c", fg=MUTED)

        c = self.canvas
        c.delete("all")
        top, bot = self._y_bounds()
        self._redraw_meter_only()
        ky = bot - self._volume * (bot - top)
        xt, xk, xr = 24.0, 31.0, 56.0
        half_h = 8.0
        c.create_polygon(
            xt, ky,
            xk, ky - half_h,
            xr, ky - half_h,
            xr, ky + half_h,
            xk, ky + half_h,
            fill="#252834",
            outline="#45495c",
            width=1,
            tags="handle",
        )
        c.create_text(
            (xk + xr) / 2.0,
            ky,
            text=str(int(round(self._volume * 100))),
            fill="#656d7e" if self._muted else "#a0a9ba",
            font=FONT_TINY,
            tags="handle",
        )


class ChatMixBalanceCanvas(tk.Frame):
    """Interactive ChatMix balance slider (-1.0 Game .. +1.0 Chat) with live curve percentage."""

    def __init__(self, parent: tk.Widget, balance: float = 0.0, on_change: Callable[[float], None] | None = None) -> None:
        super().__init__(parent, bg=CARD)
        self._balance = clamp(balance, -1.0, 1.0)
        self.on_change = on_change

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x")
        tk.Label(head, text="ChatMix Balance", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(side="left")
        self.lbl_info = tk.Label(head, text="Game 100% / Chat 100%", bg=CARD, fg=MUTED, font=FONT_SMALL)
        self.lbl_info.pack(side="right")

        bar_row = tk.Frame(self, bg=CARD)
        bar_row.pack(fill="x", pady=(6, 0))
        tk.Label(bar_row, text="GAME", bg=CARD, fg=ROLE_COLORS["game"], font=FONT_BOLD).pack(side="left", padx=(0, 8))
        self.canvas = tk.Canvas(bar_row, height=34, bg=CARD, highlightthickness=0, cursor="hand2")
        self.canvas.pack(side="left", fill="x", expand=True)
        tk.Label(bar_row, text="CHAT", bg=CARD, fg=ROLE_COLORS["chatRender"], font=FONT_BOLD).pack(side="left", padx=(8, 0))

        self.canvas.bind("<Configure>", lambda _e: self._redraw())
        self.canvas.bind("<Button-1>", self._on_drag)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<Double-Button-1>", lambda _e: self.set_balance(0.0, notify=True))
        self.set_balance(balance, notify=False)

    def set_balance(self, bal: float, notify: bool = False) -> None:
        self._balance = round(clamp(bal, -1.0, 1.0), 3)
        self._redraw()
        if notify and self.on_change:
            self.on_change(self._balance)

    def _on_drag(self, event: tk.Event) -> None:
        w = max(100, self.canvas.winfo_width())
        pad = 14
        ratio = clamp((event.x - pad) / max(1, w - 2 * pad), 0.0, 1.0)
        bal = ratio * 2.0 - 1.0
        if abs(bal) < 0.04:
            bal = 0.0
        self.set_balance(bal, notify=True)

    def _redraw(self) -> None:
        from ..dsp import chatmix_gains

        g, c_gain = chatmix_gains(self._balance)
        self.lbl_info.configure(text=f"Game {int(round(g * 100))}%  •  Chat {int(round(c_gain * 100))}%  (double-click to center)")
        cv = self.canvas
        cv.delete("all")
        w = max(120, cv.winfo_width() if cv.winfo_width() > 2 else 280)
        pad = 14
        mid = w / 2.0
        y = 17
        cv.create_line(pad, y, mid, y, fill=ROLE_COLORS["game"], width=6, capstyle="round")
        cv.create_line(mid, y, w - pad, y, fill=ROLE_COLORS["chatRender"], width=6, capstyle="round")
        cv.create_line(mid, 6, mid, 28, fill=BORDER, width=2)
        kx = pad + ((self._balance + 1.0) / 2.0) * (w - 2 * pad)
        cv.create_oval(kx - 10, y - 10, kx + 10, y + 10, fill="#ffffff", outline=ACCENT, width=3)
