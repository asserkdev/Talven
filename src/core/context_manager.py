from pathlib import Path
from typing import Dict, List


class ContextManager:
    """Collect project files for indexing and LLM context."""

    DEFAULT_IGNORED_DIRS = {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "dist",
        "build",
    }

    DEFAULT_EXTENSIONS = {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".html",
        ".css",
        ".json",
        ".yaml",
        ".yml",
        ".md",
    }

    def __init__(
        self,
        project_path: str,
        max_files: int = 10000,
        max_file_chars: int = 12000,
    ):
        self.project_path = Path(project_path).resolve()
        self.max_files = max_files
        self.max_file_chars = max_file_chars

    def collect(self) -> List[Dict[str, str]]:
        """Collect project files for indexing."""

        if not self.project_path.exists():
            raise FileNotFoundError(
                f"Project does not exist: {self.project_path}"
            )

        files = []

        for path in self.project_path.rglob("*"):
            if len(files) >= self.max_files:
                break

            if not path.is_file():
                continue

            if any(
                ignored in path.parts
                for ignored in self.DEFAULT_IGNORED_DIRS
            ):
                continue

            if path.suffix.lower() not in self.DEFAULT_EXTENSIONS:
                continue

            try:
                content = path.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
            except OSError:
                continue

            files.append(
                {
                    "path": str(path.relative_to(self.project_path)),
                    "content": content[: self.max_file_chars],
                }
            )

        return files

    def build_context(self) -> Dict[str, object]:
        files = self.collect()

        return {
            "project_path": str(self.project_path),
            "files": files,
            "file_count": len(files),
        }