"""Regression tests for multi-source model discovery and Download & Use."""
from __future__ import annotations

import copy
import json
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


def _response(status=200, payload=None, text="", content=b""):
    class Response:
        status_code = status

        def json(self):
            if payload is None:
                raise ValueError("no json")
            return payload

        def iter_content(self, size):
            for index in range(0, len(content), size):
                yield content[index:index + size]

        def close(self):
            pass

        @property
        def text_(self):
            return text

    response = Response()
    response.text = text
    return response


# ── fit selection ─────────────────────────────────────────────────────────

def test_select_model_file_picks_one_fitting_quantisation_not_all_quants():
    from src.core.model_fit import select_model_file

    files = [
        {"path": "m-1.5B-Q4_K_M.gguf", "size": 1_100_000_000},
        {"path": "m-7B-Q4_K_M.gguf", "size": 4_600_000_000},
        {"path": "m-7B-F16.gguf", "size": 15_000_000_000},
    ]
    chosen = select_model_file(files, hardware=hardware(
        ram={"total_mib": 16_000, "available_mib": 12_000}))
    assert chosen["fit"]["verdict"] == "runs"
    # One candidate is chosen, never the 20.7 GB sum of every GGUF.
    assert len(chosen["files"]) == 1
    assert chosen["size_bytes"] in {1_100_000_000, 4_600_000_000}
    assert chosen["fit"]["estimated_ram_mib"] < 8_000


def test_select_model_file_prefers_smaller_quant_when_big_ones_do_not_fit():
    from src.core.model_fit import select_model_file

    files = [
        {"path": "m-Q8_0.gguf", "size": 16_000_000_000},
        {"path": "m-Q2_K.gguf", "size": 3_000_000_000},
        {"path": "m-Q4_K_M.gguf", "size": 5_500_000_000},
    ]
    chosen = select_model_file(files, hardware=hardware(
        ram={"total_mib": 8_000, "available_mib": 7_500}))
    assert chosen["fit"]["verdict"] in {"runs", "runs_with_gpu_offload"}
    assert chosen["quant"] in {"Q2_K", "Q4_K_M"}
    # The sum of all three files would be 24.5 GB and could never fit 8 GB.
    assert chosen["fit"]["estimated_ram_mib"] < 8_000


def test_select_model_file_groups_shards_into_one_candidate():
    from src.core.model_fit import select_model_file

    files = [
        {"path": "big-Q4_K_M-00001-of-00002.gguf", "size": 2_000_000_000},
        {"path": "big-Q4_K_M-00002-of-00002.gguf", "size": 2_000_000_000},
    ]
    chosen = select_model_file(files, hardware=hardware())
    assert chosen["key"].startswith("shards:")
    assert len(chosen["files"]) == 2
    assert chosen["size_bytes"] == 4_000_000_000


# ── provider adapters ─────────────────────────────────────────────────────

class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, timeout=None, headers=None, stream=False):
        self.calls.append((url, params, headers or {}))
        for marker, response in self.routes:
            if marker in url:
                return response
        return _response(404, text="not found")


def test_ollama_adapter_reads_live_manifest_and_builds_gguf_blob_url():
    from src.core.model_catalog import ModelCatalog

    manifest = {
        "schemaVersion": 2,
        "layers": [
            {"mediaType": "application/vnd.ollama.image.model",
             "digest": "sha256:" + "c" * 64, "size": 4_700_000_000},
            {"mediaType": "application/vnd.ollama.image.template", "digest": "sha256:" + "d" * 64, "size": 20},
        ],
    }
    session = FakeSession([
        ("/manifests/", _response(200, manifest)),
    ])
    catalog = ModelCatalog(session=session, providers=["ollama"])
    result = catalog.search("qwen2.5-coder", limit=1)
    assert result["count"] == 1
    item = result["results"][0]
    assert item["source"] == "ollama"
    assert item["id"] == "qwen2.5-coder:latest"
    assert item["files"][0]["path"].endswith(".gguf")
    assert item["files"][0]["sha256"] == "c" * 64
    assert item["files"][0]["url"] == (
        "https://registry.ollama.ai/v2/library/qwen2.5-coder/blobs/sha256:" + "c" * 64)
    details = catalog.details("qwen2.5-coder:latest", provider="ollama")
    assert details["model"]["gguf_files"][0]["size"] == 4_700_000_000


def test_modelscope_adapter_reads_details_and_files_endpoints():
    from src.core.model_catalog import ModelCatalog

    details_payload = {"Code": 200, "Data": {
        "Name": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF", "License": "apache-2.0",
        "Downloads": 1234, "Description": "Qwen coder GGUF",
    }}
    files_payload = {"Code": 200, "Data": {"Files": [
        {"Name": "qwen2.5-coder-7b-instruct-q4_k_m.gguf", "Size": 4_680_000_000,
         "Sha256": "e" * 64, "Type": "blob"},
        {"Name": "README.md", "Size": 100, "Type": "blob"},
    ]}}
    session = FakeSession([
        ("/repo/files", _response(200, files_payload)),
        ("/api/v1/models/", _response(200, details_payload)),
    ])
    catalog = ModelCatalog(session=session, providers=["modelscope"])
    result = catalog.search("qwen2.5-coder", limit=1)
    assert result["count"] == 1
    item = result["results"][0]
    assert item["source"] == "modelscope"
    assert item["license"] == "apache-2.0"
    assert item["files"][0]["size"] == 4_680_000_000
    assert item["files"][0]["url"] == (
        "https://www.modelscope.cn/models/Qwen/Qwen2.5-Coder-7B-Instruct-GGUF/"
        "resolve/master/qwen2.5-coder-7b-instruct-q4_k_m.gguf")


def test_catalog_deduplicates_across_providers_and_keeps_source_choices():
    from src.core.model_catalog import ModelCatalog

    hf = [{
        "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF", "tags": ["gguf"],
        "downloads": 50,
        "siblings": [{"rfilename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                      "size": 4_680_000_000, "lfs": {"sha256": "a" * 64}}],
    }]
    ms_details = {"Code": 200, "Data": {
        "Name": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF", "License": "apache-2.0",
    }}
    ms_files = {"Code": 200, "Data": {"Files": [
        {"Name": "qwen2.5-coder-7b-instruct-q4_k_m.gguf", "Size": 4_680_000_000,
         "Sha256": "a" * 64, "Type": "blob"},
    ]}}
    session = FakeSession([
        ("huggingface.co/api/models", _response(200, hf)),
        ("/repo/files", _response(200, ms_files)),
        ("/api/v1/models/", _response(200, ms_details)),
    ])
    result = ModelCatalog(session=session, providers=["huggingface", "modelscope"]).search(
        "Qwen2.5-Coder-7B", limit=5)
    assert result["count"] == 1
    item = result["results"][0]
    assert {source["provider"] for source in item["sources"]} == {"huggingface", "modelscope"}


# ── smoke test, reconnect, storage and removal ───────────────────────────

class FakeEngine:
    def __init__(self, *, start_ok=True, final_state="ready", active=False):
        self.models = [{
            "id": "coding", "label": "Old model", "role": "coding",
            "state": "ready" if active else "stopped",
            "pid": 123 if active else None, "endpoint": "http://127.0.0.1:8081",
            "model_ref": "old.gguf", "estimated_ram_mib": 1000, "detail": "old",
            "context_size": 2048, "threads": 8,
        }]
        self.replace_calls = []
        self.start_ok = start_ok
        self.final_state = final_state
        self.started = []
        self.stopped = []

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

    def stop_model(self, role):
        self.stopped.append(role)
        record = next(item for item in self.models if item["id"] == role)
        record["state"] = "stopped"
        record["pid"] = None
        return {"ok": True}

    def refresh_model_health(self):
        for item in self.models:
            if item.get("pid") == 999:
                item["state"] = self.final_state
        return {"ok": True}


class FakeCatalog:
    def __init__(self, files):
        self.files = files

    def details(self, model_id, token="", provider=""):
        return {"success": True, "model": {
            "id": model_id, "title": model_id.split("/")[-1], "source": provider or "huggingface",
            "context_length": 4096, "gguf_files": self.files,
            "metadata": {"registry_reported": {"has_checksum": True},
                         "publisher_claimed": {}, "refusal_behaviour_verified": False},
        }}


def _writer(base, content=b"GGUF" + b"\x00" * 32):
    def download(model_id, *, base, token="", progress=None, cancel=None, catalog=None):
        from src.core.model_download import model_directory
        directory = model_directory(model_id, base)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "model-Q4_K_M.gguf"
        target.write_bytes(content)
        return {"success": True, "model_id": model_id, "model_dir": str(directory),
                "files": [{"path": target.name, "status": "present"}], "total_bytes": len(content)}
    return download


def test_install_runs_smoke_test_and_rolls_back_on_failure(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40}]
    engine = FakeEngine()
    monkeypatch.setattr(install, "download_model", _writer(tmp_path))
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files), engine=engine,
        hardware=hardware(), selection_path=tmp_path / "s.json", ready_timeout=1,
        poll_interval=0.01, sleep=lambda _s: None,
        smoke_test=lambda endpoint: {"ok": False, "error": "completion failed"},
    )
    assert result["success"] is False
    assert result["stage"] == "smoke_test"
    assert result["error_code"] == "smoke_test_failed"
    assert engine.replace_calls[-1][0]["label"] == "Old model"
    assert not (tmp_path / "s.json").exists()


def test_install_smoke_test_success_persists_verified_selection(tmp_path, monkeypatch):
    import src.core.model_install as install

    files = [{"path": "model-Q4_K_M.gguf", "size": 40, "sha256": "a" * 64}]
    engine = FakeEngine()
    monkeypatch.setattr(install, "download_model", _writer(tmp_path))
    result = install.install_and_use(
        "pub/repo-GGUF", base=tmp_path, catalog=FakeCatalog(files), engine=engine,
        hardware=hardware(), selection_path=tmp_path / "s.json", ready_timeout=1,
        poll_interval=0.01, sleep=lambda _s: None,
        smoke_test=lambda endpoint: {"ok": True, "response_excerpt": "OK", "latency_ms": 42},
    )
    assert result["success"] is True
    assert result["smoke_test"]["response_excerpt"] == "OK"
    saved = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert saved["smoke_test"]["ok"] is True
    assert saved["files"][0]["sha256"] == "a" * 64
    assert saved["provider"] == "huggingface"


def test_smoke_test_endpoint_validates_health_models_and_completion(monkeypatch):
    from src.core import model_install

    class FakeRequests:
        def __init__(self, completion_text="OK"):
            self.completion_text = completion_text

        def get(self, url, timeout=None):
            return _response(200, text='{"status":"ok"}' if url.endswith("/health") else '{"data":[]}')

        def post(self, url, json=None, timeout=None):
            return _response(200, {"choices": [{"text": self.completion_text}]})

    monkeypatch.setattr("requests.get", FakeRequests().get)
    monkeypatch.setattr("requests.post", FakeRequests().post)
    good = model_install.smoke_test_endpoint("http://127.0.0.1:8081")
    assert good["ok"] is True
    assert good["response_excerpt"] == "OK"
    assert set(good["checks"]) == {"health", "models", "completion"}

    monkeypatch.setattr("requests.post", FakeRequests("").post)
    empty = model_install.smoke_test_endpoint("http://127.0.0.1:8081")
    assert empty["ok"] is False
    assert "empty" in empty["error"].lower()


def test_reconnect_validates_installed_file_and_never_switches_models(tmp_path):
    import src.core.model_install as install
    from src.core.model_download import model_directory

    model_id = "pub/repo-GGUF"
    directory = model_directory(model_id, tmp_path)
    directory.mkdir(parents=True)
    target = directory / "model-Q4_K_M.gguf"
    target.write_bytes(b"GGUF" + b"\x00" * 64)
    engine = FakeEngine(active=True)
    record = copy.deepcopy(engine.models)
    record[0].update({"label": "repo-GGUF", "model_ref": str(target), "state": "stopped", "pid": None})
    engine.models = record
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({
        "model_id": model_id, "role": "coding", "model_ref": str(target),
        "files": [{"path": target.name, "size": len(target.read_bytes()), "sha256": None}],
    }), encoding="utf-8")
    result = install.reconnect_selection(
        selection_path=selection, base=tmp_path, engine=engine, ready_timeout=1,
        poll_interval=0.01, sleep=lambda _s: None,
    )
    assert result["success"] is True
    assert result["reconnected"] is True
    assert engine.started == ["coding"]

    target.unlink()
    missing = install.reconnect_selection(
        selection_path=selection, base=tmp_path, engine=engine, ready_timeout=1,
        poll_interval=0.01, sleep=lambda _s: None,
    )
    assert missing["success"] is False
    assert missing["issue"] == "missing_model"
    assert "reselect" in missing["action"].lower() or "re-download" in missing["action"].lower()


def test_remove_model_refuses_active_and_reports_library_usage(tmp_path):
    import src.core.model_install as install
    from src.core.model_download import model_directory

    model_id = "pub/repo-GGUF"
    directory = model_directory(model_id, tmp_path)
    directory.mkdir(parents=True)
    (directory / "weight.gguf").write_bytes(b"GGUF" + b"\x00" * 20)
    selection = tmp_path / "selection.json"
    selection.write_text(json.dumps({"model_id": model_id, "role": "coding"}), encoding="utf-8")
    engine = FakeEngine(active=True)
    engine.models[0]["model_ref"] = str(directory / "weight.gguf")

    refused = install.remove_model(model_id, base=tmp_path, selection_path=selection, engine=engine)
    assert refused["success"] is False
    assert "active" in refused["error"].lower()
    assert directory.exists()

    usage = install.library_usage(tmp_path)
    assert usage["success"] is True
    assert usage["total_bytes"] >= 24
    assert any(entry["name"] == "repo-GGUF" for entry in usage["models"])

    engine.models[0]["state"] = "stopped"
    engine.models[0]["pid"] = None
    removed = install.remove_model(model_id, base=tmp_path, selection_path=selection, engine=engine)
    assert removed["success"] is True
    assert not directory.exists()
    assert removed["cleared_selection"] is True


def test_build_plan_uses_provider_supplied_file_url(tmp_path):
    from src.core.model_download import build_plan

    plan = build_plan("qwen:latest", [{
        "path": "qwen.gguf", "size": 1024,
        "url": "https://registry.ollama.ai/v2/library/qwen/blobs/sha256:abc",
        "sha256": "a" * 64,
    }], base=tmp_path)
    assert plan.files[0].url == "https://registry.ollama.ai/v2/library/qwen/blobs/sha256:abc"
    assert plan.files[0].sha256 == "a" * 64
