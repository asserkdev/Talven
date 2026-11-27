from pathlib import Path
from typing import Iterable

from .file_processor import process_file, EXTENSIONS


DEFAULT_IGNORED = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".idea",
    ".vscode",
    "dist",
    "build",
    "runtime",
    "models",
}

# Only index files with known text/source extensions.
INDEXED_EXTENSIONS = set(EXTENSIONS.keys()) | {
    ".txt",
    ".ini",
    ".cfg",
    ".toml",
    ".lock",
    ".env",
    ".sh",
    ".bat",
    ".ps1",
    ".sql",
    ".xml",
    ".svg",
}


class FileIndexer:
    def __init__(self, database, ignored=None):
        self.database = database
        self.ignored = set(ignored or DEFAULT_IGNORED)

    def iter_files(self, project_path: str) -> Iterable[Path]:
        root = Path(project_path)

        for path in root.rglob("*"):
            if not path.is_file():
                continue

            # Skip ignored directories — relative parts only, so a project
            # living under a folder like C:\build is not skipped wholesale.
            try:
                rel_parts = path.relative_to(root).parts[:-1]
            except ValueError:
                continue
            if any(part in self.ignored for part in rel_parts):
                continue

            # Skip binary and unknown extensions.
            if path.suffix.lower() not in INDEXED_EXTENSIONS:
                continue

            yield path

    def index_project(self, project_id: int, project_path: str) -> int:
        count = 0

        for path in self.iter_files(project_path):
            try:
                data = process_file(path)

                relative = str(
                    path.relative_to(Path(project_path))
                )

                self.database.upsert_file(
                    project_id=project_id,
                    path=relative,
                    content=data["content"],
                    language=data["language"],
                    content_hash=data["content_hash"],
                    last_modified=data["last_modified"],
                )

                count += 1

            except (OSError, UnicodeError):
                continue

        return count
