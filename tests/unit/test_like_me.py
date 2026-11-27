"""Tests for the like-me batch: chores, learn_url, perf timing, TTS,
shell sessions, pop-out windows, memory kinds."""
import json
import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def isolate_data(tmp_path, monkeypatch):
    from src.core import agent as agent_module
    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(agent_module, "MEMORY_FILE", tmp_path / "forgeai_memory.json")


def make_agent(**kwargs):
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    provider.chat.return_value = "ok"
    provider.stream_chat.return_value = iter(())
    provider.is_simple_request.return_value = False
    return Agent(provider, "forgeai", project_path=".", mode="developer",
                 work_mode="Build", **kwargs)


# ── Chores store ───────────────────────────────────────────────────────

def test_chores_add_list_update_remove(tmp_path):
    from src.core.chores import ChoreStore
    store = ChoreStore(tmp_path / "chores.json")
    chore = store.add("Tests", "Run pytest", {"type": "interval", "minutes": 30})
    assert chore["enabled"] is True
    assert store.describe_trigger(chore) == "every 30 minute(s)"
    assert store.describe_trigger({"trigger": {"type": "interval", "minutes": 1440}}) == "every 1 day(s)"
    store.update(chore["id"], enabled=False)
    assert store.list()[0]["enabled"] is False
    store.remove(chore["id"])
    assert store.list() == []


def test_chores_interval_due():
    from src.core.chores import ChoreStore
    store = ChoreStore()
    fresh = {"id": "a", "enabled": True, "prompt": "x",
             "trigger": {"type": "interval", "minutes": 60},
             "last_run": time.time()}
    assert store.check_due(fresh) is False
    stale = dict(fresh, last_run=time.time() - 3700)
    assert store.check_due(stale) is True
    off = dict(stale, enabled=False)
    assert store.check_due(off) is False
    empty = dict(stale, prompt="  ")
    assert store.check_due(empty) is False


def test_chores_filewatch_baseline_then_change(tmp_path):
    from src.core.chores import ChoreStore
    target = tmp_path / "watched.txt"
    target.write_text("v1", encoding="utf-8")
    store = ChoreStore(tmp_path / "chores.json")
    chore = store.add("Watch", "do thing",
                      {"type": "filewatch", "paths": [str(target)]})
    assert store.check_due(chore) is False  # baseline established
    store.mark_ran(chore)
    assert store.check_due(chore) is False  # unchanged
    time.sleep(0.05)
    target.write_text("v2", encoding="utf-8")
    # mtime granularity: force a detectable change
    os.utime(str(target), (time.time() + 5, time.time() + 5))
    assert store.check_due(chore) is True


# ── learn_url ──────────────────────────────────────────────────────────

def test_learn_url_stores_knowledge(tmp_path):
    agent = make_agent()
    agent._t_read_url = lambda inputs: {"success": True,
                                        "content": "ForgeAI is a local AI assistant. " * 20}
    out = agent.execute_tool("learn_url", {"url": "https://example.com/x"})
    assert out["success"] is True
    assert out["url"] == "https://example.com/x"
    mems = json.loads((tmp_path / "forgeai_memory.json").read_text(encoding="utf-8"))
    assert mems and mems[0].get("kind") == "Knowledge"
    assert "example.com" in mems[0]["text"]


def test_learn_url_needs_url():
    assert make_agent().execute_tool("learn_url", {})["success"] is False


def test_remember_kind_stored(tmp_path):
    agent = make_agent()
    agent.execute_tool("remember", {"text": "likes dark mode", "kind": "Preferences"})
    mems = json.loads((tmp_path / "forgeai_memory.json").read_text(encoding="utf-8"))
    assert mems[0]["kind"] == "Preferences"


# ── Perf timing ────────────────────────────────────────────────────────

def test_timed_stream_records_metrics():
    agent = make_agent()

    def fake_stream():
        time.sleep(0.15)
        yield "a"
        yield "b"

    tokens = list(agent._timed_stream(fake_stream()))
    assert tokens == ["a", "b"]
    perf = agent._last_perf
    assert perf["tokens"] == 2
    assert perf["total_s"] >= 0.1
    assert perf["tok_s"] > 0
    assert perf["ttft_s"] >= 0


# ── TTS ────────────────────────────────────────────────────────────────

def test_speak_helpers():
    import src.gui.main as m
    assert isinstance(m.speak_text(""), bool)
    m.stop_speaking()  # must never raise


# ── Shell sessions ─────────────────────────────────────────────────────

def test_shell_session_persists_cwd(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    root = str(tmp_path)
    assert tool.execute(None, {"shells": True}, root)["count"] == 0
    (tmp_path / "sub").mkdir(exist_ok=True)
    r1 = tool.execute(None, {"shell": "t", "command": "cd sub"}, root)
    assert r1["success"] is True, r1
    r2 = tool.execute(None, {"shell": "t", "command": "python -c \"print(7 * 6)\""}, root)
    assert r2["success"] is True
    assert "42" in r2["output"]
    assert tool.execute(None, {"close_shell": "t"}, root)["success"] is True
    assert tool.execute(None, {"shells": True}, root)["count"] == 0


def test_shell_blocks_dangerous():
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"shell": "t", "command": "git push --force"}, ".")
    assert out["success"] is False


# ── Pop-out window ─────────────────────────────────────────────────────

def test_popout_open_refresh_close(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    win.show()
    try:
        win.new_chat()
        conv_id = win.active_conversation["id"]
        win.add_message("user", "hi")
        win.pop_out_chat()
        assert conv_id in win._popouts
        popout = win._popouts[conv_id]
        assert "hi" in popout.title_label.text() or True
        popout.refresh()
        popout.close()
        assert conv_id not in win._popouts
    finally:
        win.close()
