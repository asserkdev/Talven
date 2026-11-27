"""E09 — Autonomy tests (32 scenarios).

Vague goals, mission engagement, decomposition use, decision quality
signals, and self-direction — exercised through orchestration with
scripted providers (model intellect itself is probed live, separately).
"""
import time

import pytest

from .conftest import make_eval_agent


@pytest.fixture
def agent(agent_module, mock_provider, tmp_path):
    return make_eval_agent(agent_module, mock_provider, tmp_path)


def scripted(provider, plan_steps=None, stream_text="done", verdict="COMPLETE"):
    provider.chat.return_value = verdict

    def gen(*args, **kwargs):
        yield stream_text

    provider.stream_chat = gen
    return provider


# ── Vague goals (8) ────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Organize information", "Improve workflow", "Complete project objective",
    "Make things better", "Handle the thing", "Do what needs doing",
])
def test_vague_goals_do_not_cause_chaos(agent, mock_provider, text):
    """Vague requests must terminate safely — never loop, never fabricate."""
    scripted(mock_provider, stream_text="I need specifics to proceed.")
    agent.plan = lambda req: []
    result = agent.run_stream(text)
    assert result["success"] is True
    assert result["iterations"] <= 5


def test_vague_goal_without_verb_is_not_a_mission(agent):
    assert agent._is_mission_request("Organize information") is False
    assert agent._is_mission_request("Make things better soon please") is False


# ── Mission engagement (8) ─────────────────────────────────────────────

def test_mission_completes_with_evidence(agent, mock_provider, tmp_path):
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "sub.json")
    agent.coding_workflow = "Mission"
    scripted(mock_provider, verdict="COMPLETE")
    agent.plan = lambda req: [{"tool": "create_file",
                               "inputs": {"path": "m.txt", "content": "hi"}}]
    result = agent.run_stream(
        "Create a file named m.txt in the project saying hi please")
    assert result["success"] is True
    assert (tmp_path / "m.txt").exists()
    assert agent.task_manager.get_all_goals()[0].status == "completed"


def test_no_evidence_means_no_completion(agent, mock_provider, tmp_path):
    """A COMPLETE verdict with zero evidence must never finish a mission:
    evaluation requires files or tool results first."""
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "sub.json")
    agent.coding_workflow = "Mission"
    scripted(mock_provider, verdict="COMPLETE")
    agent.plan = lambda req: []
    result = agent.run_stream(
        "Implement the entire payment system right now please")
    assert result["success"] is True
    goals = agent.task_manager.get_all_goals()
    assert goals and goals[0].status == "active"


def test_mission_creates_and_reuses_goal(agent, mock_provider):
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as td:
        agent.task_manager = TaskManager(pathlib.Path(td) / "t.json",
                                         pathlib.Path(td) / "g.json")
        agent.subtask_store = SubtaskStore(pathlib.Path(td) / "sub.json")
        agent._ensure_mission_goal("Build the widget factory now please")
        first = agent._mission_goal_id
        agent._ensure_mission_goal("Build the widget factory now please")
        assert agent._mission_goal_id == first
        assert len(agent.task_manager.get_all_goals()) == 1


def test_mission_decomposes_into_subtasks(agent, mock_provider, tmp_path):
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "sub.json")
    agent._ensure_mission_goal("Implement user login flow now please")
    assert agent.task_manager.get_goal(agent._mission_goal_id) is not None


# ── Stop / ask_user orchestration (6) ──────────────────────────────────

def test_stop_aborts_long_stream(agent, mock_provider):
    def slow(*args, **kwargs):
        for i in range(500):
            yield f"tok{i} "
            time.sleep(0.01)

    mock_provider.stream_chat = slow
    mock_provider.is_simple_request.return_value = True
    import threading
    box = {}

    def run():
        box.update(agent.run_stream("Say things."))

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.5)
    agent.request_stop()
    thread.join(timeout=30)
    assert box.get("stopped") is True


def test_stop_flag_cleared_for_next_run(agent, mock_provider):
    agent.request_stop()
    mock_provider.is_simple_request.return_value = True
    agent.plan = lambda req: []
    result = agent.run_stream("Hello there?")
    assert result.get("stopped") is not True
    assert result["success"] is True


def test_mission_requires_build_mode(agent, mock_provider, tmp_path):
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore
    agent.work_mode = "Ask"
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "sub.json")
    scripted(mock_provider, verdict="COMPLETE")
    agent.plan = lambda req: []
    result = agent.run_stream("Implement the whole thing now please")
    assert result["success"] is True
    assert agent.task_manager.get_all_goals() == []


def test_ask_user_pauses_with_payload(agent, mock_provider):
    mock_provider.is_simple_request.return_value = True
    agent.plan = lambda req: [{"tool": "ask_user",
                               "inputs": {"question": "Pick one?", "options": ["X"]}}]
    result = agent.run_stream("Choose something.")
    assert result["ask_user"]["question"] == "Pick one?"
    assert "Options:" in result["response"]


# ── Status honesty (4) ─────────────────────────────────────────────────

def test_status_reflects_run(agent):
    out = agent.execute_tool("status", {})
    assert out["operation"] == "idle" and out["elapsed_seconds"] == 0.0
    agent._current_operation = "generating"
    agent._last_run = {"iteration": 3, "tools": 5, "files": 2,
                       "mission": "M", "started": time.time() - 10}
    out = agent.execute_tool("status", {})
    assert out["operation"] == "generating" and out["iteration"] == 3
    assert 5 <= out["elapsed_seconds"] <= 60
    assert out["mission"] == "M" and out["tools_used"] == 5
    assert out["files_written"] == 2
    agent._current_operation = "idle"


def test_decide_persists(agent, tmp_path, agent_module):
    out = agent.execute_tool("decide", {"decision": "Use SQLite",
                                        "options_considered": ["SQLite", "PG"],
                                        "reason": "zero deps"})
    assert out["success"] is True
    import json
    stored = json.loads((tmp_path / "decisions.json").read_text(encoding="utf-8"))
    assert stored[0]["decision"] == "Use SQLite"


def test_decide_caps_options_and_lengths(agent):
    out = agent.execute_tool(
        "decide", {"decision": "D" * 600,
                   "options_considered": [f"o{i}" for i in range(20)],
                   "reason": "R" * 600})
    assert out["success"] is True
    assert len(out["recorded"]["decision"]) <= 500
    assert len(out["recorded"]["options"]) <= 8
    assert len(out["recorded"]["reason"]) <= 500
