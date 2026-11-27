"""
ForgeAI Session State — persist/resume agent task state across restarts.

State is written atomically to data/agent_state.json at task boundaries
(start/iteration/complete) so the agent can resume if the application is
restarted mid-task. Callers opt out per-call with autosave=False.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

# Where state lives relative to the project root
_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
_STATE_FILE = _DATA_DIR / "agent_state.json"


def _atomic_write(path: Path, data: Dict) -> None:
    """Write JSON atomically: write to .tmp then rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        # os.replace is atomic on POSIX; on Windows it replaces the target
        try:
            os.replace(str(tmp), str(path))
        except (PermissionError, OSError):
            path.write_text(tmp.read_text(encoding='utf-8'), encoding='utf-8')
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
    except Exception:
        # Best-effort: if we can't write state, keep going silently
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


class SessionState:
    """
    Lightweight agent session state container.

    Fields
    ------
    conversation_id  : str — ID of the active conversation
    current_task     : str — the user's original request
    iteration        : int — how many agentic loop iterations have run
    tool_results     : list — accumulated tool results so far
    is_complete      : bool — whether the task was marked complete
    developer_unlocked : bool — whether elite/developer mode is active
    """

    __slots__ = (
        "conversation_id",
        "current_task",
        "iteration",
        "tool_results",
        "is_complete",
        "developer_unlocked",
    )

    def __init__(
        self,
        conversation_id: str = "",
        current_task: str = "",
        iteration: int = 0,
        tool_results: Optional[List[Dict]] = None,
        is_complete: bool = False,
        developer_unlocked: bool = False,
    ):
        self.conversation_id = conversation_id
        self.current_task = current_task
        self.iteration = iteration
        self.tool_results = tool_results or []
        self.is_complete = is_complete
        self.developer_unlocked = developer_unlocked

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "current_task": self.current_task,
            "iteration": self.iteration,
            "tool_results": self.tool_results,
            "is_complete": self.is_complete,
            "developer_unlocked": self.developer_unlocked,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SessionState":
        return cls(
            conversation_id=str(data.get("conversation_id", "")),
            current_task=str(data.get("current_task", "")),
            iteration=int(data.get("iteration", 0)),
            tool_results=list(data.get("tool_results", [])),
            is_complete=bool(data.get("is_complete", False)),
            developer_unlocked=bool(data.get("developer_unlocked", False)),
        )

    # ── Persistence ───────────────────────────────────────────────────────────

    def save(self, path: Path = _STATE_FILE) -> None:
        """Atomically persist state to disk."""
        _atomic_write(path, self.to_dict())

    @classmethod
    def load(cls, path: Path = _STATE_FILE) -> "SessionState":
        """Load state from disk, returning a blank state if absent/corrupt."""
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return cls.from_dict(data)
        except Exception:
            pass
        return cls()

    def clear(self, path: Path = _STATE_FILE) -> None:
        """Reset state and overwrite the file with an empty state."""
        self.conversation_id = ""
        self.current_task = ""
        self.iteration = 0
        self.tool_results = []
        self.is_complete = False
        self.developer_unlocked = False
        self.save(path)

    # ── Convenience mutators ──────────────────────────────────────────────────

    def record_tool_result(self, result: Dict, autosave: bool = True) -> None:
        """Append a tool result and optionally persist immediately."""
        self.tool_results.append(result)
        if autosave:
            self.save()

    def start_task(
        self,
        task: str,
        conversation_id: str = "",
        autosave: bool = True,
    ) -> None:
        """Begin tracking a new task, resetting iteration counter."""
        self.current_task = task
        self.conversation_id = conversation_id
        self.iteration = 0
        self.tool_results = []
        self.is_complete = False
        if autosave:
            self.save()

    def increment_iteration(self, autosave: bool = True) -> None:
        self.iteration += 1
        if autosave:
            self.save()

    def mark_complete(self, autosave: bool = True) -> None:
        self.is_complete = True
        if autosave:
            self.save()

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"SessionState(task={self.current_task!r:.40}, "
            f"iter={self.iteration}, tools={len(self.tool_results)}, "
            f"done={self.is_complete})"
        )
