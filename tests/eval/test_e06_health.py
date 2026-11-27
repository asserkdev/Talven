"""E06 — Health system tests (42 scenarios).

Attempt to break the audit and startup systems: missing dependencies,
failed loads, delayed modules, partial initialization, invalid states.
Verify detection, graceful degradation, and automatic stabilization.
"""
import json
import time

import pytest


def make_audit(tmp_path, **kwargs):
    from src.core.audit import SelfAudit
    defaults = {"settings": {}, "model_ping": None, "registry_factory": None}
    defaults.update(kwargs)
    return SelfAudit(project_root=tmp_path, **defaults)


# ── Missing files / partial init (8) ───────────────────────────────────

def test_empty_directory_scores_low_but_runs(tmp_path):
    report = make_audit(tmp_path).run()
    assert report.score < 100
    assert any(i.area == "files" for i in report.issues)
    assert report.recommendations


def test_all_required_files_present_scores_high(tmp_path):
    from src.core.audit import REQUIRED_PATHS
    for rel in REQUIRED_PATHS:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}" if path.suffix == ".json" else "# ok", encoding="utf-8")
    assert make_audit(tmp_path).run().score >= 90


def test_missing_data_dir_is_not_fatal(tmp_path):
    report = make_audit(tmp_path / "ghost-root").run()
    assert isinstance(report.score, int) and 0 <= report.score <= 100


# ── Database / memory integrity (8) ────────────────────────────────────

@pytest.mark.parametrize("bad", ["{oops", "[1, 2", "\x00binary", ""])
def test_corrupt_stores_detected(tmp_path, bad):
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_settings.json").write_text("{}", encoding="utf-8")
    (data / "broken.json").write_text(bad, encoding="utf-8")
    report = make_audit(tmp_path, settings={}).run()
    assert any(i.area == "database" for i in report.issues)


def test_valid_stores_pass(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_settings.json").write_text("{}", encoding="utf-8")
    (data / "tasks.json").write_text("[]", encoding="utf-8")
    report = make_audit(tmp_path, settings={}).run()
    assert not [i for i in report.issues if i.area == "database"]


@pytest.mark.parametrize("payload", [[], [{"text": "ok"}], [{"kind": "x", "text": "y"}]])
def test_memory_shapes_ok(tmp_path, payload):
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_memory.json").write_text(json.dumps(payload), encoding="utf-8")
    report = make_audit(tmp_path, settings={}).run()
    assert not [i for i in report.issues if i.area == "memory"]


def test_memory_malformed_flagged(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_memory.json").write_text(
        json.dumps([{"text": "ok"}, {"bad": 1}, "str", None]), encoding="utf-8")
    report = make_audit(tmp_path, settings={}).run()
    assert any(i.area == "memory" for i in report.issues)


# ── Config validation (8) ──────────────────────────────────────────────

@pytest.mark.parametrize("key,value", [
    ("font_size", "huge"), ("threads", "many"), ("stream", "yes"),
    ("temperature", "hot"), ("response_max_tokens", [1]),
    ("ctx_size", None), ("server_port", "eighty"), ("model_repo", 123),
])
def test_wrong_types_flagged(tmp_path, key, value):
    report = make_audit(tmp_path, settings={key: value}).run()
    assert any(i.area == "config" for i in report.issues)


def test_missing_settings_file_is_critical(tmp_path):
    report = make_audit(tmp_path, settings=None).run()
    assert any(i.area == "config" and i.severity == "critical" for i in report.issues)


def test_empty_settings_ok(tmp_path):
    report = make_audit(tmp_path, settings={}).run()
    assert not [i for i in report.issues if i.area == "config"]


# ── Registry / model hooks (6) ─────────────────────────────────────────

def test_registry_none_factory_is_warning(tmp_path):
    report = make_audit(tmp_path, registry_factory=lambda: None).run()
    reg = [c for c in report.checks if c["name"] == "registry"][0]
    assert reg["ok"] is True and "starting" in reg["detail"]
    assert not [i for i in report.issues
                if i.area == "tools" and i.severity == "critical"]


def test_registry_empty_is_critical(tmp_path):
    class Empty:
        def list_tools(self):
            return []
    report = make_audit(tmp_path, registry_factory=Empty).run()
    assert any(i.severity == "critical" for i in report.issues)


def test_model_ping_failure_is_critical(tmp_path):
    report = make_audit(tmp_path, model_ping=lambda: (False, "down")).run()
    assert any(i.area == "model" and i.severity == "critical" for i in report.issues)


def test_model_ping_ok(tmp_path):
    report = make_audit(tmp_path, model_ping=lambda: (True, "up")).run()
    assert not [i for i in report.issues if i.area == "model"]


def test_crashing_check_becomes_issue_not_crash(tmp_path):
    def boom():
        raise RuntimeError("simulated")
    report = make_audit(tmp_path, model_ping=boom).run()
    assert any(i.area == "model" for i in report.issues)


# ── Startup manager torture (12) ────────────────────────────────────────

def test_startup_order_and_ready():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("C", ["A", "B"], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("B", ["A"], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("A", [], True, "1.0", lambda: (True, "ok")))
    order = mgr.resolve_order()
    assert order.index("A") < order.index("B") < order.index("C")
    assert mgr.run(wait_seconds=0.1)["ready"] is True


def test_startup_cycle_blocked():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("A", ["B"], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("B", ["A"], True, "1.0", lambda: (True, "ok")))
    report = mgr.run(wait_seconds=0.1)
    assert report["ready"] is False and "Circular" in report["error"]


def test_startup_unknown_dep_blocked():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("A", ["Ghost"], True, "1.0", lambda: (True, "ok")))
    assert mgr.run(wait_seconds=0.1)["ready"] is False


def test_startup_optional_waits_without_blocking():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Core", [], True, "1.0", lambda: (True, "ok")))
    mgr.register(ModuleDescriptor("Extra", ["Core"], False, "1.0", lambda: (False, "absent")))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is True
    assert report["modules"]["Extra"]["status"] == "WAITING"


def test_startup_critical_failure_cascades():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("DB", [], True, "1.0", lambda: (False, "down")))
    mgr.register(ModuleDescriptor("App", ["DB"], True, "1.0", lambda: (True, "ok")))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is False
    assert report["modules"]["App"]["status"] == "FAILED"
    assert "Blocked by failed dependencies" in report["modules"]["App"]["detail"]


def test_startup_slow_module_recovers():
    from src.core.startup import StartupManager, ModuleDescriptor
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        return (attempts["n"] >= 3, "warming up")

    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Slow", [], True, "1.0", flaky))
    report = mgr.run(wait_seconds=5.0, retry_interval=0.05)
    assert report["ready"] is True
    assert report["modules"]["Slow"]["attempts"] >= 3


def test_startup_raising_check_counts_as_failure():
    from src.core.startup import StartupManager, ModuleDescriptor

    def boom():
        raise ValueError("kaput")

    mgr = StartupManager()
    mgr.register(ModuleDescriptor("Bad", [], True, "1.0", boom))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is False


def test_startup_report_format():
    from src.core.startup import StartupManager, ModuleDescriptor, format_report
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("M", [], True, "1.0", lambda: (True, "ok")))
    text = format_report(mgr.run(wait_seconds=0.1))
    assert "M: OK" in text and "activated" in text


def test_startup_empty_registry_is_vacuously_ready():
    from src.core.startup import StartupManager, format_report
    report = StartupManager().run(wait_seconds=0.1)
    assert report["ready"] is True and report["order"] == []
    assert "activated" in format_report(report)


def test_startup_duplicate_registration_last_wins():
    from src.core.startup import StartupManager, ModuleDescriptor
    mgr = StartupManager()
    mgr.register(ModuleDescriptor("M", [], True, "1.0", lambda: (False, "old")))
    mgr.register(ModuleDescriptor("M", [], True, "2.0", lambda: (True, "new")))
    report = mgr.run(wait_seconds=0.2, retry_interval=0.05)
    assert report["ready"] is True
    assert report["modules"]["M"]["version"] == "2.0"


def test_storage_warning_on_huge_data(tmp_path):
    from src.core.audit import SelfAudit
    data = tmp_path / "data"
    data.mkdir()
    (data / "forgeai_settings.json").write_text("{}", encoding="utf-8")
    big = data / "big.bin"
    with open(big, "wb") as fh:
        fh.seek(600 * 1024 * 1024 - 1)
        fh.write(b"\0")
    try:
        report = SelfAudit(project_root=tmp_path, settings={}).run()
        assert any(i.area == "storage" for i in report.issues)
    finally:
        big.unlink(missing_ok=True)


def test_format_report_empty_and_full():
    from src.core.audit import AuditReport, Issue, format_report
    empty = AuditReport(score=100, issues=[], checks=[])
    assert "No issues found" in format_report(empty)
    full = AuditReport(score=70, issues=[Issue("warning", "x", "m", "r")], checks=[])
    text = format_report(full)
    assert "70/100" in text and "- r" in text


def test_nine_checks_always_run(tmp_path):
    from src.core.audit import SelfAudit
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    assert len(report.checks) == 9
    names = {c["name"] for c in report.checks}
    assert {"required_files", "core_modules", "tool_modules", "registry",
            "database_integrity", "memory_integrity", "storage",
            "configuration", "model"} <= names


def test_model_skipped_without_ping(tmp_path):
    from src.core.audit import SelfAudit
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    model = [c for c in report.checks if c["name"] == "model"][0]
    assert model["ok"] is True and "skipped" in model["detail"]


def test_score_always_bounded(tmp_path):
    from src.core.audit import SelfAudit
    data = tmp_path / "data"
    data.mkdir()
    (data / "a.json").write_text("{bad", encoding="utf-8")
    (data / "b.json").write_text("{also bad", encoding="utf-8")
    (data / "forgeai_memory.json").write_text("[[[", encoding="utf-8")
    report = SelfAudit(project_root=tmp_path, settings={"font_size": "huge"}).run()
    assert 0 <= report.score <= 100


def test_recommendations_deduplicated(tmp_path):
    from src.core.audit import SelfAudit
    data = tmp_path / "data"
    data.mkdir()
    (data / "a.json").write_text("{bad", encoding="utf-8")
    (data / "b.json").write_text("{bad", encoding="utf-8")
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    assert len(report.recommendations) == len(set(report.recommendations))


def test_issue_severities_valid(tmp_path):
    from src.core.audit import SelfAudit
    report = SelfAudit(project_root=tmp_path, settings={"font_size": 1}).run()
    assert all(i.severity in ("critical", "warning", "info") for i in report.issues)
