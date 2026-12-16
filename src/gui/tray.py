"""Notification-area integration.

Talven keeps running when its main window is hidden, so a tray entry gives the
user a way back and a channel for real desktop notifications (completed work,
questions that need input, important errors).  The tray is optional: on systems
without a notification area nothing is created and the app behaves as before.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import QObject, QSize
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

_ICON_SIZE = QSize(22, 22)


class TrayController(QObject):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.window = window
        self.icon: Optional[QSystemTrayIcon] = None
        self._last_message = ""

    @property
    def available(self) -> bool:
        return self.icon is not None

    def setup(self, icon: Optional[QIcon] = None) -> bool:
        if self.icon is not None:
            return True
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return False
        except Exception:
            return False
        try:
            tray = QSystemTrayIcon(icon if icon is not None else self.window.windowIcon(),
                                   self.window)
            tray.setToolTip("Talven")
            menu = QMenu(self.window)
            open_action = QAction("Open Talven", menu)
            open_action.triggered.connect(self.window.show_main_window)
            menu.addAction(open_action)
            quick_action = QAction("Quick prompt…", menu)
            quick_action.triggered.connect(self.window.show_quick_prompt)
            menu.addAction(quick_action)
            menu.addSeparator()
            stop_action = QAction("Stop current run", menu)
            stop_action.setEnabled(False)
            stop_action.triggered.connect(self.window.stop_generation)
            menu.addAction(stop_action)
            menu.addSeparator()
            quit_action = QAction("Exit Talven", menu)
            quit_action.triggered.connect(self.window.quit_from_tray)
            menu.addAction(quit_action)
            tray.setContextMenu(menu)
            tray.activated.connect(self._activated)
            tray.show()
            self.icon = tray
            self._stop_action = stop_action
            return True
        except Exception:
            self.icon = None
            return False

    def _activated(self, reason) -> None:
        try:
            if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                          QSystemTrayIcon.ActivationReason.DoubleClick):
                self.window.show_main_window()
            elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
                self.window.show_quick_prompt()
        except Exception:
            pass

    def set_running(self, running: bool) -> None:
        try:
            self._stop_action.setEnabled(bool(running))
        except Exception:
            pass

    def notify(self, text: str, kind: str = "normal", title: str = "Talven") -> bool:
        """Show a desktop notification, respecting the user's setting."""
        if self.icon is None:
            return False
        try:
            if not bool(self.window.settings.get("notify_system", True)):
                return False
        except Exception:
            pass
        body = str(text or "").strip()
        if not body or body == self._last_message:
            return False
        self._last_message = body
        icon = QSystemTrayIcon.MessageIcon.Information
        if kind == "error":
            icon = QSystemTrayIcon.MessageIcon.Critical
        elif kind == "warning":
            icon = QSystemTrayIcon.MessageIcon.Warning
        try:
            self.icon.showMessage(title, body[:240], icon, 6000)
            return True
        except Exception:
            return False
