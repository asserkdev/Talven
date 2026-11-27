"""Tests for agent-like-me upgrades: background jobs, ask_user pause,
surgical edits, paged reads, decision log, restart survival pieces."""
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


def make_agent(work_mode="Build", **kwargs):
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    provider.chat.return_value = "ok"
    provider.stream_chat.return_value = iter(())
    provider.is_simple_request.return_value = False
    return Agent(provider, "forgeai",
                 project_path=str(kwargs.pop("project_path", ".")),
                 mode="developer", work_mode=work_mode, **kwargs)


# ── Background jobs ────────────────────────────────────────────────────

def test_background_job_lifecycle(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    started = tool.execute(None, {"background": "python -c \"print('job-hi')\""},
                           str(tmp_path))
    assert started["success"] is True, started
    job_id = started["job_id"]
    deadline = time.time() + 20
    while time.time() < deadline:
        poll = tool.execute(None, {"poll": job_id})
        assert poll["success"] is True
        if not poll["running"]:
            break
        time.sleep(0.3)
    out = tool.execute(None, {"output": job_id})
    assert "job-hi" in out["output"]
    assert tool.execute(None, {"poll": "nope"})["success"] is False
    assert tool.execute(None, {"output": "nope"})["success"] is False
    assert tool.execute(None, {"stop_job": "nope"})["success"] is False


def test_background_job_refuses_bad_command(tmp_path):
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"background": "rm -rf /"}, str(tmp_path))
    assert out["success"] is False


def test_background_job_stop(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    started = tool.execute(None, {"background": "python -c \"import time; time.sleep(60)\""},
                           str(tmp_path))
    assert started["success"] is True
    stopped = tool.execute(None, {"stop_job": started["job_id"]})
    assert stopped["success"] is True
    poll = tool.execute(None, {"poll": started["job_id"]})
    assert poll["running"] is False


# ── ask_user ───────────────────────────────────────────────────────────

def test_ask_user_raises_with_payload():
    from src.core.agent import AskUserNeeded
    agent = make_agent()
    with pytest.raises(AskUserNeeded) as exc_info:
        agent.execute_tool("ask_user", {"question": "Which one?",
                                        "options": ["A", "B"]})
    assert exc_info.value.question == "Which one?"
    assert exc_info.value.options == ["A", "B"]


def test_ask_user_needs_question():
    agent = make_agent()
    assert agent.execute_tool("ask_user", {})["success"] is False


def test_run_stream_returns_question_payload(tmp_path):
    """A plan containing ask_user pauses the run with a UI payload."""
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    provider.chat.return_value = "x"
    provider.stream_chat.return_value = iter(())
    provider.is_simple_request.return_value = True
    agent = Agent(provider, "forgeai", project_path=str(tmp_path),
                  mode="developer", work_mode="Ask")
    agent.plan = lambda req: [{"tool": "ask_user",
                               "inputs": {"question": "Pick one?",
                                          "options": ["X", "Y"]}}]
    result = agent.run_stream("Choose something.")
    assert result["success"] is True
    assert result["ask_user"]["question"] == "Pick one?"
    assert result["ask_user"]["options"] == ["X", "Y"]
    assert "Options:" in result["response"]


# ── Surgical edits ─────────────────────────────────────────────────────

def test_edit_file_unique_replace(tmp_path):
    from src.tools.file_ops import FileEditTool
    (tmp_path / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    out = FileEditTool().execute(None, {"path": "a.py", "old_string": "x = 1",
                                        "new_string": "x = 10"}, str(tmp_path))
    assert out["success"] is True
    assert out["replacements"] == 1
    assert out["verification"]["passed"] is True
    assert "x = 10" in (tmp_path / "a.py").read_text(encoding="utf-8")


def test_edit_file_ambiguity_and_missing(tmp_path):
    from src.tools.file_ops import FileEditTool
    (tmp_path / "a.py").write_text("v = 1\nv = 1\n", encoding="utf-8")
    denied = FileEditTool().execute(None, {"path": "a.py", "old_string": "v = 1",
                                           "new_string": "v = 2"}, str(tmp_path))
    assert denied["success"] is False
    assert "2 locations" in denied["error"]
    missing = FileEditTool().execute(None, {"path": "a.py", "old_string": "zzz",
                                            "new_string": "q"}, str(tmp_path))
    assert missing["success"] is False
    ok = FileEditTool().execute(None, {"path": "a.py", "old_string": "v = 1",
                                       "new_string": "v = 2",
                                       "replace_all": True}, str(tmp_path))
    assert ok["success"] is True and ok["replacements"] == 2
    assert ok["verification"]["passed"] is True


def test_edit_file_registered():
    from src.tools.registry import ToolRegistry
    reg = ToolRegistry(".")
    assert reg.has_tool("edit_file")
    assert "replace_all" in reg.tool_metadata("edit_file")["description"]


# ── Paged reads ────────────────────────────────────────────────────────

def test_read_file_paging(tmp_path):
    from src.tools.file_ops import FileReadTool
    (tmp_path / "big.txt").write_text("\n".join(f"line {i}" for i in range(1, 101)),
                                      encoding="utf-8")
    full = FileReadTool().execute(None, {"path": "big.txt"}, str(tmp_path))
    assert full["total_lines"] == 100
    assert full["truncated"] is False
    page = FileReadTool().execute(None, {"path": "big.txt", "offset": 10, "limit": 5},
                                  str(tmp_path))
    assert page["content"].splitlines()[0] == "line 10"
    assert len(page["content"].splitlines()) == 5
    assert page["truncated"] is True


# ── Decision log ───────────────────────────────────────────────────────

def test_decide_records(tmp_path):
    agent = make_agent()
    out = agent.execute_tool("decide", {"decision": "Use SQLite",
                                        "options_considered": ["SQLite", "Postgres"],
                                        "reason": "zero-dependency local app"})
    assert out["success"] is True
    stored = json.loads((tmp_path / "decisions.json").read_text(encoding="utf-8"))
    assert stored[0]["decision"] == "Use SQLite"
    assert agent.execute_tool("decide", {})["success"] is False


# ── Restart survival pieces ────────────────────────────────────────────

def test_session_flag_roundtrip(tmp_path, monkeypatch):
    import src.gui.main as main_module
    monkeypatch.setattr(main_module, "DATA", tmp_path)
    flag = tmp_path / "session.flag"
    flag.write_text('{"clean_shutdown": false}', encoding="utf-8")
    data = json.loads(flag.read_text(encoding="utf-8"))
    assert data["clean_shutdown"] is False


def test_close_event_marks_clean(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtGui import QCloseEvent
    import src.gui.main as main_module
    monkeypatch.setattr(main_module, "DATA", tmp_path)
    monkeypatch.setattr(main_module, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(main_module, "MEMORY_FILE", tmp_path / "memory.json")
    app = QApplication.instance() or QApplication([])
    win = main_module.ForgeAIWindow()
    win.closeEvent(QCloseEvent())
    assert json.loads((tmp_path / "session.flag").read_text(encoding="utf-8"))["clean_shutdown"] is True
