"""E07 — Recovery tests (42 scenarios).

Crashes, module failures, tool failures, lost states, corrupted tasks.
Verify recovery, resume, and state restoration end to end.
"""
import json
import time

import pytest


# ── Error categorization matrix (14) ───────────────────────────────────

@pytest.mark.parametrize("exc,category,recoverable", [
    (TimeoutError("timed out"), "transient", True),
    (ConnectionError("reset"), "transient", True),
    (FileNotFoundError("no such file"), "not_found", False),
    (ModuleNotFoundError("no module"), "not_found", False),
    (PermissionError("denied"), "permission", False),
    (MemoryError("out of memory"), "resource", True),
    (ValueError("bad value"), "logic", False),
    (TypeError("bad type"), "logic", False),
    (KeyError("k"), "logic", False),
    (AttributeError("a"), "logic", False),
    (AssertionError("x"), "logic", False),
    (RuntimeError("llama server exploded"), "external", True),
    (RuntimeError("mysterious"), "unknown", False),
    (OSError("disk full"), "resource", True),
    (BrokenPipeError("broken pipe"), "transient", True),
    (KeyboardInterrupt(), "unknown", False),
    (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"), "unknown", False),
    (StopIteration(), "unknown", False),
])
def test_categorize_matrix(exc, category, recoverable):
    from src.core.recovery import categorize
    out = categorize(exc)
    assert out["category"] == category, out
    assert out["recoverable"] is recoverable
    assert out["hint"] and out["error"]


# ── Crash log + snapshots (8) ──────────────────────────────────────────

def test_crash_log_bounded(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    for i in range(5):
        rec.log_crash("test", ValueError(f"boom-{i}"))
    lines = (tmp_path / "crash.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= rec.MAX_CRASH_LINES
    assert "boom-4" in "\n".join(lines)


def test_snapshot_roundtrip_and_missing(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    path = rec.save_snapshot("mod", {"step": 3})
    assert path.exists()
    assert rec.load_snapshot("mod")["state"] == {"step": 3}
    assert rec.load_snapshot("ghost") is None


def test_snapshot_evil_names_safe(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    path = rec.save_snapshot("../../evil", {"x": 1})
    assert (tmp_path / "snapshots").resolve() in path.resolve().parents


# ── Restart registry (6) ───────────────────────────────────────────────

def test_restart_success_and_state(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    registry = rec.RestartRegistry()
    calls = []
    registry.register("w", lambda: calls.append(1) or True, lambda: {"n": 1})
    out = registry.restart("w")
    assert out["ok"] is True and calls == [1] and out["snapshot"].endswith(".json")


def test_restart_missing_and_raising(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    registry = rec.RestartRegistry()
    assert registry.restart("ghost")["ok"] is False

    def boom():
        raise RuntimeError("nope")

    registry.register("bad", boom)
    assert registry.restart("bad")["ok"] is False
    assert registry.modules() == ["bad"]
    registry.register("good", lambda: True)
    assert sorted(registry.modules()) == ["bad", "good"]


def test_handle_failure_pipeline(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    out = rec.handle_failure("agent", ValueError("bad"), state={"step": 2})
    assert out["diagnosis"]["category"] == "logic"
    assert out["snapshot"].endswith(".json")
    assert out["recovery"]["attempted"] is False
    transient = rec.handle_failure("net", TimeoutError("t"), state={},
                                   restarter=rec.RestartRegistry(),
                                   restart_module="ghost")
    assert transient["recovery"]["attempted"] is True


# ── Interrupted-work discovery (6) ─────────────────────────────────────

def test_find_interrupted_checkpoints(tmp_path):
    from src.core.recovery import find_interrupted
    from src.core.task_checkpoint import TaskCheckpointStore
    store = TaskCheckpointStore(tmp_path / "cp.json")
    active = store.start("A", ".", "c1")
    done = store.start("B", ".", "c1")
    store.update(done["id"], status="completed")
    found = find_interrupted(checkpoints=store)
    ids = [c["id"] for c in found["checkpoints"]]
    assert active["id"] in ids and done["id"] not in ids


def test_find_interrupted_session_and_goals(tmp_path):
    from src.core.recovery import find_interrupted
    from src.core.session_state import SessionState
    from src.core.task_manager import TaskManager
    state = SessionState()
    state.start_task("doing things", "c1", autosave=False)
    tm = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    goal = tm.create_goal("G", "d")
    task = tm.create_task("T", "d")
    tm.fail_task(task.id, reason="x")
    found = find_interrupted(session_state=state, task_manager=tm)
    assert found["session_task"]["task"] == "doing things"
    assert any(g["id"] == goal.id for g in found["active_goals"])
    assert any(t["id"] == task.id for t in found["failed_tasks"])


def test_find_interrupted_empty_is_clean(tmp_path):
    from src.core.recovery import find_interrupted
    found = find_interrupted()
    assert found == {"checkpoints": [], "session_task": None,
                     "active_goals": [], "failed_tasks": []}


def test_find_interrupted_bad_shapes_ignored():
    from src.core.recovery import find_interrupted

    class WeirdCheckpoints:
        def recent(self, limit=50):
            return ["string", None, 42, {"id": "x"}]

    class WeirdTasks:
        def get_active_goals(self):
            raise RuntimeError("down")

        def get_all_tasks(self):
            return ["string", None]

    found = find_interrupted(checkpoints=WeirdCheckpoints(),
                             task_manager=WeirdTasks())
    assert found["checkpoints"] == [] or all(
        isinstance(c, dict) for c in found["checkpoints"])


def test_log_crash_extra_field(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    rec.log_crash("src", ValueError("v"), extra="context-xyz")
    assert "context-xyz" in (tmp_path / "crash.log").read_text(encoding="utf-8")


def test_snapshot_overwrite(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "snapshots")
    rec.save_snapshot("mod", {"v": 1})
    rec.save_snapshot("mod", {"v": 2})
    assert rec.load_snapshot("mod")["state"] == {"v": 2}


# ── ChangeSet torture (8) ──────────────────────────────────────────────

def test_changeset_detects_all_kinds(tmp_path):
    from src.core.change_review import ChangeSet
    (tmp_path / "keep.txt").write_text("same", encoding="utf-8")
    (tmp_path / "mod.txt").write_text("v1", encoding="utf-8")
    (tmp_path / "del.txt").write_text("bye", encoding="utf-8")
    cs = ChangeSet(tmp_path)
    cs.capture_before()
    (tmp_path / "mod.txt").write_text("v2", encoding="utf-8")
    (tmp_path / "del.txt").unlink()
    (tmp_path / "new.txt").write_text("hello", encoding="utf-8")
    kinds = {c["path"]: c["kind"] for c in cs.changes()}
    assert kinds["mod.txt"] == "modified"
    assert kinds["del.txt"] == "deleted"
    assert kinds["new.txt"] == "added"
    assert "keep.txt" not in kinds


def test_changeset_rollback_restores(tmp_path):
    from src.core.change_review import ChangeSet
    (tmp_path / "a.txt").write_text("v1", encoding="utf-8")
    cs = ChangeSet(tmp_path)
    cs.capture_before()
    (tmp_path / "a.txt").write_text("v2", encoding="utf-8")
    (tmp_path / "b.txt").write_text("new", encoding="utf-8")
    restored = cs.rollback()
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "v1"
    assert not (tmp_path / "b.txt").exists()
    assert restored != []


def test_changeset_unicode_nested_and_empty(tmp_path):
    from src.core.change_review import ChangeSet
    nested = tmp_path / "deep" / "deeper"
    nested.mkdir(parents=True)
    (nested / "üñï.txt").write_text("☃ v1", encoding="utf-8")
    cs = ChangeSet(tmp_path)
    cs.capture_before()
    (nested / "üñï.txt").write_text("☃ v2", encoding="utf-8")
    kinds = {c["path"]: c["kind"] for c in cs.changes()}
    assert any(k == "modified" for k in kinds.values())
    assert cs.rollback() != []
    assert (nested / "üñï.txt").read_text(encoding="utf-8") == "☃ v1"


def test_changeset_no_changes_is_quiet(tmp_path):
    from src.core.change_review import ChangeSet
    (tmp_path / "same.txt").write_text("x", encoding="utf-8")
    cs = ChangeSet(tmp_path)
    cs.capture_before()
    assert cs.changes() == []
