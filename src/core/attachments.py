"""Read-only task context for files, folders, and images selected by the user."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable


class AttachmentContext:
    """Describe selected items without copying, moving, or modifying them."""

    TEXT_EXTENSIONS = {
        ".py", ".pyw", ".js", ".jsx", ".ts", ".tsx", ".json", ".yaml",
        ".yml", ".toml", ".ini", ".cfg", ".md", ".txt", ".csv", ".html",
        ".css", ".scss", ".sql", ".xml", ".java", ".c", ".h", ".cpp",
        ".cs", ".go", ".rs", ".php", ".rb", ".sh", ".ps1", ".bat",
    }
    IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".ico"}
    IGNORED_FOLDERS = {".git", ".forgeai", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}

    @staticmethod
    def _size(path: Path) -> str:
        try:
            size = float(path.stat().st_size)
        except OSError:
            return "unknown size"
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
            size /= 1024
        return "unknown size"

    def _file_context(self, path: Path, budget: int) -> tuple[str, int]:
        header = f"- File: {path.name}\n  Path: {path}\n  Type: {path.suffix.lower() or 'unknown'}; {self._size(path)}"
        suffix = path.suffix.lower()
        if suffix in self.IMAGE_EXTENSIONS:
            try:
                from PIL import Image
                with Image.open(path) as image:
                    header += f"\n  Image: {image.width} × {image.height}; {image.format or suffix[1:].upper()}"
            except Exception:
                header += "\n  Image: metadata could not be read."
            return header, budget
        if suffix not in self.TEXT_EXTENSIONS or budget <= 0:
            return header, budget
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return f"{header}\n  Text could not be read: {exc}", budget
        excerpt = text[: min(4_000, budget)]
        header += f"\n  Read-only excerpt:\n```\n{excerpt}\n```"
        if len(text) > len(excerpt):
            header += "\n  [Excerpt truncated; use project tools to inspect more if needed.]"
        return header, max(0, budget - len(excerpt))

    def describe(self, paths: Iterable[str], max_chars: int = 12_000) -> str:
        """Return a bounded, local-only description suitable for an AI prompt."""
        rows = ["USER-SELECTED ATTACHMENTS (read-only context; never delete, move, upload, or overwrite these unless the user explicitly asks):"]
        remaining = max_chars
        for raw in dict.fromkeys(str(p) for p in paths if p):
            path = Path(raw).expanduser()
            try:
                path = path.resolve()
            except OSError:
                pass
            if not path.exists():
                rows.append(f"- Missing attachment: {path}")
                continue
            if path.is_file():
                line, remaining = self._file_context(path, remaining)
                rows.append(line)
                continue
            if path.is_dir():
                rows.append(f"- Folder: {path}")
                listed = 0
                try:
                    for base, dirs, names in __import__("os").walk(path):
                        dirs[:] = [name for name in dirs if name not in self.IGNORED_FOLDERS]
                        for name in names:
                            item = Path(base) / name
                            rows.append(f"  - {item.relative_to(path)}")
                            listed += 1
                            if listed >= 300:
                                rows.append("  - [Folder manifest capped at 300 files.]")
                                break
                        if listed >= 300:
                            break
                except OSError as exc:
                    rows.append(f"  - Could not list folder: {exc}")
        return "\n".join(rows)[:max_chars]
