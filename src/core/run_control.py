"""User-visible run planning and bounded execution controls.

The planner is deliberately deterministic: opening the control sheet must not
cost a model request or create the same pre-generation delay it is meant to
prevent.  The resulting dictionary is safe to persist in a checkpoint and is
also enforced by :class:`Agent` during the run.
"""
from __future__ import annotations

from typing import Any, Dict, List

from src.core.interaction import FULL_CAPABILITY_MODES


DEFAULT_LIMITS = {"max_minutes": 30, "max_tool_calls": 12, "max_files": 20}


def _purpose(request: str, work_mode: str) -> str:
    text = request.strip().replace("\n", " ")
    if work_mode in FULL_CAPABILITY_MODES:
        return f"Build or repair the requested result: {text[:180]}"
    if work_mode == "Review":
        return f"Inspect and report evidence for: {text[:180]}"
    return f"Answer with evidence for: {text[:180]}"


def draft_run_control(request: str, work_mode: str = "Build", workflow: str = "Auto",
                      limits: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Create a compact plan and completion contract without an LLM call."""
    merged = dict(DEFAULT_LIMITS)
    for key, value in (limits or {}).items():
        if key in merged:
            try:
                merged[key] = max(1, int(value))
            except (TypeError, ValueError):
                pass
    lowered = request.casefold()
    steps: List[str] = ["Understand the request and inspect only relevant project evidence."]
    if work_mode in FULL_CAPABILITY_MODES:
        steps.append("Make the smallest safe implementation or repair.")
        steps.append("Verify the saved result and report what actually changed.")
    elif work_mode == "Review":
        steps.append("Inspect the requested files or changes without modifying them.")
        steps.append("Report findings with concrete evidence and next steps.")
    else:
        steps.append("Use a focused answer or read-only evidence when needed.")
    if any(word in lowered for word in ("test", "bug", "fix", "error", "fail")):
        steps.append("Run the relevant verification when it is available and within the budget.")

    done = [
        "The response distinguishes completed work from suggestions.",
        "Every command or verification that ran reports its real result.",
    ]
    if work_mode in FULL_CAPABILITY_MODES:
        done.insert(0, "Any claimed output file exists inside the selected project.")
    return {
        "purpose": _purpose(request, work_mode),
        "work_mode": work_mode,
        "workflow": workflow,
        "steps": steps,
        "definition_of_done": done,
        "limits": merged,
        "approved": False,
    }


def normalize_run_control(value: Dict[str, Any] | None, request: str, work_mode: str,
                          workflow: str) -> Dict[str, Any]:
    """Accept a UI-edited contract while retaining all safety defaults."""
    base = draft_run_control(request, work_mode, workflow, (value or {}).get("limits", {}))
    if isinstance(value, dict):
        for key in ("purpose", "steps", "definition_of_done"):
            candidate = value.get(key)
            if isinstance(candidate, type(base[key])) and candidate:
                base[key] = candidate
        base["approved"] = bool(value.get("approved", False))
    return base
