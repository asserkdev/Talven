"""Turn a catalogue entry into a working local model, safely.

``model_download`` only moves bytes.  This module owns the full "Download & Use"
sequence so the GUI never has to script it ad hoc:

1. inspect the registry metadata and choose one quantisation that fits this
   machine;
2. refuse impossible installs (no GGUF file, not enough RAM/disk) before a byte
   moves;
3. download with resume, cancellation and checksum verification;
4. reject files that are not valid GGUF containers;
5. stop any previous process for the role, register the new file, and persist
   the choice;
6. start the runtime, wait for real readiness, and run a small bounded
   smoke-test completion;
7. restore the previous role record if registration, startup or the smoke test
   fails, so a bad install cannot silently replace the model the user was using.

The engine and catalogue are injectable so the whole flow is testable without a
real model or a built Rust binary.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.core.model_catalog import CatalogError, ModelCatalog
from src.core.model_download import DEFAULT_MODELS_DIR, _storage_base, build_plan, download_model, model_directory
from src.core.model_fit import estimate_fit, select_model_file, verdict_label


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
    try:
        size = target.stat().st_size
    except OSError as exc:
        return {"ok": False, "code": "unreadable", "error": f"Could not stat {target.name}: {exc}"}
    if size < 8:
        return {"ok": False, "code": "invalid_model", "error": f"{target.name} is truncated."}
    return {"ok": True, "path": str(target), "size": size}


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


def _skip_live_smoke_reason() -> str:
    return "The live HTTP smoke test requires a real runtime endpoint."


def smoke_test_endpoint(endpoint: str, *, timeout: float = 20.0) -> Dict[str, Any]:
    """Ask the local OpenAI-compatible endpoint for a tiny real completion.

    Validates the health response, the served-model list and one bounded
    ``/v1/completions`` request.  Never reports ready from a listening socket
    alone.
    """
    import requests

    base = str(endpoint or "").rstrip("/")
    checks: Dict[str, Any] = {}
    started = time.monotonic()
    if not base.startswith(("http://", "https://")):
        return {"ok": False, "error": "The model endpoint is not a local HTTP URL.", "checks": checks}
    try:
        health = requests.get(f"{base}/health", timeout=timeout)
        checks["health"] = {"status": health.status_code, "body": health.text[:160]}
        if health.status_code != 200:
            return {"ok": False, "error": f"Health check returned HTTP {health.status_code}.", "checks": checks}
        try:
            models = requests.get(f"{base}/v1/models", timeout=timeout)
        except Exception:
            models = requests.get(f"{base}/models", timeout=timeout)
        checks["models"] = {"status": models.status_code}
        if models.status_code != 200 or "data" not in models.text:
            return {"ok": False, "error": "The endpoint did not report a served model list.", "checks": checks}
        completion = requests.post(
            f"{base}/v1/completions",
            json={"prompt": "Reply with the single word OK.", "max_tokens": 8, "temperature": 0},
            timeout=timeout,
        )
        if completion.status_code == 404:
            completion = requests.post(
                f"{base}/completion",
                json={"prompt": "Reply with the single word OK.", "n_predict": 8, "temperature": 0},
                timeout=timeout,
            )
        checks["completion"] = {"status": completion.status_code}
        if completion.status_code != 200:
            return {"ok": False, "error": f"Smoke-test completion returned HTTP {completion.status_code}.",
                    "checks": checks}
        try:
            payload = completion.json()
        except ValueError:
            payload = {}
        text = ""
        if isinstance(payload, dict):
            if isinstance(payload.get("choices"), list) and payload["choices"]:
                choice = payload["choices"][0]
                if isinstance(choice, dict):
                    text = str(choice.get("text") or (choice.get("message") or {}).get("content") or "")
            elif "content" in payload:
                text = str(payload.get("content") or "")
        checks["completion"]["chars"] = len(text)
        if not text.strip():
            return {"ok": False, "error": "The smoke-test completion was empty.", "checks": checks}
        return {
            "ok": True,
            "checks": checks,
            "response_excerpt": text.strip()[:80],
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
    except requests.Timeout:
        return {"ok": False, "error": "The smoke-test completion timed out.", "checks": checks}
    except requests.ConnectionError:
        return {"ok": False, "error": "The local model endpoint refused the connection.", "checks": checks}
    except Exception as exc:
        return {"ok": False, "error": f"Smoke test failed: {exc}", "checks": checks}


def install_and_use(
    model_id: str,
    *,
    role: str = "coding",
    base: Optional[Path | str] = None,
    token: str = "",
    progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel: Any = None,
    catalog: Optional[ModelCatalog] = None,
    engine: Any = None,
    hardware: Optional[Dict[str, Any]] = None,
    selection_path: Path | str = DEFAULT_SELECTION_FILE,
    ready_timeout: float = 120.0,
    poll_interval: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
    smoke_test: Optional[Callable[[str], Dict[str, Any]]] = None,
    provider: str = "",
    allow_low_memory: bool = False,
) -> Dict[str, Any]:
    """Download, validate, register, start, smoke-test and activate one model."""
    base = _storage_base(base)
    model_id = str(model_id or "").strip()
    if not model_id:
        return {"success": False, "stage": "inspect", "error_code": "invalid_input",
                "error": "A model id is required."}
    catalog = catalog or ModelCatalog()
    injected_engine = engine is not None

    def _emit(stage: str, message: str, **extra: Any) -> None:
        if progress is not None:
            try:
                progress({"stage": stage, "message": message, **extra})
            except Exception:
                pass

    def _download_progress(data: Dict[str, Any]) -> None:
        if progress is not None:
            payload = dict(data) if isinstance(data, dict) else {"data": data}
            payload.setdefault("stage", "download")
            try:
                progress(payload)
            except Exception:
                pass

    _emit("inspect", f"Inspecting {model_id}…")
    # 1. Inspect.
    try:
        try:
            details = catalog.details(model_id, token=token, provider=provider)
        except TypeError:
            details = catalog.details(model_id, token=token)
    except CatalogError as exc:
        return {"success": False, "stage": "inspect", "error_code": exc.code, "error": exc.message}
    model = details.get("model", {}) if isinstance(details, dict) else {}
    all_files = model.get("gguf_files") or [
        item for item in (model.get("files") or [])
        if str(item.get("path", "")).lower().endswith(".gguf")
    ]
    selection_fit = select_model_file(
        all_files, context_size=model.get("context_length"), hardware=hardware,
        allow_low_memory=allow_low_memory,
    )
    fit = selection_fit["fit"] if selection_fit else estimate_fit(
        all_files, context_size=model.get("context_length"), hardware=hardware,
    )
    metadata = model.get("metadata") if isinstance(model.get("metadata"), dict) else {}
    source = str(model.get("source") or provider or "huggingface")

    # 2. Preflight: never start a download that cannot finish or cannot run.
    _emit("preflight", "Checking compatibility, storage and checksums…",
          fit=fit, selected_file=selection_fit["quant"] if selection_fit else None)
    if selection_fit is None:
        return {"success": False, "stage": "preflight", "error_code": "unsupported_format",
                "error": "No downloadable GGUF file is available for this model. "
                         "The bundled llama.cpp runtime supports GGUF.",
                "fit": fit, "metadata": metadata}
    selected_files = selection_fit["files"]
    verdict = fit.get("verdict")
    if verdict == "insufficient_ram" and not allow_low_memory:
        return {"success": False, "stage": "preflight", "error_code": "insufficient_ram",
                "error": "Not enough memory for this model on this machine. Choose a smaller "
                         "quantisation or a smaller model.",
                "fit": fit, "metadata": metadata, "selected_file": selection_fit["quant"]}
    if verdict not in {"runs", "runs_with_gpu_offload", "unknown"} and not allow_low_memory:
        label = verdict_label(str(verdict))
        code = "disk_space" if verdict == "insufficient_storage" else str(verdict or "unsupported")
        return {"success": False, "stage": "preflight", "error_code": code,
                "error": f"This model is classified {label} on this machine. "
                         + " ".join(fit.get("reasons") or []),
                "fit": fit, "metadata": metadata, "selected_file": selection_fit["quant"]}

    plan = build_plan(model_id, selected_files, base=base)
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
    _emit("download", f"Downloading {selection_fit['quant'] or 'model'} files…")
    if len(selected_files) < len(all_files):
        downloaded = download_model(
            model_id, base=base, token=token, progress=_download_progress, cancel=cancel,
            catalog=catalog, files=selected_files, provider=provider or source,
        )
    elif provider and not str(provider).startswith("huggingface") and not injected_engine:
        downloaded = download_model(
            model_id, base=base, token=token, progress=_download_progress, cancel=cancel,
            catalog=catalog, files=selected_files, provider=provider,
        )
    else:
        downloaded = download_model(
            model_id, base=base, token=token, progress=_download_progress, cancel=cancel,
            catalog=catalog,
        )
    if not downloaded.get("success"):
        return {
            "success": False, "stage": "download",
            "error_code": downloaded.get("error_code", "download_failed"),
            "error": downloaded.get("error", "The model download failed."),
            "fit": fit, "plan": plan.to_dict(), "metadata": metadata,
        }

    _emit("validate", "Checking downloaded GGUF containers…")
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
    # Validate every shard that was installed for this model.
    directory = model_directory(model_id, base)
    for gguf in sorted(directory.rglob("*.gguf")):
        check = validate_gguf_file(gguf)
        if not check.get("ok"):
            return {"success": False, "stage": "validate", "error_code": check["code"],
                    "error": check["error"], "fit": fit, "metadata": metadata}

    # 5. Register against the role only after the file is known-good.
    _emit("register", "Registering the installed model with Talven's engine…")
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

    was_running = str(record.get("state") or "") in {"ready", "loading"} or bool(record.get("pid"))
    if record.get("pid") or was_running:
        _stop_role(engine, role)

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
        _restore_previous(engine, previous_models, role, was_running)
        return {
            "success": False, "stage": "register", "error_code": "register_failed",
            "error": (saved or {}).get("error", "The engine did not save the assignment."),
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
        }

    # 6. Start and verify. Any hard failure restores the exact previous catalog.
    _emit("start", "Starting the local model runtime…")
    started = engine.start_model(role)
    if not isinstance(started, dict) or not started.get("ok"):
        _restore_previous(engine, previous_models, role, was_running)
        return {
            "success": False, "stage": "start", "error_code": "start_failed",
            "error": (started or {}).get("error", "The engine refused to start the model."),
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
        }

    _emit("readiness", "Waiting for the local model endpoint to become ready…")
    readiness = _wait_for_readiness(engine, role, ready_timeout, poll_interval, sleep)
    if readiness.get("state") != "ready" or readiness.get("timed_out"):
        _restore_previous(engine, previous_models, role, was_running)
        return {
            "success": False, "stage": "readiness",
            "error_code": "startup_timeout" if readiness.get("timed_out") else "startup_failed",
            "error": readiness.get("detail") or "The model did not become ready before the timeout.",
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
            "readiness": readiness,
        }

    smoke: Dict[str, Any]
    _emit("smoke_test", "Running a small smoke-test completion…")
    if smoke_test is not None:
        try:
            smoke = smoke_test(str(updated_record.get("endpoint") or ""))
        except Exception as exc:
            smoke = {"ok": False, "error": f"Smoke test raised: {exc}"}
    elif injected_engine:
        # Injected test engines have no HTTP server; callers who want to test
        # the smoke gate pass ``smoke_test=``.  The real flow (engine=None)
        # always runs the live smoke test below.
        smoke = {"ok": True, "skipped": True, "reason": _skip_live_smoke_reason()}
    else:
        smoke = smoke_test_endpoint(str(updated_record.get("endpoint") or ""))
    if not smoke.get("ok"):
        _stop_role(engine, role)
        _restore_previous(engine, previous_models, role, was_running)
        return {
            "success": False, "stage": "smoke_test", "error_code": "smoke_test_failed",
            "error": smoke.get("error") or "The model did not pass the smoke-test completion.",
            "downloaded": downloaded, "fit": fit, "metadata": metadata,
            "readiness": readiness, "smoke_test": smoke,
        }

    # 7. Persist only a selection that passed every check.
    _emit("persist", "Saving the active model selection…")
    selection = {
        "role": role,
        "model_id": model_id,
        "provider": source,
        "label": updated_record.get("label"),
        "model_ref": str(target),
        "model_dir": str(directory),
        "endpoint": updated_record.get("endpoint"),
        "context_size": updated_record.get("context_size"),
        "threads": updated_record.get("threads"),
        "installed_at": time.time(),
        "estimated_ram_mib": updated_record.get("estimated_ram_mib"),
        "fit": fit,
        "compatibility": "SUPPORTED" if fit.get("verdict") in {"runs", "runs_with_gpu_offload"} else "UNKNOWN",
        "files": [
            {"path": str(entry.get("path")), "size": entry.get("size"), "sha256": entry.get("sha256")}
            for entry in selected_files
        ],
        "smoke_test": {
            "ok": True, "response_excerpt": smoke.get("response_excerpt", ""),
            "latency_ms": smoke.get("latency_ms"), "skipped": bool(smoke.get("skipped")),
        },
        "verified_metadata": metadata.get("registry_reported", {}),
        "publisher_claimed": metadata.get("publisher_claimed", {}),
        "refusal_behaviour_verified": bool(metadata.get("refusal_behaviour_verified", False)),
    }
    try:
        _write_selection(Path(selection_path), selection)
    except OSError as exc:
        selection["persisted"] = False
        selection["persist_error"] = str(exc)

    return {
        "success": True,
        "stage": "ready",
        "model_id": model_id,
        "provider": source,
        "role": role,
        "model_ref": str(target),
        "endpoint": updated_record.get("endpoint"),
        "downloaded": downloaded,
        "fit": fit,
        "selected_file": {"quant": selection_fit["quant"], "files": [
            entry.get("path") for entry in selected_files]},
        "compatibility": selection["compatibility"],
        "readiness": readiness,
        "smoke_test": smoke,
        "ready": True,
        "selection": selection,
        "summary": f"{updated_record.get('label')} — {verdict_label(fit.get('verdict', 'unknown'))} — ready",
    }


def _stop_role(engine: Any, role: str) -> bool:
    stop = getattr(engine, "stop_model", None)
    if not callable(stop):
        return False
    try:
        result = stop(role)
        return bool(isinstance(result, dict) and result.get("ok"))
    except Exception:
        return False


def _restore_previous(
    engine: Any, previous_models: list[Dict[str, Any]], role: str, was_running: bool,
) -> None:
    try:
        engine.replace_models(copy.deepcopy(previous_models))
    except Exception:
        pass
    if was_running:
        start = getattr(engine, "start_model", None)
        if callable(start):
            try:
                start(role)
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
            return {"state": "failed", "detail": f"Readiness check failed: {exc}"}
        state = result.get("state") if isinstance(result, dict) else {}
        models = state.get("models") if isinstance(state, dict) else []
        record = _role_record(models or [], role) or {}
        last = {
            "state": str(record.get("state") or "loading"),
            "detail": str(record.get("detail") or ""),
            "pid": record.get("pid"),
            "endpoint": record.get("endpoint"),
        }
        if last["state"] in {"ready", "failed", "stopped"}:
            return last
        if time.monotonic() >= deadline:
            last["timed_out"] = True
            last["detail"] = (f"Timed out after {int(timeout)}s waiting for the model to become ready. "
                              + last["detail"])
            return last
        sleep(max(0.05, float(interval)))


# ── installed-model verification, reconnect, repair and removal ───────────

def _file_sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_installed_model(
    selection: Optional[Dict[str, Any]],
    *,
    base: Optional[Path | str] = None,
    selection_path: Path | str = DEFAULT_SELECTION_FILE,
) -> Dict[str, Any]:
    """Check a previously active model still exists, is GGUF and is intact."""
    base = _storage_base(base)
    if selection is None:
        selection = read_selection(selection_path)
    if not isinstance(selection, dict) or not selection.get("model_id"):
        return {"ok": False, "issue": "no_selection", "error": "No model has been installed yet.",
                "action": "Choose a model in Models to install and activate one."}
    model_id = str(selection.get("model_id"))
    model_ref = Path(str(selection.get("model_ref") or ""))
    if not model_ref.is_file():
        directory = model_directory(model_id, base)
        candidate = _main_gguf(model_id, base)
        if candidate is None:
            return {
                "ok": False, "issue": "missing_model", "model_id": model_id,
                "error": f"The selected model file is missing ({model_ref}).",
                "action": "Re-download the model or choose another model to use.",
            }
        model_ref = candidate
    validation = validate_gguf_file(model_ref)
    if not validation.get("ok"):
        return {"ok": False, "issue": validation["code"], "model_id": model_id,
                "error": validation["error"],
                "action": "Repair by re-downloading the model; the file is not a valid GGUF."}
    expected_files = selection.get("files") if isinstance(selection.get("files"), list) else []
    for entry in expected_files:
        if not isinstance(entry, dict):
            continue
        path = Path(str(entry.get("path") or ""))
        if not path.is_absolute():
            path = model_directory(model_id, base) / path.name
        if not path.is_file():
            return {"ok": False, "issue": "missing_shard", "model_id": model_id,
                    "error": f"Installed shard is missing: {path.name}.",
                    "action": "Repair by re-downloading this model."}
        size = entry.get("size")
        if size is not None and path.stat().st_size != int(size):
            return {"ok": False, "issue": "size_mismatch", "model_id": model_id,
                    "error": f"{path.name} has {path.stat().st_size} bytes; expected {size}.",
                    "action": "Repair by re-downloading this model."}
        sha = entry.get("sha256")
        if sha:
            actual = _file_sha256(path)
            if actual.lower() != str(sha).lower():
                return {"ok": False, "issue": "checksum_mismatch", "model_id": model_id,
                        "error": f"{path.name} failed SHA-256 verification.",
                        "action": "Repair by re-downloading this model."}
    return {"ok": True, "model_id": model_id, "model_ref": str(model_ref),
            "selection": selection, "files_checked": len(expected_files) or 1}


def reconnect_selection(
    *,
    selection_path: Path | str = DEFAULT_SELECTION_FILE,
    base: Optional[Path | str] = None,
    engine: Any = None,
    ready_timeout: float = 20.0,
    poll_interval: float = 0.5,
    sleep: Callable[[float], None] = time.sleep,
    smoke_test: Optional[Callable[[str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Validate the persisted selection and reconnect to it on startup.

    Never silently picks a different model.  If the selected model is missing
    or corrupt, returns a precise repair/reselect instruction.
    """
    base = _storage_base(base)
    selection = read_selection(selection_path)
    verification = verify_installed_model(selection, base=base, selection_path=selection_path)
    if not verification.get("ok"):
        return {"success": False, "reconnected": False, **verification}
    selection = verification["selection"]
    if engine is None:
        from src.core.talven_engine import TalvenEngineClient
        engine = TalvenEngineClient()
    role = str(selection.get("role") or "coding")
    status = engine.status()
    if not isinstance(status, dict) or not status.get("ok"):
        return {"success": False, "reconnected": False, "model_id": selection.get("model_id"),
                "error": (status or {}).get("error", "The Talven engine is unavailable."),
                "action": "Start Talven's engine and retry."}
    state = status.get("state") if isinstance(status.get("state"), dict) else {}
    models = state.get("models") if isinstance(state.get("models"), list) else []
    record = _role_record(models, role)
    if record is None:
        return {"success": False, "reconnected": False, "model_id": selection.get("model_id"),
                "error": f"The engine no longer has the '{role}' role.",
                "action": "Choose the model role again in Models."}
    if Path(str(record.get("model_ref") or "")) != Path(str(verification["model_ref"])):
        return {"success": False, "reconnected": False, "model_id": selection.get("model_id"),
                "error": f"The engine's '{role}' role points to a different model than the saved selection.",
                "action": "Use Download & Use or reselect the model to reconcile the role."}
    started = engine.start_model(role)
    if not isinstance(started, dict) or not started.get("ok"):
        return {"success": False, "reconnected": False, "model_id": selection.get("model_id"),
                "error": (started or {}).get("error", "The engine refused to start the selected model."),
                "action": "Check the model log and repair or reselect the model."}
    readiness = _wait_for_readiness(engine, role, ready_timeout, poll_interval, sleep)
    if readiness.get("state") != "ready":
        return {"success": False, "reconnected": False, "model_id": selection.get("model_id"),
                "error": readiness.get("detail") or "The selected model did not become ready.",
                "action": "Check the model log and repair or reselect the model.",
                "readiness": readiness}
    return {"success": True, "reconnected": True, "model_id": selection.get("model_id"),
            "role": role, "model_ref": verification["model_ref"], "readiness": readiness,
            "selection": selection}


def library_usage(base: Optional[Path | str] = None) -> Dict[str, Any]:
    """Report per-model disk usage inside Talven's model library only."""
    root = _storage_base(base)
    entries: List[Dict[str, Any]] = []
    total = 0
    if root.is_dir():
        model_dirs: List[Path] = []
        for child in sorted(path for path in root.iterdir() if path.is_dir()):
            direct_files = [path for path in child.iterdir() if path.is_file()]
            if direct_files or not any(path.is_dir() for path in child.iterdir()):
                model_dirs.append(child)
            else:
                model_dirs.extend(sorted(path for path in child.iterdir() if path.is_dir()))
        for directory in model_dirs:
            files = [path for path in directory.rglob("*") if path.is_file()]
            size = sum(
                path.stat().st_size for path in files
                if not path.with_suffix(path.suffix + ".part").exists()
                and not path.name.endswith(".part")
            )
            part_bytes = sum(path.stat().st_size for path in files if path.name.endswith(".part"))
            total += size + part_bytes
            try:
                model_id = directory.relative_to(root).as_posix()
            except ValueError:
                model_id = directory.name
            entries.append({
                "name": directory.name, "model_id": model_id, "path": str(directory),
                "files": len(files), "bytes": size, "partial_bytes": part_bytes,
                "total_bytes": size + part_bytes,
            })
    return {"success": True, "base": str(root), "models": entries,
            "total_bytes": total, "total_mib": round(total / (1024 * 1024), 1)}


def remove_model(
    model_id: str,
    *,
    base: Optional[Path | str] = None,
    selection_path: Path | str = DEFAULT_SELECTION_FILE,
    engine: Any = None,
    role: str = "",
) -> Dict[str, Any]:
    """Remove one installed model directory, refusing if it is actively used."""
    model_id = str(model_id or "").strip()
    if not model_id:
        return {"success": False, "error": "A model id is required."}
    base = _storage_base(base)
    root = Path(base).resolve()
    directory = model_directory(model_id, base).resolve()
    try:
        directory.relative_to(root)
    except ValueError:
        return {"success": False, "error": "Refusing to remove a directory outside the model library."}
    if not directory.exists():
        return {"success": False, "error": f"No installed model directory for {model_id}."}
    selection = read_selection(selection_path)
    if selection and str(selection.get("model_id")) == model_id:
        if engine is None:
            try:
                from src.core.talven_engine import TalvenEngineClient
                engine = TalvenEngineClient()
            except Exception:
                engine = None
        if engine is not None:
            try:
                status = engine.status()
                state = status.get("state") if isinstance(status, dict) else {}
                models = state.get("models") if isinstance(state, dict) else []
                target_role = role or str(selection.get("role") or "coding")
                record = _role_record(models or [], target_role) or {}
                if str(record.get("state") or "") in {"ready", "loading"} or record.get("pid"):
                    return {
                        "success": False,
                        "error": "This model is active in a running role. Stop it and switch to "
                                 "another model before removing it.",
                    }
            except Exception:
                pass
    try:
        shutil.rmtree(directory)
    except OSError as exc:
        return {"success": False, "error": f"Could not remove {directory.name}: {exc}"}
    removed_selection = False
    if selection and str(selection.get("model_id")) == model_id:
        try:
            Path(selection_path).unlink(missing_ok=True)
            removed_selection = True
        except OSError:
            pass
    return {"success": True, "model_id": model_id, "removed": str(directory),
            "cleared_selection": removed_selection}
