"""Tests for ForgeAI autonomous systems: startup, recovery, audit,
decomposition, workflow, validation, filesafety, scripts, blender
skills, developer console, and the tool-framework health layer."""
import json
from pathlib import Path

import pytest


# ── Startup ────────────────────────────────────────────────────────────

def test_startup_respects_dependency_order():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Tools", ["Memory", "Database"], True, "1.0",
                                  lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("Database", [], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("Memory", [], True, "1.0", lambda: (True, "ok")))
    order = mgr.resolve_order()
    assert order.index("Memory") < order.index("Tools")
    assert order.index("Database") < order.index("Tools")
    report = mgr.run(wait_seconds=0.1)
    assert report["ready"] is True
    assert report["modules"]["Tools"]["status"] == "OK"


def test_startup_cycle_and_unknown_dep_fail_safely():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("A", ["B"], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("B", ["A"], True, "1.0", lambda: (True, "ok")))
    report = mgr.run(wait_seconds=0.1)
    assert report["ready"] is False
    assert "Circular" in report["error"]

    mgr2 = StartupManager()
    mgr2.register(ModuleDescriptor("A", ["Ghost"], True, "1.0", lambda: (True, "ok")))
    report2 = mgr2.run(wait_seconds=0.1)
    assert report2["ready"] is False


def test_startup_optional_waiting_does_not_block():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Model", [], True, "1.0", lambda: (True, "ready")))
    mgr.register(ModuleDescriptor("Browser", ["Model"], False, "1.0",
                                  lambda: (False, "not installed")))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is True
    assert report["modules"]["Browser"]["status"] == "WAITING"


def test_startup_critical_failure_blocks_activation():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Model", [], True, "1.0",
                                  lambda: (False, "server down")))
    mgr.register(ModuleDescriptor("Tools", ["Model"], True, "1.0",
                                  lambda: (True, "ok")))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is False
    assert report["modules"]["Model"]["status"] == "FAILED"
    assert report["modules"]["Tools"]["status"] == "FAILED"
    assert "Blocked by failed dependencies" in report["modules"]["Tools"]["detail"]


def test_startup_report_format():
    from src.core.startup import StartupManager, ModuleDescriptor, format_report
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Memory", [], True, "1.0", lambda: (True, "ok")))
    text = format_report(mgr.run(wait_seconds=0.1))
    assert "Memory: OK" in text
    assert "activated" in text


# ── Recovery ───────────────────────────────────────────────────────────

def test_recovery_categorization():
    from src.core.recovery import categorize
    assert categorize(TimeoutError("timed out"))["category"] == "transient"
    assert categorize(TimeoutError("timed out"))["recoverable"] is True
    assert categorize(FileNotFoundError("no such file"))["category"] == "not_found"
    assert categorize(PermissionError("denied"))["category"] == "permission"
    assert categorize(ValueError("bad value"))["category"] == "logic"
    assert categorize(ValueError("bad value"))["recoverable"] is False
    assert categorize(MemoryError("out of memory"))["category"] == "resource"


def test_recovery_crash_log_and_snapshot(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "recovery")
    path = rec.log_crash("test-source", ValueError("boom"))
    assert path.exists()
    assert "boom" in path.read_text(encoding="utf-8")
    snap = rec.save_snapshot("mod", {"a": 1})
    assert snap.exists()
    loaded = rec.load_snapshot("mod")
    assert loaded["state"] == {"a": 1}


def test_recovery_restart_registry(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "recovery")
    registry = rec.RestartRegistry()
    calls = []
    registry.register("worker", lambda: calls.append(1) or True,
                      lambda: {"n": 1})
    out = registry.restart("worker")
    assert out["ok"] is True
    assert calls == [1]
    missing = registry.restart("ghost")
    assert missing["ok"] is False


def test_recovery_handle_failure_pipeline(tmp_path, monkeypatch):
    from src.core import recovery as rec
    monkeypatch.setattr(rec, "CRASH_LOG", tmp_path / "crash.log")
    monkeypatch.setattr(rec, "SNAPSHOT_DIR", tmp_path / "recovery")
    out = rec.handle_failure("agent", ValueError("bad"), state={"step": 2})
    assert out["diagnosis"]["category"] == "logic"
    assert out["snapshot"].endswith(".json")
    assert out["recovery"]["attempted"] is False


def test_recovery_find_interrupted(tmp_path):
    from src.core import recovery as rec
    from src.core.task_manager import TaskManager
    tm = TaskManager(tasks_file=tmp_path / "tasks.json",
                     goals_file=tmp_path / "goals.json")
    goal = tm.create_goal("G", "desc")
    out = rec.find_interrupted(task_manager=tm)
    assert any(g["id"] == goal.id for g in out["active_goals"])


# ── Audit ──────────────────────────────────────────────────────────────

def test_audit_detects_missing_files_and_config(tmp_path):
    from src.core.audit import SelfAudit
    audit = SelfAudit(project_root=tmp_path,
                      settings={"font_size": "huge", "threads": 11})
    report = audit.run()
    assert report.score < 100
    areas = {i.area for i in report.issues}
    assert "files" in areas  # required paths missing under tmp root
    assert "config" in areas  # font_size wrong type
    assert report.recommendations


def test_audit_detects_corrupt_database(tmp_path):
    from src.core.audit import SelfAudit
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_settings.json").write_text("{}", encoding="utf-8")
    (data / "tasks.json").write_text("{broken", encoding="utf-8")
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    assert any(i.area == "database" for i in report.issues)


def test_audit_clean_project_scores_high(tmp_path):
    from src.core.audit import SelfAudit, REQUIRED_PATHS
    for rel in REQUIRED_PATHS:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}" if p.suffix == ".json" else "# ok", encoding="utf-8")
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    assert report.score >= 90


# ── Task manager additions ─────────────────────────────────────────────

def test_goal_linking_subgoals_completion(tmp_path):
    from src.core.task_manager import TaskManager
    tm = TaskManager(tasks_file=tmp_path / "tasks.json",
                     goals_file=tmp_path / "goals.json")
    goal = tm.create_goal("Big", "do things")
    task = tm.create_task("Step", "first step")
    tm.link_task_to_goal(goal.id, task.id)
    tm.add_sub_goal(goal.id, "Phase 1")
    fetched = tm.get_goal(goal.id)
    assert task.id in fetched.tasks
    assert "Phase 1" in fetched.sub_goals
    tm.complete_goal(goal.id)
    assert tm.get_goal(goal.id).status == "completed"
    assert tm.get_goal(goal.id).progress == 100
    with pytest.raises(KeyError):
        tm.link_task_to_goal("nope", task.id)


# ── Decomposition ──────────────────────────────────────────────────────

def test_decomposer_fallback_without_llm():
    from src.core.task_decomposition import Decomposer
    subs = Decomposer(None).decompose("Build a thing", "")
    assert len(subs) == 3
    assert all(s["title"] and s["description"] for s in subs)


def test_decomposer_uses_numbered_steps():
    from src.core.task_decomposition import Decomposer
    subs = Decomposer(None).decompose("Goal", "1. First\n2. Second\n3. Third")
    assert len(subs) == 3
    assert "First" in subs[0]["description"]


def test_plan_goal_links_ordered_tasks(tmp_path):
    from src.core.task_manager import TaskManager
    from src.core.task_decomposition import SubtaskStore, Decomposer, plan_goal
    tm = TaskManager(tasks_file=tmp_path / "tasks.json",
                     goals_file=tmp_path / "goals.json")
    store = SubtaskStore(tmp_path / "subtasks.json")
    goal = tm.create_goal("Mission", "1. Alpha\n2. Beta")
    subs = Decomposer(None).decompose(goal.title, goal.description)
    ids = plan_goal(tm, store, goal.id, subs)
    assert len(ids) == 2
    assert store.ready_tasks(goal.id) == [ids[0]]  # second waits on first
    store.set_status(ids[0], "completed")
    assert store.ready_tasks(goal.id) == [ids[1]]
    assert store.progress(goal.id) == 50


# ── Workflow ───────────────────────────────────────────────────────────

def test_workflow_record_suggest_chain(tmp_path):
    from src.core.workflow import WorkflowStore
    store = WorkflowStore(tmp_path / "workflows.json")
    chain = [{"tool": "read_file", "inputs": {"path": "x.py"}}]
    store.record("read-then-answer", chain, True, request_hint="read the login file")
    store.record("read-then-answer", chain, False)
    assert store.success_rate("read-then-answer") == 0.5
    suggestions = store.suggest("please read the login module")
    assert suggestions and suggestions[0]["name"] == "read-then-answer"
    store.record("other", [{"tool": "terminal", "inputs": {}}], True)
    combined = store.chain("read-then-answer", "other", "combo")
    assert len(combined["chain"]) == 2


# ── Validation ─────────────────────────────────────────────────────────

def test_validation_pass_and_fail(tmp_path):
    from src.core.validation import verify_completion
    good = tmp_path / "out.txt"
    good.write_text("data", encoding="utf-8")
    ok_report = verify_completion(
        response="done", artifacts=[str(good)], tool_results=[],
        project_path=tmp_path, expected_files=["out.txt"])
    assert ok_report.passed is True
    bad_report = verify_completion(
        response="done", artifacts=[], tool_results=[],
        project_path=tmp_path, expected_files=["missing.txt"])
    assert bad_report.passed is False
    assert any(not c.ok for c in bad_report.checks)
    empty = verify_completion(response="", artifacts=[], tool_results=[],
                              project_path=tmp_path)
    assert empty.passed is False
    failed_cmd = verify_completion(
        response="ran", artifacts=[], project_path=tmp_path,
        tool_results=[{"tool": "terminal",
                       "result": {"success": False, "returncode": 1}}])
    assert failed_cmd.passed is False


# ── Filesafety ─────────────────────────────────────────────────────────

def test_filesafety_backup_rollback_verify(tmp_path):
    from src.core.filesafety import BackupManager
    mgr = BackupManager(root=tmp_path / "backups", keep=3)
    target = tmp_path / "doc.txt"
    assert mgr.backup(target) is None  # nothing to back up
    target.write_text("v1", encoding="utf-8")
    snap = mgr.backup(target)
    assert snap is not None and snap.exists()
    target.write_text("v2", encoding="utf-8")
    assert mgr.verify_write(target)
    assert mgr.rollback(target) is True
    assert target.read_text(encoding="utf-8") == "v1"
    assert mgr.detect_loss(target, previous_size=5) is False
    target.write_text("", encoding="utf-8")
    assert mgr.detect_loss(target, previous_size=5) is True


def test_file_tools_backup_and_no_overwrite(tmp_path):
    from src.tools.file_ops import FileWriteTool, FileCreateTool
    root = str(tmp_path)
    (tmp_path / "a.txt").write_text("original", encoding="utf-8")
    out = FileWriteTool().execute(None, {"path": "a.txt", "content": "new"}, root)
    assert out["success"] is True
    assert out.get("backup")  # backup taken before overwrite
    denied = FileCreateTool().execute(None, {"path": "a.txt", "content": "x"}, root)
    assert denied["success"] is False
    assert "already exists" in denied["error"]
    created = FileCreateTool().execute(None, {"path": "b.txt", "content": "hi"}, root)
    assert created["success"] is True


# ── Script patterns ────────────────────────────────────────────────────

def test_script_patterns_record_match():
    from src.core.script_patterns import ScriptPatternStore, looks_like_script_success
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        store = ScriptPatternStore(Path(td) / "patterns.json")
        store.record("count-lines", "print(open('f').read().count(chr(10)))",
                     "count lines in a file", validated_output="42")
        hits = store.match("how do I count lines in a file with python")
        assert hits and hits[0]["name"] == "count-lines"
        assert looks_like_script_success("42\n") is True
        assert looks_like_script_success("Traceback: boom") is False
        assert looks_like_script_success("") is False


# ── Blender skills ─────────────────────────────────────────────────────

def test_blender_skills_registry():
    from src.core import blender_skills as bs
    skills = bs.list_skills()
    names = {s["name"] for s in skills}
    for expected in ("import_asset", "export_asset", "analyze_scene",
                     "create_object", "assign_material", "process_geometry",
                     "optimize_asset", "generate_environment"):
        assert expected in names
    script = bs.render_skill("create_object", {"primitive": "cube",
                                               "name": "Box", "location": [1, 0, 0],
                                               "scale": None})
    assert "Box" in script and "bpy" in script
    compile(script, "<skill>", "exec")  # rendered script is valid Python
    with pytest.raises(KeyError):
        bs.render_skill("nope", {})


# ── Developer console ──────────────────────────────────────────────────

def test_developer_unknown_command_and_memory(tmp_path):
    from src.core.developer import DeveloperConsole, COMMANDS
    console = DeveloperConsole({})
    bad = console.run("nonsense")
    assert bad["ok"] is False
    mem = tmp_path / "memory.json"
    mem.write_text(json.dumps([{"kind": "preference", "text": "likes dark mode"}]),
                   encoding="utf-8")
    out = DeveloperConsole({"memory_file": str(mem)}).run("memory_inspection")
    assert out["ok"] is True
    assert out["data"]["count"] == 1
    assert set(COMMANDS) >= {"system_audit", "health_check", "tool_inspection",
                             "error_diagnosis", "workflow_inspection"}


def test_developer_tool_inspection_with_fake_registry():
    from src.core.developer import DeveloperConsole

    class FakeRegistry:
        def list_tools(self):
            return ["read_file"]
        def has_tool(self, name):
            return True
        def describe(self, name):
            return "reads files"

    out = DeveloperConsole(
        {"registry_factory": FakeRegistry}).run("tool_inspection")
    assert out["ok"] is True
    assert out["data"]["count"] == 1


def test_developer_error_diagnosis_runs():
    from src.core.developer import DeveloperConsole
    out = DeveloperConsole({}).run("error_diagnosis")
    assert out["ok"] is True
    assert "interrupted" in out["data"]


# ── Registry health layer ──────────────────────────────────────────────

def test_registry_tool_status_and_health(tmp_path):
    from src.tools.registry import ToolRegistry
    reg = ToolRegistry(str(tmp_path), desktop_operator_enabled=True)
    status = reg.tool_status()
    assert status["available"] >= 1
    meta = reg.tool_metadata("write_file")
    assert meta["permission"] == "write"
    assert "backup" in meta["limitations"]
    assert reg.tool_metadata("desktop_operator")["permission"] == "control"
    reg.execute("read_file", {"path": "missing.txt"})
    assert reg._health["read_file"]["failures"] >= 1
    (tmp_path / "ok.txt").write_text("hi", encoding="utf-8")
    reg.execute("read_file", {"path": "ok.txt"})
    assert reg._health["read_file"]["runs"] >= 2
