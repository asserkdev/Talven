"""Tests for user-reported fixes: audit race, composer chips, bulk chat
delete, erase retries, settings overrides, toast kinds."""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def isolate_data(tmp_path, monkeypatch):
    from src.core import agent as agent_module
    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path)


def test_audit_registry_none_factory_is_warning_not_critical():
    from src.core.audit import SelfAudit
    report = SelfAudit(settings={}, registry_factory=lambda: None).run()
    reg = [c for c in report.checks if c["name"] == "registry"][0]
    assert reg["ok"] is True
    assert "starting" in reg["detail"]
    assert not [i for i in report.issues if i.severity == "critical"]
    assert report.score >= 95


def test_erase_retries_and_reports(tmp_path):
    from src.core.user_data import erase_forgeai_state
    (tmp_path / "a.json").write_text("{}", encoding="utf-8")
    (tmp_path / "projects").mkdir()
    (tmp_path / "projects" / "keep.txt").write_text("x", encoding="utf-8")
    result = erase_forgeai_state(tmp_path)
    assert "a.json" in result["removed"]
    assert "projects" in result["skipped"]
    assert result["errors"] == []
    assert (tmp_path / "projects" / "keep.txt").exists()
    assert tmp_path.exists()


def test_settings_overrides_apply():
    from src.core import agent as agent_module
    before = agent_module.RUN_BUDGET_SECONDS
    try:
        applied = agent_module.apply_settings_overrides({
            "run_budget_hours": 2, "max_continuations": 30,
            "stall_limit": 7, "keep_backups": 9, "notify_sound": False})
        assert applied["run_budget_hours"] == 7200
        assert agent_module.RUN_BUDGET_SECONDS == 7200
        assert agent_module.MAX_CONSECUTIVE_CONTINUATIONS == 30
        assert agent_module.STALL_LIMIT == 7
        from src.core.filesafety import _DEFAULT_KEEP
        import src.core.filesafety as filesafety_module
        assert filesafety_module._DEFAULT_KEEP == 9
        import src.tools.system_tool as system_module
        assert system_module._NOTIFY_SOUND is False
    finally:
        agent_module.RUN_BUDGET_SECONDS = before
        agent_module.MAX_CONSECUTIVE_CONTINUATIONS = 12
        agent_module.STALL_LIMIT = 4
        import src.core.filesafety as filesafety_module2
        filesafety_module2._DEFAULT_KEEP = 5
        import src.tools.system_tool as system_module2
        system_module2._NOTIFY_SOUND = True


def test_composer_chips_and_remove():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as m
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    win.show()
    win.navigate(1)
    from PyQt6.QtWidgets import QApplication as _QA
    _QA.processEvents()
    try:
        assert win.chips_container.isVisible() is False
        win.pending_attachments = [r"C:\x\a.py", r"C:\x\b.py"]
        win._refresh_attachment_label()
        assert win.chips_container.isVisible() is True
        # two chips + stretch
        assert win.chips_row.count() == 3
        win.remove_attachment(r"C:\x\a.py")
        assert win.pending_attachments == [r"C:\x\b.py"]
        assert win.chips_row.count() == 2
        win.remove_attachment(r"C:\x\b.py")
        assert win.chips_container.isVisible() is False
    finally:
        win.close()


def test_delete_all_chats_flow(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QMessageBox
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    try:
        win.conversations = [{"id": "1", "title": "A", "messages": []},
                             {"id": "2", "title": "B", "messages": []}]
        monkeypatch.setattr(QMessageBox, "question",
                            lambda *a, **k: QMessageBox.StandardButton.Yes)
        win.delete_all_chats()
        assert win.conversations == []
        assert json.loads((tmp_path / "conversations.json").read_text(
            encoding="utf-8")) == []
    finally:
        win.close()


def test_toast_kind_autoclassify():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as m
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    try:
        errors = []
        shown = []
        orig_toast = m.Toast
        def fake_toast(parent, text, kind="normal", animated=True, duration_ms=4000):
            shown.append(kind)
            raise RuntimeError("stop here")
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(m, "Toast", fake_toast)
        try:
            win.show_toast("Could not save file")
        except RuntimeError:
            pass
        try:
            win.show_toast("Task created successfully")
        except RuntimeError:
            pass
        try:
            win.show_toast("Just a note")
        except RuntimeError:
            pass
        monkeypatch.undo()
        assert shown == ["error", "success", "normal"], shown
    finally:
        win.close()


def test_new_settings_wired():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as m
    app = QApplication.instance() or QApplication([])
    win = m.ForgeAIWindow()
    try:
        for key in ("run_budget_hours", "max_continuations", "stall_limit",
                    "keep_backups", "notify_sound", "confirm_bulk_delete",
                    "toast_seconds", "notify_background", "default_image_preset",
                    "recall_limit", "max_tree_depth", "max_bg_jobs"):
            assert key in win.settings, f"missing default: {key}"
        # recall depth reaches the agent
        from unittest.mock import MagicMock
        from src.core.agent import Agent
        provider = MagicMock()
        agent = Agent(provider, "forgeai", project_path=".", recall_limit=3)
        assert agent.recall_limit == 3
        # bulk delete can skip confirmation
        win.settings["confirm_bulk_delete"] = False
        win.conversations = [{"id": "1", "title": "X", "messages": []}]
        win.delete_all_chats()
        assert win.conversations == []
    finally:
        win.close()
