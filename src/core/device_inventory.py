"""Read-only Windows device inventory (Section 20.7).

The inventory answers "what is already on this machine?" without changing it.
Every fact carries its source; anything that cannot be measured reliably is
reported as ``unknown`` / ``None`` and is never treated as zero.  The service
deliberately never reads credentials, product/license keys, browser profile
secrets, or saved Wi-Fi passwords, and never uploads anything.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


PRIVACY_NOTE = (
    "Read-only local inventory. Talven does not collect or upload product keys, "
    "license keys, passwords, browser secrets, Wi-Fi passwords or credentials."
)

_INSTALL_DATE_KEYS = ("InstallDate", "InstallLocation", "DisplayVersion")


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _no_window() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0) or 0)


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _run_probe(args: Sequence[str], timeout: float = 6.0) -> Dict[str, Any]:
    """Run a short read-only probe. Never raises; failures stay visible."""
    try:
        proc = subprocess.run(
            list(args), capture_output=True, text=True, timeout=timeout,
            creationflags=_no_window(),
        )
        return {
            "returncode": proc.returncode,
            "stdout": str(proc.stdout or ""),
            "stderr": str(proc.stderr or ""),
            "error": "",
        }
    except FileNotFoundError:
        return {"returncode": None, "stdout": "", "stderr": "", "error": "not found"}
    except subprocess.TimeoutExpired:
        return {"returncode": None, "stdout": "", "stderr": "", "error": "timed out"}
    except OSError as exc:
        return {"returncode": None, "stdout": "", "stderr": "", "error": str(exc)}


def extract_version(text: str) -> str:
    """Return a concise version string from command output or ``unknown``."""
    for raw in str(text or "").splitlines():
        line = _clean(raw)
        if not line:
            continue
        # Prefer an explicit dotted version token when one is present.
        match = re.search(r"\bv?\d+(?:\.\d+){1,4}(?:[-+._][\w.-]+)?\b", line)
        if match:
            token = match.group(0)
            start = line.find(token)
            # Keep product names such as "git version 2.45.1" readable.
            if len(line) <= 90 and start <= 40:
                return line[:120]
            return token[:120]
        return line[:120]
    return "unknown"


# ---------------------------------------------------------------------------
# Pure parsers (unit-testable without touching the host)
# ---------------------------------------------------------------------------

def parse_uninstall_entries(rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalise uninstall-registry rows and remove duplicate entries.

    Rows without a display name, system components, and update/hotfix packages
    are skipped.  Exact duplicates (case-insensitive name + version) collapse
    to one entry with merged installer locations.
    """
    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = _clean(row.get("DisplayName") or row.get("name"))
        if not name:
            continue
        if str(row.get("SystemComponent") or "").strip() in {"1", "true", "True"}:
            continue
        if row.get("ParentKeyName"):
            continue
        release = _clean(row.get("ReleaseType"))
        if release.lower() in {"update", "security update", "hotfix", "update rollup"}:
            continue
        version = _clean(row.get("DisplayVersion") or row.get("version")) or "unknown"
        publisher = _clean(row.get("Publisher") or row.get("publisher")) or "unknown"
        location = _clean(row.get("InstallLocation") or row.get("location"))
        key = (name.casefold(), version.casefold())
        existing = merged.get(key)
        if existing is None:
            merged[key] = {
                "name": name,
                "version": version,
                "publisher": publisher,
                "location": location,
                "install_date": _clean(row.get("InstallDate")) or "unknown",
                "source": _clean(row.get("source")) or "uninstall_registry",
            }
        else:
            if existing["publisher"] == "unknown" and publisher != "unknown":
                existing["publisher"] = publisher
            if not existing["location"] and location:
                existing["location"] = location
    return sorted(merged.values(), key=lambda item: (item["name"].casefold(), item["version"]))


def parse_appx_packages(payload: Any) -> List[Dict[str, Any]]:
    """Parse ``Get-AppxPackage`` JSON (dict or list) into app rows."""
    data = payload
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    rows: List[Dict[str, Any]] = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("Name"))
        if not name:
            continue
        key = (name.casefold(), _clean(item.get("Version")).casefold())
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "name": name,
            "version": _clean(item.get("Version")) or "unknown",
            "publisher": _clean(item.get("Publisher")) or "unknown",
            "source": "appx",
        })
    return rows


def parse_winget_list(text: str) -> List[Dict[str, Any]]:
    """Parse the table printed by ``winget list``.

    winget pads columns with variable-width whitespace and localises headers,
    so the parser skips separators/headers and extracts name/id/version from
    any line that looks like a package row.  When the layout is ambiguous it
    returns fewer rows rather than inventing values.
    """
    rows: List[Dict[str, Any]] = []
    for raw in str(text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        lowered = stripped.casefold()
        if lowered.startswith("name ") or set(stripped) <= set("- ") or "no installed package" in lowered:
            continue
        if stripped.startswith("\\") or stripped.startswith("|"):
            continue
        parts = [part.strip() for part in re.split(r"\s{2,}", stripped) if part.strip()]
        if len(parts) < 2:
            continue
        name = parts[0]
        if not name or len(name) > 200:
            continue
        identifier = ""
        version = "unknown"
        if len(parts) >= 3:
            identifier = parts[1]
            version = parts[2] or "unknown"
        else:
            candidate = parts[1]
            if re.search(r"\d+\.\d+", candidate):
                version = candidate
            else:
                identifier = candidate
        rows.append({
            "name": name,
            "id": identifier,
            "version": version,
            "publisher": "unknown",
            "source": "winget",
        })
    return rows


def parse_start_menu_shortcuts(payload: Any) -> List[Dict[str, Any]]:
    """Parse WScript.Shell shortcut JSON into app entries."""
    data = payload
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    rows: List[Dict[str, Any]] = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        name = _clean(item.get("Name"))
        target = _clean(item.get("TargetPath") or item.get("Target"))
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "name": re.sub(r"\.lnk$", "", name, flags=re.IGNORECASE),
            "version": "unknown",
            "publisher": "unknown",
            "target": target,
            "source": "start_menu",
        })
    return rows


def parse_display_monitors(rects: Iterable[Sequence[int]]) -> List[Dict[str, Any]]:
    displays: List[Dict[str, Any]] = []
    for rect in rects or []:
        try:
            left, top, right, bottom = (int(v) for v in rect)
        except (TypeError, ValueError):
            continue
        width, height = right - left, bottom - top
        if width <= 0 or height <= 0:
            continue
        displays.append({
            "width": width, "height": height,
            "primary": left == 0 and top == 0,
            "bounds": {"left": left, "top": top, "right": right, "bottom": bottom},
        })
    if displays and not any(d["primary"] for d in displays):
        displays[0]["primary"] = True
    return displays


# ---------------------------------------------------------------------------
# Windows readers (degrade to unknown/unavailable, never guess)
# ---------------------------------------------------------------------------

def read_uninstall_registry() -> Dict[str, Any]:
    if sys.platform != "win32":
        return {"available": False, "items": [], "error": "Windows registry unavailable on this platform."}
    try:
        import winreg
    except Exception as exc:
        return {"available": False, "items": [], "error": str(exc)}
    rows: List[Dict[str, Any]] = []
    errors: List[str] = []
    views = (
        (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_64KEY),
        (r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", winreg.KEY_WOW64_32KEY),
    )
    names = ("DisplayName", "DisplayVersion", "Publisher", "InstallLocation",
             "InstallDate", "SystemComponent", "ParentKeyName", "ReleaseType")
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey, view in views:
            try:
                root = winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with root:
                index = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(root, index)
                        index += 1
                    except OSError:
                        break
                    try:
                        child = winreg.OpenKey(root, child_name)
                    except OSError:
                        continue
                    with child:
                        item: Dict[str, Any] = {}
                        for value_name in names:
                            try:
                                value, _kind = winreg.QueryValueEx(child, value_name)
                                item[value_name] = value
                            except OSError:
                                continue
                        if item:
                            rows.append(item)
    try:
        items = parse_uninstall_entries(rows)
    except Exception as exc:  # defensive: never break snapshot on one bad row
        errors.append(str(exc))
        items = []
    return {"available": not errors, "items": items,
            "error": "; ".join(errors) if errors else ""}


def _run_powershell_json(script: str, timeout: float = 15.0) -> Dict[str, Any]:
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if not shell:
        return {"ok": False, "data": None, "error": "PowerShell not available."}
    try:
        proc = subprocess.run(
            [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + script],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8",
            errors="replace", creationflags=_no_window(),
        )
    except Exception as exc:
        return {"ok": False, "data": None, "error": str(exc)}
    if proc.returncode != 0:
        return {"ok": False, "data": None,
                "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]}
    text = (proc.stdout or "").strip()
    if not text:
        return {"ok": True, "data": [], "error": ""}
    try:
        return {"ok": True, "data": json.loads(text), "error": ""}
    except ValueError as exc:
        return {"ok": False, "data": None, "error": f"Unparseable JSON: {exc}"}


def read_appx_packages(runner: Optional[Callable[[str], Dict[str, Any]]] = None) -> Dict[str, Any]:
    runner = runner or _run_powershell_json
    result = runner(
        "Get-AppxPackage | Select-Object Name,Version,Publisher | ConvertTo-Json -Compress")
    if not result.get("ok"):
        return {"available": False, "items": [], "error": str(result.get("error") or "unavailable")}
    items = parse_appx_packages(result.get("data"))
    # AppX packages would otherwise duplicate desktop entries with long names.
    return {"available": True, "items": items, "error": ""}


def read_start_menu_shortcuts(runner: Optional[Callable[[str], Dict[str, Any]]] = None) -> Dict[str, Any]:
    runner = runner or _run_powershell_json
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$sh = New-Object -ComObject WScript.Shell;"
        "$dirs = @($env:ProgramData + '\\Microsoft\\Windows\\Start Menu\\Programs', "
        "$env:APPDATA + '\\Microsoft\\Windows\\Start Menu\\Programs');"
        "$rows = @();"
        "foreach ($d in $dirs) { if (Test-Path $d) { "
        "Get-ChildItem -Path $d -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | "
        "Select-Object -First 250 | ForEach-Object { "
        "$lnk = $sh.CreateShortcut($_.FullName); "
        "$rows += [pscustomobject]@{Name=$_.BaseName; TargetPath=$lnk.TargetPath} } } };"
        "$rows | ConvertTo-Json -Compress"
    )
    result = runner(script)
    if not result.get("ok"):
        return {"available": False, "items": [], "error": str(result.get("error") or "unavailable")}
    return {"available": True, "items": parse_start_menu_shortcuts(result.get("data")), "error": ""}


def read_winget_inventory() -> Dict[str, Any]:
    exe = shutil.which("winget")
    if not exe:
        return {"available": False, "items": [], "error": "winget is not installed."}
    probe = _run_probe(
        [exe, "list", "--disable-interactivity", "--accept-source-agreements"],
        timeout=25.0,
    )
    if probe.get("returncode") != 0 or probe.get("error"):
        return {"available": False, "items": [],
                "error": probe.get("error") or f"winget list exited {probe.get('returncode')}"}
    return {"available": True, "items": parse_winget_list(probe.get("stdout", "")), "error": ""}


def default_system_info() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "platform": f"{platform.system()} {platform.release()}",
        "architecture": platform.machine() or "unknown",
        "name": "unknown",
        "edition": "unknown",
        "version": "unknown",
        "build": "unknown",
        "source": "platform",
    }
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion",
            ) as key:
                values: Dict[str, Any] = {}
                for name in ("ProductName", "EditionID", "DisplayVersion",
                             "ReleaseId", "CurrentBuild", "UBR"):
                    try:
                        values[name] = winreg.QueryValueEx(key, name)[0]
                    except OSError:
                        continue
            info["name"] = _clean(values.get("ProductName")) or "unknown"
            info["edition"] = _clean(values.get("EditionID")) or "unknown"
            info["version"] = _clean(
                values.get("DisplayVersion") or values.get("ReleaseId")) or "unknown"
            build = _clean(values.get("CurrentBuild"))
            ubr = _clean(values.get("UBR"))
            info["build"] = f"{build}.{ubr}" if build and ubr else (build or "unknown")
            info["source"] = "registry"
        except Exception as exc:
            info["error"] = str(exc)
    return info


def default_displays() -> Dict[str, Any]:
    if sys.platform != "win32":
        return {"available": False, "items": [], "error": "Display enumeration is Windows-only."}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        rects: List[Tuple[int, int, int, int]] = []

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        monitor_proc_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
            ctypes.POINTER(RECT), wintypes.LPARAM)

        def _collect(hmonitor, _hdc, _rect, _data):
            info = RECT()
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                rects.append((info.left, info.top, info.right, info.bottom))
            return True

        callback = monitor_proc_type(_collect)
        user32.EnumDisplayMonitors(0, 0, callback, 0)
        items = parse_display_monitors(rects)
        if not items:
            width = int(user32.GetSystemMetrics(0) or 0)
            height = int(user32.GetSystemMetrics(1) or 0)
            if width > 0 and height > 0:
                items = parse_display_monitors([(0, 0, width, height)])
        return {"available": bool(items), "items": items,
                "error": "" if items else "Display enumeration returned no monitors."}
    except Exception as exc:
        return {"available": False, "items": [], "error": str(exc)}


def default_power() -> Dict[str, Any]:
    try:
        import psutil
        battery = psutil.sensors_battery()
    except Exception as exc:
        return {"available": False, "percent": None, "plugged": None,
                "note": f"Power telemetry unavailable: {exc}"}
    if battery is None:
        return {"available": False, "percent": None, "plugged": None,
                "note": "No battery telemetry exposed (desktop or unsupported device)."}
    return {
        "available": True,
        "percent": round(float(battery.percent), 1),
        "plugged": bool(battery.power_plugged),
        "secs_left": None if battery.secsleft in (-1, -2, None) else int(battery.secsleft),
        "source": "psutil.sensors_battery",
    }


def default_disks() -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in str(part.opts).lower():
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            items.append({
                "device": part.device,
                "mountpoint": part.mountpoint,
                "fstype": part.fstype,
                "total_gib": round(usage.total / (1024 ** 3), 1),
                "free_gib": round(usage.free / (1024 ** 3), 1),
                "used_percent": round(float(usage.percent), 1),
                "source": "psutil",
            })
    except Exception as exc:
        return {"available": False, "items": [], "error": str(exc)}
    return {"available": True, "items": items, "error": ""}


_SYSTEM_USER_SUFFIXES = ("\\system", "\\local service", "\\network service")
_SYSTEM_PROCESS_NAMES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "services.exe",
    "lsass.exe", "lsaiso.exe", "winlogon.exe", "svchost.exe", "dwm.exe",
    "fontdrvhost.exe", "memory compression", "system idle process",
}


def default_processes(limit: int = 60, owned_pids: Optional[Iterable[int]] = None) -> Dict[str, Any]:
    try:
        import psutil
    except Exception as exc:
        return {"available": False, "items": [], "total": None,
                "talven_children": [], "error": str(exc)}
    owned = {int(pid) for pid in (owned_pids or []) if str(pid).isdigit()}
    current_pid = os.getpid()
    owned.add(current_pid)
    try:
        parent = psutil.Process(current_pid)
        for _ in range(3):
            try:
                parent = parent.parent()
                if parent is not None:
                    owned.add(parent.pid)
            except Exception:
                break
        for child in psutil.Process(current_pid).children(recursive=True):
            owned.add(child.pid)
    except Exception:
        pass
    rows: List[Dict[str, Any]] = []
    total = 0
    for proc in psutil.process_iter(
            attrs=["pid", "name", "username", "memory_info", "exe", "status"]):
        total += 1
        try:
            info = proc.info
            pid = int(info.get("pid") or 0)
            name = _clean(info.get("name")) or "unknown"
            username = _clean(info.get("username"))
            memory = info.get("memory_info")
            memory_mb = round(float(getattr(memory, "rss", 0) or 0) / (1024 * 1024), 1)
            if pid == 0:
                kind = "system_service"
            elif pid in owned:
                kind = "talven_child"
            elif (name.casefold() in _SYSTEM_PROCESS_NAMES
                  or username.casefold().endswith(_SYSTEM_USER_SUFFIXES)):
                kind = "system_service"
            else:
                kind = "user_application"
            rows.append({
                "pid": pid,
                "name": name,
                "username": username or "unknown",
                "memory_mb": memory_mb,
                "exe": str(info.get("exe") or ""),
                "status": str(info.get("status") or "unknown"),
                "kind": kind,
            })
        except Exception:
            continue
    rows.sort(key=lambda item: (-item["memory_mb"], item["name"].casefold()))
    children = [row for row in rows if row["kind"] == "talven_child"]
    return {
        "available": True,
        "total": total,
        "items": rows[:max(1, int(limit))],
        "talven_children": children,
        "error": "",
    }


# ---------------------------------------------------------------------------
# Development tools / runtimes
# ---------------------------------------------------------------------------

_BROWSER_PATHS = {
    "chrome": (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ),
    "msedge": (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ),
}

DEV_TOOL_SPECS: Tuple[Dict[str, Any], ...] = (
    {"id": "python", "label": "Python", "commands": ("python", "python3", "py"), "probe": ["--version"]},
    {"id": "pip", "label": "pip", "commands": ("pip", "pip3"), "probe": ["--version"]},
    {"id": "git", "label": "Git", "commands": ("git",), "probe": ["--version"]},
    {"id": "cargo", "label": "Rust Cargo", "commands": ("cargo",), "probe": ["--version"]},
    {"id": "rustc", "label": "Rust compiler", "commands": ("rustc",), "probe": ["--version"]},
    {"id": "node", "label": "Node.js", "commands": ("node",), "probe": ["--version"]},
    {"id": "npm", "label": "npm", "commands": ("npm",), "probe": ["--version"]},
    {"id": "java", "label": "Java", "commands": ("java",), "probe": ["-version"]},
    {"id": "javac", "label": "Java compiler", "commands": ("javac",), "probe": ["-version"]},
    {"id": "dotnet", "label": ".NET", "commands": ("dotnet",), "probe": ["--version"]},
    {"id": "cmake", "label": "CMake", "commands": ("cmake",), "probe": ["--version"]},
    {"id": "msbuild", "label": "MSBuild", "commands": ("msbuild",), "probe": ["-version"]},
    {"id": "winget", "label": "Windows Package Manager (winget)", "commands": ("winget",), "probe": ["--version"]},
    {"id": "choco", "label": "Chocolatey", "commands": ("choco",), "probe": ["--version"]},
    {"id": "scoop", "label": "Scoop", "commands": ("scoop",), "probe": ["--version"]},
    {"id": "docker", "label": "Docker", "commands": ("docker",), "probe": ["--version"]},
    {"id": "code", "label": "Visual Studio Code", "commands": ("code",), "probe": ["--version"]},
    {"id": "pwsh", "label": "PowerShell", "commands": ("powershell", "pwsh"), "probe": ["-NoLogo", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"]},
    {"id": "chrome", "label": "Google Chrome", "paths": _BROWSER_PATHS["chrome"], "probe": []},
    {"id": "msedge", "label": "Microsoft Edge", "paths": _BROWSER_PATHS["msedge"], "probe": []},
    {"id": "llama_server", "label": "llama.cpp server (Talven runtime)",
     "paths": (str(Path(__file__).resolve().parents[2] / "runtime" / "llama" / "llama-server.exe"),),
     "probe": ["--version"]},
)


def discover_tools(
    which_fn: Optional[Callable[[str], Optional[str]]] = None,
    runner: Optional[Callable[..., Dict[str, Any]]] = None,
    exists_fn: Optional[Callable[[str], bool]] = None,
    specs: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Resolve each known development tool and validate the real executable."""
    which_fn = which_fn or shutil.which
    runner = runner or _run_probe
    exists_fn = exists_fn or (lambda value: Path(value).is_file())
    cache: Dict[str, Dict[str, Any]] = {}
    for spec in (specs if specs is not None else DEV_TOOL_SPECS):
        tool_id = spec["id"]
        path = ""
        origin = ""
        commands = list(spec.get("commands") or ())
        for command in commands:
            try:
                resolved = which_fn(command)
            except Exception:
                resolved = None
            if resolved and exists_fn(resolved):
                path, origin = str(resolved), f"PATH ({command})"
                break
            # On Windows, which("powershell") may resolve to a .bat wrapper;
            # only a validated file counts as available.
            if resolved and not exists_fn(resolved):
                continue
        if not path:
            for candidate in spec.get("paths") or ():
                if candidate and exists_fn(candidate):
                    path, origin = str(candidate), "known location"
                    break
        entry: Dict[str, Any] = {
            "id": tool_id,
            "name": spec.get("label", tool_id),
            "available": False,
            "path": "",
            "command": "",
            "version": None,
            "validated": False,
            "version_source": "none",
            "source": "",
        }
        if path:
            validated = bool(exists_fn(path))
            entry.update({
                "available": validated,
                "path": path,
                "command": Path(path).name,
                "validated": validated,
                "source": origin,
            })
            probe_args = list(spec.get("probe") or [])
            if validated and probe_args:
                try:
                    probe = runner([path, *probe_args], timeout=6.0)
                except TypeError:
                    probe = runner([path, *probe_args])
                except Exception as exc:
                    probe = {"returncode": None, "stdout": "", "stderr": "", "error": str(exc)}
                if isinstance(probe, dict):
                    output = (probe.get("stdout") or "") + "\n" + (probe.get("stderr") or "")
                    version = extract_version(output)
                    if probe.get("returncode") is None and not output.strip():
                        entry["version"] = "unknown"
                        entry["version_source"] = "probe failed: " + str(probe.get("error") or "no output")
                    else:
                        entry["version"] = version
                        entry["version_source"] = "version probe"
        cache[tool_id] = entry
    return cache


# ---------------------------------------------------------------------------
# DeviceInventory service
# ---------------------------------------------------------------------------

class DeviceInventory:
    """Cached, read-only device inventory with explicit freshness metadata."""

    def __init__(
        self,
        path: Optional[Path | str] = None,
        *,
        cache_ttl: int = 300,
        hardware_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        system_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        registry_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        appx_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        start_menu_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        winget_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        tools_fn: Optional[Callable[[], Dict[str, Dict[str, Any]]]] = None,
        processes_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        displays_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        power_fn: Optional[Callable[[], Dict[str, Any]]] = None,
        clock: Optional[Callable[[], float]] = None,
        owned_pids_fn: Optional[Callable[[], Iterable[int]]] = None,
    ) -> None:
        self.path = Path(path) if path else None
        self.cache_ttl = max(1, int(cache_ttl))
        self._clock = clock or time.time
        self._hardware_fn = hardware_fn
        self._system_fn = system_fn or default_system_info
        self._registry_fn = registry_fn or read_uninstall_registry
        self._appx_fn = appx_fn or read_appx_packages
        self._start_menu_fn = start_menu_fn or read_start_menu_shortcuts
        self._winget_fn = winget_fn or read_winget_inventory
        self._tools_fn = tools_fn or discover_tools
        self._owned_pids_fn = owned_pids_fn
        self._processes_fn = processes_fn
        self._displays_fn = displays_fn or default_displays
        self._power_fn = power_fn or default_power
        self._cache: Optional[Dict[str, Any]] = None
        self._cache_epoch: float = 0.0
        if self.path is not None and self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(stored, dict) and isinstance(stored.get("data"), dict):
                    self._cache = stored["data"]
                    self._cache_epoch = float(stored.get("epoch") or 0.0)
            except Exception:
                self._cache = None
                self._cache_epoch = 0.0

    # -- cache ---------------------------------------------------------
    def invalidate(self) -> None:
        self._cache = None
        self._cache_epoch = 0.0

    def age_seconds(self) -> Optional[float]:
        if self._cache is None:
            return None
        return max(0.0, float(self._clock()) - self._cache_epoch)

    def is_stale(self) -> bool:
        age = self.age_seconds()
        return age is None or age > self.cache_ttl

    def _hardware(self) -> Dict[str, Any]:
        if self._hardware_fn is not None:
            return self._hardware_fn()
        from src.core.hardware import detect_hardware
        return detect_hardware()

    def _processes(self) -> Dict[str, Any]:
        if self._processes_fn is not None:
            return self._processes_fn()
        owned = None
        if self._owned_pids_fn is not None:
            try:
                owned = list(self._owned_pids_fn() or [])
            except Exception:
                owned = None
        return default_processes(owned_pids=owned)

    # -- collection ----------------------------------------------------
    def collect(self) -> Dict[str, Any]:
        """Perform a fresh read-only scan and cache the result."""
        hardware = self._hardware()
        system = self._system_fn()
        unknown: List[str] = []
        sources: Dict[str, str] = {}

        def _safe(name: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
            try:
                result = fn()
                if isinstance(result, dict):
                    return result
            except Exception as exc:
                unknown.append(name)
                sources[name] = f"error: {exc}"
                return {"available": False, "items": [], "error": str(exc)}
            unknown.append(name)
            sources[name] = "invalid result"
            return {"available": False, "items": [], "error": "invalid result"}

        registry = _safe("uninstall_registry", self._registry_fn)
        appx = _safe("appx", self._appx_fn)
        start_menu = _safe("start_menu", self._start_menu_fn)
        winget = _safe("winget_inventory", self._winget_fn)
        tools = _safe("dev_tools", self._tools_fn)
        tool_entries: Dict[str, Dict[str, Any]] = {
            key: value for key, value in tools.items()
            if isinstance(value, dict) and "available" in value
        }

        applications: List[Dict[str, Any]] = []
        seen_keys = set()

        def _add_apps(rows: Iterable[Dict[str, Any]], fallback_source: str) -> None:
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                name = _clean(row.get("name"))
                if not name:
                    continue
                version = _clean(row.get("version")) or "unknown"
                key = (name.casefold(), version.casefold())
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                applications.append({
                    "name": name,
                    "version": version,
                    "publisher": _clean(row.get("publisher")) or "unknown",
                    "source": _clean(row.get("source")) or fallback_source,
                    "location": _clean(row.get("location") or row.get("target") or ""),
                    "id": _clean(row.get("id")),
                })

        _add_apps(registry.get("items") or [], "uninstall_registry")
        _add_apps(appx.get("items") or [], "appx")
        _add_apps(winget.get("items") or [], "winget")
        _add_apps(start_menu.get("items") or [], "start_menu")
        applications.sort(key=lambda item: item["name"].casefold())

        sources.update({
            "uninstall_registry": "ok" if registry.get("available") else str(registry.get("error") or "unknown"),
            "appx": "ok" if appx.get("available") else str(appx.get("error") or "unknown"),
            "start_menu": "ok" if start_menu.get("available") else str(start_menu.get("error") or "unknown"),
            "winget_inventory": "ok" if winget.get("available") else str(winget.get("error") or "unknown"),
            "dev_tools": "ok" if tool_entries else "unknown",
        })

        displays = _safe("displays", self._displays_fn)
        power = _safe("power", self._power_fn)
        processes = _safe("processes", self._processes)
        disks = _safe("disks", default_disks)

        ram = dict(hardware.get("ram") or {}) if isinstance(hardware, dict) else {}
        storage = hardware.get("storage") if isinstance(hardware, dict) else {}
        runtime = dict(hardware.get("runtime") or {}) if isinstance(hardware, dict) else {}
        cpu = dict(hardware.get("cpu") or {}) if isinstance(hardware, dict) else {}
        gpus = list(hardware.get("gpus") or []) if isinstance(hardware, dict) else []
        if not ram.get("total_mib"):
            unknown.append("ram")
        if not gpus:
            sources["gpus"] = "no supported GPU telemetry reported (may be absent or unsupported)"
        if not power.get("available"):
            unknown.append("power")
        if not displays.get("available"):
            unknown.append("displays")
        if not disk_list_ok(disks, storage):
            unknown.append("disks")

        runtimes = {
            "python": {
                "available": True,
                "version": platform.python_version(),
                "path": sys.executable,
                "validated": Path(sys.executable).is_file(),
                "source": "running interpreter",
            },
        }
        for tool_id in ("node", "npm", "dotnet", "java", "cargo", "rustc", "git"):
            if tool_id in tool_entries:
                runtimes[tool_id] = dict(tool_entries[tool_id])
        capabilities = {
            "cpu_backend": bool(runtime.get("cpu", True)),
            "cuda": bool(runtime.get("cuda", False)),
            "vulkan": bool(runtime.get("vulkan", False)),
            "rocm": bool(runtime.get("rocm", False)),
            "llama_runtime_present": bool(runtime.get("runtime_present", False)),
            "backend_evidence": str(runtime.get("evidence") or "unknown"),
            "powershell": bool(tool_entries.get("pwsh", {}).get("available")),
            "browser_automation": {
                "chrome": bool(tool_entries.get("chrome", {}).get("available")),
                "edge": bool(tool_entries.get("msedge", {}).get("available")),
            },
            "package_manager": {
                "winget": bool(tool_entries.get("winget", {}).get("available")),
                "choco": bool(tool_entries.get("choco", {}).get("available")),
                "scoop": bool(tool_entries.get("scoop", {}).get("available")),
            },
            "source": "validated executable probes and runtime folder inspection",
        }
        apps_source_summary = {
            "uninstall_registry": len(registry.get("items") or []) if registry.get("available") else None,
            "appx": len(appx.get("items") or []) if appx.get("available") else None,
            "winget": len(winget.get("items") or []) if winget.get("available") else None,
            "start_menu": len(start_menu.get("items") or []) if start_menu.get("available") else None,
        }
        data: Dict[str, Any] = {
            "captured_at": _now_iso(),
            "captured_at_epoch": float(self._clock()),
            "cache_ttl_seconds": self.cache_ttl,
            "reading_kind": "measured",
            "read_only": True,
            "from_cache": False,
            "stale": False,
            "privacy_note": PRIVACY_NOTE,
            "os": system,
            "cpu": {
                "name": cpu.get("name") or "unknown",
                "logical_cores": cpu.get("logical_cores"),
                "physical_cores": cpu.get("physical_cores"),
                "source": cpu.get("source") or "unknown",
            },
            "ram": {
                "total_mib": ram.get("total_mib"),
                "available_mib": ram.get("available_mib"),
                "source": ram.get("source") or "unavailable",
            },
            "gpus": gpus,
            "disks": {
                "available": bool(disk_list_ok(disks, storage)),
                "items": list(disks.get("items") or []),
                "model_volume": storage if isinstance(storage, dict) else {},
                "error": str(disks.get("error") or ""),
            },
            "displays": {
                "available": bool(displays.get("available")),
                "items": list(displays.get("items") or []),
                "error": str(displays.get("error") or ""),
            },
            "power": power,
            "runtime": runtime,
            "capabilities": capabilities,
            "dev_tools": tool_entries,
            "runtimes": runtimes,
            "applications": applications,
            "application_counts": {
                "total": len(applications),
                "by_source": apps_source_summary,
            },
            "processes": {
                "available": bool(processes.get("available")),
                "total": processes.get("total"),
                "items": list(processes.get("items") or []),
                "talven_children": list(processes.get("talven_children") or []),
                "error": str(processes.get("error") or ""),
                "note": "System services are labelled separately from user applications and Talven-owned child processes.",
            },
            "unknown_fields": sorted(set(unknown)),
            "sources": sources,
            "workspace_discovery": {
                "enabled": False,
                "note": "Optional project/workspace discovery is not enabled; private folders, cloud credentials and browser profiles are excluded by default.",
            },
        }
        self._cache = data
        self._cache_epoch = float(self._clock())
        self._persist()
        return copy.deepcopy(data)

    def _persist(self) -> None:
        if self.path is None or self._cache is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(self.path.suffix + ".tmp")
            temp.write_text(json.dumps({
                "epoch": self._cache_epoch,
                "data": self._cache,
            }, ensure_ascii=False), encoding="utf-8")
            temp.replace(self.path)
        except Exception:
            pass

    def peek(self) -> Optional[Dict[str, Any]]:
        """Return the cached snapshot (with freshness flags) without scanning."""
        if self._cache is None:
            return None
        age = self.age_seconds()
        data = copy.deepcopy(self._cache)
        data["from_cache"] = True
        data["stale"] = bool(age is None or age > self.cache_ttl)
        data["cache_age_seconds"] = round(age, 1) if age is not None else None
        return data

    def snapshot(self, force: bool = False) -> Dict[str, Any]:
        """Return the inventory. Cached copies are returned only while fresh."""
        age = self.age_seconds()
        if not force and self._cache is not None and age is not None and age <= self.cache_ttl:
            data = copy.deepcopy(self._cache)
            data["from_cache"] = True
            data["stale"] = False
            data["cache_age_seconds"] = round(age, 1)
            return data
        data = self.collect()
        data["from_cache"] = False
        data["stale"] = False
        data["cache_age_seconds"] = 0.0
        return copy.deepcopy(data)

    # -- queries -------------------------------------------------------
    def find_installed(self, query: str) -> List[Dict[str, Any]]:
        """Search applications and development tools without rescanning."""
        needle = _clean(query).casefold()
        if not needle:
            return []
        data = self.snapshot()
        matches: List[Dict[str, Any]] = []
        for app in data.get("applications", []):
            haystack = " ".join(str(app.get(key) or "") for key in ("name", "publisher", "id", "version")).casefold()
            if needle in haystack:
                matches.append({**app, "kind": "application"})
        for tool_id, tool in (data.get("dev_tools") or {}).items():
            if not tool.get("available"):
                continue
            haystack = " ".join(str(tool.get(key) or "") for key in ("id", "name", "command", "path")).casefold()
            if needle in haystack:
                matches.append({
                    "name": tool.get("name") or tool_id,
                    "version": tool.get("version") or "unknown",
                    "publisher": "unknown",
                    "source": "dev_tools",
                    "location": tool.get("path") or "",
                    "id": tool_id,
                    "kind": "tool",
                })
        return matches

    def has_tool(self, tool_id: str) -> bool:
        data = self.snapshot()
        entry = (data.get("dev_tools") or {}).get(str(tool_id))
        if isinstance(entry, dict):
            return bool(entry.get("available"))
        check = self.collect()
        entry = (check.get("dev_tools") or {}).get(str(tool_id))
        return bool(isinstance(entry, dict) and entry.get("available"))

    def get_tool(self, tool_id: str) -> Optional[Dict[str, Any]]:
        data = self.snapshot()
        entry = (data.get("dev_tools") or {}).get(str(tool_id))
        return copy.deepcopy(entry) if isinstance(entry, dict) else None

    def summary(self) -> Dict[str, Any]:
        data = self.snapshot()
        os_info = data.get("os") or {}
        ram = data.get("ram") or {}
        apps = data.get("applications") or []
        tools = data.get("dev_tools") or {}
        available_tools = [entry.get("name") for entry in tools.values()
                           if isinstance(entry, dict) and entry.get("available")]
        return {
            "captured_at": data.get("captured_at"),
            "from_cache": data.get("from_cache", False),
            "stale": data.get("stale", False),
            "os": os_info.get("name", "unknown"),
            "build": os_info.get("build", "unknown"),
            "cpu": (data.get("cpu") or {}).get("name", "unknown"),
            "ram_total_mib": ram.get("total_mib"),
            "gpus": [gpu.get("name", "unknown") for gpu in data.get("gpus") or []],
            "application_count": len(apps),
            "available_tools": available_tools,
            "unknown_fields": list(data.get("unknown_fields") or []),
            "privacy_note": PRIVACY_NOTE,
        }


def disk_list_ok(disks: Dict[str, Any], storage: Any) -> bool:
    if isinstance(disks, dict) and disks.get("items"):
        return True
    return bool(isinstance(storage, dict) and storage.get("free_mib") is not None)
