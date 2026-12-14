"""Persistent memory for Talven.

The on-disk format is deliberately simple and inspectable: a JSON list of
objects with ``text``, ``kind``, ``created`` and ``ts``.  That is the format the
desktop app, the audit checks, and existing installations already use, so the
store migrates nothing and loses nothing.

Around that format this module adds the behaviour the old inline helpers
lacked:

* **deduplication** — remembering the same fact twice updates one entry;
* **explicit refusals** — "do not remember this" is honoured;
* **secret rejection** — API keys, tokens, passwords and private keys are
  never written to a memory file;
* **a narrower speculation guard** — only a claim that is itself hedged
  ("i think ...", "not sure ...") is refused; a factual sentence that merely
  mentions a possibility is not silently dropped;
* **provenance** — scope/category/source/confidence survive round trips while
  staying backward compatible with old entries.

Retrieval is case-insensitive substring matching, newest first, which is fast
and predictable.  Callers that need ranked search can use the embeddings index.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_MEMORY_FILE = Path(__file__).resolve().parents[2] / "data" / "talven_memory.json"

KINDS = (
    "fact", "Preferences", "Workflows", "Users", "Projects", "Tools",
    "Learned Behaviors", "Knowledge",
)

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token|bearer)\b\s*[:=]\s*\S{6,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

_REFUSAL = re.compile(r"(?i)\b(do not|don't|never)\s+(remember|save|store|memorize)\b")
# Only a hedged *claim* is refused, and only for a plain "fact".  The old
# implementation rejected any sentence containing "might", which threw away
# confirmed facts like "the API might rate-limit at 10 rps" (a user-confirmed
# operational note).
_HEDGED_START = re.compile(
    r"(?i)^(i think|i guess|i believe|probably|maybe|possibly|not sure|unconfirmed)\b"
)


def contains_secret(text: str) -> bool:
    return any(pattern.search(str(text or "")) for pattern in _SECRET_PATTERNS)


def _normalise(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def load_memories(path: Path | str = DEFAULT_MEMORY_FILE) -> List[Dict[str, Any]]:
    """Read a memory file, tolerating the legacy ``{"entries": [...]}`` shape."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("entries", [])
    if not isinstance(raw, list):
        return []
    entries: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or item.get("content") or "").strip()
        if not text:
            continue
        entries.append({
            "text": text,
            "kind": str(item.get("kind") or item.get("category") or "fact")[:40],
            "created": str(item.get("created") or _now()),
            "ts": str(item.get("ts") or ""),
            "id": str(item.get("id") or ""),
            "pinned": bool(item.get("pinned", False)),
            "scope": str(item.get("scope") or ""),
            "source_conversation": str(item.get("source_conversation") or ""),
            "confidence": item.get("confidence", 0.7),
        })
    return entries


def save_memories(entries: List[Dict[str, Any]], path: Path | str = DEFAULT_MEMORY_FILE) -> bool:
    """Atomically write the memory list.  Returns False instead of raising."""
    target = Path(path)
    payload = json.dumps(entries[:5000], indent=2, ensure_ascii=False)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        try:
            os.replace(tmp, target)
            return True
        except OSError:
            # OneDrive/antivirus transient lock: retry briefly, then write
            # directly rather than silently losing the entry.
            for _ in range(4):
                time.sleep(0.05)
                try:
                    os.replace(tmp, target)
                    return True
                except OSError:
                    continue
            target.write_text(payload, encoding="utf-8")
            tmp.unlink(missing_ok=True)
            return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def add_memory(
    path: Path | str,
    text: str,
    *,
    kind: str = "fact",
    scope: str = "",
    source_conversation: str = "",
    confidence: float = 0.7,
) -> Dict[str, Any]:
    clean = " ".join(str(text or "").split()).strip()
    if not clean:
        return {"success": False, "error": "No text provided"}
    if _REFUSAL.search(clean):
        return {"success": False, "respects_user_request": True,
                "error": "The user asked Talven not to remember this."}
    if contains_secret(clean):
        return {"success": False,
                "error": "Memory refused: the text looks like a secret, key, or password."}
    if kind == "fact" and _HEDGED_START.search(clean):
        return {"success": False,
                "error": "Memory refused: the claim is explicitly uncertain. Confirm it first."}

    entries = load_memories(path)
    normalised = _normalise(clean)
    for item in entries:
        if _normalise(item["text"]) == normalised:
            item["ts"] = _now()
            item["kind"] = str(kind or item["kind"])
            save_memories(entries, path)
            return {"success": True, "message": f"Already remembered: {clean}",
                    "deduplicated": True}

    entry = {
        "text": clean,
        "kind": str(kind or "fact")[:40],
        "created": _now(),
        "ts": _now(),
        "id": f"m{int(time.time() * 1000)}-{len(entries)}",
        "pinned": False,
        "scope": str(scope or ""),
        "source_conversation": str(source_conversation or ""),
        "confidence": max(0.05, min(float(confidence), 1.0)),
    }
    entries.insert(0, entry)
    if not save_memories(entries, path):
        return {"success": False, "error": "Could not write the memory file."}
    return {"success": True, "message": f"Remembered: {clean}", "entry": entry}


def recall_memories(
    path: Path | str,
    query: str = "",
    *,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    entries = load_memories(path)
    needle = str(query or "").strip().casefold()
    limit = max(1, int(limit or 10))
    if needle:
        matches = [item for item in entries if needle in item["text"].casefold()]
    else:
        matches = list(entries)
    matches.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    matches.sort(key=lambda item: bool(item.get("pinned", False)), reverse=True)
    return matches[:limit]


def forget_memories(
    path: Path | str,
    *,
    query: str = "",
    all_items: bool = False,
) -> Dict[str, Any]:
    entries = load_memories(path)
    needle = str(query or "").strip().casefold()
    if not needle and not all_items:
        return {"success": False,
                "error": "Provide memory text/query, or all=true to clear memory."}
    if all_items:
        remaining: List[Dict[str, Any]] = []
    else:
        remaining = [item for item in entries if needle not in item["text"].casefold()]
    removed = len(entries) - len(remaining)
    if not save_memories(remaining, path):
        return {"success": False, "error": "Could not update the memory file."}
    return {"success": True, "removed": removed,
            "message": f"Removed {removed} memory entr{'y' if removed == 1 else 'ies'}."}


def format_for_prompt(path: Path | str, limit: int = 12) -> str:
    entries = load_memories(path)
    if not entries:
        return ""
    lines = []
    for item in entries[: max(1, int(limit))]:
        marker = "[pinned] " if item.get("pinned") else ""
        lines.append(f"- {marker}({item.get('kind', 'fact')}) {item['text']}")
    return "\n".join(lines)


def memory_count(path: Path | str = DEFAULT_MEMORY_FILE) -> int:
    return len(load_memories(path))
