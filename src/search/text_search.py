from pathlib import Path
from typing import List, Dict

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache",
    ".venv", "venv", "env", "node_modules", "runtime", "models",
    "dist", "build", ".forgeai",
}
SKIP_SUFFIXES = {
    ".exe", ".dll", ".so", ".dylib", ".bin", ".png", ".jpg", ".jpeg",
    ".gif", ".ico", ".pdf", ".zip", ".gz", ".pyc", ".pyo",
}
MAX_FILE_BYTES = 500_000


def _excluded(path: Path, root: Path) -> bool:
    try:
        return any(part in EXCLUDED_DIRS for part in path.relative_to(root).parts[:-1])
    except ValueError:
        return True


def text_search(
    project_path: str,
    query: str,
    max_results: int = 20,
) -> List[Dict]:
    root = Path(project_path)
    results = []

    if not query:
        return results

    for path in root.rglob("*"):
        if len(results) >= max_results:
            break

        if not path.is_file():
            continue
        if _excluded(path, root):
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
        except OSError:
            continue

        try:
            text = path.read_text(
                encoding="utf-8",
                errors="ignore",
            )
        except OSError:
            continue

        if query.lower() in text.lower():
            results.append({
                "path": str(path.relative_to(root)),
                "match": query,
            })

    return results
