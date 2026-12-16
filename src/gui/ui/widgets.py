"""Reusable content cards for the rebuilt Talven interface."""
from __future__ import annotations

import re
import time
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QUrl
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QPushButton, QSizePolicy, QTabWidget, QTextBrowser, QTextEdit,
    QToolButton, QVBoxLayout, QWidget,
)

from . import icons
from .motion import AnimatedButton, LoadingIndicator, apply_icon
from .tokens import theme_for


def _btn(text: str, icon_name: str = "", *, object_name: str = "CardAction",
         parent=None, accent: str = "#5b8cff", icon_color: str = "#a7b1c8",
         tooltip: str = "", size: int = 14) -> AnimatedButton:
    button = AnimatedButton(text, parent, accent=accent, glow=False)
    button.setObjectName(object_name)
    if icon_name:
        button.setIcon(icons.semantic_icon(icon_name, color=icon_color, size=size))
    if tooltip:
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
    return button


class ArtifactCard(QFrame):
    """Verified downloadable chat output with Preview/Open/Copy/Save As/Download."""

    def __init__(self, artifact, *, store=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ArtifactCard")
        self.artifact = dict(artifact) if isinstance(artifact, dict) else {}
        self.artifact_id = str(self.artifact.get("id") or "")
        from src.core.outputs import OutputStore
        self.store = store or OutputStore()
        self._verification = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)
        top = QHBoxLayout()
        top.setSpacing(10)

        kind = str(self.artifact.get("kind") or "file")
        glyph = {
            "image": "image", "code": "file-code", "archive": "archive",
            "zip": "archive", "document": "file-text", "text": "file-text",
            "markdown": "file-text", "json": "file-code", "data": "table",
        }.get(kind.lower(), "file")
        badge = QLabel()
        badge.setPixmap(icons.pixmap(glyph, "#8fb0ff", 22))
        badge.setFixedSize(38, 38)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet("background: rgba(91,140,255,0.12); border-radius: 10px;")
        top.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        self.name_label = QLabel(str(self.artifact.get("name") or "output"))
        self.name_label.setObjectName("CardTitle")
        self.name_label.setWordWrap(True)
        self.name_label.setToolTip(str(self.artifact.get("path") or ""))
        text_col.addWidget(self.name_label)

        self.meta_label = QLabel("Checking file...")
        self.meta_label.setObjectName("Muted")
        self.meta_label.setWordWrap(True)
        text_col.addWidget(self.meta_label)
        top.addLayout(text_col, 1)

        self.kind_label = QLabel(kind.upper())
        self.kind_label.setObjectName("SmallLabel")
        top.addWidget(self.kind_label, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.preview_button = _btn("Preview", "eye", tooltip="Preview this output without changing it")
        self.preview_button.clicked.connect(self.preview)
        actions.addWidget(self.preview_button)

        self.open_button = _btn("Open", "external-link",
                                tooltip="Open the verified file with its default desktop app")
        self.open_button.clicked.connect(self.open_external)
        actions.addWidget(self.open_button)

        self.copy_button = _btn("Copy", "copy", tooltip="Copy the complete text of this output")
        self.copy_button.clicked.connect(self.copy_content)
        actions.addWidget(self.copy_button)
        actions.addStretch()

        self.save_button = _btn("Save As...", "save",
                                tooltip="Save this verified output to a destination you choose")
        self.save_button.clicked.connect(self.save_as)
        actions.addWidget(self.save_button)

        self.download_button = _btn("Download", "download",
                                    tooltip="Download to your Downloads folder")
        self.download_button.clicked.connect(self.download_default)
        actions.addWidget(self.download_button)
        outer.addLayout(actions)
        self.refresh_verification()

    def refresh_verification(self):
        if not self.artifact_id:
            self._verification = {"ok": False, "error": "Output artifact has no id."}
        else:
            try:
                self._verification = self.store.refresh(self.artifact_id)
            except Exception as exc:
                self._verification = {"ok": False, "error": str(exc)}
        ok = bool(self._verification.get("ok"))
        size = int(self._verification.get("size") or self.artifact.get("size") or 0)
        if ok:
            self.meta_label.setText(
                f"Verified complete · {size:,} bytes · SHA-256 "
                f"{str(self._verification.get('sha256', ''))[:12]}…")
        else:
            self.meta_label.setText(
                "Not downloadable: " + str(
                    self._verification.get("error") or "verification failed"))
        for button in (self.open_button, self.copy_button, self.save_button,
                       self.preview_button, self.download_button):
            button.setEnabled(ok)
        self.copy_button.setVisible(bool(self._verification.get("previewable")))
        return self._verification if ok else None

    def preview(self):
        check = self.refresh_verification()
        if not check:
            return
        result = self.store.preview(self.artifact_id)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Preview — {check.get('name', 'output')}")
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        header = QLabel(str(check.get("name") or "output"))
        header.setObjectName("SectionHeading")
        layout.addWidget(header)
        viewer = QTextEdit()
        viewer.setReadOnly(True)
        viewer.setObjectName("TerminalOutput")
        if result.get("binary"):
            viewer.setPlainText(str(result.get("note") or "Binary output. Use Open to view it."))
        else:
            viewer.setPlainText(str(result.get("text") or ""))
        layout.addWidget(viewer, 1)
        if result.get("note"):
            note = QLabel(str(result["note"]))
            note.setObjectName("Muted")
            note.setWordWrap(True)
            layout.addWidget(note)
        close = _btn("Close", "check", object_name="SecondaryButton")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def open_external(self):
        check = self.refresh_verification()
        if not check:
            return
        try:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(check["path"])))
        except Exception as exc:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast(f"Could not open output: {exc}", kind="error")

    def copy_content(self):
        check = self.refresh_verification()
        if not check:
            return
        try:
            text = self.store.read_text(self.artifact_id)
            QApplication.clipboard().setText(text)
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast("Output copied to clipboard.")
        except Exception as exc:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast(f"Could not copy output: {exc}", kind="error")

    def download_default(self):
        """Download into the user's standard Downloads folder (a safe chosen dir)."""
        check = self.refresh_verification()
        if not check:
            return {"ok": False, "error": "Output is not verification-ready."}
        try:
            from PyQt6.QtCore import QStandardPaths
            folder = QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.DownloadLocation) or ""
        except Exception:
            folder = ""
        if not folder:
            folder = str(Path.home() / "Downloads")
        destination = Path(folder) / str(check.get("name") or "output")
        if destination.exists():
            destination = Path(folder) / f"{destination.stem}-{int(time.time())}{destination.suffix}"
        result = self.store.save_as(self.artifact_id, str(destination))
        parent = self.window()
        if hasattr(parent, "show_toast"):
            if result.get("ok"):
                parent.show_toast(f"Downloaded {result.get('name')} to {result.get('path')}.",
                                  kind="success")
            else:
                parent.show_toast(f"Could not download output: {result.get('error')}",
                                  kind="error")
        return result

    def save_as(self, destination=None):
        check = self.refresh_verification()
        if not check:
            return {"ok": False, "error": "Output is not verification-ready."}
        if destination is None:
            default_dir = ""
            try:
                from PyQt6.QtCore import QStandardPaths
                default_dir = QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.DownloadLocation) or ""
            except Exception:
                default_dir = ""
            if not default_dir:
                default_dir = str(Path.home() / "Downloads")
            suggested = str(Path(default_dir) / str(check.get("name") or "output"))
            destination, _selected = QFileDialog.getSaveFileName(
                self, "Save output as", suggested)
            if not destination:
                return {"ok": False, "cancelled": True}
        result = self.store.save_as(self.artifact_id, destination)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            if result.get("ok"):
                parent.show_toast(f"Saved {result.get('name')} to {result.get('path')}.",
                                  kind="success")
            else:
                parent.show_toast(f"Could not save output: {result.get('error')}", kind="error")
        return result


class MessageCard(QFrame):
    """Chat message card with readable typography, actions and verified artifacts."""

    regenerate_requested = pyqtSignal(int)
    branch_requested = pyqtSignal(int)
    rating_submitted = pyqtSignal(int, int)
    edit_requested = pyqtSignal(int)

    def __init__(self, role, text="", parent=None, msg_index=0, show_time=False,
                 timestamp="", artifacts=None, conversation_id=""):
        super().__init__(parent)
        self.role = role
        self._stream_text = text
        self.msg_index = msg_index
        self.conversation_id = str(conversation_id or "")
        self._artifact_widgets = []
        self._show_time = show_time
        self._timestamp = timestamp
        self.setObjectName("UserMessage" if role == "user" else "AssistantMessage")
        if role == "user":
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Minimum)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(7)

        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        avatar = QLabel()
        avatar.setFixedSize(26, 26)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if role == "user":
            avatar.setPixmap(icons.pixmap("user", "#a7b1c8", 15))
            avatar.setStyleSheet("background: rgba(167,177,200,0.12); border-radius: 8px;")
        else:
            avatar.setPixmap(icons.pixmap("sparkles", "#8fb0ff", 15))
            avatar.setStyleSheet("background: rgba(91,140,255,0.14); border-radius: 8px;")
        name_row.addWidget(avatar)

        name_label = QLabel("You" if role == "user" else "Talven")
        name_label.setObjectName("MessageName")
        name_row.addWidget(name_label)
        if show_time and timestamp:
            time_label = QLabel(str(timestamp))
            time_label.setObjectName("Muted")
            name_row.addWidget(time_label)
        name_row.addStretch()

        if role == "assistant":
            copy_code = _btn("Copy code", "file-code", tooltip="Copy all code blocks from this response")
            copy_code.clicked.connect(self.copy_code)
            name_row.addWidget(copy_code)
            copy_all = _btn("Copy", "copy", tooltip="Copy the full response as plain text")
            copy_all.clicked.connect(self.copy_text)
            name_row.addWidget(copy_all)
            speak = _btn("", "volume-2", tooltip="Read this response aloud")
            speak.clicked.connect(self.speak)
            name_row.addWidget(speak)
            for label, icon_name, tip, sig in [
                ("Retry", "rotate-cw", "Regenerate this response",
                 lambda: self.regenerate_requested.emit(self.msg_index)),
                ("Branch", "git-branch", "Fork a new conversation from here",
                 lambda: self.branch_requested.emit(self.msg_index)),
                ("+1", "thumbs-up", "Good response",
                 lambda: self.rating_submitted.emit(self.msg_index, 1)),
                ("-1", "thumbs-down", "Bad response",
                 lambda: self.rating_submitted.emit(self.msg_index, -1)),
            ]:
                button = _btn(label, icon_name, tooltip=tip)
                button.clicked.connect(sig)
                name_row.addWidget(button)
        else:
            copy_all = _btn("Copy", "copy", tooltip="Copy this message as plain text")
            copy_all.clicked.connect(self.copy_text)
            name_row.addWidget(copy_all)
            edit = _btn("Edit", "pencil", tooltip="Edit this message and continue from here")
            edit.clicked.connect(lambda: self.edit_requested.emit(self.msg_index))
            name_row.addWidget(edit)
        outer.addLayout(name_row)

        self.loading = LoadingIndicator(self, accent=theme_for({}).get("accent", "#5b8cff"))
        self.loading.hide()
        outer.addWidget(self.loading)

        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(True)
        self.browser.setReadOnly(True)
        self.browser.setObjectName("MessageText")
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        try:
            self.browser.viewport().setAutoFillBackground(False)
        except Exception:
            pass
        self.browser.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.browser.document().documentLayout().documentSizeChanged.connect(self._update_height)
        if text:
            self._render(text)
        outer.addWidget(self.browser)

        self.artifacts_container = QWidget()
        self._artifacts_layout = QVBoxLayout(self.artifacts_container)
        self._artifacts_layout.setContentsMargins(0, 4, 0, 0)
        self._artifacts_layout.setSpacing(8)
        self.artifacts_container.hide()
        outer.addWidget(self.artifacts_container)
        if artifacts:
            self.set_artifacts(artifacts)

    def _render(self, text: str) -> None:
        try:
            from src.gui.highlighter import markdown_to_html
            self.browser.setHtml(markdown_to_html(text))
        except Exception:
            self.browser.setMarkdown(text)

    def set_artifacts(self, artifacts):
        """Show verified downloadable artifact cards instead of inline dumps."""
        while self._artifacts_layout.count():
            item = self._artifacts_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._artifact_widgets = []
        cards = []
        for artifact in artifacts or []:
            if not isinstance(artifact, dict):
                continue
            card = ArtifactCard(artifact, parent=self.artifacts_container)
            cards.append(card)
            self._artifact_widgets.append(card)
            self._artifacts_layout.addWidget(card)
        self.artifacts_container.setVisible(bool(cards))

    def _update_height(self, size):
        height = int(size.height())
        if height > 0:
            self.browser.setFixedHeight(height + 6)

    def set_text(self, text):
        self._stream_text = text
        self._render(text)

    def set_working(self, active: bool, status: str = "") -> None:
        """Show or hide the animated working indicator with a truthful status."""
        if active:
            self.loading.start(status or "Thinking")
        else:
            self.loading.stop()
        if status and active:
            self.loading.set_status(status)

    def set_status(self, status: str) -> None:
        if self.loading.isVisible():
            self.loading.set_status(status)

    def copy_code(self):
        blocks = re.findall(r"```[^\n]*\n(.*?)```", self._stream_text, flags=re.DOTALL)
        text = "\n\n".join(blocks) if blocks else self._stream_text
        QApplication.clipboard().setText(text)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            parent.show_toast(
                "Code copied to clipboard." if blocks else "Response copied to clipboard.")

    def copy_text(self):
        QApplication.clipboard().setText(self._stream_text)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            parent.show_toast("Message copied to clipboard.")

    def speak(self):
        try:
            from src.gui.main import speak_text
            ok = speak_text(self._stream_text)
        except Exception:
            ok = False
        if not ok:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast("Speech is unavailable on this machine.", kind="error")


class TaskRunCard(QFrame):
    """Compact task surface: status first, details on demand."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("TaskRunCard")
        self._theme = theme_for({})
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(8)
        header = QHBoxLayout()
        icon_label = QLabel()
        icon_label.setPixmap(icons.pixmap("rocket", "#8fb0ff", 18))
        header.addWidget(icon_label)
        self.title = QLabel(title[:120])
        self.title.setObjectName("CardTitle")
        header.addWidget(self.title, 1)
        self.status = QLabel("Starting")
        self.status.setObjectName("ToolStatus")
        header.addWidget(self.status)
        self.toggle = QToolButton()
        self.toggle.setText("Hide details")
        self.toggle.setObjectName("CardAction")
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self._toggle)
        header.addWidget(self.toggle)
        outer.addLayout(header)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.overview = QTextBrowser()
        self.overview.setObjectName("MessageText")
        self.activity = QTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setObjectName("TerminalOutput")
        self.artifacts = QTextBrowser()
        self.artifacts.setObjectName("MessageText")
        self.checks = QTextEdit()
        self.checks.setReadOnly(True)
        self.checks.setObjectName("TerminalOutput")
        for view in (self.overview, self.activity, self.artifacts, self.checks):
            try:
                view.viewport().setAutoFillBackground(False)
            except Exception:
                pass
        self.tabs.addTab(self.overview, "Overview")
        self.tabs.addTab(self.activity, "Activity")
        self.tabs.addTab(self.artifacts, "Artifacts")
        self.tabs.addTab(self.checks, "Checks")
        outer.addWidget(self.tabs)
        self.overview.setHtml(
            "<p><b>Mission created.</b> Talven is mapping the project before it changes anything.</p>")

    def _toggle(self, hidden: bool):
        self.tabs.setVisible(not hidden)
        self.toggle.setText("Show details" if hidden else "Hide details")

    def add_event(self, text: str):
        try:
            self.activity.append(str(text))
            self.status.setText(str(text)[:70])
        except RuntimeError:
            pass

    def finish(self, result: dict):
        if not result.get("success"):
            self.status.setText("Needs attention")
            self.overview.setHtml(
                "<p><b>Mission stopped.</b> Open Activity for the recorded error and use the "
                "checkpoint to continue or repair it.</p>")
            self.checks.setPlainText(result.get("error", "Unknown error"))
            return
        artifacts = result.get("artifacts", [])
        changes = result.get("changes", [])
        tools = result.get("tool_results", [])
        completion = result.get("completion", {}) or {}
        complete = completion.get("state", "complete") == "complete"
        self.status.setText("Complete" if complete else "Needs attention")
        reason = str(completion.get("reason", "")).strip()
        heading = "Mission complete." if complete else "Run needs attention."
        detail = "Use the tabs to inspect actions, artifacts, and verification evidence."
        if reason:
            detail = f"<b>Reason:</b> {reason}<br>{detail}"
        self.overview.setHtml(
            f"<p><b>{heading}</b> {result.get('iterations', 0)} phases, {len(changes)} changed "
            f"files, {len(artifacts)} saved artifacts.</p><p>{detail}</p>")
        self.artifacts.setHtml(
            "<br>".join(f"• <b>{path}</b>" for path in artifacts)
            or "No saved code artifacts were recorded.")
        checks = []
        for item in tools:
            if item.get("tool") in {"test_runner", "linter", "terminal", "release_check",
                                    "project_health"}:
                outcome = item.get("result", {})
                checks.append(
                    f"$ {item.get('tool')}\n"
                    f"{outcome.get('output', outcome.get('error', str(outcome)))[:3000]}")
        self.checks.setPlainText("\n\n".join(checks) or "No verification command ran in this phase.")
