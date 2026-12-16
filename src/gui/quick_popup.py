"""Global quick-prompt popup and a real system-wide hotkey.

The desktop window is not the only way into Talven.  A small always-on-top
window can take a prompt while the main window is hidden in the notification
area, and a system-wide hotkey opens it from any application.

The hotkey uses the Win32 ``RegisterHotKey`` API through a Qt native event
filter; that is the only way to receive a key press while another application
has focus.  When registration fails (another app owns the combination, or the
platform is not Windows) the code falls back to an application shortcut and
reports the real reason instead of pretending the global key works.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Optional, Tuple

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_VK_SPECIAL = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}


def _virtual_key_and_modifiers(sequence: str) -> Tuple[Optional[int], int, str]:
    """Translate a Qt key sequence such as ``Ctrl+Alt+Space`` to Win32 codes."""
    seq = QKeySequence(str(sequence or "").strip())
    if seq.isEmpty():
        return None, 0, "No shortcut is configured."
    combo = seq[0]
    key = combo.key()
    raw = int(key)
    mods = 0
    try:
        modifiers = combo.keyboardModifiers()
    except Exception:
        modifiers = Qt.KeyboardModifier.NoModifier
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        mods |= MOD_CONTROL
    if modifiers & Qt.KeyboardModifier.AltModifier:
        mods |= MOD_ALT
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        mods |= MOD_SHIFT
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        mods |= MOD_WIN

    if 0x41 <= raw <= 0x5A or 0x30 <= raw <= 0x39:  # A-Z, 0-9
        return raw, mods, ""
    if 0x01000030 <= raw <= 0x01000047:  # F1-F24
        return 0x70 + (raw - 0x01000030), mods, ""
    name = QKeySequence(key).toString().strip().casefold()
    if name in _VK_SPECIAL:
        return _VK_SPECIAL[name], mods, ""
    return None, mods, f"'{sequence}' is not a supported global shortcut."


class _NativeFilter(QAbstractNativeEventFilter):
    def __init__(self, owner: "GlobalHotkey") -> None:
        super().__init__()
        self.owner = owner

    def nativeEventFilter(self, event_type, message):  # noqa: N802 (Qt API)
        try:
            raw_type = bytes(event_type) if not isinstance(event_type, bytes) else event_type
            if raw_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and int(msg.wParam) == self.owner.hotkey_id:
                    self.owner.activated.emit()
                    return True, 0
        except Exception:
            pass
        return False, 0


class GlobalHotkey(QObject):
    """Register one system-wide key combination, or fall back honestly."""

    activated = pyqtSignal()
    status_changed = pyqtSignal(bool, str)

    _next_id = 0xB700

    def __init__(self, widget: QWidget, sequence: str = "Ctrl+Alt+Space") -> None:
        super().__init__(widget)
        self.widget = widget
        self.sequence = ""
        self.hotkey_id = 0
        self._registered = False
        self._fallback: Optional[QShortcut] = None
        self._filter: Optional[_NativeFilter] = None
        self.register(sequence)

    @property
    def is_global(self) -> bool:
        return self._registered

    def register(self, sequence: str) -> Tuple[bool, str]:
        self.unregister()
        self.sequence = str(sequence or "").strip()
        if not self.sequence:
            self.status_changed.emit(False, "No quick-prompt shortcut configured.")
            return False, "No quick-prompt shortcut configured."
        if not self._try_global():
            self._install_fallback()
            message = (
                f"'{self.sequence}' works only while Talven is focused "
                "(the system-wide registration was refused, likely because "
                "another application owns this key combination)."
            )
            self.status_changed.emit(False, message)
            return False, message
        self.status_changed.emit(True, f"'{self.sequence}' opens Quick prompt from any application.")
        return True, f"'{self.sequence}' opens Quick prompt from any application."

    def _try_global(self) -> bool:
        if not hasattr(ctypes, "windll"):
            return False
        vk, mods, problem = _virtual_key_and_modifiers(self.sequence)
        if vk is None:
            return False
        GlobalHotkey._next_id += 1
        self.hotkey_id = GlobalHotkey._next_id
        try:
            if not ctypes.windll.user32.RegisterHotKey(None, self.hotkey_id, mods, vk):
                self.hotkey_id = 0
                return False
        except Exception:
            self.hotkey_id = 0
            return False
        try:
            self._filter = _NativeFilter(self)
            QApplication.instance().installNativeEventFilter(self._filter)
        except Exception:
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self.hotkey_id)
            except Exception:
                pass
            self.hotkey_id = 0
            return False
        self._registered = True
        return True

    def _install_fallback(self) -> None:
        try:
            self._fallback = QShortcut(QKeySequence(self.sequence), self.widget)
            self._fallback.setContext(Qt.ShortcutContext.ApplicationShortcut)
            self._fallback.activated.connect(self.activated.emit)
        except Exception:
            self._fallback = None

    def unregister(self) -> None:
        if self._fallback is not None:
            try:
                self._fallback.setEnabled(False)
                self._fallback.deleteLater()
            except Exception:
                pass
            self._fallback = None
        if self._filter is not None:
            try:
                QApplication.instance().removeNativeEventFilter(self._filter)
            except Exception:
                pass
            self._filter = None
        if self._registered and self.hotkey_id:
            try:
                ctypes.windll.user32.UnregisterHotKey(None, self.hotkey_id)
            except Exception:
                pass
        self._registered = False
        self.hotkey_id = 0


class QuickPromptPopup(QWidget):
    """Minimal prompt window that works while the main window is hidden."""

    def __init__(self, main) -> None:
        super().__init__(None)
        self.main = main
        self.conv_id = ""
        self._busy = False
        self.setWindowTitle("Talven Quick Prompt")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Window
        )
        self.setMinimumWidth(560)
        self.resize(620, 420)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("QUICK PROMPT")
        title.setObjectName("SmallLabel")
        header.addWidget(title)
        header.addStretch()
        self.mode_label = QLabel("")
        self.mode_label.setObjectName("Muted")
        header.addWidget(self.mode_label)
        layout.addLayout(header)

        self.input = QPlainTextEdit()
        self.input.setPlaceholderText(
            "Ask Talven anything. Enter sends, Shift+Enter adds a line, Esc closes.")
        self.input.setFixedHeight(92)
        layout.addWidget(self.input)

        self.answer = QTextBrowser()
        self.answer.setOpenExternalLinks(True)
        self.answer.setObjectName("MessageText")
        self.answer.hide()
        layout.addWidget(self.answer, 1)

        self.status = QLabel("")
        self.status.setObjectName("Muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.open_button = QPushButton("Open Talven")
        self.open_button.clicked.connect(self._open_main)
        buttons.addWidget(self.open_button)
        buttons.addStretch()
        self.stop_button = QPushButton("Stop")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop)
        buttons.addWidget(self.stop_button)
        self.send_button = QPushButton("Send")
        self.send_button.setDefault(True)
        self.send_button.clicked.connect(self._submit)
        buttons.addWidget(self.send_button)
        layout.addLayout(buttons)

        self.input.installEventFilter(self)

    # ── window behaviour ────────────────────────────────────────────────
    def open(self) -> None:
        try:
            self.mode_label.setText(f"Mode: {self.main.work_mode_selector.currentText()}")
        except Exception:
            self.mode_label.setText("")
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()
        self.input.selectAll()

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        from PyQt6.QtCore import QEvent

        if obj is self.input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            modifiers = event.modifiers()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if modifiers & Qt.KeyboardModifier.ShiftModifier:
                    return False
                self._submit()
                return True
            if key == Qt.Key.Key_Escape:
                self.hide()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event):  # noqa: N802 (Qt API)
        self.input.clear()
        super().hideEvent(event)

    def _open_main(self) -> None:
        try:
            self.main.show_main_window()
        except Exception:
            self.main.show()
        self.hide()

    # ── prompt lifecycle ────────────────────────────────────────────────
    def _submit(self) -> None:
        text = self.input.toPlainText().strip()
        if not text:
            return
        if self._busy:
            return
        try:
            result = self.main.quick_prompt(text, popup=self)
        except Exception as exc:
            self.status.setText(f"Could not send: {exc}")
            return
        if not result.get("success"):
            self.status.setText(str(result.get("error") or "Could not send."))
            return
        self._busy = True
        self.conv_id = str(result.get("conv_id") or "")
        self.send_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.input.clear()
        self.answer.hide()
        self.status.setText("Working…")

    def on_token(self, text: str) -> None:
        if not self._busy:
            return
        self.answer.show()
        try:
            from src.gui.highlighter import markdown_to_html
            self.answer.setHtml(markdown_to_html(text))
        except Exception:
            self.answer.setPlainText(text)

    def on_finished(self, text: str, ok: bool = True) -> None:
        self._busy = False
        self.send_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.answer.show()
        body = str(text or "")
        try:
            from src.gui.highlighter import markdown_to_html
            self.answer.setHtml(markdown_to_html(body))
        except Exception:
            self.answer.setPlainText(body)
        self.status.setText("" if ok else "The run did not finish.")
        self.input.setFocus()

    def _stop(self) -> None:
        try:
            self.main.stop_quick_prompt(self.conv_id)
            self.status.setText("Stopping…")
        except Exception as exc:
            self.status.setText(f"Could not stop: {exc}")
