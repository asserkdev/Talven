"""Dedicated searchable, grouped, scrollable Settings screen (Section 19.2).

Rebuilt from the legacy tabbed dialog for the Talven UI overhaul while keeping
every field attribute, the ``changed`` signal, ``save()`` and
``remove_all_data()`` so existing controller code and tests keep working.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QInputDialog, QPushButton, QScrollArea,
    QSpinBox, QVBoxLayout, QWidget,
)

from . import icons
from .motion import apply_icon
from .tokens import build_stylesheet

WORK_MODES = ("Ask", "Plan", "Build", "Review", "Uncensored")
CODING_WORKFLOWS = ("Auto", "Sprint", "Project", "Mission")
THEMES = ("Obsidian", "Graphite", "Midnight", "Light")
ACCENTS = ("Electric Blue", "Violet", "Cyan", "Emerald", "Amber")
DENSITIES = ("Comfortable", "Compact", "Spacious")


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
        "run_budget_hours": 5,
        "max_continuations": 12,
        "stall_limit": 4,
        "keep_backups": 5,
    }


def _resolve_work_mode(settings: dict) -> str:
    saved = str(settings.get("work_mode", "") or "")
    if saved not in WORK_MODES:
        saved = {"Read-only": "Ask", "Balanced": "Plan",
                 "Full project": "Build"}.get(
                     settings.get("autonomy_level"), "Build")
    return saved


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

        self.setWindowTitle("Talven Settings")
        self.resize(1000, 760)
        self.setMinimumSize(760, 560)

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
            "Search, review and save Talven's behavior. Changes take effect "
            "when you save; model and engine settings may need a restart.")
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SettingsSearch")
        self.search_edit.setPlaceholderText("Search settings (e.g. motion, tray, model, shortcut)...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search settings")
        self.search_edit.setToolTip("Filter settings by name, note or keyword")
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
            "Nothing is written until you save.")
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

    def _row(self, group, label_text: str, control: QWidget,
             note: str = "", keywords: str = ""):
        row = QWidget()
        outer = QVBoxLayout(row)
        outer.setContentsMargins(0, 2, 0, 2)
        outer.setSpacing(2)
        line = QHBoxLayout()
        line.setSpacing(12)
        label = QLabel(label_text)
        label.setObjectName("SettingLabel")
        label.setFixedWidth(240)
        label.setWordWrap(True)
        line.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        if not control.toolTip():
            control.setToolTip(note or label_text)
        control.setAccessibleName(label_text)
        if isinstance(control, QLineEdit):
            control.setMinimumWidth(240)
            line.addWidget(control, 1)
        else:
            if isinstance(control, (QComboBox, QSpinBox)):
                control.setMinimumWidth(120)
                control.setMaximumWidth(300)
            line.addWidget(control, 0)
            line.addStretch(1)
        outer.addLayout(line)
        if note:
            note_label = QLabel(note)
            note_label.setObjectName("SettingNote")
            note_label.setWordWrap(True)
            note_label.setContentsMargins(252, 0, 0, 2)
            outer.addWidget(note_label)
        group["layout"].addWidget(row)
        haystack = " ".join(
            (label_text, note, keywords, control.toolTip(),
             str(getattr(control, "placeholderText", lambda: "")()))).lower()
        entry = {"widget": row, "text": haystack}
        group["rows"].append(entry)
        self._rows.append(entry)
        return row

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

    def _line(self, key: str, defaults: dict, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit()
        edit.setText(str(self._value(key, defaults)))
        if placeholder:
            edit.setPlaceholderText(placeholder)
        return self._bind(key, edit)  # type: ignore[return-value]

    def _spin(self, key: str, defaults: dict, lo: int, hi: int) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(lo, hi)
        spin.setValue(int(self._value(key, defaults)))
        return self._bind(key, spin)  # type: ignore[return-value]

    # ------------------------------------------------------------ content
    def _build_groups(self):
        d = _dialog_defaults()

        # --- You & Chat ---------------------------------------------
        g = self._group("You & Chat",
                        "How Talven greets you and behaves in conversations.")
        self.display_name = self._line("display_name", d, "Your name (optional)")
        self._row(g, "Display name", self.display_name,
                  "Used in the new-chat greeting together with the actual local "
                  "time of day (e.g. \u201cGood evening, Alex.\u201d). Leave blank "
                  "to greet by time of day only.",
                  keywords="name greeting welcome hello user")
        self.start_home = self._check("start_home", d)
        self._row(g, "Open on Home", self.start_home)
        self.auto_title = self._check("auto_title", d)
        self._row(g, "Automatic chat titles", self.auto_title)
        self.show_timestamps = self._check("show_timestamps", d)
        self._row(g, "Show timestamps", self.show_timestamps)
        self.stream = self._check("stream", d)
        self._row(g, "Stream responses", self.stream)
        self.enter_to_send = self._check("enter_to_send", d)
        self._row(g, "Enter sends message", self.enter_to_send,
                  "Ctrl+Enter always sends, even when Enter inserts a new line.")
        self.auto_read = self._check("auto_read", d)
        self._row(g, "Read replies aloud", self.auto_read)

        # --- Appearance & Motion ------------------------------------
        g = self._group("Appearance & Motion",
                        "Theme, typography and how much movement the interface uses.")
        self.theme = self._combo("theme", THEMES, d)
        self._row(g, "Theme", self.theme)
        self.accent = self._combo("accent", ACCENTS, d)
        self._row(g, "Accent", self.accent)
        self.density = self._combo("density", DENSITIES, d)
        self._row(g, "Density", self.density)
        self.font_size = self._spin("font_size", d, 10, 22)
        self._row(g, "Font size", self.font_size)
        self.reduce_motion = self._check("reduce_motion", d)
        self._row(g, "Reduce motion", self.reduce_motion,
                  "Replaces nonessential movement (drawer slides, hover lift, "
                  "logo spin, animated transitions) with immediate state "
                  "changes. Busy and loading states still show text and status.",
                  keywords="animation accessibility reduce motion accessibility")
        self.animations = self._check("animations", d)
        self._row(g, "Animations", self.animations)

        # --- AI Engine ----------------------------------------------
        g = self._group("AI Engine",
                        "Local model server configuration. Model and engine "
                        "changes apply after restarting Talven.")
        self.model_repo_edit = self._line(
            "model_repo", d, "e.g. lmstudio-community/Qwen3-4B-GGUF:Q4_K_M")
        self.model_repo_edit.setToolTip(
            "HuggingFace model repo for llama-server --hf-repo\n"
            "Change this to switch models. Restart required.")
        self._row(g, "Model repo / path", self.model_repo_edit)
        self.server_host_edit = self._line("server_host", d)
        self._row(g, "Server host", self.server_host_edit)
        self.server_port_edit = self._spin("server_port", d, 1024, 65535)
        self._row(g, "Server port", self.server_port_edit)
        self.ctx_size_edit = self._spin("ctx_size", d, 512, 32768)
        self.ctx_size_edit.setSingleStep(512)
        self._row(g, "Context size (tokens)", self.ctx_size_edit)
        self.threads_edit = self._spin("threads", d, 1, 32)
        self._row(g, "CPU threads", self.threads_edit)
        self.temperature = _TemperatureSpin()
        self.temperature.setValue(float(self._value("temperature", d)))
        self._bind("temperature", self.temperature)
        self._row(g, "Temperature", self.temperature,
                  "Higher values give more varied answers; lower values are "
                  "more deterministic.")
        self.response_max_tokens = self._spin(
            "response_max_tokens", d, 256, 16384)
        self.response_max_tokens.setSingleStep(256)
        self._row(g, "Max response tokens", self.response_max_tokens)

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
        self._row(g, "Default model profile", self.default_model_profile)

        self.default_coding_workflow = self._combo(
            "coding_workflow", CODING_WORKFLOWS, d)
        self.default_coding_workflow.setToolTip(
            "Default coding workflow. Sprint implements bounded features "
            "immediately; Project inspects existing code; Mission enables "
            "long autonomous work.")
        self._row(g, "Default coding workflow", self.default_coding_workflow)

        self.elite_workflow = self._combo(
            "elite_workflow",
            ("Review", "Mission", "Architect", "Debugger", "Release"), d)
        self.elite_workflow.setToolTip(
            "The specialist behavior used after the private Elite command. "
            "Normal mode retains the full development toolset.")
        self._row(g, "Elite workflow", self.elite_workflow)

        # --- Cloud fallback -----------------------------------------
        g = self._group("Cloud fallback",
                        "Optional cloud model used only when the local engine "
                        "is offline.")
        self.cloud_provider = self._combo(
            "cloud_provider", ("None", "OpenAI", "Anthropic"), d)
        self._row(g, "Cloud provider", self.cloud_provider)
        self.cloud_api_key = self._line("cloud_api_key", d, "sk-... or ant-...")
        self.cloud_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._row(g, "API key", self.cloud_api_key)
        self.cloud_model_edit = self._line(
            "cloud_model", d, "gpt-4o-mini / claude-3-haiku-...")
        self._row(g, "Cloud model", self.cloud_model_edit)

        # --- Media --------------------------------------------------
        g = self._group("Media",
                        "Configure optional image generation and local image "
                        "understanding. Talven only contacts a vision service "
                        "when you attach an image.")
        self.image_provider = self._combo(
            "image_provider",
            ("None", "Local diffusion / FLUX", "OpenAI Images"), d)
        self._row(g, "Image provider", self.image_provider)
        self.image_endpoint = self._line(
            "image_endpoint", d, "http://127.0.0.1:7860 or provider endpoint")
        self._row(g, "Image endpoint", self.image_endpoint)
        self.image_api_key = self._line(
            "image_api_key", d, "Optional cloud API key")
        self.image_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._row(g, "Image API key", self.image_api_key)
        self.default_image_preset = self._combo(
            "default_image_preset",
            ("icon", "hero", "social", "sprite", "texture"), d)
        self._row(g, "Default image preset", self.default_image_preset)
        self.vision_provider = self._combo(
            "vision_provider",
            ("None", "Local Moondream / llama.cpp"), d)
        self.vision_provider.setToolTip(
            "Uses a local image-understanding model only for attached images; "
            "it never replaces the coding model.")
        self._row(g, "Vision companion", self.vision_provider)
        self.vision_endpoint = self._line(
            "vision_endpoint", d, "http://127.0.0.1:18420")
        self._row(g, "Vision endpoint", self.vision_endpoint)

        # --- Memory -------------------------------------------------
        g = self._group("Memory", "Persistent memory across conversations.")
        self.memory_enabled = self._check("memory_enabled", d)
        self._row(g, "Persistent memory", self.memory_enabled)
        self.recall_limit = self._spin("recall_limit", d, 1, 50)
        self._row(g, "Recall search depth", self.recall_limit)

        # --- Projects & Tools ---------------------------------------
        g = self._group("Projects & Tools",
                        "Explorer, autonomy and per-run limits.")
        self.hide_technical = self._check("hide_technical", d)
        self._row(g, "Hide technical folders", self.hide_technical)
        self.max_tree_depth = self._spin("max_tree_depth", d, 1, 8)
        self._row(g, "Explorer depth", self.max_tree_depth)
        self.allow_tools = self._check("allow_tools", d)
        self._row(g, "Enable Talven tools", self.allow_tools)
        self.chatbot_mode_setting = self._check("chatbot_mode", d)
        self._row(g, "Default to Chatbot mode", self.chatbot_mode_setting)
        self.show_run_plan = self._check("show_run_plan", d)
        self._row(g, "Show Run Plan before Build", self.show_run_plan,
                  "Before a Build run, show its editable steps, limits, and "
                  "definition of done. Ask and Review remain immediate.")
        self.task_max_minutes = self._spin("task_max_minutes", d, 1, 240)
        self._row(g, "Default run time (minutes)", self.task_max_minutes)
        self.task_max_tool_calls = self._spin(
            "task_max_tool_calls", d, 1, 100)
        self._row(g, "Default tool-call limit", self.task_max_tool_calls)
        self.task_max_files = self._spin("task_max_files", d, 1, 200)
        self._row(g, "Default file-change limit", self.task_max_files)
        self.desktop_operator_enabled = self._check(
            "desktop_operator_enabled", d)
        self._row(
            g, "Allow desktop app control", self.desktop_operator_enabled,
            "Lets Talven visibly control installed Windows apps using the "
            "mouse and keyboard. It will not automate terminals, credential "
            "prompts, or security apps. Restart Talven after changing this "
            "setting.")
        self.autonomy_level = self._combo(
            "autonomy_level", ("Read-only", "Balanced", "Full project"), d)
        self._row(
            g, "Default autonomy", self.autonomy_level,
            "A coarse permission preset. The Default work mode below is what "
            "the composer actually starts in; you can still change the mode "
            "per message.")
        self.default_work_mode = QComboBox()
        self.default_work_mode.addItems(list(WORK_MODES))
        self.default_work_mode.setCurrentText(_resolve_work_mode(self.settings))
        self._bind("work_mode", self.default_work_mode)
        self._row(
            g, "Default work mode", self.default_work_mode,
            "Mode the composer starts in. Uncensored combines Ask, Plan, "
            "Build and Review with direct answers; it can write files and run "
            "commands only after you approve each full run.")
        self.max_autonomous_phases = self._spin(
            "max_autonomous_phases", d, 1, 1000)
        self._row(
            g, "Autonomous phase budget", self.max_autonomous_phases,
            "Maximum durable Build phases for one mission. Each phase saves "
            "its progress and can continue large architecture work without "
            "depending on one chat response.")
        self.max_bg_jobs = self._spin("max_bg_jobs", d, 1, 10)
        self._row(
            g, "Max background jobs", self.max_bg_jobs,
            "How many detached terminal jobs (servers, watchers, suites) may "
            "run at once.")
        self.confirm_bulk_delete = self._check("confirm_bulk_delete", d)
        self._row(g, "Confirm bulk delete", self.confirm_bulk_delete)

        # --- Notifications & background -----------------------------
        g = self._group(
            "Notifications & Background",
            "Alerts, the notification area, and what stays running when you "
            "close Talven. Every background option is off by default.")
        self.notify_background = self._check("notify_background", d)
        self._row(
            g, "Background finish alerts", self.notify_background,
            "Toast + sound when a background chat finishes while you work "
            "elsewhere.")
        self.notify_system = self._check("notify_system", d)
        self._row(
            g, "Desktop notifications", self.notify_system,
            "Desktop notifications for finished tasks, questions that need "
            "you, and important errors \u2014 shown even when the window is "
            "hidden.")
        self.notify_sound = self._check("notify_sound", d)
        self._row(g, "Notification sound", self.notify_sound)
        self.toast_seconds = self._spin("toast_seconds", d, 1, 10)
        self._row(g, "Toast duration (s)", self.toast_seconds)
        self.close_to_tray = self._check("close_to_tray", d)
        self._row(
            g, "Keep running when closed", self.close_to_tray,
            "Off by default: closing the window exits Talven. When enabled, "
            "closing keeps Talven in the notification area so background runs "
            "and the quick prompt keep working.")
        self.tray_enabled = self._check("tray_enabled", d)
        self._row(
            g, "Show notification-area icon", self.tray_enabled,
            "Off by default: no tray icon is created. When enabled, Talven "
            "shows its icon in the Windows notification area while it runs, "
            "with Open Talven and Exit Talven actions.")
        self.keep_engine_running = self._check("keep_engine_running", d)
        self._row(
            g, "Keep local model engine running", self.keep_engine_running,
            "Off by default: exiting Talven stops its local model server so "
            "no background engine remains. When enabled, exiting leaves the "
            "local model server running (it keeps using RAM/VRAM and its "
            "local port) so the next launch can start faster.")

        # --- Shortcuts ----------------------------------------------
        g = self._group("Shortcuts", "Keyboard and system-wide shortcuts.")
        for label_text, combo_text in (("New chat", "Ctrl + N"),
                                       ("Command palette", "Ctrl + K"),
                                       ("Settings", "Ctrl + ,"),
                                       ("Send", "Ctrl + Enter")):
            row = QWidget()
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 2, 0, 2)
            label = QLabel(label_text)
            label.setObjectName("SettingLabel")
            label.setFixedWidth(240)
            line.addWidget(label)
            value = QLabel(combo_text)
            value.setObjectName("Muted")
            line.addWidget(value)
            line.addStretch(1)
            g["layout"].addWidget(row)
            entry = {"widget": row,
                     "text": f"{label_text} {combo_text}".lower()}
            g["rows"].append(entry)
            self._rows.append(entry)
        self.quick_prompt_shortcut = self._line(
            "quick_prompt_shortcut", d, "Ctrl+Alt+Space")
        self.quick_prompt_shortcut.setToolTip(
            "System-wide shortcut that opens the Quick prompt window from any "
            "application. Needs at least one modifier (Ctrl, Alt, Shift or Win).")
        self._row(
            g, "Quick prompt (global)", self.quick_prompt_shortcut,
            "A system-wide shortcut is registered with Windows. If another "
            "application already owns the combination, Talven says so and "
            "falls back to an in-app shortcut.")

        # --- Advanced & data ----------------------------------------
        g = self._group("Advanced & Local Data",
                        "Diagnostics, long-run limits, and removing local data.")
        self.debug = self._check("debug", d)
        self._row(g, "Debug information", self.debug)
        self.run_budget_hours = self._spin("run_budget_hours", d, 1, 72)
        self._row(
            g, "Run budget (hours)", self.run_budget_hours,
            "Maximum hours one autonomous Build run may work without you. "
            "Applies on next run.")
        self.max_continuations = self._spin("max_continuations", d, 1, 100)
        self._row(g, "Max output continuations", self.max_continuations)
        self.stall_limit = self._spin("stall_limit", d, 1, 20)
        self._row(
            g, "Stall limit", self.stall_limit,
            "Stop a run after this many iterations with zero measurable "
            "progress (files written / tools used).")
        self.keep_backups = self._spin("keep_backups", d, 1, 20)
        self._row(g, "Backup versions kept", self.keep_backups)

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
        g["layout"].addWidget(erase_row)
        entry = {"widget": erase_row,
                 "text": "remove all talven data erase reset local data privacy"}
        g["rows"].append(entry)
        self._rows.append(entry)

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
        """Restore every control to its documented default (not yet saved)."""
        defaults = _dialog_defaults()
        self._suspend_track = True
        try:
            for key, widget in self._binds:
                if key in defaults:
                    self._set_widget_value(key, widget, defaults[key])
        finally:
            self._suspend_track = False
        self._set_save_state("Defaults restored \u2014 save to apply", "dirty")

    # ------------------------------------------------------------ actions
    def save(self):
        self.settings.update(self._collect())
        try:
            from src.gui import main as _main
            _main.write_json(_main.SETTINGS_FILE, self.settings)
        except Exception:
            pass
        self._initial_values = self._collect()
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
