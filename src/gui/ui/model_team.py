"""Visible model-team panel for the Agents page (Section 20.5).

Shows the coordinator, parallel capacity and its resource-pressure evidence,
live/queued sub-agent assignments with their model, preflight classification
and checkpoints, and lets the user cancel or recover interrupted assignments.
No hidden routing: everything the orchestrator selected is stated here.
"""
from __future__ import annotations

from typing import Any, Dict, List

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        child = item.layout()
        if child is not None:
            _clear_layout(child)


class ModelTeamPanel(QFrame):
    """Readable summary of the hardware-aware model orchestrator."""

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self.setObjectName("InfoCard")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("Model team")
        title.setObjectName("CardTitle")
        head.addWidget(title, 1)
        self.refresh_button = QPushButton("Refresh team")
        self.refresh_button.setObjectName("SecondaryButton")
        self.refresh_button.setToolTip(
            "Refresh the coordinator, resource capacity and sub-agent assignments")
        self.refresh_button.clicked.connect(self.refresh)
        head.addWidget(self.refresh_button)
        self.recover_button = QPushButton("Recover interrupted")
        self.recover_button.setObjectName("SecondaryButton")
        self.recover_button.setToolTip(
            "Requeue sub-agent assignments left running by an interrupted session")
        self.recover_button.clicked.connect(self._recover)
        head.addWidget(self.recover_button)
        outer.addLayout(head)

        self.coordinator_label = QLabel("Coordinator: not running")
        self.coordinator_label.setObjectName("SettingLabel")
        self.coordinator_label.setWordWrap(True)
        outer.addWidget(self.coordinator_label)

        self.capacity_label = QLabel("Capacity: awaiting first run")
        self.capacity_label.setObjectName("Muted")
        self.capacity_label.setWordWrap(True)
        outer.addWidget(self.capacity_label)

        self.summary_label = QLabel("No sub-agent assignments yet.")
        self.summary_label.setObjectName("Muted")
        self.summary_label.setWordWrap(True)
        outer.addWidget(self.summary_label)

        self.assignments_host = QWidget()
        self.assignments_layout = QVBoxLayout(self.assignments_host)
        self.assignments_layout.setContentsMargins(0, 0, 0, 0)
        self.assignments_layout.setSpacing(4)
        outer.addWidget(self.assignments_host)

        self.evidence_label = QLabel("")
        self.evidence_label.setObjectName("SettingNote")
        self.evidence_label.setWordWrap(True)
        outer.addWidget(self.evidence_label)
        self.refresh()

    # ------------------------------------------------------------------
    def _recover(self) -> None:
        try:
            self._window.recover_subagent_assignments()
        except Exception:
            pass
        self.refresh()

    def _cancel(self, assignment_id: str) -> None:
        try:
            self._window.cancel_subagent_assignment(assignment_id)
        except Exception:
            pass
        self.refresh()

    def refresh(self) -> None:
        window = self._window
        try:
            orchestrator = window._ensure_orchestrator()
        except Exception:
            orchestrator = None
        if orchestrator is None:
            self.coordinator_label.setText("Coordinator: unavailable")
            self.capacity_label.setText(
                "Capacity: the model orchestrator could not be initialised; "
                "no sub-agent work was started.")
            self.summary_label.setText("")
            return
        try:
            snapshot: Dict[str, Any] = orchestrator.team_snapshot()
        except Exception as exc:
            self.coordinator_label.setText("Coordinator: snapshot failed")
            self.summary_label.setText(f"Could not read team state: {exc}")
            return

        coordinator = snapshot.get("coordinator") or {}
        self.coordinator_label.setText(
            "Coordinator: "
            + str(coordinator.get("name") or "Current chat model")
            + f" ({coordinator.get('id', 'unknown')}) \u2014 the coordinator may "
            "also act as a specialist when that model is the best fit.")
        capacity = snapshot.get("capacity") or {}
        evidence = list(capacity.get("evidence") or [])
        self.capacity_label.setText(
            f"Capacity: {capacity.get('effective', '?')} of "
            f"{capacity.get('configured', '?')} configured parallel agent slot(s) "
            f"\u2014 pressure {capacity.get('pressure', 'unknown')}. "
            "Parallel read-only work runs together; overlapping writes and "
            "commands are sequenced."
        )
        counts = snapshot.get("counts") or {}
        self.summary_label.setText(
            f"Assignments: {counts.get('active', 0)} active, "
            f"{counts.get('queued', 0)} queued, "
            f"{counts.get('completed', 0)} completed, "
            f"{counts.get('failed', 0)} failed, "
            f"{counts.get('cancelled', 0)} cancelled."
        )

        _clear_layout(self.assignments_layout)
        active: List[Dict[str, Any]] = list(snapshot.get("active") or [])
        queued: List[Dict[str, Any]] = list(snapshot.get("queued") or [])
        recent: List[Dict[str, Any]] = list(snapshot.get("recent") or [])[:4]
        rows = active + queued + recent
        if not rows:
            empty = QLabel(
                "No sub-agent assignments yet. The chat model can delegate "
                "research, coding, review, testing, planning, documentation or "
                "vision work here with per-task model and resource evidence.")
            empty.setObjectName("Muted")
            empty.setWordWrap(True)
            self.assignments_layout.addWidget(empty)
        for item in rows:
            self.assignments_layout.addWidget(self._assignment_row(item))

        notes = list(evidence)
        if snapshot.get("ram_available_mib") is not None:
            notes.append(
                f"Available RAM at last measurement: {snapshot['ram_available_mib']} MiB.")
        self.evidence_label.setText("\n".join("• " + str(n) for n in notes[:4]))

    def _assignment_row(self, item: Dict[str, Any]) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 2, 0, 2)
        line.setSpacing(8)
        status = str(item.get("status") or "queued")
        role = str(item.get("role") or "general")
        label = QLabel(f"{role.title()} \u00b7 {status.upper()}")
        label.setObjectName("SettingLabel")
        label.setMinimumWidth(150)
        line.addWidget(label)
        detail = QLabel(self._detail_text(item))
        detail.setObjectName("Muted")
        detail.setWordWrap(True)
        detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        line.addWidget(detail, 1)
        if status in {"queued", "running"}:
            cancel = QPushButton("Cancel")
            cancel.setObjectName("SecondaryButton")
            cancel.setToolTip(f"Cancel sub-agent assignment {item.get('id', '')}")
            cancel.clicked.connect(
                lambda _checked=False, aid=str(item.get("id", "")): self._cancel(aid))
            line.addWidget(cancel)
        return row

    @staticmethod
    def _detail_text(item: Dict[str, Any]) -> str:
        bits: List[str] = []
        model = str(item.get("model_name") or "(no model)")
        preflight = str(item.get("preflight_classification") or "UNKNOWN")
        bits.append(f"Model: {model} [{preflight}]")
        goal = " ".join(str(item.get("goal") or "").split())
        if goal:
            bits.append(goal[:110] + ("…" if len(goal) > 110 else ""))
        if item.get("error"):
            bits.append(f"Error: {str(item['error'])[:120]}")
        elif item.get("queue_reason"):
            bits.append(f"Queued: {str(item['queue_reason'])[:120]}")
        elapsed = item.get("elapsed_seconds")
        if elapsed is not None:
            bits.append(f"{elapsed}s")
        checkpoint = item.get("checkpoint") or {}
        if checkpoint.get("step"):
            bits.append(f"checkpoint: {str(checkpoint['step'])[:60]}")
        if item.get("recovered"):
            bits.append("recovered")
        return " • ".join(bits)
