"""
Talven LLM-Driven Tool Selector

Instead of regex pattern matching, asks the LLM which tools to use
given a user request and the list of available tools.

Falls back to fast regex planner if the LLM call fails or times out.
Designed specifically for Qwen3 4B — prompts are short and direct.
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from src.llm.provider import LLMProvider


_SELECTOR_PROMPT = """\
You are a tool selector. Given a user request and a list of tools, output a JSON array of tool calls needed.

TOOLS:
{tool_list}

USER REQUEST: {request}

Rules:
- Output ONLY a valid JSON array. Nothing else. No explanation.
- Each item: {{"tool": "tool_name", "inputs": {{...}}}}
- Pick only tools directly needed. Max 3.
- If no tools needed, output: []

Examples:
Request: "what files are in the project"
Output: [{{"tool": "list_files", "inputs": {{"path": "."}}}}]

Request: "run the tests"
Output: [{{"tool": "test_runner", "inputs": {{"command": "python -m pytest -v"}}}}]

Request: "what is 2+2"
Output: [{{"tool": "calculate", "inputs": {{"expression": "2+2"}}}}]

Request: "hi how are you"
Output: []

Request: "read src/core/agent.py"
Output: [{{"tool": "read_file", "inputs": {{"path": "src/core/agent.py"}}}}]

Request: "switch to build mode"
Output: [{{"tool": "request_mode_switch", "inputs": {{"mode": "Build"}}}}]

Request: "ask the user what they want"
Output: [{{"tool": "request_user_input", "inputs": {{"question": "What do you want?"}}}}]

JSON array:"""


# Selection must not be confused with execution.  A small model often returns
# a real tool name with the wrong argument shape; rejecting it here is cheaper
# and clearer than running a doomed action later in the turn.
_REQUIRED_STRING_INPUTS = {
    "read_file": ("path",),
    "write_file": ("path", "content"),
    "create_file": ("path", "content"),
    "edit_file": ("path", "old_string", "new_string"),
    "search": ("query",),
    "web_search": ("query",),
    "image_generate": ("prompt",),
    "request_user_input": ("question",),
    "request_mode_switch": ("mode",),
}


def _inputs_are_valid(tool: str, inputs: Dict) -> bool:
    """Return whether a selected call has the minimum executable inputs."""
    for key in _REQUIRED_STRING_INPUTS.get(tool, ()):
        if not isinstance(inputs.get(key), str) or not inputs[key].strip():
            return False
    if tool == "git" and inputs.get("action") not in {"status", "diff", "log"}:
        return False
    if tool == "request_mode_switch":
        from src.core.interaction import normalize_mode
        if not normalize_mode(inputs.get("mode")):
            return False
    return True


class LLMToolSelector:
    """
    Uses the LLM to decide which tools to call for a request.
    Falls back to the provided fallback_fn if the LLM fails.
    """

    def __init__(
        self,
        llm_provider: LLMProvider,
        available_tools: List[str],
        tool_descriptions: Dict[str, str],
        fallback_fn=None,
    ):
        self.llm = llm_provider
        self.available_tools = available_tools
        self.tool_descriptions = tool_descriptions
        self.fallback_fn = fallback_fn

    def _build_tool_list(self) -> str:
        return "\n".join(
            f"- {name}: {self.tool_descriptions.get(name, name)}"
            for name in self.available_tools
        )

    def select(self, request: str) -> List[Dict]:
        """Ask the LLM which tools to use; validate and return plan."""
        try:
            prompt = _SELECTOR_PROMPT.format(
                tool_list=self._build_tool_list(),
                request=request[:400],
            )
            messages = [{"role": "user", "content": prompt}]
            raw = self.llm.chat(messages, temperature=0.0, max_tokens=256)
            if not isinstance(raw, str):
                raw = str(raw)
            plan = self._parse_plan(raw)
            if plan is not None:
                return plan
        except Exception:
            pass

        if self.fallback_fn:
            try:
                return self.fallback_fn(request)
            except Exception:
                pass
        return []

    def _parse_plan(self, raw: str) -> Optional[List[Dict]]:
        raw = raw.strip()
        # Strip Qwen3 thinking tags
        raw = re.sub(r'<think>.*?</think>', '', raw, flags=re.DOTALL).strip()

        # Find JSON array
        match = re.search(r'\[.*?\]', raw, re.DOTALL)
        if match:
            raw = match.group(0)

        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            try:
                data = json.loads(raw.replace("'", '"'))
            except Exception:
                return None

        if not isinstance(data, list):
            return None

        validated = []
        for step in data:
            if not isinstance(step, dict):
                continue
            tool = step.get("tool", "")
            inputs = step.get("inputs", {})
            if not isinstance(tool, str) or not tool:
                continue
            if tool not in self.available_tools:
                continue
            if not isinstance(inputs, dict) or not _inputs_are_valid(tool, inputs):
                continue
            validated.append({"tool": tool, "inputs": inputs})
            if len(validated) >= 3:
                break
        return validated
