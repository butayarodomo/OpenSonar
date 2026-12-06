"""Simplified, friendly 5-lane Drag & Drop App Routing Board for Linux PipeWire / PulseAudio."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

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
    INPUT_BG,
    MUTED,
    ROLE_COLORS,
    TEXT,
    HorizontalSliderCanvas,
)

LANES = [
    ("unassigned", "Default Output", "#64748b"),
    ("game", "Game", ROLE_COLORS["game"]),
    ("chatRender", "Chat", ROLE_COLORS["chatRender"]),
    ("media", "Media", ROLE_COLORS["media"]),
    ("aux", "Aux", ROLE_COLORS["aux"]),
]


class AppRoutingBoard(tk.Frame):
    """5-lane visual board: drag any running app card or click channel pills to move audio streams."""

    def __init__(
        self,
        parent: tk.Widget,
        on_refresh: Callable[[], None],
        on_route: Callable[[str, int, str, str], None],
        on_volume: Callable[[str, int, float], None],
        on_mute: Callable[[str, int, bool], None],
    ) -> None:
        super().__init__(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        self.on_refresh = on_refresh
        self.on_route = on_route
        self.on_volume = on_volume
        self.on_mute = on_mute

        self._sessions: list[dict[str, Any]] = []
        self._virtual_channels: dict[str, dict[str, Any]] = {}
        self._lane_frames: dict[str, tk.Frame] = {}
        self._col_count = 5
        self._drag_ghost: tk.Toplevel | None = None
        self._drag_payload: dict[str, Any] | None = None

        head = tk.Frame(self, bg=CARD)
        head.pack(fill="x", pady=(0, 8))
        title_box = tk.Frame(head, bg=CARD)
        title_box.pack(side="left", fill="x", expand=True)
        tk.Label(title_box, text="Running Apps — Drag & Drop to Channel", bg=CARD, fg=TEXT, font=FONT_SUBTITLE).pack(anchor="w")
        tk.Label(
            title_box,
            text="Drag app header (⋮⋮) onto a channel below, or click Game / Chat / Media / Aux directly",
            bg=CARD,
            fg=MUTED,
            font=FONT_SMALL,
        ).pack(anchor="w")

        ttk.Button(head, text="Refresh Apps", style="Dark.TButton", command=self.on_refresh).pack(side="right")

        self.grid_wrap = tk.Frame(self, bg=CARD)
        self.grid_wrap.pack(fill="x", expand=True)
        self.grid_wrap.bind("<Configure>", self._on_resize)
        self.render(self._sessions, self._virtual_channels)

    def _on_resize(self, event: tk.Event) -> None:
        new_cols = 5 if event.width >= 940 else (2 if event.width >= 520 else 1)
        if new_cols != self._col_count:
            self._col_count = new_cols
            self._relayout_lanes()

    def _relayout_lanes(self) -> None:
        for col in range(5):
            self.grid_wrap.columnconfigure(col, weight=1 if col < self._col_count else 0)
        for idx, (key, _lbl, _col) in enumerate(LANES):
            lf = self._lane_frames.get(key)
            if lf is not None:
                lf.grid(row=idx // self._col_count, column=idx % self._col_count, padx=4, pady=4, sticky="nsew")

    def render(self, sessions: list[dict[str, Any]], virtual_channels: dict[str, dict[str, Any]]) -> None:
        self._sessions = list(sessions)
        self._virtual_channels = dict(virtual_channels)
        for child in self.grid_wrap.winfo_children():
            child.destroy()
        self._lane_frames.clear()

        for key, label, color in LANES:
            sub = (
                "System Default"
                if key == "unassigned"
                else str(virtual_channels.get(key, {}).get("deviceId") or f"OpenSonar_{label}")
            )
            cards = [s for s in self._sessions if (s.get("channel") or "unassigned") == key]

            lane = tk.Frame(self.grid_wrap, bg=INPUT_BG, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=8)
            lane._lane_key = key  # type: ignore[attr-defined]
            lane._accent_color = color  # type: ignore[attr-defined]
            self._lane_frames[key] = lane

            tk.Frame(lane, bg=color, height=3).pack(fill="x", pady=(0, 6))
            lhead = tk.Frame(lane, bg=INPUT_BG)
            lhead.pack(fill="x")
            tk.Label(lhead, text=label, bg=INPUT_BG, fg=TEXT, font=FONT_BOLD).pack(side="left")
            tk.Label(lhead, text=f"{len(cards)}", bg=INPUT_BG, fg=MUTED, font=FONT_SMALL).pack(side="right")

            tk.Label(lane, text=sub, bg=INPUT_BG, fg=MUTED, font=FONT_TINY, anchor="w").pack(fill="x", pady=(1, 6))

            if not cards:
                tk.Label(lane, text="Drop app here", bg=INPUT_BG, fg="#566378", font=FONT_SMALL, pady=14).pack(fill="x")
            else:
                for s in cards:
                    self._build_card(lane, s)

        self._relayout_lanes()

    def _build_card(self, parent: tk.Frame, s: dict[str, Any]) -> None:
        sid = str(s.get("id", ""))
        pid = int(s.get("pid", 0) or 0)
        name = str(s.get("name", ""))
        disp = str(s.get("displayName") or name)
        cur_ch = str(s.get("channel") or "unassigned")
        vol = float(s.get("volume", 1.0))
        muted = bool(s.get("muted", False))

        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=8, pady=7)
        card.pack(fill="x", pady=4)

        top = tk.Frame(card, bg=CARD, cursor="fleur")
        top.pack(fill="x")
        lbl_name = tk.Label(top, text=f"⋮⋮ {disp}", bg=CARD, fg=TEXT, font=FONT_BOLD, anchor="w", cursor="fleur")
        lbl_name.pack(side="left", fill="x", expand=True)
        lbl_pid = tk.Label(top, text=f"#{pid}" if pid else "", bg=CARD, fg=MUTED, font=FONT_TINY, cursor="fleur")
        lbl_pid.pack(side="right")

        for drag_w in (top, lbl_name, lbl_pid):
            drag_w.bind("<ButtonPress-1>", lambda e, p_id=pid, s_id=sid, nm=name, dn=disp: self._start_drag(e, s_id, p_id, nm, dn))
            drag_w.bind("<B1-Motion>", self._move_drag)
            drag_w.bind("<ButtonRelease-1>", self._drop_drag)

        ctrl = tk.Frame(card, bg=CARD)
        ctrl.pack(fill="x", pady=(4, 4))
        sl = HorizontalSliderCanvas(
            ctrl, "Volume", 0.0, 1.0, vol, step=0.02, unit="%", color=ACCENT, width=105,
            on_change=lambda v, s_id=sid, p_id=pid: self.on_volume(s_id, p_id, v),
        )
        sl.pack(side="left", fill="x", expand=True, padx=(0, 6))

        tk.Button(
            ctrl,
            text="Unmute" if muted else "Mute",
            bg=DANGER if muted else "#232c3c",
            fg="#ffffff" if muted else MUTED,
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            font=FONT_TINY,
            cursor="hand2",
            command=lambda s_id=sid, p_id=pid, m=(not muted): self.on_mute(s_id, p_id, m),
        ).pack(side="right")

        chips = tk.Frame(card, bg=CARD)
        chips.pack(fill="x")
        for ck, clbl in (("game", "Game"), ("chatRender", "Chat"), ("media", "Media"), ("aux", "Aux"), ("unassigned", "Def")):
            active = cur_ch == ck
            col = ROLE_COLORS.get(ck, ACCENT)
            tk.Button(
                chips,
                text=clbl,
                bg=col if active else INPUT_BG,
                fg=BG if active else MUTED,
                relief="flat",
                bd=0,
                padx=5,
                pady=2,
                font=FONT_TINY,
                cursor="hand2",
                command=lambda s_id=sid, p_id=pid, nm=name, target=ck: self.on_route(s_id, p_id, nm, target),
            ).pack(side="left", padx=2)

    def _start_drag(self, event: tk.Event, sid: str, pid: int, name: str, display: str) -> None:
        self._drag_payload = {"id": sid, "pid": pid, "name": name, "display": display}
        if self._drag_ghost is not None:
            self._drag_ghost.destroy()
        ghost = tk.Toplevel(self)
        ghost.overrideredirect(True)
        try:
            ghost.attributes("-alpha", 0.88)
            ghost.attributes("-topmost", True)
        except Exception:
            pass
        tk.Label(ghost, text=f"  Moving: {display}  ", bg=ACCENT, fg="#ffffff", font=FONT_BOLD, pady=6, padx=10).pack()
        ghost.geometry(f"+{event.x_root + 10}+{event.y_root + 10}")
        self._drag_ghost = ghost

    def _lane_at_root_xy(self, rx: int, ry: int) -> str | None:
        for key, lf in self._lane_frames.items():
            if lf.winfo_rootx() <= rx <= lf.winfo_rootx() + lf.winfo_width() and lf.winfo_rooty() <= ry <= lf.winfo_rooty() + lf.winfo_height():
                return key
        return None

    def _move_drag(self, event: tk.Event) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.geometry(f"+{event.x_root + 10}+{event.y_root + 10}")
        hovered = self._lane_at_root_xy(event.x_root, event.y_root)
        for key, lf in self._lane_frames.items():
            lf.configure(
                highlightbackground=lf._accent_color if key == hovered else BORDER,  # type: ignore[attr-defined]
                highlightthickness=2 if key == hovered else 1,
            )

    def _drop_drag(self, event: tk.Event) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.destroy()
            self._drag_ghost = None
        for lf in self._lane_frames.values():
            lf.configure(highlightbackground=BORDER, highlightthickness=1)

        target = self._lane_at_root_xy(event.x_root, event.y_root)
        payload = self._drag_payload
        self._drag_payload = None
        if payload and target:
            self.on_route(payload["id"], payload["pid"], payload["name"], target)
