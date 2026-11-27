"""Evidence-based local release readiness checks."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from src.core.project_profile import ProjectProfile, ProjectProfiler


@dataclass
class CheckResult:
    name: str
    passed: bool
    output: str = ""
    blocking: bool = True


@dataclass
class ReleaseReport:
    ready: bool
    checks: list[CheckResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ready": self.ready, "checks": [vars(check) for check in self.checks]}


class ReleaseGuardian:
    """Run a small, transparent release gate using discovered project commands."""

    def evaluate(self, project_path: str | Path, profile: ProjectProfile | None = None) -> ReleaseReport:
        root = Path(project_path).resolve(); profile = profile or ProjectProfiler().profile(root)
        checks = [self._git_status(root)]
        for name, command in (("tests", profile.test_command), ("lint", profile.lint_command), ("build", profile.build_command)):
            if command: checks.append(self._run(name, command, root))
        return ReleaseReport(ready=all(item.passed or not item.blocking for item in checks), checks=checks)

    @staticmethod
    def _git_status(root: Path) -> CheckResult:
        try:
            result = subprocess.run(["git", "status", "--short"], cwd=root, capture_output=True, text=True, timeout=15)
            if result.returncode != 0: return CheckResult("git", True, "Not a Git repository; Git check skipped.", blocking=False)
            return CheckResult("git", True, result.stdout.strip() or "Working tree clean.", blocking=False)
        except OSError as exc:
            return CheckResult("git", True, f"Git unavailable: {exc}", blocking=False)

    @staticmethod
    def _run(name: str, command: str, root: Path) -> CheckResult:
        import shlex
        try:
            result = subprocess.run(shlex.split(command, posix=False), cwd=root, capture_output=True, text=True, timeout=180)
            output = ((result.stdout or "") + (result.stderr or ""))[-8000:]
            return CheckResult(name, result.returncode == 0, output)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return CheckResult(name, False, str(exc))
