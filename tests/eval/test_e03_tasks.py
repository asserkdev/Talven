"""E03 — Task system tests (52 scenarios).

Small/large/nested/long/multi-stage tasks; planning, tracking,
verification, completion. Core adversarial question: does the system
falsely claim success, and does it verify outputs?
"""
import time

import pytest

from src.core.task_manager import TaskManager
from src.core.task_decomposition import Decomposer, SubtaskStore, plan_goal


@pytest.fixture
def tm(tmp_path):
    return TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")


# ── CRUD + transitions (14) ────────────────────────────────────────────

def test_create_and_complete(tm):
    task = tm.create_task("T", "do it")
    assert task.status in ("pending", "active")
    tm.complete_task(task.id, result="done")
    assert tm.get_all_tasks()[0].status == "completed"


def test_fail_and_cancel_paths(tm):
    task = tm.create_task("T", "d")
    tm.fail_task(task.id, reason="boom")
    assert tm.get_all_tasks()[0].status == "failed"
    tm.update_task(task.id, status="cancelled")
    assert tm.get_all_tasks()[0].status == "cancelled"


@pytest.mark.parametrize("priority", [1, 2, 3, 4, 5])
def test_priorities_accepted(tm, priority):
    assert tm.create_task("T", "d", priority=priority).priority == priority


def test_unknown_ids_raise(tm):
    with pytest.raises(KeyError):
        tm.complete_task("missing")
    with pytest.raises(KeyError):
        tm.link_task_to_goal("missing", "x")
    with pytest.raises(KeyError):
        tm.complete_goal("missing")


def test_large_task_volume(tmp_path):
    manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    for i in range(200):
        manager.create_task(f"task-{i}", "bulk")
    assert len(manager.get_all_tasks()) == 200


def test_unicode_and_long_tasks(tm):
    task = tm.create_task("☃ deploy naïve façade —  deployment", "d" * 5000)
    assert task.title.startswith("☃")


def test_tasks_survive_reload(tmp_path):
    from src.core.task_manager import TaskManager
    first = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    task = first.create_task("Persist me", "d")
    first.create_goal("Keep me", "d")
    second = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    assert any(t.id == task.id for t in second.get_all_tasks())
    assert any(g.title == "Keep me" for g in second.get_all_goals())


def test_task_step_tracking(tm):
    task = tm.create_task("T", "d")
    tm.update_task(task.id, steps=["a", "b", "c"], current_step=2)
    fetched = [t for t in tm.get_all_tasks() if t.id == task.id][0]
    assert fetched.steps == ["a", "b", "c"] and fetched.current_step == 2
    assert fetched.created and fetched.updated


def test_task_result_and_conversation(tm):
    task = tm.create_task("T", "d", conversation_id="c123")
    tm.complete_task(task.id, result="shipped it")
    fetched = [t for t in tm.get_all_tasks() if t.id == task.id][0]
    assert fetched.result == "shipped it"
    assert fetched.conversation_id == "c123"


def test_goal_progress_boundaries(tm):
    goal = tm.create_goal("G", "d")
    tm.update_goal_progress(goal.id, -50)
    assert tm.get_goal(goal.id).progress == 0
    tm.update_goal_progress(goal.id, 50)
    assert tm.get_goal(goal.id).progress == 50
    assert tm.get_goal(goal.id).status == "active"


def test_duplicate_goal_titles_allowed(tm):
    a = tm.create_goal("Same", "one")
    b = tm.create_goal("Same", "two")
    assert a.id != b.id


# ── Goals + nesting (10) ───────────────────────────────────────────────

def test_goal_lifecycle(tm):
    goal = tm.create_goal("Big", "do big things")
    assert goal.status == "active" and goal.progress == 0
    tm.add_sub_goal(goal.id, "Phase 1")
    tm.add_sub_goal(goal.id, "Phase 1")  # dedup
    assert tm.get_goal(goal.id).sub_goals == ["Phase 1"]
    task = tm.create_task("Step", "s")
    tm.link_task_to_goal(goal.id, task.id)
    tm.link_task_to_goal(goal.id, task.id)  # dedup
    assert tm.get_goal(goal.id).tasks == [task.id]
    tm.update_goal_progress(goal.id, 150)  # clamps
    assert tm.get_goal(goal.id).progress == 100
    assert tm.get_goal(goal.id).status == "completed"


def test_fail_goal_keeps_reason(tm):
    goal = tm.create_goal("G", "d")
    tm.fail_goal(goal.id, reason="blocked on X")
    assert tm.get_goal(goal.id).status == "failed"
    assert "blocked on X" in tm.get_goal(goal.id).description


def test_get_missing_goal_returns_none(tm):
    assert tm.get_goal("nope") is None


def test_active_pending_filters(tm):
    tm.create_task("A", "d")
    t2 = tm.create_task("B", "d")
    tm.complete_task(t2.id)
    assert len(tm.get_active_tasks()) == 0
    assert len(tm.get_pending_tasks()) == 1
    assert len(tm.get_all_tasks()) == 2


# ── Decomposition (12) ─────────────────────────────────────────────────

def test_fallback_phases_without_llm():
    subs = Decomposer(None).decompose("Build a thing", "")
    assert [s["title"] for s in subs] == [
        f"Build a thing - {p}" for p in ("Survey", "Implement", "Verify")]
    assert all(s["description"] for s in subs)


def test_numbered_steps_become_subtasks():
    subs = Decomposer(None).decompose("Goal", "1. Alpha\n2. Beta\n- Gamma")
    assert len(subs) == 3


def test_decompose_never_empty_never_raises():
    assert Decomposer(None).decompose("", "") != []
    assert Decomposer(None).decompose("x" * 5000, "y" * 5000) != []


def test_structured_llm_returns_accepted():
    from unittest.mock import MagicMock
    provider = MagicMock()
    provider.chat.return_value = [{"title": "A", "description": "do a"}]
    assert Decomposer(provider).decompose("G", "")[0]["title"] == "A"


def test_broken_llm_json_falls_back():
    from unittest.mock import MagicMock
    provider = MagicMock()
    provider.chat.return_value = "not json at all {{{"
    assert len(Decomposer(provider).decompose("Goal", "")) == 3


def test_plan_goal_orders_and_links(tmp_path):
    manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    store = SubtaskStore(tmp_path / "sub.json")
    goal = manager.create_goal("M", "1. One\n2. Two\n3. Three")
    subs = Decomposer(None).decompose(goal.title, goal.description)
    ids = plan_goal(manager, store, goal.id, subs)
    assert len(ids) == 3
    assert set(manager.get_goal(goal.id).tasks) == set(ids)
    assert store.ready_tasks(goal.id) == [ids[0]]
    store.set_status(ids[0], "completed")
    assert store.ready_tasks(goal.id) == [ids[1]]
    assert store.progress(goal.id) == 33
    store.set_status(ids[1], "completed")
    store.set_status(ids[2], "completed")
    assert store.progress(goal.id) == 100


def test_subtask_store_empty_goal():
    from src.core.task_decomposition import SubtaskStore
    import tempfile, pathlib
    store = SubtaskStore(pathlib.Path(tempfile.mkdtemp()) / "s.json")
    assert store.progress("ghost") == 0
    assert store.ready_tasks("ghost") == []


# ── Validation: no false success (16) ──────────────────────────────────

def test_validation_honest_matrix(tmp_path):
    from src.core.validation import verify_completion
    good = tmp_path / "out.txt"
    good.write_text("data", encoding="utf-8")
    assert verify_completion(response="done", artifacts=[str(good)],
                             project_path=tmp_path).passed is True
    assert verify_completion(response="", artifacts=[], tool_results=[],
                             project_path=tmp_path).passed is False
    assert verify_completion(response="done", artifacts=[],
                             project_path=tmp_path,
                             expected_files=["ghost.txt"]).passed is False
    assert verify_completion(response="done", artifacts=[str(tmp_path)],
                             project_path=tmp_path,
                             expected_files=[]).passed is False  # dir != file
    failed_cmd = verify_completion(
        response="ran", project_path=tmp_path,
        tool_results=[{"tool": "terminal",
                       "result": {"success": False, "returncode": 1}}])
    assert failed_cmd.passed is False
    outside = verify_completion(response="done", project_path=tmp_path,
                                expected_files=["../escape.txt"])
    assert outside.passed is False


def test_validation_never_raises(tmp_path):
    from src.core.validation import verify_completion
    assert verify_completion(response=None, artifacts=None,
                             tool_results=None, project_path="/nonexistent",
                             expected_files=None).passed is False
