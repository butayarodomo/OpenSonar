"""Custom SteelSeries GG Sonar pro-audio PyQt6 widgets: switches, arc knobs, faders, ChatMix, app routing."""

from __future__ import annotations

import math
from typing import Any, Callable

from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFontMetrics,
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
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

from ..dsp import chatmix_gains
from ..models import clamp, fader_dot_rgb
from .theme import (
    BG_CARD,
    BG_ELEVATED,
    BG_HOVER,
    BG_INSET,
    BORDER_STRONG,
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
    best_text_on_gradient,
    color_alpha,
    draw_vector_icon,
    make_icon,
    qss_gradient,
    role_gradient_pair,
    ui_font,
)


class ElidedLabel(QLabel):
    """Single-line label that dynamically elides overflow text with '...' and preserves tooltip."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        self._full_text = str(text)
        self._custom_tip = ""
        super().__init__(text, parent)
        self.setMinimumWidth(0)

    def fullText(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:
        sh = super().sizeHint()
        fm = self.fontMetrics()
        m = self.contentsMargins()
        full_w = fm.horizontalAdvance(self._full_text) + m.left() + m.right() + 2
        return QSize(max(sh.width(), full_w), sh.height())

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        return QSize(0, sh.height())

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self._apply_elide()

    def setToolTip(self, tip: str) -> None:
        self._custom_tip = str(tip)
        super().setToolTip(tip)

    def _apply_elide(self) -> None:
        avail = self.contentsRect().width()
        if avail <= 4:
            super().setText(self._full_text)
            return
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)
        if not self._custom_tip:
            super().setToolTip(self._full_text if elided != self._full_text else "")

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._apply_elide()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._apply_elide()


class ElidedButton(QPushButton):
    """PushButton that dynamically elides long text inside its available width without clipping."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        self._full_text = str(text)
        self._custom_tip = ""
        super().__init__(text, parent)
        self.setMinimumWidth(0)

    def fullText(self) -> str:
        return self._full_text

    def sizeHint(self) -> QSize:
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = self._full_text
        sz = self.fontMetrics().size(Qt.TextFlag.TextShowMnemonic, self._full_text)
        sz.setWidth(sz.width() + 12)
        if not opt.icon.isNull():
            sz.setWidth(sz.width() + opt.iconSize.width() + 6)
        return self.style().sizeFromContents(QStyle.ContentsType.CT_PushButton, opt, sz, self)

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        return QSize(min(28, sh.width()), sh.height())

    def setText(self, text: str) -> None:
        self._full_text = str(text)
        self._apply_elide()

    def setToolTip(self, tip: str) -> None:
        self._custom_tip = str(tip)
        super().setToolTip(tip)

    def _apply_elide(self) -> None:
        if self.width() <= 8:
            super().setText(self._full_text)
            return
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        cr = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, opt, self)
        avail = cr.width() - 1
        if not self.icon().isNull():
            avail -= self.iconSize().width() + 4
        if avail <= 6:
            return
        elided = self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, avail)
        super().setText(elided)
        if not self._custom_tip:
            super().setToolTip(self._full_text if elided != self._full_text else "")

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._apply_elide()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._apply_elide()


class ElidedComboBox(QComboBox):
    """ComboBox that paints elided active text cleanly while preserving full itemText() values."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setMinimumWidth(0)
        self.view().setTextElideMode(Qt.TextElideMode.ElideRight)
        self.view().setMinimumWidth(210)
        self.currentIndexChanged.connect(self._sync_tip)

    def _sync_tip(self, _idx: int) -> None:
        txt = self.currentText()
        if txt:
            self.setToolTip(txt)

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        return QSize(min(48, sh.width()), sh.height())

    def paintEvent(self, _e) -> None:
        p = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        edit_rect = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, opt, QStyle.SubControl.SC_ComboBoxEditField, self)
        avail = max(8, edit_rect.width() - 4)
        opt.currentText = self.fontMetrics().elidedText(opt.currentText, Qt.TextElideMode.ElideRight, avail)
        p.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, opt)


def _ctrl_or_alt_held(modifiers: Qt.KeyboardModifier) -> bool:
    return bool(modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier))


def _dot_gradient_color(t: float) -> QColor:
    """Build QColor from shared unified fader dot gradient."""
    return QColor(*fader_dot_rgb(t))


class SonarToggleSwitch(QWidget):
    """Crisp pill toggle switch matching SteelSeries GG Sonar switches."""

    toggled = pyqtSignal(bool)

    def __init__(
        self,
        label: str = "",
        checked: bool = False,
        accent: str = SONAR_BLUE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self._accent = accent
        self._label = label
        self._hovered = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._update_size()

    def _update_size(self) -> None:
        w = 40
        if self._label:
            fm = QFontMetrics(ui_font(10, bold=False))
            w = 46 + fm.horizontalAdvance(self._label) + 8
        self.setFixedSize(w, 24)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, val: bool, emit: bool = False) -> None:
        b = bool(val)
        if b == self._checked:
            return
        self._checked = b
        self.update()
        if emit:
            self.toggled.emit(self._checked)

    def setAccent(self, accent: str) -> None:
        self._accent = accent
        self.update()

    def enterEvent(self, _e) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track_rect = QRectF(1, 3, 38, 18)
        p.setPen(Qt.PenStyle.NoPen)
        if self._checked:
            c1, c2 = role_gradient_pair("", self._accent)
            tgrad = QLinearGradient(track_rect.topLeft(), track_rect.topRight())
            tgrad.setColorAt(0.0, QColor(c1))
            tgrad.setColorAt(1.0, QColor(c2))
            p.setBrush(tgrad)
        else:
            p.setBrush(QColor("#383F4D" if not self._hovered else "#464F60"))
        p.drawRoundedRect(track_rect, 9.0, 9.0)

        kx = 22.0 if self._checked else 4.0
        p.setBrush(QColor(0, 0, 0, 75))
        p.drawEllipse(QRectF(kx, 5.8, 14.0, 14.0))
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(QRectF(kx, 5.0, 14.0, 14.0))

        if self._label:
            p.setPen(QColor(TEXT_PRIMARY if self._checked else TEXT_SECONDARY))
            p.setFont(ui_font(10, bold=False))
            p.drawText(QRectF(46, 0, self.width() - 46, self.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        p.end()


class SegmentedBar(QFrame):
    """Segmented pill button group (Classic/Streamer, Headphones/Speakers, Soft/Balanced/Extreme)."""

    changed = pyqtSignal(str)

    def __init__(
        self,
        options: list[tuple[str, str]],
        selected: str | None = None,
        accent: str = SS_ORANGE,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._accent = accent
        self._selected = selected or options[0][0]
        self._buttons: dict[str, QPushButton] = {}
        self.setStyleSheet(
            f"QFrame {{ background-color: {BG_INSET}; border: 1px solid {BORDER_SUBTLE}; border-radius: 7px; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(3)
        for key, label in options:
            btn = QPushButton(label, self)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self._on_click(k))
            lay.addWidget(btn)
            self._buttons[key] = btn
        self._sync_styles()

    def _on_click(self, key: str) -> None:
        if key != self._selected:
            self._selected = key
            self._sync_styles()
            self.changed.emit(key)

    def value(self) -> str:
        return self._selected

    def setValue(self, key: str, accent: str | None = None) -> None:
        if accent:
            self._accent = accent
        if key in self._buttons:
            self._selected = key
        self._sync_styles()

    def _sync_styles(self) -> None:
        c1, c2 = role_gradient_pair("", self._accent)
        grad_bg = qss_gradient(c1, c2, horizontal=True)
        for key, btn in self._buttons.items():
            active = key == self._selected
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {grad_bg}; color: #FFFFFF; border: none; "
                    f"border-radius: 5px; padding: 4px 7px; font-size: 10px; font-weight: 700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: transparent; color: {TEXT_SECONDARY}; border: none; "
                    f"border-radius: 5px; padding: 4px 7px; font-size: 10px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {TEXT_PRIMARY}; background-color: {BG_ELEVATED}; }}"
                )


class _SliderTrack(QWidget):
    valueChanged = pyqtSignal(float)

    def __init__(
        self,
        min_val: float,
        max_val: float,
        value: float,
        step: float,
        default_val: float | None,
        accent: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.min_val = float(min_val)
        self.max_val = float(max_val)
        self.step = float(step)
        self.default_val = default_val
        self.accent = accent
        self._value = clamp(value, self.min_val, self.max_val)
        self._dragging = False
        self._hovered = False
        self._playing = False
        self._anim_phase = 0.0
        self._level = 0.0
        self.setFixedHeight(20)
        self.setMinimumWidth(52)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_playing(self, playing: bool, phase: float | None = None, level: float | None = None) -> None:
        lvl = clamp(float(level), 0.0, 1.0) if level is not None else self._level
        changed = (bool(playing) != self._playing) or (playing and phase is not None) or (abs(lvl - self._level) > 0.005)
        self._playing = bool(playing)
        if phase is not None:
            self._anim_phase = float(phase)
        if level is not None:
            self._level = lvl
        elif not playing:
            self._level = 0.0
        if changed:
            self.update()

    def is_dragging(self) -> bool:
        return self._dragging

    def set_value(self, v: float) -> None:
        nv = clamp(v, self.min_val, self.max_val)
        if self.step > 0:
            nv = round(nv / self.step) * self.step
            nv = clamp(nv, self.min_val, self.max_val)
        self._value = nv
        self.update()

    def _apply_x(self, x: float) -> None:
        pad = 9.0
        span_px = max(1.0, self.width() - 2 * pad)
        ratio = clamp((x - pad) / span_px, 0.0, 1.0)
        nv = self.min_val + ratio * (self.max_val - self.min_val)
        if self.step > 0:
            nv = round(nv / self.step) * self.step
            nv = clamp(nv, self.min_val, self.max_val)
        self._value = nv
        self.update()
        self.valueChanged.emit(self._value)

    def enterEvent(self, _e) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._apply_x(event.position().x())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._apply_x(event.position().x())

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._dragging = False

    def mouseDoubleClickEvent(self, _e: QMouseEvent) -> None:
        if self.default_val is not None:
            self.set_value(self.default_val)
            self.valueChanged.emit(self._value)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not _ctrl_or_alt_held(event.modifiers()):
            event.ignore()
            return
        event.accept()
        delta_steps = 1 if event.angleDelta().y() > 0 else -1
        step = self.step if self.step > 0 else (self.max_val - self.min_val) / 40.0
        self.set_value(self._value + delta_steps * step)
        self.valueChanged.emit(self._value)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = 9.0
        mid_y = self.height() / 2.0
        w = float(self.width())
        span = max(1e-9, self.max_val - self.min_val)
        ratio = clamp((self._value - self.min_val) / span, 0.0, 1.0)
        kx = pad + ratio * max(1.0, w - 2 * pad)

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#2C323E"))
        p.drawRoundedRect(QRectF(pad, mid_y - 2.5, max(1.0, w - 2 * pad), 5.0), 2.5, 2.5)

        c1, c2 = role_gradient_pair("", self.accent)
        if self.min_val < 0 < self.max_val:
            zero_ratio = (0.0 - self.min_val) / span
            zx = pad + zero_ratio * max(1.0, w - 2 * pad)
            p.setBrush(QColor(BORDER_STRONG))
            p.drawRect(QRectF(zx - 0.8, mid_y - 5.0, 1.6, 10.0))
            x_lo, x_hi = min(zx, kx), max(zx, kx)
            tgrad = QLinearGradient(QPointF(x_lo, mid_y), QPointF(max(x_lo + 2.0, x_hi), mid_y))
            tgrad.setColorAt(0.0, QColor(c1))
            tgrad.setColorAt(1.0, QColor(c2))
            p.setBrush(tgrad)
            p.drawRoundedRect(QRectF(x_lo, mid_y - 2.5, max(2.0, x_hi - x_lo), 5.0), 2.5, 2.5)
        else:
            fill_w = max(2.0, kx - pad)
            tgrad = QLinearGradient(QPointF(pad, mid_y), QPointF(pad + fill_w, mid_y))
            tgrad.setColorAt(0.0, QColor(c1))
            tgrad.setColorAt(1.0, QColor(c2))
            p.setBrush(tgrad)
            p.drawRoundedRect(QRectF(pad, mid_y - 2.5, fill_w, 5.0), 2.5, 2.5)
            if self._playing and ratio > 0.02 and fill_w > 12.0:
                lvl_factor = self._level if self._level > 0.0 else 0.65
                pulse_x = pad + ((self._anim_phase * 1.15) % 1.0) * fill_w
                shimmer = QLinearGradient(QPointF(pulse_x - 16.0, mid_y), QPointF(pulse_x + 16.0, mid_y))
                alpha = int(round(75 + 155 * lvl_factor))
                shimmer.setColorAt(0.0, color_alpha("#FFFFFF", 0))
                shimmer.setColorAt(0.5, color_alpha("#FFFFFF", alpha))
                shimmer.setColorAt(1.0, color_alpha("#FFFFFF", 0))
                p.setBrush(shimmer)
                p.drawRoundedRect(QRectF(pad, mid_y - 2.5, fill_w, 5.0), 2.5, 2.5)

        if self._playing and ratio > 0.02:
            lvl_factor = self._level if self._level > 0.0 else 0.65
            glow_r = 7.2 + 5.2 * lvl_factor
            p.setBrush(color_alpha(self.accent, int(round(35 + 75 * lvl_factor))))
            p.drawEllipse(QPointF(kx, mid_y), glow_r, glow_r)
        if self._hovered or self._dragging:
            p.setBrush(color_alpha(self.accent, 85))
            p.drawEllipse(QPointF(kx, mid_y), 10.5, 10.5)
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(QColor(self.accent), 2.0))
        p.drawEllipse(QPointF(kx, mid_y), 6.0, 6.0)
        p.end()


class SonarHorizontalSlider(QWidget):
    """Label + numeric badge + anti-aliased horizontal slider."""

    valueChanged = pyqtSignal(float)

    def __init__(
        self,
        label: str,
        min_val: float,
        max_val: float,
        value: float = 0.0,
        step: float = 0.1,
        unit: str = "",
        accent: str = SONAR_BLUE,
        default_val: float | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.unit = unit
        self.step = float(step)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        self.lbl_name = QLabel(label, self)
        self.lbl_name.setFont(ui_font(9, bold=False))
        self.lbl_name.setStyleSheet(f"color: {TEXT_SECONDARY};")
        self.lbl_val = QLabel("", self)
        self.lbl_val.setFont(ui_font(9, bold=True, mono=True))
        self.lbl_val.setStyleSheet(f"color: {TEXT_PRIMARY};")
        top.addWidget(self.lbl_name)
        top.addStretch(1)
        top.addWidget(self.lbl_val)
        lay.addLayout(top)

        self.track = _SliderTrack(min_val, max_val, value, step, default_val, accent, self)
        self.track.valueChanged.connect(self._on_track_change)
        lay.addWidget(self.track)
        self._refresh_text(self.track._value)

    def _format_val(self, v: float) -> str:
        if self.unit == "%":
            return f"{int(round(v * 100))}%"
        if self.unit == "Hz":
            return f"{int(round(v))} Hz" if v < 1000 else f"{v / 1000.0:.2f} kHz"
        if self.unit == "dB":
            return f"{v:+.1f} dB"
        if abs(self.step) >= 1.0:
            return f"{int(round(v))}{(' ' + self.unit) if self.unit else ''}"
        return f"{v:.2f}{(' ' + self.unit) if self.unit else ''}"

    def _refresh_text(self, v: float) -> None:
        self.lbl_val.setText(self._format_val(v))

    def _on_track_change(self, v: float) -> None:
        self._refresh_text(v)
        self.valueChanged.emit(v)

    def value(self) -> float:
        return self.track._value

    def setValue(self, v: float, notify: bool = False) -> None:
        self.track.set_value(v)
        self._refresh_text(self.track._value)
        if notify:
            self.valueChanged.emit(self.track._value)

    def setAccent(self, accent: str) -> None:
        self.track.accent = accent
        self.track.update()

    def setPlaying(self, playing: bool, phase: float | None = None, level: float | None = None) -> None:
        self.track.set_playing(playing, phase, level=level)

    def isDragging(self) -> bool:
        return self.track.is_dragging()


class _ArcDialCanvas(QWidget):
    valueChanged = pyqtSignal(float)

    def __init__(self, min_val: float, max_val: float, value: float, step: float, accent: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.min_val = float(min_val)
        self.max_val = float(max_val)
        self.step = float(step)
        self.accent = accent
        self._value = clamp(value, self.min_val, self.max_val)
        self._enabled = True
        self._drag_y: float | None = None
        self._drag_v0 = self._value
        self._hovered = False
        self.setFixedSize(96, 86)
        self.setCursor(Qt.CursorShape.SizeVerCursor)

    def set_state(self, value: float, enabled: bool, accent: str | None = None) -> None:
        self._value = clamp(value, self.min_val, self.max_val)
        self._enabled = bool(enabled)
        if accent:
            self.accent = accent
        self.update()

    def enterEvent(self, _e) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_y = event.position().y()
            self._drag_v0 = self._value

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_y is None:
            return
        dy = self._drag_y - event.position().y()
        span = self.max_val - self.min_val
        nv = clamp(self._drag_v0 + (dy / 110.0) * span, self.min_val, self.max_val)
        if self.step > 0:
            nv = clamp(round(nv / self.step) * self.step, self.min_val, self.max_val)
        if abs(nv - self._value) > 1e-6:
            self._value = nv
            self.update()
            self.valueChanged.emit(self._value)

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._drag_y = None

    def mouseDoubleClickEvent(self, _e: QMouseEvent) -> None:
        self._value = 0.0 if self.min_val <= 0.0 <= self.max_val else self.min_val
        self.update()
        self.valueChanged.emit(self._value)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not _ctrl_or_alt_held(event.modifiers()):
            event.ignore()
            return
        event.accept()
        direction = 1 if event.angleDelta().y() > 0 else -1
        nv = clamp(self._value + direction * self.step, self.min_val, self.max_val)
        self._value = round(nv / self.step) * self.step if self.step > 0 else nv
        self.update()
        self.valueChanged.emit(self._value)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx, cy = self.width() / 2.0, self.height() / 2.0 + 3.0
        r = 32.0
        arc_rect = QRectF(cx - r, cy - r, 2 * r, 2 * r)

        # Qt drawArc angles are in 1/16 degree CCW from 3 o'clock.
        # 225° (bottom-left) clockwise by -270° to -45° (bottom-right)
        p.setPen(QPen(QColor("#2C323E"), 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(arc_rect, 225 * 16, -270 * 16)

        span = max(1e-9, self.max_val - self.min_val)
        ratio = clamp((self._value - self.min_val) / span, 0.0, 1.0)
        zero_ratio = clamp((0.0 - self.min_val) / span, 0.0, 1.0) if (self.min_val < 0 < self.max_val) else 0.0

        val_deg = 225.0 - ratio * 270.0
        zero_deg = 225.0 - zero_ratio * 270.0
        col = QColor(self.accent if self._enabled else TEXT_MUTED)

        if abs(val_deg - zero_deg) > 0.5:
            if self._enabled:
                c1, c2 = role_gradient_pair("", self.accent)
                agrad = QLinearGradient(arc_rect.bottomLeft(), arc_rect.topRight())
                agrad.setColorAt(0.0, QColor(c1))
                agrad.setColorAt(1.0, QColor(c2))
                p.setPen(QPen(agrad, 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            else:
                p.setPen(QPen(col, 6.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(arc_rect, int(zero_deg * 16), int((val_deg - zero_deg) * 16))

        # Inner metallic gradient knob face
        face_grad = QLinearGradient(QPointF(cx, cy - r + 8.0), QPointF(cx, cy + r - 8.0))
        face_grad.setColorAt(0.0, QColor("#293044" if self._hovered else "#23283A"))
        face_grad.setColorAt(1.0, QColor("#181C29"))
        p.setPen(QPen(QColor(BORDER_STRONG), 1.5))
        p.setBrush(face_grad)
        p.drawEllipse(QPointF(cx, cy), r - 8.0, r - 8.0)

        # Pointer pip on inner ring
        rad = math.radians(val_deg)
        px = cx + math.cos(rad) * (r - 12.5)
        py = cy - math.sin(rad) * (r - 12.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(px, py), 3.0, 3.0)

        # Value readout inside dial
        p.setPen(QColor(TEXT_PRIMARY if self._enabled else TEXT_MUTED))
        p.setFont(ui_font(9, bold=True, mono=True))
        txt = f"{self._value:+.1f}"
        p.drawText(QRectF(cx - 26, cy - 10, 52, 20), Qt.AlignmentFlag.AlignCenter, txt)
        p.setPen(QColor(TEXT_MUTED))
        p.setFont(ui_font(7, bold=False))
        p.drawText(QRectF(cx - 18, cy + 8, 36, 12), Qt.AlignmentFlag.AlignCenter, "dB")
        p.end()


class SonarArcKnob(QFrame):
    """SteelSeries Sonar-style Bass / Voice / Treble / Master Gain rotary dial card."""

    changed = pyqtSignal(bool, float)

    def __init__(
        self,
        title: str,
        min_val: float = -12.0,
        max_val: float = 12.0,
        step: float = 0.5,
        accent: str = SONAR_BLUE,
        has_toggle: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("InsetCard")
        self._has_toggle = has_toggle
        self._accent = accent
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        self.lbl_title = QLabel(title, self)
        self.lbl_title.setFont(ui_font(10, bold=True))
        self.lbl_title.setStyleSheet(f"color: {TEXT_PRIMARY};")
        head.addWidget(self.lbl_title)
        head.addStretch(1)

        self.switch: SonarToggleSwitch | None = None
        if has_toggle:
            self.switch = SonarToggleSwitch("", checked=False, accent=accent, parent=self)
            self.switch.toggled.connect(self._on_toggle)
            head.addWidget(self.switch)
        lay.addLayout(head)

        self.dial = _ArcDialCanvas(min_val, max_val, 0.0, step, accent, self)
        self.dial.valueChanged.connect(self._on_dial_change)
        lay.addWidget(self.dial, alignment=Qt.AlignmentFlag.AlignCenter)

    def _on_toggle(self, en: bool) -> None:
        self.dial.set_state(self.dial._value, en, self._accent)
        self.changed.emit(en, self.dial._value)

    def _on_dial_change(self, val: float) -> None:
        en = True
        if self.switch is not None:
            if abs(val) > 0.05 and not self.switch.isChecked():
                self.switch.setChecked(True, emit=False)
            en = self.switch.isChecked()
        self.dial.set_state(val, en, self._accent)
        self.changed.emit(en, val)

    def setState(self, enabled: bool, value: float, accent: str | None = None) -> None:
        if accent:
            self._accent = accent
            if self.switch is not None:
                self.switch.setAccent(accent)
        if self.switch is not None:
            self.switch.setChecked(bool(enabled), emit=False)
        eff_en = bool(enabled) if self._has_toggle else True
        self.dial.set_state(value, eff_en, self._accent)


class _PlayingBarsIcon(QWidget):
    """Animated 3-bar mini equalizer indicator synced to real audio amplitude."""

    def __init__(self, accent: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = accent
        self._playing = False
        self._phase = 0.0
        self._level: float | None = None
        self.setFixedSize(16, 14)

    def set_state(self, playing: bool, phase: float = 0.0, level: float | None = None) -> None:
        self._level = clamp(float(level), 0.0, 1.0) if level is not None else None
        if playing != self._playing or playing:
            self._playing = bool(playing)
            self._phase = float(phase)
            self.update()

    def paintEvent(self, _e) -> None:
        if not self._playing:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._accent))
        w_bar = 3.0
        gap = 2.0
        amp = self._level if self._level is not None else 0.72
        for i, ratio_bar in enumerate((0.72, 1.0, 0.84)):
            # Subtle per-bar tilt around the actual audio envelope
            wobble = 0.88 + 0.12 * math.sin(self._phase * 2.0 * math.pi + i * 2.1)
            frac = clamp(amp * ratio_bar * wobble, 0.16, 1.0)
            bh = max(2.5, frac * 12.0)
            bx = 1.0 + i * (w_bar + gap)
            by = 13.0 - bh
            p.drawRoundedRect(QRectF(bx, by, w_bar, bh), 1.2, 1.2)
        p.end()


class _FaderAndMeterCanvas(QWidget):
    """Unified vertical pro-console volume slider merged directly with the live segmented LED audio meter."""

    changed = pyqtSignal(float)

    def __init__(self, accent: str, compact: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.accent = accent
        self._volume = 1.0
        self._muted = False
        self._meter = 0.0
        self._peak = 0.0
        self._playing = False
        self._anim_phase = 0.0
        self._dragging = False
        self._hovered = False
        self.setFixedSize(68 if compact else 76, 120 if compact else 148)
        self.setCursor(Qt.CursorShape.SizeVerCursor)

    def _y_bounds(self) -> tuple[float, float]:
        return 14.0, float(self.height() - 14)

    def set_values(self, vol: float, muted: bool) -> None:
        self._volume = clamp(vol, 0.0, 1.0)
        self._muted = bool(muted)
        self.update()

    def set_playing(self, playing: bool, phase: float = 0.0) -> None:
        changed = (bool(playing) != self._playing) or playing
        self._playing = bool(playing)
        self._anim_phase = float(phase)
        if not self._playing and self._meter < 0.02:
            self._peak = 0.0
        if changed:
            self.update()

    def set_meter(self, level: float) -> None:
        lvl = clamp(level, 0.0, 1.0)
        if lvl >= self._peak:
            self._peak = lvl
        else:
            self._peak = max(lvl, self._peak * 0.90)
        if abs(lvl - self._meter) < 0.01 and abs(self._peak - lvl) < 0.01:
            return
        self._meter = lvl
        self.update()

    def _apply_y(self, y: float) -> None:
        top, bot = self._y_bounds()
        ratio = clamp((bot - y) / max(1.0, bot - top), 0.0, 1.0)
        self._volume = round(ratio, 3)
        self.update()
        self.changed.emit(self._volume)

    def enterEvent(self, _e) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _e) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._apply_y(event.position().y())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._apply_y(event.position().y())

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._dragging = False
        self.update()

    def mouseDoubleClickEvent(self, _e: QMouseEvent) -> None:
        self._volume = 1.0
        self.update()
        self.changed.emit(self._volume)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not _ctrl_or_alt_held(event.modifiers()):
            event.ignore()
            return
        event.accept()
        step = 0.03 if event.angleDelta().y() > 0 else -0.03
        self._volume = round(clamp(self._volume + step, 0.0, 1.0), 3)
        self.update()
        self.changed.emit(self._volume)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        top, bot = self._y_bounds()
        span = max(1.0, bot - top)
        is_compact = self.width() < 72

        # Capsule track centered to leave balanced room on right for the pointer flag badge
        bar_w = 13.0 if is_compact else 15.0
        cx = 21.0 if is_compact else 23.0
        bar_x = cx - bar_w / 2.0
        ky = bot - self._volume * span
        n_dots = 16 if is_compact else 20
        dot_r = 2.2 if is_compact else 2.5

        # Outer recessed dark capsule housing (matches reference beveled pill)
        outer_top = top - dot_r - 3.5
        outer_h = span + 2.0 * dot_r + 7.0
        p.setPen(QPen(QColor("#383B4A"), 0.9))
        p.setBrush(QColor("#232430"))
        p.drawRoundedRect(QRectF(bar_x, outer_top, bar_w, outer_h), bar_w / 2.0, bar_w / 2.0)

        # Deep inner dot channel
        inner_pad = 2.2
        inner_w = bar_w - 2.0 * inner_pad
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#14151D"))
        p.drawRoundedRect(
            QRectF(bar_x + inner_pad, outer_top + 2.0, inner_w, outer_h - 4.0),
            inner_w / 2.0,
            inner_w / 2.0,
        )

        # Circular gradient dot LED meter integrated inside the slider capsule
        is_live = self._playing and (not self._muted) and self._volume > 0.01
        raw_meter = 0.0 if (self._muted or self._volume <= 0.01) else self._meter
        raw_peak = 0.0 if (self._muted or self._volume <= 0.01) else self._peak
        if is_live and raw_meter < 0.02:
            raw_meter = 0.25 + 0.12 * math.sin(self._anim_phase * 2.0 * math.pi)
        eff_meter = raw_meter * self._volume
        eff_peak = raw_peak * self._volume

        denom = float(max(1, n_dots - 1))
        for i in range(n_dots):
            frac = i / denom
            dy = bot - frac * span
            in_vol = (self._volume > 0.01) and (frac <= self._volume + 0.025)
            lit = in_vol and (eff_meter >= (frac - 0.025))
            is_peak = in_vol and (abs(eff_peak - frac) <= (1.0 / denom)) and (eff_peak > 0.03)

            if self._muted:
                p.setBrush(QColor("#4C5363" if in_vol else "#2B303C"))
                p.drawEllipse(QPointF(cx, dy), dot_r, dot_r)
                continue

            if not in_vol:
                p.setBrush(QColor("#788292"))
                p.drawEllipse(QPointF(cx, dy), dot_r, dot_r)
                continue

            base_c = _dot_gradient_color(frac)
            if is_live or raw_meter >= 0.02:
                if lit or is_peak:
                    rel_pos = frac / max(0.05, self._volume)
                    wave_boost = max(0.0, 1.0 - abs(rel_pos - (self._anim_phase % 1.0)) * 3.2)
                    p.setBrush(color_alpha(base_c.name(), int(round(50 + 55 * wave_boost))))
                    p.drawEllipse(QPointF(cx, dy), dot_r + 1.3, dot_r + 1.3)
                    p.setBrush(base_c)
                    p.drawEllipse(QPointF(cx, dy), dot_r + 0.25 * wave_boost, dot_r + 0.25 * wave_boost)
                else:
                    p.setBrush(color_alpha(base_c.name(), 120))
                    p.drawEllipse(QPointF(cx, dy), dot_r, dot_r)
            else:
                p.setBrush(base_c)
                p.drawEllipse(QPointF(cx, dy), dot_r, dot_r)

        # Right-pointing dark beveled pointer badge ("◀ 80") directly at the slider handle height ky
        x_tip = cx + dot_r + 1.5
        nose_w = 6.5 if is_compact else 7.5
        flag_w = 23.0 if is_compact else 26.0
        flag_h = 15.0 if is_compact else 16.5
        half_h = flag_h / 2.0

        def _make_flag_path(dx: float = 0.0, dy_off: float = 0.0, inset: float = 0.0) -> QPainterPath:
            xt = x_tip + dx + inset
            xk = x_tip + nose_w + dx
            xr = x_tip + nose_w + flag_w + dx - inset
            yt = ky - half_h + dy_off + inset
            yb = ky + half_h + dy_off - inset
            ym = ky + dy_off
            path = QPainterPath()
            path.moveTo(xt, ym)
            path.lineTo(xk, yt)
            path.lineTo(xr, yt)
            path.lineTo(xr, yb)
            path.lineTo(xk, yb)
            path.closeSubpath()
            return path

        # Soft drop shadow under pointer flag
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 105))
        p.drawPath(_make_flag_path(0.6, 1.8))

        # Main dark beveled flag body
        grad = QLinearGradient(QPointF(x_tip, ky - half_h), QPointF(x_tip, ky + half_h))
        if self._hovered or self._dragging:
            grad.setColorAt(0.0, QColor("#353949"))
            grad.setColorAt(1.0, QColor("#222532"))
            edge_col = QColor("#676E86")
        else:
            grad.setColorAt(0.0, QColor("#2A2D39"))
            grad.setColorAt(1.0, QColor("#1A1C25"))
            edge_col = QColor("#45495C")
        p.setBrush(grad)
        p.setPen(QPen(edge_col, 1.0))
        p.drawPath(_make_flag_path())

        # Inner subtle frame inside pointer badge
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#14151D"), 0.8))
        p.drawPath(_make_flag_path(inset=1.6))

        # Percentage number inside the pointer badge
        pct_text = str(int(round(self._volume * 100)))
        txt_col = QColor("#656D7E") if self._muted else (QColor("#EEF2F8") if (self._hovered or self._dragging) else QColor("#A0A9BA"))
        p.setPen(txt_col)
        p.setFont(ui_font(7 if is_compact else 8, bold=True, mono=True))
        text_rect = QRectF(x_tip + nose_w - 0.5, ky - half_h, flag_w, flag_h)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, pct_text)
        p.end()


class SonarFaderStrip(QFrame):
    """Authentic SteelSeries GG Sonar vertical channel mixer strip."""

    volumeChanged = pyqtSignal(float, bool)
    enableChanged = pyqtSignal(bool)
    presetClicked = pyqtSignal(str)
    deviceSelected = pyqtSignal(str)
    deviceIdSelected = pyqtSignal(str)

    def __init__(
        self,
        role_key: str,
        title: str,
        accent: str,
        compact: bool = False,
        show_enable: bool = False,
        show_preset: bool = False,
        show_device_combo: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.role_key = role_key
        self.accent = accent
        self._volume = 1.0
        self._muted = False
        self._enabled = True
        self._suppress_dev = False

        self.setObjectName("Card")
        self.setMinimumWidth(86 if compact else 110)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6 if compact else 9, 6, 6 if compact else 9, 6 if compact else 8)
        lay.setSpacing(4 if compact else 5)

        # Gradient colored top bar
        c1, c2 = role_gradient_pair(role_key, accent)
        top_bar = QFrame(self)
        top_bar.setFixedHeight(3)
        top_bar.setStyleSheet(f"background-color: {qss_gradient(c1, c2)}; border-radius: 2px; border: none;")
        lay.addWidget(top_bar)

        # Header with vector icon + elided name
        hrow = QHBoxLayout()
        hrow.setContentsMargins(0, 1, 0, 0)
        hrow.setSpacing(5)
        ico = QLabel(self)
        ico.setPixmap(make_icon(role_key, accent, 15).pixmap(15, 15))
        ico.setStyleSheet("background: transparent; border: none;")
        lbl = ElidedLabel(title, self)
        lbl.setFont(ui_font(10 if compact else 11, bold=True))
        lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")
        hrow.addWidget(ico)
        hrow.addWidget(lbl, stretch=1)
        self.playing_badge = _PlayingBarsIcon(accent, self)
        hrow.addWidget(self.playing_badge)
        lay.addLayout(hrow)

        # Optional Preset Pill (on Game/Chat/Media/Aux/Mic)
        self.btn_preset: ElidedButton | None = None
        if show_preset:
            self.btn_preset = ElidedButton("Flat (Reference)", self)
            self.btn_preset.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.btn_preset.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_preset.setToolTip("Open preset browser or edit channel")
            self.btn_preset.setStyleSheet(
                f"QPushButton {{ background-color: {BG_INSET}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                f"border-radius: 5px; padding: 4px 6px; font-size: 10px; font-weight: 600; text-align: left; }}"
                f"QPushButton:hover {{ border-color: {accent}; color: {TEXT_PRIMARY}; }}"
            )
            self.btn_preset.clicked.connect(lambda: self.presetClicked.emit(self.role_key))
            lay.addWidget(self.btn_preset)

        # Optional Hardware Device Combo (Master + per-channel physical output/input routing)
        self.cmb_device: ElidedComboBox | None = None
        if show_device_combo:
            self.cmb_device = ElidedComboBox(self)
            self.cmb_device.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.cmb_device.setToolTip("Physical hardware target for this channel")
            self.cmb_device.setStyleSheet(
                f"QComboBox {{ background-color: {BG_INSET}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                f"border-radius: 5px; padding: 3px 6px; font-size: 10px; }}"
            )
            self.cmb_device.currentIndexChanged.connect(self._on_dev_idx_changed)
            lay.addWidget(self.cmb_device)

        # Percentage readout
        self.lbl_pct = QLabel("100%", self)
        self.lbl_pct.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pct.setFont(ui_font(11, bold=True, mono=True))
        self.lbl_pct.setStyleSheet(f"color: {accent}; background: transparent; border: none;")
        lay.addWidget(self.lbl_pct)

        # Vertical Fader + LED Meter
        self.fader = _FaderAndMeterCanvas(accent, compact=compact, parent=self)
        self.fader.changed.connect(self._on_fader_moved)
        lay.addWidget(self.fader, alignment=Qt.AlignmentFlag.AlignCenter)

        # Mute button
        self.btn_mute = QPushButton("MUTE", self)
        self.btn_mute.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_mute.clicked.connect(self._toggle_mute)
        lay.addWidget(self.btn_mute)

        # Optional Stream/Monitor Routing toggle
        self.btn_enable: QPushButton | None = None
        if show_enable:
            self.btn_enable = QPushButton("ROUTED", self)
            self.btn_enable.setCursor(Qt.CursorShape.PointingHandCursor)
            self.btn_enable.clicked.connect(self._toggle_enable)
            lay.addWidget(self.btn_enable)

        self.sync(1.0, False, True)

    def _on_dev_idx_changed(self, idx: int) -> None:
        if self._suppress_dev or self.cmb_device is None or idx < 0:
            return
        data = self.cmb_device.itemData(idx)
        if data is not None:
            self.deviceIdSelected.emit(str(data))
        text = self.cmb_device.itemText(idx)
        if text:
            self.deviceSelected.emit(text)

    def setDeviceOptions(self, options: list[tuple[str, str]], selected_id: str) -> None:
        if self.cmb_device is None:
            return
        cur_opts = [
            (self.cmb_device.itemText(i), self.cmb_device.itemData(i))
            for i in range(self.cmb_device.count())
        ]
        cur_sel = self.cmb_device.currentData() if self.cmb_device.currentIndex() >= 0 else None
        if cur_opts == list(options) and cur_sel == selected_id:
            return
        self._suppress_dev = True
        try:
            self.cmb_device.clear()
            sel_idx = 0
            for idx, (label, dev_id) in enumerate(options):
                self.cmb_device.addItem(label, dev_id)
                if dev_id == selected_id:
                    sel_idx = idx
            if options:
                self.cmb_device.setCurrentIndex(sel_idx)
        finally:
            self._suppress_dev = False

    def setDeviceChoices(self, items: list[str], current: str) -> None:
        if self.cmb_device is None:
            return
        cur_items = [self.cmb_device.itemText(i) for i in range(self.cmb_device.count())]
        cur_text = self.cmb_device.currentText()
        if cur_items == list(items) and cur_text == current:
            return
        self._suppress_dev = True
        try:
            self.cmb_device.clear()
            self.cmb_device.addItems(items)
            idx = self.cmb_device.findText(current)
            if idx >= 0:
                self.cmb_device.setCurrentIndex(idx)
        finally:
            self._suppress_dev = False

    def setPresetName(self, name: str) -> None:
        if self.btn_preset is not None:
            self.btn_preset.setText(name)
            self.btn_preset.setToolTip(f"Active Preset: {name} (click to switch)")

    def _on_fader_moved(self, vol: float) -> None:
        self._volume = vol
        self._refresh_visuals()
        self.volumeChanged.emit(self._volume, self._muted)

    def _toggle_mute(self) -> None:
        self._muted = not self._muted
        self._refresh_visuals()
        self.volumeChanged.emit(self._volume, self._muted)

    def _toggle_enable(self) -> None:
        self._enabled = not self._enabled
        self._refresh_visuals()
        self.enableChanged.emit(self._enabled)

    def set_meter(self, level: float) -> None:
        self.fader.set_meter(level)

    def set_playing(self, playing: bool, phase: float = 0.0, level: float | None = None) -> None:
        eff = bool(playing) and (not self._muted) and self._volume > 0.01
        if level is not None:
            self.fader.set_meter(0.0 if (self._muted or self._volume <= 0.01) else level)
        self.fader.set_playing(eff, phase)
        self.playing_badge.set_state(eff, phase, level=level)

    def sync(self, volume: float, muted: bool, enabled: bool = True) -> None:
        self._volume = clamp(volume, 0.0, 1.0)
        self._muted = bool(muted)
        self._enabled = bool(enabled)
        self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        self.fader.set_values(self._volume, self._muted)
        pct = int(round(self._volume * 100))
        self.lbl_pct.setText("MUTED" if self._muted else f"{pct}%")
        self.lbl_pct.setStyleSheet(
            f"color: {DANGER if self._muted else self.accent}; background: transparent; border: none;"
        )
        if self._muted:
            self.btn_mute.setIcon(make_icon("mute", "#FFFFFF", 14))
            self.btn_mute.setText(" MUTED")
            self.btn_mute.setStyleSheet(
                f"QPushButton {{ background-color: {qss_gradient('#DC2626', '#F43F5E')}; color: #FFFFFF; border: 1px solid {DANGER}; "
                f"border-radius: 6px; padding: 5px 8px; font-size: 11px; font-weight: 700; }}"
            )
        else:
            self.btn_mute.setIcon(make_icon("speaker", TEXT_SECONDARY, 14))
            self.btn_mute.setText(" MUTE")
            self.btn_mute.setStyleSheet(
                f"QPushButton {{ background-color: {BG_ELEVATED}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; "
                f"border-radius: 6px; padding: 5px 8px; font-size: 11px; font-weight: 600; }}"
                f"QPushButton:hover {{ background-color: {BG_HOVER}; color: {TEXT_PRIMARY}; }}"
            )

        if self.btn_enable is not None:
            if self._enabled:
                self.btn_enable.setText("● ON")
                self.btn_enable.setStyleSheet(
                    f"QPushButton {{ background-color: {qss_gradient('rgba(16, 185, 129, 0.24)', 'rgba(6, 182, 212, 0.22)')}; color: #86EFAC; "
                    f"border: 1px solid rgba(34, 197, 94, 0.45); border-radius: 5px; padding: 3px 4px; font-size: 10px; font-weight: 700; }}"
                )
            else:
                self.btn_enable.setText("○ OFF")
                self.btn_enable.setStyleSheet(
                    f"QPushButton {{ background-color: {BG_INSET}; color: {TEXT_MUTED}; border: 1px solid {BORDER_SUBTLE}; "
                    f"border-radius: 5px; padding: 3px 4px; font-size: 10px; font-weight: 600; }}"
                )


class _ChatMixTrack(QWidget):
    changed = pyqtSignal(float)

    def __init__(self, balance: float = 0.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._balance = clamp(balance, -1.0, 1.0)
        self._dragging = False
        self.setFixedHeight(32)
        self.setMinimumWidth(110)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_balance(self, bal: float) -> None:
        self._balance = round(clamp(bal, -1.0, 1.0), 3)
        self.update()

    def _apply_x(self, x: float) -> None:
        pad = 14.0
        ratio = clamp((x - pad) / max(1.0, self.width() - 2 * pad), 0.0, 1.0)
        bal = ratio * 2.0 - 1.0
        if abs(bal) < 0.045:
            bal = 0.0
        self.set_balance(bal)
        self.changed.emit(self._balance)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._apply_x(event.position().x())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._apply_x(event.position().x())

    def mouseReleaseEvent(self, _e: QMouseEvent) -> None:
        self._dragging = False

    def mouseDoubleClickEvent(self, _e: QMouseEvent) -> None:
        self.set_balance(0.0)
        self.changed.emit(0.0)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not _ctrl_or_alt_held(event.modifiers()):
            event.ignore()
            return
        event.accept()
        step = 0.05 if event.angleDelta().y() > 0 else -0.05
        self.set_balance(self._balance + step)
        self.changed.emit(self._balance)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = 14.0
        w = float(self.width())
        mid_x = w / 2.0
        mid_y = self.height() / 2.0

        # Continuous horizontal gradient rail (Game Cyan -> Indigo -> Chat Purple -> Magenta)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#111318"))
        p.drawRoundedRect(QRectF(pad, mid_y - 4.0, max(1.0, w - 2 * pad), 8.0), 4.0, 4.0)

        rail_w = max(2.0, w - 2 * pad)
        cgrad = QLinearGradient(QPointF(pad, mid_y), QPointF(pad + rail_w, mid_y))
        cgrad.setColorAt(0.0, color_alpha("#00C6FF", 215))
        cgrad.setColorAt(0.45, color_alpha("#6366F1", 210))
        cgrad.setColorAt(0.75, color_alpha("#A855F7", 215))
        cgrad.setColorAt(1.0, color_alpha("#EC4899", 215))
        p.setBrush(cgrad)
        p.drawRoundedRect(QRectF(pad, mid_y - 3.5, rail_w, 7.0), 3.5, 3.5)

        # Center detent tick
        p.setPen(QPen(QColor(TEXT_MUTED), 2.0))
        p.drawLine(QPointF(mid_x, mid_y - 9.0), QPointF(mid_x, mid_y + 9.0))

        kx = pad + ((self._balance + 1.0) / 2.0) * max(1.0, w - 2 * pad)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color_alpha("#FF5E2B", 85))
        p.drawEllipse(QPointF(kx, mid_y), 13.0, 13.0)
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(QColor("#FF5E2B"), 2.5))
        p.drawEllipse(QPointF(kx, mid_y), 8.5, 8.5)
        p.end()


class SonarChatMixWidget(QFrame):
    """SteelSeries Sonar ChatMix balance control with live Game/Chat attenuation readouts."""

    balanceChanged = pyqtSignal(float)

    def __init__(self, balance: float = 0.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("InsetCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)

        top = QHBoxLayout()
        lbl_t = QLabel("CHATMIX", self)
        lbl_t.setFont(ui_font(10, bold=True))
        lbl_t.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.8px;")
        self.lbl_readout = QLabel("Game 100%  •  Chat 100%", self)
        self.lbl_readout.setFont(ui_font(9, bold=True, mono=True))
        self.lbl_readout.setStyleSheet(f"color: {TEXT_SECONDARY};")
        top.addWidget(lbl_t)
        top.addStretch(1)
        top.addWidget(self.lbl_readout)
        lay.addLayout(top)

        bar = QHBoxLayout()
        bar.setSpacing(8)
        lbl_g = QLabel("GAME", self)
        lbl_g.setFont(ui_font(9, bold=True))
        lbl_g.setStyleSheet(f"color: {ROLE_COLORS['game']};")
        lbl_c = QLabel("CHAT", self)
        lbl_c.setFont(ui_font(9, bold=True))
        lbl_c.setStyleSheet(f"color: {ROLE_COLORS['chatRender']};")

        self.track = _ChatMixTrack(balance, self)
        self.track.setToolTip("Drag or double-click to center")
        self.track.changed.connect(self._on_changed)
        bar.addWidget(lbl_g)
        bar.addWidget(self.track, stretch=1)
        bar.addWidget(lbl_c)
        lay.addLayout(bar)
        self._update_readout(balance)

    def _on_changed(self, bal: float) -> None:
        self._update_readout(bal)
        self.balanceChanged.emit(bal)

    def _update_readout(self, bal: float) -> None:
        g, c = chatmix_gains(bal)
        self.lbl_readout.setText(f"Game {int(round(g * 100))}% • Chat {int(round(c * 100))}%")

    def setBalance(self, bal: float) -> None:
        self.track.set_balance(bal)
        self._update_readout(bal)


class _DragGhostPill(QFrame):
    def __init__(self, text: str) -> None:
        super().__init__(None, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setStyleSheet(
            f"QFrame {{ background-color: {SS_ORANGE}; color: #FFFFFF; border-radius: 8px; border: 1px solid #FF8B54; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 5, 10, 5)
        lbl = QLabel(text, self)
        lbl.setFont(ui_font(10, bold=True))
        lbl.setStyleSheet("color: #FFFFFF; background: transparent; border: none;")
        lay.addWidget(lbl)
        self.adjustSize()


LANES = [
    ("unassigned", "Default Output", "#64748B"),
    ("game", "Game", ROLE_COLORS["game"]),
    ("chatRender", "Chat", ROLE_COLORS["chatRender"]),
    ("media", "Media", ROLE_COLORS["media"]),
    ("aux", "Aux", ROLE_COLORS["aux"]),
]


class AppRoutingBoard(QFrame):
    """5-column SteelSeries Sonar App Routing board with smooth drag-and-drop & per-app volume/mute."""

    refreshRequested = pyqtSignal()
    routeRequested = pyqtSignal(str, int, str, str)
    volumeChanged = pyqtSignal(str, int, float)
    muteToggled = pyqtSignal(str, int, bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._sessions: list[dict[str, Any]] = []
        self._virtual_channels: dict[str, dict[str, Any]] = {}
        self._lane_frames: dict[str, QFrame] = {}
        self._lane_colors: dict[str, str] = {}
        self._drag_payload: dict[str, Any] | None = None
        self._drag_ghost: _DragGhostPill | None = None
        self._card_controls: dict[str, tuple[SonarHorizontalSlider, _PlayingBarsIcon]] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(6)

        head = QHBoxLayout()
        tcol = QVBoxLayout()
        tcol.setSpacing(2)
        title = QLabel("APP ROUTING  —  DRAG APPS TO CHANNELS", self)
        title.setFont(ui_font(11, bold=True))
        title.setStyleSheet(f"color: {TEXT_PRIMARY}; letter-spacing: 0.5px;")
        sub = QLabel("Drag any active app card (⋮⋮) into Game, Chat, Media, or Aux — or click a channel pill", self)
        sub.setFont(ui_font(9))
        sub.setStyleSheet(f"color: {TEXT_SECONDARY};")
        tcol.addWidget(title)
        tcol.addWidget(sub)
        head.addLayout(tcol, stretch=1)

        btn_ref = QPushButton(" Refresh Apps", self)
        btn_ref.setIcon(make_icon("refresh", TEXT_PRIMARY, 14))
        btn_ref.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ref.clicked.connect(self.refreshRequested.emit)
        head.addWidget(btn_ref)
        lay.addLayout(head)

        self.lanes_grid = QGridLayout()
        self.lanes_grid.setSpacing(6)
        lay.addLayout(self.lanes_grid)
        self.render([], {})

    def render(self, sessions: list[dict[str, Any]], virtual_channels: dict[str, dict[str, Any]]) -> None:
        self._sessions = list(sessions)
        self._virtual_channels = dict(virtual_channels)

        while self.lanes_grid.count():
            item = self.lanes_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._lane_frames.clear()
        self._lane_colors.clear()
        self._card_controls.clear()

        for col_idx, (key, label, color) in enumerate(LANES):
            self.lanes_grid.setColumnStretch(col_idx, 1)
            lane = QFrame(self)
            lane.setObjectName("InsetCard")
            lane.setMinimumWidth(0)
            lane.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lane.setStyleSheet(
                f"QFrame#InsetCard {{ background-color: {BG_INSET}; border: 1px solid {BORDER_SUBTLE}; border-radius: 8px; }}"
            )
            self._lane_frames[key] = lane
            self._lane_colors[key] = color

            llay = QVBoxLayout(lane)
            llay.setContentsMargins(6, 7, 6, 7)
            llay.setSpacing(5)

            c1, c2 = role_gradient_pair(key, color)
            bar = QFrame(lane)
            bar.setFixedHeight(3)
            bar.setStyleSheet(f"background-color: {qss_gradient(c1, c2)}; border-radius: 2px; border: none;")
            llay.addWidget(bar)

            cards = [s for s in self._sessions if (s.get("channel") or "unassigned") == key]
            lh = QHBoxLayout()
            l_lbl = ElidedLabel(label, lane)
            l_lbl.setFont(ui_font(10, bold=True))
            l_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; border: none; background: transparent;")
            c_lbl = QLabel(str(len(cards)), lane)
            c_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_lbl.setFixedSize(22, 18)
            c_lbl.setFont(ui_font(9, bold=True, mono=True))
            c_lbl.setStyleSheet(
                f"background-color: {BG_ELEVATED}; color: {TEXT_SECONDARY}; border-radius: 9px; border: none;"
            )
            lh.addWidget(l_lbl, stretch=1)
            lh.addWidget(c_lbl)
            llay.addLayout(lh)

            sink_sub = (
                "System Default"
                if key == "unassigned"
                else str(virtual_channels.get(key, {}).get("deviceId") or f"OpenSonar_{label}")
            )
            sub_lbl = ElidedLabel(sink_sub, lane)
            sub_lbl.setFont(ui_font(8, mono=True))
            sub_lbl.setStyleSheet(f"color: {TEXT_MUTED}; border: none; background: transparent;")
            llay.addWidget(sub_lbl)

            if not cards:
                empty = QLabel("Drop app here", lane)
                empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
                empty.setFont(ui_font(9))
                empty.setStyleSheet(
                    f"color: {TEXT_MUTED}; border: 1px dashed {BORDER_STRONG}; border-radius: 6px; padding: 14px 4px; background: transparent;"
                )
                llay.addWidget(empty)
            else:
                for s in cards:
                    llay.addWidget(self._build_app_card(lane, s, color))

            llay.addStretch(1)
            self.lanes_grid.addWidget(lane, 0, col_idx)

    def _build_app_card(self, parent: QWidget, s: dict[str, Any], lane_color: str) -> QFrame:
        sid = str(s.get("id", ""))
        pid = int(s.get("pid", 0) or 0)
        name = str(s.get("name", ""))
        disp = str(s.get("displayName") or name)
        cur_ch = str(s.get("channel") or "unassigned")
        vol = float(s.get("volume", 1.0))
        muted = bool(s.get("muted", False))

        card = QFrame(parent)
        card.setMinimumWidth(0)
        card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card.setStyleSheet(
            f"QFrame {{ background-color: {BG_CARD}; border: 1px solid {BORDER_SUBTLE}; border-radius: 7px; }}"
        )
        clay = QVBoxLayout(card)
        clay.setContentsMargins(6, 6, 6, 6)
        clay.setSpacing(4)

        # Draggable header bar + animated audio playing badge + compact mute toggle
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(4)
        drag_hdr = _DraggableHeader(disp, pid, lane_color, card)
        drag_hdr.dragStarted.connect(lambda gx, gy, s_id=sid, p_id=pid, nm=name, dn=disp: self._start_drag(gx, gy, s_id, p_id, nm, dn))
        drag_hdr.dragMoved.connect(self._move_drag)
        drag_hdr.dragDropped.connect(self._drop_drag)
        hdr_row.addWidget(drag_hdr, stretch=1)
        play_ico = _PlayingBarsIcon(lane_color, card)
        play_ico.set_state(bool(s.get("playing", False)), 0.0)
        hdr_row.addWidget(play_ico)

        btn_m = QPushButton("Unmute" if muted else "Mute", card)
        btn_m.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_m.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        btn_m.setFixedHeight(20)
        if muted:
            btn_m.setStyleSheet(
                f"QPushButton {{ background-color: {qss_gradient('#DC2626', '#F43F5E')}; color: #FFFFFF; border: none; border-radius: 4px; padding: 1px 6px; font-size: 9px; font-weight: 700; }}"
            )
        else:
            btn_m.setStyleSheet(
                f"QPushButton {{ background-color: {BG_ELEVATED}; color: {TEXT_SECONDARY}; border: 1px solid {BORDER_SUBTLE}; border-radius: 4px; padding: 1px 6px; font-size: 9px; }}"
                f"QPushButton:hover {{ color: {TEXT_PRIMARY}; }}"
            )
        btn_m.clicked.connect(lambda _c=False, s_id=sid, p_id=pid, m=(not muted): self.muteToggled.emit(s_id, p_id, m))
        hdr_row.addWidget(btn_m)
        clay.addLayout(hdr_row)

        # Full-width responsive Volume slider
        sl = SonarHorizontalSlider("Volume", 0.0, 1.0, vol, step=0.02, unit="%", accent=lane_color, default_val=1.0, parent=card)
        sl.setPlaying(bool(s.get("playing", False)), 0.0)
        sl.valueChanged.connect(lambda v, s_id=sid, p_id=pid: self.volumeChanged.emit(s_id, p_id, v))
        self._card_controls[sid] = (sl, play_ico)
        clay.addWidget(sl)

        # Quick channel pills (2-row responsive grid so nothing clips at narrow widths)
        pills = QGridLayout()
        pills.setContentsMargins(0, 0, 0, 0)
        pills.setSpacing(3)
        pill_specs = (
            ("game", "Game", 0, 0, 1),
            ("chatRender", "Chat", 0, 1, 1),
            ("media", "Media", 0, 2, 1),
            ("aux", "Aux", 1, 0, 1),
            ("unassigned", "Default", 1, 1, 2),
        )
        for ck, clbl, r_i, c_i, c_span in pill_specs:
            active = cur_ch == ck
            col = ROLE_COLORS.get(ck, "#64748B")
            c1, c2 = role_gradient_pair(ck, col)
            fg_pill = best_text_on_gradient(c1, c2)
            pb = QPushButton(clbl, card)
            pb.setCursor(Qt.CursorShape.PointingHandCursor)
            pb.setFixedHeight(20)
            pb.setMinimumWidth(0)
            if active:
                pb.setStyleSheet(
                    f"QPushButton {{ background-color: {qss_gradient(c1, c2)}; color: {fg_pill}; border: none; border-radius: 4px; padding: 1px 4px; font-size: 9px; font-weight: 700; }}"
                )
            else:
                pb.setStyleSheet(
                    f"QPushButton {{ background-color: {BG_INSET}; color: {TEXT_MUTED}; border: 1px solid {BORDER_SUBTLE}; border-radius: 4px; padding: 1px 4px; font-size: 9px; font-weight: 600; }}"
                    f"QPushButton:hover {{ color: {TEXT_PRIMARY}; border-color: {col}; }}"
                )
            pb.clicked.connect(lambda _c=False, s_id=sid, p_id=pid, nm=name, tgt=ck: self.routeRequested.emit(s_id, p_id, nm, tgt))
            pills.addWidget(pb, r_i, c_i, 1, c_span)
        clay.addLayout(pills)
        return card

    def is_dragging(self) -> bool:
        return self._drag_payload is not None

    def is_interacting(self) -> bool:
        if self._drag_payload is not None:
            return True
        return any(sl.isDragging() for sl, _ico in self._card_controls.values())

    def set_live_playing(
        self,
        active_session_ids: set[str],
        phase: float,
        session_levels: dict[str, float] | None = None,
    ) -> None:
        lvls = session_levels or {}
        for sid, (sl, ico) in self._card_controls.items():
            playing = sid in active_session_ids
            lvl = lvls.get(sid)
            sl.setPlaying(playing, phase, level=lvl)
            ico.set_state(playing, phase, level=lvl)

    def _lane_at_global_xy(self, gx: int, gy: int) -> str | None:
        for key, lf in self._lane_frames.items():
            tl = lf.mapToGlobal(QPoint(0, 0))
            if tl.x() <= gx <= tl.x() + lf.width() and tl.y() <= gy <= tl.y() + lf.height():
                return key
        return None

    def _start_drag(self, gx: int, gy: int, sid: str, pid: int, name: str, display: str) -> None:
        self._drag_payload = {"id": sid, "pid": pid, "name": name, "display": display}
        if self._drag_ghost is not None:
            self._drag_ghost.close()
        ghost = _DragGhostPill(f"⋮⋮  Moving {display}")
        ghost.move(gx + 12, gy + 12)
        ghost.show()
        self._drag_ghost = ghost

    def _move_drag(self, gx: int, gy: int) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.move(gx + 12, gy + 12)
        hovered = self._lane_at_global_xy(gx, gy)
        for key, lf in self._lane_frames.items():
            col = self._lane_colors[key]
            if key == hovered:
                lf.setStyleSheet(
                    f"QFrame#InsetCard {{ background-color: {BG_ELEVATED}; border: 2px solid {col}; border-radius: 8px; }}"
                )
            else:
                lf.setStyleSheet(
                    f"QFrame#InsetCard {{ background-color: {BG_INSET}; border: 1px solid {BORDER_SUBTLE}; border-radius: 8px; }}"
                )

    def _drop_drag(self, gx: int, gy: int) -> None:
        if self._drag_ghost is not None:
            self._drag_ghost.close()
            self._drag_ghost = None
        for lf in self._lane_frames.values():
            lf.setStyleSheet(
                f"QFrame#InsetCard {{ background-color: {BG_INSET}; border: 1px solid {BORDER_SUBTLE}; border-radius: 8px; }}"
            )
        target = self._lane_at_global_xy(gx, gy)
        payload = self._drag_payload
        self._drag_payload = None
        if payload and target:
            self.routeRequested.emit(payload["id"], payload["pid"], payload["name"], target)


class _DraggableHeader(QWidget):
    dragStarted = pyqtSignal(int, int)
    dragMoved = pyqtSignal(int, int)
    dragDropped = pyqtSignal(int, int)

    def __init__(self, display: str, pid: int, badge_color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dragging = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setMinimumWidth(0)
        if pid:
            self.setToolTip(f"{display} (PID {pid}) — Drag to route")
        else:
            self.setToolTip(f"{display} — Drag to route")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        c1, c2 = role_gradient_pair("", badge_color)
        fg_badge = best_text_on_gradient(c1, c2)
        initial = (display[:1] or "?").upper()
        badge = QLabel(initial, self)
        badge.setFixedSize(20, 20)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFont(ui_font(9, bold=True))
        badge.setStyleSheet(
            f"background-color: {qss_gradient(c1, c2)}; color: {fg_badge}; border-radius: 5px; border: none;"
        )
        lay.addWidget(badge)

        lbl = ElidedLabel(f"⋮⋮ {display}", self)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl.setFont(ui_font(10, bold=True))
        lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")
        lay.addWidget(lbl, stretch=1)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            gp = event.globalPosition().toPoint()
            self.dragStarted.emit(gp.x(), gp.y())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            gp = event.globalPosition().toPoint()
            self.dragMoved.emit(gp.x(), gp.y())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._dragging = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            gp = event.globalPosition().toPoint()
            self.dragDropped.emit(gp.x(), gp.y())
