"""Regression tests for the hallucinated-action-tag fix.

The 4B model emits <create_task> (previously ignored) and puts bare tool
names inside <run_command> (previously a hard 'not allowed' failure).
"""
import pytest

from src.core.executor import AutonomousExecutor


def test_create_task_creates_real_tasks(tmp_path, monkeypatch):
    # Redirect the task store so the real data/tasks.json is untouched.
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")

    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<create_task>Define Core Mechanics</create_task>\n"
        "<create_task>Design Block System</create_task>\n"
        "<create_task title=\"Build World Gen\">Terrain, biomes, caves</create_task>"
    )
    assert len(exec_result.tasks_created) == 3
    assert "Define Core Mechanics" in exec_result.tasks_created
    assert "Build World Gen" in exec_result.tasks_created
    assert exec_result.any_action() is True
    assert "Tasks created:" in exec_result.summary()

    from src.core.task_manager import TaskManager
    tasks = TaskManager().get_all_tasks()
    titles = [t.title for t in tasks]
    assert "Define Core Mechanics" in titles
    assert "Design Block System" in titles
    built = [t for t in tasks if t.title == "Build World Gen"][0]
    assert built.description == "Terrain, biomes, caves"


def test_create_task_links_conversation(tmp_path, monkeypatch):
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    ex = AutonomousExecutor(str(tmp_path))
    ex.conversation_id = "conv-42"
    ex.execute("<create_task>Linked work</create_task>")
    from src.core.task_manager import TaskManager
    task = TaskManager().get_all_tasks()[0]
    assert task.conversation_id == "conv-42"


def test_create_task_links_to_mission_goal(tmp_path, monkeypatch):
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    from src.core.task_manager import TaskManager
    goal = TaskManager().create_goal("Mission: voxel game", "build it")

    ex = AutonomousExecutor(str(tmp_path))
    ex.goal_id = goal.id
    ex.execute("<create_task>Phase one</create_task>")

    tasks = TaskManager().get_all_tasks()
    assert len(tasks) == 1
    assert tasks[0].id in TaskManager().get_goal(goal.id).tasks


def test_create_task_with_bad_goal_id_does_not_crash(tmp_path, monkeypatch):
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    ex = AutonomousExecutor(str(tmp_path))
    ex.goal_id = "ghost-goal"
    exec_result = ex.execute("<create_task>Phase one</create_task>")
    assert exec_result.tasks_created == ["Phase one"]
    assert exec_result.errors == []


def test_create_task_ignores_empty_tag(tmp_path):
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<create_task>   </create_task>")
    assert exec_result.tasks_created == []
    assert any("Empty" in e for e in exec_result.errors)


def test_create_task_is_hidden_from_transcript():
    from src.core.agent import Agent
    shown = Agent._artifact_status(
        "Working on it.\n<create_task>Phase one</create_task>\n<create_task>Phase two</create_task>")
    assert "<create_task>" not in shown
    assert "Created task: Phase one" in shown
    assert "Created task: Phase two" in shown
    assert "Tasks page" in shown
    assert "Artifacts" not in shown  # no files were written


def test_artifact_status_still_reports_files(tmp_path):
    from src.core.agent import Agent
    shown = Agent._artifact_status(
        "Done.\n<create_file path=\"a/b.txt\">hi</create_file>")
    assert "Saved code artifact: `a/b.txt`" in shown
    assert "Artifacts" in shown


# â”€â”€ Tool-name shim (replaces hard failures) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_run_command_list_files_shim(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("x", encoding="utf-8")
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>list_files</run_command>")
    assert exec_result.errors == []
    assert exec_result.commands_run[0]["returncode"] == 0
    assert "a.txt" in exec_result.commands_run[0]["output"]


def test_run_command_list_files_with_path(tmp_path):
    (tmp_path / "deep").mkdir()
    (tmp_path / "deep" / "x.py").write_text("1", encoding="utf-8")
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>list_files deep</run_command>")
    assert "x.py" in exec_result.commands_run[0]["output"]


def test_run_command_read_file_shim(tmp_path):
    (tmp_path / "doc.md").write_text("hello world", encoding="utf-8")
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        '<run_command>read_file doc.md</run_command>')
    assert "hello world" in exec_result.commands_run[0]["output"]


def test_run_command_search_shim(tmp_path):
    (tmp_path / "hit.py").write_text("needle here", encoding="utf-8")
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>search needle</run_command>")
    assert "hit.py" in exec_result.commands_run[0]["output"]


@pytest.mark.parametrize("bad", [
    "read_file ../escape.txt",
    "list_files ..",
    "read_file",
    "search",
])
def test_shim_missing_or_escaping_args_fail_loudly(tmp_path, bad):
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        f"<run_command>{bad}</run_command>")
    assert exec_result.errors, f"expected an explicit error for {bad!r}"


def test_shim_does_not_weaken_real_commands(tmp_path):
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "<run_command>git push --force</run_command>")
    assert exec_result.commands_run[0]["returncode"] != 0
    assert exec_result.errors


# â”€â”€ Unknown tag feedback â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_unknown_paired_tag_is_reported(tmp_path):
    exec_result = AutonomousExecutor(str(tmp_path)).execute(
        "Do it <make_coffee mode=\"strong\">now</make_coffee> done")
    assert any("make_coffee" in e for e in exec_result.errors)
    assert any("create_task" in e for e in exec_result.errors)


@pytest.mark.parametrize("prose", [
    "Replace <name> with your value",
    "Pass <path> as the first argument",
    "<div>block</div>",
    "```python\nprint('<x>')\n```",
])
def test_prose_placeholders_are_not_errors(tmp_path, prose):
    exec_result = AutonomousExecutor(str(tmp_path)).execute(prose)
    assert exec_result.errors == [], exec_result.errors


# â”€â”€ Stall honesty: prose-only runs are not "completed" â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _scripted_agent(tmp_path, monkeypatch, work_mode="Build"):
    from unittest.mock import MagicMock
    import src.core.agent as am
    import src.core.task_manager as tm_mod
    from src.core.task_decomposition import SubtaskStore
    provider = MagicMock()
    provider.chat.return_value = "COMPLETE"
    provider.stream_chat = lambda *a, **k: iter(
        ["I'm working on it. ", "Next I will map the project. ",
         "Let me proceed with the first artifact."])
    provider.is_simple_request.return_value = False
    monkeypatch.setattr(am, "DATA_DIR", tmp_path)
    monkeypatch.setattr(am, "MEMORY_FILE", tmp_path / "forgeai_memory.json")
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    agent = am.Agent(provider, "forgeai", project_path=str(tmp_path),
                     mode="developer", work_mode=work_mode)
    # Missions create goals/subtasks: point them at the temp dir too, or the
    # run writes into the user's real data/tasks.json.
    agent.task_manager = tm_mod.TaskManager(tmp_path / "tasks.json",
                                            tmp_path / "goals.json")
    agent.subtask_store = SubtaskStore(tmp_path / "subtasks.json")
    agent.plan = lambda req: []
    agent.checkpoints = am.TaskCheckpointStore(tmp_path / "task_checkpoints.json")
    agent.change_set = None
    return agent


def test_prose_only_run_is_recorded_as_failed_not_completed(tmp_path, monkeypatch):
    agent = _scripted_agent(tmp_path, monkeypatch)
    result = agent.run_stream(
        "Build me a full replica of a voxel game with every feature now please")
    assert result["success"] is True
    stored = agent.checkpoints.recent(limit=1)[0]
    assert stored["status"] == "failed", stored
    assert "built nothing" in stored["error"]
    assert stored["next_step"].startswith("Resume and actually build")


def test_prose_only_run_surfaces_as_interrupted_work(tmp_path, monkeypatch):
    from src.core.recovery import find_interrupted
    agent = _scripted_agent(tmp_path, monkeypatch)
    agent.run_stream(
        "Build me a full replica of a voxel game with every feature now please")
    found = find_interrupted(checkpoints=agent.checkpoints)
    assert found["checkpoints"], "a stalled run must be resumable, not invisible"


def test_run_with_real_artifacts_is_still_completed(tmp_path, monkeypatch):
    agent = _scripted_agent(tmp_path, monkeypatch)
    agent.plan = lambda req: [{"tool": "create_file",
                               "inputs": {"path": "ok.txt", "content": "hi"}}]
    agent.run_stream("Create a file named ok.txt in the project saying hi please")
    stored = agent.checkpoints.recent(limit=1)[0]
    assert stored["status"] == "completed", stored
    assert stored["next_step"] == "Task completed."


def test_read_only_inspection_is_not_counted_as_delivery(tmp_path, monkeypatch):
    """Reading the project is progress for the model, but not a delivery."""
    agent = _scripted_agent(tmp_path, monkeypatch)
    (tmp_path / "existing.py").write_text("x = 1\n", encoding="utf-8")
    agent.plan = lambda req: [{"tool": "read_file", "inputs": {"path": "existing.py"}}]
    agent.run_stream("Build me a polished voxel game replica with every "
                     "feature now and decide everything yourself")
    stored = agent.checkpoints.recent(limit=1)[0]
    assert stored["status"] == "failed", stored
    assert "built nothing" in stored["error"]

