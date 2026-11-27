"""
ForgeAI validation layer: verify before marking complete.

Never assume task success. Every completion claim is checked:
- Expected output files exist under the project.
- Files the run claims to have created are really there.
- Commands the run executed reported success.
- Expected results actually occurred (non-empty response/artifacts).

Produces a structured verdict the agent and mission loop can act on.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List


@dataclass
class ValidationCheck:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class ValidationReport:
    passed: bool
    checks: List[ValidationCheck] = field(default_factory=list)

    def failures(self) -> List[ValidationCheck]:
        return [c for c in self.checks if not c.ok]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": [vars(c) for c in self.checks],
        }


def verify_files_exist(paths: List[str], project_path: Any) -> ValidationCheck:
    """Expected output files must exist inside the project jail."""
    root = Path(project_path).resolve()
    missing = []
    for rel in paths:
        try:
            candidate = (root / str(rel)).resolve()
            if root not in candidate.parents and candidate != root:
                missing.append(f"{rel} (outside project)")
            elif not candidate.is_file():
                # Directories and missing paths both fail: an expected
                # *output file* must be a real file.
                missing.append(str(rel))
        except Exception:
            missing.append(str(rel))
    if missing:
        return ValidationCheck("outputs_exist", False,
                               f"Missing: {', '.join(missing[:5])}")
    return ValidationCheck("outputs_exist", True,
                           f"{len(paths)} file(s) present")


def verify_commands_succeeded(tool_results: List[Dict[str, Any]]) -> ValidationCheck:
    """Every executed command/test/lint step must report success."""
    failures = []
    for entry in tool_results:
        tool = entry.get("tool", "?")
        if tool not in ("terminal", "test_runner", "linter", "run_command"):
            continue
        result = entry.get("result", {}) or {}
        results = result.get("results", [result])
        for item in results:
            if isinstance(item, dict) and item.get("returncode", 0) != 0:
                failures.append(f"{tool} rc={item.get('returncode')}")
                break
        else:
            if result.get("success") is False:
                failures.append(f"{tool} reported failure")
    if failures:
        return ValidationCheck("commands_succeeded", False, "; ".join(failures[:5]))
    return ValidationCheck("commands_succeeded", True, "all executed commands ok")


def verify_results_occurred(response: str, artifacts: List[str],
                            tool_results: List[Dict[str, Any]]) -> ValidationCheck:
    """Something observable must have happened: text, files, or tool use."""
    if (response or "").strip():
        return ValidationCheck("results_occurred", True, "response produced")
    if artifacts:
        return ValidationCheck("results_occurred", True, f"{len(artifacts)} artifact(s)")
    if tool_results:
        return ValidationCheck("results_occurred", True, "tools executed")
    return ValidationCheck("results_occurred", False, "empty response, no artifacts, no tools")


def verify_completion(
    response: str = "",
    artifacts: List[str] | None = None,
    tool_results: List[Dict[str, Any]] | None = None,
    project_path: Any = ".",
    expected_files: List[str] | None = None,
) -> ValidationReport:
    """Full pre-completion gate. Returns a verdict, never raises."""
    artifacts = artifacts or []
    tool_results = tool_results or []
    checks = [
        verify_results_occurred(response, artifacts, tool_results),
        verify_commands_succeeded(tool_results),
    ]
    claimed = list(dict.fromkeys((artifacts or []) + (expected_files or [])))
    if claimed:
        checks.append(verify_files_exist(claimed, project_path))
    else:
        checks.append(ValidationCheck("outputs_exist", True, "no files claimed"))
    passed = all(c.ok for c in checks)
    return ValidationReport(passed=passed, checks=checks)
