"""
ForgeAI self-healing system: failure recovery with state preservation.

Workflow:
    Failure → Save State → Diagnose → Recover → Resume

- Global exception handling entry point: `handle_failure()`.
- Error categorization: transient / resource / not_found / permission /
  logic / external / unknown, each with recoverability + hint.
- Crash logging to data/crash.log (shared with the GUI crash guard).
- Module restart registry: modules register restart + state callbacks.
- State snapshots under data/recovery/ for save/restore across restarts.
- Resume support: `find_interrupted()` lists checkpoints and session
  tasks left active/failed so the agent can resume them.
"""
from __future__ import annotations

import datetime
import json
import traceback
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
CRASH_LOG = DATA_DIR / "crash.log"
SNAPSHOT_DIR = DATA_DIR / "recovery"
MAX_CRASH_LINES = 500


class ErrorCategory(str, Enum):
    TRANSIENT = "transient"      # timeouts, connection resets — retry helps
    RESOURCE = "resource"        # out of memory/disk, busy device
    NOT_FOUND = "not_found"      # missing file/module/tool
    PERMISSION = "permission"    # access denied, locked files
    LOGIC = "logic"              # bugs in our own code — retry won't help
    EXTERNAL = "external"        # model server/app misbehaving
    UNKNOWN = "unknown"


def _exc_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def categorize(exc: BaseException) -> Dict[str, Any]:
    """Classify a failure and say whether automatic recovery is worth trying."""
    text = _exc_text(exc).lower()
    name = type(exc).__name__

    transient_marks = (
        "timeout", "timed out", "connection reset", "connection aborted",
        "temporarily unavailable", "too many requests", "429", "503",
        "502", "504", "broken pipe", "remote disconnected", "retry",
    )
    resource_marks = (
        "out of memory", "memoryerror", "no space", "disk full",
        "too many open files", "device is busy",
    )
    not_found_marks = (
        "no such file", "not found", "does not exist", "404",
        "no module named", "importerror", "modulenotfounderror",
    )
    permission_marks = (
        "permission denied", "permissionerror", "access is denied",
        "being used by another process", "winerror 5", "winerror 32",
    )
    external_marks = ("llama", "model server", "500 internal", "chat completions")

    if any(m in text for m in transient_marks) or name in (
        "Timeout", "ConnectTimeout", "ReadTimeout", "ConnectionError",
    ):
        category, recoverable = ErrorCategory.TRANSIENT, True
        hint = "Wait briefly and retry the same operation."
    elif any(m in text for m in resource_marks) or name == "MemoryError":
        category, recoverable = ErrorCategory.RESOURCE, True
        hint = "Free resources (smaller context, fewer parallel jobs) then retry."
    elif any(m in text for m in not_found_marks) or name in (
        "FileNotFoundError", "ModuleNotFoundError",
    ):
        category, recoverable = ErrorCategory.NOT_FOUND, False
        hint = "Recreate or re-resolve the missing file/module first."
    elif any(m in text for m in permission_marks) or name == "PermissionError":
        category, recoverable = ErrorCategory.PERMISSION, False
        hint = "Resolve the lock/permission, then retry."
    elif any(m in text for m in external_marks):
        category, recoverable = ErrorCategory.EXTERNAL, True
        hint = "Restart or wait for the external service, then retry."
    elif name in ("ValueError", "TypeError", "KeyError", "IndexError",
                  "AttributeError", "AssertionError"):
        category, recoverable = ErrorCategory.LOGIC, False
        hint = "Fix the code path; retrying the same call will fail again."
    else:
        category, recoverable = ErrorCategory.UNKNOWN, False
        hint = "Inspect the traceback before deciding to retry."

    return {
        "category": category.value,
        "recoverable": recoverable,
        "hint": hint,
        "error": _exc_text(exc),
    }


def log_crash(source: str, exc: BaseException, extra: str = "") -> Path:
    """Append a timestamped crash entry. Keeps the file bounded."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    entry = (
        f"\n[{stamp}] source={source}\n"
        f"{_exc_text(exc)}\n"
        f"{traceback.format_exc()}"
    )
    if extra:
        entry += f"\nExtra: {extra[:2000]}\n"
    try:
        with CRASH_LOG.open("a", encoding="utf-8") as fh:
            fh.write(entry)
        lines = CRASH_LOG.read_text(encoding="utf-8").splitlines()
        if len(lines) > MAX_CRASH_LINES:
            CRASH_LOG.write_text(
                "\n".join(lines[-MAX_CRASH_LINES:]), encoding="utf-8"
            )
    except Exception:
        pass
    return CRASH_LOG


def save_snapshot(name: str, data: Dict[str, Any]) -> Path:
    """Preserve module/agent state before a recovery attempt."""
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:60]
    path = SNAPSHOT_DIR / f"{safe}.json"
    payload = {
        "name": name,
        "saved": datetime.datetime.now().isoformat(timespec="seconds"),
        "state": data,
    }
    try:
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False)[:200_000],
                        encoding="utf-8")
    except Exception:
        pass
    return path


def load_snapshot(name: str) -> Optional[Dict[str, Any]]:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:60]
    path = SNAPSHOT_DIR / f"{safe}.json"
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


class RestartRegistry:
    """Modules register how to save state and restart themselves."""

    def __init__(self) -> None:
        self._restarters: Dict[str, Callable[[], bool]] = {}
        self._state_getters: Dict[str, Callable[[], Dict[str, Any]]] = {}

    def register(
        self,
        name: str,
        restart: Callable[[], bool],
        get_state: Optional[Callable[[], Dict[str, Any]]] = None,
    ) -> None:
        self._restarters[name] = restart
        if get_state is not None:
            self._state_getters[name] = get_state

    def restart(self, name: str) -> Dict[str, Any]:
        """Save state → restart → report. Never raises."""
        snapshot_path = ""
        if name in self._state_getters:
            try:
                snapshot_path = str(
                    save_snapshot(name, self._state_getters[name]())
                )
            except Exception:
                pass
        fn = self._restarters.get(name)
        if fn is None:
            return {"ok": False, "error": f"No restart handler for '{name}'.",
                    "snapshot": snapshot_path}
        try:
            ok = bool(fn())
            return {"ok": ok, "snapshot": snapshot_path,
                    "error": "" if ok else "Restart handler reported failure."}
        except Exception as exc:
            log_crash(f"restart:{name}", exc)
            return {"ok": False, "error": _exc_text(exc),
                    "snapshot": snapshot_path}

    def modules(self) -> List[str]:
        return sorted(self._restarters)


def handle_failure(
    source: str,
    exc: BaseException,
    state: Optional[Dict[str, Any]] = None,
    restarter: Optional[RestartRegistry] = None,
    restart_module: str = "",
) -> Dict[str, Any]:
    """Full pipeline: save state → diagnose → log → recover → report."""
    diagnosis = categorize(exc)
    snapshot_path = ""
    if state:
        snapshot_path = str(save_snapshot(source, state))
    log_crash(source, exc)
    recovery: Dict[str, Any] = {"attempted": False, "ok": False, "detail": ""}
    if diagnosis["recoverable"] and restarter and restart_module:
        recovery = {"attempted": True, **restarter.restart(restart_module)}
        recovery["detail"] = "Module restart attempted."
    elif not diagnosis["recoverable"]:
        recovery["detail"] = "Not recoverable automatically: " + diagnosis["hint"]
    return {
        "source": source,
        "diagnosis": diagnosis,
        "snapshot": snapshot_path,
        "recovery": recovery,
    }


def find_interrupted(
    checkpoints: Any = None,
    session_state: Any = None,
    task_manager: Any = None,
) -> Dict[str, Any]:
    """List work left interrupted (active/failed checkpoints, incomplete
    session tasks, active goals) so the agent can resume it."""
    interrupted: Dict[str, Any] = {
        "checkpoints": [], "session_task": None,
        "active_goals": [], "failed_tasks": [],
    }
    try:
        if checkpoints is not None and hasattr(checkpoints, "recent"):
            for cp in checkpoints.recent(limit=50):
                # "running" is the live status set at start(); "failed" is
                # terminal-broken. Both are resumable. "waiting_input" is a
                # deliberate pause owned by the question dialog, not rescue.
                if isinstance(cp, dict) and cp.get("status") in ("active", "running", "failed"):
                    interrupted["checkpoints"].append({
                        "id": cp.get("id"), "title": cp.get("title"),
                        "status": cp.get("status"),
                        "next_step": cp.get("next_step", ""),
                        "error": str(cp.get("error", ""))[:300],
                    })
    except Exception:
        pass
    try:
        if session_state is not None and not getattr(
            session_state, "is_complete", True
        ):
            interrupted["session_task"] = {
                "task": getattr(session_state, "current_task", ""),
                "iteration": getattr(session_state, "iteration", 0),
            }
    except Exception:
        pass
    try:
        if task_manager is not None:
            for goal in task_manager.get_active_goals():
                interrupted["active_goals"].append({
                    "id": goal.id, "title": goal.title,
                    "progress": goal.progress,
                })
            # get_active_tasks() excludes failed ones by definition, so a
            # dedicated pass over all tasks is required to see failures.
            get_all = getattr(task_manager, "get_all_tasks", None)
            tasks = get_all() if callable(get_all) else task_manager.get_active_tasks()
            for task in tasks:
                if getattr(task, "status", "") == "failed":
                    interrupted["failed_tasks"].append({
                        "id": task.id, "title": task.title,
                    })
    except Exception:
        pass
    return interrupted
