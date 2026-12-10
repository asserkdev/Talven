"""Dry-run simulation for Talven plans.

This module is intentionally descriptive, not an executor.  It does not
import tools or subprocess; a simulation can therefore be shown safely before
any command, desktop action, network request, or file mutation occurs.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

from src.core.capabilities import CapabilityRegistry, default_registry


_MUTATING_TOOLS = {
    "write_file", "append_file", "delete_file", "terminal", "run_python",
    "self_edit", "git_commit", "git_push", "github_create_pr",
    "desktop_operator", "image_generate", "create_task", "update_task",
    "complete_task", "create_goal", "create_skill", "edit_skill",
    "use_skill", "remember", "forget", "delete_memory", "rollback_changes",
}


def _description(tool: str, inputs: Dict[str, Any]) -> str:
    if tool == "terminal":
        return f"Run the approved development command: {str(inputs.get('command', '') or inputs.get('commands', ''))[:240]}"
    if tool in {"write_file", "append_file", "delete_file", "self_edit"}:
        return f"Potentially change local file: {str(inputs.get('path', 'unspecified path'))[:240]}"
    if tool == "desktop_operator":
        return f"Operate a visible desktop window: {str(inputs.get('action', 'unspecified action'))[:100]}"
    if tool.startswith("git_") or tool.startswith("github_"):
        return "Change local Git history or communicate with a remote repository."
    if tool == "image_generate":
        return "Generate an image through the configured image provider."
    return f"Use Talven tool: {tool}"


class PlanSimulator:
    """Turn a proposed tool plan into a transparent, non-executing preview."""

    def __init__(self, capabilities: CapabilityRegistry | None = None) -> None:
        self.capabilities = capabilities or default_registry()

    def simulate(self, plan: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
        steps: List[Dict[str, Any]] = []
        requirements: List[str] = []
        for position, raw in enumerate(plan, start=1):
            raw = raw if isinstance(raw, dict) else {}
            tool = str(raw.get("tool") or "unknown")
            inputs = raw.get("inputs") if isinstance(raw.get("inputs"), dict) else {}
            policy = self.capabilities.decision(tool)
            mutation = tool in _MUTATING_TOOLS
            if policy == "blocked":
                status = "blocked"
                requirements.append(f"{tool} is not in Talven's declared capability registry.")
            elif policy in {"confirm", "review"} or mutation:
                status = "approval_required"
                label = "explicit confirmation" if policy == "confirm" else "review before execution"
                requirements.append(f"{tool} requires {label}.")
            else:
                status = "ready"
            steps.append({
                "position": position, "tool": tool, "inputs": inputs,
                "policy": policy, "status": status, "mutates_state": mutation,
                "description": _description(tool, inputs),
            })
        blocked = [step for step in steps if step["status"] == "blocked"]
        approvals = [step for step in steps if step["status"] == "approval_required"]
        return {
            "success": True,
            "executed": False,
            "steps": steps,
            "summary": {
                "total": len(steps), "ready": sum(s["status"] == "ready" for s in steps),
                "approval_required": len(approvals), "blocked": len(blocked),
                "mutating": sum(s["mutates_state"] for s in steps),
            },
            "requirements": list(dict.fromkeys(requirements)),
            "safe_to_run_automatically": not blocked and not approvals,
        }
