from src.core.simulation import PlanSimulator


def test_simulation_never_executes_and_marks_mutating_steps_for_review():
    result = PlanSimulator().simulate([
        {"tool": "read_file", "inputs": {"path": "README.md"}},
        {"tool": "terminal", "inputs": {"command": "python -m pytest"}},
        {"tool": "git_push", "inputs": {}},
    ])
    assert result["executed"] is False
    assert result["summary"] == {"total": 3, "ready": 1, "approval_required": 2, "blocked": 0, "mutating": 2}
    assert result["steps"][1]["status"] == "approval_required"
    assert result["steps"][2]["policy"] == "confirm"


def test_simulation_blocks_unknown_tools():
    result = PlanSimulator().simulate([{"tool": "make_coffee", "inputs": {}}])
    assert result["steps"][0]["status"] == "blocked"
    assert result["safe_to_run_automatically"] is False
