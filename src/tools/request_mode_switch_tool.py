"""ForgeAI request mode switch tool."""

from __future__ import annotations

from typing import Any, Dict


class RequestModeSwitchTool:
    def execute(self, project_id, inputs, project_path=None):
        mode = str(inputs.get("mode", "")).strip()
        if mode not in {"Ask", "Plan", "Build", "Review"}:
            return {"success": False, "error": "Invalid mode."}
        return {"success": True, "mode": mode, "message": f"Switching to {mode} mode."}