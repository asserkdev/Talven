"""Headless GUI checks for the integrated Download & Use model workflow."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _window(app, monkeypatch, tmp_path):
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    return m.TalvenWindow()


def _all_text(widget):
    from PyQt6.QtWidgets import QLabel, QPushButton
    texts = []
    for child in widget.findChildren((QLabel, QPushButton)):
        texts.append(child.text())
        texts.append(child.toolTip())
    return "\n".join(texts)


def test_models_page_exposes_providers_and_honest_compatibility(app, monkeypatch, tmp_path):
    from src.core.model_catalog import sample_models
    from src.core.model_fit import select_model_file

    monkeypatch.setattr("src.core.model_install.read_selection", lambda *a, **k: None)
    monkeypatch.setattr("src.core.model_install.library_usage", lambda *a, **k: {
        "success": True, "base": str(tmp_path / "models"), "models": [], "total_bytes": 0,
        "total_mib": 0,
    })
    win = _window(app, monkeypatch, tmp_path)
    try:
        win.refresh_models()
        providers = [win.model_library_provider.itemData(i)
                     for i in range(win.model_library_provider.count())]
        assert providers == ["all", "huggingface", "ollama", "modelscope"]
        assert win.settings.get("close_to_tray") is False
        assert win.tray is None

        files = [{"path": "qwen2.5-coder-q4_k_m.gguf", "size": 4_680_000_000,
                  "sha256": "a" * 64, "quant": "Q4_K_M"}]
        selected = select_model_file(files, hardware={
            "ram": {"total_mib": 16_000, "available_mib": 12_000},
            "storage": {"free_mib": 100_000}, "cpu": {"physical_cores": 8},
            "gpus": [], "runtime": {"cpu": True},
        })
        payload = {
            "success": True, "count": 1, "source": "Hugging Face + ModelScope",
            "provider_errors": {"ollama": {"message": "offline"}},
            "results": [{
                "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
                "source": "huggingface", "provider_label": "Hugging Face",
                "sources": [{"provider": "huggingface"}, {"provider": "modelscope"}],
                "title": "Qwen2.5-Coder-7B-Instruct-GGUF",
                "publisher": "Qwen", "license": "apache-2.0",
                "context_length": 32768, "context_source": "model card",
                "downloads": 10, "updated": "2025-01-01", "files": files,
                "selected_file": selected and {"quant": selected["quant"],
                                               "size_mib": selected["size_mib"],
                                               "path": files[0]["path"]},
                "fit": selected["fit"],
                "metadata": {"registry_reported": {"has_checksum": True}},
            }],
        }
        win._show_model_library_results(payload)
        text = _all_text(win.models_container)
        assert "other source" in text
        assert "Q4_K_M" in text
        assert "Download & Use" in text
        assert "Unavailable sources: ollama" in win.model_library_status.text()
    finally:
        win._quitting = True
        win.close()


def test_saved_model_card_shows_verified_and_missing_states(app, monkeypatch, tmp_path):
    selection = {
        "model_id": "pub/repo-GGUF", "label": "repo-GGUF", "provider": "huggingface",
        "role": "coding", "model_ref": str(tmp_path / "model.gguf"),
        "smoke_test": {"ok": True},
    }
    monkeypatch.setattr("src.core.model_install.read_selection", lambda *a, **k: selection)
    monkeypatch.setattr("src.core.model_install.verify_installed_model", lambda *a, **k: {
        "ok": False, "issue": "missing_model", "model_id": "pub/repo-GGUF",
        "error": "The selected model file is missing.",
        "action": "Re-download the model or choose another model to use.",
    })
    monkeypatch.setattr("src.core.model_install.library_usage", lambda *a, **k: {
        "success": True, "base": str(tmp_path / "models"),
        "models": [{"name": "repo-GGUF", "model_id": "pub/repo-GGUF",
                    "total_bytes": 4 * 1024 * 1024, "partial_bytes": 0}],
        "total_bytes": 4 * 1024 * 1024, "total_mib": 4.0,
    })
    win = _window(app, monkeypatch, tmp_path)
    try:
        win.refresh_models()
        text = _all_text(win.models_container)
        assert "NEEDS ATTENTION" in text
        assert "selected model file is missing" in text
        assert "Re-verify" in text
        assert "Remove" in text
    finally:
        win._quitting = True
        win.close()
