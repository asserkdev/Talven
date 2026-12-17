"""Contract tests between the Python desktop and the Rust `talven-engine`.

Every test executes the real engine binary over JSON Lines stdio.  When the
binary has not been built in a checkout the module skips instead of silently
passing.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.core.model_catalog import _attach_fit, normalize_model
from src.core.model_fit import estimate_fit, select_model_file
from src.core.talven_engine import TalvenEngineClient

ENGINE = TalvenEngineClient()
pytestmark = pytest.mark.skipif(
    not ENGINE.available,
    reason="talven-engine binary is not built (cargo build --manifest-path talven-engine/Cargo.toml)",
)

HARDWARE_REPORTS = [
    {
        "ram": {"total_mib": 16384, "available_mib": 12000},
        "storage": {"free_mib": 100000},
        "cpu": {"physical_cores": 8, "logical_cores": 16},
        "runtime": {"cpu": True},
        "gpus": [],
    },
    {
        "ram": {"total_mib": 8192, "available_mib": 8192},
        "storage": {"free_mib": 5000},
        "cpu": {"physical_cores": 4, "logical_cores": 8},
        "runtime": {"cuda": True, "vulkan": False},
        "gpus": [{"vram_total_mib": 8192}, {"vram_total_mib": 4096}],
    },
    {"ram": {}, "storage": {}, "cpu": {}, "runtime": {}, "gpus": []},
]

FILE_SETS = [
    [{"path": "m-Q4_K_M.gguf", "size": 4_000_000_000}],
    [{"path": "m-Q8_0.gguf", "size": 12_000_000_000}],
    [{"path": "m.gguf"}],
    [{"path": "m.safetensors", "size": 100}],
    [
        {"path": "big-Q8_0.gguf", "size": 9_000_000_000},
        {"path": "big-Q4_K_M-00001-of-00002.gguf", "size": 2_000_000_000},
        {"path": "big-Q4_K_M-00002-of-00002.gguf", "size": 2_000_000_000},
    ],
]


def test_engine_ping_capabilities_and_protocol_version():
    ping = ENGINE.ping()
    assert ping["ok"] is True
    assert ping["event"] == "pong"
    assert ping["protocol_version"] == 2
    assert ping["result"]["engine"] == "talven-engine"

    caps = ENGINE.capabilities()
    assert caps["ok"] is True
    result = caps["result"]
    assert result["protocol_version"] == 2
    assert set(result["supported_protocol_versions"]) == {1, 2}
    for action in (
        "status", "start_model", "stop_model", "stop_all",
        "hash_file", "verify_and_place", "atomic_write",
        "estimate_fit", "select_model_file", "normalize_model",
        "workspace_index", "workspace_search",
        "journal_append", "journal_read", "journal_recover",
        "checkpoint_save", "checkpoint_load", "recovery_report",
    ):
        assert action in result["actions"]

    # v1 requests (no protocol_version/params) still work unchanged.
    legacy = ENGINE.request({"id": "old", "action": "status"})
    assert legacy["ok"] is True
    assert legacy["event"] == "engine_status"
    assert legacy["state"]["engine"] == "talven-engine"

    unsupported = ENGINE.request(
        {"id": "future", "action": "status", "protocol_version": 99}
    )
    assert unsupported["ok"] is False
    assert unsupported["error_code"] == "unsupported_protocol"

    unknown = ENGINE.request({"id": "x", "action": "no_such_action"})
    assert unknown["ok"] is False
    assert unknown["event"] == "engine_error"
    assert "Unknown Talven engine action" in unknown["error"]


@pytest.mark.parametrize(
    "hardware",
    [pytest.param(index, id=f"hardware-{index}") for index in range(len(HARDWARE_REPORTS))],
)
def test_engine_fit_estimation_matches_python(hardware):
    report = HARDWARE_REPORTS[hardware]
    for files in FILE_SETS:
        for context in (None, 4096, 8192):
            expected = estimate_fit(files, context_size=context, hardware=report)
            response = ENGINE.estimate_fit(files, report, context)
            assert response["ok"] is True, response
            got = response["result"]
            for key, value in expected.items():
                if key == "runtime_estimate":
                    for sub_key, sub_value in value.items():
                        if sub_key in ("low_tokens_per_sec", "high_tokens_per_sec"):
                            assert abs(float(got[key][sub_key]) - float(sub_value)) <= 0.15
                        else:
                            assert got[key][sub_key] == sub_value
                else:
                    assert got[key] == value, (key, got[key], value)

            py_selection = select_model_file(files, context_size=context, hardware=report)
            rs_selection = ENGINE.select_model_file(files, report, context)
            assert rs_selection["ok"] is True
            if py_selection is None:
                assert rs_selection["result"] is None
            else:
                selected = rs_selection["result"]
                assert selected["key"] == py_selection["key"]
                assert selected["quant"] == py_selection["quant"]
                assert selected["size_bytes"] == py_selection["size_bytes"]
                assert selected["fits"] == py_selection["fits"]
                assert selected["recommendation"] == py_selection["recommendation"]
                assert [item["path"] for item in selected["files"]] == [
                    item["path"] for item in py_selection["files"]
                ]


def test_engine_selection_preferences_and_fallbacks_match_python():
    report = HARDWARE_REPORTS[0]
    for files in FILE_SETS:
        for preferred in ("", "Q8_0", "q4_k_m", "F16"):
            for allow_low in (False, True):
                expected = select_model_file(
                    files, hardware=report, preferred_quant=preferred,
                    allow_low_memory=allow_low,
                )
                response = ENGINE.select_model_file(
                    files, report, preferred_quant=preferred, allow_low_memory=allow_low,
                )
                assert response["ok"] is True
                got = response["result"]
                if expected is None:
                    assert got is None
                else:
                    assert got["quant"] == expected["quant"]
                    assert got["key"] == expected["key"]
                    assert got["fits"] == expected["fits"]


def _payloads():
    return [
        {
            "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
            "tags": ["gguf", "code", "license:apache-2.0", "uncensored"],
            "downloads": 1200,
            "likes": 42,
            "pipeline_tag": "text-generation",
            "cardData": {
                "license": "apache-2.0",
                "description": "A fine-tune uncensored coder model. 32768 tokens context.",
                "model-index": "release notes",
            },
            "siblings": [
                {"rfilename": "README.md", "size": 2000},
                {
                    "rfilename": "qwen2.5-coder-7b-instruct-q4_k_m.gguf",
                    "size": 4_000_000_000,
                    "lfs": {"sha256": "abc"},
                },
                {"rfilename": "qwen2.5-coder-7b-instruct-q8_0.gguf", "size": 8_000_000_000},
            ],
            "config": {"context_length": 32768},
        },
        {
            "id": "TheBloke/Model-7B-GGUF.IQ4_XS",
            "tags": ["gguf"],
            "gated": "auto",
            "private": False,
            "siblings": [
                {"rfilename": "model-IQ4_XS-00001-of-00002.gguf", "size": 1000, "sha256": "aa"}
            ],
        },
        {
            "id": "org/model",
            "tags": ["abliterated"],
            "cardData": {"summary": "Abliterated no refusals model"},
            "siblings": [{"path": "folder/model-f16.gguf", "size": 1234567}],
        },
    ]


@pytest.mark.parametrize("with_files", [False, True])
def test_engine_catalogue_normalisation_matches_python(with_files):
    for payload in _payloads():
        summary = normalize_model(payload, with_files=with_files)
        expected = summary.to_dict()
        response = ENGINE.normalize_model(payload, with_files=with_files)
        assert response["ok"] is True, response
        got = {key: value for key, value in response["result"].items() if key != "parameters"}
        assert set(got) == set(expected), (payload["id"], set(got) ^ set(expected))
        for key, value in expected.items():
            assert got[key] == value, (payload["id"], key, got[key], value)

        attached = _attach_fit(summary, HARDWARE_REPORTS[0])
        with_fit = ENGINE.normalize_model(
            payload, with_files=with_files, with_fit=True, hardware=HARDWARE_REPORTS[0]
        )
        assert with_fit["ok"] is True
        fit_result = with_fit["result"]
        if with_files:
            assert fit_result["fit"]["verdict"] == attached["fit"]["verdict"]
            assert fit_result["selected_file"] == attached["selected_file"]


def test_engine_rejects_malformed_catalogue_payload():
    response = ENGINE.normalize_model({"siblings": []})
    assert response["ok"] is False
    assert response["error_code"] == "malformed_response"


def test_engine_hash_verify_and_atomic_write(tmp_path):
    source = tmp_path / "model.gguf"
    data = b"talven model bytes " * 1000
    source.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()

    hashed = ENGINE.hash_file(source)
    assert hashed["ok"] is True
    assert hashed["result"]["sha256"] == digest
    assert hashed["result"]["size"] == len(data)

    missing = ENGINE.hash_file(tmp_path / "absent.bin")
    assert missing["ok"] is False
    assert missing["error_code"] == "not_found"

    target = tmp_path / "nested" / "model.gguf"
    bad = ENGINE.verify_and_place(
        source, target, expected_sha256="deadbeef", remove_on_mismatch=False
    )
    assert bad["ok"] is False
    assert bad["error_code"] == "checksum_mismatch"
    assert source.exists() and not target.exists()
    assert bad["result"]["size"] == len(data)

    bad_size = ENGINE.verify_and_place(source, target, expected_size=5)
    assert bad_size["error_code"] == "size_mismatch"

    placed = ENGINE.verify_and_place(
        source, target, expected_size=len(data), expected_sha256=digest
    )
    assert placed["ok"] is True
    assert placed["event"] == "verified_placed"
    assert placed["result"]["placed"] is True
    assert target.read_bytes() == data
    assert not source.exists()

    # A mismatch with remove_on_mismatch removes the partial and leaves no target.
    partial = tmp_path / "second.part"
    partial.write_bytes(b"corrupt")
    removed = ENGINE.verify_and_place(
        partial, tmp_path / "second.gguf", expected_sha256=digest, remove_on_mismatch=True
    )
    assert removed["error_code"] == "checksum_mismatch"
    assert not partial.exists()
    assert not (tmp_path / "second.gguf").exists()

    written = ENGINE.atomic_write(tmp_path / "state" / "settings.json", '{"ok": true}')
    assert written["ok"] is True
    assert json.loads((tmp_path / "state" / "settings.json").read_text(encoding="utf-8")) == {
        "ok": True
    }


def test_engine_workspace_index_and_search(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "data" / "models").mkdir(parents=True)
    (tmp_path / "src" / "main.py").write_text(
        "def hello():\n    return 'Needle in haystack'\n", encoding="utf-8"
    )
    (tmp_path / "src" / "lib.rs").write_text(
        "pub fn needle() {}\n// second needle line\n", encoding="utf-8"
    )
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("needle skipped", encoding="utf-8")
    (tmp_path / "data" / "models" / "weights.bin").write_bytes(b"needle\0binary")
    (tmp_path / "src" / "blob.bin").write_bytes(b"needle\0binary")

    indexed = ENGINE.workspace_index(tmp_path)
    assert indexed["ok"] is True
    paths = [entry["path"] for entry in indexed["result"]["files"]]
    assert "src/main.py" in paths
    assert "src/lib.rs" in paths
    assert not any("node_modules" in path or path.startswith("data/") for path in paths)
    main = next(entry for entry in indexed["result"]["files"] if entry["path"] == "src/main.py")
    assert main["language"] == "python"
    assert main["size"] > 0

    searched = ENGINE.workspace_search(tmp_path, "needle")
    assert searched["ok"] is True
    matches = searched["result"]["matches"]
    assert len(matches) == 3
    assert all(match["path"].startswith("src/") for match in matches)
    assert {match["path"] for match in matches} == {"src/main.py", "src/lib.rs"}
    assert all(match["line"] >= 1 and match["column"] >= 1 for match in matches)

    bounded = ENGINE.workspace_search(tmp_path, "needle", max_results=1)
    assert bounded["result"]["result_count"] == 1
    assert bounded["result"]["truncated"] is True

    sensitive = ENGINE.workspace_search(tmp_path, "NEEDLE", case_sensitive=True)
    assert sensitive["result"]["result_count"] == 0

    only_rust = ENGINE.workspace_search(tmp_path, "needle", extensions=["rs"])
    assert only_rust["result"]["result_count"] == 2

    missing_query = ENGINE.workspace_search(tmp_path, "")
    assert missing_query["ok"] is False
    assert missing_query["error_code"] == "invalid_params"

    missing_root = ENGINE.workspace_index(tmp_path / "does-not-exist")
    assert missing_root["ok"] is False
    assert missing_root["error_code"] == "not_found"


def test_engine_journal_checkpoints_and_recovery(tmp_path):
    journal = tmp_path / "events.jsonl"
    appended = ENGINE.journal_append(
        journal,
        [{"seq": 1, "type": "run_started"}, {"seq": 2, "type": "checkpoint"}],
    )
    assert appended["ok"] is True
    assert appended["result"]["appended"] == 2
    ENGINE.journal_append(journal, {"seq": 3, "type": "run_finished"})

    read = ENGINE.journal_read(journal)
    assert read["ok"] is True
    assert read["result"]["total"] == 3
    assert read["result"]["corrupt_lines"] == 0
    assert read["result"]["events"][2]["type"] == "run_finished"
    limited = ENGINE.journal_read(journal, offset=1, limit=1)
    assert limited["result"]["total"] == 2
    assert limited["result"]["events"][0]["seq"] == 2
    assert limited["result"]["truncated"] is True

    # A crash mid-append leaves a partial final line; reads ignore it and the
    # recovery action trims it without losing complete events.
    with journal.open("ab") as handle:
        handle.write(b'{"seq":4,"type":"half')
    corrupt = ENGINE.journal_read(journal)
    assert corrupt["result"]["total"] == 3
    assert corrupt["result"]["corrupt_lines"] == 1
    recovered = ENGINE.journal_recover(journal)
    assert recovered["ok"] is True
    assert recovered["result"]["recovered"] is True
    assert recovered["result"]["kept"] == 3
    clean = ENGINE.journal_read(journal)
    assert clean["result"]["corrupt_lines"] == 0
    assert clean["result"]["total"] == 3

    checks = tmp_path / "checkpoints"
    saved = ENGINE.checkpoint_save(checks, "active_run", {"task": "t1", "step": 3})
    assert saved["ok"] is True
    assert Path(saved["result"]["path"]).is_file()
    loaded = ENGINE.checkpoint_load(checks, "active_run.json")
    assert loaded["ok"] is True
    assert loaded["result"]["payload"] == {"task": "t1", "step": 3}
    escaped = ENGINE.checkpoint_save(checks, "../escape", {"x": 1})
    assert escaped["ok"] is False
    assert escaped["error_code"] == "invalid_params"
    missing = ENGINE.checkpoint_load(checks, "nope")
    assert missing["ok"] is False
    assert missing["error_code"] == "not_found"

    (checks / "broken.json").write_text("{not json", encoding="utf-8")
    (checks / ".partial.tmp").write_bytes(b"partial")
    with journal.open("ab") as handle:
        handle.write(b'{"seq":99')
    report = ENGINE.recovery_report(checks, journal=journal)
    assert report["ok"] is True
    result = report["result"]
    assert result["corrupt_checkpoints"] == 1
    assert result["journal"]["exists"] is True
    assert result["journal"]["needs_recovery"] is True
    names = {item["name"] for item in result["checkpoints"]}
    assert {"active_run.json", "broken.json", ".partial.tmp"} <= names


def test_engine_state_actions_preserve_catalogue_contract(tmp_path, monkeypatch):
    catalog_file = tmp_path / "talven_models.json"
    monkeypatch.setenv("TALVEN_ENGINE_CATALOG", str(catalog_file))
    # The engine subprocess reads TALVEN_ENGINE_CATALOG for persistence.
    client = TalvenEngineClient(ENGINE.executable)
    status = client.status()
    assert status["ok"] is True
    original = status["state"]["models"]
    assert len(original) == 4
    original[0]["label"] = "Contract Test Model"
    replaced = client.replace_models(original)
    assert replaced["ok"] is True
    assert replaced["event"] == "models_updated"
    assert catalog_file.is_file()
    again = client.status()
    assert again["state"]["models"][0]["label"] == "Contract Test Model"


def test_catalogue_module_parity_with_model_catalog_helpers():
    # Cross-check canonical keys used by the Rust normaliser against Python's
    # canonical_model_key for representative registry ids.
    from src.core.model_catalog import canonical_model_key

    for model_id in (
        "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
        "bartowski/Llama-3.1-8B-Instruct-GGUF",
        "TheBloke/Mistral-7B-Instruct-v0.2-GGUF",
        "unsloth/phi-4-GGUF:Q4_K_M",
        "TheBloke/Model-7B-GGUF.IQ4_XS",
        "org/model-8B-fp16",
        "Model_Q8_0_GGUF",
    ):
        payload = {"id": model_id, "siblings": []}
        response = ENGINE.normalize_model(payload)
        assert response["ok"] is True
        assert response["result"]["canonical_key"] == canonical_model_key(model_id)


def test_download_finalisation_uses_engine_verify_and_place(tmp_path, monkeypatch):
    from src.core.model_download import DownloadError, DownloadFile, _finalize_download

    monkeypatch.delenv("TALVEN_DISABLE_RUST_ENGINE", raising=False)
    monkeypatch.setenv("TALVEN_ENGINE_BINARY", str(ENGINE.executable))
    payload = b"downloaded gguf bytes"
    digest = hashlib.sha256(payload).hexdigest()

    partial = tmp_path / "model.gguf.part"
    partial.write_bytes(b"corrupt bytes")
    target = tmp_path / "model.gguf"
    item = DownloadFile(
        path="model.gguf", url="https://example.invalid/model.gguf",
        size=len(b"corrupt bytes"), sha256=digest, local_path=str(target),
    )
    with pytest.raises(DownloadError) as excinfo:
        _finalize_download(partial, target, item)
    assert excinfo.value.code == "checksum_mismatch"
    assert not partial.exists() and not target.exists()

    partial.write_bytes(payload)
    item.size = len(payload)
    _finalize_download(partial, target, item)
    assert not partial.exists()
    assert target.read_bytes() == payload

    # With the engine explicitly disabled the Python fallback behaves identically.
    monkeypatch.setenv("TALVEN_DISABLE_RUST_ENGINE", "1")
    fallback_partial = tmp_path / "fallback.gguf.part"
    fallback_target = tmp_path / "fallback.gguf"
    fallback_partial.write_bytes(payload)
    item2 = DownloadFile(
        path="fallback.gguf", url="https://example.invalid/x",
        size=len(payload), sha256=digest, local_path=str(fallback_target),
    )
    _finalize_download(fallback_partial, fallback_target, item2)
    assert fallback_target.read_bytes() == payload

    fallback_partial.write_bytes(b"bad")
    item3 = DownloadFile(
        path="fallback.gguf", url="https://example.invalid/x",
        size=3, sha256=digest, local_path=str(fallback_target),
    )
    with pytest.raises(DownloadError) as excinfo:
        _finalize_download(fallback_partial, fallback_target, item3)
    assert excinfo.value.code == "checksum_mismatch"
