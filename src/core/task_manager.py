"""
ForgeAI Task & Goal Manager.

Provides persistent task and goal tracking for the agent.
Tasks and goals are stored in data/tasks.json and data/goals.json
using atomic writes.
"""
from __future__ import annotations

import json
import os
import uuid
import datetime
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Dict, Any

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
TASKS_FILE = DATA_DIR / "tasks.json"
GOALS_FILE = DATA_DIR / "goals.json"


def _now() -> str:
    return datetime.datetime.now().isoformat()


def _atomic_write(path: Path, data: Any) -> None:
    """Write JSON atomically. Falls back to direct write on Windows rename failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        # os.replace is atomic on POSIX; on Windows it can fail if the target
        # is locked by OneDrive or another process — fall back to direct write.
        try:
            os.replace(str(tmp), str(path))
        except (PermissionError, OSError):
            # Direct write fallback
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        # Last resort: direct write
        try:
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, type(default)):
                return data
    except Exception:
        pass
    return default


@dataclass
class Task:
    id: str
    title: str
    description: str
    status: str          # pending | active | completed | failed | cancelled
    priority: int        # 1-5
    created: str
    updated: str
    conversation_id: str
    steps: List[str]
    current_step: int
    result: str

    @classmethod
    def from_dict(cls, d: Dict) -> "Task":
        return cls(
            id=d.get("id", ""),
            title=d.get("title", ""),
            description=d.get("description", ""),
            status=d.get("status", "pending"),
            priority=int(d.get("priority", 3)),
            created=d.get("created", _now()),
            updated=d.get("updated", _now()),
            conversation_id=d.get("conversation_id", ""),
            steps=list(d.get("steps", [])),
            current_step=int(d.get("current_step", 0)),
            result=d.get("result", ""),
        )

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class Goal:
    id: str
    title: str
    description: str
    status: str          # pending | active | completed | failed
    sub_goals: List[str]
    tasks: List[str]
    created: str
    progress: int        # 0-100
    conversation_id: str = ""

    @classmethod
    def from_dict(cls, d: Dict) -> "Goal":
        return cls(
            id=d.get("id", ""),
            title=d.get("title", ""),
            description=d.get("description", ""),
            status=d.get("status", "pending"),
            sub_goals=list(d.get("sub_goals", [])),
            tasks=list(d.get("tasks", [])),
            created=d.get("created", _now()),
            progress=int(d.get("progress", 0)),
            conversation_id=str(d.get("conversation_id", "")),
        )

    def to_dict(self) -> Dict:
        return asdict(self)


class TaskManager:
    """Manages tasks and goals for the ForgeAI agent."""

    def __init__(
        self,
        tasks_file: Optional[Path] = None,
        goals_file: Optional[Path] = None,
    ):
        self._tasks_file = tasks_file or TASKS_FILE
        self._goals_file = goals_file or GOALS_FILE
        self._tasks: Dict[str, Task] = {}
        self._goals: Dict[str, Goal] = {}
        self._load()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        tasks_raw = _load_json(self._tasks_file, [])
        for item in tasks_raw:
            try:
                t = Task.from_dict(item)
                self._tasks[t.id] = t
            except Exception:
                pass

        goals_raw = _load_json(self._goals_file, [])
        for item in goals_raw:
            try:
                g = Goal.from_dict(item)
                self._goals[g.id] = g
            except Exception:
                pass

    def _save_tasks(self) -> None:
        _atomic_write(self._tasks_file, [t.to_dict() for t in self._tasks.values()])

    def _save_goals(self) -> None:
        _atomic_write(self._goals_file, [g.to_dict() for g in self._goals.values()])

    # ── Task operations ───────────────────────────────────────────────────────

    def create_task(
        self,
        title: str,
        description: str,
        conversation_id: str = "",
        priority: int = 3,
    ) -> Task:
        now = _now()
        task = Task(
            id=str(uuid.uuid4()),
            title=title,
            description=description,
            status="pending",
            priority=max(1, min(5, priority)),
            created=now,
            updated=now,
            conversation_id=conversation_id,
            steps=[],
            current_step=0,
            result="",
        )
        self._tasks[task.id] = task
        self._save_tasks()
        return task

    def update_task(self, task_id: str, **kwargs) -> Task:
        task = self._tasks.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id!r} not found")

        allowed = {
            "title", "description", "status", "priority",
            "conversation_id", "steps", "current_step", "result",
        }
        for key, value in kwargs.items():
            if key in allowed:
                setattr(task, key, value)

        task.updated = _now()
        self._save_tasks()
        return task

    def complete_task(self, task_id: str, result: str = "") -> Task:
        return self.update_task(task_id, status="completed", result=result)

    def fail_task(self, task_id: str, reason: str = "") -> Task:
        return self.update_task(task_id, status="failed", result=reason)

    def get_active_tasks(self) -> List[Task]:
        return [t for t in self._tasks.values() if t.status == "active"]

    def get_pending_tasks(self) -> List[Task]:
        return [t for t in self._tasks.values() if t.status == "pending"]

    def get_all_tasks(self) -> List[Task]:
        return list(self._tasks.values())

    # ── Goal operations ───────────────────────────────────────────────────────

    def create_goal(self, title: str, description: str, conversation_id: str = "") -> Goal:
        now = _now()
        goal = Goal(
            id=str(uuid.uuid4()),
            title=title,
            description=description,
            status="active",
            sub_goals=[],
            tasks=[],
            created=now,
            progress=0,
            conversation_id=str(conversation_id or ""),
        )
        self._goals[goal.id] = goal
        self._save_goals()
        return goal

    def purge_conversation_data(self, conversation_ids: List[str]) -> Dict[str, int]:
        """Remove chat-owned tasks/goals when their conversations are deleted.

        Tasks intentionally created outside a chat have an empty conversation
        ID and are retained. Older goals did not store an owner; those are
        removed only when every linked task was removed in this purge.
        """
        ids = {str(cid) for cid in conversation_ids if str(cid)}
        if not ids:
            return {"tasks": 0, "goals": 0}
        removed_task_ids = {
            task_id for task_id, task in self._tasks.items()
            if task.conversation_id in ids
        }
        for task_id in removed_task_ids:
            self._tasks.pop(task_id, None)

        removed_goals = set()
        for goal_id, goal in list(self._goals.items()):
            owner = str(getattr(goal, "conversation_id", ""))
            original_links = list(goal.tasks)
            goal.tasks = [task_id for task_id in goal.tasks if task_id not in removed_task_ids]
            legacy_goal_became_empty = bool(original_links) and not goal.tasks
            if owner in ids or (not owner and legacy_goal_became_empty):
                self._goals.pop(goal_id, None)
                removed_goals.add(goal_id)

        if removed_task_ids:
            self._save_tasks()
        if removed_goals or removed_task_ids:
            self._save_goals()
        return {"tasks": len(removed_task_ids), "goals": len(removed_goals)}

    def purge_orphaned_conversation_data(self, valid_conversation_ids: List[str]) -> Dict[str, int]:
        """Remove data owned by chats that no longer exist.

        This migration-safe cleanup also removes legacy goals whose linked task
        IDs all disappeared. Empty-owner standalone tasks remain user-owned.
        """
        valid = {str(cid) for cid in valid_conversation_ids if str(cid)}
        stale_owners = {
            task.conversation_id for task in self._tasks.values()
            if task.conversation_id and task.conversation_id not in valid
        }
        summary = self.purge_conversation_data(list(stale_owners))
        existing_task_ids = set(self._tasks)
        legacy_empty = [
            goal_id for goal_id, goal in self._goals.items()
            if not getattr(goal, "conversation_id", "") and goal.tasks
            and not any(task_id in existing_task_ids for task_id in goal.tasks)
        ]
        for goal_id in legacy_empty:
            self._goals.pop(goal_id, None)
        if legacy_empty:
            self._save_goals()
        summary["goals"] += len(legacy_empty)
        return summary

    def delete_goal_and_linked_tasks(self, goal_id: str) -> Dict[str, int]:
        """Delete one explicit goal together with the tasks it owns/links."""
        goal = self._goals.pop(goal_id, None)
        if goal is None:
            return {"tasks": 0, "goals": 0}
        linked = set(goal.tasks)
        for task_id in linked:
            self._tasks.pop(task_id, None)
        self._save_tasks()
        self._save_goals()
        return {"tasks": len(linked), "goals": 1}

    def update_goal_progress(self, goal_id: str, progress: int) -> Goal:
        goal = self._goals.get(goal_id)
        if goal is None:
            raise KeyError(f"Goal {goal_id!r} not found")
        goal.progress = max(0, min(100, progress))
        if goal.progress >= 100:
            goal.status = "completed"
        self._save_goals()
        return goal

    def get_active_goals(self) -> List[Goal]:
        return [g for g in self._goals.values() if g.status in ("active", "pending")]

    def get_all_goals(self) -> List[Goal]:
        return list(self._goals.values())

    def get_goal(self, goal_id: str) -> Optional[Goal]:
        return self._goals.get(goal_id)

    def link_task_to_goal(self, goal_id: str, task_id: str) -> Goal:
        """Attach an existing task to a goal (used by decomposition)."""
        goal = self._goals.get(goal_id)
        if goal is None:
            raise KeyError(f"Goal {goal_id!r} not found")
        if task_id not in goal.tasks:
            goal.tasks.append(task_id)
        self._save_goals()
        return goal

    def add_sub_goal(self, goal_id: str, title: str) -> Goal:
        """Record a named sub-goal under a goal (nested task support)."""
        goal = self._goals.get(goal_id)
        if goal is None:
            raise KeyError(f"Goal {goal_id!r} not found")
        title = str(title or "").strip()[:160]
        if title and title not in goal.sub_goals:
            goal.sub_goals.append(title)
        self._save_goals()
        return goal

    def complete_goal(self, goal_id: str) -> Goal:
        goal = self._goals.get(goal_id)
        if goal is None:
            raise KeyError(f"Goal {goal_id!r} not found")
        goal.status = "completed"
        goal.progress = 100
        self._save_goals()
        return goal

    def fail_goal(self, goal_id: str, reason: str = "") -> Goal:
        goal = self._goals.get(goal_id)
        if goal is None:
            raise KeyError(f"Goal {goal_id!r} not found")
        goal.status = "failed"
        if reason:
            goal.description = (goal.description + f"\nFailure: {reason[:300]}").strip()
        self._save_goals()
        return goal

    # ── Agent formatting ──────────────────────────────────────────────────────

    def format_tasks_for_agent(self, conversation_id: Optional[str] = None) -> str:
        """Format active/pending tasks, optionally scoped to one chat."""
        active  = self.get_active_tasks()
        pending = self.get_pending_tasks()
        items   = active + pending
        if conversation_id is not None:
            items = [task for task in items if task.conversation_id == conversation_id]

        if not items:
            return "(no active or pending tasks)"

        lines = []
        for t in items[:20]:
            stars = "★" * t.priority + "☆" * (5 - t.priority)
            lines.append(
                f"[{t.status.upper()}] {t.title} [{stars}]\n"
                f"  {t.description[:120]}"
            )
        return "\n".join(lines)

    def format_goals_for_agent(self, conversation_id: Optional[str] = None) -> str:
        """Format active goals, optionally scoped to one chat."""
        goals = self.get_active_goals()
        if conversation_id is not None:
            goals = [goal for goal in goals
                     if getattr(goal, "conversation_id", "") == conversation_id]

        if not goals:
            return "(no active goals)"

        lines = []
        for g in goals[:10]:
            bar = "█" * (g.progress // 10) + "░" * (10 - g.progress // 10)
            lines.append(
                f"[{g.status.upper()}] {g.title} [{bar}] {g.progress}%\n"
                f"  {g.description[:120]}"
            )
        return "\n".join(lines)

    def format_for_agent(self, conversation_id: Optional[str] = None) -> str:
        """Full formatted string for system prompt."""
        tasks_str = self.format_tasks_for_agent(conversation_id)
        goals_str = self.format_goals_for_agent(conversation_id)
        return f"TASKS:\n{tasks_str}\n\nGOALS:\n{goals_str}"
