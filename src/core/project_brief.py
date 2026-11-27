"""A durable, user-owned project brief that is injected into ForgeAI context."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path


class ProjectBriefStore:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(__file__).resolve().parents[2] / "data" / "project_briefs.json"

    def get(self, project_path: str | Path) -> dict:
        key = str(Path(project_path).resolve())
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            value = data.get(key, {}) if isinstance(data, dict) else {}
            return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save(self, project_path: str | Path, goal: str, conventions: str, constraints: str) -> dict:
        key = str(Path(project_path).resolve())
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            data = data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            data = {}
        value = {
            "goal": goal.strip(), "conventions": conventions.strip(),
            "constraints": constraints.strip(), "updated": datetime.now().isoformat(),
        }
        data[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)
        return value

    @staticmethod
    def format_for_agent(brief) -> str:
        if not isinstance(brief, dict):
            return ""
        parts = []
        for label, key in (("PRODUCT GOAL", "goal"), ("PROJECT CONVENTIONS", "conventions"), ("CONSTRAINTS", "constraints")):
            value = str(brief.get(key, "")).strip()
            if value:
                parts.append(f"{label}:\n{value}")
        return "\n\n".join(parts)
