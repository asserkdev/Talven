"""
ForgeAI task decomposition: break large goals into smaller verifiable goals.

    Large Goal → Subtask A, B, C (+ dependencies) → Validation → Completion

- `Decomposer` proposes subtasks via the model (JSON) with a purely
  heuristic fallback (generic phases), so decomposition never depends
  on model availability.
- Subtasks become real Tasks linked to the goal; ordering constraints
  live in a sidecar `SubtaskStore` (depends_on lists) so the core task
  schema stays stable.
- Progress is estimated from completed/total subtasks; a subtask is
  only "done" when its task status is completed AND optional
  validation passes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SUBTASKS_FILE = DATA_DIR / "subtasks.json"

# Generic, project-agnostic phase verbs for the heuristic fallback.
_FALLBACK_PHASES = [
    ("Survey", "Inspect the relevant parts of the project and record what exists."),
    ("Implement", "Make the smallest safe change that advances the goal."),
    ("Verify", "Run the relevant checks and confirm the change works."),
]


def _load(path: Path) -> Dict:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save(path: Path, data: Dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                        encoding="utf-8")
    except Exception:
        pass


class SubtaskStore:
    """Dependency sidecar: task_id → {goal_id, depends_on, status}."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else SUBTASKS_FILE

    def _all(self) -> Dict:
        return _load(self.path)

    def add(self, task_id: str, goal_id: str,
            depends_on: Optional[List[str]] = None) -> None:
        data = self._all()
        data[task_id] = {"goal_id": goal_id,
                         "depends_on": list(depends_on or []),
                         "status": "pending"}
        _save(self.path, data)

    def set_status(self, task_id: str, status: str) -> None:
        data = self._all()
        if task_id in data:
            data[task_id]["status"] = status
            _save(self.path, data)

    def for_goal(self, goal_id: str) -> Dict[str, Dict]:
        return {tid: info for tid, info in self._all().items()
                if info.get("goal_id") == goal_id}

    def ready_tasks(self, goal_id: str) -> List[str]:
        """Subtasks whose dependencies are all completed."""
        data = self.for_goal(goal_id)
        ready = []
        for tid, info in data.items():
            if info.get("status") in ("completed", "failed", "cancelled"):
                continue
            if all(data.get(d, {}).get("status") == "completed"
                   for d in info.get("depends_on", [])):
                ready.append(tid)
        return ready

    def progress(self, goal_id: str) -> int:
        data = self.for_goal(goal_id)
        if not data:
            return 0
        done = sum(1 for info in data.values() if info.get("status") == "completed")
        return round(100 * done / len(data))


class Decomposer:
    """Propose subtasks for a goal. Model first, heuristics as fallback."""

    def __init__(self, llm: Any = None) -> None:
        self.llm = llm

    def decompose(self, goal_title: str, goal_description: str = "",
                  max_subtasks: int = 6) -> List[Dict[str, str]]:
        """Return [{title, description}]. Never raises, never empty."""
        proposal = self._via_model(goal_title, goal_description, max_subtasks)
        if proposal:
            return proposal[:max_subtasks]
        return self._fallback(goal_title, goal_description)

    def _via_model(self, title: str, description: str,
                   max_subtasks: int) -> List[Dict[str, str]]:
        if self.llm is None:
            return []
        try:
            prompt = (
                "Break this goal into small ordered subtasks. Reply with ONLY a "
                f"JSON array (max {max_subtasks} items) of objects with 'title' "
                f"and 'description' keys. Goal: {title}. Details: {description[:500]}"
            )
            raw = self.llm.chat(
                [{"role": "user", "content": prompt}],
                temperature=0.2, max_tokens=600,
            )
            # Providers may return structured content (dict/list) instead
            # of text — handle both before falling back to regex parsing.
            if isinstance(raw, list):
                items = raw
            elif isinstance(raw, dict):
                items = raw.get("subtasks", raw.get("items", [raw]))
            else:
                text = str(raw)
                match = re.search(r"\[.*\]", text, re.S)
                try:
                    items = json.loads(match.group(0) if match else text)
                except Exception:
                    return []
            if not isinstance(items, list):
                return []
            out = []
            for entry in items:
                if isinstance(entry, dict) and entry.get("title"):
                    out.append({"title": str(entry["title"])[:160],
                                "description": str(entry.get("description", ""))[:500]})
            return out
        except Exception:
            return []

    def _fallback(self, title: str, description: str) -> List[Dict[str, str]]:
        """Generic phases + any numbered/bulleted steps found in the text."""
        steps = []
        for line in (description or "").splitlines():
            match = re.match(r"\s*(?:\d+[.)\-]|[-*])\s+(.+)", line)
            # Two-letter minimum: real steps ("Run", "One") count, but
            # single-letter enumeration noise does not.
            if match and len(match.group(1).strip()) >= 2:
                steps.append(match.group(1).strip()[:160])
        subtasks = [{"title": f"{title[:100]} - {s[:60]}", "description": s}
                    for s in steps[:6]]
        if subtasks:
            return subtasks
        return [{"title": f"{title[:100]} - {phase}",
                 "description": f"{desc} (Goal: {title[:120]})"}
                for phase, desc in _FALLBACK_PHASES]


def plan_goal(task_manager: Any, store: SubtaskStore, goal_id: str,
              subtasks: List[Dict[str, str]],
              conversation_id: str = "") -> List[str]:
    """Create tasks for each subtask, link them to the goal in order
    (each depends on the previous), and return the task ids."""
    ids: List[str] = []
    previous: Optional[str] = None
    for sub in subtasks:
        try:
            task = task_manager.create_task(
                title=sub.get("title", "Subtask")[:160],
                description=sub.get("description", ""),
                conversation_id=conversation_id or f"goal:{goal_id}",
            )
        except Exception:
            continue
        ids.append(task.id)
        try:
            if hasattr(task_manager, "link_task_to_goal"):
                task_manager.link_task_to_goal(goal_id, task.id)
            store.add(task.id, goal_id,
                      depends_on=[previous] if previous else [])
        except Exception:
            pass
        previous = task.id
    return ids
