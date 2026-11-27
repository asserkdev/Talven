
import json
import re
from typing import Any, Dict, List

from src.llm.provider import LLMProvider


class TaskPlanner:
    """LLM planner with a deterministic fallback for common tasks."""

    def __init__(self, llm_provider: LLMProvider):
        self.llm = llm_provider

    def plan(self, request: str) -> List[Dict[str, Any]]:
        prompt = f"""
You are ForgeAI's task planner.

Convert the user's request into tool calls.

Available tools:

read_file:
{{"path": "README.md"}}

create_file:
{{"path": "example.txt", "content": "hello"}}

terminal:
{{"command": "python --version"}}

test_runner:
{{"command": "python -m pytest"}}

linter:
{{"command": "python -m compileall ."}}

git:
{{"action": "status"}}

Rules:
- Return ONLY one JSON array.
- No explanations.
- No markdown.
- No "args".
- Each item MUST contain "tool" and "inputs".
- Only use the available tools.
- Do not simulate results.
- Keep the plan short.

User request:
{request}
"""

        try:
            raw = self.llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=512,
            )
            if not isinstance(raw, str):
                raw = str(raw)
            plan = self._extract_json(raw.strip())

            if isinstance(plan, list):
                validated = []

                for step in plan:
                    if not isinstance(step, dict):
                        continue

                    tool = step.get("tool")
                    inputs = step.get("inputs", {})

                    if not isinstance(tool, str):
                        continue

                    if not isinstance(inputs, dict):
                        continue

                    validated.append(
                        {
                            "tool": tool,
                            "inputs": inputs,
                        }
                    )

                if validated:
                    return validated

        except Exception:
            pass

        return self._fallback_plan(request)

    @staticmethod
    def _fallback_plan(request: str) -> List[Dict[str, Any]]:
        text = request.lower()
        plan = []

        if (
            "test" in text
            or "tests" in text
            or "pytest" in text
        ):
            plan.append(
                {
                    "tool": "test_runner",
                    "inputs": {
                        "command": "python -m pytest"
                    },
                }
            )

        if (
            "git status" in text
            or "check git" in text
            or "git" in text and "status" in text
        ):
            plan.append(
                {
                    "tool": "git",
                    "inputs": {
                        "action": "status"
                    },
                }
            )

        if "compile" in text or "lint" in text:
            plan.append(
                {
                    "tool": "linter",
                    "inputs": {
                        "command": "python -m compileall ."
                    },
                }
            )

        match = re.search(
            r"(?:read|open|inspect)\s+([A-Za-z0-9_./\\-]+\.[A-Za-z0-9]+)",
            request,
            re.IGNORECASE,
        )

        if match:
            plan.append(
                {
                    "tool": "read_file",
                    "inputs": {
                        "path": match.group(1)
                    },
                }
            )

        return plan

    @staticmethod
    def _extract_json(raw: str):
        raw = raw.strip()

        if raw.startswith("[") and raw.endswith("]"):
            return json.loads(raw)

        if "```" in raw:
            parts = raw.split("```")

            for part in parts:
                candidate = part.strip()

                if candidate.startswith("json"):
                    candidate = candidate[4:].strip()

                if candidate.startswith("[") and candidate.endswith("]"):
                    return json.loads(candidate)

        start = raw.find("[")

        if start != -1:
            end = raw.rfind("]")

            if end > start:
                return json.loads(
                    raw[start:end + 1]
                )

        raise ValueError("No JSON array found")
