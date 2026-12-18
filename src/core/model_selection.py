"""Unified model registry for the chat Model chooser (Section 20.1).

Combines every real model source Talven knows about into one honest list:

* installed models in the managed model library (and linked legacy paths),
* engine-managed roles from ``talven-engine`` with their live readiness,
* the local llama.cpp server's currently served model,
* configured remote/API models (OpenAI, Anthropic) with privacy/cost labels.

The module never invents latency, speed, hardware fit or readiness: values that
were not measured stay ``None`` and are displayed as unknown.  Selection
helpers keep per-conversation model choice and the global default independent.
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.core.model_storage import (
    LINKED_MODELS_FILE, read_linked_models, resolve_models_dir,
)

DEFAULT_REMOTE_MODELS = {
    "OpenAI": "gpt-4o-mini",
    "Anthropic": "claude-3-haiku-20240307",
}

_STATE_PRIORITY = {
    "ready": 0,
    "loading": 1,
    "downloading": 2,
    "installed": 3,
    "stopped": 4,
    "not_installed": 5,
    "unavailable": 6,
    "failed": 7,
}

_STATE_LABELS = {
    "ready": "Ready",
    "loading": "Loading",
    "downloading": "Downloading",
    "installed": "Installed \u00b7 not loaded",
    "stopped": "Not loaded",
    "not_installed": "Not installed",
    "unavailable": "Unavailable",
    "failed": "Failed",
}


def _short_name(value: str, limit: int = 42) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        return text[:limit - 1].rstrip() + "\u2026"
    return text or "Model"


def _model_repo_key(value: str) -> str:
    text = str(value or "").strip().lower()
    if not (len(text) >= 3 and text[1:3] == ":\\"):
        if ":" in text and not text.startswith("remote:"):
            text = text.split(":", 1)[0]
    return text.replace("\\", "/").strip("/")


def _match_ref(left: str, right: str) -> bool:
    a, b = _model_repo_key(left), _model_repo_key(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _selection_matches(selection: Optional[Dict[str, Any]],
                       choice: Dict[str, Any]) -> bool:
    """Whether a persisted selection record refers to ``choice``."""
    if not isinstance(selection, dict) or not isinstance(choice, dict):
        return False
    wanted_id = str(selection.get("id") or "")
    if wanted_id and wanted_id == str(choice.get("id") or ""):
        return True
    sel_kind = str(selection.get("kind") or "")
    choice_kind = str(choice.get("kind") or "local")
    if sel_kind and sel_kind != choice_kind:
        return False
    wanted_mid = str(selection.get("model_id") or "")
    choice_mid = str(choice.get("model_id") or "")
    if wanted_mid and choice_mid and (
            wanted_mid == choice_mid or _match_ref(wanted_mid, choice_mid)):
        return True
    wanted_ref = str(selection.get("model_ref") or "")
    choice_ref = str(choice.get("model_ref") or "")
    if wanted_ref and choice_ref and _match_ref(wanted_ref, choice_ref):
        return True
    # Engine roles are identified by role id + model_ref; if a legacy record
    # only stored the model_id, require the engine role's model_ref to match.
    wanted_name = str(selection.get("name") or "")
    if wanted_name and wanted_name == str(choice.get("name") or ""):
        return True
    return False


def _role_hints(name: str) -> List[str]:
    lowered = name.casefold()
    roles = ["chat"]
    if any(token in lowered for token in ("coder", "code", "devstral", "codestral")):
        roles.append("coding")
    if any(token in lowered for token in ("r1", "reason", "qwq", "thinking")):
        roles.append("reasoning")
    if any(token in lowered for token in ("vision", "vl", "llava", "moondream")):
        roles.append("vision")
    return roles


def _probe_local_server(settings: Dict[str, Any]) -> Tuple[Optional[List[str]], str]:
    host = str(settings.get("server_host", "127.0.0.1") or "127.0.0.1")
    try:
        port = int(settings.get("server_port", 8081) or 8081)
    except (TypeError, ValueError):
        port = 8081
    endpoint = f"http://{host}:{port}"
    try:
        request = urllib.request.Request(
            f"{endpoint}/v1/models", headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=1.0) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
        ids = [str(item.get("id")) for item in payload.get("data", [])
               if isinstance(item, dict) and item.get("id")]
        return ids, endpoint
    except Exception:
        return None, endpoint


def _hardware_fit_summary(required_mib: Optional[int],
                          hardware: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not hardware or not required_mib or required_mib <= 0:
        return {"verdict": "UNKNOWN", "required_mib": required_mib,
                "available_mib": None, "total_mib": None,
                "evidence": "Resource need or available memory is unknown."}
    ram = hardware.get("ram") or {}
    available = ram.get("available_mib")
    total = ram.get("total_mib")
    try:
        available_i = int(available) if available is not None else None
        total_i = int(total) if total is not None else None
    except (TypeError, ValueError):
        available_i = total_i = None
    if available_i is None and total_i is None:
        return {"verdict": "UNKNOWN", "required_mib": required_mib,
                "available_mib": None, "total_mib": None,
                "evidence": "RAM telemetry unavailable on this system."}
    required = int(required_mib)
    verdict = "SAFE"
    if total_i is not None and required > int(total_i * 0.95):
        verdict = "UNSAFE"
    elif available_i is not None:
        if required > int(available_i * 0.95):
            verdict = "UNSAFE"
        elif required > int(available_i * 0.75):
            verdict = "TIGHT"
    else:
        verdict = "UNKNOWN"
    if available_i is not None:
        evidence = (f"Estimated need {required:,} MiB; available "
                    f"{available_i:,} MiB")
    else:
        evidence = (f"Estimated need {required:,} MiB; total "
                    f"{total_i:,} MiB (available unknown)")
    return {"verdict": verdict, "required_mib": required,
            "available_mib": available_i, "total_mib": total_i,
            "evidence": evidence, "estimated": True}


def _installed_fit(directory: Path, hardware: Optional[Dict[str, Any]],
                   context_size: Optional[int]) -> Optional[Dict[str, Any]]:
    try:
        from src.core.model_fit import estimate_fit
        files = []
        for path in directory.rglob("*.gguf"):
            if not path.is_file() or path.name.endswith(".part"):
                continue
            quant = ""
            upper = path.name.upper()
            for token in ("Q4_K_M", "Q4_K_S", "Q5_K_M", "Q5_K_S", "Q3_K_M",
                          "Q6_K", "Q8_0", "Q4_0", "Q2_K", "F16", "BF16"):
                if token in upper:
                    quant = token
                    break
            files.append({"path": path.name, "size": path.stat().st_size,
                          "quant": quant})
        if not files or not isinstance(hardware, dict):
            return None
        report = estimate_fit(files, context_size=context_size, hardware=hardware)
        raw_verdict = str(report.get("verdict") or "unknown").lower()
        recommendation = str(report.get("recommendation") or "").lower()
        if raw_verdict in {"runs", "runs_with_gpu_offload"}:
            verdict = "TIGHT" if recommendation == "tight" else "SAFE"
        elif raw_verdict in {"insufficient_ram", "insufficient_storage",
                             "unsupported"} or recommendation in {
                                 "not recommended", "unsupported"}:
            verdict = "UNSAFE"
        else:
            verdict = "UNKNOWN"
        reasons = [str(item) for item in (report.get("reasons") or []) if item]
        if report.get("full_gpu_offload"):
            reasons.append("Full GPU offload is possible with the reported VRAM.")
        elif report.get("partial_gpu_offload"):
            reasons.append("Partial GPU offload is possible with the reported VRAM.")
        evidence = "; ".join(reasons) or str(report.get("note") or "")
        return {
            "verdict": verdict,
            "raw_verdict": raw_verdict,
            "recommendation": report.get("recommendation"),
            "required_mib": report.get("estimated_ram_mib"),
            "available_mib": (hardware.get("ram") or {}).get("available_mib"),
            "total_mib": (hardware.get("ram") or {}).get("total_mib"),
            "kv_cache_mib": report.get("estimated_kv_cache_mib"),
            "gpu_vram_mib": report.get("gpu_vram_mib"),
            "evidence": evidence,
            "estimated": True,
        }
    except Exception:
        return None


def _make_choice(**values: Any) -> Dict[str, Any]:
    base = {
        "id": "", "name": "", "provider": "", "kind": "local",
        "source": "Local", "roles": ["chat"], "capabilities": [],
        "context_length": None, "context_source": "unknown",
        "state": "unavailable", "ready": False, "available": False,
        "state_label": "", "reason": "", "latency_ms": None,
        "tokens_per_sec": None, "cost": "Free (local)",
        "privacy": "Stays on this device", "fit": None,
        "local_path": "", "endpoint": "", "model_ref": "",
        "quant": "", "is_local": True, "selected_global": False,
        "selected_chat": False, "selection": {},
        "size_bytes": None, "error": "",
    }
    base.update(values)
    base["state_label"] = base.get("state_label") or _STATE_LABELS.get(
        base["state"], str(base["state"]).replace("_", " ").title())
    base["ready"] = base["state"] == "ready"
    base["available"] = base["state"] in {"ready", "loading", "downloading",
                                          "installed", "stopped"}
    base["is_local"] = base["kind"] == "local"
    if not base["capabilities"]:
        base["capabilities"] = list(base["roles"])
    base["priority"] = _STATE_PRIORITY.get(base["state"], 9)
    return base


def _selection_record(choice: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": choice.get("id", ""),
        "model_id": choice.get("model_id", ""),
        "name": choice.get("name", ""),
        "provider": choice.get("provider", ""),
        "kind": choice.get("kind", "local"),
        "source": choice.get("source", ""),
        "model_ref": choice.get("model_ref", ""),
        "endpoint": choice.get("endpoint", ""),
        "role": (choice.get("roles") or ["chat"])[0],
        "state_at_selection": choice.get("state", ""),
        "selected_at": time.time(),
    }


def gather_model_choices(settings: Optional[Dict[str, Any]] = None, *,
                         conversation: Optional[Dict[str, Any]] = None,
                         storage_base: Optional[Path | str] = None,
                         engine_client: Any = None,
                         hardware: Optional[Dict[str, Any]] = None,
                         server_models: Optional[List[str]] = None,
                         linked_manifest: Optional[Path | str] = None,
                         selection_path: Optional[Path | str] = None,
                         probe_server: bool = True,
                         probe_engine: bool = True) -> List[Dict[str, Any]]:
    """Build the unified, honest model list from all configured sources."""
    settings = dict(settings or {})
    base = Path(storage_base) if storage_base is not None else resolve_models_dir(settings)
    if hardware is None and probe_engine:
        try:
            from src.core.hardware import detect_hardware
            hardware = detect_hardware(base)
        except Exception:
            hardware = None
    server_endpoint = (f"http://{settings.get('server_host', '127.0.0.1')}:"
                       f"{settings.get('server_port', 8081)}")
    if server_models is None and probe_server:
        server_models, server_endpoint = _probe_local_server(settings)

    engine_models: List[Dict[str, Any]] = []
    if probe_engine:
        try:
            if engine_client is None:
                from src.core.talven_engine import TalvenEngineClient
                engine_client = TalvenEngineClient()
            status = engine_client.status()
            if isinstance(status, dict) and status.get("ok"):
                state = status.get("state") or {}
                engine_models = [item for item in state.get("models", [])
                                 if isinstance(item, dict)]
        except Exception:
            engine_models = []

    library_entries: List[Dict[str, Any]] = []
    saved_selection: Optional[Dict[str, Any]] = None
    try:
        from src.core.model_install import (
            DEFAULT_SELECTION_FILE, library_usage, read_selection,
        )
        usage = library_usage(base)
        library_entries = list((usage or {}).get("models") or [])
        saved_selection = read_selection(
            selection_path if selection_path is not None else DEFAULT_SELECTION_FILE)
    except Exception:
        saved_selection = None

    default_selection: Optional[Dict[str, Any]] = None
    if isinstance(saved_selection, dict):
        default_selection = saved_selection
    if isinstance(settings.get("default_model"), dict) and settings["default_model"]:
        default_selection = settings["default_model"]

    chat_selection: Optional[Dict[str, Any]] = None
    if isinstance(conversation, dict) and isinstance(
            conversation.get("model_selection"), dict):
        chat_selection = conversation["model_selection"]
    elif isinstance(settings.get("_active_chat_model"), dict):
        chat_selection = settings["_active_chat_model"]

    choices: List[Dict[str, Any]] = []
    seen_ids = set()

    def add(choice: Dict[str, Any]) -> None:
        if not choice.get("id") or choice["id"] in seen_ids:
            return
        seen_ids.add(choice["id"])
        choices.append(choice)

    server_list = [str(item) for item in (server_models or [])]

    # -- installed local library ------------------------------------------
    for entry in library_entries:
        model_id = str(entry.get("model_id") or entry.get("name") or "")
        if not model_id:
            continue
        name = str(entry.get("name") or model_id)
        directory = Path(str(entry.get("path") or ""))
        partial = int(entry.get("partial_bytes") or 0)
        role_matches = [item for item in engine_models
                        if _match_ref(str(item.get("model_ref") or ""), model_id)]
        match_role = next((item for item in role_matches
                           if item.get("state") in {"ready", "loading", "failed"}),
                          None)
        loaded_by_server = any(_match_ref(item, model_id) or
                               _match_ref(item, name) for item in server_list)
        state = "installed"
        reason = "Installed in the model library; not loaded yet."
        endpoint = ""
        context_size = None
        if partial > 0:
            state = "downloading"
            reason = "A download is in progress or was interrupted."
        if match_role is not None:
            state = str(match_role.get("state") or "installed")
            if state == "ready":
                endpoint = str(match_role.get("endpoint") or "")
                reason = "Loaded and ready in the Talven engine."
            elif state == "loading":
                reason = "The engine is loading this model."
            elif state == "failed":
                reason = str(match_role.get("detail") or "The model failed to load.")
            context_size = match_role.get("context_size")
        elif loaded_by_server:
            state = "ready"
            endpoint = server_endpoint
            reason = "Served by the running local llama.cpp endpoint."
        if state in {"installed", "downloading"} and server_list:
            if not any(_match_ref(item, model_id) or _match_ref(item, name)
                       for item in server_list):
                if state == "installed":
                    reason = ("Installed in the model library; not served by the "
                              "current local llama.cpp endpoint yet.")
        roles = _role_hints(name)
        for role_record in role_matches:
            role = str(role_record.get("role") or "").strip().lower()
            if role and role not in roles and role != "model":
                roles.append(role)
            for hint in _role_hints(str(role_record.get("label") or "")):
                if hint not in roles:
                    roles.append(hint)
        if not roles:
            roles = ["chat"]
        fit = _installed_fit(directory, hardware,
                             context_size) if directory.is_dir() else None
        if fit is None and match_role is not None:
            fit = _hardware_fit_summary(
                int(match_role.get("estimated_ram_mib") or 0) or None, hardware)
        if fit is None:
            fit = _hardware_fit_summary(None, hardware)
        add(_make_choice(
            id=f"local:{model_id}", model_id=model_id,
            name=_short_name(name), provider="Local model library",
            kind="local", source="Installed local", roles=roles,
            capabilities=roles + ["local"],
            context_length=context_size or None,
            context_source=("engine role" if context_size else "unknown"),
            state=state, reason=reason, fit=fit,
            local_path=str(directory), endpoint=endpoint,
            model_ref=model_id, quant=str(entry.get("quant") or ""),
            size_bytes=int(entry.get("total_bytes") or 0) or None,
            selection=None))

    # -- linked legacy paths ----------------------------------------------
    try:
        linked = read_linked_models(linked_manifest or LINKED_MODELS_FILE)
    except Exception:
        linked = []
    for entry in linked:
        model_id = str(entry.get("model_id") or "")
        if not model_id:
            continue
        exists = bool(entry.get("exists")) and bool(entry.get("gguf"))
        state = "installed" if exists else "unavailable"
        roles = _role_hints(str(entry.get("name") or model_id))
        add(_make_choice(
            id=f"linked:{model_id}", model_id=model_id,
            name=_short_name(str(entry.get("name") or model_id)),
            provider="Linked local file", kind="local",
            source="Migrated local path", roles=roles,
            capabilities=roles + ["local"],
            state=state,
            reason=("Migrated from a legacy manual path; file is present."
                    if exists else
                    "Migrated legacy path, but the file is missing or is not GGUF."),
            fit=_hardware_fit_summary(None, hardware),
            local_path=str(entry.get("path") or ""),
            model_ref=str(entry.get("path") or ""), linked=True,
            size_bytes=entry.get("size")))

    # -- engine roles ------------------------------------------------------
    for record in engine_models:
        record_id = str(record.get("id") or "")
        if not record_id:
            continue
        model_ref = str(record.get("model_ref") or "")
        role = str(record.get("role") or "model")
        engine_state = str(record.get("state") or "stopped")
        matched_library = next((item for item in library_entries
                                if _match_ref(model_ref,
                                              str(item.get("model_id") or ""))),
                               None)
        if matched_library is not None:
            # Already represented (and role-merged) by the installed-library
            # card above; a second card for the same weights would be noise.
            continue
        installed = bool(model_ref and Path(model_ref).is_file())
        if engine_state == "ready":
            state, reason = "ready", "Engine reports this role ready."
        elif engine_state == "loading":
            state, reason = "loading", "Engine is starting this role."
        elif engine_state == "failed":
            state, reason = "failed", str(record.get("detail") or "Start failed.")
        elif installed:
            state, reason = "installed", (
                "Role is configured and the model is installed; not loaded.")
        else:
            state, reason = "not_installed", (
                "Role is configured in the engine, but the model is not "
                "installed in the library.")
        if role == "coding":
            roles = ["coding", "chat"]
        elif role == "reasoning":
            roles = ["reasoning"]
        elif role == "vision":
            roles = ["vision"]
        elif role == "image_generation":
            roles = ["image_generation"]
        else:
            roles = [role]
        required = int(record.get("estimated_ram_mib") or 0) or None
        fit = _hardware_fit_summary(required, hardware)
        if matched_library is not None:
            directory = Path(str(matched_library.get("path") or ""))
            detailed = _installed_fit(directory, hardware,
                                      record.get("context_size")) if directory.is_dir() else None
            if detailed:
                fit = detailed
        add(_make_choice(
            id=f"engine:{record_id}", model_id=model_ref or record_id,
            engine_id=record_id,
            name=_short_name(str(record.get("label") or record_id)),
            provider="Talven engine", kind="local", source="Engine role",
            roles=roles, capabilities=roles + ["local", "engine-managed"],
            context_length=record.get("context_size") or None,
            context_source="engine role configuration",
            state=state, reason=reason, fit=fit,
            endpoint=str(record.get("endpoint") or ""), model_ref=model_ref,
            estimated_ram_mib=required,
            local_path=str(matched_library.get("path")) if matched_library else "",
            size_bytes=(matched_library or {}).get("total_bytes")))

    # -- current local server model (always visible) -----------------------
    repo = str(settings.get("model_repo") or "").strip()
    if repo and not Path(repo).is_file():
        already = any(_match_ref(repo, str(choice.get("model_ref") or ""))
                      or _match_ref(repo, str(choice.get("id") or ""))
                      for choice in choices)
        if not already:
            served = bool(server_list and any(
                _match_ref(item, repo) for item in server_list))
            if served:
                state = "ready"
                reason = "Currently served by the local llama.cpp endpoint."
            elif server_list:
                state = "unavailable"
                reason = "Local server is reachable but does not list this model."
            else:
                state = "unavailable"
                reason = ("Configured local server model; the endpoint did not "
                          "respond and the file is not in the managed library.")
            roles = _role_hints(repo)
            add(_make_choice(
                id=f"local-server:{repo}", model_id=repo,
                name=_short_name(repo.split("/")[-1].split(":")[0]),
                provider="Local llama.cpp server", kind="local",
                source="Local server configuration", roles=roles,
                capabilities=roles + ["local"],
                context_length=int(settings.get("ctx_size") or 0) or None,
                context_source="local server configuration",
                state=state, reason=reason,
                fit=_hardware_fit_summary(None, hardware),
                endpoint=server_endpoint if served else "", model_ref=repo,
                latency_ms=None, tokens_per_sec=None))

    # -- configured remote/API models -------------------------------------
    cloud_provider = str(settings.get("cloud_provider", "None") or "None").strip()
    if cloud_provider and cloud_provider.lower() != "none":
        model_name = str(settings.get("cloud_model") or "").strip() or \
            DEFAULT_REMOTE_MODELS.get(cloud_provider, "")
        api_key = str(settings.get("cloud_api_key") or "").strip()
        configured = bool(model_name and api_key)
        state = "ready" if configured else "unavailable"
        reason = ("Configured cloud model. Prompts are sent to the provider."
                  if configured else
                  "Cloud provider is selected but the API key or model is missing.")
        add(_make_choice(
            id=f"remote:{cloud_provider.lower()}:{model_name or 'default'}",
            model_id=model_name,
            name=_short_name(f"{cloud_provider} \u00b7 {model_name or 'default'}"),
            provider=cloud_provider, kind="remote", source="Configured remote",
            roles=["chat", "reasoning"],
            capabilities=["chat", "reasoning", "remote"],
            context_length=None, context_source="provider default (not fetched)",
            state=state, reason=reason, cost="Metered API \u2014 price not tracked locally",
            privacy=f"Sends prompts and project context to {cloud_provider} (remote)",
            fit=_hardware_fit_summary(None, hardware),
            endpoint="", model_ref=model_name))

    if not chat_selection and isinstance(settings.get("_active_chat_model"), dict):
        chat_selection = settings["_active_chat_model"]

    for choice in choices:
        choice["selection"] = _selection_record(choice)
        if _selection_matches(default_selection, choice):
            choice["selected_global"] = True
        if _selection_matches(chat_selection, choice):
            choice["selected_chat"] = True

    choices.sort(key=lambda item: (item["priority"], not item["is_local"],
                                   item["name"].casefold(), item["id"]))
    return choices


def selection_record(choice: Dict[str, Any]) -> Dict[str, Any]:
    return dict(choice.get("selection") or _selection_record(choice))


def find_choice(choices: List[Dict[str, Any]],
                selection: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(selection, dict):
        return None
    wanted_id = str(selection.get("id") or "")
    if wanted_id:
        for choice in choices:
            if choice.get("id") == wanted_id:
                return choice
    for choice in choices:
        if _selection_matches(selection, choice):
            return choice
    return None


def conversation_selection(conversation: Optional[Dict[str, Any]],
                           settings: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Per-chat choice wins; otherwise the saved global default applies."""
    if isinstance(conversation, dict) and isinstance(
            conversation.get("model_selection"), dict) and conversation["model_selection"]:
        return conversation["model_selection"]
    if isinstance(settings, dict) and isinstance(settings.get("default_model"), dict) \
            and settings["default_model"]:
        return settings["default_model"]
    try:
        from src.core.model_install import read_selection
        saved = read_selection()
        if isinstance(saved, dict):
            return saved
    except Exception:
        pass
    return None


def set_default_model(settings: Dict[str, Any], choice: Dict[str, Any]) -> Dict[str, Any]:
    record = selection_record(choice)
    settings["default_model"] = record
    return record


def clear_default_model(settings: Dict[str, Any]) -> None:
    if isinstance(settings, dict):
        settings.pop("default_model", None)


def set_conversation_model(conversation: Dict[str, Any], choice: Optional[Dict[str, Any]],
                           *, pending: bool = False) -> Dict[str, Any]:
    key = "pending_model_selection" if pending else "model_selection"
    if choice is None:
        conversation.pop(key, None)
        conversation["updated"] = time.time()
        return {}
    record = selection_record(choice)
    conversation[key] = record
    conversation["updated"] = time.time()
    return record


def apply_pending_model_switch(conversation: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pending = conversation.pop("pending_model_selection", None)
    if not isinstance(pending, dict):
        return None
    conversation["model_selection"] = pending
    conversation["updated"] = time.time()
    return pending


def describe_choice(choice: Optional[Dict[str, Any]]) -> str:
    if not isinstance(choice, dict):
        return "No model selected"
    label = str(choice.get("name") or choice.get("model_id") or "Model")
    if choice.get("kind") == "remote" or (choice.get("selection") or {}).get("kind") == "remote":
        kind = "Remote"
    else:
        kind = "Local"
    return f"{label} \u00b7 {kind}"
