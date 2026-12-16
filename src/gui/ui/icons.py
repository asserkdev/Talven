"""Bundled Lucide vector icons rendered offline as tinted QIcons/pixmaps.

All SVGs live in ``assets/icons/`` with ``currentColor`` strokes so the same
asset adapts to every theme.  Nothing is fetched from the network.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

ICON_DIR = Path(__file__).resolve().parents[3] / "assets" / "icons"


def icon_names() -> Tuple[str, ...]:
    try:
        return tuple(sorted(path.stem for path in ICON_DIR.glob("*.svg")))
    except OSError:
        return ()


def _svg_bytes(name: str, color: str) -> Optional[bytes]:
    path = ICON_DIR / f"{name}.svg"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    return text.replace("currentColor", color or "#ffffff").encode("utf-8")


@lru_cache(maxsize=512)
def _render(name: str, color: str, size: int, dpr: int = 2) -> QPixmap:
    data = _svg_bytes(name, color)
    pixmap = QPixmap(size * dpr, size * dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    if not data:
        return pixmap
    renderer = QSvgRenderer(QByteArray(data))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter, QRectF(0, 0, size * dpr, size * dpr))
    painter.end()
    pixmap.setDevicePixelRatio(float(dpr))
    return pixmap


def icon(name: str, color: str = "#eef2fb", size: int = 18) -> QIcon:
    """Return a tinted QIcon from the bundled set (empty icon if missing)."""
    result = QIcon()
    for state_color, mode in (
        (color, QIcon.Mode.Normal),
        (color, QIcon.Mode.Active),
        (color, QIcon.Mode.Selected),
    ):
        result.addPixmap(_render(name, state_color, size), mode, QIcon.State.Off)
    muted = QColor(color)
    muted.setAlpha(105)
    result.addPixmap(
        _render(name, muted.name(QColor.NameFormat.HexArgb), size),
        QIcon.Mode.Disabled, QIcon.State.Off,
    )
    return result


def pixmap(name: str, color: str = "#eef2fb", size: int = 18) -> QPixmap:
    return _render(name, color, size)


# Semantic aliases map controller concepts to icon files.
ALIASES: Dict[str, str] = {
    "chat": "message-square",
    "artifacts": "package",
    "models": "box",
    "tasks": "list-checks",
    "projects": "folder",
    "memory": "brain",
    "agents": "bot",
    "tools": "wrench",
    "health": "heart-pulse",
    "activity": "activity",
    "workspace": "layers",
    "settings": "settings",
    "home": "home",
    "inspector": "panel-right",
    "sidebar": "panel-left",
    "stop": "square",
    "logo": "sparkles",
}


def semantic_icon(name: str, color: str = "#eef2fb", size: int = 18) -> QIcon:
    return icon(ALIASES.get(name, name), color=color, size=size)
