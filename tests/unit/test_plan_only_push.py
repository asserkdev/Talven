"""Plan-only turns must not end a Build run.

A small model will happily emit a <create_task> chain, claim progress, and
hand control back without writing a line of code. The agent now pushes
straight into implementation instead of ending the run.
"""
import pytest

from src.core.task_manager import TaskManager
from src.core.task_decomposition import SubtaskStore


def _plan_only_agent(tmp_path, monkeypatch, work_mode="Build",
                     inspect_only=False):
    from unittest.mock import MagicMock
    import src.core.agent as am
    provider = MagicMock()
    # Iteration 1: tasks only. Iteration 2+: real file. Then COMPLETE.
    turns = {"n": 0}

    def stream(*a, **k):
        turns["n"] += 1
        if turns["n"] == 1:
            listing = "<run_command>list_files</run_command>" if inspect_only else ""
            return iter(["<create_task>Write todo.py</create_task>"
                         "<create_task>Write test_todo.py</create_task>"
                         + listing])
        if turns["n"] == 2:
            return iter(['<create_file path="todo.py">print("todo")\n'
                         'def add(t):\n    return t + " added"\n</create_file>'])
        return iter(["Done, todo.py implements add()."])

    provider.stream_chat = stream
    provider.chat.return_value = "COMPLETE"
    provider.is_simple_request.return_value = False
    monkeypatch.setattr(am, "DATA_DIR", tmp_path)
    monkeypatch.setattr(am, "MEMORY_FILE", tmp_path / "mem.json")
    agent = am.Agent(provider, "forgeai", project_path=str(tmp_path),
                     mode="developer", work_mode=work_mode)
    agent.task_manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    agent.subtask_store = SubtaskStore(tmp_path / "subtasks.json")
    agent.checkpoints = am.TaskCheckpointStore(tmp_path / "cp.json")
    agent.change_set = None
    agent.plan = lambda r: []
    return agent, turns


MISSION = ("Build a working command-line todo app in this project now and "
           "decide everything yourself")


def test_plan_only_turn_continues_into_implementation(tmp_path, monkeypatch):
    agent, turns = _plan_only_agent(tmp_path, monkeypatch)
    result = agent.run_stream(MISSION)
    assert turns["n"] >= 2, "the run ended on the plan-only turn"
    assert (tmp_path / "todo.py").exists(), "no artifact was ever written"
    assert result["success"] is True
    assert agent._current_operation in ("idle", "completed", "validating")


def test_plan_only_turn_is_not_a_stall(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    agent.run_stream(MISSION)
    stored = agent.checkpoints.recent(limit=1)[0]
    assert stored["status"] == "completed", stored


def test_nudge_names_the_pending_task(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    goal = agent.task_manager.create_goal("Mission: todo", MISSION)
    agent._mission_goal_id = goal.id
    agent.task_manager.create_task("Write todo.py", "")
    assert agent._first_pending_task() == "Write todo.py"


@pytest.fixture(autouse=True)
def _isolate_task_store(tmp_path, monkeypatch):
    """No test in this file may write to the real data/tasks.json.

    Mission runs create goals and subtasks; without this the suite would
    leave 'Write todo.py' rows in the user's own task list.
    """
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    return tmp_path


def test_first_pending_task_is_empty_without_mission(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    assert agent._first_pending_task() == ""


def test_first_pending_task_skips_completed(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    goal = agent.task_manager.create_goal("Mission: todo", MISSION)
    agent._mission_goal_id = goal.id
    done = agent.task_manager.create_task("Write todo.py", "")
    later = agent.task_manager.create_task("Write tests", "")
    agent.task_manager.complete_task(done.id)
    assert agent._first_pending_task() == "Write tests"
    assert later.id != done.id


def test_decomposition_subtasks_are_aimed_first(tmp_path, monkeypatch):
    """After decomposition the first pending subtask is the next thing to do."""
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    agent._ensure_mission_goal(MISSION)
    first = agent._first_pending_task()
    assert first.endswith("- Survey"), first


def test_ask_mode_does_not_push_implementation(tmp_path, monkeypatch):
    """Read-only modes must not be forced into a build loop."""
    agent, turns = _plan_only_agent(tmp_path, monkeypatch, work_mode="Ask")
    agent.run_stream("What is the capital of France?")
    assert turns["n"] == 1, "Ask mode continued into a second turn"


def test_pending_mission_tasks_lists_open_chain(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    goal = agent.task_manager.create_goal("Mission: todo", MISSION)
    agent._mission_goal_id = goal.id
    first = agent.task_manager.create_task("Write todo.py", "")
    second = agent.task_manager.create_task("Write tests", "")
    agent.task_manager.link_task_to_goal(goal.id, first.id)
    agent.task_manager.link_task_to_goal(goal.id, second.id)
    assert agent._pending_mission_tasks() == ["Write todo.py", "Write tests"]
    agent.task_manager.complete_task(first.id)
    assert agent._pending_mission_tasks() == ["Write tests"]
    agent.task_manager.complete_task(second.id)
    assert agent._pending_mission_tasks() == []


def test_pending_mission_tasks_empty_without_goal_or_chain(tmp_path, monkeypatch):
    agent, _ = _plan_only_agent(tmp_path, monkeypatch)
    assert agent._pending_mission_tasks() == []
    goal = agent.task_manager.create_goal("Mission: todo", MISSION)
    agent._mission_goal_id = goal.id
    assert agent._pending_mission_tasks() == []  # goal has no linked tasks
    agent.task_manager.create_task("unlinked", "")
    assert agent._pending_mission_tasks() == []  # unlinked tasks do not gate


def test_chain_gate_is_bounded_so_missions_cannot_deadlock(tmp_path, monkeypatch):
    """A chain that never drains must still let the mission finish."""
    from unittest.mock import MagicMock
    import src.core.agent as am
    provider = MagicMock()
    provider.stream_chat = lambda *a, **k: iter(
        ['<create_file path="todo.py">def add(t):\n    return t\n</create_file>'])
    provider.chat.return_value = "COMPLETE"
    provider.is_simple_request.return_value = False

    agent = am.Agent(provider, "forgeai", project_path=str(tmp_path),
                     mode="developer", work_mode="Build")
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "s.json")
    agent.checkpoints = am.TaskCheckpointStore(tmp_path / "cp.json")
    agent.change_set = None
    agent.plan = lambda r: []
    # Decomposition creates Survey/Implement/Verify that nothing will finish.
    agent.run_stream(MISSION)
    goal = agent.task_manager.get_all_goals()[0]
    assert goal.status == "completed", "an undrainable chain blocked the mission"


def test_early_complete_verdict_cannot_drain_a_task_chain(tmp_path, monkeypatch):
    """A COMPLETE verdict after the first file must not end the mission."""
    from unittest.mock import MagicMock
    import src.core.agent as am
    provider = MagicMock()
    turns = {"n": 0}

    def stream(*a, **k):
        turns["n"] += 1
        if turns["n"] == 1:
            return iter(['<create_file path="todo.py">def add(t):\n    return t\n</create_file>'])
        return iter(["All done! Everything is complete."])

    provider.stream_chat = stream
    provider.chat.return_value = "COMPLETE"   # premature success, always
    provider.is_simple_request.return_value = False

    agent = am.Agent(provider, "forgeai", project_path=str(tmp_path),
                     mode="developer", work_mode="Build")
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "s.json")
    agent.checkpoints = am.TaskCheckpointStore(tmp_path / "cp.json")
    agent.change_set = None
    agent.plan = lambda r: []
    agent.run_stream(MISSION)

    assert turns["n"] >= 2, "the chain gate let a premature COMPLETE end the run"
    goal = agent.task_manager.get_all_goals()[0]
    assert goal.status == "active", "mission ended with open tasks"


def test_inspection_only_turn_is_still_pushed(tmp_path, monkeypatch):
    """Listing the project is not building — the push must still fire.

    This is the exact live failure: the model emitted <create_task> tags plus
    <run_command>list_files</run_command> and stopped.
    """
    agent, turns = _plan_only_agent(tmp_path, monkeypatch, inspect_only=True)
    agent.run_stream(MISSION)
    assert turns["n"] >= 2, "inspection counted as delivery"
    assert (tmp_path / "todo.py").exists()


def test_shim_commands_are_marked_as_inspection(tmp_path):
    from src.core.executor import AutonomousExecutor
    out = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>list_files</run_command>")
    assert out.commands_run[0]["shim"] is True
    # A real command is NOT marked.
    real = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>python --version</run_command>")
    assert real.commands_run[0].get("shim") is not True


def test_stall_guard_still_catches_a_pure_prose_run(tmp_path, monkeypatch):
    """The new push must not mask a run that builds nothing at all."""
    from src.core.agent import Agent
    from unittest.mock import MagicMock
    import src.core.agent as am
    provider = MagicMock()
    provider.stream_chat = lambda *a, **k: iter(
        ["I will start now. ", "Let me map the project. ",
         "Next I will design it."])
    provider.chat.return_value = "COMPLETE"
    provider.is_simple_request.return_value = False
    agent = am.Agent(provider, "forgeai", project_path=str(tmp_path),
                     mode="developer", work_mode="Build")
    agent.task_manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    agent.subtask_store = SubtaskStore(tmp_path / "s.json")
    agent.checkpoints = am.TaskCheckpointStore(tmp_path / "cp.json")
    agent.change_set = None
    agent.plan = lambda r: []
    agent.run_stream(MISSION)
    stored = agent.checkpoints.recent(limit=1)[0]
    assert stored["status"] == "failed", stored
