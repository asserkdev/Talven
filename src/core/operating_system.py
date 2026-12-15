"""Talven's deterministic operating contract.

This module deliberately contains no model calls.  It gives every turn a
stable lane, every tool invocation a small contract, and every completed tool
an evidence record that can be shown in the UI or saved by an evaluator.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Dict, Iterable, List

from src.core.interaction import FULL_CAPABILITY_MODES


MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
    "quick": {"label": "Quick chat", "context_size": 2048, "threads": 6, "max_tokens": 512},
    "balanced": {"label": "Balanced local", "context_size": 2048, "threads": 8, "max_tokens": 768},
    "coding": {"label": "Local coding", "context_size": 3072, "threads": 8, "max_tokens": 1024},
    "low_ram": {"label": "Low-RAM", "context_size": 1536, "threads": 4, "max_tokens": 512},
}


@dataclass(frozen=True)
class ToolContract:
    name: str
    required: tuple[str, ...] = ()
    permission: str = "read"
    verify: str = "result_success"

    def validate(self, inputs: Any) -> str | None:
        if not isinstance(inputs, dict):
            return f"{self.name} inputs must be an object"
        missing = [key for key in self.required if inputs.get(key) in (None, "")]
        if missing:
            return f"{self.name} requires: {', '.join(missing)}"
        return None


CONTRACTS: Dict[str, ToolContract] = {
    "read_file": ToolContract("read_file", ("path",)),
    "write_file": ToolContract("write_file", ("path", "content"), "write", "file_exists"),
    "create_file": ToolContract("create_file", ("path", "content"), "write", "file_exists"),
    "edit_file": ToolContract("edit_file", ("path", "old_string", "new_string"), "write", "result_success"),
    "search_files": ToolContract("search_files", ("query",)),
    "calculate": ToolContract("calculate", ("expression",)),
    "run_python": ToolContract("run_python", ("code",), "execute"),
    "ask_user": ToolContract("ask_user", ("question",), "interaction"),
}


class OperatingSystem:
    """Classifies work and makes tool behaviour inspectable and testable."""

    def classify(self, request: str, work_mode: str) -> str:
        text = request.casefold()
        if work_mode == "Review":
            return "REVIEW"
        if work_mode == "Plan":
            return "PLAN"
        if work_mode in FULL_CAPABILITY_MODES and any(word in text for word in ("fix", "implement", "write ", "create ", "edit ", "code", "test")):
            return "BUILD"
        if any(word in text for word in ("search", "latest", "research", "look up", "diagnose")):
            return "INVESTIGATE"
        if any(word in text for word in ("status", "task", "goal", "memory", "settings", "tool")):
            return "CONTROL"
        return "CONVERSE"

    def lane_instruction(self, request: str, work_mode: str) -> str:
        lane = self.classify(request, work_mode)
        instructions = {
            "REVIEW": "inspect evidence, identify risks, and do not change files",
            "PLAN": "inspect and propose an ordered plan; do not change files",
            "BUILD": "inspect relevant files, make the smallest correct change, then verify it",
            "INVESTIGATE": "gather evidence first, then state conclusions and uncertainty",
            "CONTROL": "report or update Talven state precisely; do not invent state",
            "CONVERSE": "answer directly and use tools only when they add evidence",
        }
        return f"{lane} — {instructions[lane]}."

    def preflight(self, name: str, inputs: Any, work_mode: str) -> Dict[str, Any] | None:
        contract = CONTRACTS.get(name)
        if contract:
            error = contract.validate(inputs)
            if error:
                return {"success": False, "error": error, "contract": asdict(contract)}
        if work_mode in {"Ask", "Plan", "Review"} and contract and contract.permission in {"write", "execute"}:
            return {"success": False, "error": f"{name} is unavailable in {work_mode} mode. Switch to Build to make changes.", "contract": asdict(contract)}
        return None

    def evidence(self, name: str, result: Dict[str, Any]) -> Dict[str, Any]:
        contract = CONTRACTS.get(name)
        success = bool(result.get("success", False))
        read_back = result.get("verification") if isinstance(result.get("verification"), dict) else {}
        verified = bool(read_back.get("passed", success))
        evidence: Dict[str, Any] = {
            "tool": name,
            "verified": verified,
            "verification": read_back.get("method", "tool reported success" if success else "tool reported failure"),
        }
        if name in {"read_file", "write_file", "create_file", "edit_file"}:
            evidence["path"] = result.get("path") or result.get("file")
        if result.get("error"):
            evidence["error"] = str(result["error"])[:300]
        if contract:
            evidence["permission"] = contract.permission
            evidence["contract"] = asdict(contract)
        return evidence

    @staticmethod
    def profile(name: str) -> Dict[str, Any]:
        return dict(MODEL_PROFILES.get(name, MODEL_PROFILES["balanced"]))

    @staticmethod
    def profiles() -> List[Dict[str, Any]]:
        return [{"id": key, **value} for key, value in MODEL_PROFILES.items()]


def evidence_summary(records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep UI/API evidence small and serialisable."""
    return [dict(record) for record in records][-20:]
