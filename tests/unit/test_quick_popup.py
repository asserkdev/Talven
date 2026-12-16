"""Headless checks for the global quick prompt, tray settings, and hotkey."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _window(app, monkeypatch, tmp_path):
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    return m.TalvenWindow()


def test_shortcut_translation_supports_letters_function_keys_and_rejects_junk():
    from src.gui.quick_popup import MOD_ALT, MOD_CONTROL, _virtual_key_and_modifiers

    vk, mods, problem = _virtual_key_and_modifiers("Ctrl+Alt+Space")
    assert problem == ""
    assert vk == 0x20
    assert mods == MOD_CONTROL | MOD_ALT
    vk, _, problem = _virtual_key_and_modifiers("Ctrl+Shift+F9")
    assert problem == "" and vk == 0x78
    vk, _, problem = _virtual_key_and_modifiers("Ctrl+Alt")
    assert vk is None and problem


def test_quick_prompt_is_a_single_reusable_conversation(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        first = win._quick_conversation()
        second = win._quick_conversation()
        assert first is second
        assert first["id"] == "quick-prompts"
        assert len([c for c in win.conversations if c.get("id") == "quick-prompts"]) == 1
    finally:
        win.close()


def test_quick_prompt_refuses_approval_modes_without_bypassing_review(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        win.work_mode_selector.setCurrentText("Uncensored")
        result = win.quick_prompt("do something")
        assert result["success"] is False
        assert "approval" in result["error"].lower() or "Run Plan" in result["error"]
        win.work_mode_selector.setCurrentText("Build")
        assert win.quick_prompt("do something")["success"] is False
    finally:
        win.close()


def test_settings_exposes_and_saves_tray_and_notification_controls(app, monkeypatch, tmp_path):
    import src.gui.main as m

    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    dialog = m.SettingsDialog({})
    try:
        assert hasattr(dialog, "notify_system")
        assert hasattr(dialog, "close_to_tray")
        dialog.notify_system.setChecked(False)
        dialog.close_to_tray.setChecked(False)
        dialog.quick_prompt_shortcut.setText("Ctrl+Shift+Q")
        dialog.save()
        assert dialog.settings["notify_system"] is False
        assert dialog.settings["close_to_tray"] is False
        assert dialog.settings["quick_prompt_shortcut"] == "Ctrl+Shift+Q"
    finally:
        dialog.close()


def test_quick_popup_reuses_one_window_and_handles_replies(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        win.show_quick_prompt()
        first = win.quick_popup
        win.show_quick_prompt()
        assert win.quick_popup is first
        first.on_finished("Hello", True)
        assert first.answer.toPlainText().strip() == "Hello"
        first.hide()
    finally:
        win.close()
