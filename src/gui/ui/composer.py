"""Floating auto-growing chat composer for the rebuilt Talven interface.

A single compact card: attachment chips on top, an auto-growing input, and
one row of compact controls (attach menu, mode toggle, and popover menus for
work mode / workflow / profile / role).  Stop replaces Send while a run is
active, so the composer always shows the one action that matters.
"""
from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QMenu, QSizePolicy, QTextEdit,
    QToolButton, QVBoxLayout, QWidget,
)

from . import icons
from .motion import IconButton, LoadingIndicator
from .tokens import font_size, theme_for


class ComposerInput(QTextEdit):
    """Auto-growing input: from two lines up to a bounded max height."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAcceptRichText(False)
        self.setTabChangesFocus(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        try:
            self.viewport().setAutoFillBackground(False)
        except Exception:
            pass
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.document().documentLayout().documentSizeChanged.connect(self._resize)
        self._min_lines = 2
        self._max_lines = 10

    def _line_height(self) -> int:
        try:
            return int(self.fontMetrics().height())
        except Exception:
            return 18

    def _resize(self, _size=None):
        step = self._line_height() + 2
        doc = int(self.document().size().height()) + 12
        height = max(self._min_lines * step, min(doc, self._max_lines * step))
        self.setFixedHeight(max(height, step))

    def set_bounds(self, min_lines: int = 2, max_lines: int = 10) -> None:
        self._min_lines = max(1, int(min_lines))
        self._max_lines = max(self._min_lines, int(max_lines))
        self._resize()

    def reset_height(self) -> None:
        self._resize()


class ComposerCard(QFrame):
    """The whole floating composer (chips + input + compact controls)."""

    send_requested = object  # placeholder; real wiring done by owner

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.setObjectName("Composer")
        self.owner = owner
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 10, 10, 10)
        outer.setSpacing(6)

        # Attachment chips (hidden when empty; rebuilt by the window).
        self.chips_container = QWidget()
        self.chips_row = QHBoxLayout(self.chips_container)
        self.chips_row.setContentsMargins(0, 0, 0, 0)
        self.chips_row.setSpacing(6)
        self.chips_container.setVisible(False)
        outer.addWidget(self.chips_container)

        # Input + send/stop column.
        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.input = ComposerInput(self)
        self.input.setPlaceholderText("Message Talven...")
        self.input.installEventFilter(owner)
        input_row.addWidget(self.input, 1)

        side = QVBoxLayout()
        side.setSpacing(6)
        self.send_button = IconButton(
            "send", tooltip="Send message (Enter / Ctrl+Enter)")
        self.send_button.setAccessibleName("Send message")
        self.send_button.clicked.connect(owner.send_message)
        side.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)

        self.stop_button = IconButton(
            "stop", tooltip="Stop generation")
        self.stop_button.setAccessibleName("Stop generation")
        self.stop_button.setVisible(False)
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(owner.stop_generation)
        side.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignBottom)
        input_row.addLayout(side)
        outer.addLayout(input_row)

        # Compact control row: attach menu, mode toggle, popover menus,
        # honest performance readout, and the activity status.
        controls = QHBoxLayout()
        controls.setSpacing(6)

        # Prominent Model button: opens the unified model chooser covering
        # installed local, engine-managed and configured remote/API models.
        self.model_button = QToolButton()
        self.model_button.setObjectName("ModelButton")
        self.model_button.setText("Model")
        self.model_button.setIcon(icons.semantic_icon("models", color="#ffffff", size=15))
        self.model_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.model_button.setToolTip("Choose a model for this chat or the global default")
        self.model_button.setAccessibleName("Choose model")
        self.model_button.clicked.connect(
            lambda _checked=False: owner.open_model_chooser())
        controls.addWidget(self.model_button)

        attach = self._menu_button(
            "paperclip", "Attach", "Attach files or a folder as read-only context")
        attach_menu = QMenu(attach)
        files_action = attach_menu.addAction("Attach files...")
        files_action.triggered.connect(owner.attach_files)
        folder_action = attach_menu.addAction("Attach folder...")
        folder_action.triggered.connect(owner.attach_folder)
        attach.setMenu(attach_menu)
        attach.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        controls.addWidget(attach)

        capture = IconButton(
            "camera", tooltip="Screenshot the foreground window into this chat")
        capture.clicked.connect(owner.capture_window_to_chat)
        controls.addWidget(capture)

        self.mode_button = QToolButton()
        self.mode_button.setText("Dev")
        self.mode_button.setObjectName("ModeButton")
        self.mode_button.setToolTip(
            "Toggle between Developer and Chatbot mode")
        self.mode_button.setCheckable(True)
        self.mode_button.clicked.connect(owner.toggle_mode)
        controls.addWidget(self.mode_button)

        self.work_mode_selector = self._popover_combo(
            ["Ask", "Plan", "Build", "Review", "Uncensored"],
            default_text=self._saved_work_mode(),
            tooltip=(
                "Ask explains, Plan researches without edits, Build works "
                "autonomously, Review inspects changes, Uncensored combines "
                "all four capabilities with direct answers (still requires "
                "approval to write or run commands)."),
            max_width=118,
        )
        controls.addWidget(self.work_mode_selector)

        self.coding_workflow_selector = self._popover_combo(
            ["Auto", "Sprint", "Project", "Mission"],
            default_text=str(owner.settings.get("coding_workflow", "Auto")),
            tooltip=(
                "Coding workflow: Auto chooses by request scope; Sprint "
                "writes a bounded feature directly; Project reads relevant "
                "existing code first; Mission enables long autonomous work."),
            max_width=96,
        )
        controls.addWidget(self.coding_workflow_selector)

        self.model_profile_selector = QComboBox()
        for label, value in (("Quick", "quick"), ("Balanced", "balanced"),
                             ("Coding", "coding"), ("Low-RAM", "low_ram")):
            self.model_profile_selector.addItem(label, value)
        index = self.model_profile_selector.findData(
            owner.settings.get("model_profile", "balanced"))
        self.model_profile_selector.setCurrentIndex(max(index, 0))
        self.model_profile_selector.setToolTip(
            "Local model profile. Response budget applies now; context and "
            "threads apply after server restart.")
        controls.addWidget(self._wrap_combo(self.model_profile_selector, 96))

        controls.addStretch()

        self.loading_indicator = LoadingIndicator(self)
        self.loading_indicator.setToolTip(
            "Animated circular indicator shown while Talven is thinking, "
            "reading, writing, testing, or finishing.")
        controls.addWidget(self.loading_indicator)

        self.activity_status = QLabel("")
        self.activity_status.setObjectName("AIStatus")
        self.activity_status.setToolTip("What Talven is doing right now")
        controls.addWidget(self.activity_status)

        self.perf_label = QLabel("")
        self.perf_label.setObjectName("Muted")
        self.perf_label.setToolTip("Last turn: total time, tokens, tokens/sec")
        controls.addWidget(self.perf_label)
        outer.addLayout(controls)

        # Keyboard: Ctrl+Enter always sends, Enter follows the setting.
        self._ctrl_send = QShortcut(QKeySequence("Ctrl+Return"), self.input)
        self._ctrl_send.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._ctrl_send.activated.connect(owner.send_message)
    # -- helpers -------------------------------------------------------
    def _saved_work_mode(self) -> str:
        owner = self.owner
        saved = owner.settings.get("work_mode", "")
        if saved not in {"Ask", "Plan", "Build", "Review", "Uncensored"}:
            saved = {"Read-only": "Ask", "Balanced": "Plan",
                     "Full project": "Build"}.get(
                owner.settings.get("autonomy_level"), "Build")
        return saved

    def _menu_button(self, icon_name: str, label: str, tooltip: str) -> QToolButton:
        button = QToolButton()
        button.setObjectName("HeaderButton")
        button.setText(label)
        button.setIcon(icons.semantic_icon(icon_name, color="#a7b1c8", size=15))
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        return button

    def _popover_combo(self, items, default_text="", tooltip="", max_width=120):
        combo = QComboBox()
        combo.addItems(items)
        if default_text:
            combo.setCurrentText(default_text)
        if tooltip:
            combo.setToolTip(tooltip)
        return self._wrap_combo(combo, max_width)

    def _wrap_combo(self, combo, max_width):
        combo.setMaximumWidth(max_width)
        combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(3)
        return combo

    # -- state surface used by the window ------------------------------
    def set_running(self, running: bool) -> None:
        self.send_button.setVisible(not running)
        self.stop_button.setVisible(bool(running))
        self.stop_button.setEnabled(bool(running))
        self.setProperty("busy", "true" if running else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        try:
            if running:
                self.loading_indicator.start(
                    "Thinking")
            else:
                self.loading_indicator.stop()
        except Exception:
            pass

    def set_status(self, text: str) -> None:
        self.activity_status.setText(str(text)[:80])
        self.activity_status.setToolTip(str(text))
        try:
            if self.loading_indicator.isVisible():
                self.loading_indicator.set_status(str(text))
        except Exception:
            pass

    def clear_input(self) -> None:
        self.input.clear()
        self.input.reset_height()

    def set_theme_colors(self, settings) -> None:
        t = theme_for(settings)
        accent = t.get("accent", "#5b8cff")
        for name, button in (("send", self.send_button), ("stop", self.stop_button)):
            button.set_icon(name)
            button.set_color(accent)


def build_composer(owner, parent=None) -> ComposerCard:
    """Construct the composer and mirror the compact-button API the window
    and tests expect (input/send_button/stop_button plus the selectors)."""
    composer = ComposerCard(owner, parent)
    return composer
