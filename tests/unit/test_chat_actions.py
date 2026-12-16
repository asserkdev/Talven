"""Headless checks for chat message actions (copy, edit, retry, stop)."""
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


def test_message_card_copy_actions_use_full_text(app):
    from PyQt6.QtWidgets import QApplication
    from src.gui.main import MessageCard

    text = "Intro\n\n```python\nprint('hello')\n```\n\nOutro"
    card = MessageCard("assistant", text)
    card.copy_text()
    assert QApplication.clipboard().text() == text
    card.copy_code()
    assert QApplication.clipboard().text().strip() == "print('hello')"


def test_message_card_exposes_copy_and_edit_buttons(app):
    from PyQt6.QtWidgets import QPushButton
    from src.gui.main import MessageCard

    assistant = MessageCard("assistant", "answer")
    labels = [b.text() for b in assistant.findChildren(QPushButton)]
    assert "Copy" in labels and "Retry" in labels
    user = MessageCard("user", "question")
    user_labels = [b.text() for b in user.findChildren(QPushButton)]
    assert "Edit" in user_labels and "Copy" in user_labels


def test_edit_message_loads_text_and_truncates_following_messages(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        conversation = {
            "id": "conv-1",
            "title": "Test",
            "created": time.time(),
            "updated": time.time(),
            "messages": [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "reply"},
                {"role": "user", "content": "second"},
            ],
        }
        win.conversations = [conversation]
        win.active_conversation = conversation
        win.workers = {}
        win.edit_message(2)
        assert win.input.toPlainText() == "second"
        assert conversation["messages"] == [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "reply"},
        ]
    finally:
        win.close()


def test_edit_is_blocked_while_this_chat_is_running(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        conversation = {
            "id": "conv-2", "title": "Running", "created": time.time(),
            "updated": time.time(),
            "messages": [{"role": "user", "content": "keep"}],
        }
        win.conversations = [conversation]
        win.active_conversation = conversation
        win.workers = {"conv-2": object()}
        win.edit_message(0)
        assert conversation["messages"] == [{"role": "user", "content": "keep"}]
        assert win.input.toPlainText() == ""
    finally:
        win.close()
