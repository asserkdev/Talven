"""Unified, searchable Model chooser dialog (Section 20.1).

Lists every model Talven knows about from real sources (installed local
library, linked legacy files, Talven engine roles, configured remote/API
models) and distinguishes ready, installed, downloading, loading, unavailable
and failed states.  Each model renders as a card with provider/source,
capabilities, context, hardware fit, cost/privacy and readiness evidence.

Per-chat selection and the global default are independent actions.  Switching
during an active generation run is never silent: the window offers a safe
queue / wait / cancel choice and queued switches apply after the run finishes.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from src.core.model_selection import gather_model_choices

from .tokens import build_stylesheet


_FILTERS = (
    ("All models", "all"),
    ("Ready now", "ready"),
    ("Local models", "local"),
    ("Remote / API", "remote"),
    ("Installed library", "installed"),
    ("Needs attention", "attention"),
)


def _role_text(choice: Dict[str, Any]) -> str:
    roles = [str(item) for item in (choice.get("roles") or []) if str(item)]
    caps = [str(item) for item in (choice.get("capabilities") or []) if str(item)]
    labels = []
    for item in roles + caps:
        label = item.replace("_", " ").strip()
        if label and label not in labels and label not in {"local", "remote"}:
            labels.append(label)
    return ", ".join(labels) or "chat"


def _context_text(choice: Dict[str, Any]) -> str:
    context = choice.get("context_length")
    if not context:
        return "Context unknown"
    try:
        number = int(context)
    except (TypeError, ValueError):
        return str(context)
    if number >= 1024:
        return f"Context {number:,} tokens"
    return f"Context {number} tokens"


def _fit_text(choice: Dict[str, Any]) -> str:
    fit = choice.get("fit") if isinstance(choice.get("fit"), dict) else {}
    if not choice.get("is_local"):
        return "Hardware fit: remote model (no local VRAM/RAM load)"
    verdict = str(fit.get("verdict") or "UNKNOWN").upper()
    evidence = str(fit.get("evidence") or "").strip()
    text = f"Hardware fit: {verdict}"
    if evidence:
        text += f" — {evidence}"
    return text


def _size_text(choice: Dict[str, Any]) -> str:
    size = choice.get("size_bytes")
    if not size:
        return ""
    try:
        value = float(size)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return ""


class ModelChooserDialog(QDialog):
    """Full model-selection window with search, filters and rich cards."""

    def __init__(self, owner=None, *, choices: Optional[List[Dict[str, Any]]] = None,
                 initial_mode: str = "chat", parent=None) -> None:
        parent_widget = parent if isinstance(parent, QWidget) else (
            owner if isinstance(owner, QWidget) else None)
        super().__init__(parent_widget)
        self.owner = owner
        self.settings = dict(getattr(owner, "settings", {}) or {})
        self._initial_mode = initial_mode or "chat"
        self._injected_choices = choices is not None
        self._choices: List[Dict[str, Any]] = list(choices or [])
        self._cards: List[Dict[str, Any]] = []
        self._filtered: List[Dict[str, Any]] = []
        self.last_action = ""

        self.setObjectName("ModelChooserDialog")
        self.setWindowTitle(
            "Talven \u2014 Choose a default model"
            if self._initial_mode == "default" else
            "Talven \u2014 Choose a model")
        self.setModal(True)
        self.resize(980, 720)
        self.setMinimumSize(720, 520)
        try:
            self.setStyleSheet(build_stylesheet(self.settings))
        except Exception:
            pass

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("SettingsHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(26, 18, 26, 14)
        header_layout.setSpacing(8)
        title = QLabel("Choose a model")
        title.setObjectName("SettingsTitle")
        header_layout.addWidget(title)
        subtitle = QLabel(
            "Every configured model in one place. Use a model for this chat "
            "without touching the global default, or set the default for new "
            "chats. Switching while a reply is generating is queued safely "
            "and never interrupts the run.")
        subtitle.setObjectName("Muted")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SettingsSearch")
        self.search_edit.setPlaceholderText(
            "Search by model name, provider, capability, state or fit...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search models")
        self.search_edit.setToolTip("Filter models by name, provider, capability, state or hardware fit")
        self.search_edit.textChanged.connect(self._refresh_cards)
        controls.addWidget(self.search_edit, 1)

        self.filter_combo = QComboBox()
        for label, value in _FILTERS:
            self.filter_combo.addItem(label, value)
        self.filter_combo.setToolTip("Filter models by readiness or kind")
        self.filter_combo.setAccessibleName("Filter models")
        self.filter_combo.currentIndexChanged.connect(self._refresh_cards)
        controls.addWidget(self.filter_combo)
        header_layout.addLayout(controls)

        self.counts_label = QLabel("")
        self.counts_label.setObjectName("Muted")
        self.counts_label.setWordWrap(True)
        header_layout.addWidget(self.counts_label)
        root.addWidget(header)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("ChatScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(22, 16, 22, 18)
        self.body_layout.setSpacing(10)
        self.scroll.setWidget(self.body)
        root.addWidget(self.scroll, 1)

        footer = QFrame()
        footer.setObjectName("SettingsFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(22, 12, 22, 12)
        footer_layout.setSpacing(10)
        hint = QLabel("Ctrl+F search • Tab to actions • Esc close")
        hint.setObjectName("Muted")
        footer_layout.addWidget(hint)
        footer_layout.addStretch(1)
        refresh_btn = QPushButton("Refresh models")
        refresh_btn.setObjectName("SecondaryButton")
        refresh_btn.setToolTip("Re-check installed, engine-managed and remote models")
        refresh_btn.clicked.connect(self.reload_choices)
        footer_layout.addWidget(refresh_btn)
        done_btn = QPushButton("Done")
        done_btn.setObjectName("SecondaryButton")
        done_btn.clicked.connect(self.reject)
        footer_layout.addWidget(done_btn)
        root.addWidget(footer)

        self._search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._search_shortcut.activated.connect(self.focus_search)
        self.search_edit.returnPressed.connect(self._apply_first_visible)

        if not self._injected_choices:
            self.reload_choices()
        else:
            self._refresh_cards()
        QTimer.singleShot(0, self.focus_search)

    # -- data -----------------------------------------------------------
    def reload_choices(self) -> None:
        try:
            conversation = getattr(self.owner, "active_conversation", None)
            self._choices = gather_model_choices(
                self.settings,
                conversation=conversation if isinstance(conversation, dict) else None)
        except Exception as exc:
            self._choices = []
            self.counts_label.setText(f"Could not load models: {exc}")
            self._refresh_cards()
            return
        self._refresh_cards()

    def set_choices(self, choices: List[Dict[str, Any]]) -> None:
        self._choices = list(choices)
        self._injected_choices = True
        self._refresh_cards()

    def focus_search(self) -> None:
        try:
            self.search_edit.setFocus()
            self.search_edit.selectAll()
        except RuntimeError:
            pass

    def _matches_filter(self, choice: Dict[str, Any], selected_filter: str) -> bool:
        state = str(choice.get("state") or "unavailable").lower()
        if selected_filter == "ready":
            return state == "ready"
        if selected_filter == "local":
            return bool(choice.get("is_local"))
        if selected_filter == "remote":
            return not bool(choice.get("is_local"))
        if selected_filter == "installed":
            return state in {"ready", "loading", "downloading", "installed", "stopped"}
        if selected_filter == "attention":
            return state in {"failed", "unavailable", "not_installed", "downloading"}
        return True

    @staticmethod
    def _haystack(choice: Dict[str, Any]) -> str:
        fit = choice.get("fit") if isinstance(choice.get("fit"), dict) else {}
        parts = [
            choice.get("name"), choice.get("id"), choice.get("model_id"),
            choice.get("provider"), choice.get("source"), choice.get("kind"),
            choice.get("state"), choice.get("state_label"), choice.get("reason"),
            choice.get("cost"), choice.get("privacy"), choice.get("quant"),
            choice.get("context_source"), " ".join(str(item) for item in (
                (choice.get("roles") or []) + (choice.get("capabilities") or []))),
            fit.get("verdict"), fit.get("evidence"),
        ]
        return " ".join(str(part or "") for part in parts).lower()

    def visible_choices(self) -> List[Dict[str, Any]]:
        selected_filter = str(self.filter_combo.currentData() or "all")
        parts = [part for part in (self.search_edit.text() or "").lower().split() if part]
        result = []
        for choice in self._choices:
            if not self._matches_filter(choice, selected_filter):
                continue
            haystack = self._haystack(choice)
            if parts and not all(part in haystack for part in parts):
                continue
            result.append(choice)
        return result

    # -- rendering ------------------------------------------------------
    def _clear_body(self) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _refresh_cards(self, *_args) -> None:
        self._clear_body()
        self._cards = []
        visible = self.visible_choices()
        self._filtered = visible
        total = len(self._choices)
        ready = sum(1 for item in self._choices if item.get("state") == "ready")
        remote = sum(1 for item in self._choices if not item.get("is_local"))
        self.counts_label.setText(
            f"{len(visible)} of {total} model(s) shown • {ready} ready • "
            f"{remote} remote/API • local models stay on this device; remote "
            "models send prompts to their provider")
        if not visible:
            empty = QLabel(
                "No models match. Clear the search/filter, or open Models to "
                "install a local model or configure a provider.")
            empty.setObjectName("SettingsEmpty")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setWordWrap(True)
            self.body_layout.addWidget(empty)
            self.body_layout.addStretch(1)
            return

        visible_ids = {str(item.get("id") or "") for item in visible}
        for choice in visible:
            card = self._build_card(choice)
            self.body_layout.addWidget(card)
            self._cards.append({"widget": card,
                                "choice": choice,
                                "visible_id": str(choice.get("id") or "") in visible_ids})
        self.body_layout.addStretch(1)

    def _badge(self, text: str, object_name: str, prop: str = "",
               value: str = "") -> QLabel:
        label = QLabel(text)
        label.setObjectName(object_name)
        if prop:
            label.setProperty(prop, value)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return label

    def _build_card(self, choice: Dict[str, Any]) -> QFrame:
        card = QFrame()
        card.setObjectName("ModelCard")
        card.setProperty("current", "true" if choice.get("selected_chat") else "false")
        card.setProperty("globaldefault",
                         "true" if choice.get("selected_global") else "false")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        name = QLabel(str(choice.get("name") or choice.get("model_id") or "Model"))
        name.setObjectName("CardTitle")
        name.setWordWrap(True)
        top.addWidget(name, 1)
        kind = self._badge("REMOTE" if not choice.get("is_local") else "LOCAL",
                           "KindBadge", "kind", "remote" if not choice.get("is_local") else "local")
        top.addWidget(kind, 0, Qt.AlignmentFlag.AlignTop)
        state = str(choice.get("state") or "unavailable").lower()
        state_label = str(choice.get("state_label") or state.replace("_", " ").title())
        top.addWidget(self._badge(state_label.upper(), "ModelBadge",
                                  "state", state), 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)

        provider = str(choice.get("provider") or "Unknown provider")
        source = str(choice.get("source") or "Unknown source")
        identity = str(choice.get("model_ref") or choice.get("model_id") or choice.get("id") or "")
        meta_line = f"{provider}  •  {source}  •  {identity}"
        if identity and len(meta_line) > 150:
            meta_line = meta_line[:147].rstrip() + "…"
        meta = QLabel(meta_line)
        meta.setObjectName("Muted")
        meta.setWordWrap(True)
        layout.addWidget(meta)

        facts = [
            _role_text(choice),
            _context_text(choice),
            _fit_text(choice),
        ]
        latency = choice.get("latency_ms")
        if latency is not None:
            try:
                facts.append(f"Latency {float(latency):.1f} ms (measured)")
            except (TypeError, ValueError):
                pass
        speed = choice.get("tokens_per_sec")
        if speed is not None:
            try:
                facts.append(f"Speed {float(speed):.1f} tok/s (measured)")
            except (TypeError, ValueError):
                pass
        size = _size_text(choice)
        if size:
            facts.append(f"Disk {size}")
        facts_label = QLabel("  •  ".join(facts))
        facts_label.setObjectName("Muted")
        facts_label.setWordWrap(True)
        layout.addWidget(facts_label)

        cost = str(choice.get("cost") or "Cost unknown")
        privacy = str(choice.get("privacy") or "Privacy details unknown")
        trust_label = QLabel(f"Cost: {cost}  •  Privacy: {privacy}")
        trust_label.setObjectName("Muted")
        trust_label.setWordWrap(True)
        layout.addWidget(trust_label)

        reason = str(choice.get("reason") or "").strip()
        if reason:
            reason_label = QLabel(f"Status: {reason}")
            reason_label.setObjectName("SettingNote")
            reason_label.setWordWrap(True)
            layout.addWidget(reason_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        if choice.get("selected_chat"):
            actions.addWidget(self._badge("IN THIS CHAT", "BadgeInfo"))
        if choice.get("selected_global"):
            actions.addWidget(self._badge("GLOBAL DEFAULT", "BadgeInfo"))
        actions.addStretch(1)
        use_btn = QPushButton("Use in this chat")
        use_btn.setObjectName("PrimaryButton")
        use_btn.setToolTip(
            "Select this model for the active conversation. Drafts, history and "
            "any active run are preserved.")
        use_btn.setAccessibleName(
            f"Use {choice.get('name', 'model')} in this chat")
        use_btn.clicked.connect(
            lambda checked=False, item=dict(choice): self._use_for_chat(item))
        actions.addWidget(use_btn)
        default_btn = QPushButton("Set as default")
        default_btn.setObjectName("SecondaryButton")
        default_btn.setToolTip(
            "Set the global default for new chats and chats without their own "
            "model selection. Does not change this chat's selection.")
        default_btn.setAccessibleName(
            f"Set {choice.get('name', 'model')} as global default")
        default_btn.clicked.connect(
            lambda checked=False, item=dict(choice): self._set_default(item))
        actions.addWidget(default_btn)
        layout.addLayout(actions)

        card.setToolTip(
            f"{choice.get('name', 'Model')}\nProvider: {provider}\nSource: {source}\n"
            f"State: {state_label}\n{_context_text(choice)}\n{_fit_text(choice)}\n"
            f"Cost: {cost}\nPrivacy: {privacy}")
        card.setAccessibleName(
            f"{choice.get('name', 'Model')}, {state_label}, {provider}")
        card.setAccessibleDescription(reason or trust_label.text())
        return card

    # -- actions --------------------------------------------------------
    def _use_for_chat(self, choice: Dict[str, Any]) -> str:
        self.last_action = "use"
        owner = self.owner
        if owner is not None and hasattr(owner, "choose_model_for_chat"):
            try:
                outcome = owner.choose_model_for_chat(choice, dialog=self)
            except Exception as exc:
                try:
                    owner.show_toast(f"Could not switch model: {exc}", kind="error")
                except Exception:
                    pass
                return "error"
            if outcome in {"applied", "queued"}:
                self.accept()
            return str(outcome or "error")
        if owner is not None and hasattr(owner, "settings"):
            conversation = getattr(owner, "active_conversation", None)
            if isinstance(conversation, dict):
                from src.core.model_selection import set_conversation_model
                set_conversation_model(conversation, choice)
            self.accept()
            return "applied"
        return "error"

    def _set_default(self, choice: Dict[str, Any]) -> str:
        self.last_action = "default"
        owner = self.owner
        if owner is not None and hasattr(owner, "choose_default_model"):
            try:
                outcome = owner.choose_default_model(choice, dialog=self)
            except Exception as exc:
                try:
                    owner.show_toast(f"Could not set default model: {exc}", kind="error")
                except Exception:
                    pass
                return "error"
            if outcome == "applied":
                self._sync_from_owner()
            return str(outcome or "error")
        if owner is not None and hasattr(owner, "settings"):
            from src.core.model_selection import set_default_model
            set_default_model(owner.settings, choice)
            self._sync_from_owner()
            return "applied"
        return "error"

    def _sync_from_owner(self) -> None:
        """Refresh the displayed selection flags without losing the filter."""
        owner = self.owner
        if owner is not None and hasattr(owner, "model_choices_snapshot"):
            try:
                self._choices = list(owner.model_choices_snapshot() or [])
                self._injected_choices = True
                self._refresh_cards()
                return
            except Exception:
                pass
        # Local fallback: update flags from settings/conversation.
        from src.core.model_selection import find_choice
        from src.core.model_selection import conversation_selection
        settings = getattr(owner, "settings", {}) or {}
        conversation = getattr(owner, "active_conversation", None)
        active = conversation_selection(conversation if isinstance(conversation, dict) else None,
                                        settings)
        default = settings.get("default_model") if isinstance(settings.get("default_model"), dict) else None
        for choice in self._choices:
            choice["selected_chat"] = bool(active and find_choice([choice], active))
            choice["selected_global"] = bool(default and find_choice([choice], default))
        self._refresh_cards()

    def _apply_first_visible(self) -> None:
        visible = self.visible_choices()
        if not visible:
            return
        if len(visible) == 1:
            self._use_for_chat(visible[0])
        else:
            # Ambiguous search: move focus to the first card's action instead
            # of guessing which model the user meant.
            if self._cards:
                buttons = self._cards[0]["widget"].findChildren(QPushButton)
                if buttons:
                    buttons[-1].setFocus()
