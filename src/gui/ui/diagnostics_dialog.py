"""Developer Mode diagnostics drawer (Section 20.3).

A dedicated, opt-in window over Talven's bounded structured JSONL logs.  It
shows live redacted events with search, severity and subsystem filters,
exception chains/stacks, copy/export actions and a redaction-previewed
support bundle collector.  When Developer Mode is off only minimal sanitized
fatal errors exist to show.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout, QWidget,
)

from src.core import diagnostics
from src.core.diagnostics import (
    SEVERITIES, SUBSYSTEMS, DiagnosticStore, get_store, sanitize_record,
)

from .tokens import build_stylesheet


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
        return "0.0.0-dev"


def _short_time(record: Dict[str, Any]) -> str:
    raw = str(record.get("ts") or "")
    if "T" in raw:
        clock = raw.split("T", 1)[1].rstrip("Z")
        return clock[:12]
    try:
        return time.strftime("%H:%M:%S", time.localtime(
            float(record.get("timestamp") or 0)))
    except Exception:
        return raw[:12] or "--:--:--"


class DiagnosticsDialog(QDialog):
    """Live structured diagnostics viewer and support-bundle collector."""

    def __init__(self, owner=None, *, store: Optional[DiagnosticStore] = None,
                 settings: Optional[Dict[str, Any]] = None, parent=None) -> None:
        parent_widget = parent if isinstance(parent, QWidget) else (
            owner if isinstance(owner, QWidget) else None)
        super().__init__(parent_widget)
        self.owner = owner
        self.settings = dict(settings if settings is not None else
                             (getattr(owner, "settings", {}) or {}))
        self.store = store or get_store()
        self._records: List[Dict[str, Any]] = []
        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self._timer.timeout.connect(self.refresh)

        self.setObjectName("DiagnosticsDialog")
        self.setWindowTitle("Talven — Developer & Diagnostics")
        self.setModal(False)
        self.resize(1080, 720)
        self.setMinimumSize(760, 520)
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
        header_layout.setContentsMargins(22, 16, 22, 12)
        header_layout.setSpacing(6)
        title = QLabel("Developer & Diagnostics")
        title.setObjectName("SettingsTitle")
        header_layout.addWidget(title)
        dev_on = bool(self.store.developer_mode or self.settings.get("developer_mode"))
        self.mode_banner = QLabel(
            "Developer Mode is ON — structured events are recorded with secrets "
            "redacted before writing. Logs rotate automatically within the "
            "configured size/count bounds."
            if dev_on else
            "Developer Mode is OFF — the ordinary experience stays clean. Only "
            "minimal sanitized fatal errors are recorded; enable Developer Mode "
            "in Settings → Developer & Diagnostics for detailed structured logs.")
        self.mode_banner.setObjectName("Muted")
        self.mode_banner.setWordWrap(True)
        header_layout.addWidget(self.mode_banner)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.search_edit = QLineEdit()
        self.search_edit.setObjectName("SettingsSearch")
        self.search_edit.setPlaceholderText("Search event, message, correlation or conversation ID...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search diagnostics")
        self.search_edit.textChanged.connect(self.refresh)
        filters.addWidget(self.search_edit, 1)
        self.severity_combo = QComboBox()
        self.severity_combo.addItem("All levels", "")
        for level in SEVERITIES:
            self.severity_combo.addItem(level, level)
        self.severity_combo.setToolTip("Filter by severity")
        self.severity_combo.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.severity_combo)
        self.subsystem_combo = QComboBox()
        self.subsystem_combo.addItem("All subsystems", "")
        for subsystem in SUBSYSTEMS:
            self.subsystem_combo.addItem(subsystem, subsystem)
        self.subsystem_combo.setToolTip("Filter by subsystem")
        self.subsystem_combo.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.subsystem_combo)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setObjectName("SecondaryButton")
        refresh_btn.clicked.connect(self.refresh)
        filters.addWidget(refresh_btn)
        header_layout.addLayout(filters)
        self.counts_label = QLabel("")
        self.counts_label.setObjectName("Muted")
        self.counts_label.setWordWrap(True)
        header_layout.addWidget(self.counts_label)
        root.addWidget(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.entries_list = QListWidget()
        self.entries_list.setObjectName("DiagnosticsList")
        self.entries_list.setToolTip("Structured log events (newest first)")
        self.entries_list.setAccessibleName("Diagnostic events")
        self.entries_list.currentRowChanged.connect(self._show_selected)
        splitter.addWidget(self.entries_list)

        self.detail_view = QPlainTextEdit()
        self.detail_view.setObjectName("TerminalOutput")
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText("Select an event to inspect its redacted record.")
        self.detail_view.setAccessibleName("Selected diagnostic record")
        splitter.addWidget(self.detail_view)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        root.addWidget(splitter, 1)

        footer = QFrame()
        footer.setObjectName("SettingsFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(18, 10, 18, 10)
        footer_layout.setSpacing(8)
        self.copy_button = QPushButton("Copy visible")
        self.copy_button.setObjectName("SecondaryButton")
        self.copy_button.setToolTip("Copy the visible redacted events to the clipboard")
        self.copy_button.clicked.connect(self.copy_visible)
        footer_layout.addWidget(self.copy_button)
        self.export_button = QPushButton("Export logs...")
        self.export_button.setObjectName("SecondaryButton")
        self.export_button.setToolTip("Save the visible redacted events as a JSON Lines file")
        self.export_button.clicked.connect(self._export_interactive)
        footer_layout.addWidget(self.export_button)
        footer_layout.addStretch(1)
        self.collect_button = QPushButton("Collect diagnostics...")
        self.collect_button.setObjectName("PrimaryButton")
        self.collect_button.setToolTip(
            "Preview a redacted support bundle, then save it as a ZIP archive")
        self.collect_button.clicked.connect(self._collect_interactive)
        footer_layout.addWidget(self.collect_button)
        close_btn = QPushButton("Close")
        close_btn.setObjectName("SecondaryButton")
        close_btn.clicked.connect(self.close)
        footer_layout.addWidget(close_btn)
        root.addWidget(footer)

        self.refresh()
        self._timer.start()

    # -- live data ------------------------------------------------------
    def filtered_records(self) -> List[Dict[str, Any]]:
        return self.store.recent(
            limit=500,
            severity=str(self.severity_combo.currentData() or ""),
            subsystem=str(self.subsystem_combo.currentData() or ""),
            search=self.search_edit.text().strip(),
        )

    def refresh(self, *_args) -> None:
        try:
            self._records = self.filtered_records()
        except Exception as exc:
            self._records = []
            self.counts_label.setText(f"Could not read diagnostics: {exc}")
            return
        current = self.entries_list.currentRow()
        self.entries_list.blockSignals(True)
        self.entries_list.clear()
        for record in self._records:
            line = (f"{_short_time(record)}  "
                    f"{str(record.get('severity', 'INFO')):<8} "
                    f"{str(record.get('subsystem', '-'))[:12]:<12} "
                    f"{str(record.get('event', '-'))[:28]:<28} "
                    f"{str(record.get('message', ''))[:120]}")
            item = QListWidgetItem(line)
            corr = str(record.get("correlation_id") or "")
            item.setToolTip(
                f"{record.get('ts', '')}\n"
                f"{record.get('severity', '')} · {record.get('subsystem', '')} · "
                f"{record.get('event', '')}\n"
                + (f"correlation: {corr}\n" if corr else "")
                + str(record.get("message", "")))
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.entries_list.addItem(item)
        self.entries_list.blockSignals(False)
        if self._records:
            index = min(max(current, 0), len(self._records) - 1)
            self.entries_list.setCurrentRow(index)
            self._show_selected(index)
        else:
            self.detail_view.setPlainText("")
        try:
            counts = self.store.counts()
            self.counts_label.setText(
                f"Showing {len(self._records)} event(s) • recorded total "
                f"{counts.get('total', 0)} (CRITICAL {counts.get('CRITICAL', 0)}, "
                f"ERROR {counts.get('ERROR', 0)}, WARNING {counts.get('WARNING', 0)}) • "
                f"log folder: {self.store.log_dir}")
        except Exception:
            pass

    def _show_selected(self, row: int) -> None:
        if not (0 <= row < len(self.entries_list)):
            self.detail_view.setPlainText("")
            return
        item = self.entries_list.item(row)
        record = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(record, dict):
            self.detail_view.setPlainText("")
            return
        clean = sanitize_record(record)
        lines = [
            f"Time: {clean.get('ts', '')}",
            f"Severity: {clean.get('severity', '')}",
            f"Subsystem: {clean.get('subsystem', '')}",
            f"Event: {clean.get('event', '')}",
            f"Correlation ID: {clean.get('correlation_id', '') or '—'}",
        ]
        for key in ("conversation_id", "run_id", "task_id", "operation_id",
                    "model_id", "tool", "duration_ms"):
            if clean.get(key) not in (None, ""):
                lines.append(f"{key}: {clean.get(key)}")
        lines.append("")
        lines.append(f"Message: {clean.get('message', '')}")
        exception = clean.get("exception")
        if isinstance(exception, dict):
            lines.append("")
            lines.append(f"Exception: {exception.get('type', '')}: {exception.get('message', '')}")
            chain = exception.get("chain") or []
            if chain:
                lines.append("Chain:")
                lines.extend(f"  - {entry}" for entry in chain)
            stack = str(exception.get("stack") or "").strip()
            if stack:
                lines.append("")
                lines.append(stack)
        if clean.get("details"):
            lines.append("")
            lines.append("Details:")
            lines.append(json.dumps(clean.get("details"), indent=2, ensure_ascii=False))
        self.detail_view.setPlainText("\n".join(lines))

    # -- export / bundle ------------------------------------------------
    def export_text(self) -> str:
        lines = []
        for record in self._records:
            lines.append(json.dumps(sanitize_record(record), ensure_ascii=False))
        return "\n".join(lines) + ("\n" if lines else "")

    def copy_visible(self) -> int:
        text = self.export_text()
        try:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
        except Exception:
            pass
        return len(self._records)

    def save_export(self, destination: Path | str) -> Dict[str, Any]:
        path = Path(destination)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.export_text(), encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(path), "records": len(self._records)}

    def preview_bundle(self) -> str:
        return self.store.preview_bundle(settings=self.settings,
                                         app_version=_app_version())

    def collect_bundle_to(self, destination: Path | str) -> Dict[str, Any]:
        return self.store.export_bundle(destination, settings=self.settings,
                                        app_version=_app_version())

    def _export_interactive(self) -> None:
        default = str(Path.home() / f"talven-diagnostics-{int(time.time())}.jsonl")
        path, _ = QFileDialog.getSaveFileName(
            self, "Export redacted diagnostics", default,
            "JSON Lines (*.jsonl);;Text (*.txt)")
        if not path:
            return
        result = self.save_export(path)
        if not result.get("ok"):
            QMessageBox.warning(self, "Export failed", str(result.get("error", "")))

    def _collect_interactive(self) -> None:
        preview = self.preview_bundle()
        box = QMessageBox(self)
        box.setWindowTitle("Collect diagnostics bundle")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            "Review the redacted support bundle before saving. API keys, tokens, "
            "passwords, cookies, authorization headers and saved network "
            "credentials are removed; private prompts are not included.")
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
        result = self.collect_bundle_to(path)
        if not result.get("ok"):
            QMessageBox.warning(self, "Bundle failed", str(result.get("error", "")))
        else:
            QMessageBox.information(
                self, "Diagnostics bundle saved",
                f"Saved a redacted support bundle to:\n{result.get('path')}")

    def closeEvent(self, event):  # noqa: N802 (Qt API)
        try:
            self._timer.stop()
        except Exception:
            pass
        super().closeEvent(event)


def open_diagnostics_dialog(owner=None, *, store: Optional[DiagnosticStore] = None,
                            settings: Optional[Dict[str, Any]] = None) -> DiagnosticsDialog:
    dialog = DiagnosticsDialog(owner, store=store, settings=settings)
    if owner is not None:
        previous = getattr(owner, "_diagnostics_dialog", None)
        if previous is not None and previous is not dialog:
            try:
                previous.close()
                previous.deleteLater()
            except Exception:
                pass
        try:
            owner._diagnostics_dialog = dialog
        except Exception:
            pass
    dialog.show()
    return dialog
