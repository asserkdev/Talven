"""Shared Qt motion system for the Talven interface.

Design rules:
* short durations (90-320 ms), one easing language, no blocking sleeps;
* animation is opt-out through the Reduce Motion setting;
* every animation is local to the affected widget (no global mouse loop);
* loading spinners paint on a timer that only runs while genuinely busy;
* animated state always has a text/accessible equivalent.
"""
from __future__ import annotations

import itertools
import math
import weakref
from typing import Callable, Optional

from PyQt6 import sip
from PyQt6.QtCore import (
    QEasingCurve, QPoint, QPointF, QRect, QSize, Qt, QTimer, QVariantAnimation,
)
from PyQt6.QtGui import (
    QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QTransform,
)
from PyQt6.QtWidgets import (
    QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QToolButton, QWidget,
)

from . import icons
from .tokens import EASING, MOTION

_REDUCE_MOTION = False


def set_reduce_motion(value: bool) -> None:
    global _REDUCE_MOTION
    _REDUCE_MOTION = bool(value)


def reduce_motion() -> bool:
    return _REDUCE_MOTION


def duration(kind: str = "fast") -> int:
    return 0 if _REDUCE_MOTION else int(MOTION.get(kind, MOTION["fast"]))


def easing(name: str = "standard") -> QEasingCurve:
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    points = EASING.get(name, EASING["standard"])
    curve.addCubicBezierSegment(
        QPointF(*points[:2]), QPointF(*points[2:]), QPointF(1.0, 1.0))
    return curve


_ANIM_KEYS = itertools.count(1)
_RUNNING_ANIMS: dict[int, QVariantAnimation] = {}


def _drop_animation(key: int, widget_ref: "weakref.ref") -> None:
    """Release a finished animation outside its own signal emission."""
    anim = _RUNNING_ANIMS.pop(key, None)
    if anim is None:
        return
    owner = widget_ref()
    if owner is not None:
        try:
            if not sip.isdeleted(owner):
                running = getattr(owner, "_talven_anims", None)
                if isinstance(running, dict):
                    running.pop(key, None)
                if getattr(owner, "_talven_anim", None) is anim:
                    owner._talven_anim = None
        except Exception:
            pass
    # Dropping the last Python reference outside the animation's own
    # valueChanged/finished emission avoids re-entrant C++ deletion.
    anim = None


def _run(widget: QWidget, start: float, end: float, ms: int,
         on_value: Callable[[float], None],
         on_done: Optional[Callable[[], None]] = None,
         curve: str = "standard") -> Optional[QVariantAnimation]:
    if widget is None:
        return None
    if _REDUCE_MOTION or ms <= 0:
        on_value(float(end))
        if on_done:
            on_done()
        return None

    # Parentless + Python-owned keeps lifetime deterministic; the module
    # registry keeps it alive until the queued cleanup after `finished`.
    anim = QVariantAnimation()
    anim.setStartValue(float(start))
    anim.setEndValue(float(end))
    anim.setDuration(int(ms))
    anim.setEasingCurve(easing(curve))
    ref = weakref.ref(widget)
    key = next(_ANIM_KEYS)

    def _deleted(fn) -> bool:
        target = getattr(fn, "__self__", None)
        if target is None:
            return False
        try:
            return bool(sip.isdeleted(target))
        except Exception:
            return True

    def _value_changed(value):
        owner = ref()
        if owner is None:
            return
        try:
            if sip.isdeleted(owner):
                return
        except Exception:
            return
        # The owning widget can outlive a bound C++ helper (for example an
        # opacity effect that was replaced while an older fade still ticked).
        if _deleted(on_value):
            return
        try:
            on_value(float(value))
        except RuntimeError:
            pass

    def _finished():
        owner = ref()
        if owner is not None:
            try:
                owner_deleted = sip.isdeleted(owner)
            except Exception:
                owner_deleted = True
        else:
            owner_deleted = True
        if not owner_deleted and on_done is not None and not _deleted(on_done):
            try:
                on_done()
            except RuntimeError:
                pass
        QTimer.singleShot(0, lambda k=key, r=ref: _drop_animation(k, r))

    anim.valueChanged.connect(_value_changed)
    anim.finished.connect(_finished)
    _RUNNING_ANIMS[key] = anim
    try:
        running = getattr(widget, "_talven_anims", None)
        if not isinstance(running, dict):
            running = {}
            widget._talven_anims = running
        running[key] = anim
        widget._talven_anim = anim  # latest animation (compatibility/inspection)
    except Exception:
        pass
    anim.start()
    return anim


def apply_icon(button, name: str, color: str, size: int = 18) -> None:
    button.setIcon(icons.semantic_icon(name, color=color, size=size))
    button.setIconSize(QSize(size, size))


class _AnimatedBase:
    """Hover lift + press scale shared by Talven buttons."""

    def _init_motion(self, accent: str = "#5b8cff", glow: bool = True) -> None:
        self._accent = accent
        self._hover_value = 0.0
        self._scale = 1.0
        self._glow_enabled = glow
        self._shadow = None
        if glow:
            self._shadow = QGraphicsDropShadowEffect(self)
            self._shadow.setBlurRadius(0.0)
            self._shadow.setOffset(0, 0)
            color = QColor(accent)
            color.setAlpha(0)
            self._shadow.setColor(color)
            self.setGraphicsEffect(self._shadow)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def enterEvent(self, event):  # noqa: N802 (Qt API)
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        self._animate_scale(0.965)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._animate_scale(1.0)
        super().mouseReleaseEvent(event)

    def _animate_hover(self, target: float) -> None:
        if _REDUCE_MOTION or self._shadow is None:
            return
        start = self._hover_value

        def update(value: float) -> None:
            if sip.isdeleted(self) or self._shadow is None or sip.isdeleted(self._shadow):
                return
            self._hover_value = value
            self._shadow.setBlurRadius(max(0.0, 16.0 * value))
            self._shadow.setOffset(0, 2.0 * value)
            color = QColor(self._accent)
            color.setAlpha(int(70 * value))
            self._shadow.setColor(color)

        _run(self, start, target, MOTION["fast"], update)

    def _animate_scale(self, target: float) -> None:
        if _REDUCE_MOTION:
            self._scale = target
            self.update()
            return
        start = self._scale

        def update(value: float) -> None:
            self._scale = value
            self.update()

        _run(self, start, target, MOTION["micro"], update)

    def paintEvent(self, event):  # noqa: N802
        if abs(self._scale - 1.0) < 0.001:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        center = self.rect().center()
        painter.translate(center)
        painter.scale(self._scale, self._scale)
        painter.translate(-center)
        super().paintEvent(event)
        painter.end()


class AnimatedButton(_AnimatedBase, QPushButton):
    def __init__(self, text: str = "", parent=None, *, accent: str = "#5b8cff",
                 glow: bool = True) -> None:
        super().__init__(text, parent)
        self._init_motion(accent, glow)


class AnimatedToolButton(_AnimatedBase, QToolButton):
    def __init__(self, text: str = "", parent=None, *, accent: str = "#5b8cff",
                 glow: bool = True) -> None:
        super().__init__(parent)
        self.setText(text)
        self._init_motion(accent, glow)


class IconButton(AnimatedButton):
    """Icon-first button that paints its own vector icon and can spin it."""

    def __init__(self, name: str, parent=None, *, color: str = "#eef2fb",
                 size: int = 18, accent: str = "#5b8cff",
                 tooltip: str = "", spin: bool = False) -> None:
        super().__init__("", parent, accent=accent, glow=True)
        self._icon_name = name
        self._icon_color = color
        self._icon_size = int(size)
        self._angle = 0.0
        self._spin = bool(spin)
        self.setFixedSize(int(size + 16), int(size + 16))
        if tooltip:
            self.setToolTip(tooltip)
            self.setAccessibleName(tooltip)
        self.clicked.connect(self._maybe_spin)

    def set_icon(self, name: str, color: Optional[str] = None, size: Optional[int] = None) -> None:
        self._icon_name = name
        if color:
            self._icon_color = color
        if size:
            self._icon_size = int(size)
        self.update()

    def set_color(self, color: str) -> None:
        self._icon_color = color
        self.update()

    def _maybe_spin(self) -> None:
        if not self._spin or _REDUCE_MOTION:
            return

        def update(value: float) -> None:
            if sip.isdeleted(self):
                return
            self._angle = value
            self.update()

        _run(self, 0.0, 360.0, MOTION["slow"], update, curve="entrance")

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        center = self.rect().center()
        painter.translate(center)
        painter.rotate(self._angle)
        pix = icons.pixmap(self._icon_name, self._icon_color, self._icon_size)
        offset = pix.width() // max(1, int(pix.devicePixelRatio()))
        painter.drawPixmap(int(-offset / 2), int(-offset / 2), pix)
        painter.end()


class LogoButton(QWidget):
    """Talven mark: hover response, click spins, and then navigates home."""

    def __init__(self, logo_path=None, parent=None) -> None:
        super().__init__(parent)
        self._logo = QPixmap(str(logo_path)) if logo_path else QPixmap()
        self._angle = 0.0
        self._hover = 0.0
        self.setFixedSize(40, 40)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Talven home")
        self.setAccessibleName("Talven home")
        self.clicked: list[Callable[[], None]] = []

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if not _REDUCE_MOTION:
                def update(value: float) -> None:
                    if sip.isdeleted(self):
                        return
                    self._angle = value
                    self.update()

                _run(self, 0.0, 360.0, MOTION["slow"], update, curve="entrance")
            for callback in list(self.clicked):
                try:
                    callback()
                except Exception:
                    pass
        super().mousePressEvent(event)

    def enterEvent(self, event):  # noqa: N802
        if not _REDUCE_MOTION:
            _run(self, self._hover, 1.0, MOTION["fast"],
                 lambda value: setattr(self, "_hover", value) or self.update())
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        if not _REDUCE_MOTION:
            _run(self, self._hover, 0.0, MOTION["fast"],
                 lambda value: setattr(self, "_hover", value) or self.update())
        super().leaveEvent(event)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = self.rect().adjusted(3, 3, -3, -3)
        center = rect.center()
        painter.translate(center)
        painter.rotate(self._angle)
        painter.translate(-center)
        if not self._logo.isNull():
            scaled = self._logo.scaled(
                rect.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(rect.center() - scaled.rect().center(), scaled)
        else:
            # Original vector fallback mark: an aurora ring with a notch.
            pen = QPen(QColor("#5b8cff"), 2.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(rect.adjusted(2, 2, -2, -2), 40 * 16, 290 * 16)
            pen.setColor(QColor("#8fb0ff"))
            painter.setPen(pen)
            painter.drawArc(rect.adjusted(8, 8, -8, -8), 200 * 16, 110 * 16)
            painter.setBrush(QColor("#eef2fb"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(rect.center()), 2.2, 2.2)
        painter.end()


class Spinner(QWidget):
    """Polished ring spinner that only animates while busy."""

    def __init__(self, parent=None, *, size: int = 20, color: str = "#5b8cff") -> None:
        super().__init__(parent)
        self._angle = 0.0
        self._busy = False
        self._color = color
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.setAccessibleName("Working")

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def start(self) -> None:
        self._busy = True
        if not _REDUCE_MOTION:
            self._timer.start()
        self.update()

    def stop(self) -> None:
        self._busy = False
        self._timer.stop()
        self.update()

    def is_busy(self) -> bool:
        return self._busy

    def _tick(self) -> None:
        self._angle = (self._angle + 9.0) % 360.0
        self.update()

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(2, 2, -2, -2)
        track = QColor(self._color)
        track.setAlpha(45)
        pen = QPen(track, 2.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 0, 360 * 16)
        if self._busy:
            pen.setColor(QColor(self._color))
            painter.setPen(pen)
            painter.drawArc(rect, int(-self._angle * 16), 105 * 16)
        painter.end()


class LoadingIndicator(QWidget):
    """Spinner + truthful status text (Thinking, Reading files, Writing...)."""

    def __init__(self, parent=None, *, accent: str = "#5b8cff") -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.spinner = Spinner(self, size=18, color=accent)
        layout.addWidget(self.spinner)
        self.label = QLabel("Thinking")
        self.label.setObjectName("Subtle")
        layout.addWidget(self.label)
        layout.addStretch()
        self.hide()

    def start(self, text: str = "Thinking") -> None:
        self.label.setText(text or "Thinking")
        self.spinner.start()
        self.show()

    def set_status(self, text: str) -> None:
        if text:
            self.label.setText(str(text)[:120])
        self.show()

    def stop(self) -> None:
        self.spinner.stop()
        self.hide()


def fade_in(widget: QWidget, ms: Optional[int] = None) -> None:
    if widget is None:
        return
    if _REDUCE_MOTION:
        return
    from PyQt6.QtWidgets import QGraphicsOpacityEffect
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    effect.setOpacity(0.0)
    _run(widget, 0.0, 1.0, ms or MOTION["medium"],
         effect.setOpacity,
         on_done=lambda: widget.setGraphicsEffect(None))


def slide_in(widget: QWidget, *, direction: str = "right", ms: Optional[int] = None,
             on_done: Optional[Callable[[], None]] = None) -> None:
    if widget is None:
        return
    parent = widget.parentWidget()
    if parent is None:
        if on_done:
            on_done()
        return
    end = widget.geometry()
    if direction == "right":
        start = QRect(parent.width() + 8, end.y(), end.width(), end.height())
    elif direction == "left":
        start = QRect(-end.width() - 8, end.y(), end.width(), end.height())
    else:
        start = QRect(end.x(), parent.height() + 8, end.width(), end.height())
    if _REDUCE_MOTION:
        widget.setGeometry(end)
        if on_done:
            on_done()
        return
    widget.setGeometry(start)
    widget.show()

    def update(value: float) -> None:
        x = int(start.x() + (end.x() - start.x()) * value)
        y = int(start.y() + (end.y() - start.y()) * value)
        widget.move(x, y)

    _run(widget, 0.0, 1.0, ms or MOTION["slow"], update, on_done=on_done,
         curve="entrance")


def slide_out(widget: QWidget, *, direction: str = "right", ms: Optional[int] = None,
              on_done: Optional[Callable[[], None]] = None) -> None:
    if widget is None:
        return
    parent = widget.parentWidget()
    if parent is None:
        if on_done:
            on_done()
        return
    start = widget.geometry()
    if direction == "right":
        end = QRect(parent.width() + 8, start.y(), start.width(), start.height())
    else:
        end = QRect(-start.width() - 8, start.y(), start.width(), start.height())
    if _REDUCE_MOTION:
        widget.hide()
        if on_done:
            on_done()
        return

    def update(value: float) -> None:
        x = int(start.x() + (end.x() - start.x()) * value)
        widget.move(x, start.y())

    def finish() -> None:
        widget.hide()
        widget.setGeometry(start)
        if on_done:
            on_done()

    _run(widget, 0.0, 1.0, ms or MOTION["medium"], update, on_done=finish,
         curve="exit")


def animate_width(widget: QWidget, start: int, end: int,
                  on_done: Optional[Callable[[], None]] = None,
                  ms: Optional[int] = None) -> None:
    if widget is None:
        return
    if _REDUCE_MOTION:
        widget.setFixedWidth(end)
        if on_done:
            on_done()
        return

    def update(value: float) -> None:
        widget.setFixedWidth(int(start + (end - start) * value))

    _run(widget, 0.0, 1.0, ms or MOTION["medium"], update, on_done=on_done)


class Toast(QWidget):
    """Animated, readable notification used by the whole app."""

    def __init__(self, parent, text: str, kind: str = "normal",
                 animated: bool = True, duration_ms: int = 4000) -> None:
        super().__init__(parent)
        from PyQt6.QtWidgets import QGraphicsOpacityEffect, QVBoxLayout
        self.kind = kind
        self.setObjectName("Toast")
        self.setProperty("kind", kind)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 14, 10)
        layout.setSpacing(9)
        icon_name = {"error": "circle-alert", "success": "circle-check",
                     "warning": "alert-triangle"}.get(kind, "info")
        color = {"error": "#ff6470", "success": "#35d08b",
                 "warning": "#f0b24a"}.get(kind, "#8fb0ff")
        mark = QLabel()
        mark.setPixmap(icons.pixmap(icon_name, color, 17))
        layout.addWidget(mark)
        label = QLabel(str(text))
        label.setWordWrap(True)
        label.setMaximumWidth(360)
        layout.addWidget(label, 1)
        self.setFixedWidth(min(430, max(230, label.sizeHint().width() + 62)))
        self.adjustSize()
        self._duration = max(800, int(duration_ms))
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self._animated = bool(animated) and not _REDUCE_MOTION
        self._target_pos: Optional[QPoint] = None
        self.show()
        self.raise_()
        self._place()
        if self._animated:
            self._effect.setOpacity(0.0)
            _run(self, 0.0, 1.0, MOTION["toast"], self._effect.setOpacity,
                 curve="entrance")
            start_y = self.y() - 10
            end_y = self.y()

            def move(value: float) -> None:
                self.move(self.x(), int(start_y + (end_y - start_y) * value))

            _run(self, 0.0, 1.0, MOTION["toast"], move, curve="entrance")
        QTimer.singleShot(self._duration, self._dismiss)

    def _place(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        margin = 22
        x = max(margin, parent.width() - self.width() - margin)
        y = max(margin, parent.height() - self.height() - margin - 14)
        self.move(x, y)

    def _dismiss(self) -> None:
        if self._animated:
            _run(self, 1.0, 0.0, MOTION["fast"], self._effect.setOpacity,
                 on_done=self.deleteLater, curve="exit")
        else:
            self.deleteLater()


def draw_ring(painter: QPainter, rect: QRect, color: str, start: float,
              span: float = 300.0, width: float = 2.5) -> None:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawArc(rect, int(start * 16), int(span * 16))
