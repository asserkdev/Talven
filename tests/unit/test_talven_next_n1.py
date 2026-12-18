"""Section 20.1-20.4 (Milestone N1) acceptance tests for Talven Next.

Covers the unified model chooser, per-chat vs global model selection,
in-use-safe model storage location + legacy migration, Developer Mode
structured diagnostics + redacted support bundle, and the searchable
grouped Settings control centre.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _gguf(path: Path, size: int = 4096, marker: bytes = b"GGUF") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = marker + b"\x00" * max(0, size - len(marker))
    path.write_bytes(payload)
    return path


def _hardware(total=16000, available=10000, free=100000):
    return {
        "ram": {"total_mib": total, "available_mib": available},
        "storage": {"free_mib": free},
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "gpus": [],
        "runtime": {"cpu": True},
    }


class _EngineStub:
    def __init__(self, models):
        self.models = models
        self.calls = 0

    def status(self, timeout=4):
        self.calls += 1
        return {"ok": True, "state": {"models": list(self.models)}}


def _choice(model_id: str, name: str, **extra):
    data = {
        "id": f"local:{model_id}", "model_id": model_id, "name": name,
        "provider": "Local model library", "kind": "local",
        "source": "Installed local", "roles": ["chat", "coding"],
        "capabilities": ["chat", "coding", "local"],
        "context_length": 32768, "context_source": "engine role",
        "state": "ready", "state_label": "Ready", "ready": True,
        "available": True, "reason": "Loaded and ready in the Talven engine.",
        "latency_ms": None, "tokens_per_sec": None,
        "cost": "Free (local)", "privacy": "Stays on this device",
        "fit": {"verdict": "SAFE", "evidence": "Fits available RAM"},
        "local_path": "", "endpoint": "http://127.0.0.1:9999",
        "model_ref": model_id, "quant": "Q4_K_M", "is_local": True,
        "selected_global": False, "selected_chat": False, "selection": {},
        "size_bytes": 4096,
    }
    data.update(extra)
    data["selection"] = {
        "id": data["id"], "model_id": data["model_id"], "name": data["name"],
        "provider": data["provider"], "kind": data["kind"],
        "source": data["source"], "model_ref": data["model_ref"],
        "endpoint": data["endpoint"], "role": "chat",
        "state_at_selection": data["state"], "selected_at": 1.0,
    }
    return data


# ---------------------------------------------------------------------------
# Core: unified model registry, honest metadata and independent selections
# ---------------------------------------------------------------------------

def test_gather_model_choices_unifies_sources_with_honest_fields(tmp_path):
    from src.core.model_selection import (
        conversation_selection, gather_model_choices, set_conversation_model,
        set_default_model,
    )
    from src.core.model_storage import register_linked_model

    base = tmp_path / "library"
    _gguf(base / "Qwen/Qwen3-4B-GGUF/qwen3-4b-q4_k_m.gguf")
    (base / "org/partial").mkdir(parents=True, exist_ok=True)
    (base / "org/partial/model-Q4_K_M.gguf.part").write_bytes(b"partial")

    legacy_file = _gguf(tmp_path / "legacy/Llama-3.2-3B-Instruct-Q4_K_M.gguf")
    linked_path = tmp_path / "linked_models.json"
    valid_linked = register_linked_model(
        "model_path", legacy_file, manifest_path=linked_path)
    missing_linked = register_linked_model(
        "manual_model_path", tmp_path / "legacy/gone.gguf",
        manifest_path=linked_path)

    engine = _EngineStub([
        {"id": "coding", "label": "Qwen3 Coder", "role": "coding",
         "model_ref": "Qwen/Qwen3-4B-GGUF", "state": "ready",
         "endpoint": "http://127.0.0.1:9999/v1", "context_size": 32768,
         "estimated_ram_mib": 3000},
        {"id": "reasoning", "label": "Phi-4 Reasoning", "role": "reasoning",
         "model_ref": str(tmp_path / "missing/phi-4-Q4_K_M.gguf"),
         "state": "stopped", "context_size": 16384,
         "estimated_ram_mib": 14000},
    ])
    repo = "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m"
    settings = {
        "cloud_provider": "OpenAI", "cloud_api_key": "sk-testkey12345678",
        "cloud_model": "gpt-4o-mini", "model_repo": repo,
        "ctx_size": 4096, "server_host": "127.0.0.1", "server_port": 9999,
    }
    selection_path = tmp_path / "selection.json"
    kwargs = dict(
        storage_base=base, engine_client=engine, hardware=_hardware(),
        linked_manifest=linked_path, selection_path=selection_path,
        server_models=[repo], probe_server=False,
    )
    conversation = {"id": "c1", "draft": "unsent draft text", "messages": []}
    choices = gather_model_choices(settings, conversation=conversation, **kwargs)
    by_id = {item["id"]: item for item in choices}

    # Installed library + matching engine role are merged, not duplicated.
    assert "engine:coding" not in by_id
    local = by_id["local:Qwen/Qwen3-4B-GGUF"]
    assert local["state"] == "ready" and local["ready"] is True
    assert local["endpoint"] == "http://127.0.0.1:9999/v1"
    assert local["context_length"] == 32768
    # Roles from the engine record and name hints are merged onto the one card.
    assert "coding" in local["roles"] and "reasoning" not in local["roles"]
    assert local["fit"]["verdict"] in {"SAFE", "TIGHT"}
    assert local["fit"].get("estimated") is True
    assert local["fit"].get("evidence")
    assert local["latency_ms"] is None and local["tokens_per_sec"] is None
    assert local["cost"] == "Free (local)"
    assert "device" in local["privacy"].lower()
    assert local["kind"] == "local" and local["is_local"] is True

    # Interrupted download is visible and not mistaken for a ready model.
    partial = by_id["local:org/partial"]
    assert partial["state"] == "downloading"
    assert "download" in partial["reason"].lower()
    assert partial["fit"]["verdict"] == "UNKNOWN"

    # Legacy linked paths survive as choices; missing files stay unavailable.
    valid = by_id[f"linked:{valid_linked['model_id']}"]
    assert valid["state"] == "installed" and valid["is_local"] is True
    assert valid["source"] == "Migrated local path"
    missing = by_id[f"linked:{missing_linked['model_id']}"]
    assert missing["state"] == "unavailable"

    # Unmatched engine role is listed with its capability and fit evidence.
    reasoning = by_id["engine:reasoning"]
    assert reasoning["roles"] == ["reasoning"]
    assert reasoning["state"] == "not_installed"
    assert reasoning["context_length"] == 16384
    assert reasoning["fit"]["verdict"] == "UNSAFE"
    assert reasoning["fit"]["required_mib"] == 14000
    assert reasoning["fit"]["available_mib"] == 10000

    # Configured local server model is ready only because it is really listed.
    served = by_id[f"local-server:{repo}"]
    assert served["state"] == "ready"
    assert served["endpoint"] == "http://127.0.0.1:9999"
    assert served["context_length"] == 4096
    assert served["latency_ms"] is None and served["tokens_per_sec"] is None

    # Remote model is labelled remote with privacy/cost honesty and no fabricated
    # context/latency numbers.
    remote = by_id["remote:openai:gpt-4o-mini"]
    assert remote["kind"] == "remote" and remote["is_local"] is False
    assert remote["state"] == "ready"
    assert "Metered" in remote["cost"]
    assert "OpenAI" in remote["privacy"] and "remote" in remote["privacy"].lower()
    assert remote["context_length"] is None
    assert "not fetched" in remote["context_source"]
    assert remote["latency_ms"] is None and remote["tokens_per_sec"] is None
    assert remote["fit"]["verdict"] == "UNKNOWN"

    # Missing API key surfaces as unavailable, never as ready.
    no_key = dict(settings, cloud_api_key="")
    no_key_choices = gather_model_choices(no_key, conversation=conversation,
                                          **kwargs)
    no_key_remote = next(item for item in no_key_choices
                         if item["id"] == "remote:openai:gpt-4o-mini")
    assert no_key_remote["state"] == "unavailable"
    assert "API key" in no_key_remote["reason"]

    # Per-chat selection and the global default persist independently.
    remote_id = "remote:openai:gpt-4o-mini"
    linked_id = f"linked:{valid_linked['model_id']}"
    set_default_model(settings, by_id[linked_id])
    set_conversation_model(conversation, by_id[remote_id])
    assert settings["default_model"]["id"] == linked_id
    assert conversation["model_selection"]["id"] == remote_id
    assert conversation["draft"] == "unsent draft text"
    assert conversation_selection(conversation, settings)["id"] == remote_id
    assert conversation_selection({"id": "c2"}, settings)["id"] == linked_id

    flagged = gather_model_choices(settings, conversation=conversation, **kwargs)
    flags = {item["id"]: (item["selected_chat"], item["selected_global"])
             for item in flagged}
    assert flags[remote_id] == (True, False)
    assert flags[linked_id] == (False, True)
    assert flags["local:Qwen/Qwen3-4B-GGUF"] == (False, False)


def test_core_selection_helpers_and_default_untouched_by_chat_switch(tmp_path):
    from src.core.model_selection import (
        apply_pending_model_switch, clear_default_model, set_conversation_model,
        set_default_model,
    )
    first = _choice("a", "Model A")
    second = _choice("b", "Model B")
    settings = {}
    conversation = {"id": "c1", "draft": "keep"}
    set_default_model(settings, first)
    set_conversation_model(conversation, second, pending=True)
    assert "model_selection" not in conversation
    assert conversation["pending_model_selection"]["id"] == "local:b"
    assert settings["default_model"]["id"] == "local:a"
    applied = apply_pending_model_switch(conversation)
    assert applied["id"] == "local:b"
    assert conversation["model_selection"]["id"] == "local:b"
    assert "pending_model_selection" not in conversation
    assert settings["default_model"]["id"] == "local:a"
    clear_default_model(settings)
    assert "default_model" not in settings


# ---------------------------------------------------------------------------
# Storage: validation, migration, move with verification and rollback
# ---------------------------------------------------------------------------

def test_storage_location_validation_rejects_unsafe_and_nested_paths(tmp_path):
    from src.core.model_storage import resolve_models_dir, validate_storage_location
    src = tmp_path / "library"
    src.mkdir()
    good = tmp_path / "new-library"
    good.mkdir()
    result = validate_storage_location(good, source=src)
    assert result["ok"] is True and result["path"] == str(good.resolve())
    assert result["free_mib"] is not None and result["unchanged"] is False

    same = validate_storage_location(src, source=src)
    assert same["ok"] is True and same["unchanged"] is True

    inside = validate_storage_location(src / "nested", source=src)
    assert inside["ok"] is False and "inside" in inside["error"]
    parent = validate_storage_location(tmp_path, source=src)
    assert parent["ok"] is False and "parent" in parent["error"]

    file_path = tmp_path / "not-a-folder.txt"
    file_path.write_text("x", encoding="utf-8")
    as_file = validate_storage_location(file_path, source=src)
    assert as_file["ok"] is False and "file" in as_file["error"].lower()

    empty = validate_storage_location("", source=src)
    assert empty["ok"] is False

    if os.name == "nt":
        system = validate_storage_location(
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "TalvenModels",
            source=src)
        assert system["ok"] is False and "Windows system" in system["error"]

    settings = {"model_storage_dir": str(tmp_path / "custom")}
    assert resolve_models_dir(settings) == (tmp_path / "custom").resolve()
    previous = os.environ.get("TALVEN_MODELS_DIR")
    os.environ["TALVEN_MODELS_DIR"] = str(tmp_path / "override")
    try:
        assert resolve_models_dir(settings) == (tmp_path / "override").resolve()
    finally:
        if previous is None:
            os.environ.pop("TALVEN_MODELS_DIR", None)
        else:
            os.environ["TALVEN_MODELS_DIR"] = previous


def test_legacy_model_settings_migrate_without_moving_or_deleting(tmp_path):
    from src.core.model_storage import (
        migrate_legacy_model_settings, read_linked_models,
    )
    legacy_file = _gguf(tmp_path / "legacy/manual-model-Q4_K_M.gguf")
    repo_file = _gguf(tmp_path / "legacy/repo-model-Q4_K_M.gguf")
    original = legacy_file.read_bytes()
    manifest = tmp_path / "linked_models.json"
    settings = {
        "model_path": str(legacy_file),
        "local_model_path": str(tmp_path / "legacy/missing.gguf"),
        "model_repo": str(repo_file),
        "manual_model_path": "",
    }
    result = migrate_legacy_model_settings(settings, linked_path=manifest)
    assert result["changed"] is True
    assert len(result["migrated"]) == 3
    assert "model_path" not in settings
    assert "local_model_path" not in settings
    # model_repo stays for runtime compatibility even when it was a legacy path.
    assert settings["model_repo"] == str(repo_file)
    assert legacy_file.exists() and legacy_file.read_bytes() == original
    assert repo_file.exists()
    records = read_linked_models(manifest)
    assert len(records) == 3
    statuses = {item["original_path"]: item["status"] for item in records}
    assert statuses[str(legacy_file)] == "registered"
    assert statuses[str(repo_file)] == "registered"
    assert statuses[str(tmp_path / "legacy/missing.gguf")] == "missing"
    assert settings["model_storage_migration"]["version"] == 1
    assert len(settings["model_storage_migration"]["migrated"]) == 3
    assert any("without moving" in note for note in result["notes"])
    assert any("missing" in note for note in result["notes"])

    # Re-running is idempotent: no duplicate manifest entries or migration rows.
    before = manifest.read_text(encoding="utf-8")
    again = migrate_legacy_model_settings(settings, linked_path=manifest)
    assert again["changed"] is False
    assert again["migrated"] == []
    assert manifest.read_text(encoding="utf-8") == before
    assert len(settings["model_storage_migration"]["migrated"]) == 3

    # Non-path model repos are left completely untouched and not migrated.
    plain = {"model_repo": "Qwen/Qwen3-4B-GGUF:q4_k_m"}
    plain_result = migrate_legacy_model_settings(
        plain, linked_path=tmp_path / "plain-linked.json")
    assert plain_result["migrated"] == []
    assert plain["model_repo"] == "Qwen/Qwen3-4B-GGUF:q4_k_m"
    assert not (tmp_path / "plain-linked.json").exists()


def test_move_library_verifies_updates_selection_and_refuses_unsafe_moves(
        tmp_path, monkeypatch):
    import src.core.model_storage as storage
    from src.core.model_storage import move_library

    src = tmp_path / "library"
    dst = tmp_path / "moved"
    model_file = _gguf(src / "org/model/model-Q4_K_M.gguf", size=8192)
    original = model_file.read_bytes()
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({
        "model_id": "org/model",
        "model_path": str(src / "org/model"),
        "model_dir": str(src / "org/model"),
    }), encoding="utf-8")

    # A partial download blocks the move before anything is touched.
    part = src / "org/other/model.gguf.part"
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"partial")
    blocked = move_library(dst, source=src, selection_path=selection)
    assert blocked["ok"] is False
    assert "download" in blocked["error"].lower()
    assert model_file.exists() and not dst.exists()
    part.unlink()
    part.parent.rmdir()

    # A loaded/loading model blocks the move.
    active_engine = _EngineStub([
        {"id": "coding", "state": "loading", "model_ref": "org/model",
         "pid": 1234},
    ])
    active = move_library(dst, source=src, selection_path=selection,
                          engine=active_engine)
    assert active["ok"] is False
    assert "loaded or loading" in active["error"].lower()
    assert model_file.exists() and not dst.exists()

    # A conflicting destination entry blocks the move.
    dst.mkdir()
    (dst / "org").mkdir()
    conflict = move_library(dst, source=src, selection_path=selection,
                            engine=_EngineStub([]))
    assert conflict["ok"] is False and "already contains" in conflict["error"]
    (dst / "org").rmdir()

    # Failure during post-move verification rolls every moved entry back.
    real_inventory = storage._inventory

    def corrupt_destination(root):
        report = real_inventory(root)
        if Path(root).resolve() == dst.resolve():
            for key in list(report):
                report[key] = dict(report[key], size=report[key]["size"] + 1)
        return report

    monkeypatch.setattr(storage, "_inventory", corrupt_destination)
    failed = move_library(dst, source=src, selection_path=selection,
                          engine=_EngineStub([]))
    monkeypatch.setattr(storage, "_inventory", real_inventory)
    assert failed["ok"] is False and failed.get("rolled_back") is True
    assert "verification failed" in failed["error"]
    assert model_file.exists() and model_file.read_bytes() == original
    assert not any(dst.iterdir()) if dst.exists() else True
    assert json.loads(selection.read_text(encoding="utf-8"))["model_path"] == str(
        src / "org/model")

    # Successful move: files verified, source cleared, selection record updated.
    stages = []
    moved = move_library(dst, source=src, selection_path=selection,
                         engine=_EngineStub([]),
                         progress=lambda stage, message: stages.append(stage))
    assert moved["ok"] is True and moved["verified"] is True
    assert moved["files"] == 1 and moved["moved"] == ["org"]
    target = dst / "org/model/model-Q4_K_M.gguf"
    assert target.exists() and target.read_bytes() == original
    assert not any(src.iterdir())
    assert "verifying" in stages and stages[-1] == "done"
    updated = json.loads(selection.read_text(encoding="utf-8"))
    assert updated["model_path"] == str(dst / "org/model")
    assert updated["model_dir"] == str(dst / "org/model")


# ---------------------------------------------------------------------------
# Developer Mode diagnostics and support bundles
# ---------------------------------------------------------------------------

def test_diagnostics_developer_mode_off_records_only_minimal_redacted_fatal(
        tmp_path):
    from src.core.diagnostics import DiagnosticStore
    store = DiagnosticStore(tmp_path / "logs", developer_mode=False)
    secret = "sk-supersecret123456789"
    result = store.record(
        "model_runtime", "load_failed",
        f"Failed with api_key={secret} password=hunter2",
        severity="ERROR", model_id="private-model", conversation_id="c1",
        tool="terminal", details={"prompt": "private user prompt"})
    assert result is None
    assert not store.diagnostics_path.exists()
    assert not store.fatal_path.exists()

    # Warnings/info are also dropped while Developer Mode is off.
    assert store.record("gui", "clicked", "clicked", severity="WARNING") is None

    class Boom(RuntimeError):
        pass

    try:
        raise Boom(f"boom Bearer abcdef1234567890 api_key={secret}")
    except Boom:
        fatal = store.record("errors", "uncaught", "application crashed",
                             severity="CRITICAL", exc_info=True,
                             conversation_id="c1", details={"prompt": "private"})
    assert fatal is not None
    assert not store.diagnostics_path.exists()
    assert store.fatal_path.exists()
    raw_text = store.fatal_path.read_text(encoding="utf-8")
    assert secret not in raw_text
    assert "abcdef1234567890" not in raw_text
    assert "private user prompt" not in raw_text
    assert "hunter2" not in raw_text
    # Minimal shape: no rich identifiers/details/exceptions stacks when off.
    for forbidden in ("conversation_id", "model_id", "details", "tool"):
        assert forbidden not in fatal
    assert set(fatal.get("exception", {})) <= {"type", "message"}
    assert "stack" not in fatal.get("exception", {})
    assert fatal["severity"] == "CRITICAL"

    # Sanitized fatal survives even when message itself contains a secret.
    cleaned = store.record("errors", "fatal_msg", f"token={secret}",
                           severity="CRITICAL")
    stored = store.fatal_path.read_text(encoding="utf-8")
    assert cleaned is not None and secret not in stored

    # Reconfigure to Developer Mode ON: rich structured records with IDs.
    store.configure(developer_mode=True, level="INFO")
    from src.core.diagnostics import correlation_scope
    with correlation_scope("corr-abc123", conversation_id="conv-1",
                           run_id="run-1", task_id="task-1"):
        info = store.record(
            "gui", "model_selected", "Selected model with "
            f"{secret} and Authorization: Bearer zzzzzzzzzzzz",
            severity="INFO", operation_id="op-1", model_id="model-1",
            tool="Model", duration_ms=12.5,
            details={"api_key": secret, "nested": {"password": "hunter2"},
                     "safe": "visible"})
    assert info is not None
    assert store.diagnostics_path.exists()
    diag_text = store.diagnostics_path.read_text(encoding="utf-8")
    for leaked in (secret, "zzzzzzzzzzzz", "hunter2"):
        assert leaked not in diag_text
    records = store.recent(limit=20)
    info_record = next(item for item in records if item["event"] == "model_selected")
    assert info_record["correlation_id"] == "corr-abc123"
    assert info_record["conversation_id"] == "conv-1"
    assert info_record["run_id"] == "run-1"
    assert info_record["task_id"] == "task-1"
    assert info_record["operation_id"] == "op-1"
    assert info_record["model_id"] == "model-1"
    assert info_record["tool"] == "Model"
    assert info_record["duration_ms"] == 12.5
    assert info_record["details"]["api_key"] == "[REDACTED]"
    assert info_record["details"]["nested"]["password"] == "[REDACTED]"
    assert info_record["details"]["safe"] == "visible"
    assert "[REDACTED]" in info_record["message"]
    # Fatal is also duplicated into diagnostics.jsonl when Developer Mode is on.
    assert any(item["event"] == "fatal_msg" for item in records)

    # Level filter: INFO/WARNING dropped at ERROR threshold, errors kept.
    store.configure(level="ERROR")
    assert store.record("gui", "noise", "ignored", severity="INFO") is None
    assert store.record("gui", "warn", "ignored", severity="WARNING") is None
    kept = store.record("gui", "kept", "kept error", severity="ERROR")
    assert kept is not None
    assert store.recent(limit=20, severity="ERROR")
    assert any(item["event"] == "kept" for item in store.recent(limit=50))


def test_diagnostics_rotation_bundle_redaction_and_exception_hooks(
        tmp_path, monkeypatch):
    from src.core import diagnostics
    from src.core.diagnostics import DiagnosticStore, install_exception_hooks
    store = DiagnosticStore(tmp_path / "logs", developer_mode=True,
                            max_bytes=64 * 1024, max_files=3)
    for index in range(40):
        assert store.record(
            "engine", "tick", f"event {index} " + "x" * 4000,
            severity="INFO", correlation_id=f"corr-{index}",
            details={"api_key": "sk-secret000000000"}) is not None
    names = sorted(path.name for path in store.log_dir.glob("diagnostics.jsonl*"))
    assert "diagnostics.jsonl" in names
    assert len(names) <= 3
    assert not (store.log_dir / "diagnostics.jsonl.3").exists()
    assert store.diagnostics_path.stat().st_size <= 64 * 1024
    records = store.read_all()
    assert len(records) >= 2
    assert store.recent(limit=5, search="corr-2")
    filtered = store.recent(limit=10, severity="INFO", subsystem="engine",
                            search="event 39")
    assert len(filtered) == 1 and filtered[0]["event"] == "tick"
    assert store.counts()["INFO"] == len(records)

    # Rust engine log is included and sanitized even for malformed/raw lines.
    store.rust_path.write_text(
        json.dumps({"severity": "ERROR", "event": "engine_request",
                    "error": "api_key=sk-rustsecret12345 failed"}) + "\n"
        + "raw line Authorization: Bearer rawtokenabcdef\n",
        encoding="utf-8")
    settings = {
        "theme": "Obsidian", "cloud_api_key": "sk-neverexport12345",
        "model_storage_dir": "C:\\Users\\PrivatePerson\\Models",
        "display_name": "Private Person", "developer_mode": True,
    }
    preview = store.preview_bundle(settings=settings, app_version="9.9.9")
    assert "Talven diagnostic support bundle preview" in preview
    for leaked in ("sk-neverexport12345", "PrivatePerson", "Private Person",
                   "sk-secret000000000", "sk-rustsecret12345",
                   "rawtokenabcdef"):
        assert leaked not in preview
    bundle = tmp_path / "bundle.zip"
    result = store.export_bundle(bundle, settings=settings, app_version="9.9.9")
    assert result["ok"] is True
    import zipfile
    with zipfile.ZipFile(bundle) as archive:
        names = set(archive.namelist())
        assert names == {"manifest.json", "config_structure.json",
                         "diagnostics.jsonl", "fatal.jsonl", "engine-rust.jsonl"}
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        assert manifest["app_version"] == "9.9.9"
        assert "redacted" in manifest["redaction"].lower()
        structure = json.loads(
            archive.read("config_structure.json").decode("utf-8"))
        assert structure["theme"] == "Obsidian"
        assert structure["cloud_api_key"] == "[REDACTED]"
        assert structure["display_name"] == {
            "__type__": "string", "length": len("Private Person")}
        combined = "\n".join(
            archive.read(name).decode("utf-8", "replace") for name in names)
        for leaked in ("sk-neverexport12345", "PrivatePerson", "Private Person",
                       "sk-secret000000000", "sk-rustsecret12345",
                       "rawtokenabcdef"):
            assert leaked not in combined

    # Uncaught exceptions install hooks that record a sanitized fatal entry.
    hook_store = DiagnosticStore(tmp_path / "hook-logs", developer_mode=False)
    monkeypatch.setattr(sys, "excepthook", lambda *args: None)
    previous_thread_hook = getattr(threading, "excepthook", None)
    install_exception_hooks(hook_store)
    try:
        try:
            raise ValueError(f"uncaught sk-hooksecret12345 password=hunter2")
        except ValueError:
            exc_type, exc_value, exc_tb = sys.exc_info()
        sys.excepthook(exc_type, exc_value, exc_tb)
    finally:
        sys.excepthook = sys.__excepthook__
        if previous_thread_hook is not None:
            threading.excepthook = previous_thread_hook
    hook_text = hook_store.fatal_path.read_text(encoding="utf-8")
    assert "uncaught_exception" in hook_text
    assert "sk-hooksecret12345" not in hook_text and "hunter2" not in hook_text
    assert not hook_store.diagnostics_path.exists()
    assert hook_store.recent(limit=5)[0]["severity"] == "CRITICAL"


def test_rust_engine_correlation_and_developer_mode_logging(
        tmp_path, monkeypatch):
    from src.core import diagnostics
    from src.core.talven_engine import TalvenEngineClient, discover_engine_binary
    if discover_engine_binary() is None:
        pytest.skip("talven-engine binary is not built")
    monkeypatch.setenv("TALVEN_ENGINE_CATALOG", str(tmp_path / "catalog.json"))
    monkeypatch.setenv("TALVEN_DEVELOPER_MODE", "1")
    previous_store = diagnostics._default_store
    monkeypatch.setattr(diagnostics, "_default_store", previous_store)
    from src.core.diagnostics import configure_diagnostics
    store = configure_diagnostics(log_dir=tmp_path / "py-logs", developer_mode=True,
                                  level="INFO")
    # configure_diagnostics points the Rust engine at the store's own log.
    log_file = store.rust_path
    assert os.environ.get("TALVEN_RUST_LOG_FILE") == str(log_file)
    client = TalvenEngineClient(discover_engine_binary())
    with diagnostics.correlation_scope("corr-py-rust-42"):
        response = client.request({
            "id": "desktop", "action": "ping", "protocol_version": 2,
            "params": {"correlation_id": "corr-py-rust-42"},
        })
    assert response.get("ok") is True
    text = log_file.read_text(encoding="utf-8")
    lines = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert lines and lines[-1]["correlation_id"] == "corr-py-rust-42"
    assert lines[-1]["event"] == "engine_request"
    assert lines[-1]["ok"] is True
    assert isinstance(lines[-1]["duration_ms"], (int, float))
    assert lines[-1]["duration_ms"] >= 0
    # Python side records the engine request with the same correlation id.
    py_path = Path(diagnostics.get_store().diagnostics_path)
    py_records = [json.loads(line) for line in
                  py_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    engine_records = [item for item in py_records
                      if item.get("event") == "engine_request"]
    assert engine_records and engine_records[-1]["correlation_id"] == "corr-py-rust-42"

    # Developer Mode off: successful requests are quiet, failures still logged.
    monkeypatch.setenv("TALVEN_DEVELOPER_MODE", "0")
    before = log_file.read_text(encoding="utf-8")
    client._call("ping")
    after_ok = log_file.read_text(encoding="utf-8")
    assert after_ok == before
    failure = client._call("definitely_not_a_real_action")
    assert failure.get("ok") is False
    after_fail = log_file.read_text(encoding="utf-8")
    assert after_fail != after_ok
    fail_line = json.loads(
        [line for line in after_fail.splitlines() if line.strip()][-1])
    assert fail_line["severity"] == "ERROR"
    assert fail_line["ok"] is False


# ---------------------------------------------------------------------------
# Model chooser dialog UI
# ---------------------------------------------------------------------------

class _DialogOwner:
    def __init__(self, choices):
        self.settings = {}
        self.active_conversation = {"id": "c1", "draft": "keep my draft"}
        self.choices = [dict(item) for item in choices]
        self.chat_actions = []
        self.default_actions = []

    def model_choices_snapshot(self):
        return [dict(item) for item in self.choices]

    def choose_model_for_chat(self, choice, dialog=None):
        self.chat_actions.append(dict(choice))
        return "applied"

    def choose_default_model(self, choice, dialog=None):
        self.default_actions.append(dict(choice))
        for item in self.choices:
            item["selected_global"] = item["id"] == choice["id"]
        return "applied"

    def show_toast(self, *args, **kwargs):
        pass


def test_model_chooser_dialog_search_filter_cards_and_actions(app):
    from PyQt6.QtWidgets import QPushButton
    from src.gui.ui.model_dialog import ModelChooserDialog
    choices = [
        _choice("a", "Qwen3-4B Coder",
                latency_ms=123.4, tokens_per_sec=42.0,
                selected_chat=True),
        _choice("b", "Llama Vision", provider="Local engine",
                state="failed", state_label="Failed", ready=False,
                available=False, reason="Load failed: out of memory",
                fit={"verdict": "UNSAFE", "evidence": "Needs more RAM"},
                roles=["vision", "chat"], capabilities=["vision", "chat"]),
        _choice("c", "Phi-4-mini", state="downloading",
                state_label="Downloading", ready=False, reason="Downloading 40%",
                fit={"verdict": "UNKNOWN", "evidence": ""}),
        _choice("gpt-4o-mini", "OpenAI - gpt-4o-mini",
                id="remote:openai:gpt-4o-mini", kind="remote",
                is_local=False, provider="OpenAI",
                source="Configured remote", state="ready", state_label="Ready",
                cost="Metered API - price not tracked locally",
                privacy="Sends prompts and project context to OpenAI (remote)",
                context_length=None, context_source="provider default (not fetched)",
                latency_ms=None, tokens_per_sec=None,
                fit={"verdict": "UNKNOWN", "evidence": ""},
                roles=["chat", "reasoning"],
                capabilities=["chat", "reasoning", "remote"],
                selected_global=True),
    ]
    owner = _DialogOwner(choices)
    dialog = ModelChooserDialog(owner, choices=owner.choices)
    try:
        assert len(dialog._cards) == 4
        assert "of 4 model(s) shown" in dialog.counts_label.text()
        first_text = "\n".join(
            label.text() for label in dialog._cards[0]["widget"].findChildren(
                type(dialog.counts_label)))
        assert "Local model library" in first_text
        assert "Installed local" in first_text
        assert "Context 32,768 tokens" in first_text
        assert "Hardware fit: SAFE" in first_text
        assert "Latency 123.4 ms (measured)" in first_text
        assert "Speed 42.0 tok/s (measured)" in first_text
        assert "Cost: Free (local)" in first_text
        assert "Stays on this device" in first_text
        assert "IN THIS CHAT" in first_text
        remote_card = next(card["widget"] for card in dialog._cards
                           if card["choice"]["kind"] == "remote")
        remote_text = "\n".join(
            label.text() for label in remote_card.findChildren(type(dialog.counts_label)))
        assert "REMOTE" in remote_text
        assert "GLOBAL DEFAULT" in remote_text
        assert "Metered API" in remote_text
        assert "OpenAI (remote)" in remote_text
        assert "Hardware fit: remote model" in remote_text
        assert "Context unknown" in remote_text
        assert "Latency" not in remote_text and "tok/s" not in remote_text

        # Search + filter combine over real fields.
        dialog.search_edit.setText("vision")
        assert [item["id"] for item in dialog.visible_choices()] == ["local:b"]
        assert len(dialog._cards) == 1
        dialog.search_edit.setText("")
        dialog.filter_combo.setCurrentIndex(dialog.filter_combo.findData("remote"))
        assert [item["id"] for item in dialog.visible_choices()] == [
            "remote:openai:gpt-4o-mini"]
        dialog.filter_combo.setCurrentIndex(dialog.filter_combo.findData("attention"))
        assert {item["id"] for item in dialog.visible_choices()} == {
            "local:b", "local:c"}
        dialog.filter_combo.setCurrentIndex(dialog.filter_combo.findData("ready"))
        assert [item["id"] for item in dialog.visible_choices()] == [
            "local:a", "remote:openai:gpt-4o-mini"]
        dialog.search_edit.setText("no-such-model")
        assert dialog.visible_choices() == []
        assert not dialog._cards
        dialog.search_edit.setText("")
        dialog.filter_combo.setCurrentIndex(dialog.filter_combo.findData("all"))
        assert len(dialog._cards) == 4

        # "Use in this chat" acts on per-chat selection only.
        first_card = dialog._cards[0]["widget"]
        use = next(button for button in first_card.findChildren(QPushButton)
                   if button.text() == "Use in this chat")
        use.click()
        assert owner.chat_actions and owner.chat_actions[0]["id"] == "local:a"
        assert owner.default_actions == []
        assert dialog.result() == dialog.DialogCode.Accepted
        assert owner.active_conversation["draft"] == "keep my draft"
    finally:
        dialog.close()

    # "Set as default" acts on global default only and keeps the dialog open.
    owner2 = _DialogOwner(choices)
    dialog2 = ModelChooserDialog(owner2, choices=owner2.choices,
                                 initial_mode="default")
    try:
        assert "default" in dialog2.windowTitle().lower()
        first_card = dialog2._cards[0]["widget"]
        set_default = next(
            button for button in first_card.findChildren(QPushButton)
            if button.text() == "Set as default")
        set_default.click()
        assert owner2.default_actions and owner2.default_actions[0]["id"] == "local:a"
        assert owner2.chat_actions == []
        assert any(card["choice"]["id"] == "local:a"
                   and card["choice"]["selected_global"] for card in dialog2._cards)
    finally:
        dialog2.close()


# ---------------------------------------------------------------------------
# Settings control centre
# ---------------------------------------------------------------------------

def _settings_dialog(monkeypatch, tmp_path, settings=None):
    import src.gui.main as m
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)
    return m.SettingsDialog(dict(settings or {})), m


def test_settings_groups_search_descriptions_and_developer_controls(
        app, monkeypatch, tmp_path):
    dialog, m = _settings_dialog(monkeypatch, tmp_path, {"display_name": "Alex"})
    try:
        assert not hasattr(dialog, "model_repo_edit")
        titles = [group["title"] for group in dialog._groups]
        for expected in (
                "General", "Appearance & Motion", "Chat & Composer",
                "Models & Storage", "Performance & Resources",
                "Context & Memory", "Agents & Autonomy",
                "Notifications & Quick Access", "Developer & Diagnostics",
                "Privacy & Security", "Updates & About"):
            assert expected in titles
        assert len(titles) >= 11
        assert not any("repository" in group["title"].lower()
                       or "manual" in group["title"].lower() for group in dialog._groups)

        # Every setting row carries a description and documented default;
        # fixed shortcut info rows are informational only.
        from PyQt6.QtWidgets import QLabel
        checked_rows = 0
        for group in dialog._groups:
            group_has_meta = False
            for entry in group["rows"]:
                assert entry["text"].strip()
                labels = entry["widget"].findChildren(QLabel)
                texts = " ".join(label.text() for label in labels)
                meta = [label.text() for label in labels
                        if label.objectName() == "SettingMeta"]
                if meta:
                    checked_rows += 1
                    group_has_meta = True
                    assert "Default:" in meta[0]
                    assert "Applies" in meta[0] or "Requires restart" in meta[0]
                if meta:
                    assert "SettingNote" in {
                        label.objectName() for label in labels}
                elif entry["widget"].objectName() != "SettingsEmpty":
                    # Non-setting rows (fixed shortcuts, data/erase/about
                    # actions) still carry visible descriptive text.
                    assert {"SettingLabel", "SettingNote", "Muted"} & {
                        label.objectName() for label in labels}
            if group["title"] not in {"Updates & About"}:
                assert group_has_meta
        assert checked_rows >= 30

        dialog.search_edit.setText("motion")
        app.processEvents()
        visible = [group["title"] for group in dialog._groups
                   if not group["frame"].isHidden()]
        assert visible == ["Appearance & Motion"]
        dialog.search_edit.setText("storage")
        app.processEvents()
        visible = [group["title"] for group in dialog._groups
                   if not group["frame"].isHidden()]
        assert visible == ["Models & Storage"]
        dialog.search_edit.setText("zzzz-no-such-setting")
        app.processEvents()
        assert dialog.empty_label.isVisibleTo(dialog)
        dialog.search_edit.setText("")
        app.processEvents()
        assert len([group for group in dialog._groups
                    if not group["frame"].isHidden()]) >= 11

        # Developer controls are disabled until Developer Mode is switched on.
        assert dialog.developer_mode.isChecked() is False
        assert dialog.open_diagnostics_button.isEnabled() is False
        assert dialog.collect_diagnostics_button.isEnabled() is False
        dialog.developer_mode.setChecked(True)
        assert dialog.open_diagnostics_button.isEnabled() is True
        assert dialog.collect_diagnostics_button.isEnabled() is True
        assert dialog.save_state_label.text() == "Unsaved changes"
        dialog.developer_mode.setChecked(False)
        assert dialog.open_diagnostics_button.isEnabled() is False

        # Reset restores documented defaults without writing.
        dialog.display_name.setText("Sam")
        dialog.developer_mode.setChecked(True)
        dialog.reset_defaults()
        assert dialog.display_name.text() == ""
        assert dialog.reduce_motion.isChecked() is False
        assert dialog.developer_mode.isChecked() is False
        assert dialog.save_state_label.text() == "Defaults restored — save to apply"
        assert not (tmp_path / "settings.json").exists()

        # New controls persist on save.
        dialog.display_name.setText("Sam")
        dialog.developer_mode.setChecked(True)
        dialog.developer_log_level.setCurrentText("DEBUG")
        dialog.developer_log_max_mb.setValue(16)
        dialog.save()
        saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert saved["display_name"] == "Sam"
        assert saved["developer_mode"] is True
        assert saved["developer_log_level"] == "DEBUG"
        assert saved["developer_log_max_mb"] == 16
        assert saved["model_storage_dir"]
    finally:
        dialog.close()


def test_settings_model_storage_move_and_validation_flow(
        app, monkeypatch, tmp_path):
    from src.core.model_storage import DEFAULT_MODELS_DIR
    src = tmp_path / "old-library"
    model_file = _gguf(src / "org/model/model-Q4_K_M.gguf", size=8192)
    original = model_file.read_bytes()
    dst = tmp_path / "new-library"
    dst.mkdir()
    settings_file = tmp_path / "settings.json"
    dialog, m = _settings_dialog(
        monkeypatch, tmp_path, {"model_storage_dir": str(src)})
    received = []
    dialog.changed.connect(received.append)
    dialog.confirm_actions = False
    try:
        # The single storage control replaces the old manual model-path entry.
        assert dialog.model_storage_edit.text() == str(src.resolve())
        assert "writable: yes" in dialog.storage_free_label.text()
        assert "Current model storage location" in dialog.storage_status_label.text()

        # Invalid target is explained and save refuses without moving anything.
        bad_file = tmp_path / "plain.txt"
        bad_file.write_text("not a folder", encoding="utf-8")
        result = dialog.validate_storage_location(str(bad_file))
        assert result["ok"] is False
        assert "Cannot use this location" in dialog.storage_status_label.text()
        settings_file.write_text('{"sentinel": 1}', encoding="utf-8")
        dialog.save()
        assert "Not saved" in dialog.save_state_label.text()
        assert json.loads(settings_file.read_text(encoding="utf-8")) == {"sentinel": 1}
        assert model_file.exists() and not dst.joinpath("org").exists()

        # Choosing a typed destination marks the dialog dirty and validates.
        dialog.model_storage_edit.setText(str(dst))
        assert dialog.save_state_label.text() == "Unsaved changes"
        valid = dialog.validate_storage_location(str(dst))
        assert valid["ok"] is True
        assert "Validated" in dialog.storage_status_label.text()
        assert f"{valid['free_mib']} MiB" in dialog.storage_status_label.text()

        # Save moves the library, verifies it, and persists the new location.
        dialog.save()
        saved = json.loads(settings_file.read_text(encoding="utf-8"))
        assert saved["model_storage_dir"] == str(dst.resolve())
        moved_file = dst / "org/model/model-Q4_K_M.gguf"
        assert moved_file.exists() and moved_file.read_bytes() == original
        assert not any(src.iterdir())
        assert received and received[-1]["model_storage_dir"] == str(dst.resolve())
        assert "All changes saved" == dialog.save_state_label.text()
        assert dialog._groups  # dialog object still coherent after accept

        # Save is refused when the destination is unusable and never writes.
        second_settings = tmp_path / "second-settings.json"
        monkeypatch.setattr(m, "SETTINGS_FILE", second_settings)
        dialog2 = m.SettingsDialog({"model_storage_dir": str(dst)})
        dialog2.confirm_actions = False
        try:
            dialog2.model_storage_edit.setText(str(dst / "nested/inside"))
            assert dialog2.validate_storage_location()["ok"] is False
            dialog2.save()
            assert "Not saved" in dialog2.save_state_label.text()
            assert not second_settings.exists()
            assert moved_file.exists()
        finally:
            dialog2.close()
    finally:
        dialog.close()


def test_settings_default_model_button_opens_chooser_in_default_mode(
        app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QWidget
    from src.core.model_selection import set_default_model
    from src.gui import main as m
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)

    class Parent(QWidget):
        def __init__(self):
            super().__init__()
            self.calls = []

        def open_model_chooser(self, initial_mode="chat"):
            self.calls.append(initial_mode)
            return None

    parent = Parent()
    settings = {}
    set_default_model(settings, _choice("a", "Qwen3-4B Coder"))
    dialog = m.SettingsDialog(settings, parent)
    try:
        assert "Qwen3-4B Coder" in dialog.default_model_label.text()
        assert "Global default" in dialog.default_model_label.text()
        dialog.choose_default_model_button.click()
        assert parent.calls == ["default"]
    finally:
        dialog.close()
        parent.deleteLater()


# ---------------------------------------------------------------------------
# Main window wiring: composer, migration, Developer Mode reveal, chooser
# ---------------------------------------------------------------------------

class _ChoiceWindow:
    """Minimal window shell exercising the real selection methods."""

    def __init__(self, settings, conversation):
        from src.gui.main import TalvenWindow
        self.settings = settings
        self.conversations = [conversation]
        self.active_conversation = conversation
        self.workers = {}
        self._agents = {}
        self.agent = None
        self._agent_error = ""
        self.toasts = []
        self.activities = []
        self.rebuilt = []
        for name in ("_find_conversation", "_is_conversation_running",
                     "choose_model_for_chat", "choose_default_model",
                     "_apply_queued_model_switch",
                     "_update_active_model_indicator"):
            setattr(self, name, types.MethodType(
                getattr(TalvenWindow, name), self))

    def show_toast(self, text, kind="normal"):
        self.toasts.append((text, kind))

    def log_activity(self, text):
        self.activities.append(text)

    def _conversation_agent(self, conv_id):
        self.rebuilt.append(conv_id)
        return f"agent:{conv_id}"


def test_model_switch_queue_while_running_and_independent_defaults(
        app, monkeypatch, tmp_path):
    from src.gui import main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)
    first = _choice("a", "Model A")
    second = _choice("b", "Model B")
    conversation = {"id": "c1", "draft": "keep draft", "messages": []}
    other = {"id": "c2", "messages": []}
    win = _ChoiceWindow({"model_repo": "Qwen/Qwen3-4B-GGUF"}, conversation)
    win.conversations.append(other)
    win.workers["c1"] = object()  # a run is active in this chat

    # Wait and Cancel leave selection, drafts and history untouched.
    win._ask_switch_during_run = lambda choice: "wait"
    assert win.choose_model_for_chat(second) == "wait"
    win._ask_switch_during_run = lambda choice: "cancel"
    assert win.choose_model_for_chat(second) == "cancel"
    assert "model_selection" not in conversation
    assert "pending_model_selection" not in conversation
    assert conversation["draft"] == "keep draft"
    assert win.rebuilt == []

    # Queue records a pending switch only; the running request keeps its model.
    win._ask_switch_during_run = lambda choice: "queue"
    assert win.choose_model_for_chat(second) == "queued"
    assert "model_selection" not in conversation
    assert conversation["pending_model_selection"]["id"] == "local:b"
    assert "default_model" not in win.settings
    assert win.workers.get("c1") is not None
    assert win.rebuilt == []
    saved_conversations = json.loads(
        (tmp_path / "conversations.json").read_text(encoding="utf-8"))
    assert saved_conversations[0]["pending_model_selection"]["id"] == "local:b"
    assert saved_conversations[0]["draft"] == "keep draft"

    # When the run finishes the queued switch is applied and the agent rebuilt.
    win.workers.pop("c1")
    applied = win._apply_queued_model_switch("c1")
    assert applied["id"] == "local:b"
    assert conversation["model_selection"]["id"] == "local:b"
    assert "pending_model_selection" not in conversation
    assert win.rebuilt == ["c1"] and win.agent == "agent:c1"
    assert "default_model" not in win.settings

    # Now idle: choose per-chat model A; then global default B independently.
    assert win.choose_model_for_chat(first) == "applied"
    assert conversation["model_selection"]["id"] == "local:a"
    assert "default_model" not in win.settings
    # Other chats without their own selection follow the global default and
    # any cached agent for them is invalidated.
    win._agents["c2"] = "stale-agent"
    assert win.choose_default_model(second) == "applied"
    assert "c2" not in win._agents
    assert win.settings["default_model"]["id"] == "local:b"
    assert conversation["model_selection"]["id"] == "local:a"  # per-chat kept
    assert conversation["draft"] == "keep draft"
    assert "model_selection" not in other
    # Model choices reflect both flags separately using real gather rules.
    from src.core.model_selection import conversation_selection
    assert conversation_selection(conversation, win.settings)["id"] == "local:a"
    assert conversation_selection(other, win.settings)["id"] == "local:b"


def test_window_composer_migration_model_button_and_developer_reveal(
        app, monkeypatch, tmp_path):
    import src.gui.main as m
    from src.core import diagnostics
    from src.gui.ui import model_dialog as md
    from src.gui.ui.diagnostics_dialog import DiagnosticsDialog

    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)
    monkeypatch.setattr(m, "TERMINAL_HISTORY_FILE", tmp_path / "terminal.json")
    monkeypatch.setenv("TALVEN_RUST_LOG_FILE", str(tmp_path / "pre-rust.jsonl"))
    monkeypatch.setenv("TALVEN_DEVELOPER_MODE", "0")
    monkeypatch.setenv("TALVEN_RUST_LOG_MAX_BYTES", "65536")
    monkeypatch.setattr(diagnostics, "_default_store", diagnostics._default_store)

    legacy_file = _gguf(tmp_path / "legacy/reasoner-Q4_K_M.gguf")
    legacy_original = legacy_file.read_bytes()
    initial = {
        "display_name": "Alex", "model_path": str(legacy_file),
        "chat_model_role": "reasoning", "developer_mode": False, "debug": False,
    }
    (tmp_path / "settings.json").write_text(json.dumps(initial), encoding="utf-8")

    fake_choices = [_choice("a", "Qwen3-4B Coder", selected_chat=True)]
    monkeypatch.setattr(
        md, "gather_model_choices",
        lambda settings, conversation=None: [dict(item) for item in fake_choices])

    win = m.TalvenWindow()
    try:
        # Legacy path/role settings migrated safely on startup.
        assert "model_path" not in win.settings
        assert "chat_model_role" not in win.settings
        migration = win.settings["model_storage_migration"]
        assert migration["legacy_chat_model_role"] == "reasoning"
        assert legacy_file.exists() and legacy_file.read_bytes() == legacy_original
        linked = json.loads(
            (tmp_path / "linked_models.json").read_text(encoding="utf-8"))
        assert linked and linked[0]["original_path"] == str(legacy_file)
        persisted = json.loads(
            (tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert "chat_model_role" not in persisted
        assert persisted["model_storage_migration"]["version"] == 1

        # Composer consolidation: no Coding/Reasoning role selector; prominent
        # Model button plus preserved workflow/profile/mode controls.
        assert not hasattr(win.composer, "model_role_selector")
        assert not hasattr(win, "model_role_selector")
        assert win.model_button is win.composer.model_button
        assert win.model_button.text() == "Model"
        assert win.model_button.objectName() == "ModelButton"
        assert win.mode_button is not None
        assert win.work_mode_selector is not None
        assert win.coding_workflow_selector is not None
        assert win.model_profile_selector is not None

        # Developer diagnostics are hidden and refused while Developer Mode off.
        assert win.diagnostics_btn.isHidden() is True
        assert win.open_diagnostics() is None
        assert getattr(win, "_diagnostics_dialog", None) is None

        # Model button opens the unified searchable chooser; draft preserved.
        win.new_chat()
        app.processEvents()
        win.active_conversation["draft"] = "still here"
        win.model_button.click()
        app.processEvents()
        chooser = win._model_dialog
        assert isinstance(chooser, md.ModelChooserDialog)
        assert len(chooser._cards) == 1
        assert win.active_conversation["draft"] == "still here"
        chooser.close()
        chooser.deleteLater()

        # Turning Developer Mode on reveals diagnostics and records structured
        # events; turning it off hides it again.
        win.on_settings_changed({**win.settings, "developer_mode": True,
                                 "developer_log_level": "DEBUG"})
        assert win.diagnostics_btn.isHidden() is False
        store = diagnostics.get_store()
        assert store.developer_mode is True
        assert store.log_dir == tmp_path / "logs"
        assert store.diagnostics_path.exists()
        dialog = win.open_diagnostics()
        assert isinstance(dialog, DiagnosticsDialog)
        assert win._diagnostics_dialog is dialog
        assert any(item.get("event") == "settings_applied"
                   for item in store.recent(limit=50))
        dialog.close()
        dialog.deleteLater()

        win.on_settings_changed({**win.settings, "developer_mode": False,
                                 "debug": False})
        assert win.diagnostics_btn.isHidden() is True
        assert win.open_diagnostics() is None
    finally:
        try:
            win._quitting = True
            win.close()
            win.deleteLater()
            app.processEvents()
        except Exception:
            pass
