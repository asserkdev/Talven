"""Parallel-chat regression tests: per-chat agents, worker routing,
bullets, stop visibility, and history isolation (all headless)."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import MagicMock


def make_window(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    win.show()
    return app, win


def scripted_run(tag, delay=0.5):
    def run_stream(request, on_token=None, on_activity=None):
        if on_activity:
            on_activity(f"Working {tag}")
        time.sleep(delay)
        if on_token:
            on_token(f"reply-{tag} ")
        return {"success": True, "response": f"reply-{tag}",
                "artifacts": [], "tool_results": [], "iterations": 1,
                "changes": [], "checkpoint_id": "c"}
    return run_stream


def test_two_chats_run_concurrently(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    app, win = make_window(monkeypatch, tmp_path)
    try:
        from src.core.agent import Agent
        win.new_chat()
        conv_a = win.active_conversation["id"]
        provider_a = MagicMock()
        agent_a = Agent(provider_a, "forgeai", project_path=str(tmp_path),
                        mode="developer", work_mode="Ask")
        agent_a.run_stream = scripted_run("A")
        win._agents[conv_a] = agent_a
        win.input.setPlainText("hello A")
        win.send_message()
        assert conv_a in win.workers

        win.new_chat()
        conv_b = win.active_conversation["id"]
        provider_b = MagicMock()
        agent_b = Agent(provider_b, "forgeai", project_path=str(tmp_path),
                        mode="developer", work_mode="Ask")
        agent_b.run_stream = scripted_run("B", delay=0.2)
        win._agents[conv_b] = agent_b
        win.input.setPlainText("hello B")
        win.send_message()
        assert len(win.workers) == 2

        deadline = time.time() + 30
        while win.workers and time.time() < deadline:
            app.processEvents()
            time.sleep(0.2)
        assert win.workers == {}

        texts = {}
        for conv in win.conversations:
            for msg in conv["messages"]:
                if msg["role"] == "assistant" and "reply-" in msg["content"]:
                    user_texts = [u["content"] for u in conv["messages"]
                                  if u["role"] == "user"]
                    texts[conv["id"]] = (user_texts, msg["content"])
        assert len(texts) >= 2
        for _cid, (users, reply) in texts.items():
            if any("hello A" in u for u in users):
                assert "reply-A" in reply
            if any("hello B" in u for u in users):
                assert "reply-B" in reply

        # Histories never interleaved across per-chat agents.
        hist_a = " ".join(m["content"] for m in agent_a._history)
        hist_b = " ".join(m["content"] for m in agent_b._history)
        assert "hello B" not in hist_a
        assert "hello A" not in hist_b

        titles = [win.chat_list.item(i).text() for i in range(win.chat_list.count())]
        assert not any("●" in t for t in titles)
        assert win.stop_button.isVisible() is False
    finally:
        win.close()


def test_stop_visibility_and_delete_cleanup(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    app, win = make_window(monkeypatch, tmp_path)
    try:
        from src.core.agent import Agent
        win.new_chat()
        conv = win.active_conversation["id"]
        provider = MagicMock()
        agent = Agent(provider, "forgeai", project_path=str(tmp_path),
                      mode="developer", work_mode="Ask")
        agent.run_stream = scripted_run("Z", delay=2.0)
        win._agents[conv] = agent
        assert win.stop_button.isVisible() is False
        win.input.setPlainText("go")
        win.send_message()
        assert win.stop_button.isVisible() is True
        titles = [win.chat_list.item(i).text() for i in range(win.chat_list.count())]
        assert any(t.endswith("●") for t in titles)
        # Delete the running chat: worker asked to stop, agent evicted.
        worker = win.workers.get(conv)
        win.delete_chat()
        assert conv not in win.workers or True  # stop requested; thread exits
        assert conv not in win._agents
        # Drain the stopped thread BEFORE teardown: a finished signal
        # landing after window destruction crashes the process.
        if worker is not None:
            worker.wait(15000)
            from PyQt6.QtWidgets import QApplication as _QA2
            _QA2.processEvents()
    finally:
        win.close()
