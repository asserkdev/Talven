"""Talven design tokens and the single source of truth for UI styling.

The palette is deliberately Talven's own: a deep ink canvas, cool slate
surfaces and a vivid aurora accent.  Every widget in the new UI pulls colors,
radii, spacing and motion timings from here so pages stay coherent.
"""
from __future__ import annotations

from typing import Any, Dict

# Spacing scale (4px base grid)
SPACE = {
    "xxs": 2, "xs": 4, "sm": 8, "md": 12, "lg": 16,
    "xl": 24, "2xl": 32, "3xl": 48,
}

RADIUS = {"sm": 6, "md": 10, "lg": 14, "xl": 20, "pill": 999}

# Motion durations in milliseconds (shared motion system)
MOTION = {
    "instant": 0,
    "micro": 90,
    "fast": 150,
    "medium": 220,
    "slow": 320,
    "page": 280,
    "spin": 900,
    "toast": 260,
}

# Easing curves expressed as (t, v) control points for QEasingCurve.
EASING = {
    "standard": (0.2, 0.0, 0.0, 1.0),
    "entrance": (0.0, 0.0, 0.2, 1.0),
    "exit": (0.4, 0.0, 1.0, 1.0),
    "spring": (0.34, 1.56, 0.64, 1.0),
}

ACCENTS = {
    "Electric Blue": ("#5b8cff", "#8fb0ff", "#243a6b"),
    "Violet": ("#a678ff", "#c4a4ff", "#3b2a66"),
    "Cyan": ("#33d6e8", "#7ee7f2", "#174d57"),
    "Emerald": ("#35d08b", "#7be5b3", "#174d38"),
    "Amber": ("#f0b24a", "#f7d08a", "#573f17"),
}

THEMES: Dict[str, Dict[str, str]] = {
    "Obsidian": {
        "bg": "#0b0d13",
        "bg_alt": "#0e1119",
        "surface": "#121620",
        "surface2": "#171c29",
        "raised": "#1d2433",
        "hover": "#222b3d",
        "border": "#242c3d",
        "border_strong": "#333f57",
        "text": "#eef2fb",
        "sub": "#a7b1c8",
        "muted": "#7c879f",
        "input": "#0f131c",
    },
    "Graphite": {
        "bg": "#121315",
        "bg_alt": "#15171a",
        "surface": "#191b1f",
        "surface2": "#1f2228",
        "raised": "#272b33",
        "hover": "#2e333d",
        "border": "#30353f",
        "border_strong": "#454c5a",
        "text": "#f1f2f4",
        "sub": "#b3b8c2",
        "muted": "#858c99",
        "input": "#17191d",
    },
    "Midnight": {
        "bg": "#070b1a",
        "bg_alt": "#0a1024",
        "surface": "#0e1630",
        "surface2": "#131d3d",
        "raised": "#1a2750",
        "hover": "#213163",
        "border": "#22305a",
        "border_strong": "#334784",
        "text": "#edf2ff",
        "sub": "#a9b7dd",
        "muted": "#7f8db5",
        "input": "#0b1228",
    },
    "Light": {
        "bg": "#f4f6fb",
        "bg_alt": "#eef1f7",
        "surface": "#ffffff",
        "surface2": "#f7f9fd",
        "raised": "#eef2fa",
        "hover": "#e6ecf7",
        "border": "#dde3ef",
        "border_strong": "#c2ccdf",
        "text": "#161b26",
        "sub": "#4d5870",
        "muted": "#7b859a",
        "input": "#ffffff",
    },
}


def theme_for(settings: Dict[str, Any]) -> Dict[str, str]:
    name = str(settings.get("theme", "Obsidian") or "Obsidian")
    base = dict(THEMES.get(name, THEMES["Obsidian"]))
    accent_name = str(settings.get("accent", "Electric Blue") or "Electric Blue")
    accent, accent_light, accent_dim = ACCENTS.get(accent_name, ACCENTS["Electric Blue"])
    base.update({
        "theme_name": name,
        "accent": accent,
        "accent_light": accent_light,
        "accent_dim": accent_dim,
        "accent_soft": _with_alpha(accent, "1f"),
        "accent_glow": _with_alpha(accent, "44"),
        "success": "#35d08b",
        "success_soft": "#35d08b1f",
        "warning": "#f0b24a",
        "warning_soft": "#f0b24a1f",
        "danger": "#ff6470",
        "danger_soft": "#ff64701f",
        "shadow": "#00000066" if name != "Light" else "#1b243322",
    })
    return base


def _with_alpha(hex_color: str, alpha: str) -> str:
    value = str(hex_color or "").strip()
    if value.startswith("#") and len(value) == 7:
        return value + alpha
    return value


def font_stack(settings: Dict[str, Any]) -> str:
    size = int(settings.get("font_size", 14) or 14)
    return f'"Segoe UI Variable Text", "Segoe UI", "Inter", sans-serif'


def font_size(settings: Dict[str, Any]) -> int:
    try:
        return max(10, min(22, int(settings.get("font_size", 14) or 14)))
    except Exception:
        return 14


def build_stylesheet(settings: Dict[str, Any]) -> str:
    """Return the complete QSS for the new Talven interface."""
    t = theme_for(settings)
    fs = font_size(settings)
    density = str(settings.get("density", "Comfortable") or "Comfortable")
    pad = {"Compact": 6, "Spacious": 12}.get(density, 9)
    bg, surface, surface2, raised = t["bg"], t["surface"], t["surface2"], t["raised"]
    bg_alt = t["bg_alt"]
    border, strong = t["border"], t["border_strong"]
    text, sub, muted, accent = t["text"], t["sub"], t["muted"], t["accent"]
    return f"""
* {{
    font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", sans-serif;
    font-size: {fs}px;
    color: {text};
    outline: 0;
}}
QMainWindow, QWidget#Root, QDialog {{
    background: {bg};
}}
QToolTip {{
    background: {raised};
    color: {text};
    border: 1px solid {strong};
    border-radius: 6px;
    padding: 5px 8px;
}}

/* ── Shell ─────────────────────────────────────────────── */
QFrame#TopBar {{
    background: {bg_alt};
    border-bottom: 1px solid {border};
}}
QFrame#Sidebar {{
    background: {bg_alt};
    border-right: 1px solid {border};
}}
QLabel#Brand {{
    font-size: {fs + 3}px;
    font-weight: 700;
    letter-spacing: -0.2px;
    color: {text};
}}
QLabel#SectionTitle {{
    font-size: {fs + 1}px;
    font-weight: 650;
    color: {text};
}}
QLabel#NavSection {{
    font-size: {fs - 4}px;
    font-weight: 700;
    letter-spacing: 1.2px;
    color: {muted};
    padding: 12px 10px 4px 10px;
}}
QPushButton#NavButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
    padding: {pad}px 10px;
    text-align: left;
    color: {sub};
    font-weight: 550;
}}
QPushButton#NavButton:hover {{
    background: {raised};
    color: {text};
}}
QPushButton#NavButton:checked, QPushButton#NavButton[active="true"] {{
    background: {t['accent_soft']};
    border: 1px solid {t['accent_glow']};
    color: {text};
}}
QPushButton#NewChatButton {{
    background: {accent};
    color: #ffffff;
    border: 1px solid {accent};
    border-radius: 10px;
    padding: 10px 14px;
    font-weight: 650;
    text-align: left;
}}
QPushButton#NewChatButton:hover {{
    background: {t['accent_light']};
    border-color: {t['accent_light']};
}}
QPushButton#NewChatButton:pressed {{
    background: {accent};
}}
QFrame#SidebarCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QPushButton#HeaderButton, QToolButton#HeaderButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px 9px;
    color: {sub};
}}
QPushButton#HeaderButton:hover, QToolButton#HeaderButton:hover {{
    background: {raised};
    border-color: {border};
    color: {text};
}}
QToolButton#HeaderProject {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 5px 10px;
    color: {sub};
}}
QToolButton#HeaderProject:hover {{
    border-color: {accent};
    color: {text};
}}
QFrame#Segmented {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 10px;
}}
QPushButton#SegmentButton {{
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 5px 14px;
    color: {sub};
    font-weight: 600;
}}
QPushButton#SegmentButton:hover {{
    color: {text};
    background: {raised};
}}
QPushButton#SegmentButton:checked {{
    background: {t['accent_soft']};
    color: {t['accent_light']};
}}
QLabel#StatusChip {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    padding: 4px 10px;
    color: {sub};
    font-size: {fs - 1}px;
}}
QLabel#StatusChip[state="ready"] {{
    border-color: {t['success']}55;
    color: {t['success']};
}}
QLabel#StatusChip[state="error"] {{
    border-color: {t['danger']}66;
    color: {t['danger']};
}}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background: {t['input']};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 7px 10px;
    color: {text};
    selection-background-color: {accent};
    selection-color: #ffffff;
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
    border-color: {accent};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox QAbstractItemView {{
    background: {surface2};
    border: 1px solid {strong};
    selection-background-color: {t['accent_soft']};
    selection-color: {text};
    border-radius: 8px;
    padding: 4px;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {strong};
    border-radius: 4px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{
    background: {muted};
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    height: 0px;
    width: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {strong};
    border-radius: 4px;
    min-width: 32px;
}}
QListWidget {{
    background: transparent;
    border: none;
    outline: 0;
}}
QListWidget#ConversationList::item {{
    border-radius: 8px;
    padding: 8px 10px;
    margin: 1px 0;
    color: {sub};
}}
QListWidget#ConversationList::item:hover {{
    background: {raised};
    color: {text};
}}
QListWidget#ConversationList::item:selected {{
    background: {t['accent_soft']};
    color: {text};
}}
QListWidget::item {{
    border-radius: 8px;
    padding: 8px 10px;
    color: {sub};
}}
QListWidget::item:hover {{
    background: {raised};
    color: {text};
}}
QListWidget::item:selected {{
    background: {t['accent_soft']};
    color: {text};
}}

/* ── Common labels / cards ────────────────────────────── */
QLabel#Muted {{ color: {muted}; }}
QLabel#Subtle {{ color: {sub}; }}
QLabel#SmallLabel {{
    color: {muted};
    font-size: {fs - 3}px;
    font-weight: 700;
    letter-spacing: 1px;
}}
QLabel#PageTitle {{
    font-size: {fs + 12}px;
    font-weight: 700;
    letter-spacing: -0.6px;
    color: {text};
}}
QLabel#SectionHeading {{
    font-size: {fs + 4}px;
    font-weight: 650;
    letter-spacing: -0.2px;
}}
QLabel#PageSubtitle {{ color: {sub}; }}
QLabel#HeroTitle {{
    font-size: {fs + 18}px;
    font-weight: 700;
    letter-spacing: -0.8px;
    color: {text};
}}
QLabel#HeroSubtitle {{
    font-size: {fs + 1}px;
    color: {sub};
}}
QLabel#ConversationTitle {{
    font-size: {fs + 4}px;
    font-weight: 650;
    color: {text};
}}
QLabel#CardTitle {{
    font-size: {fs + 1}px;
    font-weight: 600;
    color: {text};
}}
QLabel#PanelTitle {{
    font-size: {fs + 2}px;
    font-weight: 650;
    color: {text};
}}
QLabel#StatValue {{
    font-size: {fs + 14}px;
    font-weight: 700;
    letter-spacing: -1px;
    color: {text};
}}
QLabel#ModelName {{
    font-size: {fs + 1}px;
    font-weight: 600;
    color: {text};
}}
QLabel#ToolName {{ font-weight: 600; color: {text}; }}
QLabel#ToolStatus, QLabel#AIStatus {{
    color: {accent};
    font-size: {fs - 2}px;
    font-weight: 600;
}}
QLabel#MessageName {{
    font-size: {fs - 2}px;
    font-weight: 700;
    letter-spacing: 0.6px;
    color: {muted};
}}
QFrame#InfoCard, QFrame#StatCard, QFrame#ToolCard, QFrame#PanelCard,
QFrame#SettingCard, QFrame#WelcomeCard, QFrame#ApiSettingsCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 14px;
}}
QFrame#InfoCard:hover, QFrame#StatCard:hover, QFrame#ToolCard:hover {{
    border-color: {strong};
}}
QFrame#Hero {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:1,
        stop:0 {surface2}, stop:0.6 {surface}, stop:1 {t['accent_dim']}44);
    border: 1px solid {border};
    border-radius: 18px;
}}
QFrame#Drawer {{
    background: {surface};
    border-left: 1px solid {border};
}}
QFrame#DrawerHeader {{
    background: {surface};
    border-bottom: 1px solid {border};
}}
QFrame#Composer {{
    background: {surface2};
    border: 1px solid {strong};
    border-radius: 18px;
}}
QFrame#Composer[busy="true"] {{
    border-color: {accent};
}}
QFrame#ChatComposerWrap {{
    background: qlineargradient(x1:0,y1:0,x2:0,y2:1,
        stop:0 transparent, stop:0.35 {bg}, stop:1 {bg});
}}
QFrame#AttachChip {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 11px;
}}
QToolButton#ChipX {{
    background: transparent;
    border: none;
    color: {muted};
    border-radius: 8px;
}}
QToolButton#ChipX:hover {{
    background: {t['danger_soft']};
    color: {t['danger']};
}}

/* ── Messages ─────────────────────────────────────────── */
QFrame#UserMessage {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 16px;
}}
QFrame#AssistantMessage {{
    background: transparent;
    border: none;
}}
QTextBrowser#MessageText {{
    background: transparent;
    border: none;
    color: {text};
    padding: 0;
    font-size: {fs}px;
}}
QPushButton#CardAction, QToolButton#CardAction {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    color: {muted};
    padding: 4px 8px;
    font-size: {fs - 2}px;
}}
QPushButton#CardAction:hover, QToolButton#CardAction:hover {{
    background: {raised};
    border-color: {border};
    color: {text};
}}
QPushButton#ArtifactAction {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 6px 12px;
    color: {text};
    font-weight: 550;
}}
QPushButton#ArtifactAction:hover {{
    border-color: {accent};
    background: {t['accent_soft']};
}}
QFrame#ArtifactCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#ArtifactCard:hover {{
    border-color: {strong};
}}
QFrame#TaskRunCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#Toast {{
    background: {surface2};
    border: 1px solid {strong};
    border-radius: 12px;
}}
QFrame#Toast[kind="error"] {{ border-color: {t['danger']}; }}
QFrame#Toast[kind="success"] {{ border-color: {t['success']}; }}
QFrame#Toast[kind="warning"] {{ border-color: {t['warning']}; }}

/* ── Buttons ──────────────────────────────────────────── */
QPushButton#PrimaryButton, QToolButton#PrimaryButton {{
    background: {accent};
    color: #ffffff;
    border: 1px solid {accent};
    border-radius: 10px;
    padding: 8px 16px;
    font-weight: 650;
}}
QPushButton#PrimaryButton:hover, QToolButton#PrimaryButton:hover {{
    background: {t['accent_light']};
    border-color: {t['accent_light']};
}}
QPushButton#PrimaryButton:disabled, QToolButton#PrimaryButton:disabled {{
    background: {raised};
    border-color: {border};
    color: {muted};
}}
QPushButton#SecondaryButton, QToolButton#SecondaryButton {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 9px;
    padding: 7px 13px;
    font-weight: 550;
}}
QPushButton#SecondaryButton:hover, QToolButton#SecondaryButton:hover {{
    border-color: {accent};
    background: {t['accent_soft']};
}}
QPushButton#GhostButton, QToolButton#GhostButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 7px 11px;
    color: {sub};
}}
QPushButton#GhostButton:hover, QToolButton#GhostButton:hover {{
    background: {raised};
    color: {text};
}}
QPushButton#DangerAction, QToolButton#DangerAction {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 6px 10px;
    color: {t['danger']};
}}
QPushButton#DangerAction:hover, QToolButton#DangerAction:hover {{
    background: {t['danger_soft']};
    border-color: {t['danger']}55;
}}
QPushButton#ChipButton {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 16px;
    padding: 8px 14px;
    color: {sub};
    text-align: left;
}}
QPushButton#ChipButton:hover {{
    border-color: {accent};
    color: {text};
    background: {t['accent_soft']};
}}
QPushButton#ModeButton {{
    background: transparent;
    color: {sub};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 5px 10px;
    font-size: {fs - 2}px;
    font-weight: 600;
}}
QPushButton#ModeButton:checked {{
    background: {t['warning_soft']};
    border-color: {t['warning']};
    color: {t['warning']};
}}
QPushButton#JumpButton {{
    background: {surface2};
    border: 1px solid {strong};
    border-radius: 14px;
    color: {sub};
    font-size: {fs - 2}px;
    font-weight: 600;
}}
QPushButton#JumpButton:hover {{ border-color: {accent}; color: {text}; }}
QPushButton#CollapseButton, QToolButton#CollapseButton {{
    background: transparent;
    border: none;
    border-radius: 8px;
    padding: 4px;
    color: {muted};
}}
QPushButton#CollapseButton:hover, QToolButton#CollapseButton:hover {{
    background: {raised};
    color: {text};
}}

/* ── Tabs / progress / misc ───────────────────────────── */
QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar::tab {{
    background: transparent;
    color: {sub};
    padding: 8px 14px;
    border: none;
    border-bottom: 2px solid transparent;
    font-weight: 550;
}}
QTabBar::tab:hover {{ color: {text}; }}
QTabBar::tab:selected {{
    color: {text};
    border-bottom: 2px solid {accent};
}}
QProgressBar {{
    border: none;
    background: {raised};
    border-radius: 4px;
    max-height: 7px;
    text-align: center;
}}
QProgressBar::chunk {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
        stop:0 {accent}, stop:1 {t['accent_light']});
    border-radius: 4px;
}}
QFrame#SettingsSidebar {{
    background: {bg_alt};
    border-right: 1px solid {border};
}}
QListWidget#SettingsCategories {{
    background: transparent;
    border: none;
    padding: 6px;
}}
QListWidget#SettingsCategories::item {{
    padding: 9px 12px;
    border-radius: 8px;
    color: {sub};
}}
QListWidget#SettingsCategories::item:hover {{ background: {raised}; color: {text}; }}
QListWidget#SettingsCategories::item:selected {{
    background: {t['accent_soft']};
    color: {text};
}}
QCheckBox {{ spacing: 8px; color: {text}; }}
QCheckBox::indicator {{
    width: 17px; height: 17px;
    border-radius: 5px;
    border: 1px solid {strong};
    background: {t['input']};
}}
QCheckBox::indicator:checked {{
    background: {accent};
    border-color: {accent};
}}
QFrame#PreviewPanel, QFrame#ExplorerPanel, QFrame#ConversationPanel {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 14px;
}}
QTextBrowser#CodePreview {{
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: {fs - 1}px;
    background: {t['input']};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 12px;
    color: {text};
}}
QTextEdit#TerminalOutput {{
    background: {t['input']};
    border: 1px solid {border};
    border-radius: 10px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: {fs - 1}px;
    padding: 10px;
}}
QLabel#EliteBanner {{
    color: {t['warning']};
    background: {t['warning_soft']};
    border: 1px solid {t['warning']}55;
    border-radius: 8px;
    padding: 5px 12px;
    font-weight: 700;
    letter-spacing: 2px;
}}
QSplitter::handle {{ background: {border}; }}
QStatusBar {{
    background: {bg_alt};
    color: {muted};
    border-top: 1px solid {border};
}}

/* ── Settings screen ───────────────────────────────────── */
QFrame#SettingsGroup {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 14px;
}}
QFrame#SettingsHeader, QFrame#SettingsFooter {{
    background: {bg_alt};
    border-bottom: 1px solid {border};
}}
QFrame#SettingsFooter {{
    border-bottom: none;
    border-top: 1px solid {border};
}}
QLabel#SettingsTitle {{
    font-size: {fs + 8}px;
    font-weight: 700;
    letter-spacing: -0.4px;
    color: {text};
}}
QLabel#SettingLabel {{
    color: {text};
    font-weight: 550;
}}
QLabel#SettingNote {{
    color: {muted};
    font-size: {fs - 1}px;
}}
QLabel#SaveState {{
    color: {muted};
    font-weight: 600;
}}
QLabel#SaveState[state="dirty"] {{ color: {t['warning']}; }}
QLabel#SaveState[state="saved"] {{ color: {t['success']}; }}
QLabel#SettingsEmpty {{
    color: {muted};
}}
QLineEdit#SettingsSearch {{
    background: {t['input']};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 9px 12px;
}}
QLineEdit#SettingsSearch:focus {{ border-color: {accent}; }}

/* ── Model chooser ─────────────────────────────────────── */
QToolButton#ModelButton {{
    background: {t['accent_soft']};
    color: {text};
    border: 1px solid {accent};
    border-radius: 9px;
    padding: 6px 12px;
    font-weight: 650;
}}
QToolButton#ModelButton:hover {{
    background: {accent};
    color: #ffffff;
}}
QToolButton#ModelButton:focus {{ border: 2px solid {t['accent_light']}; }}
QFrame#ModelCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#ModelCard:hover {{ border-color: {strong}; }}
QFrame#ModelCard[current="true"] {{
    border: 2px solid {accent};
    background: {surface2};
}}
QFrame#ModelCard[globaldefault="true"] {{
    border: 1px dashed {t['accent_light']};
}}
QLabel#KindBadge {{
    color: {sub};
    background: {raised};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: {fs - 3}px;
    font-weight: 700;
}}
QLabel#KindBadge[kind="remote"] {{
    color: {t['warning']};
    background: {t['warning_soft']};
    border-color: {t['warning']};
}}
QLabel#ModelBadge {{
    border-radius: 6px;
    padding: 2px 8px;
    font-size: {fs - 3}px;
    font-weight: 700;
    border: 1px solid {border};
    background: {raised};
    color: {sub};
}}
QLabel#ModelBadge[state="ready"] {{
    color: {t['success']}; border-color: {t['success']};
    background: {t['success_soft']};
}}
QLabel#ModelBadge[state="loading"], QLabel#ModelBadge[state="download"],
QLabel#ModelBadge[state="downloading"] {{
    color: {t['warning']}; border-color: {t['warning']};
    background: {t['warning_soft']};
}}
QLabel#ModelBadge[state="failed"], QLabel#ModelBadge[state="unavailable"] {{
    color: {t['danger']}; border-color: {t['danger']};
    background: {t['danger_soft']};
}}
QFrame#ModelCard QLabel#CardTitle {{ font-size: {fs + 1}px; }}
QFrame#DiagnosticsEntry {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 10px;
}}
QLabel#BadgeInfo {{
    color: {sub}; background: {raised};
    border: 1px solid {border}; border-radius: 6px;
    padding: 2px 7px; font-size: {fs - 3}px; font-weight: 700;
}}
"""


MOTION_STATES = (
    "idle", "hover", "pressed", "focused", "selected", "disabled",
    "busy", "loading", "success", "warning", "error", "page_transition",
    "drawer_open", "drawer_close", "sidebar_collapse", "sidebar_expand",
    "model_download", "ai_generation", "window_minimize", "window_restore",
    "window_maximize", "logo_click",
)
