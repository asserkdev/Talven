"""Talven session state — durable, per-conversation run state.

Every conversation gets its own state file under ``data/sessions/`` so two
chats that generate at the same time can never overwrite one another.  The
legacy single ``data/agent_state.json`` is still read for compatibility when no
conversation id is supplied.

State is written atomically.  A failed write is *reported* through
``last_error`` instead of being swallowed: losing recovery data silently was
one of the reasons interrupted runs looked clean after a restart.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
_LEGACY_STATE_FILE = DATA_DIR / "agent_state.json"
# Kept as a module-level alias: tests and callers redirect persistence by
# replacing this one name.  The per-conversation directory is derived from it
# so a redirected state file redirects the whole session store.
_STATE_FILE = _LEGACY_STATE_FILE
_SESSIONS_DIR = DATA_DIR / "sessions"

RUN_STATUSES = {
    "idle", "running", "waiting_input", "completed", "stopped", "failed", "interrupted",
}


def conversations_dir() -> Path:
    """Directory that holds one state file per conversation.

    Derived from ``_STATE_FILE`` so redirecting the legacy state path (tests,
    portable installs) redirects the per-conversation store too.
    """
    base = Path(_STATE_FILE)
    return base.parent / "sessions"


def conversation_state_path(conversation_id: str, base_dir: Path | None = None) -> Path:
    """Return the isolated state file for a conversation."""
    root = Path(base_dir) if base_dir is not None else conversations_dir()
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(conversation_id or "default"))
    return root / f"{safe[:120]}.json"


def _atomic_write(path: Path, data: Dict) -> None:
    """Write JSON atomically and surface lock failures to the caller."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    tmp.write_text(payload, encoding="utf-8")
    try:
        os.replace(tmp, path)
    except OSError as exc:
        # OneDrive and antivirus scanners can hold a transient lock. Retry a
        # few times, then fall back to a direct write so recovery data is not
        # lost, and raise only if that also fails.
        for _ in range(4):
            time.sleep(0.05)
            try:
                os.replace(tmp, path)
                return
            except OSError:
                continue
        try:
            path.write_text(payload, encoding="utf-8")
        except OSError:
            raise exc
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


class SessionState:
    """Recoverable state for one conversation / run.

    Fields
    ------
    conversation_id : str
    current_task    : str
    iteration       : int
    tool_results    : list[dict]
    is_complete     : bool
    developer_unlocked : bool
    status          : idle|running|waiting_input|completed|stopped|failed|interrupted
    partial_response: str — last durable assistant text
    events          : bounded list of run events
    pending_question: dict|None
    started_at / updated_at : float
    last_error      : str — persistence error, empty on success
    """

    __slots__ = (
        "conversation_id", "current_task", "iteration", "tool_results",
        "is_complete", "developer_unlocked", "status", "partial_response",
        "events", "pending_question", "started_at", "updated_at",
        "last_error", "path",
    )

    def __init__(
        self,
        conversation_id: str = "",
        current_task: str = "",
        iteration: int = 0,
        tool_results: Optional[List[Dict]] = None,
        is_complete: bool = False,
        developer_unlocked: bool = False,
        *,
        status: str = "idle",
        partial_response: str = "",
        events: Optional[List[Dict]] = None,
        pending_question: Optional[Dict] = None,
        started_at: float = 0.0,
        updated_at: float = 0.0,
        path: Path | None = None,
    ) -> None:
        self.conversation_id = str(conversation_id or "")
        self.current_task = str(current_task or "")
        self.iteration = int(iteration)
        self.tool_results = list(tool_results or [])
        self.is_complete = bool(is_complete)
        self.developer_unlocked = bool(developer_unlocked)
        self.status = status if status in RUN_STATUSES else "idle"
        self.partial_response = str(partial_response or "")
        self.events = list(events or [])[-200:]
        self.pending_question = pending_question if isinstance(pending_question, dict) else None
        self.started_at = float(started_at or 0.0)
        self.updated_at = float(updated_at or 0.0)
        self.last_error = ""
        self.path = Path(path) if path is not None else conversation_state_path(self.conversation_id)

    # ── Serialisation ────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "current_task": self.current_task,
            "iteration": self.iteration,
            "tool_results": self.tool_results,
            "is_complete": self.is_complete,
            "developer_unlocked": self.developer_unlocked,
            "status": self.status,
            "partial_response": self.partial_response,
            "events": self.events,
            "pending_question": self.pending_question,
            "started_at": self.started_at,
            "updated_at": self.updated_at or time.time(),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], *, path: Path | None = None) -> "SessionState":
        return cls(
            conversation_id=str(data.get("conversation_id", "")),
            current_task=str(data.get("current_task", "")),
            iteration=int(data.get("iteration", 0) or 0),
            tool_results=list(data.get("tool_results", []) or []),
            is_complete=bool(data.get("is_complete", False)),
            developer_unlocked=bool(data.get("developer_unlocked", False)),
            status=str(data.get("status", "idle") or "idle"),
            partial_response=str(data.get("partial_response", "")),
            events=list(data.get("events", []) or []),
            pending_question=data.get("pending_question") if isinstance(data.get("pending_question"), dict) else None,
            started_at=float(data.get("started_at", 0.0) or 0.0),
            updated_at=float(data.get("updated_at", 0.0) or 0.0),
            path=path,
        )

    # ── Persistence ──────────────────────────────────────────────────────────

    def save(self, path: Path | str | None = None) -> bool:
        """Atomically persist state. Returns False and records the error."""
        target = Path(path) if path is not None else self.path
        self.path = target
        self.updated_at = time.time()
        try:
            _atomic_write(target, self.to_dict())
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False

    @classmethod
    def load(cls, path: Path | str | None = None, *, conversation_id: str = "") -> "SessionState":
        target = Path(path) if path is not None else (
            conversation_state_path(conversation_id) if conversation_id else Path(_STATE_FILE)
        )
        try:
            if target.exists():
                data = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return cls.from_dict(data, path=target)
        except (OSError, json.JSONDecodeError):
            pass
        return cls(conversation_id=conversation_id, path=target)

    @classmethod
    def for_conversation(cls, conversation_id: str, base_dir: Path | None = None) -> "SessionState":
        path = conversation_state_path(conversation_id, base_dir)
        return cls.load(path, conversation_id=conversation_id)

    def clear(self, path: Path | str | None = None) -> None:
        self.conversation_id = ""
        self.current_task = ""
        self.iteration = 0
        self.tool_results = []
        self.is_complete = False
        self.developer_unlocked = False
        self.status = "idle"
        self.partial_response = ""
        self.events = []
        self.pending_question = None
        self.started_at = 0.0
        self.save(path)

    # ── Convenience mutators ─────────────────────────────────────────────────

    def record_tool_result(self, result: Dict, autosave: bool = True) -> None:
        self.tool_results.append(result)
        self.tool_results = self.tool_results[-100:]
        if autosave:
            self.save()

    def start_task(self, task: str, conversation_id: str = "", autosave: bool = True) -> None:
        if conversation_id and conversation_id != self.conversation_id:
            self.conversation_id = conversation_id
            self.path = conversation_state_path(conversation_id)
        self.current_task = str(task)
        self.iteration = 0
        self.tool_results = []
        self.is_complete = False
        self.status = "running"
        self.partial_response = ""
        self.events = []
        self.pending_question = None
        self.started_at = time.time()
        if autosave:
            self.save()

    def increment_iteration(self, autosave: bool = True) -> None:
        self.iteration += 1
        if autosave:
            self.save()

    def mark_complete(self, autosave: bool = True) -> None:
        self.is_complete = True
        self.status = "completed"
        self.pending_question = None
        if autosave:
            self.save()

    def set_status(self, status: str, autosave: bool = True) -> None:
        if status in RUN_STATUSES:
            self.status = status
            if status == "completed":
                self.is_complete = True
        if autosave:
            self.save()

    def set_partial(self, text: str, autosave: bool = True) -> None:
        """Persist the streamed answer so a force-close keeps visible work."""
        self.partial_response = str(text or "")
        if autosave:
            self.save()

    def add_event(self, message: str, phase: str = "activity", autosave: bool = False) -> None:
        self.events.append({
            "time": time.time(),
            "phase": str(phase)[:40],
            "message": str(message)[:500],
        })
        self.events = self.events[-200:]
        if autosave:
            self.save()

    def set_pending_question(self, question: Optional[Dict], autosave: bool = True) -> None:
        self.pending_question = question if isinstance(question, dict) else None
        self.status = "waiting_input" if self.pending_question else "running"
        if autosave:
            self.save()

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"SessionState(conv={self.conversation_id!r}, status={self.status}, "
            f"iter={self.iteration}, tools={len(self.tool_results)}, "
            f"partial={len(self.partial_response)})"
        )
