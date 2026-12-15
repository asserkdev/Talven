"""Tests for model-fit estimates and the Download & Use orchestration."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest


def hardware(**overrides):
    base = {
        "ram": {"total_mib": 16_000, "available_mib": 12_000},
        "storage": {"free_mib": 100_000},
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "gpus": [],
        "runtime": {"cpu": True, "cuda": False, "vulkan": False, "rocm": False},
    }
    base.update(overrides)
    return base


# ── fit estimates ─────────────────────────────────────────────────────────

def test_estimate_fit_reports_runs_and_estimate_fields():
    from src.core.model_fit import estimate_fit

    files = [{"path": "m-Q4_K_M.gguf", "size": 4_000_000_000}]
    fit = estimate_fit(files, context_size=4096, hardware=hardware())
    assert fit["verdict"] == "runs"
    assert fit["estimated_ram_mib"] > 4000
    assert fit["confidence"] == "low"
    assert fit["runtime_estimate"]["available"] is True


def test_estimate_fit_detects_insufficient_ram_and_storage():
    from src.core.model_fit import estimate_fit

    big = [{"path": "m-Q4.gguf", "size": 40_000_000_000}]
    assert estimate_fit(big, hardware=hardware(
        ram={"total_mib": 8_000, "available_mib": 8_000}))["verdict"] == "insufficient_ram"
    assert estimate_fit(big, hardware=hardware(
        storage={"free_mib": 1_000}))["verdict"] == "insufficient_storage"


def test_estimate_fit_offers_gpu_only_when_runtime_and_vram_exist():
    from src.core.model_fit import estimate_fit

    files = [{"path": "m-Q4.gguf", "size": 4_000_000_000}]
    fit = estimate_fit(files, hardware=hardware(
        runtime={"cpu": True, "cuda": True, "vulkan": False, "rocm": False},
        gpus=[{"vendor": "NVIDIA", "vram_total_mib": 8_000}],
    ))
    assert fit["verdict"] == "runs_with_gpu_offload"
    assert fit["full_gpu_offload"] is True
    # Unknown VRAM must never be treated as capable.
    unknown = estimate_fit(files, hardware=hardware(
        runtime={"cpu": True, "cuda": True}, gpus=[{"vendor": "AMD", "vram_total_mib": None}]))
    assert unknown["gpu_offload_possible"] is False


# ── metadata provenance ───────────────────────────────────────────────────

def test_catalogue_separates_registry_facts_from_publisher_claims():
    from src.core.model_catalog import normalize_model, sample_models

    item = normalize_model(sample_models()[1])  # tagged uncensored
    data = item.to_dict()
    meta = data["metadata"]
    assert meta["registry_reported"]["id"]
    assert meta["publisher_claimed"]["uncensored_label"]
    assert meta["refusal_behaviour_verified"] is False
    assert "not proof" in meta["note"]


def test_catalogue_detects_registry_context_length():
    from src.core.model_catalog import normalize_model

    payload = {
        "id": "pub/model-GGUF",
        "config": {"max_position_embeddings": 32768},
        "tags": ["gguf"],
        "siblings": [{"rfilename": "a.gguf", "size": 10, "lfs": {"sha256": "b" * 64}}],
    }
    item = normalize_model(payload)
    assert item.context_length == 32768
    assert item.context_source == "registry config"


# ── GGUF validation ───────────────────────────────────────────────────────

def test_validate_gguf_rejects_html_and_accepts_magic(tmp_path):
    from src.core.model_install import validate_gguf_file

    bad = tmp_path / "bad.gguf"
    bad.write_bytes(b"<html>error</html>")
    assert validate_gguf_file(bad)["ok"] is False
    good = tmp_path / "good.gguf"
    good.write_bytes(b"GGUF" + b"\x00" * 16)
    assert validate_gguf_file(good)["ok"] is True


# ── install orchestration ─────────────────────────────────────────────────

class FakeEngine:
    def __init__(self, *, start_ok=True, final_state="ready"):
        self.models = [{
            "id": "coding", "label": "Old model", "role": "coding", "state": "ready",
            "pid": 123, "endpoint": "http://127.0.0.1:8081", "model_ref": "old.gguf",
            "estimated_ram_mib": 1000, "detail": "old", "context_size": 2048, "threads": 8,
        }]
        self.replace_calls = []
        self.start_ok = start_ok
        self.final_state = final_state
        self.started = []

    def status(self):
        return {"ok": True, "state": {"models": copy.deepcopy(self.models)}}

    def replace_models(self, models):
        self.replace_calls.append(copy.deepcopy(models))
        self.models = copy.deepcopy(models)
        return {"ok": True}

    def start_model(self, role):
        if not self.start_ok:
            return {"ok": False, "error": "runtime refused to start"}
        self.started.append(role)
        record = next(item for item in self.models if item["id"] == role)
        record["state"] = "loading"
        record["pid"] = 999
        return {"ok": True}

    def refresh_model_health(self):
        for item in self.models:
            if item.get("pid") == 999:
                item["state"] = self.final_state
        return {"ok": True}


class FakeCatalog:
    def __init__(self, files, context=4096):
        self.files = files
        self.context = context

    def details(self, model_id, token=""):
        return {"success": True, "model": {
            "id": model_id, "title": model_id.split("/")[-1],
            "context_length": self.context,
            "gguf_files": self.files,
            "metadata": {"registry_reported": {"has_checksum": True},
                         "publisher_claimed": {"uncensored_label": "Publisher-described as uncensored"},
                         "refusal_behaviour_verified": False},
        }}


def _fake_downloader(base, content=b"GGUF" + b"\x00" * 32, success=True, code=None, message=""):
    def download(model_id, *, base, token="", progress=None, cancel=None, catalog=None):
        if not success:
            return {"success": False, "error_code": code or "failed", "error": message or "failed"}
        from src.core.model_download import model_directory
        directory = model_directory(model_id, base)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "model-Q4_K_M.gguf"
        target.write_bytes(content)
        return {"success": True, "model_id": model_id, "model_dir": str(directory),
                "files": [{"path": target.name, "status": "verified"}], "total_bytes": len(content)}
    return download


def test_install_and_use_registers_starts_and_persists(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine()
    monkeypatch.setattr(install, "download_model", _fake_downloader(tmp_path))
    selection = tmp_path / "selection.json"
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files, context=8192),
        engine=engine, hardware=hardware(), selection_path=selection,
        ready_timeout=1, poll_interval=0.01, sleep=lambda _s: None,
    )
    assert result["success"] is True
    assert result["ready"] is True
    assert engine.started == ["coding"]
    assert engine.models[0]["label"] == "repo-GGUF"
    assert engine.models[0]["context_size"] == 8192
    persisted = install.read_selection(selection)
    assert persisted["model_id"] == "pub/repo-GGUF"
    assert persisted["refusal_behaviour_verified"] is False


def test_install_restores_previous_model_when_start_fails(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine(start_ok=False)
    original = copy.deepcopy(engine.models)
    monkeypatch.setattr(install, "download_model", _fake_downloader(tmp_path))
    selection = tmp_path / "selection.json"
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files),
        engine=engine, hardware=hardware(), selection_path=selection,
        ready_timeout=1, poll_interval=0.01, sleep=lambda _s: None,
    )
    assert result["success"] is False
    assert result["stage"] == "start"
    assert engine.replace_calls[-1] == original
    assert not selection.exists()


def test_install_restores_previous_model_when_runtime_dies(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine(final_state="failed")
    original = copy.deepcopy(engine.models)
    monkeypatch.setattr(install, "download_model", _fake_downloader(tmp_path))
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files),
        engine=engine, hardware=hardware(), selection_path=tmp_path / "s.json",
        ready_timeout=1, poll_interval=0.01, sleep=lambda _s: None,
    )
    assert result["success"] is False
    assert result["stage"] == "readiness"
    assert engine.replace_calls[-1] == original


def test_install_rejects_invalid_file_without_touching_engine(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine()
    monkeypatch.setattr(install, "download_model", _fake_downloader(tmp_path, content=b"<html>"))
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files),
        engine=engine, hardware=hardware(), selection_path=tmp_path / "s.json",
        ready_timeout=1, poll_interval=0.01, sleep=lambda _s: None,
    )
    assert result["success"] is False
    assert result["error_code"] == "invalid_model"
    assert engine.replace_calls == []


def test_install_reports_disk_preflight_before_download(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 10_000_000_000}]
    called = {"download": False}

    def download(*_a, **_k):
        called["download"] = True
        return {"success": True}

    monkeypatch.setattr(install, "download_model", download)
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files),
        engine=FakeEngine(), hardware=hardware(storage={"free_mib": 1}),
        selection_path=tmp_path / "s.json",
    )
    assert result["success"] is False
    assert result["stage"] == "preflight"
    assert result["error_code"] == "disk_space"
    assert called["download"] is False


def test_install_propagates_cancelled_download(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine()
    monkeypatch.setattr(
        install, "download_model",
        _fake_downloader(tmp_path, success=False, code="cancelled", message="Download cancelled."))
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files),
        engine=engine, hardware=hardware(), selection_path=tmp_path / "s.json",
    )
    assert result["success"] is False
    assert result["error_code"] == "cancelled"
    assert engine.replace_calls == []
