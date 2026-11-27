"""Small, dependency-free runtime telemetry for the ForgeAI desktop process."""
from __future__ import annotations

import os
import sys
import subprocess
import re
from typing import Any, Dict


def _windows_memory_bytes() -> int:
    """Return this process's working-set memory on Windows, or zero on error."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            ]

        # Configure the native signatures explicitly.  Without them ctypes
        # assumes 32-bit ``int`` arguments, truncating the pseudo-handle on
        # 64-bit Windows and making the call quietly return zero.
        get_current_process = ctypes.windll.kernel32.GetCurrentProcess
        get_current_process.argtypes = []
        get_current_process.restype = wintypes.HANDLE

        get_process_memory_info = ctypes.windll.psapi.GetProcessMemoryInfo
        get_process_memory_info.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
            wintypes.DWORD,
        ]
        get_process_memory_info.restype = wintypes.BOOL

        counters = PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        ok = get_process_memory_info(
            get_current_process(), ctypes.byref(counters), counters.cb,
        )
        return int(counters.WorkingSetSize) if ok else 0
    except Exception:
        return 0


def process_metrics() -> Dict[str, Any]:
    """A safe snapshot of the desktop application's own resource usage."""
    rss = _windows_memory_bytes()
    return {
        "pid": os.getpid(),
        "rss_bytes": rss,
        "rss_mib": round(rss / (1024 * 1024), 1) if rss else 0.0,
        "scope": "ForgeAI desktop process",
    }


def local_model_server_metrics() -> Dict[str, Any]:
    """Best-effort RAM snapshot for the local llama.cpp server.

    This intentionally uses Windows' built-in tasklist rather than adding a
    dependency such as psutil. The value is refreshed only on telemetry/model
    views, so the small subprocess cost is acceptable.
    """
    result: Dict[str, Any] = {"running": False, "rss_mib": 0.0, "processes": 0,
                              "scope": "local llama.cpp server"}
    if sys.platform != "win32":
        return result
    try:
        # ForgeAI is launched with pythonw.exe.  A plain subprocess call from
        # that GUI process can briefly create a visible console every time the
        # telemetry refreshes.  The RAM read is background-only, so explicitly
        # suppress a window on Windows.
        hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        completed = subprocess.run(
            ["tasklist", "/fi", "imagename eq llama-server.exe", "/fo", "csv", "/nh"],
            capture_output=True, text=True, timeout=3, check=False,
            creationflags=hidden,
        )
        lines = [line for line in completed.stdout.splitlines() if "llama-server" in line.casefold()]
        kib = 0
        for line in lines:
            # tasklist CSV has a localized memory column, but the numeric K
            # suffix is stable enough for a safe best-effort reading.
            match = re.search(r'"([\d,]+)\s*K"\s*$', line, re.I)
            if match:
                kib += int(match.group(1).replace(",", ""))
        result.update({"running": bool(lines), "processes": len(lines),
                       "rss_mib": round(kib / 1024, 1)})
    except Exception:
        pass
    return result
