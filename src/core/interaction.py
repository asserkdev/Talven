"""User-interaction control flow shared by the agent, tools, and GUI.

Two operations need to *stop* a run instead of returning a plain tool result:

* **ask the user a question** — the run pauses, the question is stored for the
  owning conversation, and the answer resumes the same run.
* **request a mode switch** — the request is validated and applied as a real
  state change, never as a sentence that claims something happened.

Keeping the exception and the pending-question store in one small module means
the tool registry can re-raise control-flow exceptions instead of treating them
as tool failures, and the GUI can recover an unanswered question after restart.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_QUESTION_STORE = PROJECT_ROOT / "data" / "pending_questions.json"

VALID_WORK_MODES = ("Ask", "Plan", "Build", "Review", "Uncensored")

# Modes that can write files and execute commands.  ``Uncensored`` is a real
# fifth mode with the same full capability set as Build, not a relabelled
# selector entry: the requirement is that it can ask, plan, build and review.
FULL_CAPABILITY_MODES = frozenset({"Build", "Uncensored"})

# Escalating into a mode that can change the machine is never applied silently.
# The agent queues the request and the GUI asks the user.
APPROVAL_REQUIRED_MODES = frozenset({"Build", "Uncensored"})


class AskUserNeeded(Exception):
    """Raised inside a tool call to pause the active run for user input."""

    def __init__(
        self,
        question: str,
        options: Optional[List[str]] = None,
        *,
        conversation_id: str = "",
        run_id: str = "",
        original_request: str = "",
    ) -> None:
        self.question = str(question).strip()
        self.options = [str(item) for item in (options or []) if str(item).strip()]
        self.conversation_id = str(conversation_id or "")
        self.run_id = str(run_id or uuid.uuid4().hex)
        self.original_request = str(original_request or "")
        super().__init__(self.question)

    def payload(self) -> Dict[str, Any]:
        return {
            "question": self.question,
            "options": self.options,
            "conversation_id": self.conversation_id,
            "run_id": self.run_id,
            "original_request": self.original_request,
        }


class PendingQuestionStore:
    """Durable, per-conversation pending question.

    The file is a JSON object keyed by conversation id.  Writes are atomic and
    a corrupt file is preserved (with a ``.corrupt`` suffix) rather than being
    silently replaced.
    """

    def __init__(self, path: Path | str = DEFAULT_QUESTION_STORE) -> None:
        self.path = Path(path)

    # ── storage ────────────────────────────────────────────────────────────
    def _load(self) -> Dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            try:
                self.path.replace(self.path.with_suffix(".corrupt"))
            except OSError:
                pass
            return {}

    def _save(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.replace(temp, self.path)
        except OSError:
            # OneDrive/antivirus can briefly lock the target; retry a few times
            # with a direct copy before surfacing the failure.
            for _ in range(3):
                time.sleep(0.05)
                try:
                    os.replace(temp, self.path)
                    return
                except OSError:
                    continue
            try:
                self.path.write_text(temp.read_text(encoding="utf-8"), encoding="utf-8")
                temp.unlink(missing_ok=True)
            except OSError:
                temp.unlink(missing_ok=True)
                raise

    # ── API ────────────────────────────────────────────────────────────────
    def put(
        self,
        conversation_id: str,
        question: str,
        options: Optional[List[str]] = None,
        *,
        run_id: str = "",
        original_request: str = "",
        checkpoint_id: str = "",
    ) -> Dict[str, Any]:
        record = {
            "id": str(run_id or uuid.uuid4().hex),
            "conversation_id": str(conversation_id or ""),
            "question": str(question).strip(),
            "options": [str(item) for item in (options or []) if str(item).strip()],
            "original_request": str(original_request or ""),
            "checkpoint_id": str(checkpoint_id or ""),
            "asked_at": time.time(),
            "status": "pending",
        }
        data = self._load()
        data[record["conversation_id"]] = record
        self._save(data)
        return record

    def get(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        record = self._load().get(str(conversation_id or ""))
        return record if isinstance(record, dict) and record.get("status") == "pending" else None

    def pop(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        data = self._load()
        record = data.pop(str(conversation_id or ""), None)
        self._save(data)
        return record if isinstance(record, dict) else None

    def all_pending(self) -> List[Dict[str, Any]]:
        return [
            item for item in self._load().values()
            if isinstance(item, dict) and item.get("status") == "pending"
        ]

    def purge(self, conversation_ids: List[str]) -> int:
        data = self._load()
        removed = 0
        for cid in conversation_ids:
            if str(cid) in data:
                removed += 1
                data.pop(str(cid), None)
        if removed:
            self._save(data)
        return removed


def normalize_mode(value: Any) -> str:
    """Return a canonical work-mode name or an empty string."""
    text = str(value or "").strip()
    for mode in VALID_WORK_MODES:
        if text.casefold() == mode.casefold():
            return mode
    return ""


def can_modify(mode: Any) -> bool:
    """True when the mode may write files or run commands."""
    return normalize_mode(mode) in FULL_CAPABILITY_MODES


def requires_approval(mode: Any) -> bool:
    """True when switching into the mode needs explicit user approval."""
    return normalize_mode(mode) in APPROVAL_REQUIRED_MODES
