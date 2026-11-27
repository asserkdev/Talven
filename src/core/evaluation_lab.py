"""Small, local-first evaluation store for repeatable ForgeAI checks."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


DEFAULT_SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "calculator",
        "name": "Calculator route",
        "request": "Calculate 17 * 23. Give only the result.",
        "must_contain": "391",
        "expected_tool": "calculate",
        "description": "Checks deterministic tool selection and arithmetic correctness.",
    },
    {
        "id": "identity",
        "name": "Grounded identity",
        "request": "Who are you?",
        "must_contain": "ForgeAI",
        "expected_tool": "",
        "description": "Checks that ForgeAI identifies itself without role-playing a person.",
    },
    {
        "id": "file_route",
        "name": "Exact file route",
        "request": "Read requirements.txt and tell me the test framework.",
        "must_contain": "pytest",
        "expected_tool": "read_file",
        "description": "Checks file-tool routing without a broad project search.",
    },
]


def default_scenarios() -> List[Dict[str, Any]]:
    """Return copies so callers cannot mutate the built-in suite."""
    return [dict(item) for item in DEFAULT_SCENARIOS]


class EvaluationStore:
    """Persists compact benchmark outcomes without storing chat transcripts."""

    def __init__(self, path: Path):
        self.path = path

    @property
    def scenarios_path(self) -> Path:
        return self.path.with_name("evaluation_scenarios.json")

    def _load(self) -> List[Dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, records: List[Dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    def custom_scenarios(self) -> List[Dict[str, Any]]:
        try:
            payload = json.loads(self.scenarios_path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def save_scenario(self, scenario: Dict[str, Any]) -> Dict[str, Any]:
        """Persist a local scenario after normalising its minimal contract."""
        request = str(scenario.get("request", "")).strip()
        name = str(scenario.get("name", "")).strip()
        if not name:
            raise ValueError("Scenario name is required")
        if not request:
            raise ValueError("Scenario request is required")
        item = {
            "id": str(scenario.get("id") or f"custom-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")[:100],
            "name": name[:160],
            "request": request[:8_000],
            "must_contain": str(scenario.get("must_contain", "")).strip()[:500],
            "expected_tool": str(scenario.get("expected_tool", "")).strip()[:80],
            "profile": str(scenario.get("profile", "balanced")).strip()[:40],
            "description": str(scenario.get("description", "Custom local scenario.")).strip()[:800],
        }
        records = [entry for entry in self.custom_scenarios() if entry.get("id") != item["id"]]
        records.insert(0, item)
        self.scenarios_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.scenarios_path.with_suffix(".tmp")
        temp.write_text(json.dumps(records[:200], indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.scenarios_path)
        return item

    def record(self, name: str, *, passed: bool, metrics: Dict[str, Any] | None = None,
               notes: str = "") -> Dict[str, Any]:
        item = {
            "name": str(name).strip()[:160] or "Unnamed evaluation",
            "passed": bool(passed),
            "metrics": dict(metrics or {}),
            "notes": str(notes)[:1_000],
            "recorded_at": datetime.now().isoformat(timespec="seconds"),
        }
        records = self._load()
        records.insert(0, item)
        self._save(records[:300])
        return item

    def summary(self, limit: int = 50) -> Dict[str, Any]:
        records = self._load()[:max(1, min(limit, 300))]
        passed = sum(1 for item in records if item.get("passed"))
        return {
            "count": len(records),
            "passed": passed,
            "failed": len(records) - passed,
            "pass_rate": round(passed / len(records), 3) if records else None,
            "records": records,
        }
