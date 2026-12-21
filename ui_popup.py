"""PySide6 popup overlay for Voice Launcher.

All widgets live on the Qt main thread. ``PopupBridge`` exposes thread-safe
Qt signals that are passed to ``core.Pipeline`` as plain callbacks.
"""

from __future__ import annotations

import math
import time
from functools import partial
from typing import Any, Callable, Mapping

from PySide6.QtCore import QObject, QRect, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

DEFAULT_POPUP: dict[str, Any] = {
    "position": "top-center",
    "margin_px": 16,
    "width": 230,
    "height": 75,
    "result_hide_seconds": 1.2,
}

GLOW_MARGIN = 8
MIN_HEARD_SECONDS = 0.08
MIN_THINKING_SECONDS = 0.05
FADE_STEP = 0.20


class PopupBridge(QObject):
    """Signals that cross from the listener thread to the Qt main thread."""

    trigger = Signal()
    listening = Signal()
    heard = Signal(str)
    thinking = Signal()
    result = Signal(bool, str, bool)

    def callbacks(self, is_dictating: Callable[[], bool] | None = None) -> dict[str, Any]:
        return {
            "on_listening": self.listening.emit,
            "on_heard": self.heard.emit,
            "on_thinking": self.thinking.emit,
            "on_result": lambda ok, msg: self.result.emit(bool(ok), str(msg), bool(is_dictating()) if is_dictating else False),
        }


class PopupWindow(QWidget):
    """Frameless, always-on-top dark glass card pinned top-center."""

    def __init__(self, config: dict[str, Any] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        raw = (config or {}).get("popup") or {}
        self.cfg = dict(DEFAULT_POPUP)
        if isinstance(raw, dict):
            self.cfg.update(raw)

        try:
            self.width_px = max(180, int(self.cfg.get("width", 230)))
            self.height_px = max(60, int(self.cfg.get("height", 75)))
            self.margin_px = max(0, int(self.cfg.get("margin_px", 16)))
            self.hide_seconds = max(0.2, float(self.cfg.get("result_hide_seconds", 1.2)))
        except Exception:
            self.width_px, self.height_px, self.margin_px, self.hide_seconds = 230, 75, 16, 1.2

        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        no_focus = getattr(Qt, "WindowDoesNotAcceptFocus", None)
        if no_focus is not None:
            flags |= no_focus
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(self.width_px, self.height_px)
        self.setWindowOpacity(1.0)

        self.state = "idle"
        self.message = ""
        self.phase = 0.0
        self._state_since = time.monotonic()
        self._fade_direction = 0

        self._anim = QTimer(self)
        self._anim.setInterval(60)
        self._anim.timeout.connect(self._tick)

        self._fade = QTimer(self)
        self._fade.setInterval(30)
        self._fade.timeout.connect(self._fade_tick)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._start_fade_out)

        # Scale factor relative to the original 460x150 design.
        self._s = min(self.width_px / 460.0, self.height_px / 150.0)
        self._place()
        self.hide()

    # ------------------------------------------------------------------
    # State entry points (called only from Qt slots on the main thread)
    # ------------------------------------------------------------------
    def show_listening(self, dictating: bool = False) -> None:
        self._enter("listening", "Dictating…" if dictating else "Listening…")

    def show_heard(self, text: str) -> None:
        self._enter("heard", str(text or "").strip() or "(heard)")

    def show_thinking(self) -> None:
        self._enter("thinking", "Thinking…")

    def show_result(self, ok: bool, message: str, dictating: bool = False) -> None:
        # Keep heard/thinking visible long enough to read the sequence.
        delay_ms = 0
        now = time.monotonic()
        if self.state == "heard":
            delay_ms = int(max(0.0, MIN_HEARD_SECONDS - (now - self._state_since)) * 1000)
        elif self.state == "thinking":
            delay_ms = int(max(0.0, MIN_THINKING_SECONDS - (now - self._state_since)) * 1000)
        apply = partial(self._apply_result, bool(ok), str(message), bool(dictating))
        if delay_ms:
            QTimer.singleShot(delay_ms, apply)
        else:
            apply()

    def show_error(self, message: str) -> None:
        self.show_result(False, message)

    # ------------------------------------------------------------------
    # Display lifecycle
    # ------------------------------------------------------------------
    def _place(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.move(100, self.margin_px)
            return
        geometry = screen.availableGeometry()
        x = geometry.x() + max(0, (geometry.width() - self.width_px) // 2)
        y = geometry.y() + self.margin_px
        self.move(x, y)

    def _enter(self, state: str, message: str) -> None:
        self._hide_timer.stop()
        self.state = state
        self.message = message
        self._state_since = time.monotonic()

        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._apply_windows_taskbar_flags()
            self._fade_direction = 1
            self._fade.start()

        self._anim.start()
        self._tick()  # paint a live first frame, not a blank one
        self.update()

    def _apply_result(self, ok: bool, message: str, dictating: bool = False) -> None:
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._apply_windows_taskbar_flags()
            self._fade_direction = 1
            self._fade.start()

        self.state = "dictation" if dictating else ("result" if ok else "error")
        self.message = message or ("Dictating…" if dictating else ("Done." if ok else "Something went wrong."))
        self._state_since = time.monotonic()
        self._anim.start()
        if dictating:
            self._hide_timer.stop()
        else:
            self._hide_timer.start(int(self.hide_seconds * 1000))
        self.update()

    def _start_fade_out(self) -> None:
        self._fade_direction = -1
        self._fade.start()

    def _fade_tick(self) -> None:
        opacity = self.windowOpacity() + (FADE_STEP if self._fade_direction > 0 else -FADE_STEP)
        if opacity >= 1.0:
            opacity = 1.0
            self._fade.stop()
        elif opacity <= 0.0:
            opacity = 0.0
            self._fade.stop()
            self._anim.stop()
            self.hide()
            self.state = "idle"
            self.message = ""
            return
        self.setWindowOpacity(opacity)

    def _tick(self) -> None:
        if not self.isVisible():
            self._anim.stop()
            return
        self.phase += 1.0
        self.update()

    def hideEvent(self, event: Any) -> None:  # noqa: N802 - Qt naming
        self._anim.stop()
        self._fade.stop()
        self._hide_timer.stop()
        self.setWindowOpacity(1.0)
        super().hideEvent(event)

    def _apply_windows_taskbar_flags(self) -> None:
        """Windows: mark as tool window so it stays out of taskbar/Alt+Tab."""
        if not hasattr(self, "winId"):
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            if hasattr(user32, "GetWindowLongPtrW"):
                get_long = user32.GetWindowLongPtrW
                set_long = user32.SetWindowLongPtrW
            else:  # pragma: no cover - 32-bit Windows
                get_long = user32.GetWindowLongW
                set_long = user32.SetWindowLongW
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_long
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
            set_long.restype = ctypes.c_long

            ex_style = get_long(hwnd, -20)  # GWL_EXSTYLE
            ex_style |= 0x00000080  # WS_EX_TOOLWINDOW
            ex_style &= ~0x00040000  # WS_EX_APPWINDOW
            set_long(hwnd, -20, ex_style)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event: Any) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        card = self.rect().adjusted(GLOW_MARGIN, GLOW_MARGIN, -GLOW_MARGIN, -GLOW_MARGIN)
        self._draw_glow(painter, card)
        self._draw_card(painter, card)

        pad_x = max(8, int(20 * self._s))
        pad_y = max(6, int(16 * self._s))
        content = card.adjusted(pad_x, pad_y, -pad_x, -pad_y)
        if self.state == "listening":
            self._draw_listening(painter, content)
        elif self.state in ("heard", "dictation"):
            self._draw_heard(painter, content)
        elif self.state == "thinking":
            self._draw_thinking(painter, content)
        elif self.state in ("result", "error"):
            self._draw_result(painter, content)
        painter.end()

    def _draw_glow(self, painter: QPainter, card: QRect) -> None:
        pulse = 0.5 + 0.5 * math.sin(self.phase * 0.10) if self.state == "listening" else 0.35
        radius = max(10, int(24 * self._s))
        layers = (
            (max(4, int(9 * self._s)), QColor(139, 92, 246, int(18 + 26 * pulse))),
            (max(3, int(6 * self._s)), QColor(96, 165, 250, int(24 + 30 * pulse))),
            (max(2, int(3 * self._s)), QColor(34, 211, 238, int(30 + 38 * pulse))),
        )
        for width, color in layers:
            pen = QPen(color)
            pen.setWidth(width)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(card, radius, radius)

    def _draw_card(self, painter: QPainter, card: QRect) -> None:
        radius = max(10, int(24 * self._s))
        fill = QLinearGradient(card.topLeft(), card.bottomRight())
        fill.setColorAt(0.0, QColor(12, 16, 38, 246))
        fill.setColorAt(1.0, QColor(5, 8, 20, 248))
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(card, radius, radius)

        border = QLinearGradient(card.left(), card.top(), card.right(), card.bottom())
        border.setColorAt(0.0, QColor(167, 106, 255, 240))
        border.setColorAt(1.0, QColor(69, 224, 245, 240))
        pen = QPen(border, 1)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(card.adjusted(1, 1, -1, -1), max(9, radius - 1), max(9, radius - 1))

    def _bar_gradient(self, top: int, bottom: int) -> QLinearGradient:
        gradient = QLinearGradient(0, top, 0, bottom)
        gradient.setColorAt(0.0, QColor(103, 232, 249))
        gradient.setColorAt(1.0, QColor(139, 92, 246))
        return gradient

    def _draw_bars(self, painter: QPainter, rect: QRect, heights: list[int], alpha: int = 255) -> None:
        bar_w = max(6, int(16 * self._s))
        gap = max(4, int(14 * self._s))
        radius = max(3, int(8 * self._s))
        total = len(heights) * bar_w + (len(heights) - 1) * gap
        x = rect.x() + (rect.width() - total) // 2
        bottom = rect.y() + rect.height()
        gradient = self._bar_gradient(rect.y(), bottom)
        for height in heights:
            top = bottom - height
            gradient.setColorAt(0.0, QColor(103, 232, 249, alpha))
            gradient.setColorAt(1.0, QColor(139, 92, 246, alpha))
            painter.setBrush(gradient)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRect(x, top, bar_w, max(4, height)), radius, radius)
            x += bar_w + gap

    def _draw_listening(self, painter: QPainter, content: QRect) -> None:
        bars_h = max(24, int(content.height() * 0.62))
        bars_rect = QRect(content.x(), content.y(), content.width(), bars_h)
        t = self.phase * 0.12
        base = max(5, int(12 * self._s))
        amp_a = max(6, int(19 * self._s))
        amp_b = max(3, int(9 * self._s))
        heights: list[int] = []
        for i in range(5):
            wave_a = math.sin(t + i * 0.92)
            wave_b = math.sin(t * 0.61 + i * 1.73)
            heights.append(int(base + amp_a * (0.5 + 0.5 * wave_a) + amp_b * (0.5 + 0.5 * wave_b)))
        self._draw_bars(painter, bars_rect, heights)

        cap_h = max(14, int(22 * self._s))
        caption = QRect(content.x(), content.bottom() - cap_h, content.width(), cap_h)
        self._caption(painter, caption, "Listening…", QColor(201, 212, 255), max(8, int(13 * self._s)))

    def _draw_heard(self, painter: QPainter, content: QRect) -> None:
        bars_h = max(10, int(18 * self._s))
        bars_rect = QRect(content.x(), content.y(), content.width(), bars_h)
        base = max(3, int(8 * self._s))
        self._draw_bars(painter, bars_rect, [base, base + 2, base + 1, base + 3, base], alpha=150)

        top = content.y() + bars_h + max(2, int(6 * self._s))
        text_rect = QRect(content.x(), top, content.width(), max(10, content.bottom() - top))
        font_size = max(7, int((11 if len(self.message) > 90 else 12) * self._s))
        self._caption(painter, text_rect, self.message, QColor(235, 241, 255), font_size, word_wrap=True)

    def _draw_thinking(self, painter: QPainter, content: QRect) -> None:
        dots_h = max(16, int(content.height() * 0.55))
        dots_rect = QRect(content.x(), content.y(), content.width(), dots_h)
        center_y = dots_rect.y() + dots_rect.height() // 2
        dot = max(5, int(12 * self._s))
        gap = max(6, int(16 * self._s))
        total = 3 * dot + 2 * gap
        x = dots_rect.x() + (dots_rect.width() - total) // 2
        painter.setPen(Qt.NoPen)
        for i in range(3):
            pulse = 0.5 + 0.5 * math.sin(self.phase * 0.14 - i * 0.7)
            radius = max(2, int((4 + 2 * pulse) * self._s))
            painter.setBrush(QColor(103, 232, 249, int(120 + 120 * pulse)))
            painter.drawEllipse(x + dot // 2 - radius, center_y - radius, radius * 2, radius * 2)
            x += dot + gap

        cap_h = max(14, int(22 * self._s))
        caption = QRect(content.x(), content.bottom() - cap_h, content.width(), cap_h)
        self._caption(painter, caption, "Thinking…", QColor(201, 212, 255), max(8, int(13 * self._s)))

    def _draw_result(self, painter: QPainter, content: QRect) -> None:
        ok = self.state == "result"
        glyph = "✓" if ok else "✗"
        color = QColor(57, 217, 138) if ok else QColor(255, 92, 108)

        glyph_w = max(18, int(42 * self._s))
        glyph_rect = QRect(content.x(), content.y(), glyph_w, content.height())
        font = QFont("Segoe UI Symbol", max(12, int(30 * self._s)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(glyph_rect, Qt.AlignLeft | Qt.AlignVCenter, glyph)

        gap = max(6, int(10 * self._s))
        text_rect = QRect(content.x() + glyph_w + gap, content.y(), content.width() - glyph_w - gap, content.height())
        font_size = max(7, int((11 if len(self.message) > 100 else 12) * self._s))
        self._caption(painter, text_rect, self.message, QColor(235, 241, 255), font_size, word_wrap=True)

    @staticmethod
    def _caption(
        painter: QPainter,
        rect: QRect,
        text: str,
        color: QColor,
        size: int,
        word_wrap: bool = False,
    ) -> None:
        font = QFont("Segoe UI", size)
        painter.setFont(font)
        painter.setPen(color)
        flags = Qt.AlignHCenter | Qt.AlignVCenter
        if word_wrap:
            flags |= Qt.TextWordWrap
        painter.drawText(rect, flags, text)
