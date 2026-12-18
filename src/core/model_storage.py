"""Managed model-storage location, migration, and safe library moves.

The model library normally lives in ``<project>/models`` (or next to a packaged
installation via the ``TALVEN_MODELS_DIR`` environment override).  Users may
choose one **Model storage location** in Settings.  Every reader resolves that
single setting through :func:`resolve_models_dir`, so downloads and installs
follow it consistently.

Moving the library is conservative: it validates the destination, refuses to
move any model that is loaded/loading or has an interrupted download, moves
entry by entry, verifies counts/sizes (and hashes small files), updates the
saved model selection, and rolls back if anything fails.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS_FILE = PROJECT_ROOT / "data" / "talven_settings.json"
DEFAULT_MODELS_DIR = PROJECT_ROOT / "models"
DEFAULT_SELECTION_FILE = PROJECT_ROOT / "data" / "model_selection.json"
LINKED_MODELS_FILE = PROJECT_ROOT / "data" / "linked_models.json"

_LEGACY_PATH_KEYS = ("model_path", "local_model_path", "manual_model_path",
                     "model_file_path")
_HASH_LIMIT_BYTES = 8 * 1024 * 1024


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def resolve_models_dir(settings: Optional[Dict[str, Any]] = None,
                       settings_path: Path | str = DEFAULT_SETTINGS_FILE) -> Path:
    """Resolve the one managed model library directory."""
    override = os.environ.get("TALVEN_MODELS_DIR", "").strip()
    if override:
        return Path(os.path.expandvars(os.path.expanduser(override))).resolve()
    if settings is None:
        loaded = _read_json(Path(settings_path), {})
        settings = loaded if isinstance(loaded, dict) else {}
    raw = str(settings.get("model_storage_dir", "") or "").strip()
    if not raw:
        return DEFAULT_MODELS_DIR.resolve()
    expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not expanded.is_absolute():
        expanded = PROJECT_ROOT / expanded
    return expanded.resolve()


def storage_report(path: Path | str) -> Dict[str, Any]:
    """Honest disk usage report for a candidate storage directory."""
    target = Path(path)
    report: Dict[str, Any] = {
        "path": str(target), "exists": target.exists(),
        "is_dir": target.is_dir(), "free_bytes": None, "total_bytes": None,
        "free_mib": None, "total_mib": None, "writable": None, "error": "",
    }
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        report["free_bytes"] = int(usage.free)
        report["total_bytes"] = int(usage.total)
        report["free_mib"] = round(usage.free / (1024 * 1024), 1)
        report["total_mib"] = round(usage.total / (1024 * 1024), 1)
    except OSError as exc:
        report["error"] = f"Could not read free space: {exc}"
    if target.exists() and not target.is_dir():
        report["error"] = "The selected model storage location is a file, not a folder."
    else:
        report["writable"] = os.access(probe, os.W_OK)
    return report


def validate_storage_location(path: Path | str, *,
                              source: Optional[Path | str] = None) -> Dict[str, Any]:
    """Validate a candidate model storage folder before changing settings."""
    raw = str(path or "").strip()
    if not raw:
        return {"ok": False, "error": "Enter a folder for the model storage location."}
    expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not expanded.is_absolute():
        expanded = PROJECT_ROOT / expanded
    try:
        candidate = expanded.resolve()
    except OSError as exc:
        return {"ok": False, "error": f"The folder path is invalid: {exc}"}
    if candidate.exists() and not candidate.is_dir():
        return {"ok": False, "error": "The selected location is a file, not a folder."}
    if source is not None:
        try:
            src = Path(source).resolve()
            if candidate == src:
                return {"ok": True, "path": str(candidate), "unchanged": True}
            if src in candidate.parents:
                return {"ok": False, "error":
                        "The model storage location cannot be inside the current library."}
            if candidate in src.parents:
                return {"ok": False, "error":
                        "The model storage location cannot be a parent of the current library."}
        except OSError:
            pass
    # Refuse to put a large model library under a Windows system directory.
    lowered = str(candidate).casefold()
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows").casefold()
        if lowered == system_root or lowered.startswith(system_root + os.sep):
            return {"ok": False, "error":
                    "Choose a user-writable folder, not the Windows system directory."}
    probe = candidate if candidate.exists() else next(
        (parent for parent in candidate.parents if parent.exists()), candidate)
    if probe.exists():
        if not os.access(probe, os.W_OK):
            return {"ok": False, "error":
                    "The selected folder is not writable by this user."}
    else:
        return {"ok": False, "error":
                "No existing parent folder for the selected location."}
    report = storage_report(candidate)
    if report["free_bytes"] is None:
        return {"ok": False, "error": report.get("error") or
                "Could not read free space for the selected folder."}
    return {"ok": True, "path": str(candidate), "unchanged": False,
            "free_bytes": report["free_bytes"], "free_mib": report["free_mib"]}


def _file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 256)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _inventory(root: Path) -> Dict[str, Dict[str, Any]]:
    files: Dict[str, Dict[str, Any]] = {}
    if not root.is_dir():
        return files
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        try:
            stat = path.stat()
        except OSError:
            continue
        entry: Dict[str, Any] = {"size": stat.st_size}
        if stat.st_size <= _HASH_LIMIT_BYTES:
            try:
                entry["sha256"] = _file_digest(path)
            except OSError:
                pass
        files[relative] = entry
    return files


def active_model_ids(engine: Any = None) -> Dict[str, Any]:
    """Identify models that are loaded/loading or actively downloading."""
    active: Dict[str, Any] = {"ok": True, "roles": [], "ids": [],
                              "error": ""}
    try:
        if engine is None:
            from src.core.talven_engine import TalvenEngineClient
            engine = TalvenEngineClient()
        if hasattr(engine, "status"):
            state = engine.status()
            payload = state.get("state", {}) if isinstance(state, dict) else {}
            for record in payload.get("models", []) or []:
                if not isinstance(record, dict):
                    continue
                if (str(record.get("state", "")).lower() in {"ready", "loading"}
                        or record.get("pid")):
                    active["roles"].append({
                        "id": record.get("id"), "label": record.get("label"),
                        "state": record.get("state"), "pid": record.get("pid"),
                        "model_ref": record.get("model_ref"),
                    })
                    ref = str(record.get("model_ref") or "")
                    if ref:
                        active["ids"].append(ref)
    except Exception as exc:
        active["ok"] = False
        active["error"] = str(exc)
    return active


def _partial_downloads(root: Path) -> List[str]:
    partials: List[str] = []
    if not root.is_dir():
        return partials
    for path in root.rglob("*.part"):
        if path.is_file():
            try:
                partials.append(path.relative_to(root).as_posix())
            except ValueError:
                partials.append(path.name)
    return partials


def move_library(destination: Path | str, *,
                 source: Optional[Path | str] = None,
                 settings: Optional[Dict[str, Any]] = None,
                 selection_path: Path | str = DEFAULT_SELECTION_FILE,
                 engine: Any = None,
                 progress: Optional[Callable[[str, str], None]] = None) -> Dict[str, Any]:
    """Move the managed model library and verify every moved file."""
    def emit(stage: str, message: str) -> None:
        if progress is not None:
            try:
                progress(stage, message)
            except Exception:
                pass

    if source is None:
        source = resolve_models_dir(settings)
    src = Path(source).resolve()
    validation = validate_storage_location(destination, source=src)
    if not validation.get("ok"):
        return {"ok": False, "error": validation.get("error", "Invalid destination.")}
    dst = Path(validation["path"]).resolve()
    if validation.get("unchanged"):
        return {"ok": True, "unchanged": True, "source": str(src),
                "destination": str(dst), "moved": [], "files": 0, "bytes": 0}

    partials = _partial_downloads(src)
    if partials:
        return {"ok": False, "error":
                "A model download is still in progress. Finish or cancel it "
                "before moving the model library.",
                "partial_files": partials[:10]}
    active = active_model_ids(engine)
    active_refs = []
    for record in active.get("roles", []):
        ref = str(record.get("model_ref") or "")
        if ref:
            active_refs.append(ref)
    if active_refs:
        return {"ok": False, "error":
                "A local model is loaded or loading. Stop active models before "
                "moving the model library.",
                "active_models": active.get("roles", [])}

    entries = sorted(src.iterdir(), key=lambda item: item.name) if src.is_dir() else []
    for entry in entries:
        target = dst / entry.name
        if target.exists():
            return {"ok": False, "error":
                    f"The destination already contains '{entry.name}'. Choose an "
                    "empty folder or remove the conflicting item first."}
    before = _inventory(src)

    emit("validating", f"Preparing {dst}")
    try:
        dst.mkdir(parents=True, exist_ok=True)
        probe = dst / f".talven-storage-probe-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return {"ok": False, "error": f"Could not write to the destination: {exc}"}

    moved: List[str] = []
    expected: Dict[str, Dict[str, Any]] = {}
    for name in {name.split("/", 1)[0] for name in before}:
        for relative, meta in before.items():
            if relative == name or relative.startswith(name + "/"):
                expected[relative] = meta
    try:
        for entry in entries:
            target = dst / entry.name
            emit("moving", f"Moving {entry.name}")
            shutil.move(str(entry), str(target))
            moved.append(entry.name)
        emit("verifying", "Verifying moved files")
        after_all = _inventory(dst)
        after = {
            relative: meta for relative, meta in after_all.items()
            if relative.split("/", 1)[0] in set(moved)
        }
        if expected != after:
            missing = sorted(set(expected) - set(after))
            changed = sorted(
                name for name in (set(expected) & set(after))
                if expected[name] != after[name])
            raise OSError(
                "verification failed: "
                f"{len(missing)} file(s) missing, {len(changed)} changed")
        remaining = sorted(item.name for item in src.iterdir()) if src.is_dir() else []
        if remaining:
            raise OSError(f"source still contains: {', '.join(remaining[:5])}")
    except Exception as exc:
        emit("rollback", "Restoring the previous model library")
        for name in reversed(moved):
            try:
                if (dst / name).exists() and not (src / name).exists():
                    shutil.move(str(dst / name), str(src / name))
            except OSError:
                pass
        try:
            if dst.is_dir() and not any(dst.iterdir()) and dst != src:
                dst.rmdir()
        except OSError:
            pass
        return {"ok": False, "error": f"Could not move the model library: {exc}",
                "rolled_back": True, "moved": moved}

    selection_updated = False
    try:
        selection_file = Path(selection_path)
        record = _read_json(selection_file, None)
        if isinstance(record, dict):
            changed_selection = False
            for key in ("model_ref", "model_path"):
                value = str(record.get(key) or "")
                if not value:
                    continue
                try:
                    candidate = Path(value)
                    if src in candidate.parents or candidate == src:
                        relative = candidate.relative_to(src)
                        record[key] = str(dst / relative)
                        changed_selection = True
                except (OSError, ValueError):
                    pass
            if str(record.get("model_dir") or ""):
                try:
                    candidate = Path(str(record["model_dir"]))
                    if src in candidate.parents or candidate == src:
                        record["model_dir"] = str(dst / candidate.relative_to(src))
                        changed_selection = True
                except (OSError, ValueError):
                    pass
            if changed_selection:
                _write_json_atomic(selection_file, record)
                selection_updated = True
    except OSError:
        pass

    total_bytes = sum(item.get("size", 0) for item in after.values())
    emit("done", f"Moved {len(moved)} item(s); {len(after)} file(s) verified")
    return {"ok": True, "unchanged": False, "source": str(src),
            "destination": str(dst), "moved": moved, "files": len(after),
            "bytes": total_bytes, "verified": True,
            "selection_updated": selection_updated}


def read_linked_models(path: Path | str = LINKED_MODELS_FILE) -> List[Dict[str, Any]]:
    data = _read_json(Path(path), [])
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def register_linked_model(source_key: str, path: Path | str, *,
                          manifest_path: Path | str = LINKED_MODELS_FILE
                          ) -> Dict[str, Any]:
    """Register a legacy local model without moving or deleting its file."""
    candidate = Path(os.path.expandvars(os.path.expanduser(str(path))))
    if not candidate.is_absolute():
        candidate = PROJECT_ROOT / candidate
    candidate = candidate.resolve()
    file_path: Optional[Path] = None
    if candidate.is_dir():
        found = sorted(candidate.rglob("*.gguf"))
        file_path = found[0] if found else None
    elif candidate.is_file():
        file_path = candidate
    exists = bool(file_path and file_path.exists())
    is_gguf = False
    size = None
    if exists and file_path is not None:
        try:
            with file_path.open("rb") as handle:
                is_gguf = handle.read(4) == b"GGUF"
            size = file_path.stat().st_size
        except OSError:
            exists = False
    # Include a short path digest so two legacy files with the same stem never
    # overwrite each other; the same file migrated from two old keys collapses
    # into one manifest entry.
    digest = hashlib.sha1(str(candidate).encode("utf-8")).hexdigest()[:8]
    model_id = f"linked/{file_path.stem if file_path else candidate.stem}-{digest}"
    record = {
        "model_id": model_id,
        "name": (file_path.name if file_path else candidate.name),
        "source_key": source_key,
        "original_path": str(path),
        "path": str(file_path or candidate),
        "exists": exists,
        "gguf": is_gguf,
        "size": size,
        "status": ("registered" if exists and is_gguf else
                   "missing" if not exists else "unsupported_format"),
        "migrated_at": time.time(),
    }
    manifest = read_linked_models(manifest_path)
    manifest = [item for item in manifest
                if item.get("model_id") != model_id and
                item.get("original_path") != str(path)]
    manifest.append(record)
    try:
        _write_json_atomic(Path(manifest_path), manifest)
    except OSError as exc:
        record["manifest_error"] = str(exc)
    return record


def _looks_like_local_model_path(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    import re
    if re.match(r"^[A-Za-z]:[\\/]", text) or text.startswith(("\\\\", "./", "../", "~")):
        return True
    if text.lower().endswith(".gguf"):
        return True
    candidate = Path(text)
    try:
        return candidate.exists() and (candidate.is_file() or candidate.is_dir())
    except OSError:
        return False


def migrate_legacy_model_settings(settings: Dict[str, Any], *,
                                  linked_path: Path | str = LINKED_MODELS_FILE
                                  ) -> Dict[str, Any]:
    """Safely register legacy manual model paths and record the migration.

    The obsolete per-model path fields are removed from Settings only after
    their values were written to the linked-model manifest.  ``model_repo`` is
    retained for runtime compatibility even when it holds a legacy local path
    because the local server still consumes that value.
    """
    result: Dict[str, Any] = {"changed": False, "migrated": [],
                              "notes": []}
    if not isinstance(settings, dict):
        return result
    migration = settings.get("model_storage_migration")
    if not isinstance(migration, dict) or migration.get("version") != 1:
        migration = {"version": 1, "migrated": [], "notes": []}

    keys = list(_LEGACY_PATH_KEYS) + ["model_repo"]
    for key in keys:
        if key not in settings:
            continue
        value = settings.get(key)
        if not _looks_like_local_model_path(value):
            continue
        already = any(
            isinstance(item, dict) and item.get("key") == key
            and item.get("original_path") == str(value)
            for item in migration.get("migrated", []))
        if already:
            if key != "model_repo":
                settings.pop(key, None)
                result["changed"] = True
            continue
        record = register_linked_model(key, value, manifest_path=linked_path)
        migration["migrated"].append({
            "key": key, "original_path": str(value),
            "model_id": record["model_id"], "status": record["status"],
            "path": record["path"],
        })
        result["migrated"].append(record)
        if key != "model_repo":
            # Obsolete manual path field: value is preserved in the manifest.
            settings.pop(key, None)
            result["changed"] = True
        if record["status"] == "registered":
            note = (f"Legacy model path for '{key}' was registered in the "
                    "model library without moving the file.")
        elif record["status"] == "missing":
            note = (f"Legacy model path for '{key}' was recorded but the file "
                    "is missing; no model was deleted.")
        else:
            note = (f"Legacy model path for '{key}' was recorded but is not a "
                    "valid GGUF model; the original file was left untouched.")
        migration["notes"].append(note)
        result["notes"].append(note)

    result["changed"] = result["changed"] or bool(result["migrated"])
    if result["migrated"] or "model_storage_migration" not in settings:
        settings["model_storage_migration"] = migration
        result["changed"] = True
    return result
