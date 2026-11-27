"""
ForgeAI developer mode: structured system reports from chat or UI.

Commands:
- system_audit        full self-audit (score, issues, recommendations)
- health_check        quick critical-subset health snapshot
- dependency_analysis module graph, load order, tool dependencies
- performance_analysis prompt/latency/memory metrics that are observable locally
- workflow_inspection stored workflows, chains, success rates
- memory_inspection   memory store stats + recent entries
- tool_inspection     available/unavailable tools, requirements, limitations
- error_diagnosis     crash log + failed checkpoints/session, categorized

The console takes a plain context dict (no Agent import) so modules stay
replaceable: settings, project_path, provider ping, registry factory,
task_manager, checkpoints, session_state, workflows, memory file.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

COMMANDS = [
    "system_audit", "health_check", "dependency_analysis",
    "performance_analysis", "workflow_inspection", "memory_inspection",
    "tool_inspection", "error_diagnosis",
]


class DeveloperConsole:
    def __init__(self, ctx: Optional[Dict[str, Any]] = None) -> None:
        self.ctx = dict(ctx or {})

    # -- entry -------------------------------------------------------
    def run(self, command: str) -> Dict[str, Any]:
        command = str(command or "").strip().lower()
        handler = {
            "system_audit": self.system_audit,
            "health_check": self.health_check,
            "dependency_analysis": self.dependency_analysis,
            "performance_analysis": self.performance_analysis,
            "workflow_inspection": self.workflow_inspection,
            "memory_inspection": self.memory_inspection,
            "tool_inspection": self.tool_inspection,
            "error_diagnosis": self.error_diagnosis,
        }.get(command)
        if handler is None:
            return {"command": command, "ok": False,
                    "error": f"Unknown developer command. Available: {', '.join(COMMANDS)}"}
        try:
            return {"command": command, "ok": True, "data": handler()}
        except Exception as exc:
            return {"command": command, "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"}

    # -- commands ----------------------------------------------------
    def system_audit(self) -> Dict[str, Any]:
        from src.core.audit import SelfAudit
        audit = SelfAudit(
            settings=self.ctx.get("settings"),
            model_ping=self.ctx.get("model_ping"),
            registry_factory=self.ctx.get("registry_factory"),
        )
        return audit.run().to_dict()

    def health_check(self) -> Dict[str, Any]:
        from src.core.audit import SelfAudit
        report = SelfAudit(
            settings=self.ctx.get("settings"),
            model_ping=self.ctx.get("model_ping"),
            registry_factory=self.ctx.get("registry_factory"),
        ).run()
        critical = [i for i in report.issues if i.severity == "critical"]
        return {"score": report.score,
                "critical": [vars(i) for i in critical],
                "critical_count": len(critical),
                "warning_count": sum(1 for i in report.issues if i.severity == "warning")}

    def dependency_analysis(self) -> Dict[str, Any]:
        from src.core import startup as startup_mod
        manager = startup_mod.StartupManager()
        for desc in self._default_descriptors():
            try:
                manager.register(desc)
            except Exception:
                pass
        try:
            order = manager.resolve_order()
            graph = {name: list(d.dependencies)
                     for name, d in manager.modules.items()}
            return {"order": order, "graph": graph, "cycles": False}
        except Exception as exc:
            return {"order": [], "graph": {}, "cycles": True, "error": str(exc)}

    def performance_analysis(self) -> Dict[str, Any]:
        from src.core import audit as audit_mod
        data = {"prompt_chars_estimate": 0, "notes": []}
        provider = self.ctx.get("provider")
        if provider is not None:
            data["model"] = getattr(provider, "model_name", "?")
            data["base_url"] = getattr(provider, "base_url", "?")
        checkpoints = self.ctx.get("checkpoints")
        durations: List[float] = []
        try:
            if checkpoints is not None and hasattr(checkpoints, "recent"):
                for cp in checkpoints.recent(limit=20):
                    if isinstance(cp, dict) and cp.get("created") and cp.get("updated"):
                        try:
                            a = time.mktime(time.strptime(cp["created"][:19], "%Y-%m-%dT%H:%M:%S"))
                            b = time.mktime(time.strptime(cp["updated"][:19], "%Y-%m-%dT%H:%M:%S"))
                            if b >= a:
                                durations.append(round(b - a, 1))
                        except Exception:
                            pass
        except Exception:
            pass
        data["recent_task_seconds"] = durations
        if durations:
            ordered = sorted(durations)
            mid = len(ordered) // 2
            median = (ordered[mid - 1] + ordered[mid]) / 2 if len(ordered) % 2 == 0 else ordered[mid]
            data["median_task_seconds"] = round(median, 1)
        try:
            root = Path(audit_mod.PROJECT_ROOT)
            data_files = [p for p in (root / "data").rglob("*") if p.is_file()] \
                if (root / "data").exists() else []
            data["data_files"] = len(data_files)
        except Exception:
            pass
        data["notes"] = [
            "Local 4B models are throughput-bound; smaller prompts answer faster.",
            "KB injection and tool list dominate prompt size; both are capped.",
        ]
        return data

    def workflow_inspection(self) -> Dict[str, Any]:
        store = self.ctx.get("workflows")
        if store is None:
            from src.core.workflow import WorkflowStore
            store = WorkflowStore()
        items = store.list()
        return {"count": len(items),
                "workflows": [{**w,
                               "success_rate": (w["successes"] / w["runs"] if w.get("runs") else 0.0)}
                              for w in items]}

    def memory_inspection(self) -> Dict[str, Any]:
        path = Path(self.ctx.get("memory_file", ""))
        if not path.name:
            from src.core import audit as audit_mod
            path = audit_mod.DATA_DIR / "forgeai_memory.json"
        try:
            entries = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except Exception:
            entries = []
        entries = entries if isinstance(entries, list) else []
        kinds: Dict[str, int] = {}
        for entry in entries:
            if isinstance(entry, dict):
                kind = str(entry.get("kind", "fact"))
                kinds[kind] = kinds.get(kind, 0) + 1
        return {"count": len(entries), "kinds": kinds,
                "recent": [str(e.get("text", ""))[:160] for e in entries[-5:]
                           if isinstance(e, dict)]}

    def tool_inspection(self) -> Dict[str, Any]:
        factory = self.ctx.get("registry_factory")
        if factory is None:
            return {"tools": [], "note": "no registry available"}
        try:
            registry = factory()
        except Exception as exc:
            return {"tools": [], "error": str(exc)}
        out = []
        for name in registry.list_tools():
            try:
                desc = registry.describe(name)
            except Exception:
                desc = ""
            out.append({"name": name, "description": str(desc)[:300],
                        "available": registry.has_tool(name)})
        return {"tools": out, "count": len(out)}

    def error_diagnosis(self) -> Dict[str, Any]:
        from src.core import recovery as recovery_mod
        from src.core.audit import DATA_DIR
        crash_tail: List[str] = []
        try:
            log = DATA_DIR / "crash.log"
            if log.exists():
                crash_tail = log.read_text(encoding="utf-8").splitlines()[-15:]
        except Exception:
            pass
        interrupted = recovery_mod.find_interrupted(
            self.ctx.get("checkpoints"), self.ctx.get("session_state"),
            self.ctx.get("task_manager"))
        return {"crash_log_tail": crash_tail, "interrupted": interrupted}

    # -- helpers -----------------------------------------------------
    def _default_descriptors(self) -> List[Any]:
        from src.core.startup import ModuleDescriptor
        ping = self.ctx.get("model_ping") or (lambda: (True, "no ping configured"))
        factory = self.ctx.get("registry_factory")
        settings = self.ctx.get("settings") or {}

        def check_memory() -> tuple:
            from src.core.audit import DATA_DIR
            mem = DATA_DIR / "forgeai_memory.json"
            if not mem.exists():
                return True, "no memory yet (fresh start)"
            try:
                json.loads(mem.read_text(encoding="utf-8"))
                return True, "memory store parses"
            except Exception as exc:
                return False, f"memory corrupt: {exc}"

        def check_database() -> tuple:
            from src.core.audit import DATA_DIR
            bad = []
            if DATA_DIR.exists():
                for path in DATA_DIR.glob("*.json"):
                    try:
                        json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        bad.append(path.name)
            return (not bad, "all stores parse" if not bad else f"corrupt: {bad}")

        def check_model() -> tuple:
            try:
                return ping()
            except Exception as exc:
                return False, str(exc)

        def check_tools() -> tuple:
            if factory is None:
                return False, "no registry factory"
            try:
                tools = factory().list_tools()
                return (bool(tools), f"{len(tools)} tools")
            except Exception as exc:
                return False, str(exc)

        def check_optional(name: str, module: str) -> tuple:
            try:
                __import__(module)
                return True, "available"
            except Exception:
                return False, f"{name} unavailable"

        return [
            ModuleDescriptor("Memory", [], True, "1.0", check_memory),
            ModuleDescriptor("Database", [], True, "1.0", check_database),
            ModuleDescriptor("Model", [], True, "1.0", check_model),
            ModuleDescriptor("Tools", ["Memory", "Database"], True, "1.0", check_tools),
            ModuleDescriptor("DesktopControl", ["Tools"], False, "1.0",
                             lambda: check_optional("desktop control", "src.tools.desktop_operator")),
            ModuleDescriptor("BrowserAutomation", ["Tools"], False, "1.0",
                             lambda: check_optional("browser automation", "websocket")),
            ModuleDescriptor("ProjectTools", ["Tools"], False, "1.0",
                             lambda: (bool(settings.get("project_path")), "project configured"
                                      if settings.get("project_path") else "no project open")),
        ]


def format_report(result: Dict[str, Any]) -> str:
    """Render a developer report dict as chat-friendly text."""
    if not result.get("ok"):
        return f"Developer report failed: {result.get('error', 'unknown error')}"
    import json as _json
    return f"## Developer report: {result.get('command')}\n```json\n" + \
        _json.dumps(result.get("data", {}), indent=2, ensure_ascii=False)[:4000] + "\n```"
