from src.core.coach import Coach, CoachReviewStore


def test_coach_approves_verified_changed_run(tmp_path):
    coach = Coach(CoachReviewStore(tmp_path / "reviews.json"))
    review = coach.review(
        request="Add a greeting", changes=[{"kind": "added", "path": "hello.py"}],
        artifacts=["hello.py"], tool_results=[{"tool": "write_file", "result": {"success": True}}],
        validation={"passed": True}, completion={"state": "complete"},
    )
    assert review["verdict"] == "approved"
    assert review["evidence"]["change_count"] == 1
    assert CoachReviewStore(tmp_path / "reviews.json").latest()["id"] == review["id"]


def test_coach_flags_failed_tool_and_deleted_file(tmp_path):
    coach = Coach(CoachReviewStore(tmp_path / "reviews.json"))
    review = coach.review(
        request="Refactor", changes=[{"kind": "deleted", "path": "important.py"}],
        tool_results=[{"tool": "terminal", "result": {"success": False}}],
        validation={"passed": False}, completion={"state": "needs_attention"},
    )
    assert review["verdict"] == "review"
    assert "Deleted: important.py" in review["differences"]
    assert review["evidence"]["failed_tool_count"] == 1


def test_coach_preserves_a_compact_action_trail(tmp_path):
    coach = Coach(CoachReviewStore(tmp_path / "reviews.json"))
    action = coach.assess_action("calculate", {"expression": "2 + 2"}, {"success": True}, "automatic")
    review = coach.review(request="calculate", validation={"passed": True}, completion={"state": "complete"}, actions=[action])
    assert review["actions"][0]["status"] == "completed"
    assert review["evidence"]["action_count"] == 1
