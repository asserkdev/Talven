"""Honest local hardware detection for model-fit preflight.

Every number is either measured, explicitly estimated, or ``None``/``unknown``.
Missing telemetry is never reported as zero.  GPU support is only claimed when
a vendor tool actually reports it; the bundled llama.cpp build is inspected for
CUDA/Vulkan/ROCm helper DLLs before Talven says an offload backend exists.
"""
from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = PROJECT_ROOT / "runtime" / "llama"


def _windows_memory() -> Dict[str, Optional[int]]:
    if sys.platform != "win32":
        return {"total_mib": None, "available_mib": None}

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return {
                "total_mib": int(status.ullTotalPhys // (1024 * 1024)),
                "available_mib": int(status.ullAvailPhys // (1024 * 1024)),
            }
    except Exception:
        pass
    return {"total_mib": None, "available_mib": None}


def _psutil_memory() -> Dict[str, Optional[int]]:
    try:
        import psutil  # optional
        mem = psutil.virtual_memory()
        return {"total_mib": int(mem.total // (1024 * 1024)),
                "available_mib": int(mem.available // (1024 * 1024))}
    except Exception:
        return {"total_mib": None, "available_mib": None}


def _cpu_name() -> str:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                if value:
                    return str(value).strip()
        except Exception:
            pass
    return platform.processor() or platform.machine() or "unknown"


def _physical_cores() -> Optional[int]:
    try:
        import psutil
        return int(psutil.cpu_count(logical=False))
    except Exception:
        return None


def _nvidia_gpus() -> List[Dict[str, Any]]:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return []
    try:
        output = subprocess.run(
            [executable, "--query-gpu=name,memory.total,memory.free,driver_version",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return []
    if output.returncode != 0:
        return []
    gpus = []
    for line in output.stdout.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            total = int(float(parts[1]))
            free = int(float(parts[2]))
        except ValueError:
            total = free = None
        gpus.append({
            "vendor": "NVIDIA", "name": parts[0], "vram_total_mib": total,
            "vram_free_mib": free, "driver": parts[3],
            "source": "nvidia-smi",
        })
    return gpus


def _amd_intel_gpus() -> List[Dict[str, Any]]:
    """Report adapter names only; VRAM is unknown without a supported API."""
    if sys.platform != "win32":
        return []
    try:
        command = [
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_VideoController | "
            "Select-Object Name,AdapterRAM | ConvertTo-Json -Compress",
        ]
        output = subprocess.run(command, capture_output=True, text=True, timeout=10,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if output.returncode != 0 or not output.stdout.strip():
            return []
        data = json.loads(output.stdout)
        if isinstance(data, dict):
            data = [data]
        gpus = []
        for item in data:
            name = str(item.get("Name", "")).strip()
            if not name:
                continue
            # AdapterRAM is frequently 4 GB-capped/wrong; do not report it as VRAM.
            vendor = "AMD" if "amd" in name.lower() or "radeon" in name.lower() else (
                "Intel" if "intel" in name.lower() else "Unknown")
            gpus.append({"vendor": vendor, "name": name, "vram_total_mib": None,
                         "vram_free_mib": None, "source": "Win32_VideoController",
                         "note": "VRAM not measurable with this adapter API."})
        return gpus
    except Exception:
        return []


def _runtime_backends() -> Dict[str, Any]:
    files = []
    try:
        files = [item.name.lower() for item in RUNTIME_DIR.iterdir() if item.is_file()]
    except OSError:
        pass
    joined = " ".join(files)
    return {
        "cpu": True,
        "cuda": any("cuda" in name or "ggml-cuda" in name for name in files),
        "vulkan": any("vulkan" in name for name in files),
        "rocm": any("hip" in name or "rocm" in name for name in files),
        "runtime_present": (RUNTIME_DIR / "llama-server.exe").is_file(),
        "evidence": ("runtime/llama listing" if files else "runtime folder unavailable"),
        "note": (
            "This runtime advertises CPU only."
            if "cuda" not in joined and "vulkan" not in joined and "hip" not in joined
            else "GPU helper libraries were found; acceleration also requires a compatible driver."
        ),
    }


def detect_hardware(model_dir: Path | str | None = None) -> Dict[str, Any]:
    mem = _windows_memory()
    if mem["total_mib"] is None:
        mem = _psutil_memory()
    logical = os.cpu_count()
    gpus = _nvidia_gpus()
    if not gpus:
        gpus = _amd_intel_gpus()
    storage_path = Path(model_dir) if model_dir else PROJECT_ROOT / "models"
    try:
        storage_path.mkdir(parents=True, exist_ok=True)
        disk = shutil.disk_usage(storage_path)
        disk_info = {"path": str(storage_path), "total_mib": int(disk.total // (1024 * 1024)),
                     "free_mib": int(disk.free // (1024 * 1024))}
    except OSError:
        disk_info = {"path": str(storage_path), "total_mib": None, "free_mib": None}
    return {
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "cpu": {
            "name": _cpu_name(),
            "logical_cores": logical,
            "physical_cores": _physical_cores(),
            "source": "registry/psutil",
        },
        "ram": {
            "total_mib": mem["total_mib"],
            "available_mib": mem["available_mib"],
            "source": "GlobalMemoryStatusEx" if sys.platform == "win32" else "psutil",
        },
        "gpus": gpus,
        "storage": disk_info,
        "runtime": _runtime_backends(),
        "telemetry_note": (
            "RAM/VRAM values are live readings. Unknown values stay unknown; "
            "they are not treated as zero."
        ),
    }
