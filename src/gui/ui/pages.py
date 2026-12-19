"""Rebuilt pages for the Talven interface (Section 19.2): Chat welcome,
Home, Tasks, Projects, Memory, Tools, Artifacts, Agents, Models, Health,
Activity.  Every builder keeps the widget attribute names the window
controller methods and tests rely on, while using the new design system.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QComboBox, QFileDialog, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QProgressBar, QPushButton, QScrollArea, QFormLayout, QSizePolicy,
    QSpinBox, QSplitter, QTabWidget, QTextBrowser, QTextEdit, QToolButton,
    QTreeWidget, QVBoxLayout, QWidget,
)

from . import icons
from .motion import IconButton, apply_icon
from .tokens import theme_for


# ---------------------------------------------------------------
# shared builders
# ---------------------------------------------------------------

def _page_header(parent, window, title, subtitle="", actions=()):
    head = QHBoxLayout()
    titles = QVBoxLayout()
    t = QLabel(title)
    t.setObjectName("PageTitle")
    titles.addWidget(t)
    if subtitle:
        s = QLabel(subtitle)
        s.setObjectName("PageSubtitle")
        s.setWordWrap(True)
        titles.addWidget(s)
    head.addLayout(titles, 1)
    for text, handler, primary in actions:
        btn = QPushButton(text)
        btn.setObjectName("PrimaryButton" if primary else "SecondaryButton")
        btn.clicked.connect(handler)
        head.addWidget(btn)
    parent.addLayout(head)
    return head


def _empty_state(parent, text, actions=()):
    box = QFrame()
    box.setObjectName("InfoCard")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(20, 22, 20, 22)
    layout.setSpacing(10)
    label = QLabel(text)
    label.setObjectName("Muted")
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(label)
    if actions:
        row = QHBoxLayout()
        row.addStretch()
        for text_btn, handler, primary in actions:
            btn = QPushButton(text_btn)
            if primary:
                btn.setObjectName("PrimaryButton")
            btn.clicked.connect(handler)
            row.addWidget(btn)
        row.addStretch()
        layout.addLayout(row)
    parent.addWidget(box)
    return box


def _scroll():
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setObjectName("ChatScroll")
    return scroll


def _stat_card(label, value, subtitle):
    frame = QFrame()
    frame.setObjectName("StatCard")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(20, 18, 20, 18)
    l = QLabel(label)
    l.setObjectName("SmallLabel")
    layout.addWidget(l)
    v = QLabel(value)
    v.setObjectName("StatValue")
    layout.addWidget(v)
    s = QLabel(subtitle)
    s.setObjectName("Muted")
    layout.addWidget(s)
    frame.value_label = v
    frame.sub_label = s
    return frame


# ---------------------------------------------------------------
# Chat page: wide transcript + floating composer + welcome state
# ---------------------------------------------------------------

def greeting_text(window) -> str:
    """Time-aware greeting from the configured display name."""
    try:
        from datetime import datetime
        hour = datetime.now().hour
    except Exception:
        hour = time.localtime().tm_hour if hasattr(time, "localtime") else 9
    if hour < 12:
        daypart = "Good morning"
    elif hour < 18:
        daypart = "Good afternoon"
    else:
        daypart = "Good evening"
    name = ""
    try:
        name = str(window.settings.get("display_name", "") or "").strip()
    except Exception:
        name = ""
    return f"{daypart}, {name}." if name else f"{daypart}."


def _suggestion_chips(window, layout):
    chips_row = QHBoxLayout()
    chips_row.setSpacing(8)
    chips = [
        "Summarise what changed in this project recently",
        "Review the latest diff and flag risks",
        "Run the project tests and fix any failures",
        "Explain how this codebase is structured",
    ]
    for text in chips:
        chip = QPushButton(text)
        chip.setObjectName("ChipButton")
        chip.setToolTip("Send this prompt in a new chat")
        chip.clicked.connect(
            lambda checked=False, prompt=text: _use_suggestion(window, prompt))
        chips_row.addWidget(chip)
    chips_row.addStretch()
    layout.addLayout(chips_row)


def _use_suggestion(window, prompt):
    window.navigate(1)
    window.composer.input.setPlainText(prompt)
    window.composer.input.setFocus()


def build_chat(window) -> QWidget:
    """Spacious transcript with welcome state, floating composer, jump."""
    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)

    # Top strip: title + contextual actions (icons, tooltips).
    top = QFrame()
    top_row = QHBoxLayout(top)
    top_row.setContentsMargins(24, 12, 24, 6)
    top_row.setSpacing(8)
    window.chat_title = QLabel("New conversation")
    window.chat_title.setObjectName("ConversationTitle")
    window.chat_title.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse)
    top_row.addWidget(window.chat_title, 1)
    window.chat_count = QLabel("")
    window.chat_count.setObjectName("Muted")
    top_row.addWidget(window.chat_count)

    def _chip(text, tooltip, handler, danger=False):
        btn = QToolButton()
        btn.setText(text)
        btn.setObjectName("DangerAction" if danger else "CardAction")
        btn.setToolTip(tooltip)
        btn.setAccessibleName(tooltip)
        btn.clicked.connect(handler)
        return btn

    task_btn = _chip("+ Task", "Create a task from the composer text",
                     window.create_task_from_chat)
    top_row.addWidget(task_btn)
    window.auto_read_button = _chip("Read", "Read replies aloud automatically",
                                    window.toggle_auto_read)
    window.auto_read_button.setCheckable(True)
    window.auto_read_button.setChecked(
        bool(window.settings.get("auto_read", False)))
    top_row.addWidget(window.auto_read_button)
    top_row.addWidget(_chip("Copy", "Copy full conversation as plain text",
                            window.copy_chat))
    top_row.addWidget(_chip("Export", "Export conversation as Markdown",
                            window.export_conversation))
    top_row.addWidget(_chip("Rename", "Rename this conversation",
                            window.rename_chat))
    top_row.addWidget(_chip("Delete", "Delete this conversation",
                            window.delete_chat, danger=True))
    root.addWidget(top)

    window.elite_banner = QLabel("ELITE MODE")
    window.elite_banner.setObjectName("EliteBanner")
    window.elite_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
    window.elite_banner.setVisible(False)
    banner_wrap = QHBoxLayout()
    banner_wrap.setContentsMargins(24, 0, 24, 0)
    banner_wrap.addWidget(window.elite_banner)
    root.addLayout(banner_wrap)

    window.chat_context = QLabel("")
    window.chat_context.setObjectName("Muted")
    window.chat_context.setWordWrap(True)
    context_wrap = QHBoxLayout()
    context_wrap.setContentsMargins(24, 0, 24, 0)
    context_wrap.addWidget(window.chat_context)
    root.addLayout(context_wrap)

    # Transcript scroll.
    window.chat_scroll = QScrollArea()
    window.chat_scroll.setWidgetResizable(True)
    window.chat_scroll.setObjectName("ChatScroll")
    window.chat_content = QWidget()
    window.chat_layout = QVBoxLayout(window.chat_content)
    window.chat_layout.setContentsMargins(40, 16, 40, 12)
    window.chat_layout.setSpacing(14)
    window.chat_layout.addStretch()
    window.chat_scroll.setWidget(window.chat_content)
    root.addWidget(window.chat_scroll, 1)

    # Welcome overlay (genuine new chats only).
    window.welcome_card = QFrame()
    window.welcome_card.setObjectName("WelcomeCard")
    welcome_layout = QVBoxLayout(window.welcome_card)
    welcome_layout.setContentsMargins(48, 42, 48, 36)
    welcome_layout.setSpacing(10)
    welcome_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    window.welcome_greeting = QLabel(greeting_text(window))
    window.welcome_greeting.setObjectName("HeroTitle")
    window.welcome_greeting.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    welcome_layout.addWidget(window.welcome_greeting)
    prompt_label = QLabel("Where should we begin?")
    prompt_label.setObjectName("HeroSubtitle")
    prompt_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    welcome_layout.addWidget(prompt_label)
    _suggestion_chips(window, welcome_layout)
    root.addWidget(window.welcome_card)

    # Jump-to-latest button (unchanged behaviour).
    window.jump_btn = QPushButton("Latest", window.chat_scroll)
    window.jump_btn.setObjectName("JumpButton")
    window.jump_btn.setFixedSize(80, 28)
    window.jump_btn.clicked.connect(window.scroll_chat_bottom)
    window.jump_btn.hide()

    def _on_scroll(value):
        bar = window.chat_scroll.verticalScrollBar()
        show = value < bar.maximum() - 60 and bar.maximum() > 100
        window.jump_btn.setVisible(show)
        if show:
            window.jump_btn.move(
                window.chat_scroll.width() - 90,
                window.chat_scroll.height() - 44,
            )

    window.chat_scroll.verticalScrollBar().valueChanged.connect(_on_scroll)

    # Floating composer.
    from .composer import build_composer
    composer_wrap = QFrame()
    composer_wrap.setObjectName("ChatComposerWrap")
    wrap_layout = QVBoxLayout(composer_wrap)
    wrap_layout.setContentsMargins(60, 0, 60, 14)
    window.composer = build_composer(window, composer_wrap)
    # Alias composer controls onto the window BEFORE any events can reach
    # window.eventFilter, which checks self.input.
    window.input = window.composer.input
    window.send_button = window.composer.send_button
    window.stop_button = window.composer.stop_button
    window.chips_container = window.composer.chips_container
    window.chips_row = window.composer.chips_row
    for _name in ("model_button", "mode_button", "work_mode_selector",
                  "coding_workflow_selector", "model_profile_selector",
                  "perf_label", "activity_status"):
        setattr(window, _name, getattr(window.composer, _name))
    wrap_layout.addWidget(window.composer)
    root.addWidget(composer_wrap)
    return page


def update_welcome(window) -> None:
    """Show the greeting only on a genuinely new empty conversation."""
    conversation = getattr(window, "active_conversation", None) or {}
    empty = (not conversation.get("messages")
             and conversation.get("title", "") in ("New conversation", ""))
    window.welcome_greeting.setText(greeting_text(window))
    window.welcome_card.setVisible(bool(empty))
    try:
        window.chat_scroll.setVisible(not empty)
    except Exception:
        pass


# ---------------------------------------------------------------
# Home
# ---------------------------------------------------------------

def build_home(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(14)

    _page_header(
        outer, window, "Home",
        "Live status across tasks, models, memory, and tools.",
        actions=[
            ("+ New task", window._go_new_task, False),
            ("+ New chat", window.new_chat, False),
            ("Open project", window.choose_project, True),
        ])

    cards = QGridLayout()
    cards.setSpacing(12)
    window.home_health_card = _stat_card("SYSTEM HEALTH", "?", "Self-audit score")
    window.home_tasks_card = _stat_card("RUNNING TASKS", "0", "Active right now")
    window.home_model_card = _stat_card("ACTIVE MODEL", "?", "Inference engine")
    window.home_alerts_card = _stat_card("ALERTS", "0", "Critical issues")
    window.home_ai_card = _stat_card("AI ENGINE", "Connecting...", "Local model server")
    window.home_project_card = _stat_card(
        "PROJECT", window.project_path.name, "Current workspace")
    window.home_chats_card = _stat_card(
        "CONVERSATIONS", str(len(window.conversations)), "Saved locally")
    window.home_memory_card = _stat_card(
        "MEMORY", str(len(window.memory)), "Persistent entries")
    for i, card in enumerate((window.home_health_card, window.home_tasks_card,
                              window.home_model_card, window.home_alerts_card)):
        cards.addWidget(card, 0, i)
    for i, card in enumerate((window.home_ai_card, window.home_project_card,
                              window.home_chats_card, window.home_memory_card)):
        cards.addWidget(card, 1, i)
    outer.addLayout(cards)

    cols = QHBoxLayout()
    cols.setSpacing(12)
    left = QVBoxLayout()
    title = QLabel("Recent activity")
    title.setObjectName("SectionTitle")
    left.addWidget(title)
    window.home_activity_list = QListWidget()
    window.home_activity_list.setObjectName("RecentList")
    window.home_activity_list.setMaximumHeight(220)
    left.addWidget(window.home_activity_list)
    cols.addLayout(left, 1)
    right = QVBoxLayout()
    title = QLabel("Recent outputs")
    title.setObjectName("SectionTitle")
    right.addWidget(title)
    window.home_outputs_list = QListWidget()
    window.home_outputs_list.setObjectName("RecentList")
    window.home_outputs_list.setMaximumHeight(220)
    right.addWidget(window.home_outputs_list)
    cols.addLayout(right, 1)
    outer.addLayout(cols, 1)
    return page


def make_stat_card(label, value, subtitle):
    return _stat_card(label, value, subtitle)


# ---------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------

TASK_STATUSES = ("All", "Running", "Queued", "Completed", "Failed")


def build_tasks(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Tasks",
        "Running, queued, completed, and failed work.",
        actions=[("Chores", window.manage_chores, False),
                 ("Refresh", window.refresh_tasks, False)])
    new_row = QHBoxLayout()
    window.task_title_input = QLineEdit()
    window.task_title_input.setPlaceholderText("New task title")
    new_row.addWidget(window.task_title_input, 2)
    window.task_desc_input = QLineEdit()
    window.task_desc_input.setPlaceholderText("Description (optional)")
    new_row.addWidget(window.task_desc_input, 3)
    window.task_priority_input = QComboBox()
    window.task_priority_input.addItems(["1", "2", "3", "4", "5"])
    window.task_priority_input.setCurrentText("3")
    new_row.addWidget(window.task_priority_input)
    create = QPushButton("Create task")
    create.setObjectName("PrimaryButton")
    create.clicked.connect(window.create_task_from_ui)
    new_row.addWidget(create)
    outer.addLayout(new_row)

    filter_row = QHBoxLayout()
    window.tasks_filter = QComboBox()
    window.tasks_filter.addItems(TASK_STATUSES)
    window.tasks_filter.setCurrentText("All")
    window.tasks_filter.currentTextChanged.connect(window._on_tasks_filter)
    filter_row.addWidget(window.tasks_filter)
    window.tasks_search = QLineEdit()
    window.tasks_search.setPlaceholderText("Filter tasks")
    window.tasks_search.textChanged.connect(window._on_tasks_filter)
    filter_row.addWidget(window.tasks_search, 1)
    window.tasks_count_label = QLabel("")
    window.tasks_count_label.setObjectName("Muted")
    filter_row.addWidget(window.tasks_count_label)
    outer.addLayout(filter_row)

    scroll = _scroll()
    window.tasks_container = QWidget()
    window.tasks_layout = QVBoxLayout(window.tasks_container)
    window.tasks_layout.setContentsMargins(0, 0, 0, 0)
    window.tasks_layout.setSpacing(8)
    scroll.setWidget(window.tasks_container)
    outer.addWidget(scroll, 1)
    return page


# ---------------------------------------------------------------
# Projects
# ---------------------------------------------------------------

def build_projects(window) -> QWidget:
    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(28, 22, 28, 22)
    root.setSpacing(12)
    _page_header(
        root, window, "Projects",
        "Every known workspace with health, activity, and detail views.",
        actions=[
            ("Open project", window.choose_project, False),
            ("New from template", window.new_from_template, True),
        ])
    cards_title = QLabel("Known projects")
    cards_title.setObjectName("SectionTitle")
    root.addWidget(cards_title)
    scroll = _scroll()
    scroll.setMaximumHeight(210)
    window.project_cards_container = QWidget()
    window.project_cards_layout = QHBoxLayout(window.project_cards_container)
    window.project_cards_layout.setContentsMargins(0, 0, 0, 0)
    window.project_cards_layout.setSpacing(12)
    scroll.setWidget(window.project_cards_container)
    root.addWidget(scroll)
    detail_title = QLabel("Current project")
    detail_title.setObjectName("SectionTitle")
    root.addWidget(detail_title)
    tabs = QTabWidget()
    window.project_tabs = tabs
    root.addWidget(tabs, 1)

    overview_tab = QWidget(); overview_layout = QVBoxLayout(overview_tab)
    window.project_overview = QTextBrowser()
    window.project_overview.setObjectName("MessageText")
    overview_layout.addWidget(window.project_overview)
    tabs.addTab(overview_tab, "Overview")

    files_tab = QWidget(); files_root = QHBoxLayout(files_tab)
    files_root.setContentsMargins(0, 0, 0, 0)
    explorer = QFrame(); explorer.setObjectName("ExplorerPanel")
    explorer.setMinimumWidth(320)
    el = QVBoxLayout(explorer); el.setContentsMargins(16, 16, 16, 16)
    title = QLabel("Project Explorer")
    title.setObjectName("PanelTitle")
    el.addWidget(title)
    window.project_label = QLabel(str(window.project_path))
    window.project_label.setObjectName("Muted")
    window.project_label.setWordWrap(True)
    el.addWidget(window.project_label)
    window.project_tree = QTreeWidget()
    window.project_tree.setHeaderHidden(True)
    window.project_tree.itemClicked.connect(window.preview_project_file)
    el.addWidget(window.project_tree, 1)
    files_root.addWidget(explorer, 1)
    preview = QFrame(); preview.setObjectName("PreviewPanel")
    pl = QVBoxLayout(preview); pl.setContentsMargins(18, 18, 18, 18)
    window.preview_title = QLabel("File preview")
    window.preview_title.setObjectName("PanelTitle")
    pl.addWidget(window.preview_title)
    window.preview = QTextBrowser()
    window.preview.setObjectName("CodePreview")
    pl.addWidget(window.preview, 1)
    files_root.addWidget(preview, 2)
    tabs.addTab(files_tab, "Files")

    tasks_tab = QWidget(); tasks_layout = QVBoxLayout(tasks_tab)
    window.project_tasks_list = QListWidget()
    window.project_tasks_list.setObjectName("RecentList")
    tasks_layout.addWidget(window.project_tasks_list)
    tabs.addTab(tasks_tab, "Tasks")

    mem_tab = QWidget(); mem_layout = QVBoxLayout(mem_tab)
    window.project_memory_list = QListWidget()
    window.project_memory_list.setObjectName("RecentList")
    mem_layout.addWidget(window.project_memory_list)
    tabs.addTab(mem_tab, "Memories")

    out_tab = QWidget(); out_layout = QVBoxLayout(out_tab)
    window.project_outputs_list = QListWidget()
    window.project_outputs_list.setObjectName("RecentList")
    out_layout.addWidget(window.project_outputs_list)
    tabs.addTab(out_tab, "Outputs")

    act_tab = QWidget(); act_layout = QVBoxLayout(act_tab)
    window.project_activity_list = QListWidget()
    window.project_activity_list.setObjectName("RecentList")
    act_layout.addWidget(window.project_activity_list)
    tabs.addTab(act_tab, "Activity")
    return page


# ---------------------------------------------------------------
# Memory
# ---------------------------------------------------------------

def build_memory(window) -> QWidget:
    page = QWidget()
    root = QVBoxLayout(page)
    root.setContentsMargins(28, 22, 28, 22)
    root.setSpacing(12)
    _page_header(
        root, window, "Memory",
        "What Talven retains between conversations, organized by category.",
        actions=[
            ("+ Add memory", window.add_memory, True),
            ("+ Learn URL", window.learn_url_dialog, False),
            ("Refresh", window.refresh_memory, False),
        ])
    window.memory_stats = QLabel("")
    window.memory_stats.setObjectName("Muted")
    window.memory_stats.setWordWrap(True)
    root.addWidget(window.memory_stats)
    filter_row = QHBoxLayout()
    window.memory_category = QComboBox()
    window.memory_category.addItems(window.MEMORY_CATEGORIES)
    window.memory_category.currentTextChanged.connect(window._on_memory_filter)
    filter_row.addWidget(window.memory_category)
    window.memory_search = QLineEdit()
    window.memory_search.setPlaceholderText("Search memories")
    window.memory_search.textChanged.connect(window._on_memory_filter)
    filter_row.addWidget(window.memory_search, 1)
    root.addLayout(filter_row)
    window.memory_list = QListWidget()
    window.memory_list.setObjectName("MemoryList")
    root.addWidget(window.memory_list, 1)
    bottom = QHBoxLayout()
    delete = QPushButton("Delete selected")
    delete.clicked.connect(window.delete_memory)
    bottom.addWidget(delete)
    bottom.addStretch()
    root.addLayout(bottom)
    window._memory_view = []
    window._memory_filter = "All"
    window._memory_search_text = ""
    return page


# ---------------------------------------------------------------
# Tools
# ---------------------------------------------------------------

def build_tools(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Tools",
        "Every capability available to the agent.",
        actions=[("Refresh", window.refresh_tools, False)])
    window.tools_summary = QLabel("")
    window.tools_summary.setObjectName("Muted")
    window.tools_summary.setWordWrap(True)
    outer.addWidget(window.tools_summary)
    filter_row = QHBoxLayout()
    window.tools_category = QComboBox()
    window.tools_category.addItems(["All", "read", "write", "execute", "control"])
    window.tools_category.currentTextChanged.connect(window._on_tools_filter)
    filter_row.addWidget(window.tools_category)
    window.tools_search = QLineEdit()
    window.tools_search.setPlaceholderText("Search tools")
    window.tools_search.textChanged.connect(window._on_tools_filter)
    filter_row.addWidget(window.tools_search, 1)
    outer.addLayout(filter_row)
    scroll = _scroll()
    window.tools_container = QWidget()
    window.tools_grid = QGridLayout(window.tools_container)
    window.tools_grid.setSpacing(12)
    scroll.setWidget(window.tools_container)
    outer.addWidget(scroll, 1)
    window._tools_perm_filter = "All"
    window._tools_search_text = ""
    return page


# ---------------------------------------------------------------
# Artifacts (Workspace page, artifacts-first, responsive switcher)
# ---------------------------------------------------------------

def build_workspace(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Artifacts",
        "Files, images, code, reports, and exports with source and previews.",
        actions=[("Refresh", window.refresh_artifacts, False)])

    # Responsive left switcher instead of a clipped horizontal tab strip.
    body = QHBoxLayout()
    body.setSpacing(12)
    window.workspace_tabs = QTabWidget()
    window.workspace_tabs.setDocumentMode(True)
    window.workspace_tabs.setTabPosition(QTabWidget.TabPosition.West)

    # Artifacts tab
    artifacts_tab = QWidget(); artifacts_layout = QVBoxLayout(artifacts_tab)
    artifact_filter = QHBoxLayout()
    window.artifact_search = QLineEdit()
    window.artifact_search.setPlaceholderText("Filter artifacts")
    window.artifact_search.textChanged.connect(window._apply_artifact_filter)
    window.artifact_type = QComboBox()
    window.artifact_type.addItems(["All", "Code", "Images", "Docs", "Data", "Other"])
    window.artifact_type.currentTextChanged.connect(window._apply_artifact_filter)
    window.artifact_count = QLabel("")
    window.artifact_count.setObjectName("Muted")
    artifact_filter.addWidget(window.artifact_search, 1)
    artifact_filter.addWidget(window.artifact_type)
    artifact_filter.addWidget(window.artifact_count)
    artifacts_layout.addLayout(artifact_filter)
    split = QSplitter(Qt.Orientation.Horizontal)
    window.workspace_artifact_list = QListWidget()
    window.workspace_artifact_list.currentItemChanged.connect(
        window.open_workspace_artifact)
    split.addWidget(window.workspace_artifact_list)
    right = QWidget(); right_layout = QVBoxLayout(right)
    right_layout.setContentsMargins(8, 0, 0, 0)
    window.workspace_artifact_path = QLabel("Select an artifact")
    window.workspace_artifact_path.setObjectName("Muted")
    window.workspace_artifact_path.setWordWrap(True)
    window.workspace_artifact_meta = QLabel("")
    window.workspace_artifact_meta.setObjectName("Muted")
    window.workspace_artifact_meta.setWordWrap(True)
    window.workspace_artifact_source = QTextEdit()
    window.workspace_artifact_source.setReadOnly(True)
    window.workspace_artifact_source.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
    window.workspace_artifact_source.setObjectName("TerminalOutput")
    window.workspace_artifact_source.setPlaceholderText(
        "Select an artifact to preview it here.")
    actions = QHBoxLayout()
    window.workspace_artifact_preview_btn = QPushButton("Preview")
    window.workspace_artifact_preview_btn.setToolTip(
        "Preview the selected artifact in a focused viewer")
    window.workspace_artifact_preview_btn.clicked.connect(
        window.preview_workspace_artifact)
    open_btn = QPushButton("Open")
    open_btn.setToolTip("Open the selected artifact with its default app")
    open_btn.clicked.connect(window.open_workspace_artifact_external)
    copy_btn = QPushButton("Copy complete file")
    copy_btn.setToolTip("Copy the complete artifact text")
    copy_btn.clicked.connect(window.copy_workspace_artifact)
    window.workspace_artifact_copy_btn = copy_btn
    save_btn = QPushButton("Save As...")
    save_btn.setToolTip("Save a verified copy to a destination you choose")
    save_btn.clicked.connect(window.save_workspace_artifact_as)
    download_btn = QPushButton("Download")
    download_btn.setToolTip("Save a copy into your Downloads folder")
    download_btn.clicked.connect(window.download_workspace_artifact)
    refresh_btn = QPushButton("Refresh")
    refresh_btn.setToolTip("Rescan the current project for artifacts")
    refresh_btn.clicked.connect(window.refresh_workspace_artifacts)
    for button in (window.workspace_artifact_preview_btn, open_btn,
                   copy_btn, save_btn, download_btn):
        actions.addWidget(button)
    actions.addStretch()
    actions.addWidget(refresh_btn)
    right_layout.addWidget(window.workspace_artifact_path)
    right_layout.addWidget(window.workspace_artifact_meta)
    right_layout.addWidget(window.workspace_artifact_source, 1)
    right_layout.addLayout(actions)
    split.addWidget(right)
    split.setSizes([300, 820])
    artifacts_layout.addWidget(split, 1)
    window.workspace_tabs.addTab(artifacts_tab, "Artifacts")

    # Remaining operational tabs (preserved capabilities).
    profile_tab = QWidget(); profile_layout = QVBoxLayout(profile_tab)
    window.workspace_profile = QTextBrowser()
    window.workspace_profile.setObjectName("MessageText")
    profile_layout.addWidget(window.workspace_profile)
    window.workspace_tabs.addTab(profile_tab, "Project")

    brief_tab = QWidget(); brief_layout = QVBoxLayout(brief_tab)
    intro = QLabel("Durable context that guides every coding task in this project.")
    intro.setObjectName("Muted"); intro.setWordWrap(True)
    brief_layout.addWidget(intro)
    window.brief_goal = QTextEdit()
    window.brief_goal.setPlaceholderText("Product goal")
    window.brief_goal.setMaximumHeight(115)
    window.brief_conventions = QTextEdit()
    window.brief_conventions.setPlaceholderText("Conventions")
    window.brief_conventions.setMaximumHeight(150)
    window.brief_constraints = QTextEdit()
    window.brief_constraints.setPlaceholderText("Constraints")
    window.brief_constraints.setMaximumHeight(150)
    for label, editor in (("Goal", window.brief_goal),
                          ("Conventions", window.brief_conventions),
                          ("Constraints", window.brief_constraints)):
        brief_layout.addWidget(QLabel(label)); brief_layout.addWidget(editor)
    save = QPushButton("Save project brief")
    save.setObjectName("PrimaryButton")
    save.clicked.connect(window.save_project_brief)
    brief_layout.addWidget(save); brief_layout.addStretch()
    window.workspace_tabs.addTab(brief_tab, "Project brief")

    plan_tab = QWidget(); plan_layout = QVBoxLayout(plan_tab)
    window.workspace_checkpoints = QListWidget()
    plan_layout.addWidget(window.workspace_checkpoints, 1)
    resume = QPushButton("Resume selected checkpoint")
    resume.clicked.connect(window.resume_workspace_checkpoint)
    plan_layout.addWidget(resume)
    window.workspace_tabs.addTab(plan_tab, "Plan & recovery")

    evidence_tab = QWidget(); evidence_layout = QVBoxLayout(evidence_tab)
    window.workspace_evidence = QTextEdit()
    window.workspace_evidence.setReadOnly(True)
    window.workspace_evidence.setObjectName("TerminalOutput")
    evidence_layout.addWidget(window.workspace_evidence, 1)
    refresh_ev = QPushButton("Refresh evidence")
    refresh_ev.clicked.connect(window.refresh_workspace_evidence)
    evidence_layout.addWidget(refresh_ev)
    window.workspace_tabs.addTab(evidence_tab, "Evidence")

    evaluation_tab = QWidget(); evaluation_layout = QVBoxLayout(evaluation_tab)
    window.workspace_evaluation_list = QListWidget()
    evaluation_layout.addWidget(window.workspace_evaluation_list, 1)
    window.workspace_evaluation_result = QTextEdit()
    window.workspace_evaluation_result.setReadOnly(True)
    window.workspace_evaluation_result.setMaximumHeight(180)
    window.workspace_evaluation_result.setObjectName("TerminalOutput")
    evaluation_layout.addWidget(window.workspace_evaluation_result)
    form = QGroupBox("Custom scenario")
    custom = QFormLayout(form)
    window.evaluation_name = QLineEdit()
    window.evaluation_request = QTextEdit()
    window.evaluation_request.setMaximumHeight(70)
    window.evaluation_expected_text = QLineEdit()
    window.evaluation_expected_tool = QLineEdit()
    window.evaluation_profile = QComboBox()
    for label, value in (("Quick", "quick"), ("Balanced", "balanced"),
                         ("Coding", "coding"), ("Low-RAM", "low_ram")):
        window.evaluation_profile.addItem(label, value)
    custom.addRow("Name", window.evaluation_name)
    custom.addRow("Prompt", window.evaluation_request)
    custom.addRow("Required text", window.evaluation_expected_text)
    custom.addRow("Expected tool", window.evaluation_expected_tool)
    custom.addRow("Profile", window.evaluation_profile)
    save_custom = QPushButton("Save custom scenario")
    save_custom.clicked.connect(window.save_workspace_evaluation)
    custom.addRow("", save_custom)
    evaluation_layout.addWidget(form)
    eval_actions = QHBoxLayout()
    window.workspace_run_evaluation = QPushButton("Run selected scenario")
    window.workspace_run_evaluation.setObjectName("PrimaryButton")
    window.workspace_run_evaluation.clicked.connect(window.run_workspace_evaluation)
    refresh_results = QPushButton("Refresh results")
    refresh_results.clicked.connect(window.refresh_workspace_evaluations)
    eval_actions.addWidget(window.workspace_run_evaluation)
    eval_actions.addWidget(refresh_results)
    eval_actions.addStretch()
    evaluation_layout.addLayout(eval_actions)
    window.workspace_tabs.addTab(evaluation_tab, "Evaluations")

    simulation_tab = QWidget(); simulation_layout = QVBoxLayout(simulation_tab)
    window.simulation_request = QTextEdit()
    window.simulation_request.setPlaceholderText("Task to simulate")
    window.simulation_request.setMaximumHeight(100)
    simulation_layout.addWidget(window.simulation_request)
    window.simulation_result = QTextEdit()
    window.simulation_result.setReadOnly(True)
    window.simulation_result.setObjectName("TerminalOutput")
    simulation_layout.addWidget(window.simulation_result, 1)
    simulate = QPushButton("Simulate safely")
    simulate.setObjectName("PrimaryButton")
    simulate.clicked.connect(window.run_workspace_simulation)
    simulation_layout.addWidget(simulate)
    window.workspace_tabs.addTab(simulation_tab, "Simulation")

    changes_tab = QWidget(); changes_layout = QVBoxLayout(changes_tab)
    window.workspace_changes = QTextBrowser()
    window.workspace_changes.setObjectName("MessageText")
    changes_layout.addWidget(window.workspace_changes, 1)
    change_actions = QHBoxLayout()
    for label, handler in (
            ("Review current changes", window.review_workspace_changes),
            ("Rollback task changes", window.rollback_workspace_changes),
            ("Coach: Accept", lambda: window.record_coach_decision("accepted")),
            ("Coach: Reject", lambda: window.record_coach_decision("rejected")),
            ("Coach: Request changes",
             lambda: window.record_coach_decision("changes_requested"))):
        button = QPushButton(label)
        button.clicked.connect(handler)
        change_actions.addWidget(button)
    change_actions.addStretch()
    changes_layout.addLayout(change_actions)
    window.workspace_tabs.addTab(changes_tab, "Changes")

    terminal_tab = QWidget(); terminal_layout = QVBoxLayout(terminal_tab)
    command_row = QHBoxLayout()
    window.workspace_command = QTextEdit()
    window.workspace_command.setPlaceholderText(
        "python -m pytest tests -q\ngit status")
    window.workspace_command.setMaximumHeight(94)
    run = QPushButton("Run")
    run.setObjectName("PrimaryButton")
    run.clicked.connect(window.run_workspace_command)
    command_row.addWidget(window.workspace_command, 1)
    command_row.addWidget(run)
    terminal_layout.addLayout(command_row)
    quick_row = QHBoxLayout()
    for label, command in (("Git status", "git status"),
                           ("Tests", "python -m pytest -q"),
                           ("Python version", "python --version")):
        quick = QPushButton(label)
        quick.clicked.connect(
            lambda checked=False, value=command: window.run_terminal_quick(value))
        quick_row.addWidget(quick)
    quick_row.addStretch()
    terminal_layout.addLayout(quick_row)
    window.workspace_terminal_output = QTextEdit()
    window.workspace_terminal_output.setReadOnly(True)
    window.workspace_terminal_output.setObjectName("MessageText")
    terminal_layout.addWidget(window.workspace_terminal_output, 1)
    window.workspace_terminal_history = QComboBox()
    window.workspace_terminal_history.setPlaceholderText("Recent commands")
    window.workspace_terminal_history.activated.connect(
        window.select_terminal_history)
    terminal_layout.addWidget(window.workspace_terminal_history)
    window.workspace_tabs.addTab(terminal_tab, "Terminal")

    tests_tab = QWidget(); tests_layout = QVBoxLayout(tests_tab)
    window.workspace_test_summary = QLabel("Use the discovered project commands.")
    window.workspace_test_summary.setObjectName("Muted")
    window.workspace_test_summary.setWordWrap(True)
    tests_layout.addWidget(window.workspace_test_summary)
    test_actions = QHBoxLayout()
    for label, action in (("Run tests", window.run_workspace_tests),
                          ("Run lint", window.run_workspace_lint),
                          ("Release check", window.run_workspace_release_check)):
        button = QPushButton(label)
        button.clicked.connect(action)
        test_actions.addWidget(button)
    test_actions.addStretch()
    tests_layout.addLayout(test_actions)
    window.workspace_test_output = QTextEdit()
    window.workspace_test_output.setReadOnly(True)
    window.workspace_test_output.setObjectName("MessageText")
    tests_layout.addWidget(window.workspace_test_output, 1)
    window.workspace_tabs.addTab(tests_tab, "Tests & release")

    health_tab = QWidget(); health_layout = QVBoxLayout(health_tab)
    health_actions = QHBoxLayout()
    run_health = QPushButton("Run health check")
    run_health.setObjectName("PrimaryButton")
    run_health.clicked.connect(window.run_workspace_health)
    fix = QPushButton("Fix until green")
    fix.clicked.connect(window.fix_until_green)
    health_actions.addWidget(run_health)
    health_actions.addWidget(fix)
    health_actions.addStretch()
    health_layout.addLayout(health_actions)
    window.workspace_health_output = QTextBrowser()
    window.workspace_health_output.setObjectName("MessageText")
    health_layout.addWidget(window.workspace_health_output, 1)
    window.workspace_tabs.addTab(health_tab, "Project health")

    brain_tab = QWidget(); brain_layout = QVBoxLayout(brain_tab)
    brain = QPushButton("Refresh project brain")
    brain.clicked.connect(window.refresh_project_brain)
    brain_layout.addWidget(brain)
    window.workspace_brain_output = QTextBrowser()
    window.workspace_brain_output.setObjectName("MessageText")
    brain_layout.addWidget(window.workspace_brain_output, 1)
    window.workspace_tabs.addTab(brain_tab, "Project brain")

    desktop_tab = QWidget(); desktop_layout = QVBoxLayout(desktop_tab)
    desktop_search = QHBoxLayout()
    window.workspace_desktop_query = QLineEdit()
    window.workspace_desktop_query.setPlaceholderText("Find installed app")
    find = QPushButton("Find installed apps")
    find.clicked.connect(window.find_desktop_apps)
    windows_btn = QPushButton("Refresh open windows")
    windows_btn.clicked.connect(window.refresh_desktop_windows)
    desktop_search.addWidget(window.workspace_desktop_query, 1)
    desktop_search.addWidget(find)
    desktop_search.addWidget(windows_btn)
    desktop_layout.addLayout(desktop_search)
    window.workspace_desktop_apps = QListWidget()
    desktop_layout.addWidget(window.workspace_desktop_apps, 1)
    launch = QPushButton("Launch selected app")
    launch.setObjectName("PrimaryButton")
    launch.clicked.connect(window.launch_selected_desktop_app)
    desktop_layout.addWidget(launch)
    window.workspace_desktop_windows = QListWidget()
    desktop_layout.addWidget(window.workspace_desktop_windows, 1)
    window_actions = QHBoxLayout()
    for label, handler in (("Focus selected window",
                            window.focus_selected_desktop_window),
                           ("Capture selected window",
                            window.capture_selected_desktop_window),
                           ("Use selected window in chat",
                            window.use_selected_desktop_window)):
        button = QPushButton(label)
        button.clicked.connect(handler)
        window_actions.addWidget(button)
    window_actions.addStretch()
    desktop_layout.addLayout(window_actions)
    window.workspace_desktop_status = QTextBrowser()
    window.workspace_desktop_status.setObjectName("MessageText")
    window.workspace_desktop_status.setPlainText("No desktop activity yet.")
    desktop_layout.addWidget(window.workspace_desktop_status, 1)
    window.workspace_tabs.addTab(desktop_tab, "Desktop operator")

    research_tab = QWidget(); research_layout = QVBoxLayout(research_tab)
    search_row = QHBoxLayout()
    window.workspace_research_query = QLineEdit()
    window.workspace_research_query.setPlaceholderText("Search documentation or the web")
    window.workspace_research_scope = QComboBox()
    window.workspace_research_scope.addItems(
        ["General web", "Official documentation", "GitHub examples"])
    search = QPushButton("Research")
    search.clicked.connect(window.run_workspace_research)
    search_row.addWidget(window.workspace_research_query, 1)
    search_row.addWidget(window.workspace_research_scope)
    search_row.addWidget(search)
    research_layout.addLayout(search_row)
    window.workspace_research_output = QTextBrowser()
    window.workspace_research_output.setObjectName("MessageText")
    research_layout.addWidget(window.workspace_research_output, 1)
    window.workspace_tabs.addTab(research_tab, "Research")

    media_tab = QWidget(); media_layout = QVBoxLayout(media_tab)
    window.workspace_image_prompt = QTextEdit()
    window.workspace_image_prompt.setPlaceholderText("Describe the image to generate")
    window.workspace_image_prompt.setMaximumHeight(130)
    media_layout.addWidget(window.workspace_image_prompt)
    image_row = QHBoxLayout()
    window.workspace_image_preset = QComboBox()
    window.workspace_image_preset.addItems(
        ["icon", "hero", "social", "sprite", "texture"])
    generate = QPushButton("Generate image")
    generate.setObjectName("PrimaryButton")
    generate.clicked.connect(window.run_workspace_image_generation)
    image_row.addWidget(QLabel("Preset"))
    image_row.addWidget(window.workspace_image_preset)
    image_row.addWidget(generate)
    image_row.addStretch()
    media_layout.addLayout(image_row)
    window.workspace_image_status = QTextBrowser()
    window.workspace_image_status.setObjectName("MessageText")
    media_layout.addWidget(window.workspace_image_status, 1)
    window.workspace_tabs.addTab(media_tab, "Media")

    preview_tab = QWidget(); preview_layout = QVBoxLayout(preview_tab)
    window.workspace_preview_url = QLineEdit()
    window.workspace_preview_url.setPlaceholderText("http://localhost:3000")
    open_btn = QPushButton("Open preview in browser")
    open_btn.clicked.connect(window.open_workspace_preview)
    preview_layout.addWidget(window.workspace_preview_url)
    preview_layout.addWidget(open_btn)
    preview_layout.addStretch()
    window.workspace_tabs.addTab(preview_tab, "Preview")

    playbook_tab = QWidget(); playbook_layout = QVBoxLayout(playbook_tab)
    window.playbook_list = QListWidget()
    window.playbook_list.itemSelectionChanged.connect(window.preview_playbook)
    playbook_layout.addWidget(window.playbook_list, 1)
    window.playbook_preview = QTextEdit()
    window.playbook_preview.setPlaceholderText("Select a playbook, then add task details.")
    window.playbook_preview.setMaximumHeight(160)
    playbook_layout.addWidget(window.playbook_preview)
    playbook_actions = QHBoxLayout()
    use = QPushButton("Use in chat")
    use.setObjectName("PrimaryButton")
    use.clicked.connect(window.use_playbook)
    save_pb = QPushButton("Save as playbook")
    save_pb.clicked.connect(window.save_playbook)
    playbook_actions.addWidget(use)
    playbook_actions.addWidget(save_pb)
    playbook_actions.addStretch()
    playbook_layout.addLayout(playbook_actions)
    window.workspace_tabs.addTab(playbook_tab, "Playbooks")

    mission_tab = QWidget(); mission_layout = QVBoxLayout(mission_tab)
    new_row = QHBoxLayout()
    window.mission_task_title = QLineEdit()
    window.mission_task_title.setPlaceholderText("Add a task")
    add = QPushButton("Add task")
    add.setObjectName("PrimaryButton")
    add.clicked.connect(window.add_mission_task)
    new_row.addWidget(window.mission_task_title, 1)
    new_row.addWidget(add)
    mission_layout.addLayout(new_row)
    window.mission_task_list = QListWidget()
    mission_layout.addWidget(window.mission_task_list, 1)
    mission_actions = QHBoxLayout()
    for label, status in (("Start", "active"), ("Complete", "completed"),
                          ("Pause", "pending"), ("Mark failed", "failed")):
        action = QPushButton(label)
        action.clicked.connect(
            lambda checked=False, state=status: window.set_mission_task_status(state))
        mission_actions.addWidget(action)
    mission_actions.addStretch()
    mission_layout.addLayout(mission_actions)
    window.workspace_tabs.addTab(mission_tab, "Mission board")

    audit_tab = QWidget(); audit_layout = QVBoxLayout(audit_tab)
    refresh_audit = QPushButton("Refresh audit timeline")
    refresh_audit.clicked.connect(window.refresh_audit_timeline)
    audit_layout.addWidget(refresh_audit)
    window.audit_timeline = QTextBrowser()
    window.audit_timeline.setObjectName("MessageText")
    audit_layout.addWidget(window.audit_timeline, 1)
    window.workspace_tabs.addTab(audit_tab, "Audit timeline")

    # N3: visible browser activity (URL/action/status + Stop).
    browser_tab = QWidget(); browser_layout = QVBoxLayout(browser_tab)
    browser_intro = QLabel(
        "Talven-controlled browser activity. A separate Talven profile is used "
        "by default; Talven never reads cookies, passwords or tokens. Page "
        "text is untrusted data and is never treated as instructions.")
    browser_intro.setObjectName("Muted")
    browser_intro.setWordWrap(True)
    browser_layout.addWidget(browser_intro)
    browser_status_row = QHBoxLayout()
    window.browser_activity_status = QLabel("Browser is not running.")
    window.browser_activity_status.setObjectName("Muted")
    window.browser_activity_status.setWordWrap(True)
    refresh_browser = QPushButton("Refresh")
    refresh_browser.clicked.connect(window.refresh_browser_activity)
    window.browser_stop_button = QPushButton("Stop")
    window.browser_stop_button.setToolTip(
        "Stop the current browser action and close Talven's own browser")
    window.browser_stop_button.clicked.connect(window.stop_browser_activity)
    browser_status_row.addWidget(window.browser_activity_status, 1)
    browser_status_row.addWidget(refresh_browser)
    browser_status_row.addWidget(window.browser_stop_button)
    browser_layout.addLayout(browser_status_row)
    window.browser_activity_list = QListWidget()
    window.browser_activity_list.setObjectName("ActivityList")
    window.browser_activity_list.setToolTip(
        "Browser actions with URL, status and timestamp (newest first)")
    browser_layout.addWidget(window.browser_activity_list, 1)
    window.workspace_tabs.addTab(browser_tab, "Browser")

    # N3: PowerShell command timeline with Stop, Copy and Open output.
    shell_tab = QWidget(); shell_layout = QVBoxLayout(shell_tab)
    shell_intro = QLabel(
        "Managed PowerShell runs in the selected workspace with streamed, "
        "redacted output, a retained-output cap and a full log. Destructive, "
        "security, network and system-install commands require confirmation; "
        "administrator actions are never elevated silently.")
    shell_intro.setObjectName("Muted")
    shell_intro.setWordWrap(True)
    shell_layout.addWidget(shell_intro)
    ps_input_row = QHBoxLayout()
    window.ps_command_input = QLineEdit()
    window.ps_command_input.setPlaceholderText(
        "Enter a PowerShell command (for example: git status)")
    window.ps_command_input.returnPressed.connect(window.run_managed_powershell)
    window.ps_run_button = QPushButton("Run")
    window.ps_run_button.setObjectName("PrimaryButton")
    window.ps_run_button.clicked.connect(window.run_managed_powershell)
    window.ps_background_button = QPushButton("Run in background")
    window.ps_background_button.clicked.connect(window.run_managed_powershell_background)
    ps_input_row.addWidget(window.ps_command_input, 1)
    ps_input_row.addWidget(window.ps_run_button)
    ps_input_row.addWidget(window.ps_background_button)
    shell_layout.addLayout(ps_input_row)
    window.ps_command_timeline = QListWidget()
    window.ps_command_timeline.setObjectName("ActivityList")
    window.ps_command_timeline.currentItemChanged.connect(
        window.show_selected_powershell_output)
    shell_layout.addWidget(window.ps_command_timeline, 1)
    window.ps_command_output = QTextEdit()
    window.ps_command_output.setReadOnly(True)
    window.ps_command_output.setObjectName("TerminalOutput")
    window.ps_command_output.setPlaceholderText(
        "Select a command in the timeline to view its output.")
    shell_layout.addWidget(window.ps_command_output, 1)
    ps_actions = QHBoxLayout()
    window.ps_stop_button = QPushButton("Stop")
    window.ps_stop_button.setToolTip("Stop the selected Talven-owned command")
    window.ps_stop_button.clicked.connect(window.stop_selected_powershell_job)
    window.ps_copy_button = QPushButton("Copy output")
    window.ps_copy_button.clicked.connect(window.copy_selected_powershell_output)
    window.ps_open_button = QPushButton("Open output")
    window.ps_open_button.setToolTip("Open the complete log for the selected command")
    window.ps_open_button.clicked.connect(window.open_selected_powershell_log)
    ps_actions.addWidget(window.ps_stop_button)
    ps_actions.addWidget(window.ps_copy_button)
    ps_actions.addWidget(window.ps_open_button)
    ps_actions.addStretch()
    shell_layout.addLayout(ps_actions)
    window.workspace_tabs.addTab(shell_tab, "PowerShell")

    window.workspace_tabs.setCurrentIndex(0)
    body.addWidget(window.workspace_tabs, 1)
    outer.addLayout(body, 1)
    return page


# ---------------------------------------------------------------
# Agents
# ---------------------------------------------------------------

def build_agents(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Agents",
        "Internal systems plus the hardware-aware model team that delegates isolated work.",
        actions=[("Reflect now", window.run_reflection, False),
                 ("Refresh", window.refresh_agents, False)])
    from .model_team import ModelTeamPanel
    window.agent_team_panel = ModelTeamPanel(window)
    outer.addWidget(window.agent_team_panel)
    scroll = _scroll()
    window.agents_container = QWidget()
    window.agents_layout = QVBoxLayout(window.agents_container)
    window.agents_layout.setContentsMargins(0, 0, 0, 0)
    window.agents_layout.setSpacing(8)
    scroll.setWidget(window.agents_container)
    outer.addWidget(scroll, 1)
    return page


# ---------------------------------------------------------------
# Models
# ---------------------------------------------------------------

def build_models(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Models",
        "Talven model roles, profiles, library, and Download & Use.",
        actions=[("Refresh", window.refresh_models, False)])
    scroll = _scroll()
    window.models_container = QWidget()
    window.models_layout = QVBoxLayout(window.models_container)
    window.models_layout.setContentsMargins(0, 0, 0, 0)
    window.models_layout.setSpacing(8)
    scroll.setWidget(window.models_container)
    outer.addWidget(scroll, 1)
    return page


# ---------------------------------------------------------------
# Health
# ---------------------------------------------------------------

def build_health(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "System Health",
        "Score, tests, crashes, performance, storage, and recommendations.",
        actions=[("Re-run audit", window._rerun_health, True)])
    scroll = _scroll()
    window.health_container = QWidget()
    window.health_layout = QVBoxLayout(window.health_container)
    window.health_layout.setContentsMargins(0, 0, 0, 0)
    window.health_layout.setSpacing(8)
    scroll.setWidget(window.health_container)
    outer.addWidget(scroll, 1)
    return page


# ---------------------------------------------------------------
# Activity
# ---------------------------------------------------------------

def build_activity(window) -> QWidget:
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(28, 22, 28, 22)
    outer.setSpacing(12)
    _page_header(
        outer, window, "Activity",
        "Everything Talven does - filterable, searchable, exportable.",
        actions=[("Export log", window.export_activity_log, False)])
    search_row = QHBoxLayout()
    window.activity_search = QLineEdit()
    window.activity_search.setPlaceholderText("Search activity")
    window.activity_search.textChanged.connect(window._on_activity_filter)
    search_row.addWidget(window.activity_search, 1)
    window.activity_count = QLabel("")
    window.activity_count.setObjectName("Muted")
    search_row.addWidget(window.activity_count)
    outer.addLayout(search_row)
    body = QHBoxLayout()
    body.setSpacing(12)
    window.activity_categories = QListWidget()
    window.activity_categories.setObjectName("RecentList")
    window.activity_categories.setFixedWidth(150)
    for category in window.ACTIVITY_CATEGORIES:
        window.activity_categories.addItem(category)
    window.activity_categories.setCurrentRow(0)
    window.activity_categories.itemClicked.connect(window._on_activity_filter)
    body.addWidget(window.activity_categories)
    window.activity_list = QListWidget()
    window.activity_list.setObjectName("ActivityList")
    body.addWidget(window.activity_list, 1)
    outer.addLayout(body, 1)
    return page
