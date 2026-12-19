"""Agent tool adapters for Talven Next N3 capabilities (Sections 20.6-20.11).

Each adapter is a thin, safe facade over a stateful core service shared with
the GUI through ``ToolRegistry.services``:

* ``device``     — read-only device inventory
* ``browser``    — Talven-controlled browser automation with evidence
* ``powershell`` — managed PowerShell sessions, bounded commands, jobs
* ``network``    — read-only network inspection and confirmed changes
* ``software``   — inventory-first install planning and verified installs
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.core.interaction import AskUserNeeded


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


class _BaseServiceTool:
    service_key = ""

    def __init__(self, registry: Any) -> None:
        self.registry = registry

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return isinstance(inputs, dict)

    def _service(self, factory: Callable[[], Any]) -> Any:
        return self.registry.service(self.service_key, factory)

    def execute(self, project_id, inputs: Dict[str, Any], project_path=None) -> Dict[str, Any]:
        if not isinstance(inputs, dict):
            inputs = {}
        try:
            result = self._dispatch(inputs, project_path)
        except AskUserNeeded:
            raise
        except Exception as exc:  # never crash the agent loop
            return {"success": False, "ok": False, "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict):
            result = {"ok": True, "value": result}
        ok = bool(result.get("ok", result.get("success", True)))
        # Preserve explicit success when a service distinguishes the two
        # (for example "unverified" installs are ok=False/success=False).
        if "ok" in result:
            result["success"] = bool(result.get("success", ok)) and ok
        else:
            result["ok"] = ok
            result.setdefault("success", ok)
        return result

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Device inventory
# ---------------------------------------------------------------------------

class DeviceTool(_BaseServiceTool):
    service_key = "device_inventory"

    def _factory(self) -> Any:
        from src.core.device_inventory import DeviceInventory
        return DeviceInventory()

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        inventory = self._service(self._factory)
        action = str(inputs.get("action") or "snapshot").strip().lower()
        if action in {"snapshot", "inventory", "status", "system"}:
            force = _truthy(inputs.get("force") or inputs.get("refresh"))
            data = inventory.snapshot(force=force)
            sections = inputs.get("sections") or inputs.get("section")
            if isinstance(sections, str):
                sections = [sections]
            if isinstance(sections, (list, tuple)) and sections:
                data = {key: data.get(key) for key in sections if key in data} | {
                    "captured_at": data.get("captured_at"),
                    "stale": data.get("stale"),
                    "from_cache": data.get("from_cache"),
                    "unknown_fields": data.get("unknown_fields"),
                    "privacy_note": data.get("privacy_note"),
                }
            return {"ok": True, "success": True, "status": "ok", "inventory": data,
                    "captured_at": data.get("captured_at"),
                    "stale": data.get("stale"),
                    "privacy_note": data.get("privacy_note")}
        if action in {"summary", "overview"}:
            return {"ok": True, "success": True, "status": "ok", "summary": inventory.summary()}
        if action in {"refresh", "rescan", "recheck"}:
            data = inventory.collect()
            return {"ok": True, "success": True, "status": "ok",
                    "message": "Device inventory refreshed (read-only).",
                    "captured_at": data.get("captured_at"),
                    "summary": inventory.summary()}
        if action in {"apps", "applications", "installed"}:
            data = inventory.snapshot()
            query = str(inputs.get("query") or "").strip().casefold()
            source = str(inputs.get("source") or "").strip().casefold()
            rows = []
            for app in data.get("applications") or []:
                if source and str(app.get("source") or "").casefold() != source:
                    continue
                if query and query not in (str(app.get("name")) + " " + str(app.get("publisher")) + " " + str(app.get("id"))).casefold():
                    continue
                rows.append(app)
            limit = int(inputs.get("limit") or 200)
            return {"ok": True, "success": True, "status": "ok",
                    "applications": rows[:max(1, min(limit, 1000))], "count": len(rows),
                    "captured_at": data.get("captured_at")}
        if action in {"tools", "dev_tools", "runtimes"}:
            data = inventory.snapshot()
            tools = data.get("dev_tools") or {}
            query = str(inputs.get("query") or "").strip().casefold()
            rows = {}
            for key, entry in tools.items():
                if not isinstance(entry, dict):
                    continue
                if query and query not in (key + " " + str(entry.get("name") or "") + " " + str(entry.get("path") or "")).casefold():
                    continue
                rows[key] = entry
            return {"ok": True, "success": True, "status": "ok", "dev_tools": rows,
                    "runtimes": data.get("runtimes") or {},
                    "capabilities": data.get("capabilities") or {},
                    "captured_at": data.get("captured_at")}
        if action in {"processes", "process_list"}:
            data = inventory.snapshot()
            processes = data.get("processes") or {}
            limit = int(inputs.get("limit") or 60)
            items = list(processes.get("items") or [])[:max(1, min(limit, 500))]
            query = str(inputs.get("query") or "").strip().casefold()
            if query:
                items = [p for p in items if query in str(p.get("name", "")).casefold()]
            return {"ok": True, "success": True, "status": "ok", "processes": items,
                    "total": processes.get("total"),
                    "talven_children": processes.get("talven_children") or [],
                    "captured_at": data.get("captured_at")}
        if action in {"find", "find_installed", "lookup"}:
            query = str(inputs.get("query") or inputs.get("name") or "").strip()
            if not query:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a query to search installed applications and tools."}
            matches = inventory.find_installed(query)
            return {"ok": True, "success": True, "status": "ok",
                    "query": query, "matches": matches, "installed": bool(matches)}
        if action in {"capabilities", "capability"}:
            data = inventory.snapshot()
            return {"ok": True, "success": True, "status": "ok",
                    "capabilities": data.get("capabilities") or {},
                    "runtime": data.get("runtime") or {},
                    "unknown_fields": data.get("unknown_fields") or [],
                    "sources": data.get("sources") or {}}
        return {"ok": False, "success": False, "status": "unsupported_action",
                "error": (f"Unknown device action '{action}'. Use snapshot, summary, apps, tools, "
                          "processes, find, refresh or capabilities.")}


# ---------------------------------------------------------------------------
# Browser automation
# ---------------------------------------------------------------------------

class BrowserTool(_BaseServiceTool):
    service_key = "browser"

    def _factory(self) -> Any:
        from src.core.browser_service import BrowserService
        return BrowserService()

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        service = self._service(self._factory)
        action = str(inputs.get("action") or "status").strip().lower()
        if action in {"status", "state"}:
            return {"ok": True, "success": True, "status": "running" if service.is_running() else "closed",
                    "running": service.is_running(), "busy": service.busy(),
                    "session_id": getattr(service, "_session_id", ""),
                    "reuse_session": bool(getattr(service, "_reuse_session", False)),
                    "user_authorized": bool(getattr(service, "_user_authorized", False)),
                    "evidence_count": len(getattr(service, "evidence", []) or []),
                    "pending_confirmations": service.pending_confirmations()}
        if action in {"launch", "start"}:
            return service.launch(
                browser=inputs.get("browser"),
                url=str(inputs.get("url") or "about:blank"),
                reuse_session=_truthy(inputs.get("reuse_session")),
                user_authorized=_truthy(inputs.get("user_authorized")),
                endpoint=inputs.get("endpoint") or inputs.get("port"),
                profile_dir=inputs.get("profile_dir"),
                port=inputs.get("port"),
            )
        if action in {"close", "stop"}:
            if action == "stop":
                return service.stop()
            return service.close()
        if action in {"open", "navigate", "goto"}:
            url = str(inputs.get("url") or "").strip()
            if not url:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a URL to open."}
            return service.open(url, new_tab=_truthy(inputs.get("new_tab")))
        if action == "open_and_extract":
            url = str(inputs.get("url") or "").strip()
            if not url:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a URL to open and extract."}
            return service.open_and_extract(
                url, query=inputs.get("query"),
                max_chars=int(inputs.get("max_chars") or 4000),
                publication_date=inputs.get("publication_date"))
        if action in {"inspect", "read", "page"}:
            return service.inspect(include_html=_truthy(inputs.get("include_html")))
        if action in {"extract", "evidence_extract", "cite"}:
            return service.extract(
                query=inputs.get("query"),
                max_chars=int(inputs.get("max_chars") or 4000),
                publication_date=inputs.get("publication_date"))
        if action in {"click", "click_and_extract"}:
            if action == "click_and_extract":
                return service.click_and_extract(
                    str(inputs.get("selector") or ""),
                    confirmed=_truthy(inputs.get("confirmed")),
                    query=inputs.get("query"))
            return service.click(
                str(inputs.get("selector") or ""),
                confirmed=_truthy(inputs.get("confirmed")),
                confirmation_id=inputs.get("confirmation_id"))
        if action == "confirm":
            confirmation_id = str(inputs.get("confirmation_id") or inputs.get("id") or "")
            if not confirmation_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "A confirmation_id is required."}
            return service.confirm(confirmation_id)
        if action in {"cancel_confirmation", "deny"}:
            return service.cancel_confirmation(str(inputs.get("confirmation_id") or inputs.get("id") or ""))
        if action in {"type", "type_text", "fill"}:
            return service.type_text(
                str(inputs.get("selector") or ""), str(inputs.get("text") or ""),
                submit=_truthy(inputs.get("submit")),
                confirmed=_truthy(inputs.get("confirmed")))
        if action == "scroll":
            return service.scroll(
                direction=str(inputs.get("direction") or "down"),
                amount=int(inputs.get("amount") or 700),
                to=inputs.get("to"))
        if action in {"scroll_horizontal", "scroll_x"}:
            return service.scroll_horizontal(int(inputs.get("amount") or 600), to=inputs.get("to"))
        if action == "load_more":
            return service.load_more(
                selector=inputs.get("selector"),
                max_rounds=int(inputs.get("max_rounds") or 3),
                timeout=float(inputs.get("timeout") or 4.0))
        if action in {"wait_for", "wait"}:
            condition = inputs.get("condition")
            if not isinstance(condition, dict):
                condition = {key: inputs[key] for key in (
                    "selector", "text", "url_changed_from", "min_text_length",
                    "ready_complete", "text_changed_from") if key in inputs}
            return service.wait_for(condition, timeout=float(inputs.get("timeout") or 8.0))
        if action in {"search_in_page", "find_in_page", "find"}:
            return service.in_page_search(str(inputs.get("query") or inputs.get("text") or ""))
        if action in {"tabs", "list_tabs"}:
            return service.list_tabs()
        if action == "open_tab":
            return service.open_tab(str(inputs.get("url") or "about:blank"))
        if action in {"switch_tab", "activate_tab"}:
            return service.switch_tab(str(inputs.get("tab_id") or inputs.get("id") or ""))
        if action == "close_tab":
            return service.close_tab(str(inputs.get("tab_id") or inputs.get("id") or ""))
        if action in {"back", "go_back"}:
            return service.go_back()
        if action in {"forward", "go_forward"}:
            return service.go_forward()
        if action == "reload":
            return service.reload()
        if action == "select":
            return service.select(str(inputs.get("selector") or ""), str(inputs.get("value") or ""))
        if action in {"press_key", "key"}:
            return service.press_key(str(inputs.get("key") or ""))
        if action in {"screenshot", "capture"}:
            return service.screenshot(path=inputs.get("path"))
        if action in {"evidence", "citations", "sources"}:
            from src.core.browser_service import SOURCE_DISTINCTION_NOTE
            return {"ok": True, "success": True, "status": "ok", "citations": service.citations(),
                    "evidence": list(getattr(service, "evidence", []) or []),
                    "source_distinction": SOURCE_DISTINCTION_NOTE}
        if action in {"activity", "activity_log"}:
            return {"ok": True, "success": True, "status": "ok",
                    "activity": service.recent_activity(int(inputs.get("limit") or 30))}
        return {"ok": False, "success": False, "status": "unsupported_action",
                "error": (f"Unknown browser action '{action}'. Use launch, status, open, inspect, "
                          "extract, click, type, confirm, scroll, load_more, wait_for, "
                          "search_in_page, tabs, open_tab, switch_tab, close_tab, back, forward, "
                          "reload, select, press_key, screenshot, evidence, activity, stop or close.")}


# ---------------------------------------------------------------------------
# PowerShell
# ---------------------------------------------------------------------------

class PowerShellTool(_BaseServiceTool):
    service_key = "powershell"

    def _factory(self) -> Any:
        from src.core.powershell_service import PowerShellService
        log_dir = os.environ.get("TALVEN_COMMAND_LOG_DIR", "").strip() or None
        return PowerShellService(workspace=self.registry.project_path, log_dir=log_dir)

    def _configure_from(self, service: Any, inputs: Dict[str, Any], project_path: Optional[str]) -> None:
        if project_path:
            try:
                service.set_workspace(project_path)
            except Exception:
                pass
        allow_outside = inputs.get("allow_outside_workspace")
        if allow_outside is not None:
            service.configure(allow_outside_workspace=_truthy(allow_outside))

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        service = self._service(self._factory)
        action = str(inputs.get("action") or "run").strip().lower()
        if action in {"sessions", "list_sessions"}:
            return {"ok": True, "success": True, "status": "ok", "sessions": service.list_sessions()}
        if action in {"jobs", "recent", "list_jobs"}:
            return {"ok": True, "success": True, "status": "ok",
                    "jobs": service.recent_jobs(int(inputs.get("limit") or 20))}
        if action in {"status", "job_status", "job"}:
            job_id = str(inputs.get("job_id") or inputs.get("id") or "")
            if not job_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide job_id."}
            return service.job_status(job_id)
        if action in {"output", "job_output"}:
            job_id = str(inputs.get("job_id") or inputs.get("id") or "")
            if not job_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide job_id."}
            return service.get_job(job_id)
        if action in {"read_log", "log"}:
            job_id = str(inputs.get("job_id") or inputs.get("id") or "")
            text = service.read_log(job_id)
            return {"ok": bool(text), "success": bool(text), "status": "ok" if text else "not_found",
                    "job_id": job_id, "log": text,
                    "error": "" if text else "No log is available for that job."}
        if action in {"stop", "cancel", "stop_job"}:
            job_id = str(inputs.get("job_id") or inputs.get("id") or "")
            if not job_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide job_id."}
            return service.stop_job(job_id)
        if action in {"close_session", "end_session"}:
            return service.close_session(str(inputs.get("name") or inputs.get("session") or ""))
        if action in {"classify", "risk"}:
            from src.core.powershell_service import classify_command
            command = str(inputs.get("command") or "")
            if not command.strip():
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a command to classify."}
            cwd = str(inputs.get("cwd") or project_path or service.workspace)
            return {"ok": True, "success": True, "status": "ok",
                    "classification": classify_command(command, cwd=cwd, workspace=str(service.workspace))}
        if action in {"run", "command", "execute", "one_off"}:
            self._configure_from(service, inputs, project_path)
            command = str(inputs.get("command") or "")
            if not command.strip():
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a PowerShell command."}
            env = inputs.get("env") if isinstance(inputs.get("env"), dict) else None
            return service.run_command(
                command,
                cwd=inputs.get("cwd"),
                timeout=float(inputs["timeout"]) if inputs.get("timeout") is not None else None,
                confirmed=_truthy(inputs.get("confirmed")),
                allow_outside=_truthy(inputs["allow_outside_workspace"]) if "allow_outside_workspace" in inputs else None,
                env=env,
                background=False,
            )
        if action in {"background", "run_background", "start_job"}:
            self._configure_from(service, inputs, project_path)
            command = str(inputs.get("command") or "")
            if not command.strip():
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a PowerShell command."}
            env = inputs.get("env") if isinstance(inputs.get("env"), dict) else None
            return service.run_command(
                command,
                cwd=inputs.get("cwd"),
                timeout=float(inputs["timeout"]) if inputs.get("timeout") is not None else None,
                confirmed=_truthy(inputs.get("confirmed")),
                allow_outside=_truthy(inputs["allow_outside_workspace"]) if "allow_outside_workspace" in inputs else None,
                env=env,
                background=True,
            )
        if action in {"session", "persistent", "run_in_session"}:
            self._configure_from(service, inputs, project_path)
            command = str(inputs.get("command") or "")
            if not command.strip():
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a PowerShell command."}
            return service.run_persistent(
                str(inputs.get("session") or inputs.get("name") or "default"),
                command,
                cwd=inputs.get("cwd"),
                timeout=float(inputs["timeout"]) if inputs.get("timeout") is not None else None,
                confirmed=_truthy(inputs.get("confirmed")),
                allow_outside=_truthy(inputs["allow_outside_workspace"]) if "allow_outside_workspace" in inputs else None,
            )
        return {"ok": False, "success": False, "status": "unsupported_action",
                "error": (f"Unknown powershell action '{action}'. Use run, background, session, "
                          "status, output, jobs, stop, sessions, close_session, read_log or classify.")}


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

class NetworkTool(_BaseServiceTool):
    service_key = "network"

    def _factory(self) -> Any:
        from src.core.network_service import NetworkService
        return NetworkService()

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        service = self._service(self._factory)
        action = str(inputs.get("action") or "snapshot").strip().lower()
        if action in {"snapshot", "status", "inspect"}:
            snap = service.snapshot()
            return {"ok": True, "success": True, "status": "ok", "network": snap,
                    "captured_at": snap.get("captured_at")}
        if action in {"diagnose", "diagnosis"}:
            return service.diagnose(target=inputs.get("target") or inputs.get("host"),
                                    port=int(inputs["port"]) if inputs.get("port") is not None else None)
        if action in {"authorize_target", "authorize"}:
            return service.authorize_target(str(inputs.get("target") or inputs.get("host") or ""),
                                            scope=str(inputs.get("scope") or "host"))
        if action in {"revoke_target", "revoke"}:
            return service.revoke_target(str(inputs.get("target") or inputs.get("host") or ""),
                                         scope=str(inputs.get("scope") or "host"))
        if action in {"authorized_targets", "targets"}:
            return {"ok": True, "success": True, "status": "ok",
                    "targets": service.authorized_targets()}
        if action in {"check_target", "check", "ping"}:
            return service.check_target(
                str(inputs.get("host") or inputs.get("target") or ""),
                port=int(inputs["port"]) if inputs.get("port") is not None else None,
                timeout=float(inputs.get("timeout") or 2.0))
        if action in {"resolve", "resolve_host", "dns"}:
            return service.resolve_host(str(inputs.get("host") or inputs.get("target") or ""))
        if action in {"preview_change", "preview"}:
            kind = str(inputs.get("kind") or inputs.get("change") or "")
            params = {key: inputs[key] for key in (
                "adapter", "name", "ssid", "interface", "servers", "server",
                "enabled", "bypass") if key in inputs}
            return service.preview_change(kind, **params)
        if action in {"confirm_change", "confirm"}:
            change_id = str(inputs.get("change_id") or inputs.get("id") or "")
            if not change_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide change_id from a preview_change result."}
            return service.confirm_change(change_id, confirmed=_truthy(inputs.get("confirmed")),
                                          allow_admin=_truthy(inputs.get("allow_admin")))
        if action in {"undo_change", "undo"}:
            change_id = str(inputs.get("change_id") or inputs.get("id") or "")
            if not change_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide change_id from history."}
            return service.undo_change(change_id, confirmed=_truthy(inputs.get("confirmed")),
                                       allow_admin=_truthy(inputs.get("allow_admin")))
        if action in {"history", "changes"}:
            return {"ok": True, "success": True, "status": "ok", "history": service.history()}
        if action in {"recent_audit", "audit"}:
            return {"ok": True, "success": True, "status": "ok",
                    "audit": service.recent_audit(int(inputs.get("limit") or 40))}
        return {"ok": False, "success": False, "status": "unsupported_action",
                "error": (f"Unknown network action '{action}'. Use snapshot, diagnose, "
                          "authorize_target, revoke_target, authorized_targets, check_target, "
                          "resolve, preview_change, confirm_change, undo_change, history or recent_audit.")}


# ---------------------------------------------------------------------------
# Software install
# ---------------------------------------------------------------------------

class SoftwareTool(_BaseServiceTool):
    service_key = "software_installer"

    def _factory(self) -> Any:
        from src.core.device_inventory import DeviceInventory
        from src.core.software_installer import SoftwareInstaller
        inventory = self.registry.service("device_inventory", DeviceInventory)
        log_dir = os.environ.get("TALVEN_INSTALL_LOG_DIR", "").strip() or None
        return SoftwareInstaller(inventory, workspace=self.registry.project_path, log_dir=log_dir)

    def _dispatch(self, inputs: Dict[str, Any], project_path: Optional[str]) -> Dict[str, Any]:
        installer = self._service(self._factory)
        action = str(inputs.get("action") or "plans").strip().lower()
        if action in {"plan", "plan_install", "install_plan"}:
            package = str(inputs.get("package") or inputs.get("id") or inputs.get("name") or inputs.get("query") or "")
            if not package.strip():
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a package id or name to plan."}
            return installer.plan_install(package, manager=str(inputs.get("manager") or "auto"),
                                          scope=str(inputs.get("scope") or "machine"))
        if action in {"confirm_install", "install", "execute"}:
            plan_id = str(inputs.get("plan_id") or inputs.get("id") or "")
            if not plan_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide plan_id from plan_install."}
            return installer.confirm_install(plan_id, confirmed=_truthy(inputs.get("confirmed")),
                                             background=_truthy(inputs.get("background")))
        if action in {"plan_project", "plan_project_dependency"}:
            project = inputs.get("project_dir") or inputs.get("project") or project_path
            return installer.plan_project_dependency(str(inputs.get("manager") or ""),
                                                     str(inputs.get("package") or ""), project)
        if action in {"run_project", "run_project_dependency"}:
            plan_id = str(inputs.get("plan_id") or inputs.get("id") or "")
            if not plan_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide plan_id from plan_project_dependency."}
            return installer.run_project_dependency(
                plan_id, build_authorized=_truthy(inputs.get("build_authorized")),
                confirmed=_truthy(inputs.get("confirmed")),
                background=_truthy(inputs.get("background")))
        if action in {"install_status", "status", "result"}:
            install_id = str(inputs.get("install_id") or inputs.get("id") or "")
            if not install_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide install_id."}
            return installer.get_install(install_id)
        if action in {"cancel_install", "cancel"}:
            install_id = str(inputs.get("install_id") or inputs.get("id") or "")
            if not install_id:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide install_id."}
            return installer.cancel_install(install_id)
        if action in {"read_log", "log"}:
            install_id = str(inputs.get("install_id") or inputs.get("id") or "")
            text = installer.read_log(install_id)
            return {"ok": bool(text), "success": bool(text),
                    "status": "ok" if text else "not_found", "install_id": install_id,
                    "log": text, "error": "" if text else "No install log found."}
        if action in {"plans", "list_plans"}:
            return {"ok": True, "success": True, "status": "ok", "plans": installer.plans()}
        if action in {"recent", "recent_installs", "installations"}:
            return {"ok": True, "success": True, "status": "ok",
                    "installs": installer.recent_installs(int(inputs.get("limit") or 20))}
        if action in {"uninstall_guidance", "uninstall", "rollback_guidance"}:
            package = str(inputs.get("package_id") or inputs.get("package") or inputs.get("id") or "")
            if not package:
                return {"ok": False, "success": False, "status": "invalid",
                        "error": "Provide a package id."}
            return installer.uninstall_guidance(package)
        if action in {"refresh_inventory", "rescan_inventory"}:
            data = installer._snapshot(force=True)
            return {"ok": True, "success": True, "status": "ok",
                    "captured_at": data.get("captured_at"),
                    "summary": {"applications": len(data.get("applications") or []),
                                "unknown_fields": data.get("unknown_fields") or []}}
        return {"ok": False, "success": False, "status": "unsupported_action",
                "error": (f"Unknown software action '{action}'. Use plan_install, confirm_install, "
                          "install_status, cancel_install, read_log, plan_project_dependency, "
                          "run_project_dependency, uninstall_guidance, recent or plans.")}
