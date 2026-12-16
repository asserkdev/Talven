"""Verified downloadable output artifacts.

Chat-generated files (documents, source snippets, images, reports, archives)
are stored in Talven's own output store, never silently written into an
arbitrary project directory.  A card is only shown as downloadable after the
file exists, has the recorded size and SHA-256, and has a valid basic container
signature for its type.  Downloads/Save As only copy to a destination the user
explicitly chose.
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / "data" / "outputs"

DOWNLOAD_TAG_RE = re.compile(
    r'<download_file\s+([^>]*)>(.*?)</download_file>',
    re.DOTALL | re.IGNORECASE,
)
_ATTR_RE = re.compile(r'([a-zA-Z_][\w-]*)\s*=\s*["\']([^"\']*)["\']')

MAX_PREVIEW_BYTES = 96_000
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico"}
DOCUMENT_EXTENSIONS = {".md", ".txt", ".rst", ".pdf", ".doc", ".docx", ".odt", ".rtf"}
DATA_EXTENSIONS = {".csv", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".tsv", ".toml", ".ini"}
SOURCE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".htm", ".css", ".scss",
    ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php",
    ".sh", ".ps1", ".bat", ".sql", ".vue", ".svelte", ".kt", ".swift",
}


class OutputError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _kind_for(name: str, mime: str = "") -> Tuple[str, str]:
    """Return (kind, mime) for an output filename."""
    suffix = Path(name).suffix.lower()
    guessed = mime or mimetypes.guess_type(name)[0] or ""
    if not guessed:
        if suffix == ".md":
            guessed = "text/markdown"
        elif suffix == ".svg":
            guessed = "image/svg+xml"
        elif suffix in SOURCE_EXTENSIONS:
            guessed = "text/plain"
    if suffix in IMAGE_EXTENSIONS or guessed.startswith("image/"):
        kind = "image"
    elif suffix in ARCHIVE_EXTENSIONS or "zip" in guessed:
        kind = "archive"
    elif suffix == ".pdf" or guessed == "application/pdf":
        kind = "document"
    elif suffix in DOCUMENT_EXTENSIONS or guessed.startswith("text/"):
        kind = "document" if suffix in DOCUMENT_EXTENSIONS else "source"
        if suffix in SOURCE_EXTENSIONS:
            kind = "source"
    elif suffix in DATA_EXTENSIONS or "json" in guessed or "csv" in guessed:
        kind = "data"
    elif suffix in SOURCE_EXTENSIONS:
        kind = "source"
    else:
        kind = "other"
    return kind, guessed


def safe_output_name(name: str) -> str:
    raw = str(name or "").replace("\\", "/").split("/")[-1].strip()
    raw = re.sub(r"[\x00-\x1f<>:\"|?*]+", "_", raw).strip(" .")
    if not raw:
        raw = "output.txt"
    if len(raw) > 140:
        suffix = Path(raw).suffix[:16]
        stem = Path(raw).stem[: max(1, 140 - len(suffix))]
        raw = stem + suffix
    return raw


def _signature_check(path: Path, suffix: str, mime: str) -> Optional[str]:
    """Return an error string when a known container signature is wrong."""
    try:
        with path.open("rb") as handle:
            head = handle.read(16)
    except OSError as exc:
        return f"Could not read {path.name}: {exc}"
    if suffix == ".pdf" and not head.startswith(b"%PDF"):
        return f"{path.name} is not a valid PDF file."
    if suffix == ".png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
        return f"{path.name} is not a valid PNG image."
    if suffix in {".jpg", ".jpeg"} and not head.startswith(b"\xff\xd8\xff"):
        return f"{path.name} is not a valid JPEG image."
    if suffix == ".gif" and not head.startswith((b"GIF87a", b"GIF89a")):
        return f"{path.name} is not a valid GIF image."
    if suffix == ".zip" and not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return f"{path.name} is not a valid ZIP archive."
    if suffix == ".webp" and not (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return f"{path.name} is not a valid WEBP image."
    return None


class OutputStore:
    """Persistent, verified store for chat-generated downloadable files."""

    def __init__(self, root: Optional[Path | str] = None) -> None:
        if root is None:
            root = os.environ.get("TALVEN_OUTPUT_DIR") or DEFAULT_OUTPUT_ROOT
        self.root = Path(root)

    def _conversation_dir(self, conversation_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(conversation_id or "default"))[:64] or "default"
        return self.root / safe

    def _record_path(self, artifact_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", str(artifact_id or ""))
        if not safe:
            raise OutputError("invalid_id", "An output artifact id is required.")
        matches = list(self.root.glob(f"*/{safe}.output.json"))
        if matches:
            return matches[0]
        return self.root / "unknown" / f"{safe}.output.json"

    def _write_record(self, record: Dict[str, Any]) -> None:
        path = Path(record["record_path"])
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
        temp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)

    # ── save ──────────────────────────────────────────────────────────────
    def save_bytes(
        self,
        name: str,
        data: bytes,
        *,
        mime: str = "",
        conversation_id: str = "",
        source: str = "assistant",
    ) -> Dict[str, Any]:
        if not isinstance(data, (bytes, bytearray)):
            raise OutputError("invalid_data", "Output data must be bytes.")
        if len(data) == 0:
            raise OutputError("empty_output", "The output was empty and is not downloadable.")
        filename = safe_output_name(name)
        kind, guessed_mime = _kind_for(filename, mime)
        artifact_id = f"out_{uuid.uuid4().hex[:16]}"
        directory = self._conversation_dir(conversation_id)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{artifact_id[:12]}_{filename}"
        temp = target.with_suffix(target.suffix + ".part")
        digest = hashlib.sha256()
        written = 0
        try:
            with temp.open("wb") as handle:
                # Stream in bounded chunks; large outputs never need duplicate memory.
                view = memoryview(bytes(data))
                for offset in range(0, len(view), 1024 * 1024):
                    chunk = view[offset: offset + 1024 * 1024]
                    handle.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise OutputError("write_failed", f"Could not save output {filename}: {exc}") from exc
        if written != len(data) or not target.is_file():
            target.unlink(missing_ok=True)
            raise OutputError("incomplete_write", f"{filename} was not written completely.")
        signature_error = _signature_check(target, Path(filename).suffix.lower(), guessed_mime)
        if signature_error:
            target.unlink(missing_ok=True)
            raise OutputError("invalid_type", signature_error)
        if Path(filename).suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(target) as archive:
                    if archive.testzip() is not None:
                        raise zipfile.BadZipFile("corrupt entry")
            except (zipfile.BadZipFile, OSError):
                target.unlink(missing_ok=True)
                raise OutputError("invalid_type", f"{filename} is not a complete ZIP archive.")
        record = {
            "id": artifact_id,
            "name": filename,
            "filename": filename,
            "path": str(target),
            "record_path": str(directory / f"{artifact_id}.output.json"),
            "size": written,
            "sha256": digest.hexdigest(),
            "mime": guessed_mime or "application/octet-stream",
            "kind": kind,
            "conversation_id": str(conversation_id or ""),
            "source": str(source or "assistant"),
            "created_at": time.time(),
            "verified": True,
            "complete": True,
            "download_ready": True,
            "previewable": kind in {"document", "source", "data"} or guessed_mime.startswith("text/") or filename.lower().endswith(".svg"),
        }
        try:
            self._write_record(record)
        except OSError:
            # The output itself is intact; verification can still use the file.
            pass
        return {key: value for key, value in record.items() if key != "record_path"}

    def save_text(
        self,
        name: str,
        content: str,
        *,
        mime: str = "",
        conversation_id: str = "",
        source: str = "assistant",
    ) -> Dict[str, Any]:
        if not isinstance(content, str):
            content = str(content)
        return self.save_bytes(
            name, content.encode("utf-8"), mime=mime,
            conversation_id=conversation_id, source=source,
        )

    # ── verify / read / preview ──────────────────────────────────────────
    def _load_record(self, artifact_id: str) -> Optional[Dict[str, Any]]:
        try:
            path = self._record_path(artifact_id)
        except OutputError:
            return None
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def verify(self, artifact: Any) -> Dict[str, Any]:
        """Verify an artifact id, path, or record.  Reports never fake success."""
        record: Optional[Dict[str, Any]] = None
        path: Optional[Path] = None
        if isinstance(artifact, str):
            record = self._load_record(artifact)
            if record is None:
                candidate = Path(artifact)
                if candidate.is_file():
                    path = candidate
                else:
                    return {"ok": False, "issue": "missing", "error": "Output artifact was not found.",
                            "download_ready": False}
        elif isinstance(artifact, dict):
            if artifact.get("id"):
                record = self._load_record(str(artifact["id"]))
            if record is None:
                record = artifact
        else:
            return {"ok": False, "issue": "invalid", "error": "Invalid output artifact.",
                    "download_ready": False}
        if path is None:
            raw = str((record or {}).get("path") or "")
            if not raw:
                return {"ok": False, "issue": "missing_path", "error": "Output has no stored path.",
                        "download_ready": False}
            path = Path(raw)
        if not path.is_file():
            return {"ok": False, "issue": "missing", "path": str(path),
                    "error": f"The output file is missing: {path.name}.",
                    "download_ready": False}
        try:
            size = path.stat().st_size
        except OSError as exc:
            return {"ok": False, "issue": "unreadable", "error": str(exc), "download_ready": False}
        if size <= 0:
            return {"ok": False, "issue": "empty", "error": f"{path.name} is empty or incomplete.",
                    "download_ready": False}
        expected_size = (record or {}).get("size")
        if expected_size is not None and int(expected_size) != size:
            return {"ok": False, "issue": "size_mismatch",
                    "error": f"{path.name} has {size} bytes; expected {expected_size}.",
                    "download_ready": False}
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError as exc:
            return {"ok": False, "issue": "unreadable", "error": str(exc), "download_ready": False}
        actual = digest.hexdigest()
        expected_hash = str((record or {}).get("sha256") or "")
        if expected_hash and actual.lower() != expected_hash.lower():
            return {"ok": False, "issue": "checksum_mismatch",
                    "error": f"{path.name} failed SHA-256 verification.",
                    "download_ready": False}
        suffix = path.suffix.lower()
        mime = str((record or {}).get("mime") or "") or (mimetypes.guess_type(path.name)[0] or "")
        signature_error = _signature_check(path, suffix, mime)
        if signature_error:
            return {"ok": False, "issue": "invalid_type", "error": signature_error,
                    "download_ready": False}
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(path) as archive:
                    if archive.testzip() is not None:
                        return {"ok": False, "issue": "corrupt_archive",
                                "error": f"{path.name} contains a corrupt entry.",
                                "download_ready": False}
            except zipfile.BadZipFile:
                return {"ok": False, "issue": "corrupt_archive",
                        "error": f"{path.name} is not a complete ZIP archive.",
                        "download_ready": False}
        kind, guessed = _kind_for(path.name, mime)
        previewable = kind in {"document", "source", "data"} or guessed.startswith("text/") or suffix == ".svg"
        return {
            "ok": True,
            "id": (record or {}).get("id") or "",
            "name": (record or {}).get("name") or path.name,
            "filename": path.name,
            "path": str(path),
            "size": size,
            "sha256": actual,
            "mime": guessed or "application/octet-stream",
            "kind": kind,
            "verified": True,
            "complete": True,
            "download_ready": True,
            "previewable": previewable,
        }

    def refresh(self, artifact_id: str) -> Dict[str, Any]:
        record = self._load_record(artifact_id)
        if record is None:
            return {"ok": False, "issue": "missing", "download_ready": False,
                    "error": "Output artifact was not found."}
        check = self.verify(record)
        if not check.get("ok"):
            return check
        merged = {key: value for key, value in record.items() if key != "record_path"}
        merged.update(check)
        return merged

    def read_text(self, artifact_id: str, max_bytes: int = 8_000_000) -> str:
        check = self.refresh(artifact_id)
        if not check.get("ok"):
            raise OutputError(str(check.get("issue") or "invalid"), str(check.get("error") or "Invalid output."))
        path = Path(check["path"])
        if not check.get("previewable"):
            raise OutputError("binary", f"{path.name} is not a text output.")
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise OutputError("too_large", f"{path.name} is too large to copy as text.")
        return data.decode("utf-8", errors="strict")

    def preview(self, artifact_id: str, limit: int = MAX_PREVIEW_BYTES) -> Dict[str, Any]:
        check = self.refresh(artifact_id)
        if not check.get("ok"):
            return {"ok": False, "error": check.get("error", "Output cannot be previewed."),
                    "download_ready": False}
        if not check.get("previewable"):
            return {"ok": True, "binary": True, "text": "", "truncated": False,
                    "note": f"{check['name']} is a {check['kind']} file; open it with its default app.",
                    "artifact": check}
        path = Path(check["path"])
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
        truncated = len(data) > limit
        text = data[:limit].decode("utf-8", errors="replace")
        return {"ok": True, "binary": False, "text": text, "truncated": truncated,
                "note": "Preview truncated." if truncated else "", "artifact": check}

    # ── explicit user-chosen destinations ────────────────────────────────
    def save_as(self, artifact_id: str, destination: Path | str) -> Dict[str, Any]:
        check = self.refresh(artifact_id)
        if not check.get("ok"):
            return {"ok": False, "error": check.get("error", "Output is not verification-ready."),
                    "download_ready": False}
        target = Path(destination)
        if not str(destination or "").strip():
            return {"ok": False, "error": "Choose a destination file name."}
        if target.exists() and target.is_dir():
            return {"ok": False, "error": "The destination is a folder, not a file."}
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + f".{os.getpid()}.part")
            digest = hashlib.sha256()
            with Path(check["path"]).open("rb") as source, temp.open("wb") as sink:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    sink.write(block)
                    digest.update(block)
                sink.flush()
                os.fsync(sink.fileno())
            os.replace(temp, target)
        except OSError as exc:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "error": f"Could not save {check['name']}: {exc}"}
        if not target.is_file() or target.stat().st_size != check["size"] or digest.hexdigest() != check["sha256"]:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            return {"ok": False, "error": "The saved copy failed verification and was removed."}
        return {"ok": True, "path": str(target), "size": check["size"],
                "sha256": check["sha256"], "name": check["name"]}

    def export_zip(self, artifact_ids: Iterable[str], destination: Path | str) -> Dict[str, Any]:
        ids = [str(item) for item in artifact_ids]
        if not ids:
            return {"ok": False, "error": "No outputs selected for export."}
        verified = []
        for artifact_id in ids:
            check = self.refresh(artifact_id)
            if not check.get("ok"):
                return {"ok": False, "error": check.get("error", "An output failed verification.")}
            verified.append(check)
        target = Path(destination)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(target.name + f".{os.getpid()}.part")
            used_names: Dict[str, int] = {}
            with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for check in verified:
                    name = check["name"]
                    if name in used_names:
                        used_names[name] += 1
                        stem, suffix = Path(name).stem, Path(name).suffix
                        name = f"{stem}-{used_names[name]}{suffix}"
                    else:
                        used_names[name] = 1
                    archive.write(check["path"], arcname=name)
            os.replace(temp, target)
        except (OSError, zipfile.BadZipFile) as exc:
            try:
                temp.unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "error": f"Could not create ZIP export: {exc}"}
        return {"ok": True, "path": str(target), "count": len(verified),
                "size": target.stat().st_size}

    def list(self, conversation_id: str = "") -> List[Dict[str, Any]]:
        if not self.root.is_dir():
            return []
        records: List[Dict[str, Any]] = []
        pattern = "*/*.output.json"
        for record_file in self.root.glob(pattern):
            try:
                record = json.loads(record_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            if conversation_id and str(record.get("conversation_id") or "") != str(conversation_id):
                continue
            check = self.verify(record)
            item = {key: value for key, value in record.items() if key != "record_path"}
            item.update({
                "verified": bool(check.get("ok")),
                "complete": bool(check.get("ok")),
                "download_ready": bool(check.get("ok")),
                "issue": check.get("issue", ""),
                "error": check.get("error", "") if not check.get("ok") else "",
            })
            records.append(item)
        records.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
        return records


def _parse_attrs(raw: str) -> Dict[str, str]:
    return {key.lower(): value for key, value in _ATTR_RE.findall(raw or "")}


def extract_download_tags(text: str) -> List[Dict[str, str]]:
    """Return explicit chat-output tags: <download_file name="...">content</download_file>."""
    items: List[Dict[str, str]] = []
    for match in DOWNLOAD_TAG_RE.finditer(str(text or "")):
        attrs = _parse_attrs(match.group(1))
        name = (attrs.get("name") or attrs.get("filename") or attrs.get("file") or "").strip()
        if not name:
            continue
        items.append({
            "name": name,
            "mime": (attrs.get("mime") or attrs.get("type") or "").strip(),
            "content": match.group(2),
        })
    return items


def strip_download_tags(text: str) -> str:
    cleaned = DOWNLOAD_TAG_RE.sub("", str(text or ""))
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def save_download_tags(
    text: str,
    *,
    conversation_id: str = "",
    store: Optional[OutputStore] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    store = store or OutputStore()
    artifacts: List[Dict[str, Any]] = []
    errors: List[str] = []
    for tag in extract_download_tags(text):
        try:
            content = tag["content"]
            if content.startswith("\n") and content.endswith("\n") and content.count("\n") >= 2:
                content = content.strip("\n") + "\n"
            artifacts.append(store.save_text(
                tag["name"], content, mime=tag["mime"],
                conversation_id=conversation_id, source="assistant",
            ))
        except OutputError as exc:
            errors.append(f"{tag.get('name', 'output')}: {exc.message}")
    return artifacts, errors
