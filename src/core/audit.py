"""
ForgeAI self-audit system: detect problems before failure occurs.

Checks (all generic — no project-specific assumptions):
- Required files and directories exist
- Core + tool modules import
- Tool registry builds with tools registered
- JSON database files parse (database integrity)
- Memory store shape (memory integrity)
- Storage usage of the data directory
- Configuration problems (missing keys, wrong types)
- Model reachability (when a ping is provided)

Output: health score (0-100), issue list, recommendations.
"""
from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
SRC_DIR = PROJECT_ROOT / "src"

REQUIRED_PATHS = [
    "src/core/agent.py",
    "src/core/task_manager.py",
    "src/tools/registry.py",
    "src/llm/local_llm.py",
    "src/gui/main.py",
    "data/forgeai_settings.json",
]

CORE_MODULES = [
    "src.core.agent",
    "src.core.task_manager",
    "src.core.executor",
    "src.core.startup",
    "src.core.recovery",
    "src.core.audit",
    "src.core.validation",
    "src.core.filesafety",
    "src.core.workflow",
    "src.core.task_decomposition",
    "src.core.developer",
    "src.core.blender_skills",
    "src.core.script_patterns",
    "src.tools.registry",
    "src.tools.file_ops",
    "src.tools.terminal",
    "src.llm.local_llm",
    "src.llm.server_manager",
]

TOOL_MODULES = [
    "src.tools.file_ops",
    "src.tools.terminal",
    "src.tools.git",
    "src.tools.test_runner",
    "src.tools.linter",
    "src.tools.web_search",
    "src.tools.desktop_operator",
    "src.tools.system_tool",
    "src.tools.image_generation",
]

SETTING_TYPES = {
    "theme": str, "accent": str, "font_size": int,
    "stream": bool, "memory_enabled": bool, "allow_tools": bool,
    "temperature": (int, float), "work_mode": str,
    "project_path": str, "response_max_tokens": int,
    "model_repo": str, "server_host": str, "server_port": int,
    "ctx_size": int, "threads": int,
    "desktop_operator_enabled": bool,
}

STORAGE_WARN_MB = 500


@dataclass
class Issue:
    severity: str  # critical | warning | info
    area: str
    message: str
    recommendation: str


@dataclass
class AuditReport:
    score: int
    issues: List[Issue] = field(default_factory=list)
    checks: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def recommendations(self) -> List[str]:
        seen, out = set(), []
        for issue in self.issues:
            if issue.recommendation not in seen:
                seen.add(issue.recommendation)
                out.append(issue.recommendation)
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {
            "score": self.score,
            "issues": [vars(i) for i in self.issues],
            "recommendations": self.recommendations,
            "checks": self.checks,
        }


class SelfAudit:
    """Runs the full audit suite. Optional hooks keep it generic."""

    def __init__(
        self,
        project_root: Optional[Path] = None,
        settings: Optional[Dict[str, Any]] = None,
        model_ping: Optional[Callable[[], tuple]] = None,
        registry_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.root = Path(project_root) if project_root else PROJECT_ROOT
        self.data = self.root / "data"
        self._settings = settings
        self._model_ping = model_ping
        self._registry_factory = registry_factory

    # -- runner ------------------------------------------------------
    def run(self) -> AuditReport:
        issues: List[Issue] = []
        checks: List[Dict[str, Any]] = []
        for check in (
            self._check_required_files,
            self._check_core_modules,
            self._check_tool_modules,
            self._check_registry_builds,
            self._check_database_integrity,
            self._check_memory_integrity,
            self._check_storage,
            self._check_configuration,
            self._check_model,
        ):
            try:
                result = check()
            except Exception as exc:  # a crashing check is itself critical
                result = {
                    "name": getattr(check, "__name__", "check"),
                    "ok": False,
                    "detail": f"Check crashed: {type(exc).__name__}: {exc}",
                    "issues": [Issue("critical", "audit",
                                     f"Audit check crashed: {exc}",
                                     "Inspect the audit module for import errors.")],
                }
            checks.append({"name": result["name"], "ok": result["ok"],
                           "detail": result["detail"]})
            issues.extend(result.get("issues", []))
        score = 100
        for issue in issues:
            score -= {"critical": 20, "warning": 5, "info": 1}[issue.severity]
        return AuditReport(score=max(score, 0), issues=issues, checks=checks)

    # -- individual checks -------------------------------------------
    def _check_required_files(self) -> Dict[str, Any]:
        missing = [p for p in REQUIRED_PATHS if not (self.root / p).exists()]
        issues = [Issue("critical", "files", f"Missing required path: {p}",
                        f"Restore '{p}' from backup or reinstall.") for p in missing]
        return {"name": "required_files", "ok": not missing,
                "detail": "all present" if not missing else f"missing: {missing}",
                "issues": issues}

    def _check_core_modules(self) -> Dict[str, Any]:
        failed = []
        for mod in CORE_MODULES:
            try:
                importlib.import_module(mod)
            except Exception as exc:
                failed.append(f"{mod} ({type(exc).__name__}: {exc})")
        issues = [Issue("critical", "modules", f"Module failed to import: {m}",
                        "Fix the import error before relying on that module.") for m in failed]
        return {"name": "core_modules", "ok": not failed,
                "detail": f"{len(CORE_MODULES) - len(failed)}/{len(CORE_MODULES)} importable",
                "issues": issues}

    def _check_tool_modules(self) -> Dict[str, Any]:
        failed = []
        for mod in TOOL_MODULES:
            try:
                importlib.import_module(mod)
            except Exception as exc:
                failed.append(f"{mod} ({type(exc).__name__})")
        issues = [Issue("warning", "tools", f"Tool module unavailable: {m}",
                        "Reinstall its dependency or disable the tool.") for m in failed]
        return {"name": "tool_modules", "ok": not failed,
                "detail": f"{len(TOOL_MODULES) - len(failed)}/{len(TOOL_MODULES)} importable",
                "issues": issues}

    def _check_registry_builds(self) -> Dict[str, Any]:
        if self._registry_factory is None:
            return {"name": "registry", "ok": True,
                    "detail": "skipped (no factory provided)", "issues": []}
        try:
            registry = self._registry_factory()
            if registry is None:
                # Agent still starting: transient, not a system fault.
                # Warning (not critical) so the score doesn't tank to 80
                # just because Home refreshed a moment too early.
                return {"name": "registry", "ok": True,
                        "detail": "agent still starting; re-checks automatically",
                        "issues": [Issue("warning", "tools",
                                           "Agent was still starting during the audit.",
                                           "Re-run the audit from the Health page.")] }
            tools = registry.list_tools()
            if not tools:
                return {"name": "registry", "ok": False,
                        "detail": "registry built but exposes zero tools",
                        "issues": [Issue("critical", "tools", "Tool registry is empty.",
                                           "Check tool registration for exceptions.")] }
            return {"name": "registry", "ok": True,
                    "detail": f"{len(tools)} tools registered", "issues": []}
        except Exception as exc:
            return {"name": "registry", "ok": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                    "issues": [Issue("critical", "tools", f"Registry failed to build: {exc}",
                                       "Fix the failing tool constructor.")]}

    def _check_database_integrity(self) -> Dict[str, Any]:
        corrupt = []
        checked = 0
        if self.data.exists():
            for path in sorted(self.data.glob("*.json")):
                checked += 1
                try:
                    json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    corrupt.append(path.name)
        issues = [Issue("critical", "database", f"Corrupt JSON store: {n}",
                        f"Restore data/{n} from backup or delete it to regenerate.") for n in corrupt]
        return {"name": "database_integrity", "ok": not corrupt,
                "detail": f"{checked} stores checked" + (f", corrupt: {corrupt}" if corrupt else ""),
                "issues": issues}

    def _check_memory_integrity(self) -> Dict[str, Any]:
        mem_file = self.data / "forgeai_memory.json"
        if not mem_file.exists():
            return {"name": "memory_integrity", "ok": True,
                    "detail": "no memory store yet", "issues": []}
        try:
            data = json.loads(mem_file.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"name": "memory_integrity", "ok": False,
                    "detail": f"unparseable: {exc}",
                    "issues": [Issue("warning", "memory", "Memory store is corrupt.",
                                       "Restore it from backup or reset memory.")]}
        bad = [m for m in data if not isinstance(m, dict) or "text" not in m] \
            if isinstance(data, list) else ["<not a list>"]
        issues = [Issue("warning", "memory", f"{len(bad)} malformed memory entries.",
                        "Prune malformed entries from memory.") ] if bad else []
        return {"name": "memory_integrity", "ok": not bad,
                "detail": f"{len(data) if isinstance(data, list) else 0} entries",
                "issues": issues}

    def _check_storage(self) -> Dict[str, Any]:
        try:
            total = sum(p.stat().st_size for p in self.data.rglob("*") if p.is_file()) \
                if self.data.exists() else 0
        except Exception:
            total = 0
        mb = total / (1024 * 1024)
        if mb > STORAGE_WARN_MB:
            return {"name": "storage", "ok": True,
                    "detail": f"data dir {mb:.1f} MB",
                    "issues": [Issue("warning", "storage",
                                       f"Data directory is large ({mb:.1f} MB).",
                                       "Prune old backups, snapshots, and audit history.")] }
        return {"name": "storage", "ok": True,
                "detail": f"data dir {mb:.1f} MB", "issues": []}

    def _check_configuration(self) -> Dict[str, Any]:
        settings = self._settings
        if settings is None:
            try:
                settings = json.loads(
                    (self.data / "forgeai_settings.json").read_text(encoding="utf-8"))
            except Exception as exc:
                return {"name": "configuration", "ok": False,
                        "detail": f"settings unreadable: {exc}",
                        "issues": [Issue("critical", "config", "Settings file missing or corrupt.",
                                           "Restore data/forgeai_settings.json.")] }
        problems = []
        for key, types in SETTING_TYPES.items():
            if key in settings and not isinstance(settings[key], types):
                problems.append(f"'{key}' should be {types}")
        issues = [Issue("warning", "config", f"Configuration problem: {p}",
                        "Correct the setting via the Settings dialog.") for p in problems]
        return {"name": "configuration", "ok": not problems,
                "detail": "ok" if not problems else "; ".join(problems),
                "issues": issues}

    def _check_model(self) -> Dict[str, Any]:
        if self._model_ping is None:
            return {"name": "model", "ok": True,
                    "detail": "skipped (no ping provided)", "issues": []}
        try:
            ok, detail = self._model_ping()
        except Exception as exc:
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        issues = [] if ok else [Issue("critical", "model", f"Model unreachable: {detail}",
                                        "Start the local model server and retry.")]
        return {"name": "model", "ok": bool(ok), "detail": str(detail), "issues": issues}


def format_report(report: AuditReport) -> str:
    lines = [f"Health Score: {report.score}/100", ""]
    if not report.issues:
        lines.append("No issues found.")
    else:
        lines.append("Issues:")
        for issue in report.issues:
            lines.append(f"- [{issue.severity}] {issue.area}: {issue.message}")
        lines.append("")
        lines.append("Recommendations:")
        for rec in report.recommendations:
            lines.append(f"- {rec}")
    return "\n".join(lines)
