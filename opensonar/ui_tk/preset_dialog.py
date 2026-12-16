"""Searchable native dark-mode Preset Browser & input dialog for Tkinter."""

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
    FONT_TINY,
    FONT_TITLE,
    INPUT_BG,
    MUTED,
    TEXT,
)


def ask_dark_string(parent: tk.Misc, title: str, prompt: str, initial: str = "") -> str | None:
    """Display a clean dark-themed single-line text prompt modal."""
    result: list[str | None] = [None]
    dlg = tk.Toplevel(parent)
    dlg.title(title)
    dlg.configure(bg=CARD)
    dlg.resizable(False, False)
    dlg.transient(parent.winfo_toplevel())
    dlg.grab_set()

    wrap = tk.Frame(dlg, bg=CARD, padx=16, pady=14)
    wrap.pack(fill="both", expand=True)
    tk.Label(wrap, text=prompt, bg=CARD, fg=TEXT, font=FONT_BOLD).pack(anchor="w", pady=(0, 8))

    var = tk.StringVar(value=initial)
    entry = tk.Entry(
        wrap, textvariable=var, width=38, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
        highlightbackground=BORDER, highlightthickness=1, relief="flat", font=FONT_SMALL,
    )
    entry.pack(fill="x", ipady=5)
    entry.select_range(0, "end")
    entry.focus_set()

    def _ok() -> None:
        val = var.get().strip()
        result[0] = val if val else None
        dlg.destroy()

    btns = tk.Frame(wrap, bg=CARD)
    btns.pack(fill="x", pady=(12, 0))
    ttk.Button(btns, text="Cancel", style="Dark.TButton", command=dlg.destroy).pack(side="right", padx=(6, 0))
    ttk.Button(btns, text="Save", style="Accent.TButton", command=_ok).pack(side="right")

    dlg.bind("<Return>", lambda _e: _ok())
    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    parent.winfo_toplevel().wait_window(dlg)
    return result[0]


class PresetModalDialog(tk.Toplevel):
    """Searchable modal browser over all bundled (418) and user presets for a channel."""

    def __init__(
        self,
        parent: tk.Widget,
        role_label: str,
        configs: list[dict[str, Any]],
        selected_id: str,
        on_select: Callable[[str], None],
        on_toggle_fav: Callable[[str], None],
        on_delete: Callable[[str], None],
        selected_modified: bool = False,
    ) -> None:
        super().__init__(parent)
        self.title(f"Select Preset — {role_label}")
        self.configure(bg=BG)
        self.geometry("620x540")
        self.minsize(480, 400)
        self.transient(parent.winfo_toplevel())
        self.grab_set()

        self._configs = list(configs)
        self._filtered: list[dict[str, Any]] = []
        self._selected_id = selected_id
        self._selected_modified = bool(selected_modified)
        self._filter_mode = "all"
        self.on_select = on_select
        self.on_toggle_fav = on_toggle_fav
        self.on_delete = on_delete

        wrap = tk.Frame(self, bg=BG, padx=14, pady=12)
        wrap.pack(fill="both", expand=True)

        head = tk.Frame(wrap, bg=BG)
        head.pack(fill="x", pady=(0, 8))
        tk.Label(head, text=f"{role_label} Presets ({len(self._configs)})", bg=BG, fg=TEXT, font=FONT_TITLE).pack(side="left")
        ttk.Button(head, text="Close", style="Dark.TButton", command=self.destroy).pack(side="right")

        # Search entry
        self.var_search = tk.StringVar()
        self.var_search.trace_add("write", lambda *_: self._refresh_list())
        self.search_entry = tk.Entry(
            wrap,
            textvariable=self.var_search,
            bg=INPUT_BG,
            fg=TEXT,
            insertbackground=TEXT,
            highlightbackground=BORDER,
            highlightthickness=1,
            relief="flat",
            font=FONT_SMALL,
        )
        self.search_entry.pack(fill="x", ipady=6, pady=(0, 8))
        self.search_entry.focus_set()

        # Filter pills
        pills = tk.Frame(wrap, bg=BG)
        pills.pack(fill="x", pady=(0, 8))
        self._filter_btns: dict[str, tk.Button] = {}
        for mode, lbl in (("all", "All"), ("fav", "★ Favorites"), ("builtin", "Factory"), ("custom", "Custom")):
            btn = tk.Button(
                pills,
                text=lbl,
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=FONT_SMALL,
                cursor="hand2",
                command=lambda m=mode: self._set_filter_mode(m),
            )
            btn.pack(side="left", padx=(0, 6))
            self._filter_btns[mode] = btn

        # Scrollable preset Listbox
        list_frame = tk.Frame(wrap, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        list_frame.pack(fill="both", expand=True)

        self.listbox = tk.Listbox(
            list_frame,
            bg=CARD,
            fg=TEXT,
            selectbackground=ACCENT,
            selectforeground=BG,
            activestyle="none",
            borderwidth=0,
            highlightthickness=0,
            font=FONT_SMALL,
        )
        sb = ttk.Scrollbar(list_frame, orient="vertical", command=self.listbox.yview, style="Vertical.TScrollbar")
        self.listbox.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.listbox.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        self.listbox.bind("<Double-Button-1>", lambda _e: self._apply_current())
        self.listbox.bind("<<ListboxSelect>>", lambda _e: self._update_action_buttons())

        # Footer action bar
        foot = tk.Frame(wrap, bg=BG)
        foot.pack(fill="x", pady=(10, 0))
        self.btn_fav = ttk.Button(foot, text="★ Favorite", style="Dark.TButton", command=self._fav_current)
        self.btn_fav.pack(side="left", padx=(0, 6))
        self.btn_del = ttk.Button(foot, text="Delete Custom", style="Danger.TButton", command=self._delete_current)
        self.btn_del.pack(side="left")
        self.btn_apply = ttk.Button(foot, text="Apply Preset", style="Accent.TButton", command=self._apply_current)
        self.btn_apply.pack(side="right")

        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._apply_current())
        self._set_filter_mode("all")

    def update_configs(
        self,
        configs: list[dict[str, Any]],
        selected_id: str,
        selected_modified: bool | None = None,
    ) -> None:
        self._configs = list(configs)
        self._selected_id = selected_id
        if selected_modified is not None:
            self._selected_modified = bool(selected_modified)
        self._refresh_list()

    def _set_filter_mode(self, mode: str) -> None:
        self._filter_mode = mode
        for m, btn in self._filter_btns.items():
            active = m == mode
            btn.configure(bg=ACCENT if active else CARD, fg=BG if active else TEXT, font=FONT_BOLD if active else FONT_SMALL)
        self._refresh_list()

    def _refresh_list(self) -> None:
        q = self.var_search.get().strip().lower()
        out = []
        for c in self._configs:
            if q and q not in c["name"].lower():
                continue
            if self._filter_mode == "fav" and not c.get("isFavorite"):
                continue
            if self._filter_mode == "builtin" and not c.get("isPreset"):
                continue
            if self._filter_mode == "custom" and c.get("isPreset"):
                continue
            out.append(c)
        self._filtered = out

        self.listbox.delete(0, "end")
        sel_idx = None
        for idx, c in enumerate(self._filtered):
            star = "★ " if c.get("isFavorite") else "   "
            kind = "[Factory]" if c.get("isPreset") else "[Custom]"
            if c["id"] == self._selected_id:
                mark = "  ◀ ACTIVE (Modified)" if self._selected_modified else "  ◀ ACTIVE"
            else:
                mark = ""
            self.listbox.insert("end", f"{star}{c['name']}   {kind}{mark}")
            if c["id"] == self._selected_id:
                sel_idx = idx
        if sel_idx is not None:
            self.listbox.selection_set(sel_idx)
            self.listbox.see(sel_idx)
        elif self._filtered:
            self.listbox.selection_set(0)
        self._update_action_buttons()

    def _highlighted_item(self) -> dict[str, Any] | None:
        sel = self.listbox.curselection()
        if not sel:
            return None
        idx = int(sel[0])
        if 0 <= idx < len(self._filtered):
            return self._filtered[idx]
        return None

    def _update_action_buttons(self) -> None:
        item = self._highlighted_item()
        if not item:
            self.btn_del.configure(state="disabled")
            self.btn_fav.configure(state="disabled")
            return
        self.btn_fav.configure(state="normal", text="☆ Unfavorite" if item.get("isFavorite") else "★ Favorite")
        self.btn_del.configure(state="disabled" if item.get("isPreset") else "normal")
        self.btn_apply.configure(
            text="Restore Preset" if (item["id"] == self._selected_id and self._selected_modified) else "Apply Preset"
        )

    def _apply_current(self) -> None:
        item = self._highlighted_item()
        if item:
            self.on_select(item["id"])
            self.destroy()

    def _fav_current(self) -> None:
        item = self._highlighted_item()
        if item:
            self.on_toggle_fav(item["id"])

    def _delete_current(self) -> None:
        item = self._highlighted_item()
        if item and not item.get("isPreset"):
            self.on_delete(item["id"])
