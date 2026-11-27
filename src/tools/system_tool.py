"""ForgeAI system tool: professional device interaction.

Read the machine (OS/CPU/memory/disk), list and inspect processes,
terminate only non-critical processes by PID, and raise user
notifications. Everything here is observable and guarded:

- sysinfo/processes/process_info: pure reads, always allowed.
- terminate: refuses system PIDs and critical Windows processes, and
  requires an exact PID (never a name) so a typo cannot kill the
  wrong process.
- notify: attention beep + receipt the agent relays in chat.
"""
from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import time
from typing import Any, Dict, List

# Boot time anchor for uptime (process start).
_BOOT_TIME = time.time()

# Notification beep on/off (Settings → Advanced → Notification sound).
_NOTIFY_SOUND = True


def set_notify_sound(enabled: bool) -> None:
    global _NOTIFY_SOUND
    _NOTIFY_SOUND = bool(enabled)

_PROTECTED_PIDS = {0, 4}
_PROTECTED_NAMES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe",
    "services.exe", "lsass.exe", "lsaiso.exe", "winlogon.exe",
    "fontdrvhost.exe", "dwm.exe", "explorer.exe", "taskhostw.exe",
    "sihost.exe", "ctfmon.exe", "svchost.exe", "conhost.exe",
    "idle",
}


def _memory_status() -> Dict[str, Any]:
    try:
        class _Mem(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        mem = _Mem()
        mem.dwLength = ctypes.sizeof(_Mem)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            total_gb = mem.ullTotalPhys / (1024 ** 3)
            avail_gb = mem.ullAvailPhys / (1024 ** 3)
            return {"total_gb": round(total_gb, 1), "available_gb": round(avail_gb, 1),
                    "load_percent": int(mem.dwMemoryLoad)}
    except Exception:
        pass
    return {}


def sysinfo() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "os": f"{platform.system()} {platform.release()} ({platform.version()})",
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu_count": os.cpu_count() or 0,
        "python": platform.python_version(),
    }
    try:
        import socket as _socket
        info["hostname"] = _socket.gethostname()
        info["local_ip"] = _socket.gethostbyname(info["hostname"])
    except Exception:
        pass
    try:
        path_dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
        info["path_dirs"] = len(path_dirs)
    except Exception:
        pass
    info["memory"] = _memory_status()
    try:
        total, used, free = shutil.disk_usage(os.path.expandvars("%SystemDrive%\\"))
        info["disk"] = {"total_gb": round(total / 1024 ** 3, 1),
                        "free_gb": round(free / 1024 ** 3, 1)}
    except Exception:
        info["disk"] = {}
    try:
        info["uptime_hours"] = round((time.time() - _BOOT_TIME) / 3600, 2)
    except Exception:
        pass
    return info


def _tasklist() -> List[Dict[str, Any]]:
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"], capture_output=True,
            text=True, timeout=20, shell=False)
        if out.returncode != 0:
            return []
        import csv as _csv
        import io as _io
        rows = []
        for row in _csv.reader(_io.StringIO(out.stdout)):
            if len(row) < 5:
                continue
            try:
                mem_kb = int(str(row[4]).replace(",", "").replace(" K", "").strip() or 0)
            except Exception:
                mem_kb = 0
            try:
                pid = int(row[1])
            except Exception:
                continue
            rows.append({"name": row[0], "pid": pid, "memory_mb": round(mem_kb / 1024, 1)})
        return rows
    except Exception:
        return []


def processes(top: int = 30) -> Dict[str, Any]:
    rows = _tasklist()
    rows.sort(key=lambda r: r["memory_mb"], reverse=True)
    top = min(max(int(top or 30), 1), 200)
    return {"success": True, "count": len(rows), "top": rows[:top]}


def process_info(pid: int) -> Dict[str, Any]:
    try:
        pid = int(pid)
    except Exception:
        return {"success": False, "error": "PID must be an integer."}
    for row in _tasklist():
        if row["pid"] == pid:
            return {"success": True, "process": row,
                    "protected": row["name"].lower() in _PROTECTED_NAMES}
    return {"success": False, "error": f"No process with PID {pid}."}


def terminate(pid: int) -> Dict[str, Any]:
    try:
        pid = int(pid)
    except Exception:
        return {"success": False, "error": "PID must be an integer."}
    if pid in _PROTECTED_PIDS:
        return {"success": False, "error": f"PID {pid} is a system process and is protected."}
    info = process_info(pid)
    if not info.get("success"):
        return info
    name = str(info["process"]["name"])
    if name.lower() in _PROTECTED_NAMES:
        return {"success": False,
                "error": f"{name} (PID {pid}) is critical to Windows and is protected."}
    try:
        PROCESS_TERMINATE = 0x0001
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            return {"success": False, "error": f"Cannot open PID {pid} (access denied or exited)."}
        try:
            ok = ctypes.windll.kernel32.TerminateProcess(handle, 1)
            return {"success": bool(ok),
                    "message": f"Terminated {name} (PID {pid})." if ok
                    else f"TerminateProcess failed for PID {pid}."}
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception as exc:
        return {"success": False, "error": str(exc)}


def notify(text: str) -> Dict[str, Any]:
    """Raise a user-attention signal. Returns a receipt the agent relays."""
    text = str(text or "").strip()[:300]
    if not text:
        return {"success": False, "error": "Notification text required."}
    sounded = False
    if _NOTIFY_SOUND:
        try:
            ctypes.windll.user32.MessageBeep(0x00000040)  # MB_ICONASTERISK
            sounded = True
        except Exception:
            pass
    return {"success": True, "notified": text,
            "sounded": sounded,
            "at": time.strftime("%Y-%m-%d %H:%M:%S")}


class SystemTool:
    """Device interaction: sysinfo, processes, process_info, terminate, notify."""

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return str(inputs.get("action", "")) in {
            "sysinfo", "processes", "process_info", "terminate", "notify"}

    def execute(self, project_id, inputs, project_path=None):
        action = str(inputs.get("action", ""))
        try:
            if action == "sysinfo":
                return {"success": True, **sysinfo()}
            if action == "processes":
                return processes(inputs.get("top", 30))
            if action == "process_info":
                return process_info(inputs.get("pid", -1))
            if action == "terminate":
                return terminate(inputs.get("pid", -1))
            if action == "notify":
                return notify(inputs.get("text", ""))
            return {"success": False,
                    "error": "Unknown system action. Use sysinfo | processes | process_info | terminate | notify."}
        except Exception as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}
