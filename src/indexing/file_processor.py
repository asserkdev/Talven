import hashlib
from pathlib import Path


EXTENSIONS = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".md": "markdown",
}


def detect_language(path: Path) -> str:
    return EXTENSIONS.get(path.suffix.lower(), "text")


MAX_INDEX_BYTES = 256_000


def process_file(path: Path):
    size = path.stat().st_size
    with path.open(encoding="utf-8", errors="replace") as handle:
        # Cap indexed content: a single giant generated file must not
        # blow up memory or the index database.
        content = handle.read(MAX_INDEX_BYTES + 1)
    truncated = len(content) > MAX_INDEX_BYTES
    if truncated:
        content = content[:MAX_INDEX_BYTES]
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    modified = path.stat().st_mtime

    return {
        "path": str(path),
        "content": content,
        "language": detect_language(path),
        "content_hash": digest,
        "last_modified": str(modified),
        "truncated": truncated,
        "size_bytes": size,
    }
