"""Evidence-first Coach reviews for Talven agent runs.

The Coach is deliberately deterministic at this layer.  It reviews what the
agent *actually* changed and verified; it never upgrades a run merely because
the model says that it succeeded.  A model-assisted explanation can be added
above this layer later without weakening the evidence record.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STORE = PROJECT_ROOT / "data" / "coach_reviews.json"
MAX_REVIEWS = 300


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _as_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


class CoachReviewStore:
    """Small local append-only history of bounded Coach decisions."""

    def __init__(self, path: Path | str = DEFAULT_STORE) -> None:
        self.path = Path(path)

    def recent(self, limit: int = 25) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        return [item for item in raw[:max(0, limit)] if isinstance(item, dict)] if isinstance(raw, list) else []

    def latest(self) -> Dict[str, Any] | None:
        records = self.recent(1)
        return records[0] if records else None

    def save(self, review: Dict[str, Any]) -> Dict[str, Any]:
        history = self.recent(MAX_REVIEWS)
        history.insert(0, review)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(history[:MAX_REVIEWS], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
        return review

    def annotate(
        self,
        review_id: str,
        decision: str,
        note: str = "",
        reviewer: str = "user",
    ) -> Dict[str, Any] | None:
        """Record a human decision on a review without rewriting its evidence.

        The deterministic verdict describes what the evidence showed; the
        human decision describes what the owner chose to do about it.  Keeping
        both means an approval never erases a flagged risk.
        """
        allowed = {"accepted", "rejected", "changes_requested"}
        if decision not in allowed:
            raise ValueError(f"decision must be one of {sorted(allowed)}")
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, list):
            return None
        updated = None
        for item in raw:
            if isinstance(item, dict) and str(item.get("id")) == str(review_id):
                item["human_decision"] = decision
                item["human_note"] = str(note or "")[:2000]
                item["reviewer"] = str(reviewer or "user")[:120]
                item["decided_at"] = _now()
                updated = item
                break
        if updated is None:
            return None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(raw[:MAX_REVIEWS], ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)
        return updated


class Coach:
    """Classify a run using evidence that Talven can show to its user."""

    def __init__(self, store: CoachReviewStore | None = None) -> None:
        self.store = store or CoachReviewStore()

    @staticmethod
    def assess_action(name: str, inputs: Dict[str, Any], result: Dict[str, Any], policy: str = "unknown") -> Dict[str, Any]:
        """Make a compact, factual assessment of one attempted tool action."""
        success = bool(result.get("success", False))
        error = str(result.get("error", "")).strip()
        return {
            "tool": str(name), "policy": str(policy), "success": success,
            "status": "completed" if success else "blocked" if error else "failed",
            "input_keys": sorted(str(key) for key in inputs.keys())[:20] if isinstance(inputs, dict) else [],
            "error": error[:300], "created": _now(),
        }

    def review(
        self,
        *,
        request: str,
        changes: Iterable[Dict[str, Any]] = (),
        artifacts: Iterable[str] = (),
        tool_results: Iterable[Dict[str, Any]] = (),
        validation: Dict[str, Any] | None = None,
        completion: Dict[str, Any] | None = None,
        stopped: bool = False,
        actions: Iterable[Dict[str, Any]] = (),
    ) -> Dict[str, Any]:
        actual_changes = [item for item in changes if isinstance(item, dict)]
        actual_artifacts = sorted({str(path) for path in artifacts if str(path).strip()})
        results = [item for item in tool_results if isinstance(item, dict)]
        action_records = [item for item in actions if isinstance(item, dict)][-100:]
        validation = validation if isinstance(validation, dict) else {}
        completion = completion if isinstance(completion, dict) else {}

        failed_tools = []
        for item in results:
            result = item.get("result")
            if isinstance(result, dict) and result.get("success") is False:
                failed_tools.append(str(item.get("tool") or "unknown tool"))

        validation_passed = validation.get("passed") is not False
        completion_state = str(completion.get("state") or "")
        reasons: List[str] = []
        differences: List[str] = []
        verdict = "approved"
        severity = "info"

        if stopped:
            verdict, severity = "review", "warning"
            reasons.append("The run was stopped by the user, so the saved work may be partial.")
        if completion_state == "needs_attention":
            verdict, severity = "review", "warning"
            reasons.append(str(completion.get("reason") or "Completion needs attention."))
        if not validation_passed:
            verdict, severity = "review", "warning"
            reasons.append("Talven's completion checks did not pass.")
        if failed_tools:
            verdict, severity = "review", "warning"
            reasons.append("One or more tool actions reported a failure.")
            differences.append("Failed tools: " + ", ".join(dict.fromkeys(failed_tools)))

        for item in actual_changes:
            kind, path = str(item.get("kind") or "changed"), str(item.get("path") or "unknown path")
            if kind == "deleted":
                verdict, severity = "review", "warning"
                differences.append(f"Deleted: {path}")
            else:
                differences.append(f"{kind.title()}: {path}")

        if not actual_changes and actual_artifacts:
            verdict, severity = "review", "warning"
            reasons.append("Artifacts were reported, but the task snapshot has no matching file diff.")
        if not actual_changes and not actual_artifacts and not results:
            verdict, severity = "review", "warning"
            reasons.append("No observable tool result, artifact, or change was recorded.")

        if verdict == "approved":
            summary = "Coach found matching local evidence for this completed run."
        else:
            summary = "Coach needs your review before this run should be treated as complete."

        evidence = {
            "change_count": len(actual_changes),
            "artifact_count": len(actual_artifacts),
            "tool_count": len(results),
            "action_count": len(action_records),
            "failed_tool_count": len(failed_tools),
            "validation_passed": validation_passed,
            "completion_state": completion_state or "unknown",
        }
        review = {
            "id": str(uuid4()), "created": _now(), "request": str(request)[:1000],
            "verdict": verdict, "severity": severity, "summary": summary,
            "reasons": reasons, "differences": differences[:100], "evidence": evidence,
            "artifacts": actual_artifacts[:100], "stopped": bool(stopped),
            "actions": action_records,
        }
        return self.store.save(review)

    def decide(
        self,
        decision: str,
        note: str = "",
        review_id: str = "",
    ) -> Dict[str, Any]:
        """Apply a human Accept / Reject / Request-changes decision."""
        if not review_id:
            latest = self.store.latest()
            review_id = str((latest or {}).get("id", ""))
        if not review_id:
            return {"success": False, "error": "No Coach review exists to decide on."}
        try:
            updated = self.store.annotate(review_id, decision, note)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if updated is None:
            return {"success": False, "error": "Coach review not found."}
        return {"success": True, "review": updated, "decision": decision}
