"""SteelSeries GG Sonar-inspired 10-band log-frequency Parametric EQ Canvas & Band Inspector."""

from __future__ import annotations

import math
from typing import Any

from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..dsp import compute_eq_curve
from ..models import DEFAULT_EQ_FREQS, FilterType, VirtualAudioDevice, clamp, default_eq_dict
from .theme import (
    BG_ELEVATED,
    BG_INSET,
    BORDER_STRONG,
    BORDER_SUBTLE,
    ROLE_COLORS,
    SONAR_BLUE,
    TEXT_MUTED,
    TEXT_PRIMARY,
    TEXT_SECONDARY,
    best_text_on_gradient,
    color_alpha,
    qss_gradient,
    role_gradient_pair,
    ui_font,
)
from .widgets import ElidedComboBox, SonarHorizontalSlider, SonarToggleSwitch, _ctrl_or_alt_held

FILTER_TYPE_LABELS: list[tuple[str, str]] = [
    (FilterType.PEAKING_EQ.value, "Peaking EQ"),
    (FilterType.LOW_SHELVING.value, "Low Shelf"),
    (FilterType.HIGH_SHELVING.value, "High Shelf"),
    (FilterType.LOW_PASS.value, "Low Pass"),
    (FilterType.HIGH_PASS.value, "High Pass"),
    (FilterType.BAND_PASS_PEAK_Q.value, "Band Pass (Q)"),
    (FilterType.BAND_PASS_PEAK_0DB.value, "Band Pass (0 dB)"),
    (FilterType.NOTCH.value, "Notch"),
    (FilterType.ALL_PASS.value, "All Pass"),
    (FilterType.BYPASS.value, "Bypass"),
]
_LABEL_BY_TYPE = dict(FILTER_TYPE_LABELS)
_TYPE_BY_LABEL = {lbl: val for val, lbl in FILTER_TYPE_LABELS}


class _EQPlotCanvas(QWidget):
    bandSelected = pyqtSignal(int)
    nodeMoved = pyqtSignal(int, float, float)
    qScrolled = pyqtSignal(int, float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config: dict[str, Any] = {}
        self._role = VirtualAudioDevice.GAME.value
        self._selected_band = 1
        self._hover_band: int | None = None
        self._drag_band: int | None = None
        self.setMinimumHeight(265)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def set_state(self, role: str, cfg: dict[str, Any], selected_band: int) -> None:
        self._role = role
        self._config = cfg
        self._selected_band = selected_band
        self.update()

    def _plot_bounds(self) -> tuple[float, float, float, float]:
        w = max(280.0, float(self.width()))
        h = max(180.0, float(self.height()))
        return 46.0, 18.0, w - 22.0, h - 28.0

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

    def _nearest_band(self, x: float, y: float) -> tuple[int, float]:
        eq = self._config.get("parametricEQ", {})
        best_idx = self._selected_band
        best_d2 = float("inf")
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if not isinstance(flt, dict):
                continue
            nx = self._freq_to_x(float(flt.get("frequency", 1000.0)))
            ny = self._db_to_y(float(flt.get("gain", 0.0)))
            d2 = (nx - x) ** 2 + (ny - y) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_idx = idx
        return best_idx, best_d2

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self._config or event.button() != Qt.MouseButton.LeftButton:
            return
        idx, d2 = self._nearest_band(event.position().x(), event.position().y())
        if d2 <= 28.0 ** 2:
            self._drag_band = idx
            self.bandSelected.emit(idx)
            self.nodeMoved.emit(idx, round(self._x_to_freq(event.position().x()), 1), round(self._y_to_db(event.position().y()), 2))
        else:
            self._drag_band = None

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._config:
            return
        px, py = event.position().x(), event.position().y()
        if self._drag_band is not None:
            self.nodeMoved.emit(self._drag_band, round(self._x_to_freq(px), 1), round(self._y_to_db(py), 2))
            return
        idx, d2 = self._nearest_band(px, py)
        new_hover = idx if d2 <= 22.0 ** 2 else None
        if new_hover != self._hover_band:
            self._hover_band = new_hover
            self.setCursor(Qt.CursorShape.OpenHandCursor if new_hover else Qt.CursorShape.CrossCursor)
            self.update()

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._drag_band = None

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not _ctrl_or_alt_held(event.modifiers()) or not self._config:
            event.ignore()
            return
        event.accept()
        band = self._hover_band or self._selected_band
        delta = 0.1 if event.angleDelta().y() > 0 else -0.1
        self.qScrolled.emit(band, delta)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        x0, y0, x1, y1 = self._plot_bounds()

        # Plot surface gradient background
        p.setPen(QPen(QColor(BORDER_SUBTLE), 1.0))
        bg_grad = QLinearGradient(QPointF(0, 0), QPointF(0, h))
        bg_grad.setColorAt(0.0, QColor("#10131C"))
        bg_grad.setColorAt(1.0, QColor("#151927"))
        p.setBrush(bg_grad)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8.0, 8.0)

        # Log frequency grid
        p.setFont(ui_font(8, mono=True))
        for f in (20, 30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            gx = self._freq_to_x(f)
            p.setPen(QPen(QColor("#1E2433"), 1.0))
            p.drawLine(QPointF(gx, y0), QPointF(gx, y1))
            lbl = f"{f // 1000}k" if f >= 1000 else str(f)
            p.setPen(QColor(TEXT_MUTED))
            lx = clamp(gx - 18.0, 2.0, max(2.0, w - 38.0))
            p.drawText(QRectF(lx, y1 + 4, 36, 18), Qt.AlignmentFlag.AlignCenter, lbl)

        # dB horizontal grid
        for db in (-12, -6, 0, 6, 12):
            gy = self._db_to_y(db)
            is_zero = db == 0
            p.setPen(QPen(QColor("#363E4F" if is_zero else "#1E232E"), 1.6 if is_zero else 1.0))
            p.drawLine(QPointF(x0, gy), QPointF(x1, gy))
            p.setPen(QColor(TEXT_SECONDARY if is_zero else TEXT_MUTED))
            p.drawText(QRectF(2, gy - 8, x0 - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{db:+d}" if db else "0 dB")

        if not self._config:
            p.end()
            return

        accent = ROLE_COLORS.get(self._role, SONAR_BLUE)
        eq = self._config.get("parametricEQ", {})
        eq_on = bool(eq.get("enabled", True)) and bool(self._config.get("globalEnableState", True))
        line_hex = accent if eq_on else "#586277"

        is_cap = self._role == VirtualAudioDevice.CHAT_CAPTURE.value
        curve = compute_eq_curve(self._config, fs=48000.0, points=200, is_capture=is_cap)
        freqs = curve.get("freqs", [])
        dbs = curve.get("compositeDb", [])
        bands_db = curve.get("bandsDb", [])

        # Selected individual band bell tint
        sel_idx = self._selected_band - 1
        if 0 <= sel_idx < len(bands_db) and freqs:
            b_dbs = bands_db[sel_idx]
            b_path = QPainterPath()
            zero_y = self._db_to_y(0.0)
            first_x = self._freq_to_x(freqs[0])
            b_path.moveTo(first_x, zero_y)
            for f, db in zip(freqs, b_dbs):
                b_path.lineTo(self._freq_to_x(f), self._db_to_y(db))
            b_path.lineTo(self._freq_to_x(freqs[-1]), zero_y)
            b_path.closeSubpath()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color_alpha(line_hex, 35))
            p.drawPath(b_path)

        # Composite EQ curve with glowing gradient fill underneath
        if freqs and dbs:
            line_path = QPainterPath()
            area_path = QPainterPath()
            zero_y = self._db_to_y(0.0)
            pts = [QPointF(self._freq_to_x(f), self._db_to_y(db)) for f, db in zip(freqs, dbs)]
            if pts:
                line_path.moveTo(pts[0])
                area_path.moveTo(pts[0].x(), zero_y)
                area_path.lineTo(pts[0])
                for pt in pts[1:]:
                    line_path.lineTo(pt)
                    area_path.lineTo(pt)
                area_path.lineTo(pts[-1].x(), zero_y)
                area_path.closeSubpath()

                grad = QLinearGradient(QPointF(0, y0), QPointF(0, y1))
                grad.setColorAt(0.0, color_alpha(line_hex, 95))
                grad.setColorAt(0.5, color_alpha(line_hex, 32))
                grad.setColorAt(1.0, color_alpha(line_hex, 65))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(grad)
                p.drawPath(area_path)

                # Soft glow halo
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(color_alpha(line_hex, 55), 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPath(line_path)

                # Crisp main curve with role gradient
                if eq_on:
                    c1, c2 = role_gradient_pair(self._role, accent)
                    sgrad = QLinearGradient(QPointF(x0, 0), QPointF(x1, 0))
                    sgrad.setColorAt(0.0, QColor(c1))
                    sgrad.setColorAt(1.0, QColor(c2))
                    p.setPen(QPen(sgrad, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                else:
                    p.setPen(QPen(QColor(line_hex), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                p.drawPath(line_path)

        # Draw 10 filter handles
        p.setFont(ui_font(8, bold=True, mono=True))
        active_badge_info: tuple[float, float, int, dict[str, Any]] | None = None
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if not isinstance(flt, dict):
                continue
            nx = self._freq_to_x(float(flt.get("frequency", 1000.0)))
            ny = self._db_to_y(float(flt.get("gain", 0.0)))
            sel = idx == self._selected_band
            hov = idx == self._hover_band
            en = bool(flt.get("enabled", True))
            r = 10.5 if sel else (9.0 if hov else 7.5)

            if sel or hov:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color_alpha(line_hex, 70))
                p.drawEllipse(QPointF(nx, ny), r + 5.0, r + 5.0)

            p.setBrush(QColor(line_hex if sel else ("#1C2029" if en else "#13161C")))
            p.setPen(QPen(QColor("#FFFFFF" if sel else (line_hex if en else "#475569")), 2.0))
            p.drawEllipse(QPointF(nx, ny), r, r)

            p.setPen(QColor("#0B0E14" if sel else (TEXT_PRIMARY if en else TEXT_MUTED)))
            p.drawText(QRectF(nx - r, ny - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, str(idx))

            if sel or hov:
                active_badge_info = (nx, ny, idx, flt)

        # Floating HUD badge for selected/hovered band (dynamic width prevents clipping)
        if active_badge_info is not None:
            bx, by, bidx, bflt = active_badge_info
            freq = float(bflt.get("frequency", 1000.0))
            gain = float(bflt.get("gain", 0.0))
            qf = float(bflt.get("qFactor", 0.707))
            f_txt = f"{int(round(freq))}Hz" if freq < 1000 else f"{freq/1000:.2f}kHz"
            hud = f"B{bidx} · {f_txt} · {gain:+.1f}dB · Q {qf:.2f}"
            p.setFont(ui_font(8, bold=True, mono=True))
            bw = max(168.0, float(p.fontMetrics().horizontalAdvance(hud)) + 20.0)
            bh = 22.0
            rx = clamp(bx + 14.0, x0 + 4.0, max(x0 + 4.0, x1 - bw - 4.0))
            ry = clamp(by - 28.0, y0 + 2.0, max(y0 + 2.0, y1 - bh - 4.0))
            p.setPen(QPen(QColor(BORDER_STRONG), 1.0))
            p.setBrush(color_alpha("#181B22", 230))
            p.drawRoundedRect(QRectF(rx, ry, bw, bh), 5.0, 5.0)
            p.setPen(QColor(TEXT_PRIMARY))
            p.drawText(QRectF(rx, ry, bw, bh), Qt.AlignmentFlag.AlignCenter, hud)

        p.end()


class ParametricEQWidget(QFrame):
    """Full SteelSeries Sonar Parametric EQ card with plot, band pills, and fine inspector."""

    configChanged = pyqtSignal()

    def __init__(self, role: str = VirtualAudioDevice.GAME.value, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.role = role
        self._config: dict[str, Any] = {}
        self._selected_band = 1
        self._suppress = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        # Header
        head = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        lbl = QLabel("PARAMETRIC EQUALIZER  (10-BAND)", self)
        lbl.setFont(ui_font(11, bold=True))
        lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.6px;")
        hint = QLabel("Drag nodes to adjust Frequency & Gain  •  Hold Ctrl+Scroll on node to adjust Q-Factor", self)
        hint.setFont(ui_font(9))
        hint.setStyleSheet(f"color: {TEXT_MUTED};")
        hint.setWordWrap(True)
        tcol.addWidget(lbl)
        tcol.addWidget(hint)
        head.addLayout(tcol, stretch=1)

        self.sw_eq = SonarToggleSwitch("EQ Enabled", checked=True, accent=SONAR_BLUE, parent=self)
        self.sw_eq.toggled.connect(self._on_eq_toggle)
        head.addWidget(self.sw_eq)

        self.btn_flat = QPushButton("Reset Flat", self)
        self.btn_flat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_flat.clicked.connect(self.reset_flat)
        head.addWidget(self.btn_flat)
        lay.addLayout(head)

        # Interactive EQ Canvas
        self.plot = _EQPlotCanvas(self)
        self.plot.bandSelected.connect(self.select_band)
        self.plot.nodeMoved.connect(self._on_node_moved)
        self.plot.qScrolled.connect(self._on_q_scrolled)
        lay.addWidget(self.plot)

        # Band selector pills 1..10
        band_row = QHBoxLayout()
        band_row.setSpacing(5)
        self._band_btns: dict[int, QPushButton] = {}
        for idx in range(1, 11):
            b = QPushButton(f"B{idx}", self)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(26)
            b.clicked.connect(lambda _c=False, i=idx: self.select_band(i))
            band_row.addWidget(b, stretch=1)
            self._band_btns[idx] = b
        lay.addLayout(band_row)

        # Fine Band Inspector Strip
        insp = QFrame(self)
        insp.setObjectName("InsetCard")
        ilay = QHBoxLayout(insp)
        ilay.setContentsMargins(10, 8, 10, 8)
        ilay.setSpacing(12)

        self.sw_band = SonarToggleSwitch("Band Active", checked=True, accent=SONAR_BLUE, parent=insp)
        self.sw_band.toggled.connect(lambda _v: self._on_inspector_change())
        ilay.addWidget(self.sw_band)

        tbox = QVBoxLayout()
        tbox.setSpacing(2)
        tl = QLabel("Filter Type", insp)
        tl.setFont(ui_font(8))
        tl.setStyleSheet(f"color: {TEXT_MUTED};")
        self.cmb_type = ElidedComboBox(insp)
        self.cmb_type.addItems([lbl for _val, lbl in FILTER_TYPE_LABELS])
        self.cmb_type.setMinimumWidth(138)
        self.cmb_type.setMaximumWidth(176)
        self.cmb_type.currentTextChanged.connect(lambda _t: self._on_inspector_change())
        tbox.addWidget(tl)
        tbox.addWidget(self.cmb_type)
        ilay.addLayout(tbox)

        self.sl_freq = SonarHorizontalSlider("Frequency", 20.0, 20000.0, 1000.0, step=1.0, unit="Hz", accent=SONAR_BLUE, parent=insp)
        self.sl_freq.valueChanged.connect(lambda _v: self._on_inspector_change())
        ilay.addWidget(self.sl_freq, stretch=1)

        self.sl_gain = SonarHorizontalSlider("Gain", -12.0, 12.0, 0.0, step=0.1, unit="dB", accent=SONAR_BLUE, default_val=0.0, parent=insp)
        self.sl_gain.valueChanged.connect(lambda _v: self._on_inspector_change())
        ilay.addWidget(self.sl_gain, stretch=1)

        self.sl_q = SonarHorizontalSlider("Q-Factor", 0.1, 10.0, 0.71, step=0.05, unit="", accent=SONAR_BLUE, default_val=0.71, parent=insp)
        self.sl_q.valueChanged.connect(lambda _v: self._on_inspector_change())
        ilay.addWidget(self.sl_q, stretch=1)

        lay.addWidget(insp)

    def bind_config(self, role: str, cfg_data: dict[str, Any]) -> None:
        self.role = role
        self._config = cfg_data
        self.plot._drag_band = None
        eq = cfg_data.setdefault("parametricEQ", default_eq_dict())
        accent = ROLE_COLORS.get(role, SONAR_BLUE)
        self.sw_eq.setAccent(accent)
        self.sw_eq.setChecked(bool(eq.get("enabled", True)), emit=False)
        self.sw_band.setAccent(accent)
        self.sl_freq.setAccent(accent)
        self.sl_gain.setAccent(accent)
        self.sl_q.setAccent(accent)
        self.select_band(self._selected_band)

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

    def select_band(self, band_idx: int) -> None:
        self._selected_band = max(1, min(10, int(band_idx)))
        accent = ROLE_COLORS.get(self.role, SONAR_BLUE)
        c1, c2 = role_gradient_pair(self.role, accent)
        fg_sel = best_text_on_gradient(c1, c2)
        eq = self._config.get("parametricEQ", {})
        for idx, btn in self._band_btns.items():
            flt = eq.get(f"filter{idx}", {})
            modified = abs(float(flt.get("gain", 0.0))) > 0.05 or flt.get("type") != FilterType.PEAKING_EQ.value
            lbl = f"● B{idx}" if modified else f"B{idx}"
            btn.setText(lbl)
            if idx == self._selected_band:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {qss_gradient(c1, c2)}; color: {fg_sel}; border: none; "
                    f"border-radius: 5px; font-size: 11px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {BG_INSET}; color: {TEXT_PRIMARY if modified else TEXT_SECONDARY}; "
                    f"border: 1px solid {BORDER_SUBTLE}; border-radius: 5px; font-size: 11px; font-weight: 600; }}"
                    f"QPushButton:hover {{ border-color: {accent}; background-color: {BG_ELEVATED}; }}"
                )

        if self._config:
            flt = self._current_filter()
            self._suppress = True
            try:
                self.sw_band.setChecked(bool(flt.get("enabled", True)), emit=False)
                ftype = str(flt.get("type", FilterType.PEAKING_EQ.value))
                self.cmb_type.setCurrentText(_LABEL_BY_TYPE.get(ftype, "Peaking EQ"))
                self.sl_freq.setValue(float(flt.get("frequency", 1000.0)), notify=False)
                self.sl_gain.setValue(float(flt.get("gain", 0.0)), notify=False)
                self.sl_q.setValue(float(flt.get("qFactor", 0.707)), notify=False)
            finally:
                self._suppress = False
        self.redraw()

    def _on_eq_toggle(self, enabled: bool) -> None:
        if not self._config:
            return
        self._config.setdefault("parametricEQ", {})["enabled"] = bool(enabled)
        self.redraw()
        self.configChanged.emit()

    def _on_inspector_change(self) -> None:
        if self._suppress or not self._config:
            return
        flt = self._current_filter()
        flt["enabled"] = bool(self.sw_band.isChecked())
        flt["type"] = _TYPE_BY_LABEL.get(self.cmb_type.currentText(), FilterType.PEAKING_EQ.value)
        flt["frequency"] = clamp(self.sl_freq.value(), 20.0, 20000.0)
        flt["gain"] = clamp(self.sl_gain.value(), -12.0, 12.0)
        flt["qFactor"] = clamp(self.sl_q.value(), 0.1, 10.0)
        self.select_band(self._selected_band)
        self.configChanged.emit()

    def _on_node_moved(self, band_idx: int, freq: float, gain: float) -> None:
        if not self._config:
            return
        self._selected_band = band_idx
        flt = self._current_filter()
        flt["frequency"] = clamp(freq, 20.0, 20000.0)
        flt["gain"] = clamp(gain, -12.0, 12.0)
        if abs(flt["gain"]) > 0.05 and not flt.get("enabled", True):
            flt["enabled"] = True
        self.select_band(band_idx)
        self.configChanged.emit()

    def _on_q_scrolled(self, band_idx: int, delta: float) -> None:
        if not self._config:
            return
        self._selected_band = band_idx
        flt = self._current_filter()
        flt["qFactor"] = round(clamp(float(flt.get("qFactor", 0.707)) + delta, 0.1, 10.0), 2)
        self.select_band(band_idx)
        self.configChanged.emit()

    def reset_flat(self) -> None:
        if not self._config:
            return
        eq = self._config.setdefault("parametricEQ", default_eq_dict())
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if isinstance(flt, dict):
                flt["gain"] = 0.0
        self.select_band(self._selected_band)
        self.configChanged.emit()

    def redraw(self) -> None:
        self.plot.set_state(self.role, self._config, self._selected_band)
