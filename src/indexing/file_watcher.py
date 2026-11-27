"""
ForgeAI File Watcher

Background thread that polls the project directory for file changes.
When a file is modified, added, or deleted, calls on_change(filepath).
The agent uses this to auto-invalidate the search index.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Set

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".venv", "venv", "env",
    "node_modules", "runtime", "models", ".forgeai",
}

# Hidden directories with no business containing watched source.
_DOT_EXCLUDED = frozenset({
    ".git", ".hg", ".svn", ".venv", ".tox", ".mypy_cache",
    ".ruff_cache", ".pytest_cache", ".idea", ".vscode",
})

SOURCE_EXTENSIONS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs",
    ".c", ".cpp", ".h", ".cs", ".html", ".css", ".json", ".yaml",
    ".yml", ".md", ".txt", ".toml", ".ini", ".cfg",
}


class FileWatcher:
    """
    Polls a project directory for file changes every poll_interval seconds.
    Calls on_change(filepath) when a source file is modified or added.
    """

    def __init__(
        self,
        project_path: str,
        on_change: Callable[[str], None],
        poll_interval: float = 3.0,
    ):
        self.project_path = Path(project_path).resolve()
        self.on_change = on_change
        self.poll_interval = poll_interval

        self._mtimes: Dict[str, float] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._mtimes = self._snapshot()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop_event.wait(timeout=self.poll_interval):
            try:
                self._poll()
            except Exception:
                pass

    def _poll(self) -> None:
        current = self._snapshot()
        changed: Set[str] = set()

        for path, mtime in current.items():
            if path not in self._mtimes or self._mtimes[path] != mtime:
                changed.add(path)

        self._mtimes = current

        for path in changed:
            try:
                self.on_change(path)
            except Exception:
                pass

    def _snapshot(self) -> Dict[str, float]:
        result: Dict[str, float] = {}
        try:
            for root, dirs, files in os.walk(str(self.project_path)):
                # Prune excluded directories in-place. Only well-known
                # tooling/caches dot-dirs are skipped — a blanket
                # startswith(".") would miss legitimate source trees.
                dirs[:] = [
                    d for d in dirs
                    if d not in EXCLUDED_DIRS and not (
                        d.startswith(".") and d.lower() in _DOT_EXCLUDED)
                ]
                for fname in files:
                    fpath = Path(root) / fname
                    if fpath.suffix.lower() in SOURCE_EXTENSIONS:
                        try:
                            result[str(fpath)] = fpath.stat().st_mtime
                        except OSError:
                            pass
        except Exception:
            pass
        return result
