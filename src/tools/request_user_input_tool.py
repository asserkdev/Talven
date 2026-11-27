"""ForgeAI request user input tool."""

from __future__ import annotations

from typing import Any, Dict


class RequestUserInputTool:
    def execute(self, project_id, inputs, project_path=None):
        question = str(inputs.get("question", "")).strip()
        if not question:
            return {"success": False, "error": "Question required."}
        return {"success": True, "question": question, "message": question}