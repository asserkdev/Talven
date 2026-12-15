"""Talven request-mode-switch tool.

A sentence saying "switching to Plan mode" changes nothing.  This tool records a
validated request; the agent applies it to its own state and the GUI mirrors it
through an event.  Escalation to Build (which can write and execute) is never
applied silently: it is returned as a pending approval request instead.
"""
from __future__ import annotations

from typing import Any, Dict

from src.core.interaction import APPROVAL_REQUIRED_MODES, VALID_WORK_MODES

MODE_NAMES = VALID_WORK_MODES
APPROVAL_REQUIRED = APPROVAL_REQUIRED_MODES


class RequestModeSwitchTool:
    def validate(self, inputs: Dict[str, Any]) -> bool:
        mode = str(inputs.get("mode", "")).strip().casefold()
        return any(mode == name.casefold() for name in MODE_NAMES)

    def execute(self, project_id, inputs, project_path=None):
        requested = str(inputs.get("mode", "")).strip()
        mode = next((name for name in MODE_NAMES if name.casefold() == requested.casefold()), "")
        if not mode:
            return {
                "success": False,
                "error": (
                    f"Unknown work mode: {requested or '(empty)'}. "
                    f"Choose {', '.join(MODE_NAMES[:-1])}, or {MODE_NAMES[-1]}."
                ),
                "available_modes": list(MODE_NAMES),
            }
        return {
            "success": True,
            "mode": mode,
            "mode_switch": True,
            "requires_approval": mode in APPROVAL_REQUIRED,
            "message": (
                f"Switching to {mode} mode."
                if mode not in APPROVAL_REQUIRED
                else f"{mode} mode can write and execute; the user must approve the switch."
            ),
        }
