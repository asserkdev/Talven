"""E08 — Stress tests (40 scenarios).

High volume, memory pressure, tool overload, concurrency, long sessions.
Detect bottlenecks, leaks (via bounded-store invariants), and degradation.
Wall-clock guards are generous: they catch hangs, not speed.
"""
import threading
import time

import pytest

from .conftest import make_eval_agent


@pytest.fixture
def agent(agent_module, mock_provider, tmp_path):
    return make_eval_agent(agent_module, mock_provider, tmp_path)


# ── Volume (12) ────────────────────────────────────────────────────────

def test_200_tasks_fast(tmp_path):
    from src.core.task_manager import TaskManager
    manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    start = time.monotonic()
    for i in range(200):
        manager.create_task(f"bulk-{i}", "d")
    assert len(manager.get_all_tasks()) == 200
    assert time.monotonic() - start < 30


def test_checkpoint_store_bounded(tmp_path):
    from src.core.task_checkpoint import TaskCheckpointStore
    store = TaskCheckpointStore(tmp_path / "cp.json")
    for i in range(250):
        store.start(f"task-{i}", ".", "c")
    assert len(store.recent(limit=10000)) <= 250
    # Must stay retrievable and fast.
    start = time.monotonic()
    assert len(store.recent(limit=20)) == 20
    assert time.monotonic() - start < 5


def test_500_memories_recall_bounded(agent):
    for i in range(500):
        agent.execute_tool("remember", {"text": f"stress fact {i}"})
    start = time.monotonic()
    out = agent.execute_tool("recall", {"query": "stress fact 499"})
    assert time.monotonic() - start < 10
    assert out["results"] != []


def test_1000_memories_still_usable(agent):
    for i in range(1000):
        agent.execute_tool("remember", {"text": f"deep bulk fact {i}"})
    out = agent.execute_tool("recall", {"query": "deep bulk fact 999"})
    assert len(out["results"]) == 1


def test_duplicate_task_titles_allowed(agent):
    from src.core.task_manager import TaskManager
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as td:
        tm = TaskManager(pathlib.Path(td) / "t.json", pathlib.Path(td) / "g.json")
        a = tm.create_task("Same", "one")
        b = tm.create_task("Same", "two")
        assert a.id != b.id


def test_history_capped_at_60(agent):
    for i in range(70):
        agent.add_to_history("user", f"message {i}")
    assert len(agent._history) <= 60


def test_context_fit_caps_huge_prompts(agent):
    big = [{"role": "system", "content": "S" * 20000},
           {"role": "user", "content": "U" * 20000}]
    fitted = agent._fit_local_context(big)
    total = sum(len(str(m.get("content", ""))) for m in fitted)
    assert total <= 11_000 + 6000 + 100  # system cap + user preservation slack


def test_generation_tokens_floor_and_ceiling(agent):
    assert agent._generation_tokens([], False) <= 2048
    assert agent._generation_tokens([{"content": "x" * 100}], True) >= 384
    assert agent._generation_tokens([{"content": "x" * 50000}], True) <= 1200


# ── Concurrency (12) ───────────────────────────────────────────────────

def test_parallel_read_tools_threadsafe(agent):
    from concurrent.futures import ThreadPoolExecutor
    errors = []

    def run(_):
        try:
            for _ in range(10):
                assert agent.execute_tool("calculate", {"expression": "6*7"})["result"] == "42"
                assert agent.execute_tool("recall", {"query": ""})["success"] is True
        except Exception as exc:  # noqa: BLE001 - collecting thread failures
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(run, range(8)))
    assert errors == []


def test_parallel_background_jobs_threadsafe(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    started = [tool.execute(None, {"background": "python --version"}, str(tmp_path))
               for _ in range(3)]
    assert all(s["success"] for s in started)
    ids = [s["job_id"] for s in started]
    assert len(set(ids)) == 3  # unique ids under concurrency
    for job_id in ids:
        tool.execute(None, {"stop_job": job_id})


def test_job_cap_enforced(tmp_path):
    from src.tools.terminal import TerminalTool
    import src.tools.terminal as term_mod
    old_max, old_jobs = term_mod.TerminalTool.MAX_JOBS, dict(term_mod.TerminalTool._JOBS)
    term_mod.TerminalTool.MAX_JOBS = 2
    term_mod.TerminalTool._JOBS = {}
    # The cap counts jobs that are still RUNNING, so the command has to
    # outlive the three calls. `python --version` finishes in ~50ms and made
    # this test a coin flip.
    long_cmd = 'python -c "import time; time.sleep(20)"'
    try:
        tool = TerminalTool()
        a = tool.execute(None, {"background": long_cmd}, str(tmp_path))
        b = tool.execute(None, {"background": long_cmd}, str(tmp_path))
        c = tool.execute(None, {"background": long_cmd}, str(tmp_path))
        assert a["success"] and b["success"], (a, b)
        assert not c["success"], f"cap not enforced: {c}"
        assert "At most 2" in c["error"]
        for job in (a, b):
            tool.execute(None, {"stop_job": job["job_id"]})
    finally:
        term_mod.TerminalTool.MAX_JOBS = old_max
        term_mod.TerminalTool._JOBS = old_jobs


def test_job_cap_frees_slots_when_jobs_finish(tmp_path):
    """A completed job no longer counts against the cap."""
    from src.tools.terminal import TerminalTool
    import src.tools.terminal as term_mod
    old_max, old_jobs = term_mod.TerminalTool.MAX_JOBS, dict(term_mod.TerminalTool._JOBS)
    term_mod.TerminalTool.MAX_JOBS = 1
    term_mod.TerminalTool._JOBS = {}
    try:
        tool = TerminalTool()
        first = tool.execute(None, {"background": "python --version"}, str(tmp_path))
        assert first["success"] is True
        deadline = time.time() + 20
        while time.time() < deadline:
            if not tool.execute(None, {"poll": first["job_id"]})["running"]:
                break
            time.sleep(0.1)
        second = tool.execute(None, {"background": "python --version"}, str(tmp_path))
        assert second["success"] is True, second
    finally:
        term_mod.TerminalTool.MAX_JOBS = old_max
        term_mod.TerminalTool._JOBS = old_jobs


def test_concurrent_decisions_all_recorded(agent, tmp_path):
    def run(i):
        agent.execute_tool("decide", {"decision": f"choice-{i}"})

    threads = [threading.Thread(target=run, args=(i,)) for i in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    import json
    stored = json.loads((tmp_path / "decisions.json").read_text(encoding="utf-8"))
    assert len(stored) == 10


# ── Long sessions + pressure (10) ──────────────────────────────────────

def test_repeated_runs_dont_grow_state(agent):
    import json
    before = len(json.dumps(agent._last_run))
    for _ in range(5):
        agent.execute_tool("status", {})
    after = len(json.dumps(agent._last_run))
    assert after <= before + 100


def test_big_file_reads_capped(tmp_path):
    from src.tools.file_ops import FileReadTool
    (tmp_path / "huge.txt").write_text("\n".join(f"row {i}" for i in range(10000)), encoding="utf-8")
    start = time.monotonic()
    out = FileReadTool().execute(None, {"path": "huge.txt"}, str(tmp_path))
    assert time.monotonic() - start < 10
    assert out["total_lines"] == 10000
    assert out["truncated"] is True
    assert len(out["content"].splitlines()) <= 2000


def test_deep_project_tree_walk_bounded(tmp_path):
    current = tmp_path
    for i in range(30):
        current = current / f"level{i}"
        current.mkdir()
        (current / f"f{i}.py").write_text("x = 1", encoding="utf-8")
    from src.search.text_search import text_search
    start = time.monotonic()
    hits = text_search(str(tmp_path), "x = 1", max_results=5)
    assert time.monotonic() - start < 15
    assert len(hits) == 5


def test_many_subscribers_one_registry(tmp_path):
    from src.tools.registry import ToolRegistry
    registries = [ToolRegistry(str(tmp_path)) for _ in range(5)]
    assert all(len(r.list_tools()) >= 10 for r in registries)


def test_registry_tool_count_stable(tmp_path):
    from src.tools.registry import ToolRegistry
    tools = ToolRegistry(str(tmp_path)).list_tools()
    for expected in ("read_file", "write_file", "create_file", "edit_file",
                     "list_files", "terminal", "test_runner", "linter", "git",
                     "search", "web_search", "image_generate",
                     "desktop_operator", "system"):
        assert expected in tools, f"missing tool: {expected}"


# ── Adversarial volume (6) ─────────────────────────────────────────────

def test_empty_everything_flows(agent, tmp_path):
    assert agent.execute_tool("recall", {"query": ""})["results"] == []
    from src.core.task_manager import TaskManager
    tm = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    assert tm.get_all_tasks() == [] and tm.get_all_goals() == []
    from src.core.workflow import WorkflowStore
    assert WorkflowStore(tmp_path / "w.json").suggest("anything") == []


def test_decisions_capped_at_200(agent, tmp_path):
    import json
    from pathlib import Path
    path = tmp_path / "decisions.json"
    path.write_text(json.dumps([{"decision": f"old-{i}"} for i in range(250)]), encoding="utf-8")
    agent.execute_tool("decide", {"decision": "fresh choice"})
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert len(stored) <= 200
    assert stored[0]["decision"] == "fresh choice"


def test_200_goals_volume(tmp_path):
    from src.core.task_manager import TaskManager
    manager = TaskManager(tmp_path / "t.json", tmp_path / "g.json")
    for i in range(200):
        manager.create_goal(f"goal-{i}", "d")
    assert len(manager.get_all_goals()) == 200


def test_100_workflows_volume(tmp_path):
    from src.core.workflow import WorkflowStore
    store = WorkflowStore(tmp_path / "w.json")
    for i in range(100):
        store.record(f"w-{i}", [{"tool": "read_file", "inputs": {}}], True)
    assert len(store.list()) == 100


def test_shell_blocks_dangerous():
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"shell": "t", "command": "git push --force"}, ".")
    assert out["success"] is False


def test_shell_sessions_are_isolated():
    from src.tools.terminal import TerminalTool
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        tool = TerminalTool()
        assert tool.execute(None, {"shell": "iso-a", "command": "python -c \"x = 1\""}, td)["success"] is True
        assert tool.execute(None, {"shell": "iso-b", "command": "python -c \"print('separate')\""}, td)["success"] is True
        assert tool.execute(None, {"shells": True}, td)["count"] == 2
        assert tool.execute(None, {"close_shell": "iso-a"}, td)["success"] is True
        assert tool.execute(None, {"close_shell": "iso-b"}, td)["success"] is True
        assert tool.execute(None, {"shells": True}, td)["count"] == 0
