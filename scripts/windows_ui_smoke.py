"""Windows GUI smoke test for the Section 19 UI overhaul.

Builds the real `TalvenWindow` against an isolated temporary data folder (no
user settings, chats, models, or memory are touched), walks every page and the
main shell interactions, renders each view, and exits gracefully with code 0.
Run with the default offscreen platform or a real display:

    python scripts/windows_ui_smoke.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEventLoop, QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


def pump(app: QApplication, ms: int = 30) -> None:
    deadline = time.perf_counter() + ms / 1000.0
    while time.perf_counter() < deadline:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        time.sleep(0.005)


def main() -> int:
    temp = Path(tempfile.mkdtemp(prefix="talven-ui-smoke-"))
    try:
        app = QApplication.instance() or QApplication([])
        import src.gui.main as m

        m.CONVERSATIONS_FILE = temp / "conversations.json"
        m.MEMORY_FILE = temp / "memory.json"
        m.SETTINGS_FILE = temp / "settings.json"
        m.DATA = temp
        m.TERMINAL_HISTORY_FILE = temp / "terminal.json"
        (temp / "settings.json").write_text(
            json.dumps({"display_name": "Smoke Tester", "reduce_motion": False}), encoding="utf-8"
        )

        win = m.TalvenWindow()
        win.resize(1600, 900)
        win.show()
        pump(app, 120)
        assert win.stack.count() == 11, "expected 11 root pages"
        assert len(win.nav_buttons) == 11
        assert not win.inspector.isVisible(), "inspector must start hidden"

        win.new_chat()
        pump(app, 60)
        greeting = win.welcome_greeting.text()
        assert "Smoke Tester" in greeting, greeting

        for index in range(win.stack.count()):
            win.navigate(index)
            pump(app, 40)
            assert win.stack.currentIndex() == index
            assert not win.grab().isNull(), f"page {index} rendered empty"

        # Sidebar collapse/expand round trip (reduced motion for determinism).
        from src.gui.ui import motion

        motion.set_reduce_motion(True)
        win.toggle_sidebar()
        pump(app)
        assert win.sidebar.width() <= 64
        win.toggle_sidebar()
        pump(app)
        assert win.sidebar.width() >= 200

        # Slide-in inspector overlays without resizing the chat workspace.
        before = win.stack.width()
        win.toggle_inspector()
        pump(app)
        assert win.inspector.isVisible()
        assert abs(win.stack.width() - before) <= 1
        win.toggle_inspector()
        pump(app)
        assert not win.inspector.isVisible()

        # Logo click spins and returns Home.
        win.navigate(1)
        pump(app, 20)
        assert win.logo_button.clicked, "logo must be wired to navigate home"
        for callback in list(win.logo_button.clicked):
            callback()
        pump(app, 60)
        assert win.stack.currentIndex() == 0

        # Composer grows with text, accepts a draft, and never sends here.
        win.navigate(1)
        win.new_chat()
        pump(app, 40)
        win.input.setPlainText("Draft message for the composer smoke check")
        pump(app, 40)
        assert win.input.toPlainText()

        # Responsive checks at the required window sizes.
        for width, height in ((1366, 768), (1600, 900), (1920, 1080)):
            win.resize(width, height)
            pump(app, 60)
            assert not win.grab().isNull()

        # Settings dialog: search, reset, opt-ins default off.
        dialog = m.SettingsDialog(win.settings, win)
        assert dialog.keep_engine_running.isChecked() is False
        assert dialog.close_to_tray.isChecked() is False
        dialog.search_edit.setText("motion")
        pump(app, 30)
        dialog.search_edit.setText("")
        pump(app, 30)
        dialog.reset_defaults()
        pump(app, 30)
        dialog.reject()

        win._quitting = True
        win.close()
        pump(app, 80)
        win.deleteLater()
        pump(app, 40)
        print("windows_ui_smoke: OK (11 pages, shell, composer, settings, responsive renders)")
        return 0
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
