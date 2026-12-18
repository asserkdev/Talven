"""Resumable model downloads for Talven's model library.

The catalogue module only reads metadata.  This module performs the part that
touches disk and the network:

* a disk preflight before a byte is requested;
* one file at a time into ``models/<publisher>/<repo>/`` with a ``.part`` file,
  so an interrupted download resumes instead of restarting;
* optional SHA-256 verification when the registry publishes a digest;
* a cancellable progress callback and an honest result for every outcome
  (already present, verified, checksum mismatch, cancelled, disk full,
  network failure).

Model weights are large and are never written into the project tree, the git
repository, or a cache that the app uploads.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import requests

from src.core.model_catalog import CatalogError, ModelCatalog
from src.core.model_storage import resolve_models_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODELS_DIR = PROJECT_ROOT / "models"


def _storage_base(base: Optional[Path | str]) -> Path:
    """Resolve an explicit base or the managed Model storage location."""
    return Path(base) if base is not None else resolve_models_dir()
USER_AGENT = "Talven/2.1 (+local desktop model manager)"
CHUNK = 1024 * 256


class DownloadError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass
class DownloadFile:
    path: str
    size: Optional[int] = None
    sha256: Optional[str] = None
    url: str = ""
    local_path: Optional[str] = None
    status: str = "pending"  # pending | downloading | present | verified | failed
    error: str = ""
    downloaded: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "size": self.size,
            "sha256": self.sha256,
            "url": self.url,
            "local_path": self.local_path,
            "status": self.status,
            "error": self.error,
            "downloaded": self.downloaded,
        }


@dataclass
class DownloadPlan:
    model_id: str
    target_dir: str
    files: List[DownloadFile] = field(default_factory=list)
    total_bytes: int = 0
    required_bytes: int = 0
    free_bytes: Optional[int] = None
    fits: bool = True
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id,
            "target_dir": self.target_dir,
            "files": [item.to_dict() for item in self.files],
            "total_bytes": self.total_bytes,
            "required_bytes": self.required_bytes,
            "free_bytes": self.free_bytes,
            "fits": self.fits,
            "note": self.note,
        }


def _safe_segment(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip("-") or "model"


def model_directory(model_id: str, base: Optional[Path | str] = None) -> Path:
    base = _storage_base(base)
    parts = [part for part in str(model_id or "").split("/") if part and part not in {".", ".."}]
    if not parts:
        parts = ["unknown-model"]
    return Path(base).joinpath(*(_safe_segment(part) for part in parts))


def download_url(model_id: str, file_path: str) -> str:
    return f"https://huggingface.co/{model_id}/resolve/main/{file_path}"


def build_plan(
    model_id: str,
    files: Iterable[Dict[str, Any]],
    *,
    base: Optional[Path | str] = None,
    extra_headroom: float = 1.15,
) -> DownloadPlan:
    """Turn catalogue file metadata into a concrete, checked download plan."""
    base = _storage_base(base)
    destination = model_directory(model_id, base)
    plan = DownloadPlan(model_id=model_id, target_dir=str(destination))
    for item in files:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        if not path.lower().endswith(".gguf"):
            continue
        size = item.get("size")
        try:
            size_value = int(size) if size is not None else None
        except (TypeError, ValueError):
            size_value = None
        digest = item.get("sha256") or (item.get("lfs") or {}).get("sha256")
        supplied_url = str(item.get("url") or "").strip()
        # Provider adapters may supply an explicit verified URL.  Otherwise use
        # the Hugging Face repository resolver.
        source_url = supplied_url or download_url(model_id, path)
        plan.files.append(DownloadFile(
            path=path,
            size=size_value,
            sha256=str(digest) if digest else None,
            url=source_url,
            local_path=str((destination / path).resolve()),
        ))
        if size_value:
            plan.total_bytes += size_value
    plan.required_bytes = int(plan.total_bytes * extra_headroom)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        usage = shutil.disk_usage(destination.parent)
        plan.free_bytes = int(usage.free)
        if plan.total_bytes and usage.free < plan.required_bytes:
            plan.fits = False
            plan.note = (
                f"Not enough disk space: {plan.total_bytes / (1024 ** 3):.1f} GiB needed, "
                f"{usage.free / (1024 ** 3):.1f} GiB free."
            )
    except OSError as exc:
        plan.note = f"Could not check free disk space: {exc}"
    if not plan.files:
        plan.note = "This repository does not expose a downloadable GGUF file."
    return plan


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _finalize_download(partial: Path, target: Path, item: DownloadFile) -> None:
    """Verify the downloaded bytes and atomically place them at ``target``.

    When the local Rust engine is built, verification (size + SHA-256) and
    atomic placement happen inside ``talven-engine`` so a crash mid-placement
    can never publish a truncated file.  The Python path remains as a fallback
    for unbuilt developer checkouts and is covered by the same tests.
    """
    engine = None
    if not os.environ.get("TALVEN_DISABLE_RUST_ENGINE"):
        try:
            from src.core.talven_engine import TalvenEngineClient

            candidate = TalvenEngineClient()
            if candidate.available:
                engine = candidate
        except Exception:
            engine = None
    if engine is not None:
        result = engine.verify_and_place(
            partial,
            target,
            expected_size=item.size or None,
            expected_sha256=item.sha256,
            remove_on_mismatch=True,
        )
        if result.get("ok"):
            return
        code = str(result.get("error_code") or "")
        if code == "checksum_mismatch":
            partial.unlink(missing_ok=True)
            raise DownloadError(
                "checksum_mismatch",
                "The downloaded file did not match the registry checksum and was removed.",
            )
        if code == "size_mismatch":
            partial.unlink(missing_ok=True)
            raise DownloadError(
                "size_mismatch",
                "The downloaded file size did not match the registry metadata and was removed.",
            )
        if code == "timeout":
            raise DownloadError("timeout", "Verifying the downloaded file timed out.")
        if code in {"io_error", "not_found"}:
            raise DownloadError("io_error", str(result.get("error") or "Could not store the downloaded file."))
        # Engine-unavailable / unknown failure: fall through to the Python path.
    if item.sha256:
        actual = _sha256(partial)
        if actual.lower() != item.sha256.lower():
            partial.unlink(missing_ok=True)
            raise DownloadError(
                "checksum_mismatch",
                "The downloaded file did not match the registry checksum and was removed.",
            )
        os.replace(partial, target)
    else:
        os.replace(partial, target)


def _download_one(
    item: DownloadFile,
    *,
    token: str = "",
    timeout: int = 60,
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel: Optional[threading.Event] = None,
) -> DownloadFile:
    target = Path(item.local_path or "")
    partial = target.with_suffix(target.suffix + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)

    if item.size and target.is_file() and target.stat().st_size == item.size:
        if item.sha256:
            if _sha256(target).lower() == item.sha256.lower():
                item.status = "verified"
                item.downloaded = item.size
                return item
        else:
            item.status = "present"
            item.downloaded = item.size
            return item

    resume_from = partial.stat().st_size if partial.is_file() else 0
    headers = {"User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if resume_from:
        headers["Range"] = f"bytes={resume_from}-"

    try:
        response = requests.get(item.url, headers=headers, stream=True, timeout=timeout,
                                allow_redirects=True)
    except requests.Timeout:
        raise DownloadError("timeout", "The download timed out. Retry to resume from the partial file.")
    except requests.ConnectionError:
        raise DownloadError("offline", "No internet connection to the model host.")
    except requests.RequestException as exc:
        raise DownloadError("request_failed", str(exc))

    if response.status_code == 416:
        # Partial already complete; verify below.
        response.close()
    elif response.status_code >= 400:
        code = "not_found" if response.status_code == 404 else "http_error"
        response.close()
        raise DownloadError(code, f"The model host returned HTTP {response.status_code}.")
    elif resume_from and response.status_code != 206:
        # Server ignored Range: start over cleanly.
        response.close()
        partial.unlink(missing_ok=True)
        resume_from = 0
        return _download_one(item, token=token, timeout=timeout, progress=progress, cancel=cancel)

    item.status = "downloading"
    downloaded = resume_from
    mode = "ab" if resume_from else "wb"
    if response.status_code != 416:
        try:
            with partial.open(mode) as handle:
                for chunk in response.iter_content(CHUNK):
                    if cancel is not None and cancel.is_set():
                        raise DownloadError("cancelled", "Download cancelled by the user.")
                    if not chunk:
                        continue
                    handle.write(chunk)
                    downloaded += len(chunk)
                    item.downloaded = downloaded
                    if progress is not None:
                        try:
                            progress({
                                "file": item.path,
                                "downloaded": downloaded,
                                "size": item.size,
                                "percent": (
                                    round(downloaded / item.size * 100, 1)
                                    if item.size else None
                                ),
                            })
                        except Exception:
                            pass
        finally:
            response.close()

    if item.size and partial.stat().st_size < item.size:
        raise DownloadError(
            "incomplete",
            f"Only {partial.stat().st_size} of {item.size} bytes arrived; retry to resume.",
        )
    _finalize_download(partial, target, item)
    if item.sha256:
        item.status = "verified"
    else:
        item.status = "present"
    item.downloaded = target.stat().st_size
    return item


def download_model(
    model_id: str,
    *,
    base: Optional[Path | str] = None,
    token: str = "",
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel: Optional[threading.Event] = None,
    catalog: Optional[ModelCatalog] = None,
    files: Optional[Iterable[Dict[str, Any]]] = None,
    provider: str = "",
) -> Dict[str, Any]:
    """Download the selected GGUF files (including shards) for one model.

    ``files`` lets the installer download exactly the quantisation chosen by the
    fit preflight instead of every quantisation in a repository.
    """
    model_id = str(model_id or "").strip()
    if not model_id:
        return {"success": False, "error_code": "invalid_input", "error": "A model id is required."}
    catalog = catalog or ModelCatalog()
    if files is None:
        try:
            details = catalog.details(model_id, token=token, provider=provider)
        except TypeError:
            try:
                details = catalog.details(model_id, token=token)
            except CatalogError as exc:
                return {"success": False, "error_code": exc.code, "error": exc.message}
        except CatalogError as exc:
            return {"success": False, "error_code": exc.code, "error": exc.message}
        model = details.get("model", {}) if isinstance(details, dict) else {}
        files = model.get("gguf_files") or [
            item for item in (model.get("files") or [])
            if str(item.get("path", "")).lower().endswith(".gguf")
        ]
    base = _storage_base(base)
    plan = build_plan(model_id, files or [], base=base)
    if not plan.files:
        return {"success": False, "error_code": "no_gguf", "error": plan.note or "No GGUF files.",
                "plan": plan.to_dict()}
    if not plan.fits:
        return {"success": False, "error_code": "disk_space", "error": plan.note,
                "plan": plan.to_dict()}

    results: List[Dict[str, Any]] = []
    started = time.time()
    for item in plan.files:
        if cancel is not None and cancel.is_set():
            return {"success": False, "error_code": "cancelled",
                    "error": "Download cancelled.", "plan": plan.to_dict()}
        try:
            _download_one(item, token=token, progress=progress, cancel=cancel)
        except DownloadError as exc:
            return {
                "success": False,
                "error_code": exc.code,
                "error": exc.message,
                "plan": plan.to_dict(),
                "files": [entry.to_dict() for entry in plan.files],
            }
        results.append(item.to_dict())

    return {
        "success": True,
        "model_id": model_id,
        "model_dir": plan.target_dir,
        "files": results,
        "total_bytes": sum(item.get("size") or 0 for item in results),
        "elapsed_seconds": round(time.time() - started, 1),
        "note": "Model files are stored outside the project and are never uploaded.",
    }
