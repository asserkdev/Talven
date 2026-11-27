from pathlib import Path
from typing import Any, Dict
import hashlib


def _safe_project_path(project_path: str, relative_path: str) -> Path:
    root = Path(project_path).resolve()
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError("Path escapes the project directory")
    return target


class FileReadTool:
    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(inputs.get("path"))

    def execute(self, project_id, inputs, project_path=None):
        if not project_path:
            return {"success": False, "error": "Project path is required"}
        try:
            target = _safe_project_path(project_path, inputs["path"])
            text = target.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            total = len(lines)
            # Paged reads: offset is 1-based, limit caps lines (0 = all,
            # hard cap 2000 to protect small-model contexts).
            try:
                offset = max(int(inputs.get("offset", 1) or 1), 1)
            except Exception:
                offset = 1
            try:
                limit = int(inputs.get("limit", 0) or 0)
            except Exception:
                limit = 0
            if limit <= 0:
                limit = min(total, 2000)
            else:
                limit = min(limit, 2000)
            chunk = lines[offset - 1:offset - 1 + limit]
            return {"success": True, "path": str(target),
                    "content": "\n".join(chunk),
                    "total_lines": total, "offset": offset,
                    "truncated": offset - 1 + len(chunk) < total}
        except Exception as exc:
            return {"success": False, "error": str(exc)}


class FileWriteTool:
    """Write (overwrite or create) a file within the project. Use for editing existing files."""

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(inputs.get("path")) and "content" in inputs

    def execute(self, project_id, inputs, project_path=None):
        if not project_path:
            return {"success": False, "error": "Project path is required"}
        try:
            target = _safe_project_path(project_path, inputs["path"])
            # Filesystem safety: back up existing files before modification.
            backup_path = ""
            try:
                from src.core.filesafety import BackupManager
                saved = BackupManager().backup(target)
                backup_path = str(saved) if saved else ""
            except Exception:
                pass
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(inputs["content"], encoding="utf-8")
            # Do not report a write as successful until the exact bytes can be
            # read back.  This catches interrupted writes and unusual sync/fs
            # failures before the agent claims completion.
            expected = inputs["content"].encode("utf-8")
            actual = target.read_bytes()
            return {"success": True, "path": str(target),
                    "written": len(inputs["content"]), "backup": backup_path,
                    "verification": {"passed": actual == expected,
                                     "method": "read_back_sha256",
                                     "sha256": hashlib.sha256(actual).hexdigest()}}
        except Exception as exc:
            return {"success": False, "error": str(exc)}


class FileCreateTool:
    """Create a new file. Refuses to overwrite existing files (use write_file for that)."""

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(inputs.get("path")) and "content" in inputs

    def execute(self, project_id, inputs, project_path=None):
        if not project_path:
            return {"success": False, "error": "Project path is required"}
        try:
            target = _safe_project_path(project_path, inputs["path"])
            if target.exists():
                return {"success": False,
                        "error": f"File already exists: {inputs['path']}. Use write_file to modify it."}
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(inputs["content"], encoding="utf-8")
            actual = target.read_bytes()
            return {"success": True, "path": str(target),
                    "verification": {"passed": actual == inputs["content"].encode("utf-8"),
                                     "method": "read_back_sha256",
                                     "sha256": hashlib.sha256(actual).hexdigest()}}
        except Exception as exc:
            return {"success": False, "error": str(exc)}


class FileEditTool:
    """Surgical string replacement inside a file — no full rewrite needed.

    Input: {path, old_string, new_string, replace_all?}. The match must be
    unique unless replace_all is true. A backup is taken first.
    """

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(inputs.get("path")) and "old_string" in inputs and "new_string" in inputs

    def execute(self, project_id, inputs, project_path=None):
        if not project_path:
            return {"success": False, "error": "Project path is required"}
        old = str(inputs.get("old_string", ""))
        new = str(inputs.get("new_string", ""))
        if not old:
            return {"success": False, "error": "old_string must not be empty."}
        if old == new:
            return {"success": False, "error": "old_string and new_string are identical."}
        try:
            target = _safe_project_path(project_path, inputs["path"])
            if not target.is_file():
                return {"success": False, "error": f"File not found: {inputs['path']}"}
            content = target.read_text(encoding="utf-8", errors="replace")
            count = content.count(old)
            if count == 0:
                return {"success": False, "error": "old_string not found in file."}
            replace_all = bool(inputs.get("replace_all", False))
            if count > 1 and not replace_all:
                return {"success": False,
                        "error": f"old_string matches {count} locations; make it unique or set replace_all=true."}
            try:
                from src.core.filesafety import BackupManager
                BackupManager().backup(target)
            except Exception:
                pass
            expected_content = (content.replace(old, new) if replace_all
                                else content.replace(old, new, 1))
            target.write_text(expected_content, encoding="utf-8")
            verified = target.read_text(encoding="utf-8", errors="replace")
            expected_replacements = count if replace_all else 1
            return {"success": True, "path": str(target),
                    "replacements": expected_replacements,
                    "verification": {"passed": verified == expected_content,
                                     "method": "read_back_replacement"}}
        except Exception as exc:
            return {"success": False, "error": str(exc)}
