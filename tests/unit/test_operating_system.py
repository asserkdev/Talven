"""Regression coverage for ForgeAI's deterministic operating contract."""
from src.core.operating_system import OperatingSystem, evidence_summary
from src.core.evaluation_lab import EvaluationStore, default_scenarios
from src.core.runtime_metrics import local_model_server_metrics, process_metrics


def test_lane_router_uses_mode_before_keywords():
    system = OperatingSystem()
    assert system.classify("please fix the broken test", "Review") == "REVIEW"
    assert system.classify("please fix the broken test", "Build") == "BUILD"
    assert system.classify("research current Python releases", "Ask") == "INVESTIGATE"


def test_contract_rejects_missing_required_inputs():
    result = OperatingSystem().preflight("read_file", {}, "Ask")
    assert result["success"] is False
    assert "path" in result["error"]


def test_contract_refuses_write_in_non_build_mode():
    result = OperatingSystem().preflight(
        "write_file", {"path": "notes.txt", "content": "hello"}, "Plan",
    )
    assert result["success"] is False
    assert "Switch to Build" in result["error"]


def test_evidence_is_compact_and_reports_failures():
    evidence = OperatingSystem().evidence("read_file", {"success": False, "error": "missing"})
    assert evidence["verified"] is False
    assert evidence["error"] == "missing"
    assert evidence_summary([evidence] * 25) == [evidence] * 20


def test_evidence_uses_read_back_verification_not_only_success():
    evidence = OperatingSystem().evidence(
        "write_file", {"success": True, "verification": {"passed": False, "method": "read_back"}},
    )
    assert evidence["verified"] is False
    assert evidence["verification"] == "read_back"


def test_model_profiles_have_safe_defaults():
    profile = OperatingSystem.profile("low_ram")
    assert profile["context_size"] < OperatingSystem.profile("coding")["context_size"]
    assert OperatingSystem.profile("unknown")["label"] == "Balanced local"


def test_runtime_metrics_are_safe_without_optional_dependencies():
    desktop = process_metrics()
    server = local_model_server_metrics()
    assert desktop["scope"] == "ForgeAI desktop process"
    assert desktop["rss_mib"] >= 0
    assert server["scope"] == "local llama.cpp server"
    assert server["rss_mib"] >= 0
    assert server["processes"] >= 0


def test_evaluation_lab_persists_a_compact_result(tmp_path):
    store = EvaluationStore(tmp_path / "evaluations.json")
    saved = store.record("calculator route", passed=True, metrics={"ttft_s": 1.2})
    report = store.summary()
    assert saved["name"] == "calculator route"
    assert report["pass_rate"] == 1.0
    assert report["records"][0]["metrics"]["ttft_s"] == 1.2


def test_default_evaluations_cover_identity_tools_and_file_reading():
    scenarios = default_scenarios()
    assert {item["id"] for item in scenarios} >= {"calculator", "identity", "file_route"}
    assert all(item["request"] and item["name"] for item in scenarios)


def test_evaluation_lab_saves_custom_scenario_separately_from_results(tmp_path):
    store = EvaluationStore(tmp_path / "evaluations.json")
    saved = store.save_scenario({
        "name": "My file route", "request": "Read requirements.txt",
        "must_contain": "pytest", "expected_tool": "read_file", "profile": "low_ram",
    })
    assert saved["profile"] == "low_ram"
    assert store.custom_scenarios()[0]["name"] == "My file route"
    assert store.summary()["count"] == 0
