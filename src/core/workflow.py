"""
ForgeAI workflow engine: store successful workflows, reuse them, chain them.

A workflow is a reusable tool chain: an ordered list of tool steps that
solved a class of request before. After a successful run the agent
records the chain; before planning, it asks for suggestions whose past
chains overlap the current request. Success rates decide which
suggestion wins. Workflows compose: chain(a, b) concatenates two
proven chains into a longer reusable one.
"""
from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
WORKFLOWS_FILE = DATA_DIR / "workflows.json"

_WORDS = re.compile(r"[a-z0-9]+")


def _keywords(text: str) -> set:
    return set(_WORDS.findall(str(text or "").lower())) - {
        "the", "a", "an", "and", "or", "to", "in", "of", "for", "with",
        "please", "file", "files", "project", "this", "that", "it",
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


class WorkflowStore:
    """Persistent, project-agnostic workflow memory."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else WORKFLOWS_FILE

    def _all(self) -> List[Dict]:
        return _load(self.path)

    def record(
        self,
        name: str,
        chain: List[Dict[str, Any]],
        success: bool,
        request_hint: str = "",
    ) -> Dict:
        """Record one execution of a tool chain. Same name+chain merges
        into success/fail counters (the success rate)."""
        if not name or not chain:
            return {}
        tools = [str(step.get("tool", "?")) for step in chain]
        key = "|".join(tools)
        items = self._all()
        for item in items:
            if item.get("name") == name and item.get("key") == key:
                item["runs"] = int(item.get("runs", 0)) + 1
                if success:
                    item["successes"] = int(item.get("successes", 0)) + 1
                item["updated"] = datetime.datetime.now().isoformat(timespec="seconds")
                if request_hint and request_hint not in item.get("hints", []):
                    item["hints"] = (item.get("hints", []) + [request_hint])[:10]
                _save(self.path, items)
                return item
        item = {
            "name": name,
            "key": key,
            "chain": [{"tool": t, "inputs": dict(s.get("inputs", {}))}
                      for t, s in zip(tools, chain)],
            "runs": 1,
            "successes": 1 if success else 0,
            "hints": [request_hint] if request_hint else [],
            "created": datetime.datetime.now().isoformat(timespec="seconds"),
            "updated": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        items.append(item)
        _save(self.path, items[-200:])
        return item

    def success_rate(self, name: str) -> float:
        for item in self._all():
            if item.get("name") == name and item.get("runs"):
                return item["successes"] / item["runs"]
        return 0.0

    def suggest(self, request: str, limit: int = 3) -> List[Dict]:
        """Rank stored workflows by keyword/tool overlap with the request."""
        words = _keywords(request)
        if not words:
            return []
        scored = []
        for item in self._all():
            text = " ".join([item.get("name", ""), item.get("key", ""),
                              " ".join(item.get("hints", []))]).lower()
            overlap = len(words & _keywords(text))
            if overlap <= 0:
                continue
            rate = (item["successes"] / item["runs"]) if item.get("runs") else 0.0
            scored.append((overlap * (0.5 + rate), rate, item))
        scored.sort(key=lambda t: t[0], reverse=True)
        return [dict(item, success_rate=rate) for _, rate, item in scored[:limit]]

    def chain(self, first: str, second: str, name: str) -> Dict:
        """Compose two proven workflows into a longer reusable chain."""
        items = {i["name"]: i for i in self._all()}
        if first not in items or second not in items:
            return {}
        combined = list(items[first].get("chain", [])) + list(items[second].get("chain", []))
        return self.record(name, [{"tool": s.get("tool", "?"), "inputs": s.get("inputs", {})}
                                  for s in combined], True,
                           request_hint=f"composed from {first} + {second}")

    def list(self) -> List[Dict]:
        return self._all()

    def inspect(self, name: str) -> Dict:
        for item in self._all():
            if item.get("name") == name:
                return dict(item, success_rate=(
                    item["successes"] / item["runs"] if item.get("runs") else 0.0))
        return {}
