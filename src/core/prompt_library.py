"""Local reusable task playbooks for common ForgeAI development workflows."""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path


DEFAULT_PLAYBOOKS = [
    {"id": "debug", "name": "Investigate a bug", "prompt": "Reproduce this issue, identify the root cause, make the smallest safe fix, add a regression test, and report the evidence: "},
    {"id": "review", "name": "Review this code", "prompt": "Review the relevant code for correctness, regressions, security, performance, and maintainability. Rank findings by severity and propose concrete fixes: "},
    {"id": "feature", "name": "Build a feature", "prompt": "First inspect the project and make a concise implementation plan. Then implement this feature, test it, and summarize the files and behavior changed: "},
    {"id": "release", "name": "Release readiness", "prompt": "Prepare this project for release: inspect the project profile, run appropriate tests/lint/build checks, identify blockers, and provide a ship or no-ship recommendation: "},
    {"id": "explain", "name": "Explain this code", "prompt": "Explain this code in plain language, map the important data/control flow, identify risks, and suggest the safest next change: "},
]


class PromptLibrary:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(__file__).resolve().parents[2] / "data" / "prompt_library.json"

    def list(self) -> list[dict]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            custom = value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            custom = []
        return [*DEFAULT_PLAYBOOKS, *[item for item in custom if isinstance(item, dict) and item.get("name") and item.get("prompt")]]

    def add(self, name: str, prompt: str) -> dict:
        item = {"id": str(uuid.uuid4()), "name": name.strip(), "prompt": prompt.strip()}
        if not item["name"] or not item["prompt"]:
            raise ValueError("A playbook needs a name and prompt.")
        custom = [entry for entry in self._custom() if entry.get("id") != item["id"]]
        custom.append(item); self._save(custom)
        return item

    def _custom(self) -> list[dict]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, value: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)
