"""Task-scoped change capture, diffs, and reversible local snapshots."""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


EXCLUDED = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "runtime", "models", ".forgeai"}
MAX_FILE_BYTES = 1_000_000


@dataclass
class FileSnapshot:
    content: str
    digest: str


@dataclass
class ChangeSet:
    project_path: Path
    before: dict[str, FileSnapshot] = field(default_factory=dict)
    created: str = field(default_factory=lambda: datetime.now().isoformat())

    def capture_before(self) -> None:
        self.before = self._files()

    def changes(self) -> list[dict]:
        after = self._files()
        paths = sorted(set(self.before) | set(after))
        result = []
        for path in paths:
            old, new = self.before.get(path), after.get(path)
            if old and new and old.digest == new.digest:
                continue
            old_text, new_text = (old.content if old else ""), (new.content if new else "")
            kind = "modified" if old and new else "added" if new else "deleted"
            diff = "".join(difflib.unified_diff(old_text.splitlines(keepends=True), new_text.splitlines(keepends=True), fromfile=f"a/{path}", tofile=f"b/{path}", lineterm=""))
            result.append({"path": path, "kind": kind, "before_chars": len(old_text), "after_chars": len(new_text), "diff": diff})
        return result

    def rollback(self, paths: list[str] | None = None) -> list[str]:
        # Include files added after the snapshot as well as original files.
        # This makes "rollback all" genuinely restore the task's starting state.
        # NOTE: None means "everything"; an explicit empty list means "nothing".
        targets = set(paths) if paths is not None else (set(self.before) | set(self._files()))
        restored = []
        for relative in targets:
            target = (self.project_path / relative).resolve()
            try:
                target.relative_to(self.project_path.resolve())
            except ValueError:
                continue  # escape attempt: skip instead of crashing
            if relative not in self.before:
                if target.exists() and target.is_file():
                    target.unlink()
                    restored.append(relative)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(self.before[relative].content, encoding="utf-8")
            restored.append(relative)
        return restored

    def save_audit(self, data_path: Path | None = None) -> Path:
        path = data_path or self.project_path / ".forgeai" / "change_history.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        try: history = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): history = []
        history.insert(0, {"created": self.created, "project_path": str(self.project_path), "changes": self.changes()})
        temp = path.with_suffix(".tmp"); temp.write_text(json.dumps(history[:100], indent=2, ensure_ascii=False), encoding="utf-8"); os.replace(temp, path)
        return path

    def _files(self) -> dict[str, FileSnapshot]:
        result: dict[str, FileSnapshot] = {}
        try:
            for file in self.project_path.rglob("*"):
                if not file.is_file() or any(part in EXCLUDED for part in file.relative_to(self.project_path).parts): continue
                if file.stat().st_size > MAX_FILE_BYTES: continue
                try:
                    content = file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                relative = str(file.relative_to(self.project_path)).replace("\\", "/")
                result[relative] = FileSnapshot(content=content, digest=hashlib.sha256(content.encode("utf-8")).hexdigest())
        except OSError:
            pass
        return result
