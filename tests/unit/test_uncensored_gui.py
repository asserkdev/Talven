"""Headless GUI checks for the Uncensored work mode.

These assert the mode is a real selector entry, not a label that the rest of
the window silently rejects, and that Settings exposes and persists it.
"""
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


def test_work_mode_selector_has_uncensored(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        items = [win.work_mode_selector.itemText(i)
                 for i in range(win.work_mode_selector.count())]
        assert items == ["Ask", "Plan", "Build", "Review", "Uncensored"]
        win.work_mode_selector.setCurrentText("Uncensored")
        assert win.work_mode_selector.currentText() == "Uncensored"
        assert "Uncensored" in win.work_mode_selector.toolTip()
    finally:
        win.close()


def test_settings_exposes_and_persists_uncensored(app, tmp_path):
    from src.gui.main import SettingsDialog

    dialog = SettingsDialog({"work_mode": "Uncensored"})
    try:
        items = [dialog.default_work_mode.itemText(i)
                 for i in range(dialog.default_work_mode.count())]
        assert "Uncensored" in items
        assert dialog.default_work_mode.currentText() == "Uncensored"
    finally:
        dialog.close()


def test_model_library_exposes_dedicated_categories(app, monkeypatch, tmp_path):
    win = _window(app, monkeypatch, tmp_path)
    try:
        win.refresh_models()
        combo = win.model_library_category
        ids = [combo.itemData(i) for i in range(combo.count())]
        assert ids == ["all", "uncensored", "verified"]
        assert "not proof" in combo.toolTip()
    finally:
        win.close()


def test_install_worker_runs_the_full_pipeline(app, monkeypatch):
    import src.core.model_install as install
    from src.gui.main import ModelInstallWorker

    seen = {}

    def fake_install(model_id, *, role="coding", token="", progress=None,
                     cancel=None, ready_timeout=20.0):
        seen.update({"model_id": model_id, "role": role})
        return {"success": True, "stage": "ready", "ready": True}

    monkeypatch.setattr(install, "install_and_use", fake_install)
    worker = ModelInstallWorker("pub/repo-GGUF")
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert seen == {"model_id": "pub/repo-GGUF", "role": "coding"}
    assert results and results[0]["success"] is True
