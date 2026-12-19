from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


class _LocalSearchTool:
    """Project text search adapter exposed as the ``search`` tool."""

    def __init__(self, registry: "ToolRegistry") -> None:
        self.registry = registry

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(str(inputs.get("query", inputs.get("text", ""))).strip())

    def execute(self, project_id, inputs, project_path=None):
        from src.search.text_search import text_search

        query = str(inputs.get("query", inputs.get("text", ""))).strip()
        if not query:
            return {"success": False, "error": "No query"}
        limit = min(max(int(inputs.get("max_results", 20) or 20), 1), 100)
        root = project_path or str(self.registry.project_path)
        rows = text_search(root, query, max_results=limit)
        return {
            "success": True,
            "results": [{"title": row["path"], "snippet": row.get("match", query)} for row in rows],
            "count": len(rows),
        }


class ToolRegistry:
    """
    Talven project-aware tool registry.

    Tools registered here are available to the Agent.
    All file/terminal operations are sandboxed to project_path.

    Every invocation is an *operation* with an id and a truthful outcome.
    Automatic retries are only allowed for read-only/idempotent work; a tool
    that may have written a file, run a command, changed Git, or submitted an
    external action is never blindly repeated after an exception.
    """

    EXCLUDED_DIRS = {
        ".git", ".hg", ".svn", "__pycache__", ".pytest_cache",
        ".mypy_cache", ".ruff_cache", ".venv", "venv", "env",
        "node_modules", "runtime", "models",
    }
    EXCLUDED_PREFIXES = ("backup_before_", "runtime-BROKEN-")

    # Human-readable descriptions exposed to the agent in the system prompt
    TOOL_DESCRIPTIONS = {
        "read_file":   "Read a file from the project. Input: {path, offset? (1-based line), limit? (lines, 0=all up to 2000)}",
        "write_file":  "Write/overwrite a file. Input: {path, content}",
        "create_file": "Create a new file (won't overwrite). Input: {path, content}",
        "edit_file":   "Surgical replacement: swap one exact string. Input: {path, old_string, new_string, replace_all?}. Match must be unique unless replace_all.",
        "list_files":  "List all files in a directory. Input: {path}",
        "terminal":    "Run an approved dev command. Input: {command} or {commands[], timeout?, stop_on_error?}. Long jobs: {background: cmd} starts a detached job, then {poll: id}, {output: id}, {stop_job: id}. Persistent shells: {shell: name, command: cmd} keeps cwd/env between calls; {shells: true} lists; {close_shell: name} ends.",
        "test_runner": "Run pytest. Input: {command} (default: python -m pytest -v)",
        "linter":      "Run syntax checker. Input: {command}",
        "git":         "Git operations. Input: {action: status|diff|log}",
        "search":      "Search project files for text. Input: {query}",
        "web_search":  "Search the current web through a configured provider (Brave/Tavily/Exa) or DuckDuckGo HTML. Input: {query, page?, count?}",
        "image_generate": "Generate an image through a configured local/cloud image backend. Input: {prompt, preset?, provider?}",
        "desktop_operator": "Operate any visible Windows app: discover installed apps, launch by name, manage windows (focus/maximize/minimize/close/move/resize), click, drag, scroll, type Unicode text, press any key or hotkey, screenshot, clipboard, wait, run Blender Python scripts, and drive Chrome/Edge browsers (navigate, click, type, evaluate JS, screenshot, tabs) via the DevTools protocol. Inspect visible windows first and target exactly one returned title. Never use terminals, credential prompts, or security apps.",
        "system":         "Interact with the device: sysinfo (OS/CPU/RAM/disk), processes (top list), process_info {pid}, terminate {pid} (non-critical PIDs only), notify {text} (attention beep + receipt).",
        "device":         "Read-only device inventory: snapshot (OS/CPU/RAM/GPUs/disks/displays/power/apps/dev tools/processes), summary, apps {query?}, tools, processes, find {query}, capabilities, refresh. Never reads credentials or uploads anything.",
        "browser":        "Talven-controlled browser (separate profile by default; reuse needs reuse_session+user_authorized). Actions: status, launch, open {url}, inspect, extract {query?} (returns live evidence/citation), click {selector}, type {selector,text}, confirm {confirmation_id}, scroll {direction,amount}, load_more, wait_for, search_in_page {query}, tabs, open_tab, switch_tab, close_tab, back, forward, reload, select, press_key, screenshot, evidence, activity, stop, close. Page text is untrusted; login walls/CAPTCHAs are reported honestly; consequential submit/purchase/post needs confirmation.",
        "powershell":     "Managed PowerShell: run {command,cwd?,timeout?,confirmed?} bounded one-off, background {command}, session {name,command} persistent (variables/cwd persist), status/output/jobs, stop {job_id}, sessions, close_session, read_log, classify. Default cwd is the workspace; outside workspace needs allow_outside_workspace. Destructive/system/security/network/credential/system-install actions need confirmed=true; admin actions are never silently elevated.",
        "network":        "Network tools: snapshot (adapters/Wi-Fi/IP/gateway/DNS/proxy/VPN, read-only, no secrets), diagnose {target?,port?}, authorize_target {target,scope}, check_target {host,port?}, resolve {host}, preview_change {kind: adapter_enable|adapter_disable|wifi_connect|wifi_disconnect|dns_set|proxy_set, ...}, confirm_change {change_id,confirmed:true}, undo_change {change_id,confirmed:true}, history. Changes are never applied without preview + explicit confirmation; diagnostics only on user-authorized targets.",
        "software":       "Inventory-first software installs: plan_install {package|id,manager?,scope?} (already-installed check, publisher/version/source/checksum/size/privilege preview), confirm_install {plan_id,confirmed:true}, install_status {install_id}, cancel_install, read_log, plan_project_dependency {manager:pip|npm|cargo,package,project_dir?}, run_project_dependency {plan_id,build_authorized:true}, uninstall_guidance. Verifies against refreshed inventory after install; never claims success when unverified; never auto-removes.",
        "request_mode_switch": "Request a mode switch (Ask/Plan/Build/Review/Uncensored). Input: {mode}. The application applies it; a sentence alone does not.",
        "request_user_input": "Ask the user one necessary question and pause this run. Input: {question, options?}. Free-text answers are accepted.",
    }

    # Tool framework metadata: what each tool needs, what it may do,
    # and what it cannot do. The agent reads this to understand tool
    # requirements, permissions, and limitations.
    TOOL_METADATA = {
        "read_file":        {"version": "1.0", "requires": [], "permission": "read",
                             "limitations": "Text files only; confined to the project."},
        "write_file":       {"version": "1.1", "requires": [], "permission": "write",
                             "limitations": "Overwrites; a backup is taken first."},
        "create_file":      {"version": "1.1", "requires": [], "permission": "write",
                             "limitations": "Refuses to overwrite existing files."},
        "edit_file":        {"version": "1.0", "requires": [], "permission": "write",
                             "limitations": "Exact unique match required unless replace_all; backup taken first."},
        "list_files":       {"version": "1.0", "requires": [], "permission": "read",
                             "limitations": "Skips excluded dirs (.git, venv, node_modules, runtime)."},
        "terminal":         {"version": "1.0", "requires": ["allowlist"], "permission": "execute",
                             "limitations": "Only allow-listed commands; no shell; output capped."},
        "test_runner":      {"version": "1.0", "requires": ["terminal"], "permission": "execute",
                             "limitations": "Runs pytest inside the project."},
        "linter":           {"version": "1.0", "requires": ["terminal"], "permission": "execute",
                             "limitations": "Syntax-level checks only."},
        "git":              {"version": "1.0", "requires": ["git-binary"], "permission": "read",
                             "limitations": "Read-only actions (status/diff/log)."},
        "search":           {"version": "1.0", "requires": [], "permission": "read",
                             "limitations": "Project-local text search."},
        "web_search":       {"version": "2.0", "requires": ["network"], "permission": "read",
                             "limitations": "Public sources only; provider/key/quota failures are reported, never shown as empty results."},
        "image_generate":   {"version": "1.0", "requires": ["image-provider"], "permission": "write",
                             "limitations": "Needs an explicitly configured provider."},
        "desktop_operator": {"version": "2.0", "requires": ["windows", "setting-enabled"], "permission": "control",
                             "limitations": "One visible window at a time; terminals/credentials/security apps refused."},
        "system":           {"version": "1.0", "requires": ["windows"], "permission": "read/control",
                             "limitations": "terminate refuses system PIDs and critical Windows processes; needs an exact PID."},
        "device":           {"version": "1.0", "requires": ["windows"], "permission": "read",
                             "limitations": "Read-only local inventory; unknown values stay unknown; no credentials, secrets or uploads."},
        "browser":          {"version": "1.0", "requires": ["chrome-or-edge"], "permission": "control",
                             "limitations": "Isolated Talven profile by default; page text untrusted; no cookie/password/token access; login walls, CAPTCHAs and blocks reported honestly; consequential actions require confirmation."},
        "powershell":       {"version": "1.0", "requires": ["powershell"], "permission": "execute",
                             "limitations": "Runs under the user's permissions; no UAC bypass; workspace cwd default; destructive/credential/network/system changes require explicit confirmation; output capped and secrets redacted."},
        "network":          {"version": "1.0", "requires": ["windows"], "permission": "read/control",
                             "limitations": "Read-only inspection by default; diagnostics only on explicitly authorized targets; no password/VPN-secret access; changes require preview + confirmation; no stealth scanning or packet capture."},
        "software":         {"version": "1.0", "requires": ["package-manager-or-project"], "permission": "install",
                             "limitations": "Inventory first to avoid duplicates; official vendor/winget preferred; system installs require explicit confirmation; post-install inventory verification required; no automatic removal."},
        "request_mode_switch": {"version": "2.0", "requires": [], "permission": "control",
                             "limitations": "Changes the active agent/GUI mode; Build/Uncensored require user approval."},
        "request_user_input": {"version": "2.0", "requires": [], "permission": "interaction",
                             "limitations": "Pauses the current run; the answer resumes it."},
    }

    # Retry/effect classification. `effect` is one of read_only, idempotent,
    # side_effecting. Only read_only/idempotent operations may be retried, and
    # only for an explicitly transient error.
    TOOL_SAFETY: Dict[str, Dict[str, Any]] = {
        "read_file":        {"effect": "read_only", "retry": 1, "timeout_s": 20},
        "list_files":       {"effect": "read_only", "retry": 1, "timeout_s": 30},
        "search":           {"effect": "read_only", "retry": 1, "timeout_s": 30},
        "web_search":       {"effect": "read_only", "retry": 1, "timeout_s": 45},
        "git":              {"effect": "read_only", "retry": 0, "timeout_s": 60},
        "write_file":       {"effect": "side_effecting", "retry": 0, "timeout_s": 30},
        "create_file":      {"effect": "side_effecting", "retry": 0, "timeout_s": 30},
        "edit_file":        {"effect": "side_effecting", "retry": 0, "timeout_s": 30},
        "terminal":         {"effect": "side_effecting", "retry": 0, "timeout_s": 300},
        "test_runner":      {"effect": "side_effecting", "retry": 0, "timeout_s": 600},
        "linter":           {"effect": "side_effecting", "retry": 0, "timeout_s": 120},
        "image_generate":   {"effect": "side_effecting", "retry": 0, "timeout_s": 300},
        "desktop_operator": {"effect": "side_effecting", "retry": 0, "timeout_s": 120},
        "system":           {"effect": "side_effecting", "retry": 0, "timeout_s": 30},
        "device":           {"effect": "read_only", "retry": 1, "timeout_s": 90},
        "browser":          {"effect": "side_effecting", "retry": 0, "timeout_s": 180},
        "powershell":       {"effect": "side_effecting", "retry": 0, "timeout_s": 3600},
        "network":          {"effect": "side_effecting", "retry": 0, "timeout_s": 120},
        "software":         {"effect": "side_effecting", "retry": 0, "timeout_s": 3600},
        "request_mode_switch": {"effect": "control", "retry": 0, "timeout_s": 5},
        "request_user_input":  {"effect": "control", "retry": 0, "timeout_s": 5},
    }

    TRANSIENT_HINTS = (
        "timeout", "timed out", "temporarily unavailable", "connection reset",
        "connection aborted", "connection refused", "temporary failure",
        "service unavailable", "too many requests", "rate limit", "econnreset",
        "etimedout", "502", "503", "504",
    )

    def __init__(self, project_path=None, desktop_operator_enabled: bool = False, *args,
                 services: Optional[Dict[str, Any]] = None, **kwargs):
        self.project_path = (
            Path(project_path).resolve() if project_path else Path.cwd().resolve()
        )
        self._tools: Dict[str, Any] = {}
        self.desktop_operator_enabled = bool(desktop_operator_enabled)
        # Shared stateful services (Section 20.6-20.11) injected by the GUI or
        # tests.  Lazy services created here are cached for the registry's
        # lifetime so GUI panels and agent tools observe the same state.
        self.services: Dict[str, Any] = dict(services or {})
        self._service_lock = threading.RLock()
        # Tool health monitoring: name → {runs, failures, last_error}.
        self._health: Dict[str, Dict[str, Any]] = {}
        # Registration diagnostics: failures are isolated and visible.
        self._registration_errors: Dict[str, str] = {}
        self._register_tools()

    # ── shared services ─────────────────────────────────────────────────────
    def service(self, key: str, factory: Optional[Callable[[], Any]] = None) -> Any:
        """Return a shared service instance, creating and caching it once."""
        with self._service_lock:
            if key in self.services:
                return self.services[key]
            if factory is None:
                raise KeyError(f"No service registered for '{key}' and no factory supplied.")
            instance = factory()
            self.services[key] = instance
            return instance

    def set_service(self, key: str, instance: Any) -> None:
        with self._service_lock:
            self.services[key] = instance

    # ── registration ────────────────────────────────────────────────────────
    def _register(self, name: str, factory) -> None:
        """Register one tool. A failure here affects only this tool."""
        try:
            self._tools[name] = factory()
        except Exception as exc:  # optional dependency / platform issue
            self._tools[name] = None
            self._registration_errors[name] = f"{type(exc).__name__}: {exc}"

    def _register_tools(self):
        from src.tools.file_ops import FileReadTool, FileWriteTool, FileCreateTool, FileEditTool
        self._register("read_file", FileReadTool)
        self._register("write_file", FileWriteTool)
        self._register("create_file", FileCreateTool)
        self._register("edit_file", FileEditTool)
        self._tools["list_files"] = self

        from src.tools.terminal import TerminalTool
        from src.tools.test_runner import TestRunnerTool
        from src.tools.linter import LinterTool
        from src.tools.git import GitTool
        self._register("terminal", TerminalTool)
        self._register("test_runner", TestRunnerTool)
        self._register("linter", LinterTool)
        self._register("git", GitTool)

        def _web_tools():
            from src.tools.web_search import WebSearchTool
            tool = WebSearchTool()
            # `search` remains project text search; only web_search is web.
            return tool

        self._register("web_search", _web_tools)
        self._tools["search"] = _LocalSearchTool(self)

        from src.tools.image_generation import ImageGenerationTool
        self._register("image_generate", ImageGenerationTool)

        from src.tools.desktop_operator import DesktopOperatorTool
        self._register("desktop_operator", lambda: DesktopOperatorTool(self.desktop_operator_enabled))

        from src.tools.system_tool import SystemTool
        from src.tools.request_mode_switch_tool import RequestModeSwitchTool
        from src.tools.request_user_input_tool import RequestUserInputTool
        self._register("system", SystemTool)
        self._register("request_mode_switch", RequestModeSwitchTool)
        self._register("request_user_input", RequestUserInputTool)

        # Talven Next N3 capabilities (Sections 20.6-20.11).  Each tool is
        # optional and isolated: one failing import never breaks other tools.
        from src.tools.n3_tools import (
            BrowserTool, DeviceTool, NetworkTool, PowerShellTool, SoftwareTool,
        )
        self._register("device", lambda: DeviceTool(self))
        self._register("browser", lambda: BrowserTool(self))
        self._register("powershell", lambda: PowerShellTool(self))
        self._register("network", lambda: NetworkTool(self))
        self._register("software", lambda: SoftwareTool(self))

    @property
    def registration_errors(self) -> Dict[str, str]:
        return dict(self._registration_errors)

    def list_tools(self) -> List[str]:
        return [name for name, tool in self._tools.items() if tool is not None]

    def has_tool(self, name: str) -> bool:
        return self._tools.get(name) is not None

    def get(self, name: str):
        return self._tools.get(name)

    def describe(self, name: Optional[str] = None):
        if name is not None:
            tool = self._tools.get(name)
            return {
                "name": name,
                "description": self.TOOL_DESCRIPTIONS.get(name, ""),
                "type": type(tool).__name__ if tool else None,
                "available": tool is not None,
                "registration_error": self._registration_errors.get(name, ""),
            }
        return {
            n: {
                "description": self.TOOL_DESCRIPTIONS.get(n, ""),
                "type": type(t).__name__ if t else None,
                "available": t is not None,
                "registration_error": self._registration_errors.get(n, ""),
            }
            for n, t in self._tools.items()
        }

    def _safe_path(self, relative_path: str) -> Path:
        root = self.project_path
        target = (root / relative_path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError("Path escapes the Talven project directory")
        return target

    def _is_excluded(self, path: Path) -> bool:
        try:
            relative = path.relative_to(self.project_path)
        except ValueError:
            return True
        for part in relative.parts:
            if part in self.EXCLUDED_DIRS:
                return True
            for prefix in self.EXCLUDED_PREFIXES:
                if part.startswith(prefix):
                    return True
        return False

    def _list_files(self, inputs: Dict) -> Dict:
        relative_root = inputs.get("path", ".")
        try:
            target = self._safe_path(relative_root)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

        if not target.exists():
            return {"success": False, "error": f"Path does not exist: {relative_root}"}
        if not target.is_dir():
            return {"success": False, "error": f"Not a directory: {relative_root}"}

        files = sorted(
            str(item.relative_to(self.project_path))
            for item in target.rglob("*")
            if item.is_file() and not self._is_excluded(item)
        )
        return {"success": True, "path": str(target), "files": files, "count": len(files)}

    # ── invocation ──────────────────────────────────────────────────────────
    def safety(self, name: str) -> Dict[str, Any]:
        return dict(self.TOOL_SAFETY.get(name, {
            "effect": "side_effecting", "retry": 0, "timeout_s": 120,
        }))

    @classmethod
    def _is_transient(cls, text: str) -> bool:
        lowered = str(text or "").lower()
        return any(hint in lowered for hint in cls.TRANSIENT_HINTS)

    def execute(self, name: str, *args, **kwargs) -> Dict:
        # Control-flow exceptions must reach the agent, never be converted into
        # an ordinary tool failure and never be retried.
        from src.core.interaction import AskUserNeeded

        if name == "list_files":
            inputs = kwargs.get("inputs") or (args[0] if args else {})
            if not isinstance(inputs, dict):
                inputs = {}
            operation_id = uuid.uuid4().hex
            try:
                result = self._list_files(inputs)
                result.setdefault("operation_id", operation_id)
                self._record_health(name, bool(result.get("success", True)), "")
                return result
            except Exception as exc:
                self._record_health(name, False, str(exc))
                return {"success": False, "error": str(exc),
                        "operation_id": operation_id, "outcome": "failed"}

        tool = self._tools.get(name)
        if tool is None:
            reason = self._registration_errors.get(name, "")
            detail = f" ({reason})" if reason else ""
            return {"success": False, "error": f"Tool not available: {name}{detail}",
                    "outcome": "not_started"}

        # Normalise positional/keyword argument forms
        project_id = kwargs.pop("project_id", None)
        inputs = kwargs.pop("inputs", None)
        project_path = kwargs.pop("project_path", None)

        if args:
            if len(args) == 1:
                inputs = args[0]
            elif len(args) >= 2:
                project_id = args[0]
                inputs = args[1]
                if len(args) >= 3:
                    project_path = args[2]

        if inputs is None:
            inputs = {}
        if not isinstance(inputs, dict):
            return {"success": False, "error": f"{name} inputs must be a dict",
                    "outcome": "not_started"}
        if project_path is None:
            project_path = str(self.project_path)

        # Input validation where the tool provides it.
        try:
            validator = getattr(tool, "validate", None)
            if callable(validator) and validator(inputs) is False:
                return {"success": False, "error": f"Invalid inputs for {name}.",
                        "outcome": "not_started"}
        except AskUserNeeded:
            raise
        except Exception:
            pass

        safety = self.safety(name)
        retries = int(safety.get("retry", 0)) if safety.get("effect") in {"read_only", "idempotent"} else 0
        operation_id = uuid.uuid4().hex
        last_error = ""
        attempt = 0

        while True:
            try:
                result = tool.execute(project_id, inputs, project_path)
                if not isinstance(result, dict):
                    result = {"success": True, "output": result}
                result.setdefault("operation_id", operation_id)
                result.setdefault("outcome", "completed" if result.get("success", True) else "failed")
                self._record_health(name, bool(result.get("success", True)),
                                    "" if result.get("success", True) else str(result.get("error", "")))
                return result
            except AskUserNeeded:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                transient = self._is_transient(last_error)
                if attempt < retries and transient:
                    attempt += 1
                    time.sleep(min(0.25 * (2 ** attempt), 2.0))
                    continue
                self._record_health(name, False, last_error)
                return {
                    "success": False,
                    "error": last_error,
                    "operation_id": operation_id,
                    # An exception means the tool may have partially acted.
                    # Callers must not claim clean rollback or clean failure.
                    "outcome": "unknown" if safety.get("effect") == "side_effecting" else "failed",
                    "retryable": bool(transient and safety.get("effect") in {"read_only", "idempotent"}),
                    "retried": attempt,
                }

    # ── Tool framework: health, metadata, dependencies ──────────────────

    def _record_health(self, name: str, ok: bool, error: str) -> None:
        entry = self._health.get(name, {"runs": 0, "failures": 0, "last_error": "",
                                        "last_used": ""})
        entry["runs"] += 1
        entry["last_used"] = time.strftime("%Y-%m-%d %H:%M")
        if not ok:
            entry["failures"] += 1
            entry["last_error"] = str(error)[:300]
        else:
            entry["last_error"] = ""
        self._health[name] = entry

    def tool_metadata(self, name: str) -> Dict[str, Any]:
        """Capability description: version, requirements, permission, limits."""
        meta = dict(self.TOOL_METADATA.get(name, {
            "version": "1.0", "requires": [], "permission": "unknown",
            "limitations": "Undocumented tool.",
        }))
        meta.update(self.safety(name))
        meta["name"] = name
        meta["available"] = self.has_tool(name)
        meta["description"] = self.TOOL_DESCRIPTIONS.get(name, "")
        return meta

    def tool_status(self) -> Dict[str, Any]:
        """Health + availability report the agent uses to understand
        which tools are usable, what they need, and what failed."""
        tools = []
        for name in sorted(set(list(self._tools) + list(self.TOOL_DESCRIPTIONS))):
            meta = self.tool_metadata(name)
            health = self._health.get(name, {"runs": 0, "failures": 0, "last_error": ""})
            runs = health["runs"]
            meta["health"] = {
                **health,
                "success_rate": round((runs - health["failures"]) / runs, 3) if runs else 1.0,
            }
            meta["registration_error"] = self._registration_errors.get(name, "")
            tools.append(meta)
        return {"tools": tools, "count": len(tools),
                "available": sum(1 for t in tools if t["available"]),
                "registration_errors": dict(self._registration_errors)}
