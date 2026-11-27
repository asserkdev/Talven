from src.core.run_control import draft_run_control, normalize_run_control


def test_draft_run_control_is_deterministic_and_has_completion_rules():
    control = draft_run_control("Fix the failing login test", "Build", "Sprint")

    assert control["workflow"] == "Sprint"
    assert control["limits"] == {"max_minutes": 30, "max_tool_calls": 12, "max_files": 20}
    assert any("verification" in step.casefold() for step in control["steps"])
    assert any("output file" in item.casefold() for item in control["definition_of_done"])


def test_normalize_run_control_keeps_safe_limits_and_accepts_edits():
    control = normalize_run_control(
        {"limits": {"max_minutes": "7", "max_tool_calls": 3, "max_files": 2},
         "purpose": "Repair only the parser", "steps": ["Read parser", "Repair parser"],
         "approved": True},
        "Fix parser", "Build", "Project",
    )

    assert control["limits"] == {"max_minutes": 7, "max_tool_calls": 3, "max_files": 2}
    assert control["purpose"] == "Repair only the parser"
    assert control["approved"] is True
