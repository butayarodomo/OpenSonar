"""SteelSeries GG Sonar dark-mode Preset Browser modal and text input dialog."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .theme import (
    BG_BASE,
    BG_CARD,
    BG_ELEVATED,
    BG_INSET,
    BORDER_SUBTLE,
    ROLE_COLORS,
    SONAR_BLUE,
    SS_ORANGE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    best_text_on_gradient,
    qss_gradient,
    role_gradient_pair,
    ui_font,
)


def ask_dark_text(parent: QWidget, title: str, prompt: str, initial: str = "") -> str | None:
    """Display a sleek dark-themed single-line text input dialog."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(400)

    lay = QVBoxLayout(dlg)
    lay.setContentsMargins(18, 16, 18, 16)
    lay.setSpacing(10)

    lbl = QLabel(prompt, dlg)
    lbl.setFont(ui_font(10, bold=True))
    lay.addWidget(lbl)

    edit = QLineEdit(initial, dlg)
    edit.selectAll()
    edit.setFocus()
    lay.addWidget(edit)

    btns = QHBoxLayout()
    btns.addStretch(1)
    btn_cancel = QPushButton("Cancel", dlg)
    btn_cancel.clicked.connect(dlg.reject)
    btn_ok = QPushButton("Save", dlg)
    btn_ok.setObjectName("AccentBtn")
    btn_ok.setDefault(True)
    btn_ok.clicked.connect(dlg.accept)
    btns.addWidget(btn_cancel)
    btns.addWidget(btn_ok)
    lay.addLayout(btns)

    if dlg.exec() == QDialog.DialogCode.Accepted:
        val = edit.text().strip()
        return val if val else None
    return None


class PresetBrowserDialog(QDialog):
    """Searchable modal browser over all 418+ factory and custom presets."""

    def __init__(
        self,
        parent: QWidget,
        role_key: str,
        role_label: str,
        configs: list[dict[str, Any]],
        selected_id: str,
        on_select: Callable[[str], None],
        on_toggle_fav: Callable[[str], None],
        on_delete: Callable[[str], None],
        selected_modified: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Sonar Presets — {role_label}")
        self.resize(660, 560)
        self.setMinimumSize(500, 420)
        self.setModal(True)

        self._role_key = role_key
        self._accent = ROLE_COLORS.get(role_key, SONAR_BLUE)
        self._configs = list(configs)
        self._filtered: list[dict[str, Any]] = []
        self._selected_id = selected_id
        self._selected_modified = bool(selected_modified)
        self._filter_mode = "all"
        self.on_select = on_select
        self.on_toggle_fav = on_toggle_fav
        self.on_delete = on_delete

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        # Header
        head = QHBoxLayout()
        self.lbl_title = QLabel(f"{role_label.upper()} PRESETS  ({len(self._configs)})", self)
        self.lbl_title.setFont(ui_font(13, bold=True))
        self.lbl_title.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        head.addWidget(self.lbl_title)
        head.addStretch(1)
        btn_close = QPushButton("Close", self)
        btn_close.clicked.connect(self.reject)
        head.addWidget(btn_close)
        lay.addLayout(head)

        # Search input
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText(f"Search {len(self._configs)} {role_label.lower()} presets (e.g. Valorant, CS2, Broadcast, Deep Bass)...")
        self.search_edit.textChanged.connect(self._refresh_list)
        lay.addWidget(self.search_edit)

        # Filter pills
        pills = QHBoxLayout()
        pills.setSpacing(6)
        self._filter_btns: dict[str, QPushButton] = {}
        for mode, lbl in (("all", "All"), ("fav", "★ Favorites"), ("builtin", "Factory"), ("custom", "Custom")):
            b = QPushButton(lbl, self)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, m=mode: self._set_filter_mode(m))
            pills.addWidget(b)
            self._filter_btns[mode] = b
        pills.addStretch(1)
        lay.addLayout(pills)

        # Preset list
        self.list_widget = QListWidget(self)
        self.list_widget.setFont(ui_font(10))
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._apply_current())
        self.list_widget.currentRowChanged.connect(lambda _r: self._update_action_buttons())
        lay.addWidget(self.list_widget, stretch=1)

        # Footer action bar
        foot = QHBoxLayout()
        self.btn_fav = QPushButton("★ Favorite", self)
        self.btn_fav.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_fav.clicked.connect(self._fav_current)
        self.btn_del = QPushButton("Delete Custom", self)
        self.btn_del.setObjectName("DangerBtn")
        self.btn_del.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_del.clicked.connect(self._delete_current)
        self.btn_apply = QPushButton("Apply Preset", self)
        self.btn_apply.setObjectName("AccentBtn")
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.clicked.connect(self._apply_current)

        foot.addWidget(self.btn_fav)
        foot.addWidget(self.btn_del)
        foot.addStretch(1)
        foot.addWidget(self.btn_apply)
        lay.addLayout(foot)

        self._set_filter_mode("all")
        self.search_edit.setFocus()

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
        c1, c2 = role_gradient_pair(self._role_key, self._accent)
        fg_act = best_text_on_gradient(c1, c2)
        grad_bg = qss_gradient(c1, c2)
        for m, btn in self._filter_btns.items():
            active = m == mode
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {grad_bg}; color: {fg_act}; border: none; "
                    f"border-radius: 6px; padding: 5px 12px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {BG_ELEVATED}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                    f"border-radius: 6px; padding: 5px 12px; font-size: 11px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {TEXT_PRIMARY}; }}"
                )
        self._refresh_list()

    def _refresh_list(self) -> None:
        q = self.search_edit.text().strip().lower()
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

        self.list_widget.clear()
        sel_row = -1
        for idx, c in enumerate(self._filtered):
            star = "★" if c.get("isFavorite") else "☆"
            kind = "Factory" if c.get("isPreset") else "Custom"
            if c["id"] == self._selected_id:
                active_tag = "   ● ACTIVE (Modified)" if self._selected_modified else "   ● ACTIVE"
            else:
                active_tag = ""
            item = QListWidgetItem(f"{star}  {c['name']}   [{kind}]{active_tag}")
            item.setData(Qt.ItemDataRole.UserRole, c["id"])
            self.list_widget.addItem(item)
            if c["id"] == self._selected_id:
                sel_row = idx

        if sel_row >= 0:
            self.list_widget.setCurrentRow(sel_row)
        elif self._filtered:
            self.list_widget.setCurrentRow(0)
        self._update_action_buttons()

    def _highlighted_item(self) -> dict[str, Any] | None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._filtered):
            return self._filtered[row]
        return None

    def _update_action_buttons(self) -> None:
        item = self._highlighted_item()
        if not item:
            self.btn_fav.setEnabled(False)
            self.btn_del.setEnabled(False)
            self.btn_apply.setEnabled(False)
            return
        self.btn_fav.setEnabled(True)
        self.btn_apply.setEnabled(True)
        if item["id"] == self._selected_id and self._selected_modified:
            self.btn_apply.setText("Restore Preset")
        else:
            self.btn_apply.setText("Apply Preset")
        self.btn_fav.setText("☆ Unfavorite" if item.get("isFavorite") else "★ Favorite")
        self.btn_del.setEnabled(not bool(item.get("isPreset")))

    def _apply_current(self) -> None:
        item = self._highlighted_item()
        if item:
            self.on_select(item["id"])
            self.accept()

    def _fav_current(self) -> None:
        item = self._highlighted_item()
        if item:
            self.on_toggle_fav(item["id"])

    def _delete_current(self) -> None:
        item = self._highlighted_item()
        if item and not item.get("isPreset"):
            self.on_delete(item["id"])
