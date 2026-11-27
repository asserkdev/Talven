"""
ForgeAI chores: scheduled and file-triggered autonomous work.

A chore is {name, prompt, trigger, enabled, last_run, run_count} where
trigger is {"type": "interval", "minutes": N} or {"type": "filewatch",
"paths": [...]}. The GUI engine ticks every 30s, runs due chores into a
dedicated service conversation, and skips when the previous run is still
going. Nothing here is project-specific: prompts come from the user.
"""
from __future__ import annotations

import datetime
import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CHORES_FILE = DATA_DIR / "chores.json"


def _now() -> float:
    return time.time()


def _load(path: Path) -> List[Dict]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [d for d in data if isinstance(d, dict)]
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


class ChoreStore:
    """Persistent chore definitions."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else CHORES_FILE

    def list(self) -> List[Dict]:
        return _load(self.path)

    def add(self, name: str, prompt: str, trigger: Dict[str, Any]) -> Dict:
        items = self.list()
        chore = {
            "id": uuid.uuid4().hex[:8],
            "name": str(name or "Chore")[:120],
            "prompt": str(prompt or "")[:2000],
            "trigger": dict(trigger or {"type": "interval", "minutes": 60}),
            "enabled": True,
            "last_run": 0.0,
            "run_count": 0,
            "created": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        items.append(chore)
        _save(self.path, items)
        return chore

    def update(self, chore_id: str, **changes) -> Optional[Dict]:
        items = self.list()
        for item in items:
            if item.get("id") == chore_id:
                item.update(changes)
                _save(self.path, items)
                return item
        return None

    def remove(self, chore_id: str) -> bool:
        items = [i for i in self.list() if i.get("id") != chore_id]
        _save(self.path, items)
        return True

    def describe_trigger(self, chore: Dict) -> str:
        trigger = chore.get("trigger", {}) or {}
        if trigger.get("type") == "filewatch":
            paths = trigger.get("paths", []) or []
            return f"on change: {len(paths)} path(s)"
        minutes = trigger.get("minutes", 60)
        try:
            minutes = int(minutes)
        except Exception:
            minutes = 60
        if minutes >= 1440 and minutes % 1440 == 0:
            days = minutes // 1440
            return f"every {days} day(s)"
        if minutes >= 60 and minutes % 60 == 0:
            return f"every {minutes // 60} hour(s)"
        return f"every {minutes} minute(s)"

    def check_due(self, chore: Dict, now: Optional[float] = None) -> bool:
        """True when an enabled chore should run now (pure check)."""
        if not chore.get("enabled", True):
            return False
        if not str(chore.get("prompt", "")).strip():
            return False
        now = now if now is not None else _now()
        trigger = chore.get("trigger", {}) or {}
        if trigger.get("type") == "filewatch":
            return self._paths_changed(chore)
        try:
            minutes = max(int(trigger.get("minutes", 60)), 1)
        except Exception:
            minutes = 60
        return (now - float(chore.get("last_run", 0) or 0)) >= minutes * 60

    def _paths_changed(self, chore: Dict) -> bool:
        trigger = chore.get("trigger", {}) or {}
        paths = trigger.get("paths", []) or []
        seen = trigger.get("mtimes", {}) or {}
        changed = False
        current = {}
        for raw in paths:
            try:
                path = Path(str(raw))
                mtime = path.stat().st_mtime if path.exists() else -1.0
            except Exception:
                mtime = -1.0
            current[str(raw)] = mtime
            if seen.get(str(raw)) is None:
                continue  # first sighting establishes the baseline
            if mtime != seen.get(str(raw)):
                changed = True
        trigger["mtimes"] = current
        return changed

    def mark_ran(self, chore: Dict) -> None:
        """Persist last_run/run_count AND any mutated trigger baselines
        (file-watch mtimes live on the passed dict)."""
        items = self.list()
        for i, item in enumerate(items):
            if item.get("id") == chore.get("id"):
                item["last_run"] = _now()
                item["run_count"] = int(item.get("run_count", 0) or 0) + 1
                if isinstance(chore.get("trigger"), dict):
                    item["trigger"] = chore["trigger"]
                items[i] = item
                break
        _save(self.path, items)
