"""Durable task checkpoints for resume, review, and recovery."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any


class TaskCheckpointStore:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(__file__).resolve().parents[2] / "data" / "task_checkpoints.json"

    def _load(self) -> list[dict]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.replace(temp, self.path)
        except OSError:
            # Cloud-sync folders can briefly lock a file. A direct write keeps
            # recovery information available rather than losing the checkpoint.
            self.path.write_text(temp.read_text(encoding="utf-8"), encoding="utf-8")
            temp.unlink(missing_ok=True)

    def start(self, title: str, project_path: str, conversation_id: str = "", plan: list[dict] | None = None) -> dict:
        item = {"id": str(uuid.uuid4()), "title": title, "project_path": project_path, "conversation_id": conversation_id,
                "status": "running", "plan": plan or [], "completed_steps": [], "changed_files": [], "commands": [],
                "next_step": "Plan and inspect the project.", "error": "", "created": datetime.now().isoformat(), "updated": datetime.now().isoformat()}
        items = self._load(); items.insert(0, item); self._save(items[:200]); return item

    def update(self, checkpoint_id: str, **changes: Any) -> dict | None:
        items = self._load()
        for item in items:
            if item.get("id") == checkpoint_id:
                item.update(changes); item["updated"] = datetime.now().isoformat(); self._save(items); return item
        return None

    def recent(self, project_path: str = "", limit: int = 20) -> list[dict]:
        items = self._load()
        if project_path: items = [item for item in items if item.get("project_path") == project_path]
        return items[:limit]

    def purge_conversations(self, conversation_ids: list[str]) -> int:
        """Delete recovery records that belong to deleted conversations."""
        ids = {str(cid) for cid in conversation_ids if str(cid)}
        if not ids:
            return 0
        items = self._load()
        kept = [item for item in items if str(item.get("conversation_id", "")) not in ids]
        removed = len(items) - len(kept)
        if removed:
            self._save(kept)
        return removed

    def purge_orphaned_conversations(self, valid_conversation_ids: list[str]) -> int:
        """Remove checkpoints tied to chats that no longer exist."""
        valid = {str(cid) for cid in valid_conversation_ids if str(cid)}
        stale = {
            str(item.get("conversation_id", "")) for item in self._load()
            if item.get("conversation_id") and str(item.get("conversation_id", "")) not in valid
        }
        return self.purge_conversations(list(stale))
