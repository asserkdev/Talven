"""Section 19.12 acceptance tests for the rebuilt Talven UI."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _make_window(app, monkeypatch, tmp_path, settings=None):
    import src.gui.main as m
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)
    monkeypatch.setattr(m, "TERMINAL_HISTORY_FILE", tmp_path / "terminal.json")
    if settings:
        (tmp_path / "settings.json").write_text(
            json.dumps(settings), encoding="utf-8")
    win = m.TalvenWindow()
    return win


def _dispose(win):
    try:
        win._quitting = True
        win.close()
        win.deleteLater()
    except Exception:
        pass


def test_single_integrated_sidebar_and_hidden_inspector(app, monkeypatch, tmp_path):
    win = _make_window(app, monkeypatch, tmp_path)
    try:
        win.show()
        app.processEvents()
        assert win.sidebar.objectName() == "Sidebar"
        # The conversation list lives inside the one integrated sidebar.
        assert win.sidebar.isAncestorOf(win.chat_list)
        assert win.sidebar.isAncestorOf(win.sidebar_new_chat)
        assert len(win.nav_buttons) == 11
        assert win.stack.count() == 11
        # No permanently allocated inspector until explicitly opened.
        assert not win.inspector.isVisible()
        assert win.inspector.parent() is win
        # Top bar carries identity, context and compact global controls.
        assert win.logo_button is not None
        assert win.header_project is not None
        assert win.ai_status.toolTip()
        assert win.sidebar_toggle.toolTip()
        assert win.inspector_toggle.toolTip()
    finally:
        _dispose(win)


def test_sidebar_collapse_persists_and_keeps_draft(app, monkeypatch, tmp_path):
    from src.gui.ui import motion
    win = _make_window(app, monkeypatch, tmp_path)
    old_reduce = motion.reduce_motion()
    try:
        motion.set_reduce_motion(True)
        win.show()
        win.new_chat()
        app.processEvents()
        draft = "half-written message that must survive"
        win.input.setPlainText(draft)
        active_id = win.active_conversation["id"]
        win.navigate(0)
        win.toggle_sidebar()
        app.processEvents()
        assert win.sidebar.width() == motion_width(win, narrow=True)
        assert win._sidebar_collapsed is True
        assert win.settings["sidebar_collapsed"] is True
        persisted = json.loads(
            (tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert persisted["sidebar_collapsed"] is True
        assert win.input.toPlainText() == draft
        assert win.active_conversation["id"] == active_id
        win.toggle_sidebar()
        app.processEvents()
        assert win.sidebar.width() == motion_width(win, narrow=False)
        assert win.settings["sidebar_collapsed"] is False
        assert win.input.toPlainText() == draft
    finally:
        motion.set_reduce_motion(old_reduce)
        _dispose(win)


def motion_width(win, *, narrow):
    from src.gui.ui.shell import SIDEBAR_NARROW, SIDEBAR_WIDE
    return SIDEBAR_NARROW if narrow else SIDEBAR_WIDE


def test_inspector_overlay_does_not_squeeze_workspace(app, monkeypatch, tmp_path):
    from src.gui.ui import motion
    win = _make_window(app, monkeypatch, tmp_path)
    old_reduce = motion.reduce_motion()
    try:
        motion.set_reduce_motion(True)
        win.resize(1400, 900)
        win.show()
        win.navigate(1)
        app.processEvents()
        stack_before = win.stack.width()
        chat_before = win.chat_page.width()
        win.toggle_inspector()
        app.processEvents()
        assert win.inspector.isVisible()
        assert win.stack.width() == stack_before
        assert win.chat_page.width() == chat_before
        assert win.inspector.parent() is win
        win.toggle_inspector()
        app.processEvents()
        assert not win.inspector.isVisible()
        assert win.stack.width() == stack_before
    finally:
        motion.set_reduce_motion(old_reduce)
        _dispose(win)


def test_greeting_uses_display_name_and_local_time_only_on_empty_new_chat(
        app, monkeypatch, tmp_path):
    from datetime import datetime
    win = _make_window(app, monkeypatch, tmp_path,
                       settings={"display_name": "Alex"})
    try:
        win.resize(1366, 768)
        win.show()
        win.new_chat()
        app.processEvents()
        hour = datetime.now().hour
        daypart = ("Good morning" if hour < 12 else
                   "Good afternoon" if hour < 18 else "Good evening")
        assert win.welcome_greeting.text() == f"{daypart}, Alex."
        assert win.welcome_card.isVisible()
        assert not win.chat_scroll.isVisible()

        # Blank name still gives a time-aware greeting.
        win.settings["display_name"] = ""
        win._ui_pages.update_welcome(win)
        assert win.welcome_greeting.text() == f"{daypart}."

        # A real conversation never shows the welcome greeting.
        win.conversations.insert(0, {
            "id": "old-1", "title": "Existing project notes",
            "created": 1, "updated": 1,
            "messages": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "hi"},
            ],
        })
        win.active_conversation = win.conversations[0]
        win.render_conversation()
        win._ui_pages.update_welcome(win)
        app.processEvents()
        assert not win.welcome_card.isVisible()
        assert win.chat_scroll.isVisible()
        hero_labels = [w.text() for w in win.chat_page.findChildren(
            type(win.welcome_greeting)) if w.isVisible()]
        assert not any("Good morning" in t or "Good evening" in t
                       or "Good afternoon" in t for t in hero_labels)
    finally:
        _dispose(win)


def test_all_pages_use_new_design_system_and_responsive_sizes(
        app, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QLabel, QScrollArea
    win = _make_window(app, monkeypatch, tmp_path)
    try:
        win.show()
        titles = []
        for index in range(win.stack.count()):
            page = win.stack.widget(index)
            if index == 1:
                titles.append(win.chat_title.text())
                continue
            labels = [lab.text() for lab in page.findChildren(QLabel)
                      if lab.objectName() == "PageTitle"]
            assert labels, f"page {index} has no new PageTitle header"
            titles.append(labels[0])
            if index == 6:
                from PyQt6.QtWidgets import QTabWidget
                tabs = page.findChild(QTabWidget)
                assert tabs is not None
                assert tabs.tabPosition() == QTabWidget.TabPosition.West
        assert titles == ["Home", "New conversation", "Tasks", "Projects",
                          "Memory", "Tools", "Artifacts", "Agents", "Models",
                          "System Health", "Activity"]

        for width, height in ((1366, 768), (1600, 900), (1920, 1080)):
            win.resize(width, height)
            app.processEvents()
            assert win.sidebar.width() == 236
            assert win.stack.width() >= width - 236 - 8
            for index in range(win.stack.count()):
                win.navigate(index)
                app.processEvents()
                page = win.stack.currentWidget()
                for area in page.findChildren(QScrollArea):
                    if area.objectName() == "ChatScroll" and area.widgetResizable():
                        assert area.horizontalScrollBar().maximum() == 0, (
                            f"horizontal overflow on page {index} at {width}x{height}")
    finally:
        _dispose(win)


def test_logo_click_spins_and_navigates_home_with_reduce_motion(app, monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from src.gui.ui import motion
    win = _make_window(app, monkeypatch, tmp_path)
    old_reduce = motion.reduce_motion()
    try:
        win.show()
        win.navigate(3)
        app.processEvents()
        motion.set_reduce_motion(False)
        QTest.mouseClick(win.logo_button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.stack.currentIndex() == 0
        anim = getattr(win.logo_button, "_talven_anim", None)
        assert anim is not None
        assert anim.startValue() == 0.0 and anim.endValue() == 360.0

        motion.set_reduce_motion(True)
        win.navigate(4)
        win.logo_button._angle = 0.0
        win.logo_button._talven_anim = None
        QTest.mouseClick(win.logo_button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert win.stack.currentIndex() == 0
        assert win.logo_button._talven_anim is None
        assert win.logo_button._angle == 0.0
    finally:
        motion.set_reduce_motion(old_reduce)
        _dispose(win)


def test_icons_are_bundled_vectors_without_emoji_nav_controls(app, monkeypatch, tmp_path):
    from src.gui.ui import icons
    win = _make_window(app, monkeypatch, tmp_path)
    emoji = re.compile(
        "[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")
    try:
        from pathlib import Path as _Path
        icon_dir = _Path(icons.ICON_DIR)
        svgs = list(icon_dir.glob("*.svg"))
        assert len(svgs) >= 60
        assert (icon_dir / "LICENSE-lucide.txt").exists()
        # Bundled SVGs must not reference the network.
        for svg in svgs[:10]:
            text = svg.read_text(encoding="utf-8")
            assert "http://" not in text.replace(
                "http://www.w3.org/2000/svg", "")
            assert "https://" not in text
        for button in win.nav_buttons:
            assert not button.icon().isNull()
            assert button.toolTip().strip()
            assert button.accessibleName().strip()
            assert not emoji.search(button.text())
        assert not win.logo_button._logo.isNull() or win.logo_button.toolTip()
        for icon_name in ("home", "chat", "tasks", "projects", "artifacts",
                          "models", "agents", "memory", "tools", "activity",
                          "health", "settings", "send", "stop"):
            assert not icons.semantic_icon(icon_name, size=16).isNull()
    finally:
        _dispose(win)


def test_motion_system_and_reduce_motion():
    from src.gui.ui import motion
    from src.gui.ui.tokens import EASING, MOTION, MOTION_STATES
    old_reduce = motion.reduce_motion()
    try:
        for key in ("fast", "medium", "slow"):
            assert 40 <= MOTION[key] <= 600
        assert "standard" in EASING and "entrance" in EASING
        assert MOTION_STATES
        motion.set_reduce_motion(False)
        assert motion.duration("fast") == MOTION["fast"]
        motion.set_reduce_motion(True)
        assert motion.duration("fast") == 0
        assert motion.duration("slow") == 0
        spinner = motion.Spinner()
        assert spinner.is_busy() is False
        spinner.start()
        assert spinner.is_busy() is True
        spinner.stop()
        assert spinner.is_busy() is False
    finally:
        motion.set_reduce_motion(old_reduce)


def test_loading_indicator_tracks_real_generation_activity(app, monkeypatch, tmp_path):
    win = _make_window(app, monkeypatch, tmp_path)
    try:
        win.show()
        win.new_chat()
        app.processEvents()
        conv_id = win.active_conversation["id"]
        assert not win.composer.loading_indicator.isVisible()
        # Simulate an active run for the visible chat.
        win.workers[conv_id] = object()
        win._update_stop_visibility()
        app.processEvents()
        assert win.composer.loading_indicator.isVisible()
        assert win.composer.loading_indicator.spinner.is_busy()
        assert win.stop_button.isVisible()
        assert win.composer.activity_status.text() == "Thinking"

        for label in ("Searching", "Reading files", "Writing", "Testing",
                      "Finishing", "Waiting for your input"):
            win.on_activity(label, conv_id)
            app.processEvents()
            assert win.composer.activity_status.text() == label
            assert win.composer.loading_indicator.label.text() == label
            assert win.composer.loading_indicator.spinner.is_busy()
            assert win.stop_button.isEnabled()

        win.workers.pop(conv_id, None)
        win._update_stop_visibility()
        app.processEvents()
        assert not win.composer.loading_indicator.isVisible()
        assert not win.composer.loading_indicator.spinner.is_busy()
        assert win.send_button.isVisible()
    finally:
        _dispose(win)


def test_artifacts_list_metadata_navigation_and_no_silent_project_writes(
        app, monkeypatch, tmp_path):
    win = _make_window(app, monkeypatch, tmp_path)
    project = tmp_path / "proj"
    (project / "deep" / "folder").mkdir(parents=True)
    long_name = "a-very-long-generated-report-name-that-needs-a-tooltip.md"
    target = project / "deep" / "folder" / long_name
    target.write_text("# report\nline two\n", encoding="utf-8")
    (project / "app.py").write_text("print('hi')\n", encoding="utf-8")
    before = {str(p.relative_to(project)): p.stat().st_mtime_ns
              for p in project.rglob("*") if p.is_file()}
    try:
        win.project_path = project
        win.resize(900, 700)
        win.show()
        win.navigate(6)
        app.processEvents()
        win.refresh_workspace_artifacts()
        app.processEvents()
        tabs = win.workspace_tabs
        assert tabs.tabPosition() == tabs.TabPosition.West
        assert tabs.count() >= 15
        assert win.workspace_artifact_list.count() == 2
        items = [win.workspace_artifact_list.item(i)
                 for i in range(win.workspace_artifact_list.count())]
        from PyQt6.QtCore import Qt
        by_name = {}
        for item in items:
            path = item.data(Qt.ItemDataRole.UserRole)
            by_name[Path(str(path)).name] = item
            assert not item.icon().isNull()
            assert item.toolTip()
            assert "Modified:" in item.toolTip()
            assert "Size:" in item.toolTip()
        long_item = by_name[long_name]
        assert long_name in long_item.toolTip()
        assert "KB" in long_item.text() or "B" in long_item.text()
        assert " " in long_item.text()  # metadata second line
        assert win.workspace_artifact_source.placeholderText()

        win.workspace_artifact_list.setCurrentItem(long_item)
        win.open_workspace_artifact(long_item, None)
        app.processEvents()
        assert "report" in win.workspace_artifact_source.toPlainText()
        assert long_name in win.workspace_artifact_path.text()
        assert "Modified" in win.workspace_artifact_meta.text()
        for attr in ("workspace_artifact_preview_btn",
                     "workspace_artifact_copy_btn"):
            assert getattr(win, attr) is not None
        # Search/filter still works.
        win.artifact_type.setCurrentText("Images")
        app.processEvents()
        assert win.workspace_artifact_list.count() == 0
        assert "No artifacts match" in win.workspace_artifact_source.toPlainText()
        win.artifact_type.setCurrentText("All")
        app.processEvents()
        assert win.workspace_artifact_list.count() == 2
        for i in range(win.workspace_artifact_list.count()):
            candidate = win.workspace_artifact_list.item(i)
            if long_name in candidate.toolTip():
                win.workspace_artifact_list.setCurrentItem(candidate)
                break

        # Save As goes only to the chosen destination, never the project.
        dest = tmp_path / "exports" / long_name
        result = win.save_workspace_artifact_as(str(dest))
        assert result["ok"] is True and dest.exists()
        assert dest.read_text(encoding="utf-8") == target.read_text(encoding="utf-8")
        after = {str(p.relative_to(project)): p.stat().st_mtime_ns
                 for p in project.rglob("*") if p.is_file()}
        assert before == after
    finally:
        _dispose(win)


def test_settings_dialog_search_save_reset_and_new_controls(app, monkeypatch, tmp_path):
    import src.gui.main as m
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(m, "DATA", tmp_path)
    dialog = m.SettingsDialog({"display_name": "Alex"})
    try:
        assert dialog.display_name.text() == "Alex"
        for attr in ("reduce_motion", "tray_enabled", "close_to_tray",
                     "keep_engine_running", "notify_system",
                     "quick_prompt_shortcut", "default_work_mode"):
            assert hasattr(dialog, attr), attr
        assert dialog.reduce_motion.isChecked() is False
        assert dialog.tray_enabled.isChecked() is False
        assert dialog.close_to_tray.isChecked() is False
        assert dialog.keep_engine_running.isChecked() is False
        assert dialog.default_work_mode.currentText() == "Build"
        assert dialog.save_state_label.text() == "All changes saved"

        dialog.display_name.setText("Sam")
        dialog.reduce_motion.setChecked(True)
        assert dialog.save_state_label.text() == "Unsaved changes"
        dialog.search_edit.setText("motion")
        app.processEvents()
        visible = [g["title"] for g in dialog._groups
                   if g["frame"].isVisibleTo(dialog)]
        assert visible == ["Appearance & Motion"]
        dialog.search_edit.setText("zzzz-no-such-setting")
        app.processEvents()
        assert dialog.empty_label.isVisibleTo(dialog)
        dialog.search_edit.setText("")
        app.processEvents()
        assert len([g for g in dialog._groups
                    if g["frame"].isVisibleTo(dialog)]) >= 9

        dialog.save()
        saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert saved["display_name"] == "Sam"
        assert saved["reduce_motion"] is True
        assert saved["tray_enabled"] is False

        dialog2 = m.SettingsDialog({"display_name": "Sam", "reduce_motion": True})
        dialog2.reset_defaults()
        assert dialog2.display_name.text() == ""
        assert dialog2.reduce_motion.isChecked() is False
        assert "Defaults restored" in dialog2.save_state_label.text()
        # Reset alone does not write until save.
        still = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
        assert still["display_name"] == "Sam"
        dialog2.close()
    finally:
        dialog.close()
