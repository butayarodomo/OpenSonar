"""SteelSeries GG Sonar-inspired 7.1 Spatial Audio Radar & Immersion/Distance panel."""

from __future__ import annotations

import math
from typing import Any

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen, QRadialGradient
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..models import DEFAULT_SURROUND_CHANNELS, FormFactor, clamp
from .theme import (
    BG_CARD,
    BORDER_STRONG,
    BORDER_SUBTLE,
    ROLE_COLORS,
    SONAR_BLUE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    color_alpha,
    role_gradient_pair,
    ui_font,
)
from .widgets import SegmentedBar, SonarHorizontalSlider, SonarToggleSwitch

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

_POLYGON_ORDER = ("frontLeft", "center", "frontRight", "sideRight", "rearRight", "rearLeft", "sideLeft")


class _SpatialRadarCanvas(QWidget):
    speakerDragged = pyqtSignal(str, float, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config: dict[str, Any] = {}
        self._accent = ROLE_COLORS["game"]
        self._drag_speaker: str | None = None
        self.setFixedSize(230, 218)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_state(self, cfg: dict[str, Any], accent: str) -> None:
        self._config = cfg
        self._accent = accent
        self.update()

    def _center(self) -> tuple[float, float]:
        return self.width() / 2.0, self.height() / 2.0

    def _speaker_xy(self, key: str, info: dict[str, Any]) -> tuple[float, float]:
        cx, cy = self._center()
        deg = float(info.get("position", 0.0))
        gain = clamp(float(info.get("gain", 0.0)), -12.0, 12.0)
        if key == "subWoofer":
            # Place LFE below listener head by default to avoid overlapping C or YOU
            sub_deg = 180.0 if abs(deg) < 1e-3 else deg
            rad = math.radians(sub_deg)
            dist = clamp(42.0 + gain * 0.9, 32.0, 56.0)
            return cx + dist * math.sin(rad), cy - dist * math.cos(rad)
        rad = math.radians(deg)
        dist = clamp(72.0 + gain * 1.45, 58.0, 90.0)
        return cx + dist * math.sin(rad), cy - dist * math.cos(rad)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._config or event.button() != Qt.MouseButton.LeftButton:
            return
        chans = self._config.get("virtualSurroundChannels", DEFAULT_SURROUND_CHANNELS)
        best_k = None
        best_d2 = float("inf")
        px_ev, py_ev = event.position().x(), event.position().y()
        for skey, _lbl in SURROUND_KEYS:
            px, py = self._speaker_xy(skey, chans.get(skey, DEFAULT_SURROUND_CHANNELS[skey]))
            d2 = (px - px_ev) ** 2 + (py - py_ev) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_k = skey
        if best_k and best_d2 <= 24.0 ** 2:
            self._drag_speaker = best_k

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._drag_speaker or not self._config:
            return
        cx, cy = self._center()
        dx = event.position().x() - cx
        dy = cy - event.position().y()
        deg = math.degrees(math.atan2(dx, dy))
        dist = math.hypot(dx, dy)
        if self._drag_speaker == "subWoofer":
            gain = clamp((dist - 42.0) / 0.9, -12.0, 12.0)
        else:
            gain = clamp((dist - 72.0) / 1.45, -12.0, 12.0)
        self.speakerDragged.emit(self._drag_speaker, round(deg, 1), round(gain, 2))

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._drag_speaker = None

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        cx, cy = self._center()
        on = bool(self._config.get("virtualSurroundState", False)) if self._config else False
        col = self._accent if on else TEXT_MUTED

        # Gradient card background
        p.setPen(QPen(QColor(BORDER_SUBTLE), 1.0))
        bgrad = QLinearGradient(QPointF(0, 0), QPointF(0, h))
        bgrad.setColorAt(0.0, QColor("#10131D"))
        bgrad.setColorAt(1.0, QColor("#151A28"))
        p.setBrush(bgrad)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8.0, 8.0)

        # Dual-stop radial soundstage glow
        c1, c2 = role_gradient_pair("", self._accent)
        if on:
            rad_grad = QRadialGradient(QPointF(cx, cy), 104.0)
            rad_grad.setColorAt(0.0, color_alpha(c1, 56))
            rad_grad.setColorAt(0.55, color_alpha(c2, 24))
            rad_grad.setColorAt(1.0, color_alpha(c2, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(rad_grad)
            p.drawEllipse(QPointF(cx, cy), 104.0, 104.0)

        # Concentric radar rings & crosshairs
        dash_pen = QPen(QColor("#252C3D"), 1.0, Qt.PenStyle.DashLine)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for radius in (32.0, 60.0, 88.0):
            p.setPen(dash_pen)
            p.drawEllipse(QPointF(cx, cy), radius, radius)

        p.setPen(QPen(QColor("#1E2430"), 1.0))
        p.drawLine(QPointF(cx, 14.0), QPointF(cx, h - 14.0))
        p.drawLine(QPointF(18.0, cy), QPointF(w - 18.0, cy))

        chans = (self._config or {}).get("virtualSurroundChannels", DEFAULT_SURROUND_CHANNELS)

        # Acoustic soundstage polygon connecting perimeter speakers
        poly = QPainterPath()
        for i, skey in enumerate(_POLYGON_ORDER):
            px, py = self._speaker_xy(skey, chans.get(skey, DEFAULT_SURROUND_CHANNELS[skey]))
            if i == 0:
                poly.moveTo(px, py)
            else:
                poly.lineTo(px, py)
        poly.closeSubpath()
        p.setPen(QPen(color_alpha(col, 130 if on else 55), 1.4))
        p.setBrush(color_alpha(col, 34 if on else 10))
        p.drawPath(poly)

        # Listener head icon at center
        p.setPen(QPen(QColor(col), 2.0))
        p.setBrush(QColor(BG_CARD))
        p.drawEllipse(QPointF(cx, cy), 15.0, 15.0)
        p.setPen(QColor(TEXT_PRIMARY))
        p.setFont(ui_font(7, bold=True))
        p.drawText(QRectF(cx - 15, cy - 8, 30, 16), Qt.AlignmentFlag.AlignCenter, "YOU")

        # 8 speaker nodes
        p.setFont(ui_font(8, bold=True, mono=True))
        for skey, slabel in SURROUND_KEYS:
            info = chans.get(skey, DEFAULT_SURROUND_CHANNELS[skey])
            px, py = self._speaker_xy(skey, info)
            p.setPen(QPen(color_alpha(col, 90), 1.0))
            p.drawLine(QPointF(cx, cy), QPointF(px, py))

            pill = QRectF(px - 14.0, py - 9.0, 28.0, 18.0)
            p.setPen(QPen(QColor(col), 1.6))
            p.setBrush(QColor("#1A1E27"))
            p.drawRoundedRect(pill, 5.5, 5.5)
            p.setPen(QColor(TEXT_PRIMARY if on else TEXT_SECONDARY))
            p.drawText(pill, Qt.AlignmentFlag.AlignCenter, slabel)
        p.end()


class SpatialAudioWidget(QFrame):
    """7.1 Virtual Surround panel modeled after SteelSeries Sonar Spatial Audio."""

    configChanged = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._config: dict[str, Any] = {}
        self._accent = ROLE_COLORS["game"]
        self._suppress = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        lbl = QLabel("SPATIAL AUDIO  (7.1)", self)
        lbl.setFont(ui_font(11, bold=True))
        lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        sub = QLabel("Drag speakers or balance Performance vs Immersion", self)
        sub.setFont(ui_font(9))
        sub.setStyleSheet(f"color: {TEXT_MUTED};")
        sub.setWordWrap(True)
        tcol.addWidget(lbl)
        tcol.addWidget(sub)
        head.addLayout(tcol, stretch=1)

        self.seg_ff = SegmentedBar(
            [(FormFactor.HEADPHONES.value, "Headphones"), (FormFactor.SPEAKERS.value, "Speakers")],
            selected=FormFactor.HEADPHONES.value,
            accent=SONAR_BLUE,
            parent=self,
        )
        self.seg_ff.changed.connect(self._on_ff_change)
        head.addWidget(self.seg_ff)

        self.sw_spatial = SonarToggleSwitch("On", checked=False, accent=SONAR_BLUE, parent=self)
        self.sw_spatial.toggled.connect(self._on_toggle)
        head.addWidget(self.sw_spatial)
        lay.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(14)

        self.radar = _SpatialRadarCanvas(self)
        self.radar.speakerDragged.connect(self._on_radar_drag)
        body.addWidget(self.radar, alignment=Qt.AlignmentFlag.AlignTop)

        right = QVBoxLayout()
        right.setSpacing(8)

        # Performance <-> Immersion / Room Distance slider (maps directly to reverbGainDB)
        perf_row = QHBoxLayout()
        perf_row.setSpacing(6)
        lbl_p = QLabel("PERFORMANCE (Tight)", self)
        lbl_p.setFont(ui_font(8, bold=True))
        lbl_p.setStyleSheet(f"color: {TEXT_SECONDARY};")
        lbl_i = QLabel("IMMERSION (Wide)", self)
        lbl_i.setFont(ui_font(8, bold=True))
        lbl_i.setStyleSheet(f"color: {TEXT_SECONDARY};")
        perf_row.addWidget(lbl_p)
        perf_row.addStretch(1)
        perf_row.addWidget(lbl_i)
        right.addLayout(perf_row)

        self.sl_reverb = SonarHorizontalSlider(
            "Distance / Room Reverb", -24.0, 0.0, -6.0, step=0.5, unit="dB", accent=SONAR_BLUE, default_val=-6.0, parent=self
        )
        self.sl_reverb.valueChanged.connect(self._on_reverb)
        right.addWidget(self.sl_reverb)

        # 8 Speaker Gain Sliders (2 columns x 4 rows)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        self.speaker_sliders: dict[str, SonarHorizontalSlider] = {}
        for idx, (skey, slabel) in enumerate(SURROUND_KEYS):
            sl = SonarHorizontalSlider(
                slabel, -12.0, 12.0, 0.0, step=0.5, unit="dB", accent=self._accent, default_val=0.0, parent=self
            )
            sl.valueChanged.connect(lambda v, k=skey: self._on_speaker_gain(k, v))
            grid.addWidget(sl, idx // 2, idx % 2)
            self.speaker_sliders[skey] = sl
        right.addLayout(grid)
        right.addStretch(1)

        body.addLayout(right, stretch=1)
        lay.addLayout(body)

    def bind_config(self, cfg_data: dict[str, Any], accent: str | None = None) -> None:
        self._config = cfg_data
        if accent:
            self._accent = accent
        self._suppress = True
        try:
            self.sw_spatial.setAccent(self._accent)
            self.sw_spatial.setChecked(bool(cfg_data.get("virtualSurroundState", False)), emit=False)
            self.seg_ff.setValue(str(cfg_data.get("formFactor", FormFactor.HEADPHONES.value)), accent=self._accent)
            self.sl_reverb.setAccent(self._accent)
            self.sl_reverb.setValue(float(cfg_data.get("reverbGainDB", -6.0)), notify=False)
            chans = cfg_data.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
            for skey, _ in SURROUND_KEYS:
                self.speaker_sliders[skey].setAccent(self._accent)
                self.speaker_sliders[skey].setValue(float(chans.get(skey, {}).get("gain", 0.0)), notify=False)
        finally:
            self._suppress = False
        self.radar.set_state(self._config, self._accent)

    def _on_toggle(self, en: bool) -> None:
        if not self._config or self._suppress:
            return
        self._config["virtualSurroundState"] = bool(en)
        self.radar.set_state(self._config, self._accent)
        self.configChanged.emit()

    def _on_ff_change(self, ff: str) -> None:
        if not self._config or self._suppress:
            return
        self._config["formFactor"] = ff
        self.configChanged.emit()

    def _on_reverb(self, val: float) -> None:
        if not self._config or self._suppress:
            return
        self._config["reverbGainDB"] = round(float(val), 2)
        self.configChanged.emit()

    def _on_speaker_gain(self, key: str, val: float) -> None:
        if not self._config or self._suppress:
            return
        chans = self._config.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
        chans.setdefault(key, {"position": DEFAULT_SURROUND_CHANNELS[key]["position"], "gain": 0.0})["gain"] = round(float(val), 2)
        self.radar.set_state(self._config, self._accent)
        self.configChanged.emit()

    def _on_radar_drag(self, key: str, deg: float, gain: float) -> None:
        if not self._config:
            return
        chans = self._config.setdefault("virtualSurroundChannels", {k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()})
        chans.setdefault(key, {})["position"] = deg
        chans[key]["gain"] = gain
        self._suppress = True
        try:
            self.speaker_sliders[key].setValue(gain, notify=False)
        finally:
            self._suppress = False
        self.radar.set_state(self._config, self._accent)
        self.configChanged.emit()
