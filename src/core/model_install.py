"""Turn a catalogue entry into a working local model, safely.

``model_download`` only moves bytes.  This module owns the full "Download & Use"
sequence so the GUI never has to script it ad hoc:

1. inspect the registry metadata and estimate compatibility on this machine;
2. refuse impossible installs (no GGUF file, not enough disk) before a byte moves;
3. download with resume, cancellation and checksum verification;
4. reject files that are not valid GGUF containers;
5. register the file against a Talven role and persist the choice;
6. start the runtime and report real readiness;
7. restore the previous role record if registration or startup fails, so a bad
   install cannot silently replace the model the user was already using.

The engine and catalogue are injectable so the whole flow is testable without a
real model or a built Rust binary.
"""
from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.core.model_catalog import CatalogError, ModelCatalog
from src.core.model_download import DEFAULT_MODELS_DIR, build_plan, download_model, model_directory
from src.core.model_fit import estimate_fit, verdict_label


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SELECTION_FILE = PROJECT_ROOT / "data" / "model_selection.json"

_GGUF_MAGIC = b"GGUF"


class InstallError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def validate_gguf_file(path: Path | str) -> Dict[str, Any]:
    """Check that a downloaded file is a GGUF container, not HTML or a stub."""
    target = Path(path)
    if not target.is_file():
        return {"ok": False, "code": "missing_file", "error": f"Missing model file: {target}"}
    try:
        with target.open("rb") as handle:
            magic = handle.read(4)
    except OSError as exc:
        return {"ok": False, "code": "unreadable", "error": f"Could not read {target.name}: {exc}"}
    if magic != _GGUF_MAGIC:
        return {
            "ok": False,
            "code": "invalid_model",
            "error": (
                f"{target.name} is not a GGUF file (magic bytes {magic!r}). "
                "It may be an error page or an unsupported format and was not installed."
            ),
        }
    return {"ok": True, "path": str(target), "size": target.stat().st_size}


def _write_selection(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def read_selection(path: Path | str = DEFAULT_SELECTION_FILE) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _main_gguf(model_id: str, base: Path | str) -> Optional[Path]:
    directory = model_directory(model_id, base)
    files = sorted(directory.rglob("*.gguf")) if directory.exists() else []
    if not files:
        return None
    return next((path for path in files if "-00001-of-" in path.name), files[0])


def _role_record(models: list[Dict[str, Any]], role: str) -> Optional[Dict[str, Any]]:
    return next((item for item in models if item.get("id") == role), None)


def install_and_use(
    model_id: str,
    *,
    role: str = "coding",
    base: Path | str = DEFAULT_MODELS_DIR,
    token: str = "",
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel: Any = None,
    catalog: Optional[ModelCatalog] = None,
    engine: Any = None,
    hardware: Optional[Dict[str, Any]] = None,
    selection_path: Path | str = DEFAULT_SELECTION_FILE,
    ready_timeout: float = 20.0,
    poll_interval: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Download, validate, register, start and verify one model for a role."""
    model_id = str(model_id or "").strip()
    if not model_id:
        return {"success": False, "stage": "inspect", "error_code": "invalid_input",
                "error": "A model id is required."}
    catalog = catalog or ModelCatalog()

    # 1. Inspect.
    try:
        details = catalog.details(model_id, token=token)
    except CatalogError as exc:
        return {"success": False, "stage": "inspect", "error_code": exc.code, "error": exc.message}
    model = details.get("model", {}) if isinstance(details, dict) else {}
    files = model.get("gguf_files") or [
        item for item in (model.get("files") or [])
        if str(item.get("path", "")).lower().endswith(".gguf")
    ]
    fit = estimate_fit(files, context_size=model.get("context_length"), hardware=hardware)
    metadata = model.get("metadata") if isinstance(model.get("metadata"), dict) else {}

    # 2. Preflight: never start a download that cannot finish or cannot run.
    plan = build_plan(model_id, files, base=base)
    if not plan.files:
        return {"success": False, "stage": "preflight", "error_code": "no_gguf",
                "error": plan.note or "This repository has no downloadable GGUF file.",
                "fit": fit, "metadata": metadata}
    if not plan.fits:
        return {"success": False, "stage": "preflight", "error_code": "disk_space",
                "error": plan.note, "fit": fit, "plan": plan.to_dict(), "metadata": metadata}
    if fit.get("verdict") == "insufficient_storage":
        return {"success": False, "stage": "preflight", "error_code": "disk_space",
                "error": "Not enough free storage for this model on the selected drive.",
                "fit": fit, "plan": plan.to_dict(), "metadata": metadata}

    # 3/4. Download and verify checksums.
    downloaded = download_model(
        model_id, base=base, token=token, progress=progress, cancel=cancel, catalog=catalog,
    )
    if not downloaded.get("success"):
        return {
            "success": False, "stage": "download",
            "error_code": downloaded.get("error_code", "download_failed"),
            "error": downloaded.get("error", "The model download failed."),
            "fit": fit, "plan": plan.to_dict(), "metadata": metadata,
        }

    target = _main_gguf(model_id, base)
    if target is None:
        return {"success": False, "stage": "validate", "error_code": "missing_file",
                "error": "No GGUF file was found after the download.",
                "fit": fit, "metadata": metadata}
    validation = validate_gguf_file(target)
    if not validation.get("ok"):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return {"success": False, "stage": "validate", "error_code": validation["code"],
                "error": validation["error"], "fit": fit, "metadata": metadata}

    # 5. Register against the role only after the file is known-good.
    if engine is None:
        from src.core.talven_engine import TalvenEngineClient
        engine = TalvenEngineClient()
    status = engine.status()
    if not isinstance(status, dict) or not status.get("ok"):
        return {
            "success": False, "stage": "register", "error_code": "engine_unavailable",
            "error": (status or {}).get("error", "The Talven engine is unavailable."),
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
        }
    state = status.get("state") if isinstance(status.get("state"), dict) else {}
    previous_models = copy.deepcopy(state.get("models") or [])
    record = _role_record(previous_models, role)
    if record is None:
        return {"success": False, "stage": "register", "error_code": "unknown_role",
                "error": f"The Talven engine has no '{role}' role to assign.",
                "downloaded": downloaded, "fit": fit, "metadata": metadata}

    context = int(model.get("context_length") or 0) or int(record.get("context_size") or 4096)
    updated_models = copy.deepcopy(previous_models)
    updated_record = _role_record(updated_models, role)
    assert updated_record is not None
    updated_record.update({
        "label": str(model.get("title") or model_id.split("/")[-1]),
        "model_ref": str(target),
        "state": "stopped",
        "pid": None,
        "estimated_ram_mib": int(fit.get("estimated_ram_mib") or 0),
        "context_size": max(512, min(context, 131072)),
        "detail": f"Installed by Talven from {model_id}",
    })
    saved = engine.replace_models(updated_models)
    if not isinstance(saved, dict) or not saved.get("ok"):
        return {
            "success": False, "stage": "register", "error_code": "register_failed",
            "error": (saved or {}).get("error", "The engine did not save the assignment."),
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
        }

    # 6. Start and verify. Any hard failure restores the exact previous catalog.
    started = engine.start_model(role)
    if not isinstance(started, dict) or not started.get("ok"):
        _restore(engine, previous_models)
        return {
            "success": False, "stage": "start", "error_code": "start_failed",
            "error": (started or {}).get("error", "The engine refused to start the model."),
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
        }

    readiness = _wait_for_readiness(engine, role, ready_timeout, poll_interval, sleep)
    if readiness.get("state") == "failed":
        _restore(engine, previous_models)
        return {
            "success": False, "stage": "readiness", "error_code": "startup_failed",
            "error": readiness.get("detail") or "The model process exited before it was ready.",
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
            "readiness": readiness,
        }

    # 7. Persist only a selection we actually registered.
    selection = {
        "role": role,
        "model_id": model_id,
        "label": updated_record.get("label"),
        "model_ref": str(target),
        "installed_at": time.time(),
        "context_size": updated_record.get("context_size"),
        "estimated_ram_mib": updated_record.get("estimated_ram_mib"),
        "fit": fit,
        "verified_metadata": metadata.get("registry_reported", {}),
        "publisher_claimed": metadata.get("publisher_claimed", {}),
        "refusal_behaviour_verified": bool(metadata.get("refusal_behaviour_verified", False)),
    }
    try:
        _write_selection(Path(selection_path), selection)
    except OSError as exc:
        # The model is installed and running; a selection-file failure is
        # reported but must not be confused with a failed install.
        selection["persisted"] = False
        selection["persist_error"] = str(exc)

    return {
        "success": True,
        "stage": "ready" if readiness.get("state") == "ready" else "loading",
        "model_id": model_id,
        "role": role,
        "model_ref": str(target),
        "downloaded": downloaded,
        "fit": fit,
        "readiness": readiness,
        "ready": readiness.get("state") == "ready",
        "selection": selection,
        "summary": f"{updated_record.get('label')} — {verdict_label(fit.get('verdict', 'unknown'))}",
    }


def _restore(engine: Any, previous_models: list[Dict[str, Any]]) -> None:
    try:
        engine.replace_models(copy.deepcopy(previous_models))
    except Exception:
        pass


def _wait_for_readiness(
    engine: Any,
    role: str,
    timeout: float,
    interval: float,
    sleep: Callable[[float], None],
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(0.0, float(timeout))
    last: Dict[str, Any] = {"state": "loading", "detail": "Waiting for the local endpoint."}
    while True:
        try:
            engine.refresh_model_health()
            result = engine.status()
        except Exception as exc:
            return {"state": "loading", "detail": f"Readiness check failed: {exc}"}
        state = result.get("state") if isinstance(result, dict) else {}
        models = state.get("models") if isinstance(state, dict) else []
        record = _role_record(models or [], role) or {}
        last = {
            "state": str(record.get("state") or "loading"),
            "detail": str(record.get("detail") or ""),
            "pid": record.get("pid"),
        }
        if last["state"] in {"ready", "failed", "stopped"}:
            return last
        if time.monotonic() >= deadline:
            return last
        sleep(max(0.05, float(interval)))
