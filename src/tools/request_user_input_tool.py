"""Talven request-user-input tool.

Asking a question is control flow, not a tool result: the run must pause and
resume with the answer.  The tool therefore raises
:class:`src.core.interaction.AskUserNeeded`, which the tool registry re-raises
unchanged and the agent turns into a durable pending question.
"""
from __future__ import annotations

from typing import Any, Dict

from src.core.interaction import AskUserNeeded


class RequestUserInputTool:
    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(str(inputs.get("question", "")).strip())

    def execute(self, project_id, inputs, project_path=None):
        question = " ".join(str(inputs.get("question", "")).split()).strip()
        if not question:
            return {"success": False, "error": "Question required."}
        options = inputs.get("options", []) or []
        if isinstance(options, str):
            options = [item.strip() for item in options.split("|") if item.strip()]
        raise AskUserNeeded(
            question,
            [str(item)[:200] for item in options][:8],
            conversation_id=str(inputs.get("conversation_id", "") or ""),
            run_id=str(inputs.get("run_id", "") or ""),
            original_request=str(inputs.get("original_request", "") or ""),
        )
