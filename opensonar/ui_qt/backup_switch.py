"""SteelSeries GG Sonar Backup Device Switch & Linux PipeWire Virtual Device Manager view."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..models import ALL_ROLES
from .theme import (
    BG_ELEVATED,
    BG_INSET,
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
    make_icon,
    qss_gradient,
    role_gradient_pair,
    ui_font,
)
from .widgets import ElidedComboBox, ElidedLabel, SonarToggleSwitch


class BackupSwitchView(QWidget):
    """Backup Device Switch priority/exclusion lists + Linux PipeWire Virtual Devices & Settings."""

    deviceSelected = pyqtSignal(str, str)  # flow ("render"|"capture"|"stream"), device_id
    channelTargetChanged = pyqtSignal(str, str)  # role_key, device_id ("" = follow master)
    fallbackChanged = pyqtSignal()
    activateBridgeRequested = pyqtSignal()
    setOsDefaultRequested = pyqtSignal()
    exportPipewireRequested = pyqtSignal()
    openSoundSettingsRequested = pyqtSignal()
    kvBoolChanged = pyqtSignal(str, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._devices: list[dict[str, Any]] = []
        self._excluded: set[str] = set()
        self._prio_render: list[str] = []
        self._prio_capture: list[str] = []
        self._sel_out = ""
        self._sel_cap = ""
        self._eff_out = ""
        self._eff_cap = ""
        self._sel_stream = ""
        self._offline_prio_render: list[str] = []
        self._offline_prio_capture: list[str] = []
        self._suppress = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        # Card 1: Backup Device Switch Header & Toggles
        top_card = QFrame(self)
        top_card.setObjectName("Card")
        tlay = QVBoxLayout(top_card)
        tlay.setContentsMargins(16, 14, 16, 14)
        tlay.setSpacing(10)

        hrow = QHBoxLayout()
        ico = QLabel(top_card)
        ico.setPixmap(make_icon("backup", SONAR_BLUE, 20).pixmap(20, 20))
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        ttl = QLabel("BACKUP DEVICE SWITCH  &  HARDWARE ROUTING", top_card)
        ttl.setFont(ui_font(12, bold=True))
        ttl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        sub = QLabel("Prioritize fallback headsets/mics and exclude HDMI/monitor outputs you never want Sonar to switch to", top_card)
        sub.setFont(ui_font(9))
        sub.setStyleSheet(f"color: {TEXT_SECONDARY};")
        sub.setWordWrap(True)
        tcol.addWidget(ttl)
        tcol.addWidget(sub)
        hrow.addWidget(ico)
        hrow.addLayout(tcol, stretch=1)

        self.sw_fb_en = SonarToggleSwitch("Automatic Backup Switch", checked=True, accent=SONAR_BLUE, parent=top_card)
        self.sw_fb_en.toggled.connect(lambda v: self.kvBoolChanged.emit("IS_FALLBACK_ENABLED", v))
        hrow.addWidget(self.sw_fb_en)
        tlay.addLayout(hrow)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(12)
        self.sw_fb_boot = SonarToggleSwitch("Remember priority across restarts", checked=True, accent=SONAR_BLUE, parent=top_card)
        self.sw_fb_boot.toggled.connect(lambda v: self.kvBoolChanged.emit("IS_FALLBACK_ON_REBOOT_ENABLED", v))
        self.sw_link_all = SonarToggleSwitch("Link render channel volume ratios", checked=False, accent=SS_ORANGE, parent=top_card)
        self.sw_link_all.toggled.connect(lambda v: self.kvBoolChanged.emit("IS_RENDER_LINK_ALL_ENABLED", v))
        opts_row.addWidget(self.sw_fb_boot)
        opts_row.addWidget(self.sw_link_all)
        opts_row.addStretch(1)

        lbl_stream = QLabel("Stream Output:", top_card)
        lbl_stream.setFont(ui_font(9))
        lbl_stream.setStyleSheet(f"color: {TEXT_SECONDARY};")
        self.cmb_stream = ElidedComboBox(top_card)
        self.cmb_stream.setMinimumWidth(140)
        self.cmb_stream.setMaximumWidth(230)
        self.cmb_stream.currentIndexChanged.connect(self._on_stream_combo)
        opts_row.addWidget(lbl_stream)
        opts_row.addWidget(self.cmb_stream)
        tlay.addLayout(opts_row)
        lay.addWidget(top_card)

        # Card 2: Two-Column Priority Queues (Playback Output vs Microphone Input)
        queues_row = QHBoxLayout()
        queues_row.setSpacing(12)

        self.render_panel = self._build_queue_card(
            "PLAYBACK PRIORITY (HEADPHONES / SPEAKERS)",
            "Devices in order of fallback preference. Top item is your primary output.",
            ROLE_COLORS["game"],
            is_render=True,
        )
        self.capture_panel = self._build_queue_card(
            "MICROPHONE PRIORITY (INPUT DEVICES)",
            "Backup order when your primary microphone disconnects.",
            ROLE_COLORS["chatCapture"],
            is_render=False,
        )
        queues_row.addWidget(self.render_panel["card"], stretch=1)
        queues_row.addWidget(self.capture_panel["card"], stretch=1)
        lay.addLayout(queues_row)

        # Card 3: Linux PipeWire / PulseAudio Virtual Devices
        pw_card = QFrame(self)
        pw_card.setObjectName("Card")
        play = QVBoxLayout(pw_card)
        play.setContentsMargins(16, 14, 16, 14)
        play.setSpacing(10)

        pw_head = QHBoxLayout()
        pw_head.setSpacing(6)
        pw_t = QLabel("LINUX VIRTUAL AUDIO DEVICES  (PIPEWIRE)", pw_card)
        pw_t.setFont(ui_font(10, bold=True))
        pw_t.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.5px;")
        pw_head.addWidget(pw_t)
        pw_head.addStretch(1)

        self.btn_bridge = QPushButton("Activate Virtual Sinks", pw_card)
        self.btn_bridge.setObjectName("AccentBtn")
        self.btn_bridge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_bridge.clicked.connect(self.activateBridgeRequested.emit)
        btn_def = QPushButton("Set OS Default", pw_card)
        btn_def.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_def.clicked.connect(self.setOsDefaultRequested.emit)
        btn_exp = QPushButton("Export PipeWire", pw_card)
        btn_exp.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_exp.clicked.connect(self.exportPipewireRequested.emit)
        btn_pavu = QPushButton("Sound Settings", pw_card)
        btn_pavu.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_pavu.clicked.connect(self.openSoundSettingsRequested.emit)

        for b in (self.btn_bridge, btn_def, btn_exp, btn_pavu):
            if b is not self.btn_bridge:
                b.setStyleSheet("padding: 5px 9px; font-size: 11px;")
            else:
                b.setStyleSheet("padding: 5px 10px; font-size: 11px;")
            pw_head.addWidget(b)
        play.addLayout(pw_head)

        self.lbl_pw_guidance = QLabel("", pw_card)
        self.lbl_pw_guidance.setFont(ui_font(9))
        self.lbl_pw_guidance.setStyleSheet(f"color: {TEXT_SECONDARY};")
        self.lbl_pw_guidance.setWordWrap(True)
        play.addWidget(self.lbl_pw_guidance)

        chips_grid = QGridLayout()
        chips_grid.setSpacing(8)
        self._vchips: dict[str, tuple[QLabel, QLabel, QComboBox]] = {}
        for idx, role in enumerate(ALL_ROLES):
            rk = role.value
            chips_grid.setColumnStretch(idx, 1)
            chip = QFrame(pw_card)
            chip.setObjectName("InsetCard")
            chip.setMinimumWidth(0)
            chip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            clay = QVBoxLayout(chip)
            clay.setContentsMargins(10, 8, 10, 8)
            clay.setSpacing(4)

            c1, c2 = role_gradient_pair(rk)
            bar = QFrame(chip)
            bar.setFixedHeight(2)
            bar.setStyleSheet(f"background-color: {qss_gradient(c1, c2)}; border: none;")
            clay.addWidget(bar)

            rtop = QHBoxLayout()
            rlbl = QLabel(ROLE_LABELS[rk], chip)
            rlbl.setFont(ui_font(10, bold=True))
            st_lbl = QLabel("○ Off", chip)
            st_lbl.setFont(ui_font(8, bold=True))
            st_lbl.setStyleSheet(f"color: {WARN};")
            rtop.addWidget(rlbl)
            rtop.addStretch(1)
            rtop.addWidget(st_lbl)
            clay.addLayout(rtop)

            dev_lbl = ElidedLabel(f"OpenSonar_{ROLE_LABELS[rk]}", chip)
            dev_lbl.setFont(ui_font(8, mono=True))
            dev_lbl.setStyleSheet(f"color: {TEXT_MUTED};")
            clay.addWidget(dev_lbl)

            cmb_tgt = ElidedComboBox(chip)
            cmb_tgt.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            cmb_tgt.setToolTip(f"Individual physical target for OpenSonar_{ROLE_LABELS[rk]}")
            cmb_tgt.setStyleSheet(
                f"QComboBox {{ background-color: {BG_ELEVATED}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                f"border-radius: 5px; padding: 3px 6px; font-size: 10px; }}"
            )
            cmb_tgt.currentIndexChanged.connect(lambda c_idx, r=rk, c=cmb_tgt: self._on_vchip_target(r, c, c_idx))
            clay.addWidget(cmb_tgt)

            chips_grid.addWidget(chip, 0, idx)
            self._vchips[rk] = (st_lbl, dev_lbl, cmb_tgt)

        play.addLayout(chips_grid)
        lay.addWidget(pw_card)
        lay.addStretch(1)

    def _build_queue_card(self, title: str, subtitle: str, accent: str, is_render: bool) -> dict[str, Any]:
        card = QFrame(self)
        card.setObjectName("Card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        ttl = QLabel(title, card)
        ttl.setFont(ui_font(10, bold=True))
        ttl.setStyleSheet(f"color: {accent}; letter-spacing: 0.5px;")
        sub = QLabel(subtitle, card)
        sub.setFont(ui_font(9))
        sub.setStyleSheet(f"color: {TEXT_MUTED};")
        sub.setWordWrap(True)
        lay.addWidget(ttl)
        lay.addWidget(sub)

        lst_prio = QListWidget(card)
        lst_prio.setFixedHeight(112)
        lst_prio.setTextElideMode(Qt.TextElideMode.ElideRight)
        lst_prio.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(lst_prio)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        b_up = QPushButton("↑ Up", card)
        b_dn = QPushButton("↓ Down", card)
        b_use = QPushButton("Set Active", card)
        b_use.setObjectName("BlueBtn")
        b_exc = QPushButton("Exclude", card)
        for b in (b_up, b_dn, b_use, b_exc):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            btns.addWidget(b)
        lay.addLayout(btns)

        excl_lbl = QLabel("EXCLUDED DEVICES (NEVER AUTO-SELECTED)", card)
        excl_lbl.setFont(ui_font(8, bold=True))
        excl_lbl.setStyleSheet(f"color: {TEXT_MUTED}; margin-top: 4px;")
        lay.addWidget(excl_lbl)

        lst_excl = QListWidget(card)
        lst_excl.setFixedHeight(74)
        lst_excl.setTextElideMode(Qt.TextElideMode.ElideRight)
        lst_excl.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(lst_excl)

        b_rest = QPushButton("Restore Selected to Priority List", card)
        b_rest.setCursor(Qt.CursorShape.PointingHandCursor)
        lay.addWidget(b_rest)

        b_up.clicked.connect(lambda: self._move_prio(is_render, -1))
        b_dn.clicked.connect(lambda: self._move_prio(is_render, 1))
        b_use.clicked.connect(lambda: self._activate_selected(is_render))
        b_exc.clicked.connect(lambda: self._exclude_selected(is_render))
        b_rest.clicked.connect(lambda: self._restore_selected(is_render))

        return {"card": card, "prio": lst_prio, "excl": lst_excl}

    def bind_state(
        self,
        devices: list[dict[str, Any]],
        sel_out: str,
        sel_cap: str,
        sel_stream: str,
        prio_render: list[str],
        prio_capture: list[str],
        excluded: list[str],
        fb_en: bool,
        fb_boot: bool,
        link_all: bool,
        virtual_status: dict[str, Any],
        eff_out: str = "",
        eff_cap: str = "",
    ) -> None:
        self._devices = list(devices)
        self._sel_out = sel_out
        self._sel_cap = sel_cap
        self._eff_out = eff_out or sel_out
        self._eff_cap = eff_cap or sel_cap
        self._sel_stream = sel_stream
        self._excluded = set(excluded)
        self._prio_render = list(prio_render)
        self._prio_capture = list(prio_capture)

        self._suppress = True
        try:
            self.sw_fb_en.setChecked(fb_en, emit=False)
            self.sw_fb_boot.setChecked(fb_boot, emit=False)
            self.sw_link_all.setChecked(link_all, emit=False)

            renders = [d for d in self._devices if d["data_flow"] == "render"]
            stream_opts = [(f"{d['name']} [{d['sample_rate']}Hz]", d["id"]) for d in renders]
            target_stream = sel_stream or self._eff_out
            cur_opts = [(self.cmb_stream.itemText(i), self.cmb_stream.itemData(i)) for i in range(self.cmb_stream.count())]
            cur_sel = self.cmb_stream.currentData() if self.cmb_stream.currentIndex() >= 0 else None
            if cur_opts != stream_opts or cur_sel != target_stream:
                self.cmb_stream.clear()
                sel_idx = 0
                for idx, (lbl, did) in enumerate(stream_opts):
                    self.cmb_stream.addItem(lbl, did)
                    if did == target_stream:
                        sel_idx = idx
                if stream_opts:
                    self.cmb_stream.setCurrentIndex(sel_idx)
        finally:
            self._suppress = False

        self._populate_lists()
        self.update_virtual_status(virtual_status)

    def _ordered_devices(self, flow: str, prio: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        pool = [d for d in self._devices if d["data_flow"] == flow and not d.get("is_virtual")]
        if not pool:
            pool = [d for d in self._devices if d["data_flow"] == flow]
        by_id = {d["id"]: d for d in pool}
        active_list: list[dict[str, Any]] = []
        seen: set[str] = set()
        for did in prio:
            if did in by_id and did not in self._excluded and did not in seen:
                active_list.append(by_id[did])
                seen.add(did)
        for d in pool:
            if d["id"] not in self._excluded and d["id"] not in seen:
                active_list.append(d)
                seen.add(d["id"])
        excluded_list = [d for d in pool if d["id"] in self._excluded]
        return active_list, excluded_list

    def _populate_lists(self) -> None:
        for is_render, panel, prio, active_id in (
            (True, self.render_panel, self._prio_render, self._eff_out),
            (False, self.capture_panel, self._prio_capture, self._eff_cap),
        ):
            flow = "render" if is_render else "capture"
            act, exc = self._ordered_devices(flow, prio)
            act_ids = {d["id"] for d in act}
            offline = [did for did in prio if did not in act_ids and did not in self._excluded]
            if is_render:
                self._prio_render = [d["id"] for d in act]
                self._offline_prio_render = offline
            else:
                self._prio_capture = [d["id"] for d in act]
                self._offline_prio_capture = offline

            lp: QListWidget = panel["prio"]
            le: QListWidget = panel["excl"]
            lp.clear()
            for idx, d in enumerate(act, start=1):
                mark = "  ● ACTIVE" if d["id"] == active_id else ("  [OS Default]" if d.get("is_default") else "")
                it = QListWidgetItem(f"[{idx}]  {d['name']} [{d['sample_rate']}Hz]{mark}")
                it.setData(Qt.ItemDataRole.UserRole, d["id"])
                lp.addItem(it)

            le.clear()
            for d in exc:
                it = QListWidgetItem(f"✕  {d['name']} [{d['sample_rate']}Hz]")
                it.setData(Qt.ItemDataRole.UserRole, d["id"])
                le.addItem(it)

    def _move_prio(self, is_render: bool, delta: int) -> None:
        panel = self.render_panel if is_render else self.capture_panel
        lst: QListWidget = panel["prio"]
        row = lst.currentRow()
        prio = self._prio_render if is_render else self._prio_capture
        if row < 0 or row >= len(prio):
            return
        new_row = row + delta
        if not (0 <= new_row < len(prio)):
            return
        prio[row], prio[new_row] = prio[new_row], prio[row]
        self._populate_lists()
        lst.setCurrentRow(new_row)
        self.fallbackChanged.emit()

    def _activate_selected(self, is_render: bool) -> None:
        panel = self.render_panel if is_render else self.capture_panel
        it = panel["prio"].currentItem()
        if it is None:
            return
        did = str(it.data(Qt.ItemDataRole.UserRole))
        self.deviceSelected.emit("render" if is_render else "capture", did)

    def _exclude_selected(self, is_render: bool) -> None:
        panel = self.render_panel if is_render else self.capture_panel
        it = panel["prio"].currentItem()
        if it is None:
            return
        did = str(it.data(Qt.ItemDataRole.UserRole))
        self._excluded.add(did)
        prio = self._prio_render if is_render else self._prio_capture
        if did in prio:
            prio.remove(did)
        self._populate_lists()
        self.fallbackChanged.emit()

    def _restore_selected(self, is_render: bool) -> None:
        panel = self.render_panel if is_render else self.capture_panel
        it = panel["excl"].currentItem()
        if it is None:
            return
        did = str(it.data(Qt.ItemDataRole.UserRole))
        self._excluded.discard(did)
        prio = self._prio_render if is_render else self._prio_capture
        if did not in prio:
            prio.append(did)
        self._populate_lists()
        self.fallbackChanged.emit()

    def _on_stream_combo(self, idx: int) -> None:
        if self._suppress or idx < 0:
            return
        did = str(self.cmb_stream.itemData(idx) or "")
        if did:
            self.deviceSelected.emit("stream", did)

    def _on_vchip_target(self, role: str, cmb: QComboBox, idx: int) -> None:
        if self._suppress or idx < 0:
            return
        did = str(cmb.itemData(idx) or "")
        self.channelTargetChanged.emit(role, did)

    def update_virtual_status(self, vs: dict[str, Any]) -> None:
        ready = int(vs.get("readyChannels", 0))
        total = int(vs.get("totalChannels", 5))
        active = bool(vs.get("bridgeActive")) or ready == total
        self.btn_bridge.setText("Refresh Virtual Sinks" if active else "Activate Virtual Sinks")
        self.lbl_pw_guidance.setText(vs.get("bridgeError") or vs.get("guidance") or "")
        chans = vs.get("channels", {})
        phys_renders = [d for d in self._devices if d["data_flow"] == "render" and not d.get("is_virtual") and not str(d.get("id", "")).startswith("lordos_voice_")]
        if not phys_renders:
            phys_renders = [d for d in self._devices if d["data_flow"] == "render" and not d.get("is_virtual")]
        phys_captures = [d for d in self._devices if d["data_flow"] == "capture" and not d.get("is_virtual")]

        prev_sup = self._suppress
        self._suppress = True
        try:
            for rk, (st_lbl, dev_lbl, cmb_tgt) in self._vchips.items():
                info = chans.get(rk, {})
                ok = bool(info.get("bridgeReady"))
                st_lbl.setText("● Ready" if ok else "○ Off")
                st_lbl.setStyleSheet(f"color: {OK if ok else WARN};")
                dev_lbl.setText(str(info.get("deviceId") or f"OpenSonar_{ROLE_LABELS[rk]}"))

                pool = phys_captures if rk == "chatCapture" else phys_renders
                eff_id = str(info.get("targetDevice") or info.get("customTarget") or "")
                pool_opts = [(d["name"], d["id"]) for d in pool]
                cur_opts = [(cmb_tgt.itemText(i), cmb_tgt.itemData(i)) for i in range(cmb_tgt.count())]
                cur_sel = cmb_tgt.currentData() if cmb_tgt.currentIndex() >= 0 else None
                if cur_opts != pool_opts or cur_sel != eff_id:
                    cmb_tgt.clear()
                    sel_idx = 0
                    for i, (dname, did) in enumerate(pool_opts):
                        cmb_tgt.addItem(dname, did)
                        if did == eff_id:
                            sel_idx = i
                    if pool_opts:
                        cmb_tgt.setCurrentIndex(sel_idx)
        finally:
            self._suppress = prev_sup

    def export_fallback_lists(self) -> tuple[list[str], list[str], list[str]]:
        pr = list(self._prio_render) + [d for d in self._offline_prio_render if d not in self._prio_render]
        pc = list(self._prio_capture) + [d for d in self._offline_prio_capture if d not in self._prio_capture]
        return pr, pc, sorted(self._excluded)
