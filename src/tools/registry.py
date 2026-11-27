from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class ToolRegistry:
    """
    ForgeAI project-aware tool registry.

    Tools registered here are available to the Agent.
    All file/terminal operations are sandboxed to project_path.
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
        "web_search":  "Search the web (Wikipedia + DuckDuckGo). Input: {query}",
        "image_generate": "Generate an image through a configured local/cloud image backend. Input: {prompt, preset?, provider?}",
        "desktop_operator": "Operate any visible Windows app: discover installed apps, launch by name, manage windows (focus/maximize/minimize/close/move/resize), click, drag, scroll, type Unicode text, press any key or hotkey, screenshot, clipboard, wait, run Blender Python scripts, and drive Chrome/Edge browsers (navigate, click, type, evaluate JS, screenshot, tabs) via the DevTools protocol. Inspect visible windows first and target exactly one returned title. Never use terminals, credential prompts, or security apps.",
        "system":         "Interact with the device: sysinfo (OS/CPU/RAM/disk), processes (top list), process_info {pid}, terminate {pid} (non-critical PIDs only), notify {text} (attention beep + receipt).",
        "request_mode_switch": "Request a mode switch (Ask/Plan/Build/Review). Input: {mode}",
        "request_user_input": "Ask the user a question. Input: {question}",
        "request_mode_switch": "Request a mode switch (Ask/Plan/Build/Review). Input: {mode}",
        "request_user_input": "Ask the user a question. Input: {question}",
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
        "web_search":       {"version": "1.0", "requires": ["network"], "permission": "read",
                             "limitations": "Public sources only; may be unavailable offline."},
        "image_generate":   {"version": "1.0", "requires": ["image-provider"], "permission": "write",
                             "limitations": "Needs an explicitly configured provider."},
        "desktop_operator": {"version": "2.0", "requires": ["windows", "setting-enabled"], "permission": "control",
                             "limitations": "One visible window at a time; terminals/credentials/security apps refused."},
        "system":           {"version": "1.0", "requires": ["windows"], "permission": "read/control",
                             "limitations": "terminate refuses system PIDs and critical Windows processes; needs an exact PID."},
        "request_mode_switch": {"version": "1.0", "requires": [], "permission": "execute",
                             "limitations": "Switches agent mode; requires user confirmation."},
        "request_user_input": {"version": "1.0", "requires": [], "permission": "execute",
                             "limitations": "Asks user a question; blocks until answered."},
    }

    def __init__(self, project_path=None, desktop_operator_enabled: bool = False, *args, **kwargs):
        self.project_path = (
            Path(project_path).resolve() if project_path else Path.cwd().resolve()
        )
        self._tools: Dict[str, Any] = {}
        self.desktop_operator_enabled = bool(desktop_operator_enabled)
        # Tool health monitoring: name → {runs, failures, last_error}.
        self._health: Dict[str, Dict[str, Any]] = {}
        self._register_tools()

    def _register_tools(self):
        try:
            from src.tools.file_ops import FileReadTool
            self._tools["read_file"] = FileReadTool()
        except Exception:
            self._tools["read_file"] = None

        try:
            from src.tools.file_ops import FileWriteTool
            self._tools["write_file"] = FileWriteTool()
        except Exception:
            self._tools["write_file"] = None

        try:
            from src.tools.file_ops import FileCreateTool
            self._tools["create_file"] = FileCreateTool()
        except Exception:
            self._tools["create_file"] = None

        try:
            from src.tools.file_ops import FileEditTool
            self._tools["edit_file"] = FileEditTool()
        except Exception:
            self._tools["edit_file"] = None

        # list_files is registry-owned
        self._tools["list_files"] = self

        try:
            from src.tools.terminal import TerminalTool
            self._tools["terminal"] = TerminalTool()
        except Exception:
            self._tools["terminal"] = None

        try:
            from src.tools.test_runner import TestRunnerTool
            self._tools["test_runner"] = TestRunnerTool()
        except Exception:
            self._tools["test_runner"] = None

        try:
            from src.tools.linter import LinterTool
            self._tools["linter"] = LinterTool()
        except Exception:
            self._tools["linter"] = None

        try:
            from src.tools.git import GitTool
            self._tools["git"] = GitTool()
        except Exception:
            self._tools["git"] = None

        try:
            from src.tools.web_search import WebSearchTool
            web = WebSearchTool()
            self._tools["search"] = web
            self._tools["web_search"] = web
        except Exception:
            self._tools["search"] = None
            self._tools["web_search"] = None

        try:
            from src.tools.image_generation import ImageGenerationTool
            self._tools["image_generate"] = ImageGenerationTool()
        except Exception:
            self._tools["image_generate"] = None

        try:
            from src.tools.desktop_operator import DesktopOperatorTool
            self._tools["desktop_operator"] = DesktopOperatorTool(self.desktop_operator_enabled)
        except Exception:
            self._tools["desktop_operator"] = None

        try:
            from src.tools.system_tool import SystemTool
            from src.tools.request_mode_switch_tool import RequestModeSwitchTool
            from src.tools.request_user_input_tool import RequestUserInputTool
            self._tools["system"] = SystemTool()
            self._tools["request_mode_switch"] = RequestModeSwitchTool()
            self._tools["request_user_input"] = RequestUserInputTool()
        except Exception:
            self._tools["system"] = None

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
            }
        return {
            n: {
                "description": self.TOOL_DESCRIPTIONS.get(n, ""),
                "type": type(t).__name__ if t else None,
                "available": t is not None,
            }
            for n, t in self._tools.items()
        }

    def _safe_path(self, relative_path: str) -> Path:
        root = self.project_path
        target = (root / relative_path).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            raise ValueError("Path escapes the ForgeAI project directory")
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

    def execute(self, name: str, *args, **kwargs) -> Dict:
        if name == "list_files":
            inputs = kwargs.get("inputs") or (args[0] if args else {})
            if not isinstance(inputs, dict):
                inputs = {}
            try:
                return self._list_files(inputs)
            except Exception as exc:
                return {"success": False, "error": str(exc)}

        tool = self._tools.get(name)
        if tool is None:
            return {"success": False, "error": f"Tool not available: {name}"}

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
            return {"success": False, "error": f"{name} inputs must be a dict"}
        if project_path is None:
            project_path = str(self.project_path)

        try:
            result = tool.execute(project_id, inputs, project_path)
            self._record_health(name, bool((result or {}).get("success", True)), "")
            return result
        except Exception as exc:
            # Retry once on transient failure
            try:
                result = tool.execute(project_id, inputs, project_path)
                self._record_health(name, bool((result or {}).get("success", True)), "")
                return result
            except Exception as exc2:
                self._record_health(name, False, str(exc2))
                return {"success": False, "error": f"{type(exc2).__name__}: {exc2}"}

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
            tools.append(meta)
        return {"tools": tools, "count": len(tools),
                "available": sum(1 for t in tools if t["available"])}
