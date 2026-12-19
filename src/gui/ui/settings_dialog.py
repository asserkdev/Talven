"""Searchable control-centre Settings screen (Sections 19.2 and 20.4).

Every control on this screen has a real runtime effect, a documented default,
and validation.  Groups follow the Section 20.4 control-centre layout; the
obsolete manual ``model_repo`` text field is gone in favour of the unified
Model chooser and one managed **Model storage location**.  Developer &
Diagnostics holds the opt-in Developer Mode switch, readable log level and the
support-bundle / diagnostics viewer actions.

All legacy widget attribute names, the ``changed`` signal, ``save()`` and
``remove_all_data()`` stay compatible with controller code and existing tests.
"""
from __future__ import annotations

import ast
import time
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from . import icons
from .motion import apply_icon
from .tokens import build_stylesheet

WORK_MODES = ("Ask", "Plan", "Build", "Review", "Uncensored")
CODING_WORKFLOWS = ("Auto", "Sprint", "Project", "Mission")
THEMES = ("Obsidian", "Graphite", "Midnight", "Light")
ACCENTS = ("Electric Blue", "Violet", "Cyan", "Emerald", "Amber")
DENSITIES = ("Comfortable", "Compact", "Spacious")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class _TemperatureSpin(QSpinBox):
    """Legacy temperature widget: integer tenths displayed as 0.0-10.0."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setSingleStep(1)
        self.setSuffix("")

    def value(self):
        return super().value() / 10.0

    def setValue(self, value):  # noqa: N802 (Qt API)
        super().setValue(int(round(float(value) * 10)))


def _model_repo_default() -> str:
    try:
        from src.gui.main import MODEL_REPO
        return str(MODEL_REPO)
    except Exception:
        return "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m"


def _app_version() -> str:
    try:
        from src.gui import main as _main
        for name in ("APP_VERSION", "VERSION", "__version__"):
            value = getattr(_main, name, "")
            if value:
                return str(value)
    except Exception:
        pass
    try:
        from src import __version__ as version
        return str(version)
    except Exception:
        return "dev"


def _dialog_defaults() -> dict:
    return {
        "display_name": "",
        "start_home": True,
        "auto_title": True,
        "show_timestamps": False,
        "stream": True,
        "enter_to_send": True,
        "auto_read": False,
        "theme": "Obsidian",
        "accent": "Electric Blue",
        "density": "Comfortable",
        "font_size": 14,
        "animations": True,
        "reduce_motion": False,
        "model_repo": _model_repo_default(),
        "server_host": "127.0.0.1",
        "server_port": 8081,
        "ctx_size": 2048,
        "threads": 8,
        "temperature": 0.2,
        "response_max_tokens": 768,
        "model_profile": "balanced",
        "coding_workflow": "Auto",
        "elite_workflow": "Review",
        "cloud_provider": "None",
        "cloud_api_key": "",
        "cloud_model": "",
        "image_provider": "None",
        "image_endpoint": "",
        "image_api_key": "",
        "default_image_preset": "icon",
        "vision_provider": "None",
        "vision_endpoint": "http://127.0.0.1:18420",
        "memory_enabled": True,
        "recall_limit": 10,
        "hide_technical": True,
        "max_tree_depth": 4,
        "allow_tools": True,
        "show_run_plan": True,
        "task_max_minutes": 30,
        "task_max_tool_calls": 12,
        "task_max_files": 20,
        "chatbot_mode": False,
        "desktop_operator_enabled": True,
        "autonomy_level": "Full project",
        "work_mode": "Build",
        "max_autonomous_phases": 360,
        "max_bg_jobs": 5,
        "confirm_bulk_delete": True,
        "notify_background": True,
        "notify_system": True,
        "notify_sound": True,
        "toast_seconds": 4,
        "close_to_tray": False,
        "tray_enabled": False,
        "keep_engine_running": False,
        "quick_prompt_shortcut": "Ctrl+Alt+Space",
        "debug": False,
        "developer_mode": False,
        "developer_log_level": "INFO",
        "developer_log_max_mb": 8,
        "run_budget_hours": 5,
        "max_continuations": 12,
        "stall_limit": 4,
        "keep_backups": 5,
        "model_storage_dir": "",
        "max_parallel_agents": 3,
        "orchestrator_allow_remote": False,
        "orchestrator_unload_idle": True,
        "orchestrator_ram_reserve_pct": 15,
        "allow_outside_workspace": False,
        "command_timeout_seconds": 120,
        "command_output_cap": 65536,
        "command_redact_env": True,
    }


def _resolve_work_mode(settings: dict) -> str:
    saved = str(settings.get("work_mode", "") or "")
    if saved not in WORK_MODES:
        saved = {"Read-only": "Ask", "Balanced": "Plan",
                 "Full project": "Build"}.get(
                     settings.get("autonomy_level"), "Build")
    return saved


def _fmt_default(value) -> str:
    if isinstance(value, bool):
        return "On" if value else "Off"
    if value in ("", None):
        return "Empty"
    return str(value)


class SettingsDialog(QDialog):
    changed = pyqtSignal(dict)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = dict(settings) if isinstance(settings, dict) else {}
        self._rows: list[dict] = []
        self._groups: list[dict] = []
        self._binds: list[tuple[str, QWidget]] = []
        self._suspend_track = True
        self._search_query = ""
        self.confirm_actions = True
        self._storage_busy = False

        self.setWindowTitle("Talven Settings")
        self.resize(1040, 780)
        self.setMinimumSize(780, 580)

        try:
            self.setStyleSheet(build_stylesheet(self.settings))
        except Exception:
            pass

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------------------------------------------------- header
        header = QFrame()
        header.setObjectName("SettingsHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(26, 18, 26, 16)
        header_layout.setSpacing(8)
        title = QLabel("Settings")
        title.setObjectName("SettingsTitle")
        header_layout.addWidget(title)
        subtitle = QLabel(
            "Search, review and save Talven's behavior. Every control here has "
            "a real effect; each row shows its default and whether a change "
            "applies immediately or after a restart.")
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SettingsSearch")
        self.search_edit.setPlaceholderText(
            "Search settings (e.g. motion, tray, model, storage, shortcut)...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search settings")
        self.search_edit.setToolTip(
            "Filter settings by name, category, description, default or keyword")
        try:
            self.search_edit.addAction(
                icons.semantic_icon("search", color="#8f9bb3", size=16),
                QLineEdit.ActionPosition.LeadingPosition)
        except Exception:
            pass
        self.search_edit.textChanged.connect(self._apply_search)
        search_row.addWidget(self.search_edit, 1)
        header_layout.addLayout(search_row)
        root.addWidget(header)

        # ---------------------------------------------------------- body
        scroll = QScrollArea()
        scroll.setObjectName("ChatScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self._body_layout = QVBoxLayout(body)
        self._body_layout.setContentsMargins(26, 18, 26, 22)
        self._body_layout.setSpacing(14)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        self._build_groups()

        self.empty_label = QLabel("No settings match that search.")
        self.empty_label.setObjectName("SettingsEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setVisible(False)
        self._body_layout.addWidget(self.empty_label)
        self._body_layout.addStretch(1)

        # ---------------------------------------------------------- footer
        footer = QFrame()
        footer.setObjectName("SettingsFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(22, 12, 22, 12)
        footer_layout.setSpacing(10)
        self.save_state_label = QLabel("All changes saved")
        self.save_state_label.setObjectName("SaveState")
        self.save_state_label.setProperty("state", "saved")
        self.save_state_label.setAccessibleName("Settings save state")
        footer_layout.addWidget(self.save_state_label)
        footer_layout.addStretch(1)

        self.reset_defaults_button = QPushButton("Restore defaults")
        self.reset_defaults_button.setObjectName("SecondaryButton")
        self.reset_defaults_button.setToolTip(
            "Reset every setting on this screen to its default value. "
            "Nothing is written until you save. The model storage location "
            "is never moved by a reset.")
        try:
            apply_icon(self.reset_defaults_button, "rotate-ccw", "#c8d0e0", 15)
        except Exception:
            pass
        self.reset_defaults_button.clicked.connect(self.reset_defaults)
        footer_layout.addWidget(self.reset_defaults_button)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save |
            QDialogButtonBox.StandardButton.Cancel)
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        save_btn.setText("Save changes")
        save_btn.setObjectName("PrimaryButton")
        cancel_btn = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.setObjectName("GhostButton")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        footer_layout.addWidget(buttons)
        root.addWidget(footer)

        self._sync_developer_controls()
        self._refresh_storage_labels()
        self._refresh_default_model_label()
        self._initial_values = self._collect()
        self._suspend_track = False
        self._set_save_state("All changes saved", "saved")

    # ------------------------------------------------------------ helpers
    def _value(self, key: str, defaults: dict):
        if key == "work_mode":
            return _resolve_work_mode(self.settings)
        if key in self.settings and self.settings[key] is not None:
            return self.settings[key]
        return defaults[key]

    def _group(self, title: str, subtitle: str = ""):
        frame = QFrame()
        frame.setObjectName("SettingsGroup")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(4)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setObjectName("Muted")
            sub.setWordWrap(True)
            layout.addWidget(sub)
        layout.addSpacing(4)
        self._body_layout.addWidget(frame)
        group = {"frame": frame, "title": title, "layout": layout,
                 "rows": []}
        self._groups.append(group)
        return group

    def _meta_text(self, default, restart: bool, applied: str,
                   validation: str) -> str:
        parts = [f"Default: {_fmt_default(default)}"]
        parts.append("Requires restart" if restart else applied)
        if validation:
            parts.append(validation)
        return " \u00b7 ".join(parts)

    def _add_entry(self, group, row_widget, haystack: str):
        group["layout"].addWidget(row_widget)
        entry = {"widget": row_widget, "text": haystack.lower()}
        group["rows"].append(entry)
        self._rows.append(entry)
        return entry

    def _row_widget(self, group, label_text: str, body: QWidget,
                    note: str = "", keywords: str = "", *,
                    default=None, restart: bool = False,
                    applied: str = "Applies immediately",
                    validation: str = "", label_width: int = 250):
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(12)
        label = QLabel(label_text)
        label.setObjectName("SettingLabel")
        label.setFixedWidth(label_width)
        label.setWordWrap(True)
        line.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        body.setAccessibleName(label_text)
        line.addWidget(body, 1)
        outer.addLayout(line)
        if note:
            note_label = QLabel(note)
            note_label.setObjectName("SettingNote")
            note_label.setWordWrap(True)
            note_label.setContentsMargins(label_width + 12, 0, 0, 0)
            outer.addWidget(note_label)
        meta_text = self._meta_text(default, restart, applied, validation)
        meta_label = QLabel(meta_text)
        meta_label.setObjectName("SettingMeta")
        meta_label.setWordWrap(True)
        meta_label.setContentsMargins(label_width + 12, 0, 0, 2)
        outer.addWidget(meta_label)
        placeholder = ""
        try:
            placeholder = str(getattr(body, "placeholderText", lambda: "")() or "")
        except Exception:
            placeholder = ""
        haystack = " ".join((label_text, note, keywords, body.toolTip() or "",
                             placeholder, meta_text))
        self._add_entry(group, row, haystack)
        return row

    def _row(self, group, label_text: str, control: QWidget,
             note: str = "", keywords: str = "", *, default=None,
             restart: bool = False, applied: str = "Applies immediately",
             validation: str = ""):
        if not control.toolTip():
            control.setToolTip(note or label_text)
        if isinstance(control, QLineEdit):
            control.setMinimumWidth(240)
        elif isinstance(control, QComboBox):
            control.setMinimumWidth(140)
            control.setMaximumWidth(320)
        elif isinstance(control, QSpinBox):
            control.setMinimumWidth(110)
            control.setMaximumWidth(200)
        return self._row_widget(
            group, label_text, control, note, keywords, default=default,
            restart=restart, applied=applied, validation=validation)

    def _bind(self, key: str, control: QWidget) -> QWidget:
        self._binds.append((key, control))
        if isinstance(control, QCheckBox):
            control.toggled.connect(self._on_edited)
        elif isinstance(control, QLineEdit):
            control.textChanged.connect(self._on_edited)
        elif isinstance(control, QComboBox):
            control.currentTextChanged.connect(self._on_edited)
        elif isinstance(control, QSpinBox):
            control.valueChanged.connect(self._on_edited)
        return control

    def _check(self, key: str, defaults: dict) -> QCheckBox:
        box = QCheckBox()
        box.setChecked(bool(self._value(key, defaults)))
        return self._bind(key, box)  # type: ignore[return-value]

    def _combo(self, key: str, items, defaults: dict) -> QComboBox:
        combo = QComboBox()
        combo.addItems(list(items))
        combo.setCurrentText(str(self._value(key, defaults)))
        return self._bind(key, combo)  # type: ignore[return-value]

    def _line(self, key: str, defaults: dict, placeholder: str = "",
              max_length: int = 500) -> QLineEdit:
        edit = QLineEdit()
        edit.setMaxLength(max_length)
        edit.setText(str(self._value(key, defaults)))
        if placeholder:
            edit.setPlaceholderText(placeholder)
        return self._bind(key, edit)  # type: ignore[return-value]

    def _spin(self, key: str, defaults: dict, lo: int, hi: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setValue(int(self._value(key, defaults)))
        return self._bind(key, spin)  # type: ignore[return-value]

    # ------------------------------------------------------ storage helpers
    def _effective_storage_dir(self, settings=None) -> Path:
        from src.core.model_storage import resolve_models_dir
        return resolve_models_dir(self.settings if settings is None else settings)

    def _normalized_storage_text(self, text=None) -> Path:
        import os
        raw = (self.model_storage_edit.text() if text is None else text) or ""
        raw = str(raw).strip()
        if not raw:
            return self._effective_storage_dir()
        from src.core.model_storage import PROJECT_ROOT
        expanded = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not expanded.is_absolute():
            expanded = PROJECT_ROOT / expanded
        try:
            return expanded.resolve()
        except OSError:
            return expanded

    def _refresh_storage_labels(self, report=None):
        from src.core.model_storage import storage_report
        target = self._normalized_storage_text()
        report = report or storage_report(target)
        free_mib = report.get("free_mib")
        total_mib = report.get("total_mib")
        if free_mib is not None and total_mib is not None:
            self.storage_free_label.setText(
                f"{free_mib:,.1f} MiB free of {total_mib:,.1f} MiB at "
                f"{report.get('path')} \u00b7 writable: "
                f"{'yes' if report.get('writable') else 'no'}")
        else:
            self.storage_free_label.setText(
                f"Free space unknown: {report.get('error') or 'unavailable'}")
        current = self._effective_storage_dir()
        if target == current:
            self.storage_status_label.setText(
                f"Current model storage location: {current}")
        else:
            self.storage_status_label.setText(
                f"New location selected: {target}. Validate it and use "
                "\u201cMove model library\u201d (or Save) to move the library there; "
                "loaded models and active downloads block the move.")

    def _refresh_default_model_label(self):
        try:
            from src.core.model_selection import describe_choice
            choice = self.settings.get("default_model")
            if isinstance(choice, dict) and choice:
                self.default_model_label.setText(
                    f"Global default: {describe_choice(choice)} \u00b7 "
                    "per-chat selections stay independent.")
            else:
                self.default_model_label.setText(
                    "Global default: not chosen yet (new chats use the configured "
                    "local server model). Use Model in the composer to choose one.")
        except Exception:
            pass

    def validate_storage_location(self, path=None) -> dict:
        """Validate the typed storage folder and show free space/errors."""
        from src.core.model_storage import validate_storage_location
        if path is not None:
            self.model_storage_edit.setText(str(path))
        target = self._normalized_storage_text()
        current = self._effective_storage_dir()
        result = validate_storage_location(target, source=current)
        self._refresh_storage_labels()
        if result.get("ok"):
            self.storage_status_label.setText(
                f"Validated \u2705 {target} \u2014 {result.get('free_mib', '?')} MiB "
                "free. " + ("This is already the current location."
                            if result.get("unchanged") else
                            "Use Move model library to move existing models."))
        else:
            self.storage_status_label.setText(
                f"Cannot use this location: {result.get('error')}")
        return result

    def _apply_storage_change(self, destination=None, *, confirm=None) -> dict:
        from src.core.model_storage import (
            move_library, validate_storage_location,
        )
        from src.core.diagnostics import log_event
        if confirm is None:
            confirm = bool(self.confirm_actions)
        if destination is not None:
            self.model_storage_edit.setText(str(destination))
        target = self._normalized_storage_text()
        current = self._effective_storage_dir()
        validation = validate_storage_location(target, source=current)
        if not validation.get("ok"):
            self.storage_status_label.setText(
                f"Cannot use this location: {validation.get('error')}")
            return {"ok": False, "error": validation.get("error", "")}
        dst = Path(validation["path"])
        if validation.get("unchanged"):
            self.settings["model_storage_dir"] = (
                self.settings.get("model_storage_dir") or str(dst))
            self.storage_status_label.setText(
                f"Model storage location unchanged: {dst}")
            self._refresh_storage_labels()
            return {"ok": True, "unchanged": True, "destination": str(dst)}
        if confirm:
            answer = QMessageBox.question(
                self, "Move model library?",
                f"Move Talven's model library from:\n  {current}\nto:\n  {dst}\n\n"
                "No model is deleted. Loaded/loading models and interrupted "
                "downloads block the move; files are verified and moved back "
                "if anything fails.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return {"ok": False, "cancelled": True,
                        "error": "Move cancelled; location unchanged."}
        if self._storage_busy:
            return {"ok": False, "error": "A model storage move is already in progress."}
        self._storage_busy = True

        def progress(stage: str, message: str):
            self.storage_status_label.setText(f"Moving model library \u2014 {message}")
            try:
                from PyQt6.QtWidgets import QApplication
                QApplication.processEvents()
            except Exception:
                pass

        try:
            result = move_library(dst, source=current, settings=self.settings,
                                  progress=progress)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
        finally:
            self._storage_busy = False
        if not result.get("ok"):
            self.storage_status_label.setText(
                f"Model storage move failed: {result.get('error')}. "
                "The previous location was kept.")
            try:
                log_event("gui", "model_storage_move_failed",
                          str(result.get("error", "")), severity="ERROR",
                          source=str(current), destination=str(dst))
            except Exception:
                pass
            return result
        self.settings["model_storage_dir"] = str(result.get("destination") or dst)
        self.model_storage_edit.setText(self.settings["model_storage_dir"])
        self._refresh_storage_labels()
        self.storage_status_label.setText(
            f"Model library moved and verified at {self.settings['model_storage_dir']} "
            f"({result.get('moved') and len(result.get('moved', [])) or 0} item(s), "
            f"{result.get('files', 0)} file(s)).")
        try:
            from src.gui import main as _main
            _main.write_json(_main.SETTINGS_FILE, self.settings)
        except Exception:
            pass
        try:
            log_event("gui", "model_storage_moved",
                      f"Model library moved to {self.settings['model_storage_dir']}",
                      source=str(current), destination=self.settings["model_storage_dir"],
                      files=result.get("files", 0))
        except Exception:
            pass
        return result

    def move_library_now(self, destination=None, *, confirm=None) -> dict:
        """Button/menu action: move the managed library with verification."""
        result = self._apply_storage_change(destination, confirm=confirm)
        if not result.get("ok") and self.confirm_actions and not result.get("cancelled"):
            QMessageBox.warning(
                self, "Model storage not changed",
                str(result.get("error") or "The move failed."))
        return result

    def _browse_storage(self):
        start = str(self._normalized_storage_text())
        folder = QFileDialog.getExistingDirectory(
            self, "Choose model storage location", start)
        if folder:
            self.model_storage_edit.setText(str(Path(folder)))
            self._refresh_storage_labels()

    # ------------------------------------------------------- diagnostics UI
    def _diagnostics_store(self):
        from src.core.diagnostics import get_store
        return get_store()

    def _sync_developer_controls(self, *_args):
        enabled = bool(self.developer_mode.isChecked())
        try:
            self.open_diagnostics_button.setEnabled(enabled)
            self.open_diagnostics_button.setToolTip(
                "Open the Developer & Diagnostics viewer" if enabled else
                "Enable Developer Mode to open the structured diagnostics viewer.")
            self.collect_diagnostics_button.setEnabled(enabled)
            self.collect_diagnostics_button.setToolTip(
                "Preview a redacted support bundle, then save it as a ZIP archive"
                if enabled else
                "Enable Developer Mode to collect a diagnostics support bundle.")
        except Exception:
            pass

    def preview_diagnostics_bundle(self) -> str:
        return self._diagnostics_store().preview_bundle(
            settings=self.settings, app_version=_app_version())

    def collect_diagnostics_to(self, destination) -> dict:
        return self._diagnostics_store().export_bundle(
            destination, settings=self.settings, app_version=_app_version())

    def _open_diagnostics(self):
        parent = self.parent()
        if parent is not None and hasattr(parent, "open_diagnostics"):
            try:
                parent.open_diagnostics()
                return
            except Exception:
                pass
        from .diagnostics_dialog import DiagnosticsDialog
        dialog = DiagnosticsDialog(self, settings=self.settings)
        dialog.setModal(False)
        dialog.show()
        self._diagnostics_dialog = dialog

    def _collect_diagnostics(self):
        preview = self.preview_diagnostics_bundle()
        box = QMessageBox(self)
        box.setWindowTitle("Collect diagnostics bundle")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            "Preview of the redacted support bundle. API keys, tokens, "
            "passwords, cookies, authorization headers and network credentials "
            "are removed; private prompts are not included.")
        box.setDetailedText(preview)
        box.setStandardButtons(QMessageBox.StandardButton.Save |
                               QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Save:
            return
        default = str(Path.home() / f"talven-diagnostics-{int(time.time())}.zip")
        path, _ = QFileDialog.getSaveFileName(
            self, "Save diagnostics bundle", default, "ZIP archive (*.zip)")
        if not path:
            return
        result = self.collect_diagnostics_to(path)
        if result.get("ok"):
            QMessageBox.information(self, "Diagnostics bundle saved",
                                    f"Saved to:\n{result.get('path')}")
        else:
            QMessageBox.warning(self, "Bundle failed", str(result.get("error")))

    def _choose_default_model(self):
        parent = self.parent()
        if parent is not None and hasattr(parent, "open_model_chooser"):
            try:
                dialog = parent.open_model_chooser(initial_mode="default")
            except TypeError:
                dialog = parent.open_model_chooser()
            except Exception:
                dialog = None
            if dialog is not None:
                try:
                    dialog.finished.connect(
                        lambda _code=0: self._refresh_default_model_label())
                except Exception:
                    pass
        else:
            from .model_dialog import ModelChooserDialog
            dialog = ModelChooserDialog(self, initial_mode="default")
            dialog.finished.connect(lambda _code=0: self._refresh_default_model_label())
            dialog.show()
            self._model_dialog = dialog

    # ------------------------------------------------------------ content
    def _build_groups(self):
        d = _dialog_defaults()

        # --- General --------------------------------------------------
        g = self._group("General",
                        "Identity and first-screen behavior.")
        self.display_name = self._line("display_name", d, "Your name (optional)",
                                       max_length=80)
        self._row(
            g, "Display name", self.display_name,
            "Used in the new-chat greeting together with the actual local time "
            "of day (e.g. \u201cGood evening, Alex.\u201d). Leave blank to greet "
            "by time of day only.",
            keywords="name greeting welcome hello user",
            default="Empty", validation="Max 80 characters")
        self.start_home = self._check("start_home", d)
        self._row(
            g, "Open on Home", self.start_home,
            "Show the Home dashboard on launch. Turn off to open the last chat.",
            default=True)

        # --- Appearance & Motion --------------------------------------
        g = self._group("Appearance & Motion",
                        "Theme, typography and how much movement the interface uses.")
        self.theme = self._combo("theme", THEMES, d)
        self.theme.currentTextChanged.connect(self._preview_theme)
        self._row(g, "Theme", self.theme,
                  "Color theme for every Talven window.", keywords="color dark light",
                  default="Obsidian")
        self.accent = self._combo("accent", ACCENTS, d)
        self._row(g, "Accent", self.accent,
                  "Accent color used for selections, focus rings and primary actions.",
                  keywords="color highlight", default="Electric Blue")
        self.density = self._combo("density", DENSITIES, d)
        self._row(g, "Density", self.density,
                  "Controls spacing in lists and cards.", default="Comfortable")
        self.font_size = self._spin("font_size", d, 10, 22)
        self._row(g, "Font size", self.font_size,
                  "Base interface size in pixels.", keywords="text zoom",
                  default=14, validation="10-22 px")
        self.reduce_motion = self._check("reduce_motion", d)
        self._row(
            g, "Reduce motion", self.reduce_motion,
            "Replaces nonessential movement (drawer slides, hover lift, logo "
            "spin, animated transitions) with immediate state changes. Busy "
            "and loading states still show text and status.",
            keywords="animation accessibility reduce motion accessibility",
            default=False)
        self.animations = self._check("animations", d)
        self._row(g, "Animations", self.animations,
                  "Enable transitions and hover effects unless Reduce motion is on.",
                  default=True)

        # --- Chat & Composer ------------------------------------------
        g = self._group("Chat & Composer",
                        "How messages are typed, sent, titled and displayed.")
        self.auto_title = self._check("auto_title", d)
        self._row(g, "Automatic chat titles", self.auto_title,
                  "Name a new conversation from its first message.", default=True)
        self.show_timestamps = self._check("show_timestamps", d)
        self._row(g, "Show timestamps", self.show_timestamps,
                  "Display a local timestamp with each message.", default=False)
        self.stream = self._check("stream", d)
        self._row(g, "Stream responses", self.stream,
                  "Render tokens as the model generates them when the provider supports it.",
                  keywords="streaming tokens", default=True)
        self.enter_to_send = self._check("enter_to_send", d)
        self._row(g, "Enter sends message", self.enter_to_send,
                  "Ctrl+Enter always sends, even when Enter inserts a new line.",
                  default=True)
        self.auto_read = self._check("auto_read", d)
        self._row(g, "Read replies aloud", self.auto_read,
                  "Use Windows speech to read a finished reply aloud.", default=False)
        self.chatbot_mode_setting = self._check("chatbot_mode", d)
        self._row(g, "Default to Chatbot mode", self.chatbot_mode_setting,
                  "Build a conversational agent without the project developer "
                  "tooling. Restart required.", keywords="chat mode simple",
                  default=False, restart=True)

        # --- Models & Storage -----------------------------------------
        g = self._group("Models & Storage",
                        "The local model endpoint and Talven's single managed "
                        "model library. Use the Model button in the composer "
                        "(or below) for per-chat and default model selection.")
        self.default_model_label = QLabel("")
        self.default_model_label.setObjectName("Muted")
        self.default_model_label.setWordWrap(True)
        self.choose_default_model_button = QPushButton("Choose default model...")
        self.choose_default_model_button.setObjectName("SecondaryButton")
        self.choose_default_model_button.setToolTip(
            "Open the unified Model chooser and set the global default without "
            "changing any chat that already has its own model")
        self.choose_default_model_button.setAccessibleName("Choose default model")
        self.choose_default_model_button.clicked.connect(self._choose_default_model)
        default_row = QWidget()
        default_layout = QVBoxLayout(default_row)
        default_layout.setContentsMargins(0, 0, 0, 0)
        default_layout.setSpacing(6)
        default_layout.addWidget(self.default_model_label)
        default_layout.addWidget(self.choose_default_model_button,
                                 0, Qt.AlignmentFlag.AlignLeft)
        self._row_widget(
            g, "Default model", default_row,
            "Global default for new chats and chats without their own selection. "
            "Per-chat choices are independent and never overwritten.", "",
            default="Not chosen", applied="Applies to the next run",
            label_width=250)

        self.model_storage_edit = QLineEdit()
        self.model_storage_edit.setText(str(self._effective_storage_dir()))
        self.model_storage_edit.setMinimumWidth(260)
        self.model_storage_edit.setAccessibleName("Model storage location")
        self.model_storage_edit.setToolTip(
            "Folder where Talven downloads and keeps local models. Apps and "
            "project files never live here.")
        self.model_storage_edit.textChanged.connect(
            lambda _text: (self._refresh_storage_labels(), self._on_edited()))
        self.storage_free_label = QLabel("")
        self.storage_free_label.setObjectName("SettingNote")
        self.storage_free_label.setWordWrap(True)
        self.storage_status_label = QLabel("")
        self.storage_status_label.setObjectName("SettingNote")
        self.storage_status_label.setWordWrap(True)
        self.storage_browse_button = QPushButton("Browse...")
        self.storage_browse_button.setObjectName("SecondaryButton")
        self.storage_browse_button.setToolTip("Choose an existing folder for model storage")
        self.storage_browse_button.clicked.connect(self._browse_storage)
        self.storage_validate_button = QPushButton("Validate")
        self.storage_validate_button.setObjectName("SecondaryButton")
        self.storage_validate_button.setToolTip(
            "Check that the folder is writable and show its free space")
        self.storage_validate_button.clicked.connect(
            lambda: self.validate_storage_location())
        self.storage_move_button = QPushButton("Move model library...")
        self.storage_move_button.setObjectName("SecondaryButton")
        self.storage_move_button.setToolTip(
            "Move existing models to the chosen folder with verification and "
            "rollback. Blocked while a model is loaded/loading or a download is active.")
        self.storage_move_button.clicked.connect(lambda: self.move_library_now())
        storage_body = QWidget()
        storage_layout = QVBoxLayout(storage_body)
        storage_layout.setContentsMargins(0, 0, 0, 0)
        storage_layout.setSpacing(6)
        edit_row = QHBoxLayout()
        edit_row.setSpacing(6)
        edit_row.addWidget(self.model_storage_edit, 1)
        edit_row.addWidget(self.storage_browse_button)
        edit_row.addWidget(self.storage_validate_button)
        edit_row.addWidget(self.storage_move_button)
        storage_layout.addLayout(edit_row)
        storage_layout.addWidget(self.storage_free_label)
        storage_layout.addWidget(self.storage_status_label)
        self._row_widget(
            g, "Model storage location", storage_body,
            "One managed folder for all downloaded/installed models. Moving "
            "is refused for loaded or loading models and interrupted downloads; "
            "files are verified and rolled back on failure. Existing legacy "
            "manual paths are registered without moving or deleting them.",
            "storage folder disk free space library move models",
            default=str(self._effective_storage_dir()),
            applied="Applies to new installs; move library to relocate",
            validation="Writable user folder with free space",
            label_width=250)

        self.server_host_edit = self._line("server_host", d, max_length=255)
        self._row(g, "Server host", self.server_host_edit,
                  "Host where the local llama.cpp endpoint listens.",
                  keywords="localhost endpoint", default="127.0.0.1",
                  validation="Host name or IP", applied="Applies on the next run",
                  restart=False)
        self.server_port_edit = self._spin("server_port", d, 1024, 65535)
        self._row(g, "Server port", self.server_port_edit,
                  "Port of the local llama.cpp endpoint.",
                  default=8081, validation="1024-65535", restart=True)
        self.ctx_size_edit = self._spin("ctx_size", d, 512, 32768)
        self.ctx_size_edit.setSingleStep(512)
        self._row(g, "Context size (tokens)", self.ctx_size_edit,
                  "Context window requested when starting a local model.",
                  default=2048, validation="512-32768", restart=True)
        self.threads_edit = self._spin("threads", d, 1, 32)
        self._row(g, "CPU threads", self.threads_edit,
                  "CPU threads used by the local model runtime.",
                  default=8, validation="1-32", restart=True)
        self.temperature = _TemperatureSpin()
        self.temperature.setValue(float(self._value("temperature", d)))
        self._bind("temperature", self.temperature)
        self._row(g, "Temperature", self.temperature,
                  "Higher values give more varied answers; lower values are "
                  "more deterministic.", keywords="sampling creativity",
                  default="0.2", validation="0.0-10.0", applied="Applies to the next run")
        self.response_max_tokens = self._spin(
            "response_max_tokens", d, 256, 16384)
        self.response_max_tokens.setSingleStep(256)
        self._row(g, "Max response tokens", self.response_max_tokens,
                  "Upper bound on tokens generated for one reply.",
                  default=768, validation="256-16384", applied="Applies to the next run")

        self.default_model_profile = QComboBox()
        for label, value in (("Quick chat", "quick"),
                             ("Balanced local", "balanced"),
                             ("Local coding", "coding"),
                             ("Low-RAM", "low_ram")):
            self.default_model_profile.addItem(label, value)
        index = self.default_model_profile.findData(
            str(self._value("model_profile", d)))
        self.default_model_profile.setCurrentIndex(max(index, 0))
        self.default_model_profile.setToolTip(
            "Default local profile. Context and thread changes are applied "
            "after restarting the local server.")
        self._bind("model_profile", self.default_model_profile)
        self._row(g, "Default model profile", self.default_model_profile,
                  "Quick chat keeps replies short; Low-RAM reduces token "
                  "budgets for small machines.", keywords="profile tokens budget",
                  default="Balanced local", applied="Applies to the next run")

        self.default_coding_workflow = self._combo(
            "coding_workflow", CODING_WORKFLOWS, d)
        self.default_coding_workflow.setToolTip(
            "Default coding workflow. Sprint implements bounded features "
            "immediately; Project inspects existing code; Mission enables "
            "long autonomous work.")
        self._row(g, "Default coding workflow", self.default_coding_workflow,
                  "Starting workflow for developer-mode coding runs.",
                  keywords="coding workflow sprint project mission",
                  default="Auto", applied="Applies to the next run")
        self.elite_workflow = self._combo(
            "elite_workflow",
            ("Review", "Mission", "Architect", "Debugger", "Release"), d)
        self.elite_workflow.setToolTip(
            "The specialist behavior used after the private Elite command. "
            "Normal mode retains the full development toolset.")
        self._row(g, "Elite workflow", self.elite_workflow,
                  "Specialist behavior after the in-chat Elite unlock.",
                  default="Review", applied="Applies to the next run")

        # --- Performance & Resources ----------------------------------
        g = self._group("Performance & Resources",
                        "Background limits, long-run budgets and shutdown behavior.")
        self.max_bg_jobs = self._spin("max_bg_jobs", d, 1, 10)
        self._row(g, "Max background jobs", self.max_bg_jobs,
                  "How many detached terminal jobs (servers, watchers, suites) "
                  "may run at once.", keywords="jobs terminal parallel",
                  default=5, validation="1-10")
        self.keep_engine_running = self._check("keep_engine_running", d)
        self._row(
            g, "Keep local model engine running", self.keep_engine_running,
            "Off by default: exiting Talven stops its local model server so "
            "no background engine remains. When enabled, exiting leaves the "
            "local model server running (it keeps using RAM/VRAM and its "
            "local port) so the next launch can start faster.",
            keywords="engine exit background server", default=False, restart=True)
        self.run_budget_hours = self._spin("run_budget_hours", d, 1, 72)
        self._row(g, "Run budget (hours)", self.run_budget_hours,
                  "Maximum hours one autonomous Build run may work without you. "
                  "Applies on next run.", default=5, validation="1-72",
                  applied="Applies to the next run")
        self.max_continuations = self._spin("max_continuations", d, 1, 100)
        self._row(g, "Max output continuations", self.max_continuations,
                  "How many times a long reply may continue automatically.",
                  default=12, validation="1-100", applied="Applies to the next run")
        self.stall_limit = self._spin("stall_limit", d, 1, 20)
        self._row(g, "Stall limit", self.stall_limit,
                  "Stop a run after this many iterations with zero measurable "
                  "progress (files written / tools used).", keywords="stall stop",
                  default=4, validation="1-20", applied="Applies to the next run")
        self.keep_backups = self._spin("keep_backups", d, 1, 20)
        self._row(g, "Backup versions kept", self.keep_backups,
                  "Number of older file versions retained by working-copy backups.",
                  default=5, validation="1-20")

        # --- Context & Memory -----------------------------------------
        g = self._group("Context & Memory",
                        "Workspace exploration bounds and persistent memory.")
        self.memory_enabled = self._check("memory_enabled", d)
        self._row(g, "Persistent memory", self.memory_enabled,
                  "Store and recall durable facts across conversations.",
                  keywords="memory recall", default=True)
        self.recall_limit = self._spin("recall_limit", d, 1, 50)
        self._row(g, "Recall search depth", self.recall_limit,
                  "How many memory entries are considered per prompt.",
                  default=10, validation="1-50", applied="Applies to the next run")
        self.hide_technical = self._check("hide_technical", d)
        self._row(g, "Hide technical folders", self.hide_technical,
                  "Keep build caches and metadata folders out of project context.",
                  keywords="workspace explorer folders", default=True)
        self.max_tree_depth = self._spin("max_tree_depth", d, 1, 8)
        self._row(g, "Explorer depth", self.max_tree_depth,
                  "Directory depth used when summarising a project.",
                  default=4, validation="1-8", applied="Applies to the next run")

        # --- Agents & Autonomy ----------------------------------------
        g = self._group("Agents & Autonomy",
                        "Tools, work mode, run plans and autonomous limits.")
        self.allow_tools = self._check("allow_tools", d)
        self._row(g, "Enable Talven tools", self.allow_tools,
                  "Allow file, terminal, browser and device tools the model may "
                  "call; Windows permissions still apply.",
                  keywords="tools allow permissions", default=True, restart=True)
        self.default_work_mode = QComboBox()
        self.default_work_mode.addItems(list(WORK_MODES))
        self.default_work_mode.setCurrentText(_resolve_work_mode(self.settings))
        self._bind("work_mode", self.default_work_mode)
        self._row(
            g, "Default work mode", self.default_work_mode,
            "Mode the composer starts in. Uncensored combines Ask, Plan, "
            "Build and Review with direct answers; it can write files and run "
            "commands only after you approve each full run.",
            keywords="mode ask plan build review uncensored",
            default="Build", applied="Applies to new runs")
        self.autonomy_level = self._combo(
            "autonomy_level", ("Read-only", "Balanced", "Full project"), d)
        self._row(
            g, "Default autonomy", self.autonomy_level,
            "A coarse permission preset used when no explicit work mode was "
            "saved.", default="Full project", applied="Applies to the next run")
        self.show_run_plan = self._check("show_run_plan", d)
        self._row(g, "Show Run Plan before Build", self.show_run_plan,
                  "Before a Build run, show its editable steps, limits, and "
                  "definition of done. Ask and Review remain immediate.",
                  default=True, applied="Applies to the next run")
        self._apply_settings_overrides = True
        self.task_max_minutes = self._spin("task_max_minutes", d, 1, 240)
        self._row(g, "Default run time (minutes)", self.task_max_minutes,
                  "Time limit offered by the Run Plan editor.",
                  default=30, validation="1-240", applied="Applies to the next run")
        self.task_max_tool_calls = self._spin(
            "task_max_tool_calls", d, 1, 100)
        self._row(g, "Default tool-call limit", self.task_max_tool_calls,
                  "Tool-call limit offered by the Run Plan editor.",
                  default=12, validation="1-100", applied="Applies to the next run")
        self.task_max_files = self._spin("task_max_files", d, 1, 200)
        self._row(g, "Default file-change limit", self.task_max_files,
                  "File-change limit offered by the Run Plan editor.",
                  default=20, validation="1-200", applied="Applies to the next run")
        self.desktop_operator_enabled = self._check(
            "desktop_operator_enabled", d)
        self._row(
            g, "Allow desktop app control", self.desktop_operator_enabled,
            "Lets Talven visibly control installed Windows apps using the "
            "mouse and keyboard. It will not automate terminals, credential "
            "prompts, or security apps. Restart Talven after changing this "
            "setting.", keywords="desktop operator computer use",
            default=True, restart=True)
        self.max_autonomous_phases = self._spin(
            "max_autonomous_phases", d, 1, 1000)
        self._row(
            g, "Autonomous phase budget", self.max_autonomous_phases,
            "Maximum durable Build phases for one mission. Each phase saves "
            "its progress and can continue large architecture work without "
            "depending on one chat response.", keywords="phases mission",
            default=360, validation="1-1000", applied="Applies to the next run")
        self.max_parallel_agents = self._spin("max_parallel_agents", d, 1, 8)
        self._row(
            g, "Max simultaneous sub-agents", self.max_parallel_agents,
            "Upper bound on active sub-agent assignments in the model team. "
            "Measured RAM pressure lowers the usable number automatically "
            "(HIGH = 1, MEDIUM = 2).", keywords="orchestrator agents parallel",
            default=3, validation="1-8", applied="Applies to the next assignment")
        self.orchestrator_allow_remote = self._check(
            "orchestrator_allow_remote", d)
        self._row(
            g, "Allow remote sub-agent candidates", self.orchestrator_allow_remote,
            "Off by default. Even when enabled, a remote model is only a "
            "candidate and task content is never sent to a provider without "
            "explicit approval for that task.", keywords="remote privacy",
            default=False, applied="Applies to the next assignment")
        self.orchestrator_unload_idle = self._check(
            "orchestrator_unload_idle", d)
        self._row(
            g, "Unload idle local sub-agent models", self.orchestrator_unload_idle,
            "Stops local models that were started only for sub-agent work once "
            "they finish. The main chat coordinator model is never unloaded.",
            keywords="unload vram ram", default=True,
            applied="Applies to the next finished assignment")
        self.orchestrator_ram_reserve_pct = self._spin(
            "orchestrator_ram_reserve_pct", d, 0, 50)
        self._row(
            g, "Sub-agent RAM safety reserve (%)", self.orchestrator_ram_reserve_pct,
            "Percentage of physical RAM kept free when deciding usable parallel "
            "capacity for sub-agents.", keywords="memory pressure reserve",
            default=15, validation="0-50", applied="Applies to the next assignment")

        # --- Commands & Workspace Access (N3) -------------------------
        g = self._group(
            "Commands & Workspace Access",
            "Managed PowerShell limits, secret redaction and outside-workspace "
            "access. Risky commands still require explicit confirmation.")
        self.command_timeout_seconds = self._spin(
            "command_timeout_seconds", d, 1, 7200)
        self._row(
            g, "Command timeout (seconds)", self.command_timeout_seconds,
            "Maximum runtime for one managed PowerShell command or job before "
            "Talven cancels the process tree it started.",
            keywords="powershell timeout limit command", default=120,
            validation="1-7200", applied="Applies to the next command")
        self.command_output_cap = self._spin(
            "command_output_cap", d, 1024, 2000000)
        self._row(
            g, "Retained output cap (characters)", self.command_output_cap,
            "Maximum streamed output kept in memory for a command. The complete "
            "log is still written to disk and can be opened or downloaded.",
            keywords="powershell output cap truncate log", default=65536,
            validation="1024-2000000", applied="Applies to the next command")
        self.command_redact_env = self._check("command_redact_env", d)
        self._row(
            g, "Redact secrets from command output", self.command_redact_env,
            "Mask environment-variable values and password/token-like lines in "
            "streamed output, full logs and audit entries. Disable only for "
            "trusted local debugging.", keywords="redact secrets env password",
            default=True, applied="Applies to the next command")
        self.allow_outside_workspace = self._check(
            "allow_outside_workspace", d)
        self._row(
            g, "Allow commands outside the workspace", self.allow_outside_workspace,
            "Off by default. When enabled, PowerShell commands may use an "
            "explicit working directory outside the project; the actual cwd is "
            "always shown and audited.", keywords="cwd outside workspace folder",
            default=False, applied="Applies to the next command")

        # --- Notifications & Quick Access -----------------------------
        g = self._group(
            "Notifications & Quick Access",
            "Alerts, the notification area and system-wide shortcuts. Every "
            "background option is off by default.")
        self.notify_background = self._check("notify_background", d)
        self._row(
            g, "Background finish alerts", self.notify_background,
            "Toast + sound when a background chat finishes while you work "
            "elsewhere.", default=True)
        self.notify_system = self._check("notify_system", d)
        self._row(
            g, "Desktop notifications", self.notify_system,
            "Desktop notifications for finished tasks, questions that need "
            "you, and important errors \u2014 shown even when the window is "
            "hidden.", default=True)
        self.notify_sound = self._check("notify_sound", d)
        self._row(g, "Notification sound", self.notify_sound,
                  "Play a short sound with notifications.", default=True)
        self.toast_seconds = self._spin("toast_seconds", d, 1, 10)
        self._row(g, "Toast duration (s)", self.toast_seconds,
                  "How long in-app toasts remain visible.",
                  default=4, validation="1-10")
        self.close_to_tray = self._check("close_to_tray", d)
        self._row(
            g, "Keep running when closed", self.close_to_tray,
            "Off by default: closing the window exits Talven. When enabled, "
            "closing keeps Talven in the notification area so background runs "
            "and the quick prompt keep working.", keywords="tray close exit",
            default=False)
        self.tray_enabled = self._check("tray_enabled", d)
        self._row(
            g, "Show notification-area icon", self.tray_enabled,
            "Off by default: no tray icon is created. When enabled, Talven "
            "shows its icon in the Windows notification area while it runs, "
            "with Open Talven and Exit Talven actions.", keywords="tray icon",
            default=False)
        for label_text, combo_text in (("New chat", "Ctrl + N"),
                                       ("Command palette", "Ctrl + K"),
                                       ("Settings", "Ctrl + ,"),
                                       ("Send", "Ctrl + Enter")):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 2, 0, 2)
            label = QLabel(label_text)
            label.setObjectName("SettingLabel")
            label.setFixedWidth(250)
            line.addWidget(label)
            value = QLabel(combo_text)
            value.setObjectName("Muted")
            line.addWidget(value)
            line.addStretch(1)
            self._add_entry(
                g, row,
                f"{label_text} {combo_text} shortcut fixed keyboard")
        self.quick_prompt_shortcut = self._line(
            "quick_prompt_shortcut", d, "Ctrl+Alt+Space", max_length=80)
        self.quick_prompt_shortcut.setToolTip(
            "System-wide shortcut that opens the Quick prompt window from any "
            "application. Needs at least one modifier (Ctrl, Alt, Shift or Win).")
        self._row(
            g, "Quick prompt (global)", self.quick_prompt_shortcut,
            "A system-wide shortcut is registered with Windows. If another "
            "application already owns the combination, Talven says so and "
            "falls back to an in-app shortcut.",
            keywords="shortcut hotkey global quick prompt",
            default="Ctrl+Alt+Space", validation="Requires Ctrl, Alt, Shift or Win")

        # --- Developer & Diagnostics ----------------------------------
        g = self._group(
            "Developer & Diagnostics",
            "Opt-in structured diagnostics. When Developer Mode is off, the "
            "diagnostics viewer is hidden and only minimal sanitized fatal "
            "errors are kept for recovery.")
        self.developer_mode = self._check("developer_mode", d)
        self.developer_mode.toggled.connect(self._on_developer_toggled)
        self._row(
            g, "Developer Mode", self.developer_mode,
            "Records structured, redacted events (severity, subsystem, "
            "correlation IDs, run/chat/task IDs, duration, exception chains) "
            "and reveals the diagnostics viewer. Never weakens permissions. "
            "Enabling it alone does not change any log level; choose one below.",
            keywords="developer diagnostics logs debug troubleshooting",
            default=False)
        self.developer_log_level = self._combo(
            "developer_log_level", LOG_LEVELS, d)
        self._row(
            g, "Developer log level", self.developer_log_level,
            "Minimum severity recorded while Developer Mode is on. Lower "
            "levels record more detail; secrets are always redacted.",
            keywords="log level verbosity debug info warning error",
            default="INFO", applied="Applies immediately")
        self.developer_log_max_mb = self._spin(
            "developer_log_max_mb", d, 1, 64)
        self._row(
            g, "Log size bound (MB)", self.developer_log_max_mb,
            "Each diagnostics log rotates at this size and keeps at most 4 "
            "files, so logs never grow without bound.",
            keywords="log rotation retention size", default=8,
            validation="1-64 MB", applied="Applies immediately")
        self.debug = self._check("debug", d)
        self._row(
            g, "Debug information", self.debug,
            "Legacy switch kept for compatibility: includes debug tracebacks "
            "in run details and also forces diagnostics recording on.",
            keywords="debug traceback", default=False)

        diag_buttons_row = QWidget()
        diag_layout = QHBoxLayout(diag_buttons_row)
        diag_layout.setContentsMargins(0, 0, 0, 0)
        diag_layout.setSpacing(8)
        self.open_diagnostics_button = QPushButton("Open Developer & Diagnostics")
        self.open_diagnostics_button.setObjectName("SecondaryButton")
        self.open_diagnostics_button.setToolTip(
            "Open the Developer & Diagnostics viewer")
        self.open_diagnostics_button.clicked.connect(self._open_diagnostics)
        self.collect_diagnostics_button = QPushButton("Collect diagnostics...")
        self.collect_diagnostics_button.setObjectName("SecondaryButton")
        self.collect_diagnostics_button.setToolTip(
            "Preview a redacted support bundle, then save it as a ZIP archive")
        self.collect_diagnostics_button.clicked.connect(self._collect_diagnostics)
        diag_layout.addWidget(self.open_diagnostics_button)
        diag_layout.addWidget(self.collect_diagnostics_button)
        diag_layout.addStretch(1)
        self._row_widget(
            g, "Diagnostics", diag_buttons_row,
            "Open the live structured log viewer or collect a redacted support "
            "bundle (manifest, redacted config structure, diagnostics/fatal/"
            "Rust engine logs). API keys, tokens, passwords, cookies, "
            "authorization headers and Wi-Fi keys are always removed.",
            "diagnostics support bundle logs viewer export collect developer",
            default="Hidden when Developer Mode is off",
            applied="Applies immediately", label_width=250)

        # --- Privacy & Security ---------------------------------------
        g = self._group(
            "Privacy & Security",
            "Where prompts may go and which optional services are allowed. "
            "Local models stay on this device; remote providers receive the "
            "prompt and selected context.")
        self.cloud_provider = self._combo(
            "cloud_provider", ("None", "OpenAI", "Anthropic"), d)
        self._row(
            g, "Cloud provider", self.cloud_provider,
            "Optional remote model. Also used as a remote model in the Model "
            "chooser only when selected explicitly. Prompts leave this device.",
            keywords="remote api openai anthropic cloud",
            default="None", applied="Applies to the next run")
        self.cloud_api_key = self._line("cloud_api_key", d, "sk-... or ant-...",
                                        max_length=500)
        self.cloud_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._row(
            g, "API key", self.cloud_api_key,
            "Stored only in your local settings file, never logged or exported.",
            keywords="secret token credential", default="Empty",
            validation="Required for the configured cloud model")
        self.cloud_model_edit = self._line(
            "cloud_model", d, "gpt-4o-mini / claude-3-haiku-...", max_length=200)
        self._row(
            g, "Cloud model", self.cloud_model_edit,
            "Model identifier sent to the cloud provider; blank uses the "
            "provider default.", keywords="remote cloud model",
            default="Empty", applied="Applies to the next run")
        self.image_provider = self._combo(
            "image_provider",
            ("None", "Local diffusion / FLUX", "OpenAI Images"), d)
        self._row(g, "Image provider", self.image_provider,
                  "Optional image generation backend.",
                  keywords="image generation media", default="None")
        self.image_endpoint = self._line(
            "image_endpoint", d, "http://127.0.0.1:7860 or provider endpoint",
            max_length=500)
        self._row(g, "Image endpoint", self.image_endpoint,
                  "Local or remote URL used for image generation.",
                  keywords="image endpoint", default="Empty")
        self.image_api_key = self._line(
            "image_api_key", d, "Optional cloud API key", max_length=500)
        self.image_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._row(g, "Image API key", self.image_api_key,
                  "Stored locally and redacted from diagnostics.",
                  keywords="image secret", default="Empty")
        self.default_image_preset = self._combo(
            "default_image_preset",
            ("icon", "hero", "social", "sprite", "texture"), d)
        self._row(g, "Default image preset", self.default_image_preset,
                  "Starting size/preset for generated images.",
                  keywords="image preset", default="icon")
        self.vision_provider = self._combo(
            "vision_provider",
            ("None", "Local Moondream / llama.cpp"), d)
        self.vision_provider.setToolTip(
            "Uses a local image-understanding model only for attached images; "
            "it never replaces the coding model.")
        self._row(g, "Vision companion", self.vision_provider,
                  "Local image-understanding model for attached images only.",
                  keywords="vision image local", default="None")
        self.vision_endpoint = self._line(
            "vision_endpoint", d, "http://127.0.0.1:18420", max_length=500)
        self._row(g, "Vision endpoint", self.vision_endpoint,
                  "Endpoint for the local vision companion.",
                  keywords="vision endpoint", default="http://127.0.0.1:18420")
        self.confirm_bulk_delete = self._check("confirm_bulk_delete", d)
        self._row(
            g, "Confirm bulk delete", self.confirm_bulk_delete,
            "Ask before any action that deletes multiple files or a whole folder.",
            keywords="delete confirm safety", default=True)

        erase_row = QWidget()
        erase_layout = QHBoxLayout(erase_row)
        erase_layout.setContentsMargins(0, 4, 0, 2)
        erase_text = QLabel(
            "Deletes Talven's local conversations, memory, task history, "
            "playbooks, project briefs, settings, and audit records. It does "
            "not delete your projects, models, runtime, or the application.")
        erase_text.setObjectName("SettingNote")
        erase_text.setWordWrap(True)
        erase_layout.addWidget(erase_text, 1)
        erase = QPushButton("Remove all Talven data")
        erase.setObjectName("DangerButton")
        erase.setToolTip(
            "Permanently erase Talven local data after a typed confirmation")
        erase.setAccessibleName("Remove all Talven data")
        erase.clicked.connect(self.remove_all_data)
        erase_layout.addWidget(erase)
        self._add_entry(
            g, erase_row,
            "remove all talven data erase reset local data privacy")

        # --- Updates & About ------------------------------------------
        g = self._group("Updates & About",
                        "Version information. Updates are checked explicitly "
                        "and only from the official release channel.")
        about_row = QWidget()
        about_layout = QVBoxLayout(about_row)
        about_layout.setContentsMargins(0, 2, 0, 2)
        about_layout.setSpacing(2)
        about_title = QLabel(f"Talven {_app_version()}")
        about_title.setObjectName("SettingLabel")
        about_layout.addWidget(about_title)
        self.about_version_label = QLabel(
            "Local-first AI workbench for Windows. Model weights are never "
            "modified or deleted by Settings. Licenses and notices are "
            "available from the About / release information.")
        self.about_version_label.setObjectName("SettingNote")
        self.about_version_label.setWordWrap(True)
        about_layout.addWidget(self.about_version_label)
        self._add_entry(
            g, about_row,
            "about version updates release license windows talven "
            f"{_app_version()}".lower())

    # ------------------------------------------------------------ preview
    def _preview_theme(self, *_args):
        """Live-preview theme while changing it; reverted on cancel anyway."""
        if self._suspend_track:
            return
        try:
            candidate = dict(self.settings)
            candidate["theme"] = self.theme.currentText()
            candidate["accent"] = self.accent.currentText()
            candidate["density"] = self.density.currentText()
            self.setStyleSheet(build_stylesheet(candidate))
        except Exception:
            pass

    def _on_developer_toggled(self, *_args):
        self._sync_developer_controls()
        self._on_edited()

    # ------------------------------------------------------------ state
    def _set_save_state(self, text: str, state: str) -> None:
        try:
            self.save_state_label.setText(text)
            self.save_state_label.setProperty("state", state)
            self.save_state_label.style().unpolish(self.save_state_label)
            self.save_state_label.style().polish(self.save_state_label)
        except Exception:
            pass

    def _on_edited(self, *_args) -> None:
        if self._suspend_track:
            return
        try:
            dirty = self._collect() != self._initial_values
        except Exception:
            dirty = True
        try:
            if self._normalized_storage_text() != self._effective_storage_dir():
                dirty = True
        except Exception:
            pass
        if dirty:
            self._set_save_state("Unsaved changes", "dirty")
        else:
            self._set_save_state("All changes saved", "saved")

    def _apply_search(self, text: str) -> None:
        query = (text or "").strip().lower()
        self._search_query = query
        parts = [part for part in query.split() if part]
        any_group = False
        for group in self._groups:
            title_match = bool(parts) and all(
                part in group["title"].lower() for part in parts)
            group_has_rows = False
            for row in group["rows"]:
                if not parts:
                    visible = True
                elif title_match:
                    visible = True
                else:
                    visible = all(part in row["text"] for part in parts)
                row["widget"].setVisible(bool(visible))
                group_has_rows = group_has_rows or visible
            group["frame"].setVisible(bool(group_has_rows))
            any_group = any_group or group_has_rows
        try:
            self.empty_label.setVisible(not any_group)
        except Exception:
            pass

    def _collect(self) -> dict:
        values: dict = {}
        for key, widget in self._binds:
            if isinstance(widget, QCheckBox):
                values[key] = widget.isChecked()
            elif isinstance(widget, QLineEdit):
                values[key] = widget.text().strip()
            elif isinstance(widget, QComboBox):
                if key == "model_profile":
                    values[key] = widget.currentData() or "balanced"
                else:
                    values[key] = widget.currentText()
            elif isinstance(widget, _TemperatureSpin):
                values[key] = widget.value()
            elif isinstance(widget, QSpinBox):
                values[key] = int(widget.value())
        values["quick_prompt_shortcut"] = (
            self.quick_prompt_shortcut.text().strip() or "Ctrl+Alt+Space")
        return values

    def _set_widget_value(self, key: str, widget: QWidget, value) -> None:
        if isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QLineEdit):
            widget.setText(str(value))
        elif isinstance(widget, QComboBox):
            index = widget.findData(value)
            if index < 0:
                index = widget.findText(str(value))
            if index >= 0:
                widget.setCurrentIndex(index)
        elif isinstance(widget, _TemperatureSpin):
            widget.setValue(float(value))
        elif isinstance(widget, QSpinBox):
            widget.setValue(int(value))

    def reset_defaults(self) -> None:
        """Restore every control to its documented default (not yet saved).

        The model storage location is deliberately kept at its current value:
        restoring defaults must never relocate a large model library.
        """
        defaults = _dialog_defaults()
        self._suspend_track = True
        try:
            for key, widget in self._binds:
                if key in defaults:
                    self._set_widget_value(key, widget, defaults[key])
            self.model_storage_edit.setText(str(self._effective_storage_dir()))
            self._refresh_storage_labels()
            self._sync_developer_controls()
        finally:
            self._suspend_track = False
        self._set_save_state("Defaults restored \u2014 save to apply", "dirty")

    # ------------------------------------------------------------ actions
    def save(self):
        current = self._effective_storage_dir()
        target = self._normalized_storage_text()
        if target != current:
            result = self._apply_storage_change(target, confirm=self.confirm_actions)
            if not result.get("ok"):
                self._set_save_state(
                    "Not saved \u2014 model storage change was not applied", "dirty")
                if self.confirm_actions:
                    QMessageBox.warning(
                        self, "Model storage not changed",
                        str(result.get("error") or "The model storage move failed."))
                return
        self.settings.update(self._collect())
        self.settings["model_storage_dir"] = str(self._effective_storage_dir())
        try:
            from src.core.model_storage import migrate_legacy_model_settings
            migrate_legacy_model_settings(self.settings)
        except Exception:
            pass
        try:
            from src.gui import main as _main
            _main.write_json(_main.SETTINGS_FILE, self.settings)
        except Exception:
            pass
        self._initial_values = self._collect()
        self._refresh_default_model_label()
        self._set_save_state("All changes saved", "saved")
        self.changed.emit(self.settings)
        self.accept()

    def remove_all_data(self):
        first = QMessageBox.warning(
            self, "Remove all Talven data?",
            "This permanently removes Talven's local chats, memories, settings, "
            "task history, playbooks, project briefs, and audit history. Your "
            "projects and models are not affected.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if first != QMessageBox.StandardButton.Yes:
            return
        phrase, ok = QInputDialog.getText(
            self, "Final confirmation",
            "Type ERASE TALVEN DATA to continue:")
        if not ok or phrase.strip() != "ERASE TALVEN DATA":
            QMessageBox.information(
                self, "Data kept", "Talven data was not removed.")
            return
        try:
            from src.gui import main as _main
            data_dir = _main.DATA
            data_dir.mkdir(parents=True, exist_ok=True)
            from src.core.user_data import erase_talven_state
            result = erase_talven_state(data_dir)
            if result["errors"]:
                QMessageBox.critical(
                    self, "Some data could not be removed",
                    "Talven removed what it could, but these items were "
                    "locked:\n\n" + "\n".join(result["errors"]),
                )
                return
            # Reset in-memory state immediately so the wipe is visible even
            # before the restart — then quit for real, not just close.
            try:
                parent = self.parent()
                if parent is not None and hasattr(parent, "conversations"):
                    parent.conversations = []
                    parent.memory = []
                    try:
                        parent.refresh_all()
                    except Exception:
                        pass
            except Exception:
                pass
            preserved = (
                "\n\nPreserved: data\\projects (project content is never "
                "treated as Talven application data)."
                if result["skipped"] else "")
            QMessageBox.information(
                self, "Talven data removed",
                "Talven's local data was removed. Talven will now close; "
                "reopen it to start fresh." + preserved)
            try:
                from PyQt6.QtWidgets import QApplication
                QApplication.instance().quit()
            except Exception:
                pass
            try:
                if self.parent():
                    self.parent().close()
                else:
                    self.close()
            except Exception:
                pass
        except OSError as exc:
            QMessageBox.critical(self, "Could not remove data", str(exc))
