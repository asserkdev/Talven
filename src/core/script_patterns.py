"""
ForgeAI Python integration: first-class automation via reusable patterns.

Python is the agent's universal tool: it generates scripts, executes
them through the terminal tool, validates their outputs, and stores
the proven ones as reusable patterns (which can graduate into skills).

This store holds successful automation patterns keyed by keyword so a
future request can reuse a proven script instead of inventing a new one.
No project-specific scripts are embedded in system logic — everything
learned lives in data/script_patterns.json.
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
PATTERNS_FILE = DATA_DIR / "script_patterns.json"
MAX_CODE_CHARS = 6000

_WORDS = re.compile(r"[a-z0-9_]+")


def _keywords(text: str) -> set:
    return set(_WORDS.findall(str(text or "").lower())) - {
        "the", "a", "an", "and", "or", "to", "in", "of", "for", "with",
        "please", "python", "script", "run", "using", "use",
    }


def _load(path: Path) -> List[Dict]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save(path: Path, data: List[Dict]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                        encoding="utf-8")
    except Exception:
        pass


class ScriptPatternStore:
    """Proven Python automation patterns, learned — never hardcoded."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else PATTERNS_FILE

    def record(self, name: str, code: str, description: str = "",
               validated_output: str = "") -> Dict:
        """Store a script that executed successfully with valid output."""
        code = str(code or "")[:MAX_CODE_CHARS]
        if not name or not code:
            return {}
        items = _load(self.path)
        entry = {
            "name": str(name)[:120],
            "code": code,
            "description": str(description)[:500],
            "validated_output": str(validated_output)[:500],
            "uses": 1,
            "created": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        for i, item in enumerate(items):
            if item.get("name") == entry["name"]:
                entry["uses"] = int(item.get("uses", 0)) + 1
                entry["created"] = item.get("created", entry["created"])
                items[i] = entry
                break
        else:
            items.append(entry)
        _save(self.path, items[-100:])
        return entry

    def match(self, request: str, limit: int = 3) -> List[Dict]:
        words = _keywords(request)
        if not words:
            return []
        scored = []
        for item in _load(self.path):
            text = f"{item.get('name', '')} {item.get('description', '')}"
            overlap = len(words & _keywords(text))
            if overlap > 0:
                scored.append((overlap, item))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [item for _, item in scored[:limit]]

    def get(self, name: str) -> Dict:
        for item in _load(self.path):
            if item.get("name") == name:
                return item
        return {}

    def list(self) -> List[Dict]:
        return [{"name": i.get("name"), "description": i.get("description"),
                 "uses": i.get("uses", 0)} for i in _load(self.path)]


def looks_like_script_success(output: str) -> bool:
    """Heuristic: command output with no traceback/error markers."""
    text = str(output or "")
    if not text.strip():
        return False
    lowered = text.lower()
    return not any(mark in lowered for mark in
                   ("traceback", "error:", "exception", "failed", "not found"))
