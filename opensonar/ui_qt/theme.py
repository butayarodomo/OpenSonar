"""SteelSeries GG Sonar dark design system, QPainter vector icon generator, and QSS theme."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

# SteelSeries GG / Sonar authentic layered charcoal palette
BG_RAIL = "#0F1116"
BG_BASE = "#15171D"
BG_HEADER = "#1A1D24"
BG_CARD = "#1F232C"
BG_INSET = "#161920"
BG_ELEVATED = "#262B36"
BG_HOVER = "#2F3644"

BORDER_SUBTLE = "#272C37"
BORDER_STRONG = "#353C4B"

TEXT_PRIMARY = "#F1F3F6"
TEXT_SECONDARY = "#A6ABB7"
TEXT_MUTED = "#6B7280"

# SteelSeries & Sonar functional accents
SS_ORANGE = "#FF5200"
SS_ORANGE_HOVER = "#FF6D29"
SS_ORANGE_DIM = "#B83B00"
SONAR_BLUE = "#00A8E8"
SONAR_BLUE_HOVER = "#2BC0FA"

OK = "#22C55E"
WARN = "#F59E0B"
DANGER = "#EF4444"

ROLE_COLORS: dict[str, str] = {
    "master": SS_ORANGE,
    "game": "#00B4FF",
    "chatRender": "#A855F7",
    "media": "#22C55E",
    "aux": "#F59E0B",
    "chatCapture": "#FF4757",
}

ROLE_LABELS: dict[str, str] = {
    "master": "Master",
    "game": "Game",
    "chatRender": "Chat",
    "media": "Media",
    "aux": "Aux",
    "chatCapture": "Mic",
}

FONT_UI = "Inter"
FONT_MONO = "JetBrains Mono"


def ui_font(size: int = 10, bold: bool = False, mono: bool = False) -> QFont:
    """Return a clean anti-aliased UI or monospace font."""
    f = QFont(FONT_MONO if mono else FONT_UI, size)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    f.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return f


def color_alpha(hex_col: str, alpha: int) -> QColor:
    """Create a QColor with explicit 0..255 alpha from a hex string."""
    c = QColor(hex_col)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def draw_vector_icon(painter: QPainter, name: str, rect: QRectF, color: QColor) -> None:
    """Paint crisp geometric vector icons matching SteelSeries GG Sonar iconography."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cx, cy = rect.center().x(), rect.center().y()
    s = min(rect.width(), rect.height())
    pen = QPen(color, max(1.5, s * 0.1), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "logo":
        # Classic OpenSonar icon: dark frame + vivid orange square + sonar ring arc + center dot
        x0, y0, w_box, h_box = rect.x(), rect.y(), rect.width(), rect.height()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0C0F14"))
        painter.drawRoundedRect(QRectF(x0, y0, w_box, h_box), s * (28.0 / 128.0), s * (28.0 / 128.0))
        inset = s * (8.0 / 128.0)
        painter.setBrush(QColor("#FF6B1A"))
        painter.drawRoundedRect(
            QRectF(x0 + inset, y0 + inset, max(2.0, w_box - 2 * inset), max(2.0, h_box - 2 * inset)),
            s * (24.0 / 128.0),
            s * (24.0 / 128.0),
        )
        painter.setBrush(Qt.BrushStyle.NoBrush)
        wpen = QPen(QColor("#FFFFFF"), max(1.6, s * (10.0 / 128.0)), Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap)
        painter.setPen(wpen)
        r_ring = s * (34.0 / 128.0)
        painter.drawArc(QRectF(cx - r_ring, cy - r_ring, 2 * r_ring, 2 * r_ring), 0, -185 * 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        dot_r = max(1.5, s * (10.0 / 128.0))
        painter.drawEllipse(QPointF(cx, cy), dot_r, dot_r)

    elif name == "mixer":
        # Three vertical fader bars with knobs
        for i, offset_y in enumerate((-0.14, 0.15, -0.05)):
            x = cx + (i - 1) * s * 0.24
            y0, y1 = cy - s * 0.30, cy + s * 0.30
            painter.drawLine(QPointF(x, y0), QPointF(x, y1))
            ky = cy + offset_y * s
            painter.setBrush(color)
            painter.drawEllipse(QPointF(x, ky), s * 0.075, s * 0.075)
            painter.setBrush(Qt.BrushStyle.NoBrush)

    elif name in ("master", "headphones"):
        # Studio headphones arc + earcups
        r = s * 0.27
        painter.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 0, 180 * 16)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(cx - r - s * 0.04, cy - s * 0.02, s * 0.13, s * 0.24), 3, 3)
        painter.drawRoundedRect(QRectF(cx + r - s * 0.09, cy - s * 0.02, s * 0.13, s * 0.24), 3, 3)

    elif name == "game":
        # Tactical crosshair + center pip
        r = s * 0.27
        painter.drawEllipse(QPointF(cx, cy), r, r)
        for ang in (0, 90, 180, 270):
            rad = math.radians(ang)
            painter.drawLine(
                QPointF(cx + math.cos(rad) * (r * 0.65), cy + math.sin(rad) * (r * 0.65)),
                QPointF(cx + math.cos(rad) * (r * 1.28), cy + math.sin(rad) * (r * 1.28)),
            )
        painter.setBrush(color)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), s * 0.06, s * 0.06)

    elif name == "chatRender":
        # Crisp rounded chat bubble
        b = QRectF(cx - s * 0.30, cy - s * 0.25, s * 0.60, s * 0.42)
        path = QPainterPath()
        path.addRoundedRect(b, s * 0.10, s * 0.10)
        painter.drawPath(path)
        painter.drawLine(QPointF(cx - s * 0.14, cy - s * 0.05), QPointF(cx + s * 0.14, cy - s * 0.05))
        painter.drawLine(QPointF(cx - s * 0.14, cy + s * 0.06), QPointF(cx + s * 0.05, cy + s * 0.06))
        painter.drawLine(QPointF(cx - s * 0.16, b.bottom()), QPointF(cx - s * 0.22, b.bottom() + s * 0.12))
        painter.drawLine(QPointF(cx - s * 0.22, b.bottom() + s * 0.12), QPointF(cx - s * 0.02, b.bottom()))

    elif name == "media":
        # Beamed eighth notes
        painter.drawLine(QPointF(cx - s * 0.10, cy + s * 0.18), QPointF(cx - s * 0.10, cy - s * 0.22))
        painter.drawLine(QPointF(cx + s * 0.20, cy + s * 0.12), QPointF(cx + s * 0.20, cy - s * 0.28))
        painter.drawLine(QPointF(cx - s * 0.10, cy - s * 0.22), QPointF(cx + s * 0.20, cy - s * 0.28))
        painter.setBrush(color)
        painter.drawEllipse(QPointF(cx - s * 0.17, cy + s * 0.19), s * 0.09, s * 0.07)
        painter.drawEllipse(QPointF(cx + s * 0.13, cy + s * 0.13), s * 0.09, s * 0.07)

    elif name == "aux":
        # Waveform / auxiliary jack bars
        heights = (0.14, 0.28, 0.18, 0.26, 0.12)
        for i, h in enumerate(heights):
            x = cx + (i - 2) * s * 0.14
            painter.drawLine(QPointF(x, cy - s * h), QPointF(x, cy + s * h))

    elif name in ("chatCapture", "mic"):
        # Studio condenser mic capsule + stand
        cap = QRectF(cx - s * 0.11, cy - s * 0.30, s * 0.22, s * 0.34)
        painter.drawRoundedRect(cap, s * 0.11, s * 0.11)
        arc_r = s * 0.20
        painter.drawArc(QRectF(cx - arc_r, cy - s * 0.16, 2 * arc_r, 2 * arc_r), 180 * 16, 180 * 16)
        painter.drawLine(QPointF(cx, cy + s * 0.18), QPointF(cx, cy + s * 0.31))
        painter.drawLine(QPointF(cx - s * 0.14, cy + s * 0.31), QPointF(cx + s * 0.14, cy + s * 0.31))

    elif name == "stream":
        # Broadcast antenna waves
        painter.setBrush(color)
        painter.drawEllipse(QPointF(cx, cy + s * 0.05), s * 0.06, s * 0.06)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for r in (s * 0.17, s * 0.29):
            painter.drawArc(QRectF(cx - r, cy + s * 0.05 - r, 2 * r, 2 * r), 35 * 16, 110 * 16)
            painter.drawArc(QRectF(cx - r, cy + s * 0.05 - r, 2 * r, 2 * r), 215 * 16, 110 * 16)

    elif name == "backup":
        # Bidirectional failover arrows
        painter.drawLine(QPointF(cx - s * 0.26, cy - s * 0.12), QPointF(cx + s * 0.26, cy - s * 0.12))
        painter.drawLine(QPointF(cx + s * 0.14, cy - s * 0.24), QPointF(cx + s * 0.26, cy - s * 0.12))
        painter.drawLine(QPointF(cx + s * 0.14, cy), QPointF(cx + s * 0.26, cy - s * 0.12))
        painter.drawLine(QPointF(cx + s * 0.26, cy + s * 0.12), QPointF(cx - s * 0.26, cy + s * 0.12))
        painter.drawLine(QPointF(cx - s * 0.14, cy), QPointF(cx - s * 0.26, cy + s * 0.12))
        painter.drawLine(QPointF(cx - s * 0.14, cy + s * 0.24), QPointF(cx - s * 0.26, cy + s * 0.12))

    elif name == "settings":
        # Crisp gear
        r_out = s * 0.25
        r_in = s * 0.11
        painter.drawEllipse(QPointF(cx, cy), r_in, r_in)
        painter.drawEllipse(QPointF(cx, cy), r_out * 0.78, r_out * 0.78)
        for i in range(8):
            ang = math.radians(i * 45)
            painter.drawLine(
                QPointF(cx + math.cos(ang) * r_out * 0.75, cy + math.sin(ang) * r_out * 0.75),
                QPointF(cx + math.cos(ang) * r_out * 1.12, cy + math.sin(ang) * r_out * 1.12),
            )

    elif name == "mute":
        # Speaker cone + slash
        poly = QPainterPath()
        poly.moveTo(cx - s * 0.24, cy - s * 0.08)
        poly.lineTo(cx - s * 0.10, cy - s * 0.08)
        poly.lineTo(cx + s * 0.06, cy - s * 0.22)
        poly.lineTo(cx + s * 0.06, cy + s * 0.22)
        poly.lineTo(cx - s * 0.10, cy + s * 0.08)
        poly.lineTo(cx - s * 0.24, cy + s * 0.08)
        poly.closeSubpath()
        painter.drawPath(poly)
        painter.drawLine(QPointF(cx + s * 0.14, cy - s * 0.10), QPointF(cx + s * 0.30, cy + s * 0.10))
        painter.drawLine(QPointF(cx + s * 0.30, cy - s * 0.10), QPointF(cx + s * 0.14, cy + s * 0.10))

    elif name == "speaker":
        poly = QPainterPath()
        poly.moveTo(cx - s * 0.24, cy - s * 0.08)
        poly.lineTo(cx - s * 0.10, cy - s * 0.08)
        poly.lineTo(cx + s * 0.06, cy - s * 0.22)
        poly.lineTo(cx + s * 0.06, cy + s * 0.22)
        poly.lineTo(cx - s * 0.10, cy + s * 0.08)
        poly.lineTo(cx - s * 0.24, cy + s * 0.08)
        poly.closeSubpath()
        painter.drawPath(poly)
        painter.drawArc(QRectF(cx + s * 0.04, cy - s * 0.14, s * 0.18, s * 0.28), -55 * 16, 110 * 16)
        painter.drawArc(QRectF(cx + s * 0.06, cy - s * 0.24, s * 0.28, s * 0.48), -55 * 16, 110 * 16)

    elif name == "play":
        tri = QPainterPath()
        tri.moveTo(cx - s * 0.14, cy - s * 0.22)
        tri.lineTo(cx + s * 0.22, cy)
        tri.lineTo(cx - s * 0.14, cy + s * 0.22)
        tri.closeSubpath()
        painter.setBrush(color)
        painter.drawPath(tri)

    elif name == "stop":
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(cx - s * 0.16, cy - s * 0.16, s * 0.32, s * 0.32), 2, 2)

    elif name == "refresh":
        r = s * 0.24
        painter.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 30 * 16, 280 * 16)
        painter.drawLine(QPointF(cx + r * 0.65, cy - r * 0.72), QPointF(cx + r * 0.96, cy - r * 0.35))
        painter.drawLine(QPointF(cx + r * 0.96, cy - r * 0.35), QPointF(cx + r * 0.50, cy - r * 0.22))

    elif name == "power":
        r = s * 0.25
        painter.drawArc(QRectF(cx - r, cy - r, 2 * r, 2 * r), 130 * 16, 280 * 16)
        painter.drawLine(QPointF(cx, cy - s * 0.32), QPointF(cx, cy - s * 0.04))

    painter.restore()


@lru_cache(maxsize=128)
def make_icon(name: str, color: str = TEXT_PRIMARY, size: int = 20) -> QIcon:
    """Create a cached crisp QIcon from our vector painter."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    draw_vector_icon(p, name, QRectF(0, 0, size, size), QColor(color))
    p.end()
    return QIcon(pm)


def build_qss() -> str:
    """Build cohesive SteelSeries GG Sonar dark-mode QSS across all standard widgets."""
    chevron_path = Path(__file__).with_name("chevron_down.png").as_posix()
    return f"""
    QMainWindow, QDialog {{
        background-color: {BG_BASE};
        color: {TEXT_PRIMARY};
        font-family: "{FONT_UI}", "Noto Sans", sans-serif;
        font-size: 13px;
    }}
    QWidget {{
        color: {TEXT_PRIMARY};
        font-family: "{FONT_UI}", "Noto Sans", sans-serif;
    }}
    QScrollArea {{
        background-color: {BG_BASE};
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: {BG_BASE};
    }}
    QScrollBar:vertical {{
        background: {BG_BASE};
        width: 8px;
        margin: 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: {BORDER_STRONG};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #4A5367;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: {BG_BASE};
        height: 8px;
        margin: 0 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {BORDER_STRONG};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: transparent;
        width: 0px;
    }}

    QFrame#Rail {{
        background-color: {BG_RAIL};
        border-right: 1px solid {BORDER_SUBTLE};
    }}
    QFrame#TopHeader {{
        background-color: {BG_HEADER};
        border-bottom: 1px solid {BORDER_SUBTLE};
    }}
    QFrame#SubHeader {{
        background-color: {BG_HEADER};
        border-bottom: 1px solid {BORDER_SUBTLE};
    }}
    QFrame#Card {{
        background-color: {BG_CARD};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 10px;
    }}
    QFrame#InsetCard {{
        background-color: {BG_INSET};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 8px;
    }}
    QFrame#FooterBar {{
        background-color: {BG_RAIL};
        border-top: 1px solid {BORDER_SUBTLE};
    }}

    QPushButton {{
        background-color: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 6px 12px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {BG_HOVER};
        border-color: #4A5368;
    }}
    QPushButton:pressed {{
        background-color: {BG_INSET};
    }}
    QPushButton:disabled {{
        background-color: {BG_INSET};
        color: {TEXT_MUTED};
        border-color: {BORDER_SUBTLE};
    }}

    QPushButton#AccentBtn {{
        background-color: {SS_ORANGE};
        color: #FFFFFF;
        border: 1px solid {SS_ORANGE};
        font-weight: 700;
    }}
    QPushButton#AccentBtn:hover {{
        background-color: {SS_ORANGE_HOVER};
        border-color: {SS_ORANGE_HOVER};
    }}
    QPushButton#AccentBtn:pressed {{
        background-color: {SS_ORANGE_DIM};
    }}

    QPushButton#BlueBtn {{
        background-color: {SONAR_BLUE};
        color: #08121B;
        border: 1px solid {SONAR_BLUE};
        font-weight: 700;
    }}
    QPushButton#BlueBtn:hover {{
        background-color: {SONAR_BLUE_HOVER};
        border-color: {SONAR_BLUE_HOVER};
    }}

    QPushButton#DangerBtn {{
        background-color: #7F1D1D;
        color: #FEE2E2;
        border: 1px solid #991B1B;
    }}
    QPushButton#DangerBtn:hover {{
        background-color: #991B1B;
    }}

    QPushButton#GhostBtn {{
        background-color: transparent;
        color: {TEXT_SECONDARY};
        border: 1px solid transparent;
    }}
    QPushButton#GhostBtn:hover {{
        background-color: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border-color: {BORDER_SUBTLE};
    }}

    QComboBox {{
        background-color: {BG_INSET};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 5px 10px;
        font-size: 12px;
        min-height: 20px;
    }}
    QComboBox:hover {{
        border-color: #4E586E;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding;
        subcontrol-position: top right;
        width: 22px;
        border-left: 1px solid {BORDER_SUBTLE};
        background: transparent;
    }}
    QComboBox::down-arrow {{
        image: url("{chevron_path}");
        width: 11px;
        height: 11px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {BG_CARD};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        selection-background-color: {SONAR_BLUE};
        selection-color: #09131C;
        outline: 0;
        padding: 4px;
    }}

    QLineEdit {{
        background-color: {BG_INSET};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 7px 10px;
        font-size: 13px;
        selection-background-color: {SONAR_BLUE};
    }}
    QLineEdit:focus {{
        border-color: {SONAR_BLUE};
    }}

    QListWidget {{
        background-color: {BG_INSET};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_SUBTLE};
        border-radius: 8px;
        padding: 4px;
        outline: 0;
    }}
    QListWidget::item {{
        padding: 8px 10px;
        border-radius: 6px;
        margin: 1px 0;
    }}
    QListWidget::item:hover {{
        background-color: {BG_ELEVATED};
    }}
    QListWidget::item:selected {{
        background-color: rgba(0, 168, 232, 0.22);
        border: 1px solid {SONAR_BLUE};
        color: {TEXT_PRIMARY};
    }}

    QToolTip {{
        background-color: {BG_ELEVATED};
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 5px;
        padding: 4px 8px;
        font-size: 11px;
    }}
    """
