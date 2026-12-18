"""Application shell: top bar, integrated collapsible sidebar, and the
hidden-by-default slide-in inspector drawer for the rebuilt Talven UI.

Section 19 structure:
* one integrated left sidebar (New chat, Chat/Work groups, searchable recent
  conversations, remembered collapsed state),
* a wide central workspace (the page stack),
* an overlay Details drawer that never steals layout width.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QScrollArea, QSizePolicy, QStackedWidget,
    QStatusBar, QTabWidget, QTextEdit, QToolButton, QVBoxLayout, QWidget,
)

from . import icons
from .motion import (
    LogoButton, animate_width, apply_icon, fade_in, slide_in, slide_out,
)
from .tokens import SPACE, build_stylesheet, font_size, theme_for

# Grouped navigation: (group heading, [(label, page index, icon name)]).
NAV_GROUPS = [
    ("WORK", [
        ("Home", 0, "home"),
        ("Chat", 1, "chat"),
        ("Tasks", 2, "tasks"),
        ("Projects", 3, "projects"),
        ("Artifacts", 6, "artifacts"),
    ]),
    ("AI", [
        ("Models", 8, "models"),
        ("Agents", 7, "agents"),
        ("Memory", 4, "memory"),
        ("Tools", 5, "tools"),
    ]),
    ("SYSTEM", [
        ("Activity", 10, "activity"),
        ("Health", 9, "health"),
    ]),
]

SIDEBAR_WIDE = 236
SIDEBAR_NARROW = 56


def build_top_bar(window) -> QFrame:
    """Identity + section/model/status + contextual global controls."""
    bar = QFrame()
    bar.setObjectName("TopBar")
    bar.setFixedHeight(52)
    layout = QHBoxLayout(bar)
    layout.setContentsMargins(12, 8, 14, 8)
    layout.setSpacing(10)

    logo = LogoButton()
    logo.clicked.append(lambda: window.navigate(0))
    layout.addWidget(logo)
    window.logo_button = logo

    brand = QLabel("Talven")
    brand.setObjectName("Brand")
    layout.addWidget(brand)

    window.header_project = QToolButton()
    window.header_project.setText(window.project_path.name)
    window.header_project.setObjectName("HeaderProject")
    window.header_project.setToolTip("Change active project")
    window.header_project.clicked.connect(window.choose_project)
    layout.addWidget(window.header_project)

    layout.addStretch()

    window.chat_model_label = QLabel("")
    window.chat_model_label.setObjectName("Muted")
    layout.addWidget(window.chat_model_label)

    window.ai_status = QLabel("Connecting")
    window.ai_status.setObjectName("AIStatus")
    window.ai_status.setToolTip("Local AI engine status")
    layout.addWidget(window.ai_status)

    window.sidebar_toggle = QToolButton()
    window.sidebar_toggle.setObjectName("HeaderButton")
    window.sidebar_toggle.setCheckable(True)
    window.sidebar_toggle.setToolTip("Toggle sidebar (Ctrl+[)")
    window.sidebar_toggle.setAccessibleName("Toggle sidebar")
    window.sidebar_toggle.clicked.connect(window.toggle_sidebar)
    apply_icon(window.sidebar_toggle, "sidebar", color="#a7b1c8")
    layout.addWidget(window.sidebar_toggle)

    window.inspector_toggle = QToolButton()
    window.inspector_toggle.setObjectName("HeaderButton")
    window.inspector_toggle.setToolTip("Details / inspector (Ctrl+])")
    window.inspector_toggle.setAccessibleName("Toggle inspector")
    window.inspector_toggle.clicked.connect(window.toggle_inspector)
    apply_icon(window.inspector_toggle, "inspector", color="#a7b1c8")
    layout.addWidget(window.inspector_toggle)

    palette_btn = QToolButton()
    palette_btn.setObjectName("HeaderButton")
    palette_btn.setToolTip("Command palette (Ctrl+K)")
    palette_btn.setAccessibleName("Command palette")
    palette_btn.clicked.connect(window.command_palette)
    apply_icon(palette_btn, "command", color="#a7b1c8")
    layout.addWidget(palette_btn)

    window.diagnostics_btn = QToolButton()
    window.diagnostics_btn.setObjectName("HeaderButton")
    window.diagnostics_btn.setToolTip(
        "Developer & Diagnostics (enable Developer Mode in Settings)")
    window.diagnostics_btn.setAccessibleName("Developer and diagnostics")
    window.diagnostics_btn.clicked.connect(lambda: window.open_diagnostics())
    apply_icon(window.diagnostics_btn, "activity", color="#a7b1c8")
    window.diagnostics_btn.setVisible(
        bool(getattr(window, "settings", {}).get("developer_mode", False))
        or bool(getattr(window, "settings", {}).get("debug", False)))
    layout.addWidget(window.diagnostics_btn)

    settings_btn = QToolButton()
    settings_btn.setObjectName("HeaderButton")
    settings_btn.setToolTip("Settings (Ctrl+,)")
    settings_btn.setAccessibleName("Settings")
    settings_btn.clicked.connect(window.open_settings)
    apply_icon(settings_btn, "settings", color="#a7b1c8")
    layout.addWidget(settings_btn)
    return bar


def build_sidebar(window) -> QFrame:
    """Single integrated sidebar: New chat, grouped nav, recent chats."""
    frame = QFrame()
    frame.setObjectName("Sidebar")
    frame.setFixedWidth(SIDEBAR_WIDE)

    layout = QVBoxLayout(frame)
    layout.setContentsMargins(10, 12, 10, 12)
    layout.setSpacing(6)

    new_btn = QPushButton("  New chat")
    new_btn.setObjectName("NewChatButton")
    new_btn.setIcon(icons.semantic_icon("plus", color="#ffffff", size=16))
    new_btn.setToolTip("Start a new conversation (Ctrl+N)")
    new_btn.setAccessibleName("New chat")
    new_btn.clicked.connect(window.new_chat)
    layout.addWidget(new_btn)
    window.sidebar_new_chat = new_btn

    window.chat_search = QLineEdit()
    window.chat_search.setPlaceholderText("Search chats...")
    window.chat_search.setToolTip("Filter recent conversations")
    window.chat_search.setClearButtonEnabled(True)
    window.chat_search.textChanged.connect(window.refresh_chat_list)
    layout.addWidget(window.chat_search)

    window.chat_list = QListWidget()
    window.chat_list.setObjectName("ConversationList")
    window.chat_list.itemClicked.connect(window.select_conversation)
    layout.addWidget(window.chat_list, 1)

    window.nav_buttons = []
    for heading, items in NAV_GROUPS:
        section = QLabel(heading)
        section.setObjectName("NavSection")
        layout.addWidget(section)
        window._nav_sections.append(section)
        for label, index, icon_name in items:
            button = QPushButton(" " + label)
            button.setObjectName("NavButton")
            button.setProperty("page_index", index)
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setIcon(icons.semantic_icon(icon_name, color="#a7b1c8", size=16))
            button.setStyleSheet("QPushButton { text-align: left; }")
            button.clicked.connect(lambda checked=False, i=index: window.navigate(i))
            layout.addWidget(button)
            window.nav_buttons.append(button)

    settings_nav = QPushButton("  Settings")
    settings_nav.setObjectName("NavButton")
    settings_nav.setIcon(icons.semantic_icon("settings", color="#a7b1c8", size=16))
    settings_nav.setToolTip("Settings")
    settings_nav.clicked.connect(window.open_settings)
    layout.addWidget(settings_nav)

    layout.addStretch()

    window.sidebar_ai = QFrame()
    window.sidebar_ai.setObjectName("SidebarCard")
    card_layout = QVBoxLayout(window.sidebar_ai)
    card_layout.setContentsMargins(12, 10, 12, 10)
    card_layout.setSpacing(4)
    label = QLabel("LOCAL AI")
    label.setObjectName("SmallLabel")
    card_layout.addWidget(label)
    window.sidebar_model_status = QLabel("Checking connection...")
    window.sidebar_model_status.setObjectName("Muted")
    window.sidebar_model_status.setWordWrap(True)
    card_layout.addWidget(window.sidebar_model_status)
    layout.addWidget(window.sidebar_ai)
    return frame


def collapse_sidebar(window, collapsed: bool) -> None:
    """Collapse to icon rail or restore, remembering the state."""
    sidebar = getattr(window, "sidebar", None)
    if sidebar is None:
        return
    start = sidebar.width()
    end = SIDEBAR_NARROW if collapsed else SIDEBAR_WIDE
    if end != start:
        animate_width(sidebar, start, end)
    for button in window.nav_buttons:
        text = button.property("page_label")
        if not text:
            text = button.text().strip()
            button.setProperty("page_label", text)
        button.setText("" if collapsed else " " + text)
    for section in getattr(window, "_nav_sections", []):
        section.setVisible(not collapsed)
    for widget_name in ("chat_search", "sidebar_ai", "sidebar_new_chat"):
        widget = getattr(window, widget_name, None)
        if widget is None:
            continue
        widget.setVisible(not collapsed)
    window._sidebar_collapsed = bool(collapsed)
    try:
        window.settings["sidebar_collapsed"] = bool(collapsed)
        from src.gui.main import write_json, SETTINGS_FILE
        write_json(SETTINGS_FILE, window.settings)
    except Exception:
        pass
    toggle = getattr(window, "sidebar_toggle", None)
    if toggle is not None:
        toggle.setChecked(bool(collapsed))
        toggle.setToolTip("Expand sidebar" if collapsed else "Collapse sidebar")


def build_inspector(window) -> QFrame:
    """Slide-in overlay drawer; hidden by default, never squeezes chat."""
    frame = QFrame()
    frame.setObjectName("Inspector")
    frame.setFixedWidth(300)
    frame.hide()

    outer = QVBoxLayout(frame)
    outer.setContentsMargins(0, 0, 0, 0)
    header = QFrame()
    header.setObjectName("DrawerHeader")
    header_layout = QHBoxLayout(header)
    header_layout.setContentsMargins(14, 10, 8, 10)
    title = QLabel("Details")
    title.setObjectName("PanelTitle")
    header_layout.addWidget(title)
    header_layout.addStretch()
    close_btn = QToolButton()
    close_btn.setObjectName("CollapseButton")
    close_btn.setToolTip("Close details")
    close_btn.setAccessibleName("Close details")
    close_btn.clicked.connect(window.toggle_inspector)
    apply_icon(close_btn, "x", color="#a7b1c8", size=14)
    header_layout.addWidget(close_btn)
    outer.addWidget(header)

    scroll = QScrollArea()
    scroll.setObjectName("ChatScroll")
    scroll.setWidgetResizable(True)
    content = QWidget()
    scroll.setWidget(content)
    outer.addWidget(scroll)
    layout = QVBoxLayout(content)
    layout.setContentsMargins(16, 14, 16, 16)
    layout.setSpacing(10)

    project_card = QFrame()
    project_card.setObjectName("InfoCard")
    project_layout = QVBoxLayout(project_card)
    window.inspector_project = QLabel(window.project_path.name)
    window.inspector_project.setObjectName("CardTitle")
    window.inspector_project.setWordWrap(True)
    project_layout.addWidget(window.inspector_project)
    window.inspector_path = QLabel(str(window.project_path))
    window.inspector_path.setObjectName("Muted")
    window.inspector_path.setWordWrap(True)
    project_layout.addWidget(window.inspector_path)
    change = QPushButton("Change project")
    change.clicked.connect(window.choose_project)
    project_layout.addWidget(change)
    layout.addWidget(project_card)

    ai_card = QFrame()
    ai_card.setObjectName("InfoCard")
    ai_layout = QVBoxLayout(ai_card)
    label = QLabel("AI ENGINE")
    label.setObjectName("SmallLabel")
    ai_layout.addWidget(label)
    window.inspector_ai = QLabel("Connecting...")
    window.inspector_ai.setObjectName("CardTitle")
    ai_layout.addWidget(window.inspector_ai)
    window.inspector_endpoint = QLabel(_api_base())
    window.inspector_endpoint.setObjectName("Muted")
    window.inspector_endpoint.setWordWrap(True)
    ai_layout.addWidget(window.inspector_endpoint)
    layout.addWidget(ai_card)

    tabs = QTabWidget()
    state_tab = QWidget(); state_layout = QVBoxLayout(state_tab)
    window.inspector_state = QTextEdit(); window.inspector_state.setReadOnly(True)
    window.inspector_state.setObjectName("TerminalOutput")
    state_layout.addWidget(window.inspector_state)
    tabs.addTab(state_tab, "State")
    timeline_tab = QWidget(); timeline_layout = QVBoxLayout(timeline_tab)
    window.inspector_timeline = QTextEdit(); window.inspector_timeline.setReadOnly(True)
    window.inspector_timeline.setObjectName("TerminalOutput")
    timeline_layout.addWidget(window.inspector_timeline)
    tabs.addTab(timeline_tab, "Timeline")
    evidence_tab = QWidget(); evidence_layout = QVBoxLayout(evidence_tab)
    window.inspector_evidence = QTextEdit(); window.inspector_evidence.setReadOnly(True)
    window.inspector_evidence.setObjectName("TerminalOutput")
    evidence_layout.addWidget(window.inspector_evidence)
    tabs.addTab(evidence_tab, "Evidence")
    tabs.setMinimumHeight(220)
    layout.addWidget(tabs)

    activity_card = QFrame()
    activity_card.setObjectName("InfoCard")
    activity_layout = QVBoxLayout(activity_card)
    label = QLabel("CURRENT ACTIVITY")
    label.setObjectName("SmallLabel")
    activity_layout.addWidget(label)
    window.activity_now = QLabel("Idle")
    window.activity_now.setObjectName("CardTitle")
    activity_layout.addWidget(window.activity_now)
    layout.addWidget(activity_card)

    run_card = QFrame()
    run_card.setObjectName("InfoCard")
    run_layout = QVBoxLayout(run_card)
    label = QLabel("LIVE RUN")
    label.setObjectName("SmallLabel")
    run_layout.addWidget(label)
    window.inspector_run = QLabel("Idle - no run in this chat")
    window.inspector_run.setObjectName("CardTitle")
    window.inspector_run.setWordWrap(True)
    run_layout.addWidget(window.inspector_run)
    window.inspector_run_detail = QLabel("")
    window.inspector_run_detail.setObjectName("Muted")
    window.inspector_run_detail.setWordWrap(True)
    run_layout.addWidget(window.inspector_run_detail)
    layout.addWidget(run_card)

    runs_card = QFrame()
    runs_card.setObjectName("InfoCard")
    runs_layout = QVBoxLayout(runs_card)
    label = QLabel("ALL RUNS")
    label.setObjectName("SmallLabel")
    runs_layout.addWidget(label)
    window.inspector_runs = QLabel("None running")
    window.inspector_runs.setObjectName("Muted")
    window.inspector_runs.setWordWrap(True)
    runs_layout.addWidget(window.inspector_runs)
    layout.addWidget(runs_card)

    telemetry_card = QFrame()
    telemetry_card.setObjectName("InfoCard")
    telemetry_layout = QVBoxLayout(telemetry_card)
    label = QLabel("LIVE PERFORMANCE")
    label.setObjectName("SmallLabel")
    telemetry_layout.addWidget(label)
    window.inspector_runtime = QLabel("Measuring...")
    window.inspector_runtime.setObjectName("CardTitle")
    window.inspector_runtime.setWordWrap(True)
    telemetry_layout.addWidget(window.inspector_runtime)
    window.inspector_runtime_detail = QLabel("Updates every 5 seconds")
    window.inspector_runtime_detail.setObjectName("Muted")
    window.inspector_runtime_detail.setWordWrap(True)
    telemetry_layout.addWidget(window.inspector_runtime_detail)
    layout.addWidget(telemetry_card)
    layout.addStretch()
    return frame


def show_inspector(window) -> None:
    inspector = getattr(window, "inspector", None)
    if inspector is None or inspector.isVisible():
        return
    parent = window
    height = max(200, parent.height() - 60)
    inspector.setFixedHeight(height)
    inspector.move(parent.width() - inspector.width() - 12, 56)
    inspector.show()
    inspector.raise_()
    slide_in(inspector, direction="right")
    toggle = getattr(window, "inspector_toggle", None)
    if toggle is not None:
        toggle.setToolTip("Hide details")


def hide_inspector(window) -> None:
    inspector = getattr(window, "inspector", None)
    if inspector is None or not inspector.isVisible():
        return
    slide_out(inspector, direction="right",
              on_done=lambda: inspector.hide())
    toggle = getattr(window, "inspector_toggle", None)
    if toggle is not None:
        toggle.setToolTip("Show details")


def _api_base() -> str:
    try:
        from src.gui.main import API_BASE
        return str(API_BASE)
    except Exception:
        return "http://127.0.0.1:8081"
