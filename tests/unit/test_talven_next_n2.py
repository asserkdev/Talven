"""Section 20.5 (Milestone N2) acceptance tests for the model orchestrator."""

from __future__ import annotations

import json
import os
import threading
import time
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _choice(
    model_id: str,
    name: str,
    roles: List[str] = None,
    capabilities: List[str] = None,
    size_bytes: int = 4 * 1024 * 1024,
    **extra,
):
    roles = roles or ["chat"]
    capabilities = capabilities or roles
    model_mib = size_bytes / (1024 * 1024) if size_bytes is not None else None
    fit: Dict[str, Any] = {}
    if size_bytes is not None:
        fit = {
            "estimated_ram_mib": model_mib * 1.08,
            "required_ram_mib": model_mib * 1.3,
            "ram_mib": model_mib,
        }
    else:
        fit = extra.pop("fit", {})
    data = {
        "id": model_id,
        "model_id": model_id,
        "name": name,
        "provider": "Test provider",
        "kind": "local",
        "source": "Test",
        "roles": roles,
        "capabilities": capabilities,
        "context_length": 8192,
        "state": "ready",
        "ready": True,
        "available": True,
        "local_path": "",
        "endpoint": "http://127.0.0.1:8081",
        "model_ref": model_id,
        "quant": "Q4_K_M",
        "is_local": True,
        "selected_global": False,
        "selected_chat": False,
        "selection": {},
        "size_bytes": size_bytes,
        "fit": fit,
    }
    data.update(extra)
    return data


def _remote_choice() -> Dict[str, Any]:
    return _choice(
        "remote:test", "Remote Test", kind="remote", provider="OpenAI",
        is_local=False, roles=["chat", "coding"], capabilities=["chat", "coding"],
        size_bytes=None, endpoint="", model_ref="gpt-4", cost="$0.15/1M",
    )


def _test_choices_fn(settings: Dict[str, Any], hardware: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        _choice("test:coder", "Test Coder", roles=["coding", "chat"],
                capabilities=["chat", "coding"], size_bytes=2 * 1024 * 1024 * 1024),
        _choice("test:chat", "Test Chat", roles=["chat"],
                capabilities=["chat"], size_bytes=1 * 1024 * 1024 * 1024),
        _choice("test:vision", "Test Vision", roles=["vision", "chat"],
                capabilities=["vision", "chat"], size_bytes=3 * 1024 * 1024 * 1024),
        _remote_choice(),
    ]


def _test_hardware_fn(storage_base: Path) -> Dict[str, Any]:
    return _hw()


def _hw(total: int = 16000, avail: int = 12000, free: int = 1000000) -> Dict[str, Any]:
    return {
        "ram": {"total_mib": total, "available_mib": avail},
        "storage": {"free_mib": free},
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "gpus": [],
        "runtime": {"cpu": True, "cuda": True, "vulkan": False},
    }


def _coder(size_bytes: int = 2 * 1024 * 1024 * 1024) -> Dict[str, Any]:
    return _choice("test:coder", "Coder", roles=["coding", "chat"],
                   capabilities=["chat", "coding"], size_bytes=size_bytes)


def _setup_orch(tmp_path: Path, *, keep_state: bool = False, **kwargs) -> Any:
    from src.core.model_orchestrator import ModelOrchestrator
    from src.core.diagnostics import configure_diagnostics

    configure_diagnostics(log_dir=tmp_path / "logs")
    state_path = tmp_path / "orchestrator_state.json"
    if not keep_state and state_path.exists():
        state_path.unlink()
    return ModelOrchestrator(
        settings={
            "max_parallel_agents": 3,
            "orchestrator_allow_remote": False,
            "orchestrator_unload_idle": True,
            "orchestrator_ram_reserve_pct": 15,
        },
        state_path=state_path,
        hardware_fn=_test_hardware_fn,
        choices_fn=_test_choices_fn,
        **kwargs,
    )


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


def _statuses(orch: Any) -> Dict[str, int]:
    with orch._lock:
        counts: Dict[str, int] = {}
        for a in orch.state["assignments"].values():
            counts[a["status"]] = counts.get(a["status"], 0) + 1
        return counts


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# ---------------------------------------------------------------------------
# Routing: capability, evidence, coordinator, remote privacy
# ---------------------------------------------------------------------------

class TestRoutingCapabilityAndEvidence:
    def test_route_prefers_advertised_capability_and_records_evidence(self, tmp_path):
        orch = _setup_orch(tmp_path)
        route = orch.route(
            {"goal": "Implement a Python function that parses JSON", "role": "coding"},
            choices=_test_choices_fn({}, {}), hardware=_hw())
        assert route["status"] == "selected", route.get("reason", "")
        chosen = route["chosen"]
        assert chosen["is_local"] is True
        assert chosen["id"] == "test:coder"
        assert "coding" in chosen["capabilities"]
        assert any("Task role: coding" in e for e in route["evidence"])
        assert any("Selected Test Coder" in e for e in route["evidence"])

        # Vision task: only models advertising vision are eligible.
        route = orch.route(
            {"goal": "Analyze this screenshot image"},
            role="vision", choices=_test_choices_fn({}, {}), hardware=_hw())
        assert route["status"] == "selected"
        assert route["chosen"]["id"] == "test:vision"
        assert any("vision capability advertised" in e for e in route["evidence"])

        # Coordinator can act as the specialist when it is the best fit.
        orch.settings["default_model"] = {"id": "test:coder", "model_id": "test:coder", "name": "Coder"}
        route = orch.route(
            {"goal": "Write tests", "role": "testing"},
            settings=orch.settings, choices=_test_choices_fn({}, {}), hardware=_hw())
        assert route["status"] == "selected"
        assert route["chosen"]["id"] == "test:coder"
        assert route["chosen"]["is_coordinator_model"] is True
        assert any("Coordinator is Coder" in e for e in route["evidence"])

    def test_remote_privacy_requires_explicit_approval(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings = {"orchestrator_allow_remote": True}
        remote_choices = [_remote_choice()]
        tasks = [{"goal": "Research latest AI news"}, {"goal": "Write documentation"}]
        results = orch.run_tasks(tasks, choices=remote_choices, hardware=_hw(),
                                 remote_approved=False)
        assert results[0]["success"] is False
        assert results[0]["status"] == "needs_remote_approval"
        assert results[0]["remote_candidate"]["id"] == "remote:test"
        with orch._lock:
            assert orch.state["assignments"] == {}

        results = orch.run_tasks(
            tasks, choices=remote_choices, hardware=_hw(), remote_approved=True,
            runner=lambda a, e: {"success": True, "response": "done"},
        )
        assert results[0]["success"] is True
        assert results[0]["model_id"] == "remote:test"
        assert results[0]["model_kind"] == "remote"
        assert results[0]["preflight"] == "REMOTE"

    def test_local_only_privacy_masks_remote_candidates(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings = {"orchestrator_allow_remote": True}
        results = orch.run_tasks(
            [{"goal": "Photograph a cat"}], privacy="local_only",
            choices=[_remote_choice()], hardware=_hw(), remote_approved=True,
            runner=lambda a, e: {"success": True, "response": "done"},
        )
        assert results[0]["status"] == "no_candidate"

    def test_remote_not_allowed_by_policy(self, tmp_path):
        orch = _setup_orch(tmp_path)
        route = orch.route(
            {"goal": "Research this"}, role="research",
            choices=[_remote_choice()], hardware=_hw(),
            allow_remote=False, privacy="private")
        assert route["status"] == "no_candidate"
        assert "no_candidate" == route["status"]


# ---------------------------------------------------------------------------
# Resource preflight
# ---------------------------------------------------------------------------

class TestPreflightRAMVRAMEstimates:
    def test_preflight_classifies_safe_tight_unsafe_with_evidence(self, tmp_path):
        orch = _setup_orch(tmp_path)

        unsafe = _choice("test:big", "Big Model", size_bytes=30 * 1024 * 1024 * 1024)
        p = orch.preflight(unsafe, settings=orch.settings, context_size=4096, hardware=_hw())
        assert p["classification"] == "UNSAFE", p["evidence"]
        assert any("exceeds total physical RAM" in e for e in p["evidence"])
        assert p["estimated_ram_mib"] is not None
        assert p["estimated_kv_mib"] == 240.0

        safe = _choice("test:moderate", "Moderate Model", size_bytes=1 * 1024 * 1024 * 1024)
        p = orch.preflight(safe, settings=orch.settings, context_size=8192,
                           hardware=_hw(avail=10000))
        assert p["classification"] == "SAFE", p["evidence"]
        assert any("fits in" in e and "remaining" in e for e in p["evidence"])

        tight = _choice("test:knife", "Knife", size_bytes=7000 * 1024 * 1024)
        p = orch.preflight(tight, settings=orch.settings, context_size=4096,
                           hardware=_hw(avail=10000))
        assert p["classification"] == "TIGHT", p["evidence"]
        assert any("safety reserve" in e for e in p["evidence"])

        unknown = _choice("test:unknown", "Unknown Size", size_bytes=None, fit={})
        p = orch.preflight(unknown, settings=orch.settings, context_size=4096,
                           hardware=_hw())
        assert p["classification"] == "UNKNOWN", p["evidence"]
        assert "not published" in p["evidence"][0]
        assert "not treated as zero" in p["evidence"][0]
        assert p["estimated_ram_mib"] is None

    def test_route_excludes_unsafe_local_models(self, tmp_path):
        orch = _setup_orch(tmp_path)
        big = _choice("test:big", "Big Model", roles=["coding", "chat"],
                      capabilities=["chat", "coding"],
                      size_bytes=40 * 1024 * 1024 * 1024)
        route = orch.route({"goal": "Write code", "role": "coding"},
                           choices=[big], hardware=_hw())
        assert route["status"] == "no_candidate"
        assert route["chosen"] is None
        assert "UNSAFE" in route["reason"]

    def test_disk_space_unsafe_and_shared_gpu_evidence(self, tmp_path):
        orch = _setup_orch(tmp_path)
        choice = _choice("test:disk", "Disk Model", size_bytes=5 * 1024 * 1024 * 1024)
        p = orch.preflight(choice, settings=orch.settings, hardware=_hw(free=100))
        assert p["classification"] == "UNSAFE"
        assert any("free disk" in e for e in p["evidence"])
        hw = _hw()
        hw["gpus"] = [{"vendor": "Intel", "name": "Integrated", "vram_total_mib": None, "vram_free_mib": None}]
        p = orch.preflight(_choice("test:gpu", "GPU Model", size_bytes=1 * 1024 * 1024 * 1024),
                           settings=orch.settings, hardware=hw)
        assert any("Shared/integrated GPU memory" in e for e in p["evidence"])
        assert p["shared_gpu_memory"] == "unknown"


# ---------------------------------------------------------------------------
# Capacity and pressure
# ---------------------------------------------------------------------------

class TestCapacityRAMPressure:
    def test_capacity_respects_configured_max_and_ram_pressure(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 4
        orch.settings["orchestrator_ram_reserve_pct"] = 15

        cap = orch.compute_capacity(hardware=_hw(avail=3500))
        assert cap["pressure"] == "high", cap["evidence"]
        assert cap["effective"] == 1

        cap = orch.compute_capacity(hardware=_hw(avail=4000))
        assert cap["pressure"] == "medium", cap["evidence"]
        assert cap["effective"] == 2

        cap = orch.compute_capacity(hardware=_hw(avail=10000))
        assert cap["pressure"] == "normal", cap["evidence"]
        assert cap["effective"] == 4
        assert cap["configured"] == 4

    def test_capacity_unknown_ram_is_honest(self, tmp_path):
        orch = _setup_orch(tmp_path)
        cap = orch.compute_capacity(hardware={"ram": {}, "storage": {}, "gpus": [], "runtime": {}})
        assert cap["pressure"] == "unknown"
        assert cap["effective"] == 3
        assert any("unknown" in e.lower() for e in cap["evidence"])


# ---------------------------------------------------------------------------
# Concurrency, conflicts, duplicates
# ---------------------------------------------------------------------------

class TestConcurrencyAndConflictDetection:
    def test_parallel_limit_queues_excess_tasks(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 2
        gate = threading.Event()
        lock = threading.Lock()
        started: List[str] = []
        active = 0
        peak = 0

        def runner(assignment, cancel_event):
            nonlocal active, peak
            with lock:
                started.append(assignment["id"])
                active += 1
                peak = max(peak, active)
            gate.wait(5)
            with lock:
                active -= 1
            return {"success": True, "output": "ok " + assignment["goal"]}

        for goal in ["alpha", "beta", "gamma", "delta"]:
            res = orch.submit({"goal": goal}, role="coding")
            assert res["status"] == "queued"
        orch.start_ready(runner=runner)
        assert _wait_until(lambda: len(started) == 2)
        counts = _statuses(orch)
        assert counts.get("running") == 2
        assert counts.get("queued") == 2
        with orch._lock:
            queued = [a for a in orch.state["assignments"].values() if a["status"] == "queued"]
            assert all("Parallel limit reached" in a["queue_reason"] for a in queued)

        gate.set()
        orch.wait(timeout=10)
        counts = _statuses(orch)
        assert counts == {"completed": 4}, counts
        assert peak <= 2, f"Peak concurrency {peak} exceeded configured max 2"

    def test_write_conflict_sequences_mutating_tasks(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 4
        gate = threading.Event()
        events: List[tuple] = []
        lock = threading.Lock()

        def runner(assignment, cancel_event):
            with lock:
                events.append(("start", assignment["goal"]))
            gate.wait(5)
            with lock:
                events.append(("end", assignment["goal"]))
            return {"success": True, "output": assignment["goal"]}

        first = orch.submit(
            {"goal": "Fix parser"}, role="coding",
            write_files=["src/app.py"], tools=["write_file"])
        assert first["status"] == "queued" and first["can_start"] is True
        orch.start_ready(runner=runner)
        assert _wait_until(lambda: any(e == ("start", "Fix parser") for e in events))

        second = orch.submit(
            {"goal": "Update parser docs"}, role="coding",
            write_files=["src/app.py"], tools=["write_file"])
        assert second["status"] == "queued"
        assert second["can_start"] is False
        assert "overlapping write" in second["queue_reason"] or "sequenced" in second["queue_reason"]

        readonly = orch.submit({"goal": "Research parser libs"}, role="research")
        assert readonly["can_start"] is True

        orch.start_ready(runner=runner)
        time.sleep(0.2)
        with lock:
            snapshot = list(events)
        started_goals = [g for kind, g in snapshot if kind == "start"]
        assert "Fix parser" in started_goals
        assert "Research parser libs" in started_goals
        assert "Update parser docs" not in started_goals

        gate.set()
        orch.wait(timeout=10)
        assert _statuses(orch) == {"completed": 3}, _statuses(orch)
        with lock:
            final_events = list(events)
        first_end = final_events.index(("end", "Fix parser"))
        second_start = final_events.index(("start", "Update parser docs"))
        assert first_end < second_start, final_events

    def test_duplicate_detection_prevents_same_work(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 2
        gate = threading.Event()

        def runner(assignment, cancel_event):
            gate.wait(5)
            return {"success": True, "output": "done"}

        task = {"goal": "Refactor core", "role": "coding",
                "write_files": ["src/core.py"], "tools": ["write_file"]}
        first = orch.submit(task, role="coding")
        assert first["status"] == "queued"
        orch.start_ready(runner=runner)
        assert _wait_until(lambda: _statuses(orch).get("running") == 1)

        dup = orch.submit(task, role="coding")
        assert dup["status"] == "duplicate"
        assert dup["existing_id"] == first["assignment_id"]
        assert "duplicate work was prevented" in dup["reason"]

        gate.set()
        orch.wait(timeout=10)
        assert _statuses(orch) == {"completed": 1}, _statuses(orch)


# ---------------------------------------------------------------------------
# Failure, cancellation, recovery
# ---------------------------------------------------------------------------

class TestFailureCancellationRecovery:
    def test_failure_records_error_stats(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 1

        def boom(assignment, cancel_event):
            raise ValueError("boom")

        sub = orch.submit({"goal": "Failing task"}, role="coding")
        orch.start_ready(runner=boom)
        orch.wait(timeout=10)
        aid = sub["assignment_id"]
        with orch._lock:
            failed = orch.state["assignments"][aid]
            mid = failed["model_id"]
            stats = orch.state["model_stats"][mid]
        assert failed["status"] == "failed"
        assert "ValueError: boom" in failed["error"]
        assert failed["output"] == ""
        assert stats["attempts"] == 1
        assert stats["failures"] == 1
        assert stats["successes"] == 0

        # A runner that reports failure without raising.
        second = orch.submit({"goal": "Provider fails"}, role="research")
        orch.start_ready(runner=lambda a, e: {"success": False, "error": "provider said no"})
        orch.wait(timeout=5)
        with orch._lock:
            failed2 = orch.state["assignments"][second["assignment_id"]]
        assert failed2["status"] == "failed"
        assert "provider said no" in failed2["error"]
        snap = orch.team_snapshot(hardware=_hw())
        assert snap["counts"]["failed"] == 2

    def test_no_runner_fails_honestly(self, tmp_path):
        orch = _setup_orch(tmp_path)
        sub = orch.submit({"goal": "No runner task"}, role="coding")
        orch.start_ready()
        orch.wait(timeout=5)
        with orch._lock:
            a = orch.state["assignments"][sub["assignment_id"]]
        assert a["status"] == "failed"
        assert "No model runner is configured" in a["error"]

    def test_cancel_running_assignment(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 1
        entered = threading.Event()

        def runner(assignment, cancel_event):
            entered.set()
            cancel_event.wait(5)
            return {"success": True, "output": "late"}

        sub = orch.submit({"goal": "Long task"}, role="coding")
        orch.start_ready(runner=runner)
        assert entered.wait(3)
        res = orch.cancel(sub["assignment_id"])
        assert res["status"] == "cancel_requested"
        orch.wait(timeout=5)
        with orch._lock:
            a = orch.state["assignments"][sub["assignment_id"]]
            stats = orch.state["model_stats"][a["model_id"]]
        assert a["status"] == "cancelled"
        assert a["error"] == "Cancelled by user."
        assert a["output"] == ""
        assert stats["failures"] == 1
        assert stats["successes"] == 0

    def test_cancel_queued_and_requeue(self, tmp_path):
        orch = _setup_orch(tmp_path)
        sub = orch.submit({"goal": "Queued task"}, role="coding")
        aid = sub["assignment_id"]
        res = orch.cancel(aid)
        assert res["status"] == "cancelled"
        with orch._lock:
            a = orch.state["assignments"][aid]
        assert a["status"] == "cancelled"
        assert a["error"] == "Cancelled before start."

        rq = orch.requeue(aid)
        assert rq["status"] == "queued"
        orch.start_ready(runner=lambda a, e: {"success": True, "output": "finished"})
        orch.wait(timeout=5)
        with orch._lock:
            a = orch.state["assignments"][aid]
        assert a["status"] == "completed"
        assert a["output"] == "finished"

    def test_recovery_persists_interrupted_runs(self, tmp_path):
        orch = _setup_orch(tmp_path)
        sub = orch.submit({"goal": "Interrupted task"}, role="coding")
        aid = sub["assignment_id"]
        with orch._lock:
            a = orch.state["assignments"][aid]
            a["status"] = "running"
            a["started"] = orch._now()
            a["progress"] = 40
            a["checkpoint"] = {"step": "working", "updated": orch._now()}
            orch._save_state()

        orch2 = _setup_orch(tmp_path, keep_state=True)
        recovered = orch2.recover()
        assert len(recovered) == 1
        assert recovered[0]["id"] == aid
        with orch2._lock:
            r = orch2.state["assignments"][aid]
        assert r["status"] == "queued"
        assert r["recovered"] is True
        assert r["progress"] == 40
        assert r["checkpoint"]["step"] == "recovered"
        assert "Recovered" in r["queue_reason"]

        orch2.start_ready(runner=lambda a, e: {"success": True, "output": "resumed"})
        orch2.wait(timeout=5)
        with orch2._lock:
            final = orch2.state["assignments"][aid]
        assert final["status"] == "completed"
        assert final["output"] == "resumed"
        assert final["checkpoint"]["step"] == "completed"

        # Persisted to disk and loadable by a fresh instance.
        orch3 = _setup_orch(tmp_path, keep_state=True)
        with orch3._lock:
            persisted = orch3.state["assignments"][aid]
        assert persisted["status"] == "completed"
        assert persisted["output"] == "resumed"


# ---------------------------------------------------------------------------
# Idle local model unloading
# ---------------------------------------------------------------------------

class TestIdleUnloadCoordinatorIsKept:
    def test_idle_local_models_unload_but_coordinator_is_kept(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 1
        orch.settings["orchestrator_unload_idle"] = True
        orch.settings["default_model"] = {"id": "test:chat", "name": "Chat"}
        calls: List[str] = []
        orch._unload_fn = lambda mid: (calls.append(mid), True)[1]

        sub = orch.submit({"goal": "Write code"}, role="coding",
                          choices=[_coder()], hardware=_hw())
        assert sub["status"] == "queued", sub
        orch.start_ready(runner=lambda a, e: {"success": True, "output": "done"})
        orch.wait(timeout=5)
        assert _statuses(orch) == {"completed": 1}
        assert calls == ["test:coder"], calls

        # When the coordinator model itself runs the task it is not unloaded.
        calls.clear()
        orch.settings["default_model"] = {"id": "test:coder", "name": "Coder"}
        sub = orch.submit({"goal": "Write docs"}, role="documentation",
                          choices=[_coder()], hardware=_hw())
        assert sub["status"] == "queued", sub
        orch.start_ready(runner=lambda a, e: {"success": True, "output": "done"})
        orch.wait(timeout=5)
        assert _statuses(orch) == {"completed": 2}
        assert calls == [], calls

    def test_unload_disabled_option_maintains_models(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["orchestrator_unload_idle"] = False
        calls: List[str] = []
        orch._unload_fn = lambda mid: (calls.append(mid), True)[1]
        sub = orch.submit({"goal": "Keep model"}, role="coding",
                          choices=[_coder()], hardware=_hw())
        assert sub["status"] == "queued", sub
        orch.start_ready(runner=lambda a, e: {"success": True, "output": "done"})
        orch.wait(timeout=5)
        assert _statuses(orch) == {"completed": 1}
        assert calls == []
        assert "test:coder" in orch._loaded_local_models


# ---------------------------------------------------------------------------
# Team snapshot, UI panel, Settings controls
# ---------------------------------------------------------------------------

class TestTeamSnapshotAndUIIntegration:
    def test_team_snapshot_includes_coordinator_and_capacity(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["default_model"] = {"id": "test:chat", "name": "Chat"}
        snap = orch.team_snapshot(hardware=_hw())
        assert snap["coordinator"]["id"] == "test:chat"
        assert snap["counts"]["active"] == 0
        assert snap["counts"]["queued"] == 0
        assert snap["capacity"]["pressure"] == "normal"
        assert snap["capacity"]["effective"] == 3
        assert snap["ram_available_mib"] == 12000

    def test_team_snapshot_shows_active_queued_and_recent(self, tmp_path):
        orch = _setup_orch(tmp_path)
        orch.settings["max_parallel_agents"] = 2
        gate = threading.Event()

        def runner(assignment, cancel_event):
            gate.wait(5)
            return {"success": True, "output": "done " + assignment["goal"]}

        orch.submit({"goal": "Alpha"}, role="coding")
        orch.submit({"goal": "Beta"}, role="research")
        queued = orch.submit({"goal": "Gamma"}, role="planning")
        orch.start_ready(runner=runner)
        assert _wait_until(lambda: _statuses(orch).get("running") == 2)

        snap = orch.team_snapshot(hardware=_hw())
        assert snap["counts"]["active"] == 2
        assert snap["counts"]["queued"] == 1
        assert snap["queued"][0]["id"] == queued["assignment_id"]
        assert "Parallel limit" in snap["queued"][0]["queue_reason"]
        active = snap["active"][0]
        assert active["model_name"]
        assert active["preflight_classification"] == "SAFE"
        assert active["route_evidence"]
        assert active["checkpoint"]

        gate.set()
        orch.wait(timeout=10)
        snap = orch.team_snapshot(hardware=_hw())
        assert snap["counts"]["completed"] == 3
        assert snap["counts"]["active"] == 0

    def test_ui_model_team_panel_and_settings(self, tmp_path, monkeypatch, app):
        import src.gui.main as m
        from PyQt6.QtWidgets import QPushButton
        from src.core.diagnostics import configure_diagnostics

        monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
        monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
        monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
        monkeypatch.setattr(m, "DATA", tmp_path)
        monkeypatch.setattr(m, "TERMINAL_HISTORY_FILE", tmp_path / "terminal.json")
        configure_diagnostics(log_dir=tmp_path / "logs")
        (tmp_path / "settings.json").write_text(json.dumps({
            "max_parallel_agents": 3,
            "default_model": {"id": "cached:coder", "name": "Coder"},
        }), encoding="utf-8")

        win = m.TalvenWindow()
        try:
            win.show()
            app.processEvents()
            assert win.stack.count() == 11
            panel = win.agent_team_panel
            assert panel is not None
            orch = win._ensure_orchestrator()
            assert Path(orch.state_path) == tmp_path / "orchestrator_state.json"
            panel.refresh()
            app.processEvents()
            assert "Coordinator: Coder" in panel.coordinator_label.text()
            assert "3 of 3" in panel.capacity_label.text()

            # Inject a queued assignment and verify the visible panel + cancel.
            now = time.time()
            with orch._lock:
                orch.state["assignments"]["sub-ui"] = {
                    "id": "sub-ui", "goal": "Visible queued task", "role": "coding",
                    "status": "queued", "progress": 0, "created": now, "updated": now,
                    "started": None, "finished": None, "conversation_id": "", "run_id": "",
                    "parent_task_id": "", "model_id": "cached:coder", "model_name": "Coder",
                    "model_kind": "local", "provider": "", "is_local": True, "choice": {},
                    "preflight": {"estimated_ram_mib": 1024}, "preflight_classification": "SAFE",
                    "tools": [], "context_scope": {}, "context_text": "", "write_files": [],
                    "side_effect": False, "duplicate_key": "k", "route_evidence": [],
                    "coordinator": {}, "output": "", "error": "", "tool_results": [],
                    "checkpoint": {"step": "queued", "updated": now},
                    "can_start": True, "queue_reason": "Parallel limit reached",
                }
                orch.state["order"].append("sub-ui")
            panel.refresh()
            app.processEvents()
            assert "1 queued" in panel.summary_label.text()
            labels = [w.text() for w in panel.findChildren(type(panel.coordinator_label))]
            assert any("Visible queued task" in t for t in labels)
            cancel_buttons = [b for b in panel.findChildren(QPushButton) if b.text() == "Cancel"]
            assert cancel_buttons
            res = win.cancel_subagent_assignment("sub-ui")
            assert res["status"] == "cancelled"
            with orch._lock:
                assert orch.state["assignments"]["sub-ui"]["status"] == "cancelled"
            app.processEvents()

            # Settings controls exist, validate, save and persist.
            dialog = m.SettingsDialog(win.settings, win)
            dialog.changed.connect(win.on_settings_changed)
            try:
                assert dialog.max_parallel_agents.value() == 3
                assert dialog.max_parallel_agents.minimum() == 1
                assert dialog.max_parallel_agents.maximum() == 8
                assert dialog.orchestrator_allow_remote.isChecked() is False
                assert dialog.orchestrator_unload_idle.isChecked() is True
                assert dialog.orchestrator_ram_reserve_pct.value() == 15
                dialog.max_parallel_agents.setValue(2)
                dialog.orchestrator_allow_remote.setChecked(True)
                dialog.orchestrator_unload_idle.setChecked(False)
                dialog.orchestrator_ram_reserve_pct.setValue(25)
                dialog.save()
            finally:
                dialog.close()
            saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
            assert saved["max_parallel_agents"] == 2
            assert saved["orchestrator_allow_remote"] is True
            assert saved["orchestrator_unload_idle"] is False
            assert saved["orchestrator_ram_reserve_pct"] == 25
            assert win.model_orchestrator.settings["max_parallel_agents"] == 2
        finally:
            win._quitting = True
            win.close()
            win.deleteLater()
            app.processEvents()


# ---------------------------------------------------------------------------
# Agent integration + default runner
# ---------------------------------------------------------------------------

class TestAgentSubAgentIntegration:
    def test_agent_uses_orchestrator_when_attached(self, tmp_path):
        from src.core.agent import Agent

        orch = _setup_orch(tmp_path, runner=lambda a, e: {"success": True, "response": "sub output"})
        fake_agent = types.SimpleNamespace(
            model_orchestrator=orch, _last_subagent_runs=[])
        result = Agent._t_sub_agents(
            fake_agent, {"tasks": [{"goal": "Write documentation", "role": "documentation"}]})
        assert result["orchestrated"] is True
        assert "Sub-agent 1" in result["summary"]
        assert "sub output" in result["summary"]
        assert "Test Coder" in result["summary"] or "Test Chat" in result["summary"]
        assert result["results"][0]["model"]
        assert len(fake_agent._last_subagent_runs) == 1

    def test_agent_rejects_empty_tasks(self, tmp_path):
        from src.core.agent import Agent

        orch = _setup_orch(tmp_path)
        fake_agent = types.SimpleNamespace(model_orchestrator=orch, _last_subagent_runs=[])
        assert Agent._t_sub_agents(fake_agent, {"tasks": []})["success"] is False
        assert Agent._t_sub_agents(fake_agent, {"tasks": [{"goal": "  "}]})["success"] is False

    def test_agent_uses_legacy_when_orchestrator_missing(self):
        from src.core.agent import Agent

        fake_agent = types.SimpleNamespace()
        fake_agent.model_orchestrator = None
        fake_agent._last_subagent_runs = []
        fake_agent.sub_spawner = types.SimpleNamespace(
            run_parallel=lambda tasks, timeout=90: [
                types.SimpleNamespace(goal=t.goal, success=True, response=f"done {t.goal}",
                                      error="", tool_results=[])
                for t in tasks
            ],
            format_results=lambda results: "\n".join(
                f"## {r.goal}: {r.response[:120]}" for r in results),
        )
        result = Agent._t_sub_agents(fake_agent, {"tasks": [{"goal": "Legacy task"}]})
        assert result["success"] is True
        assert "orchestrated" not in result
        assert "done Legacy task" in result["summary"]

    def test_default_runner_uses_provider_factory(self, tmp_path, monkeypatch):
        import src.core.sub_agent as sub_mod

        seen: Dict[str, Any] = {}

        class DummySubAgent:
            def __init__(self, llm_provider=None, project_path=".", task=None, on_status=None):
                seen["provider"] = llm_provider
                seen["task"] = task
                seen["project_path"] = project_path

            def run(self):
                return types.SimpleNamespace(
                    success=True, response="sub reply", error="",
                    tool_results=[{"tool": "read_file", "ok": True}])

        monkeypatch.setattr(sub_mod, "SubAgent", DummySubAgent)
        orch = _setup_orch(
            tmp_path, provider_factory=lambda choice: {"provider_for": choice.get("id")})
        sub = orch.submit(
            {"goal": "Write docs"}, role="documentation",
            choices=[_coder()], hardware=_hw(), context="shared context",
            tools=["read_file"], project_path=str(tmp_path))
        assert sub["status"] == "queued", sub
        orch.start_ready()
        orch.wait(timeout=5)
        with orch._lock:
            a = orch.state["assignments"][sub["assignment_id"]]
        assert a["status"] == "completed", a.get("error")
        assert a["output"] == "sub reply"
        assert a["tool_results"] == [{"tool": "read_file", "ok": True}]
        assert seen["provider"] == {"provider_for": "test:coder"}
        assert seen["task"].goal == "Write docs"
        assert seen["task"].context == "shared context"
        assert seen["task"].tools == ["read_file"]
