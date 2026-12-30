"""gui/style.py — the Mark LVII look: type, colour mixing, shapes, button styles.

Everything visual that more than one panel needs lives here, so the HUD has
one voice instead of forty slightly different ones.

Type. No font files ship with the app, and none are downloaded: each role
names a list of families and Qt takes the first one the system has. Windows
has Bahnschrift, a DIN-style face that suits a HUD; macOS and Linux fall
through to their own sans. Numbers use a monospace so they do not jitter
while they change.

Colour. Stylesheets only ever use the palette's own hex values, because the
live re-theme (theme.retheme_all_widgets) works by replacing those exact
strings. Anything mixed or translucent is painted, and painting reads the
palette at paint time, so it re-themes for free.
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF
from PyQt6.QtGui import QColor, QFont, QPainterPath, QPolygonF

from gui.theme import C

def _display_families() -> list[str]:
    import platform
    if platform.system() == "Darwin":
        return ["SF Pro Display", "Helvetica Neue", "Helvetica", "Arial"]
    if platform.system() == "Windows":
        return ["Bahnschrift", "Segoe UI", "Arial"]
    return ["Noto Sans", "DejaVu Sans", "Helvetica Neue"]


DISPLAY_FAMILIES = _display_families()
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "DejaVu Sans Mono",
                 "Courier New"]
DISPLAY_CSS = ", ".join(f"'{name}'" for name in DISPLAY_FAMILIES) + ", sans-serif"
MONO_CSS = "'Cascadia Mono', 'Consolas', 'SF Mono', 'Menlo', 'DejaVu Sans Mono', monospace"


def _apply_weight(f: QFont, weight) -> None:
    if weight is None:
        return
    try:
        if int(getattr(weight, "value", weight)) < 0:
            return
    except (TypeError, ValueError):
        return
    f.setWeight(weight)


def hud_font(size: float, weight=None, italic: bool = False) -> QFont:
    """The display face at a point size — the drop-in for the old
    QFont("Courier New", size, weight). One point larger, because Courier
    New's letters are wide and light and the same size reads bigger."""
    f = QFont()
    f.setFamilies(DISPLAY_FAMILIES)
    f.setPointSizeF(float(size) + 1.0)
    _apply_weight(f, weight)
    f.setItalic(bool(italic))
    return f


def mono_font(size: float, weight=None) -> QFont:
    """A monospace at a point size, for keys, codes and columns of figures."""
    f = QFont()
    f.setFamilies(MONO_FAMILIES)
    f.setPointSizeF(float(size))
    _apply_weight(f, weight)
    return f


def px_font(px: float, weight=QFont.Weight.Normal, mono: bool = False,
            spacing: float = 0.0) -> QFont:
    """A face at a pixel size, for painted widgets that lay text out by pixel."""
    f = QFont()
    f.setFamilies(MONO_FAMILIES if mono else DISPLAY_FAMILIES)
    f.setPixelSize(max(1, int(px)))
    _apply_weight(f, weight)
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, float(spacing))
    return f


def blend(col, a: float, base=None) -> QColor:
    """`col` mixed onto the background (or `base`) by `a` — opaque, so it is
    drawn on the raster engine's fast path."""
    col, bg = QColor(col), QColor(base if base is not None else C.BG)
    k = max(0.0, min(1.0, float(a)))
    return QColor(int(bg.red() + (col.red() - bg.red()) * k),
                  int(bg.green() + (col.green() - bg.green()) * k),
                  int(bg.blue() + (col.blue() - bg.blue()) * k))


def with_alpha(col, a: float) -> QColor:
    c = QColor(col)
    c.setAlphaF(max(0.0, min(1.0, float(a))))
    return c


def chamfer(r: QRectF, cut: float, corners=("tl", "br")) -> QPolygonF:
    """The HUD's panel shape. Mochi's look is soft, so every corner is rounded;
    `corners` is accepted for the callers that once cut only some of them."""
    rad = min(max(float(cut) * 1.6, 10.0), r.width() / 2, r.height() / 2)
    path = QPainterPath()
    path.addRoundedRect(r, rad, rad)
    return path.toFillPolygon()


def soft_path(points, rad: float = 14.0, closed: bool = False) -> QPainterPath:
    """A line through `points` with every bend rounded."""
    pts = [QPointF(q) for q in points]
    n = len(pts)

    def toward(a, b):
        d = math.hypot(b.x() - a.x(), b.y() - a.y())
        k = min(rad, d / 2) / d if d else 0.0
        return QPointF(a.x() + (b.x() - a.x()) * k, a.y() + (b.y() - a.y()) * k)

    path = QPainterPath(toward(pts[0], pts[1]) if closed else pts[0])
    for i in (list(range(1, n)) + [0] if closed else range(1, n - 1)):
        path.lineTo(toward(pts[i], pts[i - 1]))
        path.quadTo(pts[i], toward(pts[i], pts[(i + 1) % n]))
    if closed:
        path.closeSubpath()
    else:
        path.lineTo(pts[-1])
    return path


def btn_css(kind: str = "dim", align: str = "left") -> str:
    """Stylesheet for a drawer/panel button.

    kind: "primary" (the main action), "dim" (ordinary), "on" / "off" (a switch),
    "choice" (one of two equal options — neither reads as disabled)."""
    pad = "padding: 0 10px;" if align == "left" else "padding: 0 6px;"
    base = f"text-align: {align}; {pad} border-radius: 10px;"
    if kind == "primary":
        return f"""
            QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-left: 1px solid {C.PRI}; {base} }}
            QPushButton:hover {{ border-color: {C.PRI}; color: {C.WHITE}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""
    if kind == "on":
        return f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.GREEN};
                border: 1px solid {C.GREEN_D}; border-left: 1px solid {C.GREEN}; {base} }}
            QPushButton:hover {{ border-color: {C.GREEN}; }}
            QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""
    if kind == "choice":
        return f"""
            QPushButton {{ background: {C.PANEL2}; color: {C.PRI};
                border: 1px solid {C.BORDER_A}; border-left: 1px solid {C.PRI_DIM}; {base} }}
            QPushButton:hover {{ color: {C.WHITE}; border-color: {C.BORDER_B}; }}"""
    # "dim" and "off"
    return f"""
        QPushButton {{ background: {C.PANEL}; color: {C.TEXT_MED if kind == 'dim' else C.TEXT_DIM};
            border: 1px solid {C.BORDER}; border-left: 1px solid {C.BORDER_A}; {base} }}
        QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B};
            border-left: 1px solid {C.PRI_DIM}; }}
        QPushButton:disabled {{ color: {C.TEXT_DIM}; border-color: {C.BORDER}; }}"""


def scroll_css() -> str:
    return f"""
        QScrollBar:vertical {{ background: transparent; width: 6px; border: none; margin: 2px 0; }}
        QScrollBar::handle:vertical {{ background: {C.BORDER_B}; min-height: 20px; border-radius: 3px; }}
        QScrollBar::handle:vertical:hover {{ background: {C.PRI_DIM}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: none; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        QScrollBar:horizontal {{ height: 0; }}"""
