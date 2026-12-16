"""SteelSeries GG Sonar dark design system, QPainter vector icon generator, and QSS theme."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

# SteelSeries GG / Sonar layered obsidian-indigo palette
BG_RAIL = "#0B0D14"
BG_BASE = "#11131C"
BG_HEADER = "#161925"
BG_CARD = "#1B1F2E"
BG_INSET = "#131622"
BG_ELEVATED = "#24293B"
BG_HOVER = "#2D344A"

BORDER_SUBTLE = "#262C40"
BORDER_STRONG = "#363E57"

TEXT_PRIMARY = "#F3F5FA"
TEXT_SECONDARY = "#A4AEC4"
TEXT_MUTED = "#6E7891"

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

ROLE_GRADIENTS: dict[str, tuple[str, str]] = {
    "master": ("#FF1E7A", "#FF9A00"),
    "game": ("#00C6FF", "#3B82F6"),
    "chatRender": ("#9333EA", "#EC4899"),
    "media": ("#10B981", "#06B6D4"),
    "aux": ("#F59E0B", "#FF5E2B"),
    "chatCapture": ("#FF2E63", "#FF6B35"),
    "settings": ("#00B4FF", "#6366F1"),
    "unassigned": ("#64748B", "#475569"),
}


def qss_gradient(c1: str, c2: str, horizontal: bool = True, mid: str | None = None) -> str:
    """Build a Qt QSS qlineargradient expression from two or three color stops."""
    coords = "x1:0, y1:0, x2:1, y2:0" if horizontal else "x1:0, y1:0, x2:0, y2:1"
    if mid:
        return f"qlineargradient({coords}, stop:0 {c1}, stop:0.5 {mid}, stop:1 {c2})"
    return f"qlineargradient({coords}, stop:0 {c1}, stop:1 {c2})"


def best_text_on_gradient(c1: str, c2: str) -> str:
    """Return high-contrast text hex (#091018 or #FFFFFF) for a two-stop gradient background."""
    def _lum(hex_col: str) -> float:
        qc = QColor(hex_col)
        if not qc.isValid():
            return 0.5
        vals = []
        for comp in (qc.redF(), qc.greenF(), qc.blueF()):
            vals.append(comp / 12.92 if comp <= 0.03928 else ((comp + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    avg_lum = 0.5 * (_lum(c1) + _lum(c2))
    return "#091018" if avg_lum >= 0.34 else "#FFFFFF"


def role_gradient_pair(role_key: str, fallback: str | None = None) -> tuple[str, str]:
    """Return the (start, end) hex pair for a role or derive one from a fallback accent."""
    if role_key in ROLE_GRADIENTS:
        return ROLE_GRADIENTS[role_key]
    if fallback:
        for rk, col in ROLE_COLORS.items():
            if col.lower() == fallback.lower() and rk in ROLE_GRADIENTS:
                return ROLE_GRADIENTS[rk]
        c_end = QColor(fallback).lighter(118).name()
        return fallback, c_end
    return ROLE_GRADIENTS["master"]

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
        logo_rect = QRectF(x0 + inset, y0 + inset, max(2.0, w_box - 2 * inset), max(2.0, h_box - 2 * inset))
        logo_grad = QLinearGradient(logo_rect.topLeft(), logo_rect.bottomRight())
        logo_grad.setColorAt(0.0, QColor("#FF1E7A"))
        logo_grad.setColorAt(0.52, QColor("#FF6B1A"))
        logo_grad.setColorAt(1.0, QColor("#FFA800"))
        painter.setBrush(logo_grad)
        painter.drawRoundedRect(
            logo_rect,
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
    """Build cohesive SteelSeries GG Sonar dark-mode gradient QSS across all standard widgets."""
    chevron_path = Path(__file__).with_name("chevron_down.png").as_posix()
    return f"""
    QMainWindow, QDialog {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10121B, stop:0.5 #141824, stop:1 #0F121A);
        color: {TEXT_PRIMARY};
        font-family: "{FONT_UI}", "Noto Sans", sans-serif;
        font-size: 13px;
    }}
    QWidget {{
        color: {TEXT_PRIMARY};
        font-family: "{FONT_UI}", "Noto Sans", sans-serif;
    }}
    QScrollArea {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10121B, stop:0.5 #141824, stop:1 #0F121A);
        border: none;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #10121B, stop:0.5 #141824, stop:1 #0F121A);
    }}
    QScrollBar:vertical {{
        background: {BG_BASE};
        width: 8px;
        margin: 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3A435E, stop:1 #4E5A7D);
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #4A5577, stop:1 #61709B);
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
        background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3A435E, stop:1 #4E5A7D);
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: transparent;
        width: 0px;
    }}

    QFrame#Rail {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0A0C13, stop:1 #111522);
        border-right: 1px solid #242A3D;
    }}
    QFrame#TopHeader {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #141825, stop:0.5 #1A1E2E, stop:1 #151926);
        border-bottom: 1px solid #272E44;
    }}
    QFrame#SubHeader {{
        background-color: {BG_HEADER};
        border-bottom: 1px solid {BORDER_SUBTLE};
    }}
    QFrame#Card {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1F2436, stop:1 #171B28);
        border: 1px solid #2A3147;
        border-radius: 11px;
    }}
    QFrame#InsetCard {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #121520, stop:1 #161A27);
        border: 1px solid #23293D;
        border-radius: 8px;
    }}
    QFrame#FooterBar {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0D1018, stop:1 #131724);
        border-top: 1px solid #242A3D;
    }}

    QPushButton {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #272D41, stop:1 #1F2435);
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 6px 12px;
        font-size: 12px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #323A54, stop:1 #272E44);
        border-color: #4D597A;
    }}
    QPushButton:pressed {{
        background-color: #171B28;
    }}
    QPushButton:disabled {{
        background-color: {BG_INSET};
        color: {TEXT_MUTED};
        border-color: {BORDER_SUBTLE};
    }}

    QPushButton#AccentBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #FF1E7A, stop:0.52 #FF5E2B, stop:1 #FF9A00);
        color: #FFFFFF;
        border: 1px solid #FF6D38;
        font-weight: 700;
    }}
    QPushButton#AccentBtn:hover {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #FF388B, stop:0.52 #FF7245, stop:1 #FFAB1F);
        border-color: #FF8E5C;
    }}
    QPushButton#AccentBtn:pressed {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #D41463, stop:0.52 #D9481C, stop:1 #D97E00);
    }}

    QPushButton#BlueBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #00B4FF, stop:1 #4F46E5);
        color: #FFFFFF;
        border: 1px solid #38BDF8;
        font-weight: 700;
    }}
    QPushButton#BlueBtn:hover {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #29C3FF, stop:1 #6366F1);
        border-color: #7DD3FC;
    }}

    QPushButton#DangerBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #991B1B, stop:1 #E11D48);
        color: #FFF1F2;
        border: 1px solid #F43F5E;
    }}
    QPushButton#DangerBtn:hover {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #B91C1C, stop:1 #F43F5E);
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
        background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #141825, stop:1 #181D2C);
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        border-radius: 6px;
        padding: 5px 10px;
        font-size: 12px;
        min-height: 20px;
    }}
    QComboBox:hover {{
        border-color: #4F5B7A;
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
        background-color: #1C2131;
        color: {TEXT_PRIMARY};
        border: 1px solid {BORDER_STRONG};
        selection-background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #00B4FF, stop:1 #6366F1);
        selection-color: #FFFFFF;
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
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(0, 180, 255, 0.24), stop:1 rgba(139, 92, 246, 0.22));
        border: 1px solid #38BDF8;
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
