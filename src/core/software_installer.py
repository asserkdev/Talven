"""Inventory-first software installation planning and verification (Section 20.11).

Safety model:

* The local device inventory is always consulted first so nothing is installed
  twice.
* Official vendor sources and the ``winget`` repository are preferred; other
  package managers are used only when already installed, and project-scoped
  dependencies (pip in a project venv, npm, Cargo) stay inside the selected
  project under Build authorization.
* Every system-wide install is previewed with package identity, publisher,
  version, download source, checksum/signature status, size, disk requirement
  and privilege needs, and requires explicit confirmation.
* Execution streams output to a capped buffer plus a full log, supports
  cancellation, never bypasses UAC, reports restart-required honestly, and
  always re-scans the inventory afterwards.  If verification fails, Talven
  reports ``unverified`` / ``failed`` — never success.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from src.core.powershell_service import _terminate_process_tree, redact_secrets


DEFAULT_OUTPUT_CAP = 65_536
MAX_OUTPUT_CAP = 2_000_000
RESTART_RE = re.compile(
    r"(?i)(restart\s+(is\s+)?required|reboot\s+(is\s+)?required|requires?\s+(a\s+)?(restart|reboot)|"
    r"restart\s+your\s+(computer|pc|device)|you\s+must\s+restart|3010\b|0x80070bc2)"
)
ELEVATION_RE = re.compile(
    r"(?i)(requires?\s+elevation|elevation\s+required|access\s+is\s+denied|access\s+denied|"
    r"0x80070005|run\s+as\s+administrator|administrator\s+privileges|needs?\s+to\s+be\s+run\s+elevated)"
)
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9_.@/+~:\[\]<>=!-]{0,180}$")
_WINGET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{1,120}$")


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _norm_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


# ---------------------------------------------------------------------------
# Pure parsers
# ---------------------------------------------------------------------------

_WINGET_SHOW_LABELS = {
    "version": "version",
    "publisher": "publisher",
    "publisher url": "publisher_url",
    "author": "author",
    "installer url": "installer_url",
    "installer sha256": "installer_sha256",
    "installer sha 256": "installer_sha256",
    "installer type": "installer_type",
    "installer locale": "installer_locale",
    "release date": "release_date",
    "license": "license",
    "license url": "license_url",
    "copyright": "copyright",
    "description": "description",
    "download size": "download_size",
    "installer size": "installer_size",
    "package size": "download_size",
    "moniker": "moniker",
    "homepage": "homepage",
    "tags": "tags",
}


def parse_winget_show(text: str) -> Dict[str, Any]:
    """Parse ``winget show`` output into a package manifest summary."""
    fields: Dict[str, str] = {}
    found_name = ""
    found_id = ""
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if not found_name:
            match = re.match(r"^Found\s+(.+?)\s+\[([^\]\s]+)\]$", line)
            if match:
                found_name = match.group(1).strip()
                found_id = match.group(2).strip()
                continue
        if line.startswith("-") and set(line) <= set("- "):
            continue
        if ":" not in line:
            continue
        label, _, value = line.partition(":")
        key = _WINGET_SHOW_LABELS.get(_clean(label).casefold())
        if key and value.strip() and key not in fields:
            fields[key] = value.strip()
    if not found_name and not fields:
        return {"parsed": False}
    # Hash must look like a SHA-256 when present; otherwise mark unknown.
    sha256 = fields.get("installer_sha256", "").strip()
    if sha256 and not re.fullmatch(r"[A-Fa-f0-9]{64}", sha256):
        sha256 = ""
    url = fields.get("installer_url", "").strip()
    size_bytes = parse_size_bytes(fields.get("download_size") or fields.get("installer_size") or "")
    return {
        "parsed": True,
        "name": found_name or fields.get("moniker") or found_id,
        "id": found_id,
        "version": fields.get("version", "unknown") or "unknown",
        "publisher": fields.get("publisher", "unknown") or "unknown",
        "publisher_url": fields.get("publisher_url", ""),
        "author": fields.get("author", ""),
        "download_source": url,
        "installer_type": fields.get("installer_type", "unknown") or "unknown",
        "installer_sha256": sha256,
        "checksum_status": "provided_sha256" if sha256 else "unknown",
        "signature_status": "unknown",
        "signature_note": ("Signature is verified by Windows/winget at install time; "
                           "Talven reports the manifest checksum when provided."),
        "download_size": fields.get("download_size") or fields.get("installer_size") or "unknown",
        "download_size_bytes": size_bytes,
        "release_date": fields.get("release_date", ""),
        "license": fields.get("license", ""),
        "license_url": fields.get("license_url", ""),
        "description": fields.get("description", ""),
        "homepage": fields.get("homepage", ""),
        "source_kind": "winget_manifest",
    }


def parse_size_bytes(text: str) -> Optional[int]:
    """Parse human sizes such as ``52.3 MB`` into bytes when unambiguous."""
    match = re.search(r"(?i)(\d+(?:[.,]\d+)?)\s*(KB|MB|GB|TB|KIB|MIB|GIB|TIB|B)\b", str(text or ""))
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    unit = match.group(2).upper()
    factors = {
        "B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4,
        "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3, "TIB": 1024 ** 4,
    }
    return int(value * factors.get(unit, 1))


def parse_winget_search(text: str) -> List[Dict[str, str]]:
    """Parse the table printed by ``winget search`` into candidates."""
    rows: List[Dict[str, str]] = []
    in_table = False
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if set(stripped) <= set("- "):
            in_table = True
            continue
        if not in_table:
            continue
        parts = [part.strip() for part in re.split(r"\s{2,}", stripped) if part.strip()]
        if len(parts) < 2:
            continue
        if parts[0].casefold() == "name":
            continue
        name = parts[0]
        identifier = parts[1]
        if not _WINGET_ID_RE.match(identifier):
            # Winget tables sometimes collapse columns with single spaces.
            match = re.search(r"\s([A-Za-z0-9][A-Za-z0-9_.+-]+\.[A-Za-z0-9_.+-]+)\s", " " + stripped + " ")
            if not match:
                continue
            identifier = match.group(1)
            name = stripped[:stripped.find(identifier)].strip() or name
        version = "unknown"
        if len(parts) >= 3 and re.match(r"^[vV]?\d+(?:\.\d+)*", parts[2]):
            version = parts[2].lstrip("vV")
        elif len(parts) >= 3 and re.match(r"^[vV]?\d+(?:\.\d+)*", parts[1]) is None:
            for part in parts[2:]:
                if re.match(r"^[vV]?\d+(?:\.\d+)*", part):
                    version = part.lstrip("vV")
                    break
        source = parts[-1] if len(parts) >= 3 and parts[-1].casefold() in {"winget", "msstore"} else ""
        rows.append({"name": name, "id": identifier, "version": version, "source": source})
        if len(rows) >= 25:
            break
    return rows


def parse_version_tuple(version: str) -> Tuple[int, ...]:
    numbers = re.findall(r"\d+", str(version or ""))
    return tuple(int(n) for n in numbers[:6]) if numbers else ()


# ---------------------------------------------------------------------------
# Process execution
# ---------------------------------------------------------------------------

def _default_process_runner(argv: Sequence[str], *, cwd: Optional[str],
                           cancel_event: threading.Event,
                           on_output: Callable[[str, str], None],
                           timeout: float) -> Dict[str, Any]:
    started = time.time()
    try:
        proc = subprocess.Popen(
            list(argv), cwd=cwd or None, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=_no_window() | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) or 0),
        )
    except FileNotFoundError:
        return {"exit_code": None, "cancelled": False, "timed_out": False,
                "error": f"Executable not found: {argv[0] if argv else ''}", "pid": None}
    except Exception as exc:
        return {"exit_code": None, "cancelled": False, "timed_out": False,
                "error": str(exc), "pid": None}

    def pump(stream, name: str) -> None:
        try:
            while True:
                chunk = stream.readline()
                if not chunk:
                    break
                on_output(name, chunk.decode("utf-8", errors="replace"))
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    threads = [
        threading.Thread(target=pump, args=(proc.stdout, "stdout"), daemon=True),
        threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True),
    ]
    for thread in threads:
        thread.start()
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if cancel_event.is_set():
            cancelled = True
            break
        if timeout > 0 and time.time() - started > timeout:
            timed_out = True
            break
        time.sleep(0.05)
    if cancelled or timed_out:
        _terminate_process_tree(proc, grace=0.8)
        try:
            proc.wait(timeout=3)
        except Exception:
            pass
    for thread in threads:
        thread.join(timeout=2.0)
    return {
        "exit_code": proc.poll() if proc.poll() is not None else proc.returncode,
        "cancelled": cancelled, "timed_out": timed_out, "error": "",
        "pid": proc.pid, "duration_seconds": round(time.time() - started, 3),
    }


# ---------------------------------------------------------------------------
# Winget runner / inspector hooks
# ---------------------------------------------------------------------------

def _default_winget_runner(argv: Sequence[str], timeout: float = 40.0) -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            list(argv), capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace", creationflags=_no_window(),
        )
        return {"ok": True, "returncode": proc.returncode,
                "stdout": proc.stdout or "", "stderr": proc.stderr or ""}
    except FileNotFoundError:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": "winget not found"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": "winget timed out"}
    except Exception as exc:
        return {"ok": False, "returncode": None, "stdout": "", "stderr": str(exc)}


class SoftwareInstaller:
    """Plans, confirms, runs and verifies software installations."""

    def __init__(
        self,
        inventory: Any,
        *,
        workspace: Optional[str | Path] = None,
        which_fn: Optional[Callable[[str], Optional[str]]] = None,
        winget_runner: Optional[Callable[..., Dict[str, Any]]] = None,
        process_runner: Optional[Callable[..., Dict[str, Any]]] = None,
        log_dir: Optional[str | Path] = None,
        output_cap: int = DEFAULT_OUTPUT_CAP,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_output: Optional[Callable[[str, str, str], None]] = None,
        admin_fn: Optional[Callable[[], bool]] = None,
        python_executable: Optional[str] = None,
        timeout: int = 1800,
    ) -> None:
        self.inventory = inventory
        self.workspace = Path(workspace).resolve() if workspace else None
        self._which = which_fn or shutil.which
        self._winget_runner = winget_runner or _default_winget_runner
        self._process_runner = process_runner or _default_process_runner
        self._log_dir = Path(log_dir) if log_dir else self._default_log_dir()
        self.output_cap = max(1024, min(int(output_cap or DEFAULT_OUTPUT_CAP), MAX_OUTPUT_CAP))
        self._on_event = on_event
        self._on_output = on_output
        self._admin_fn = admin_fn
        self._python_executable = python_executable or shutil.which("python") or "python"
        self.timeout = max(10, int(timeout))
        self._lock = threading.RLock()
        self._plans: Dict[str, Dict[str, Any]] = {}
        self._installs: Dict[str, Dict[str, Any]] = {}
        self._install_order: List[str] = []
        self._cancel_events: Dict[str, threading.Event] = {}
        self._output_handlers: Dict[str, Any] = {}

    @staticmethod
    def _default_log_dir() -> Path:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "Talven" / "logs" / "installs"

    # -- events ---------------------------------------------------------
    def _emit(self, event: Dict[str, Any]) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event)
        except Exception:
            pass

    def _emit_output(self, install_id: str, stream: str, text: str) -> None:
        if self._on_output is None:
            return
        try:
            self._on_output(install_id, stream, text)
        except Exception:
            pass

    # -- inventory helpers ---------------------------------------------
    def _snapshot(self, force: bool = False) -> Dict[str, Any]:
        try:
            if force:
                invalidate = getattr(self.inventory, "invalidate", None)
                if callable(invalidate):
                    invalidate()
            return self.inventory.snapshot(force=force) if force else self.inventory.snapshot()
        except TypeError:
            return self.inventory.snapshot()
        except Exception as exc:
            return {"error": str(exc), "applications": [], "dev_tools": {}}

    def _installed_matches(self, snapshot: Dict[str, Any], *, package_id: str = "",
                           package_name: str = "", query: str = "") -> List[Dict[str, Any]]:
        matches: List[Dict[str, Any]] = []
        seen = set()
        apps = snapshot.get("applications") if isinstance(snapshot, dict) else []
        tools = snapshot.get("dev_tools") if isinstance(snapshot, dict) else {}
        tools = tools if isinstance(tools, dict) else {}
        id_cf = str(package_id or "").casefold()
        name_cf = str(package_name or "").casefold()
        query_cf = str(query or "").casefold()

        def add(entry: Dict[str, Any]) -> None:
            key = (str(entry.get("name", "")).casefold(), str(entry.get("version", "")).casefold())
            if key in seen:
                return
            seen.add(key)
            matches.append(entry)

        for app in apps or []:
            if not isinstance(app, dict):
                continue
            app_name = str(app.get("name") or "")
            app_id = str(app.get("id") or "")
            if id_cf and app_id.casefold() == id_cf:
                add({**app, "kind": "application"})
                continue
            if name_cf and app_name.casefold() == name_cf:
                add({**app, "kind": "application"})
                continue
            if id_cf and app_id.casefold() == id_cf:
                add({**app, "kind": "application"})
                continue
            if query_cf and len(query_cf) >= 3 and query_cf in (
                    app_name + " " + app_id + " " + str(app.get("publisher") or "")).casefold():
                add({**app, "kind": "application"})
        id_head = id_cf.split(".")[0] if "." in id_cf else ""
        for tool_id, tool in tools.items():
            if not isinstance(tool, dict) or not tool.get("available"):
                continue
            tool_name = str(tool.get("name") or tool_id)
            if id_head and str(tool_id).casefold() == id_head:
                add({"name": tool_name, "version": tool.get("version") or "unknown",
                     "publisher": "unknown", "source": "dev_tools",
                     "location": tool.get("path") or "", "id": str(tool_id), "kind": "tool"})
            elif name_cf and (_norm_name(tool_name) == _norm_name(package_name)
                              or _norm_name(tool_id) == _norm_name(package_name)):
                add({"name": tool_name, "version": tool.get("version") or "unknown",
                     "publisher": "unknown", "source": "dev_tools",
                     "location": tool.get("path") or "", "id": str(tool_id), "kind": "tool"})
        return matches

    def _manager_path(self, manager: str, snapshot: Dict[str, Any]) -> Optional[str]:
        exe = self._which(manager)
        if exe:
            return str(exe)
        tools = snapshot.get("dev_tools") if isinstance(snapshot, dict) else {}
        entry = (tools or {}).get("winget" if manager == "winget" else manager)
        if isinstance(entry, dict) and entry.get("available") and entry.get("path"):
            return str(entry["path"])
        return None

    def _free_disk_gib(self, snapshot: Dict[str, Any]) -> Optional[float]:
        disks = snapshot.get("disks") if isinstance(snapshot, dict) else None
        if isinstance(disks, dict) and isinstance(disks.get("items"), list):
            values = []
            for item in disks["items"]:
                if isinstance(item, dict) and isinstance(item.get("free_gib"), (int, float)):
                    values.append(float(item["free_gib"]))
            if values:
                return max(values)
        return None

    # -- winget metadata lookup ----------------------------------------
    def _winget_metadata(self, winget_exe: str, package: str) -> Dict[str, Any]:
        """Look up a winget package manifest, disambiguating search results."""
        arg = str(package or "").strip()
        if not arg:
            return {"ok": False, "status": "invalid", "error": "A package id or name is required."}
        if len(arg) > 140 or re.search(r"[\r\n;|&`$<>\"']", arg):
            return {"ok": False, "status": "invalid",
                    "error": "Package names must be plain ids/names without shell characters."}
        id_like = bool(_WINGET_ID_RE.match(arg)) and ("." in arg or arg.casefold() == "winget")
        if id_like:
            argv = [winget_exe, "show", "--id", arg, "--exact", "--source", "winget",
                    "--disable-interactivity", "--accept-source-agreements"]
            result = self._winget_runner(argv, timeout=45.0) or {}
            text = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
            manifest = parse_winget_show(text)
            if result.get("ok") and result.get("returncode") in (0, None) and manifest.get("parsed"):
                return {"ok": True, "manifest": manifest, "query_mode": "id"}
            # Fall through to search: an id-like token might still be a name.
        search_argv = [winget_exe, "search", "--query", arg, "--source", "winget",
                       "--disable-interactivity", "--accept-source-agreements"]
        searched = self._winget_runner(search_argv, timeout=45.0) or {}
        search_text = (searched.get("stdout") or "") + "\n" + (searched.get("stderr") or "")
        candidates = parse_winget_search(search_text)
        if not candidates:
            return {"ok": False, "status": "not_found",
                    "error": (f"winget did not find a package for '{arg}'. "
                              "Check the package id/name or your winget source."),
                    "raw": redact_secrets(search_text)[-800:]}
        exact = [c for c in candidates
                 if c["name"].casefold() == arg.casefold() or c["id"].casefold() == arg.casefold()]
        if len(exact) == 1:
            chosen = exact[0]
        elif len(candidates) == 1 and not id_like:
            chosen = candidates[0]
        else:
            return {"ok": False, "status": "needs_package_id",
                    "error": (f"'{arg}' matched multiple winget packages. Choose a specific package id."),
                    "candidates": candidates[:15]}
        argv = [winget_exe, "show", "--id", chosen["id"], "--exact", "--source", "winget",
                "--disable-interactivity", "--accept-source-agreements"]
        result = self._winget_runner(argv, timeout=45.0) or {}
        text = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
        manifest = parse_winget_show(text)
        if not (result.get("ok") and result.get("returncode") in (0, None) and manifest.get("parsed")):
            return {"ok": False, "status": "lookup_failed",
                    "error": (f"winget found package '{chosen['id']}' but its manifest could not be read."),
                    "candidates": [chosen], "raw": redact_secrets(text)[-800:]}
        return {"ok": True, "manifest": manifest, "query_mode": "search"}

    # -- planning -------------------------------------------------------
    def plan_install(self, package: str, *, manager: str = "auto",
                     scope: str = "machine") -> Dict[str, Any]:
        """Create an inventory-first install plan. Never installs anything."""
        package = str(package or "").strip()
        scope = str(scope or "machine").lower()
        if scope not in {"machine", "user"}:
            return {"ok": False, "status": "invalid", "error": "scope must be 'machine' or 'user'."}
        if not package:
            return {"ok": False, "status": "invalid", "error": "A package id or name is required."}
        snapshot = self._snapshot()
        if snapshot.get("error"):
            return {"ok": False, "status": "inventory_failed",
                    "error": f"Device inventory could not be read: {snapshot.get('error')}"}

        # Inventory first: never plan a duplicate install.
        existing = self._installed_matches(snapshot, query=package)
        if existing and not _WINGET_ID_RE.match(package):
            return self._already_installed(package, existing)
        if existing and "." not in package:
            # Plain names like "Git" can be verified immediately.
            return self._already_installed(package, existing)

        chosen_manager = str(manager or "auto").lower()
        if chosen_manager == "auto":
            if self._manager_path("winget", snapshot):
                chosen_manager = "winget"
            elif self._manager_path("choco", snapshot):
                chosen_manager = "choco"
            elif self._manager_path("scoop", snapshot):
                chosen_manager = "scoop"
            else:
                return {"ok": False, "status": "no_package_manager",
                        "error": ("No supported package manager is available. Install winget "
                                  "(App Installer) or download the official installer from the vendor.")}

        if chosen_manager == "winget":
            winget_exe = self._manager_path("winget", snapshot)
            if not winget_exe:
                return {"ok": False, "status": "no_package_manager",
                        "error": "winget is not installed on this machine."}
            metadata = self._winget_metadata(winget_exe, package)
            if not metadata.get("ok"):
                return {**metadata, "ok": False, "manager": "winget"}
            manifest = metadata["manifest"]
            package_id = str(manifest.get("id") or package)
            package_name = str(manifest.get("name") or package_id)
        elif chosen_manager in {"choco", "scoop"}:
            exe = self._manager_path(chosen_manager, snapshot)
            if not exe:
                return {"ok": False, "status": "no_package_manager",
                        "error": f"{chosen_manager} is not installed on this machine."}
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,100}", package):
                return {"ok": False, "status": "invalid",
                        "error": f"{chosen_manager} package ids must be simple names without shell characters."}
            source_host = "community.chocolatey.org/packages/" if chosen_manager == "choco" else "scoop.sh / community buckets (git)"
            manifest = {
                "name": package, "id": package, "version": "latest (resolved by manager)",
                "publisher": "unknown (community-maintained manifest)", "publisher_url": "",
                "download_source": ("https://" + source_host + package if chosen_manager == "choco"
                                    else "https://scoop.sh (community bucket manifests)"),
                "installer_type": "package-manager", "installer_sha256": "",
                "checksum_status": "unknown", "signature_status": "unknown",
                "download_size": "unknown", "download_size_bytes": None,
                "release_date": "", "license": "", "description": "",
                "source_kind": f"{chosen_manager}_community",
            }
            package_id = package
            package_name = package
            winget_exe = exe
        else:
            return {"ok": False, "status": "unsupported_manager",
                    "error": "Supported managers: winget (preferred), choco, scoop, or project dependencies via pip/npm/cargo."}

        # Inventory-first duplicate check with the resolved identity.
        existing = self._installed_matches(snapshot, package_id=package_id,
                                           package_name=package_name, query=package)
        if existing:
            want_version = str(manifest.get("version") or "")
            have_versions = [str(item.get("version") or "") for item in existing]
            same_or_newer = False
            if want_version and not want_version.startswith("latest"):
                want_tuple = parse_version_tuple(want_version)
                for have in have_versions:
                    have_tuple = parse_version_tuple(have)
                    if have_tuple and want_tuple and have_tuple >= want_tuple:
                        same_or_newer = True
            else:
                same_or_newer = True
            if same_or_newer:
                result = self._already_installed(package, existing)
                result["manager"] = chosen_manager
                result["requested_package"] = manifest
                return result
            # Installed but older: a planned upgrade still needs confirmation.

        # Disk space requirement (reported when known).
        free_gib = self._free_disk_gib(snapshot)
        size_bytes = manifest.get("download_size_bytes")
        if isinstance(size_bytes, int) and size_bytes > 0:
            required_gib = round(size_bytes * 2.5 / (1024 ** 3), 2)
            disk_requirement: Any = {"required_gib_estimate": required_gib,
                                     "free_gib": free_gib,
                                     "basis": "download size × 2.5 planning estimate"}
            if free_gib is not None and free_gib + 0.05 < required_gib:
                return {"ok": False, "status": "insufficient_disk_space",
                        "error": (f"Only {free_gib} GiB free but about {required_gib} GiB is needed."),
                        "package": manifest, "disk_requirement": disk_requirement}
        else:
            disk_requirement = {"required_gib_estimate": None, "free_gib": free_gib,
                                "basis": "size not reported by manifest; requirement unknown"}

        requires_admin = scope == "machine"
        plan_id = "plan-" + uuid.uuid4().hex[:10]
        if chosen_manager == "winget":
            command = [winget_exe, "install", "--id", package_id, "--exact", "--source", "winget",
                       "--scope", scope, "--accept-source-agreements", "--accept-package-agreements",
                       "--disable-interactivity"]
            if manifest.get("installer_type") in {"msi", "exe", "msix", "inno", "nullsoft"}:
                command.append("--silent")
            source_identity = "winget community repository manifest from official vendor URL"
            official_url = bool(re.match(r"(?i)^https://", str(manifest.get("download_source") or "")))
            if not official_url:
                manifest["signature_status"] = "unknown"
        elif chosen_manager == "choco":
            command = [winget_exe, "install", package_id, "-y", "--no-progress"]
            source_identity = "Chocolatey community repository (package maintainers; verify publisher)"
            official_url = True
        else:
            command = [winget_exe, "install", package_id]
            source_identity = "Scoop community bucket (git manifests; verify publisher)"
            official_url = True

        plan: Dict[str, Any] = {
            "ok": True, "status": "planned", "plan_id": plan_id,
            "manager": chosen_manager, "scope": scope,
            "package": {
                "name": manifest.get("name") or package_name,
                "id": package_id,
                "version": manifest.get("version") or "unknown",
                "publisher": manifest.get("publisher") or "unknown",
                "publisher_url": manifest.get("publisher_url") or "",
                "download_source": manifest.get("download_source") or "unknown",
                "official_https_source": official_url,
                "installer_type": manifest.get("installer_type") or "unknown",
                "checksum_status": manifest.get("checksum_status") or "unknown",
                "installer_sha256": manifest.get("installer_sha256") or "",
                "signature_status": manifest.get("signature_status") or "unknown",
                "download_size": manifest.get("download_size") or "unknown",
                "license": manifest.get("license") or "",
                "description": manifest.get("description") or "",
            },
            "source_identity": source_identity,
            "disk_requirement": disk_requirement,
            "requires_admin": requires_admin,
            "privilege": ("Administrator / UAC prompt (machine scope)" if requires_admin
                          else "Current user only (no administrator expected)"),
            "elevation_note": ("Windows may show a UAC prompt for this machine-scope install. "
                               "Talven never bypasses or hides elevation." if requires_admin
                               else "User-scope install; elevation is not expected."),
            "requires_confirmation": True,
            "confirmation_required": True,
            "command": command,
            "command_preview": " ".join(command),
            "source_kind": manifest.get("source_kind") or chosen_manager,
            "uninstall_guidance": self._uninstall_text(chosen_manager, package_id, manifest.get("name") or package_name),
            "notes": [], "created_at": _now_iso(),
        }
        if existing:
            plan["status"] = "planned_upgrade"
            plan["existing_installation"] = existing
            plan["notes"].append("An older version is already installed; this plan upgrades it instead of duplicating it.")
        if not official_url:
            plan["notes"].append("Download URL is not HTTPS; Talven will not download from an untrusted source.")
            plan["ok"] = False
            plan["status"] = "untrusted_source"
            plan["error"] = "The package manifest does not provide an official HTTPS download source."
            return plan
        self._plans[plan_id] = plan
        self._emit({"type": "install_plan", "plan": self._public_plan(plan)})
        return self._public_plan(plan)

    @staticmethod
    def _already_installed(query: str, existing: List[Dict[str, Any]]) -> Dict[str, Any]:
        return {
            "ok": True, "status": "already_installed", "needs_install": False,
            "already_installed": True, "query": query, "installed": existing,
            "message": (f"'{query}' is already installed ("
                        + ", ".join(f"{item.get('name')} {item.get('version')}" for item in existing[:3])
                        + "). Talven will not reinstall it."),
            "uninstall_guidance": "To remove it, use Windows Settings > Apps or the vendor uninstaller; Talven never removes software without approval.",
        }

    @staticmethod
    def _uninstall_text(manager: str, package_id: str, name: str) -> Dict[str, Any]:
        if manager == "winget":
            manual = f"winget uninstall --id {package_id} --exact --source winget"
        elif manager == "choco":
            manual = f"choco uninstall {package_id} -y"
        elif manager == "scoop":
            manual = f"scoop uninstall {package_id}"
        else:
            manual = ""
        return {
            "auto_removed": False,
            "note": ("Talven never uninstalls automatically. Review the command and run it yourself "
                     "only if you want to remove this package."),
            "command": manual,
            "settings_path": "Windows Settings > Apps > Installed apps",
            "package": name,
        }

    def _public_plan(self, plan: Dict[str, Any]) -> Dict[str, Any]:
        return json.loads(json.dumps(plan))

    def get_plan(self, plan_id: str) -> Optional[Dict[str, Any]]:
        plan = self._plans.get(str(plan_id or ""))
        return self._public_plan(plan) if plan else None

    def plans(self) -> List[Dict[str, Any]]:
        return [self._public_plan(plan) for plan in self._plans.values()]

    # -- project-scoped dependencies -----------------------------------
    def plan_project_dependency(self, manager: str, package: str,
                                project_dir: str | Path) -> Dict[str, Any]:
        """Plan a project-scoped dependency (pip venv / npm / Cargo)."""
        manager = str(manager or "").lower()
        package = str(package or "").strip()
        project = Path(str(project_dir or "")).expanduser()
        if manager not in {"pip", "npm", "cargo"}:
            return {"ok": False, "status": "unsupported_manager",
                    "error": "Project-scoped managers: pip (project .venv), npm (project package.json), cargo (project Cargo.toml)."}
        if not package or not _PACKAGE_RE.match(package) or ".." in package and "/" not in package:
            return {"ok": False, "status": "invalid",
                    "error": "Provide a plain package spec such as 'requests==2.32.3'; shell characters are not allowed."}
        try:
            project = project.resolve()
        except Exception as exc:
            return {"ok": False, "status": "invalid_project", "error": str(exc)}
        if not project.is_dir():
            return {"ok": False, "status": "invalid_project",
                    "error": f"Project directory does not exist: {project}"}
        if self.workspace is not None:
            try:
                project.relative_to(self.workspace)
            except ValueError:
                return {"ok": False, "status": "outside_workspace",
                        "error": "Project-scoped installs must stay inside the selected Talven workspace."}
        snapshot = self._snapshot()
        manager_map = {"pip": "pip", "npm": "node", "cargo": "cargo"}
        marker_checks = {
            "npm": project / "package.json",
            "cargo": project / "Cargo.toml",
        }
        if manager in marker_checks and not marker_checks[manager].is_file():
            return {"ok": False, "status": "invalid_project",
                    "error": f"'{marker_checks[manager].name}' was not found in {project}."}
        plan_id = "plan-" + uuid.uuid4().hex[:10]
        if manager == "pip":
            venv_python = next((candidate for candidate in (
                project / ".venv" / "Scripts" / "python.exe",
                project / "venv" / "Scripts" / "python.exe",
                project / ".venv" / "bin" / "python",
                project / "venv" / "bin" / "python",
            ) if candidate.is_file()), None)
            if venv_python is not None:
                command = [str(venv_python), "-m", "pip", "install", package]
                scoped = True
                requires_confirmation = False
                identity = f"Project virtual environment ({venv_python})"
                scope_note = f"Installs into the project venv at {venv_python.parent.parent}."
            else:
                python_exe = self._manager_path("python", snapshot) or self._python_executable
                if not path_is_file(python_exe):
                    return {"ok": False, "status": "missing_manager",
                            "error": "Python/pip was not found. No install was planned."}
                command = [str(python_exe), "-m", "pip", "install", package]
                scoped = False
                requires_confirmation = True
                identity = "Shared/global Python environment (no project .venv found)"
                scope_note = ("No project virtual environment was found in this project, so this "
                              "pip install would modify the shared Python environment and needs "
                              "explicit confirmation. Create a .venv in the project to keep it scoped.")
        elif manager == "npm":
            npm_exe = self._manager_path("npm", snapshot)
            if not npm_exe:
                return {"ok": False, "status": "missing_manager", "error": "npm was not found."}
            command = [str(npm_exe), "install", package, "--no-fund", "--no-audit"]
            scoped = True
            requires_confirmation = False
            identity = "npm project install (project package.json / node_modules)"
            scope_note = f"Installs into {project / 'node_modules'} only."
        else:
            cargo_exe = self._manager_path("cargo", snapshot)
            if not cargo_exe:
                return {"ok": False, "status": "missing_manager", "error": "cargo was not found."}
            command = [str(cargo_exe), "add", package]
            scoped = True
            requires_confirmation = False
            identity = "Cargo project dependency (project Cargo.toml)"
            scope_note = f"Adds the crate to {project / 'Cargo.toml'} and fetches it via crates.io."
        plan: Dict[str, Any] = {
            "ok": True, "status": "planned", "plan_id": plan_id,
            "manager": manager, "scope": "project" if scoped else "shared_python_environment",
            "project_dir": str(project),
            "package": {
                "name": package, "id": package, "version": "resolved by manager",
                "publisher": "official package registry (PyPI / npm / crates.io)",
                "download_source": {"pip": "https://pypi.org/simple/", "npm": "https://registry.npmjs.org/", "cargo": "https://crates.io/"}[manager],
                "official_https_source": True, "installer_type": "package-manager",
                "checksum_status": "verified by package manager when available",
                "signature_status": "not applicable",
                "download_size": "unknown", "license": "see package metadata",
            },
            "source_identity": identity,
            "disk_requirement": {"required_gib_estimate": None,
                                 "free_gib": self._free_disk_gib(snapshot),
                                 "basis": "dependency sizes vary; resolved by the package manager"},
            "requires_admin": False,
            "privilege": "Current user only" if scoped else "Modifies shared Python environment",
            "requires_confirmation": requires_confirmation,
            "confirmation_required": requires_confirmation,
            "build_authorization_required": bool(scoped),
            "scope_note": scope_note,
            "command": command, "command_preview": " ".join(command),
            "source_kind": f"project_{manager}",
            "uninstall_guidance": {
                "auto_removed": False, "package": package,
                "note": ("Talven never removes dependencies automatically. Remove manually from the "
                         "project manifest (requirements.txt / package.json / Cargo.toml) if desired."),
                "command": {"pip": f"pip uninstall {package}", "npm": f"npm uninstall {package}",
                            "cargo": f"cargo remove {package}"}[manager],
            },
            "created_at": _now_iso(),
        }
        self._plans[plan_id] = plan
        self._emit({"type": "install_plan", "plan": self._public_plan(plan)})
        return self._public_plan(plan)

    # -- execution ------------------------------------------------------
    def _new_install_record(self, plan: Dict[str, Any]) -> Dict[str, Any]:
        install_id = "ins-" + uuid.uuid4().hex[:10]
        started = _dt.datetime.now().astimezone()
        log_path = self._log_dir / f"{install_id}.log"
        record: Dict[str, Any] = {
            "id": install_id, "plan_id": plan.get("plan_id"),
            "package": plan.get("package", {}).get("name"),
            "package_id": plan.get("package", {}).get("id"),
            "manager": plan.get("manager"), "scope": plan.get("scope"),
            "command": plan.get("command_preview"),
            "status": "running", "success": False, "verified": None,
            "exit_code": None, "started_at": started.isoformat(timespec="seconds"),
            "started_epoch": time.time(), "finished_at": "", "duration_seconds": None,
            "stdout": "", "stderr": "", "output": "", "output_chars": 0,
            "output_truncated": False, "cancelled": False, "timed_out": False,
            "restart_required": False, "needs_elevation": False,
            "installed_version": None, "verification": "",
            "error": "", "full_log_path": str(log_path),
            "reading_kind": "measured",
        }
        return record

    def _append_output(self, record: Dict[str, Any], stream: str, text: str) -> None:
        if not text:
            return
        clean = redact_secrets(text)
        with self._lock:
            record["output_chars"] = int(record["output_chars"]) + len(text)
            remaining = self.output_cap - len(record["output"])
            if remaining > 0:
                piece = clean[:remaining]
                record["output"] += piece
                record[stream] = str(record.get(stream) or "") + piece
            if len(clean) > max(remaining, 0):
                record["output_truncated"] = True
        handle = self._output_handlers.get(record["id"])
        if handle is not None:
            try:
                handle.write(clean)
                handle.flush()
            except Exception:
                pass
        self._emit_output(record["id"], stream, clean)
        self._emit({"type": "install_output", "id": record["id"], "stream": stream, "text": clean})

    def _finish_record(self, record: Dict[str, Any], status: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            record["status"] = status
            record["finished_at"] = _now_iso()
            record["finished_epoch"] = time.time()
            record["duration_seconds"] = round(
                max(0.0, record["finished_epoch"] - float(record["started_epoch"])), 3)
            record.update(fields)
            record["success"] = status == "installed" and bool(record.get("verified"))
        handle = self._output_handlers.pop(record["id"], None)
        if handle is not None:
            try:
                handle.write(
                    f"\n# finished: {record['finished_at']} status={record['status']} "
                    f"exit_code={record.get('exit_code')} verified={record.get('verified')}\n")
                handle.flush()
                handle.close()
            except Exception:
                pass
        self._emit({"type": "install_finished", "install": self.get_install(record["id"])})
        return self.get_install(record["id"])

    def confirm_install(self, plan_id: str, *, confirmed: bool = False,
                        background: bool = False, allow_admin: bool = False) -> Dict[str, Any]:
        """Execute a planned system install only after explicit confirmation."""
        plan = self._plans.get(str(plan_id or ""))
        if plan is None:
            return {"ok": False, "status": "not_found",
                    "error": "That install plan was not found or already expired."}
        if plan.get("scope") == "project":
            return {"ok": False, "status": "wrong_entrypoint",
                    "error": "Use run_project_dependency for project-scoped plans."}
        if not confirmed:
            self._emit({"type": "install_confirmation_required", "plan": self._public_plan(plan)})
            return {
                "ok": False, "status": "needs_confirmation", "executed": False,
                "plan_id": plan.get("plan_id"), "package": plan.get("package"),
                "summary": (f"Install {plan['package']['name']} {plan['package']['version']} "
                            f"({plan['package']['id']}) with {plan['manager']} at {plan['scope']} scope"),
                "requires_confirmation": True, "requires_admin": plan.get("requires_admin"),
                "elevation_note": plan.get("elevation_note"),
                "message": "No confirmation was given. Nothing was installed.",
            }
        if plan.get("_running") or plan.get("_used"):
            return {"ok": False, "status": "already_used",
                    "error": "This install plan was already executed. Create a new plan to try again."}
        return self._start_plan(plan, background=background)

    def run_project_dependency(self, plan_id: str, *, build_authorized: bool = False,
                               confirmed: bool = False, background: bool = False) -> Dict[str, Any]:
        """Run a project-scoped dependency plan under Build authorization."""
        plan = self._plans.get(str(plan_id or ""))
        if plan is None:
            return {"ok": False, "status": "not_found", "error": "That plan was not found."}
        if plan.get("scope") not in {"project", "shared_python_environment"}:
            return {"ok": False, "status": "wrong_entrypoint",
                    "error": "This is a system install plan; use confirm_install with explicit confirmation."}
        if plan.get("requires_confirmation") and not confirmed:
            return {"ok": False, "status": "needs_confirmation", "executed": False,
                    "plan_id": plan.get("plan_id"),
                    "requires_confirmation": True,
                    "summary": f"Install {plan['package']['id']} with {plan['manager']} ({plan.get('scope_note')})",
                    "message": "This project has no isolated environment, so this install needs explicit confirmation. Nothing was installed."}
        if plan.get("scope") == "project" and not build_authorized:
            return {"ok": False, "status": "needs_build_authorization", "executed": False,
                    "plan_id": plan.get("plan_id"), "requires_build_authorization": True,
                    "message": ("Project-scoped dependency installs require the trusted Build workflow authorization. "
                                "Nothing was installed.")}
        if plan.get("_running") or plan.get("_used"):
            return {"ok": False, "status": "already_used",
                    "error": "This install plan was already executed. Create a new plan to try again."}
        return self._start_plan(plan, background=background)

    def _start_plan(self, plan: Dict[str, Any], *, background: bool) -> Dict[str, Any]:
        plan["_used"] = True
        plan["_running"] = True
        record = self._new_install_record(plan)
        cancel_event = threading.Event()
        with self._lock:
            self._installs[record["id"]] = record
            self._install_order.append(record["id"])
            self._cancel_events[record["id"]] = cancel_event
        try:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            handle = open(record["full_log_path"], "w", encoding="utf-8", errors="replace")
            handle.write(
                f"# Talven install log\n# id: {record['id']}\n# started: {record['started_at']}\n"
                f"# package: {record['package']} ({record['package_id']})\n"
                f"# manager: {record['manager']} scope: {record['scope']}\n"
                f"# command: {record['command']}\n\n")
            handle.flush()
            self._output_handlers[record["id"]] = handle
        except Exception:
            pass
        self._emit({"type": "install_started", "install": self._public_install(record)})

        def worker() -> None:
            try:
                self._execute_plan(plan, record, cancel_event)
            except Exception as exc:
                self._finish_record(record, "failed", error=f"{type(exc).__name__}: {exc}",
                                    verified=False)
            finally:
                with self._lock:
                    plan["_running"] = False

        if background:
            thread = threading.Thread(target=worker, daemon=True,
                                      name=f"talven-install-{record['id']}")
            thread.start()
            return {"ok": True, "status": "running", "install_id": record["id"],
                    "install": self._public_install(record)}
        worker()
        return self.get_install(record["id"], raw=False)

    def _execute_plan(self, plan: Dict[str, Any], record: Dict[str, Any],
                      cancel_event: threading.Event) -> None:
        command = list(plan.get("command") or [])
        cwd = plan.get("project_dir") if plan.get("scope") == "project" else None

        def on_output(stream: str, text: str) -> None:
            self._append_output(record, stream, text)

        result = self._process_runner(
            command, cwd=cwd, cancel_event=cancel_event,
            on_output=on_output, timeout=float(self.timeout),
        ) or {}
        exit_code = result.get("exit_code")
        duration = result.get("duration_seconds")
        if result.get("pid"):
            record["pid"] = result.get("pid")
        combined = record.get("output") or ""
        restart_required = bool(RESTART_RE.search(combined))
        needs_elevation = bool(ELEVATION_RE.search(combined)) and exit_code not in (0, None)

        if result.get("cancelled") or cancel_event.is_set():
            self._finish_record(record, "cancelled", exit_code=exit_code, verified=False,
                                cancelled=True, error="Installation was cancelled by the user.")
            return
        if result.get("timed_out"):
            self._finish_record(record, "timed_out", exit_code=exit_code, verified=False,
                                timed_out=True,
                                error=f"Installation timed out after {self.timeout}s and was stopped.")
            return
        if not isinstance(exit_code, int):
            error = str(result.get("error") or "The installer process could not be started or exited abnormally.")
            status = "needs_elevation" if needs_elevation else "failed"
            err = (("Installer needs elevation: " + error) if needs_elevation else error)
            self._finish_record(record, status, exit_code=None, verified=False,
                                needs_elevation=needs_elevation, error=err)
            return
        if exit_code != 0:
            status = "needs_elevation" if needs_elevation else "failed"
            if restart_required and exit_code == 3010:
                status = "restart_required"
            error = (f"Installer exited with code {exit_code}."
                     + (" This usually means it was cancelled or failed." if exit_code in (1223, 1602) else "")
                     + (" Windows indicated administrator elevation is required; Talven never bypasses UAC." if needs_elevation else ""))
            self._finish_record(record, status, exit_code=exit_code, verified=False,
                                restart_required=restart_required, needs_elevation=needs_elevation,
                                error=error)
            return

        # Exit code 0: always re-scan inventory and prove availability.
        verification = self._verify_installed(plan)
        verified = bool(verification.get("verified"))
        installed_version = verification.get("installed_version")
        if verified:
            status = "installed"
            error = ""
            if restart_required:
                record["restart_required"] = True
        elif restart_required:
            status = "restart_required"
            error = ("Installer exited 0 and reported that a restart is required, but the package "
                     "is not yet visible in the inventory. Restart Windows and re-check before use.")
        else:
            status = "unverified"
            error = ("Installer exited 0, but Talven could not confirm the package in the refreshed "
                     "device inventory. Treat the install as unverified, not successful.")
        self._finish_record(
            record, status, exit_code=exit_code, exit_code_raw=exit_code,
            verified=verified, installed_version=installed_version,
            verification=str(verification.get("detail") or ""),
            restart_required=restart_required,
            error=error,
        )

    def _verify_project_dependency(self, plan: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Prove a project-scoped dependency landed inside the selected project."""
        manager = str(plan.get("manager") or "")
        scope = str(plan.get("scope") or "")
        project_dir = plan.get("project_dir")
        package = plan.get("package") or {}
        spec = str(package.get("id") or package.get("name") or "")
        if manager not in {"pip", "npm", "cargo"} or scope != "project" or not project_dir:
            return None
        project = Path(str(project_dir))
        if manager == "npm":
            if spec.startswith("@"):
                parts = spec.split("@")
                base_name = "@" + parts[1] if len(parts) > 1 and parts[1] else spec
            else:
                base_name = spec.split("@")[0]
            module = project / "node_modules" / Path(*base_name.split("/"))
            if module.is_dir():
                return {"verified": True, "installed_version": "see project package metadata",
                        "detail": f"Project evidence: '{base_name}' exists at {module} after npm exited 0."}
            pkg_json = project / "package.json"
            if pkg_json.is_file():
                try:
                    data = json.loads(pkg_json.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
                if isinstance(data, dict):
                    for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                        deps = data.get(section)
                        if isinstance(deps, dict) and base_name in deps:
                            return {"verified": True, "installed_version": str(deps[base_name]),
                                    "detail": (f"Project evidence: '{base_name}' is recorded in "
                                               f"package.json {section} after npm exited 0.")}
            return {"verified": False, "installed_version": None,
                    "detail": (f"Project evidence: '{base_name}' was not found under {module} or in "
                               "package.json after npm exited 0.")}
        if manager == "cargo":
            crate = re.split(r"[<>=!~@\[\s]", spec.strip())[0].strip()
            cargo_toml = project / "Cargo.toml"
            if crate and cargo_toml.is_file():
                try:
                    text = cargo_toml.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    text = ""
                if re.search(r"(?m)^\s*" + re.escape(crate) + r"\s*=", text):
                    return {"verified": True, "installed_version": "see Cargo.toml",
                            "detail": f"Project evidence: '{crate}' is recorded in {cargo_toml} after cargo exited 0."}
            return {"verified": False, "installed_version": None,
                    "detail": f"Project evidence: '{crate}' was not found in {cargo_toml} after cargo exited 0."}
        if manager == "pip":
            venv = None
            if (project / ".venv").is_dir():
                venv = project / ".venv"
            elif (project / "venv").is_dir():
                venv = project / "venv"
            if venv is None:
                return None  # shared Python environment: fall back to device inventory
            base = re.split(r"[=<>!~;\[\s]", spec.strip())[0]
            if not base:
                return {"verified": False, "installed_version": None,
                        "detail": "No package name was recorded to verify."}
            norm = re.sub(r"[-_.]+", "_", base).lower()
            candidate_sites = list(venv.glob("Lib/site-packages")) + list(venv.glob("lib/python*/site-packages"))
            for site in candidate_sites:
                if not site.is_dir():
                    continue
                found = ((site / base).is_dir() or (site / norm).is_dir()
                         or any(site.glob(f"{norm}-*.dist-info")) or any(site.glob(f"{base}*.dist-info")))
                if found:
                    return {"verified": True, "installed_version": "see package metadata",
                            "detail": f"Project evidence: '{base}' found in {site} after pip exited 0."}
            return {"verified": False, "installed_version": None,
                    "detail": (f"Project evidence: '{base}' was not found in the project virtual "
                               "environment after pip exited 0.")}
        return None

    def _verify_installed(self, plan: Dict[str, Any]) -> Dict[str, Any]:
        project_result = self._verify_project_dependency(plan)
        if project_result is not None:
            return project_result
        package = plan.get("package") or {}
        try:
            snapshot = self._snapshot(force=True)
        except Exception as exc:
            return {"verified": False, "installed_version": None,
                    "detail": f"Inventory re-scan failed: {exc}"}
        if snapshot.get("error"):
            return {"verified": False, "installed_version": None,
                    "detail": f"Inventory re-scan failed: {snapshot.get('error')}"}
        matches = self._installed_matches(
            snapshot, package_id=str(package.get("id") or ""),
            package_name=str(package.get("name") or ""))
        if not matches:
            return {"verified": False, "installed_version": None,
                    "detail": (f"Rescanned inventory ({snapshot.get('captured_at') or 'now'}); "
                               f"'{package.get('name') or package.get('id')}' was not found.")}
        versions = [str(item.get("version") or "unknown") for item in matches]
        return {
            "verified": True,
            "installed_version": versions[0],
            "detail": (f"Rescanned inventory ({snapshot.get('captured_at') or 'now'}); found "
                       + ", ".join(f"{m.get('name')} {m.get('version')}" for m in matches[:3])),
            "matches": matches,
        }

    def _public_install(self, record: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            snapshot = dict(record)
        snapshot.pop("started_epoch", None)
        snapshot.pop("finished_epoch", None)
        return snapshot

    def get_install(self, install_id: str, *, raw: bool = True) -> Dict[str, Any]:
        record = self._installs.get(str(install_id or ""))
        if record is None:
            return {"ok": False, "status": "not_found",
                    "error": f"No installation record with id {install_id}."}
        snapshot = self._public_install(record)
        result: Dict[str, Any] = {
            "ok": snapshot.get("status") == "installed" and bool(snapshot.get("verified")),
            "success": snapshot.get("status") == "installed" and bool(snapshot.get("verified")),
            **snapshot,
        }
        if not raw:
            result.setdefault("install_id", snapshot.get("id"))
        return result

    def recent_installs(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._install_order))[:max(1, int(limit))]
        return [self._public_install(self._installs[iid]) for iid in ids if iid in self._installs]

    def cancel_install(self, install_id: str, timeout: float = 5.0) -> Dict[str, Any]:
        with self._lock:
            record = self._installs.get(str(install_id or ""))
            event = self._cancel_events.get(str(install_id or ""))
            if record is None:
                return {"ok": False, "status": "not_found",
                        "error": f"No installation record with id {install_id}."}
            if record.get("status") != "running":
                return {"ok": False, "status": record.get("status"),
                        "error": "The installation is no longer running."}
            if event is not None:
                event.set()
        deadline = time.time() + max(0.5, float(timeout))
        while time.time() < deadline:
            with self._lock:
                current = self._installs.get(str(install_id))
                if current is None or current.get("status") != "running":
                    return self.get_install(str(install_id))
            time.sleep(0.05)
        return {"ok": False, "status": "cancelling",
                "message": "Cancellation requested; waiting for the installer process tree to stop."}

    def read_log(self, install_id: str, max_chars: int = 2_000_000) -> str:
        with self._lock:
            record = self._installs.get(str(install_id or ""))
            path = record.get("full_log_path") if record else ""
        if not path:
            return ""
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")[:max_chars]
        except Exception:
            return ""

    def uninstall_guidance(self, package_id: str) -> Dict[str, Any]:
        """Guidance only — never removes anything (Section 20.11)."""
        snapshot = self._snapshot()
        matches = self._installed_matches(snapshot, package_id=package_id, package_name=package_id)
        guidance = self._uninstall_text("winget", package_id, str(package_id))
        return {
            "ok": True, "status": "guidance_only", "executed": False,
            "package": package_id, "installed_matches": matches,
            "uninstall": guidance,
            "message": "Talven never uninstalls automatically. Review the command and confirm it yourself.",
        }


def path_is_file(value: Any) -> bool:
    try:
        return bool(value) and Path(str(value)).is_file()
    except OSError:
        return False
