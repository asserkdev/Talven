"""Honest model-fit estimates for a GGUF file on *this* machine.

The catalogue knows a file's size and quantisation.  This module turns that into
a compatibility report without pretending to be precise: every derived number is
labelled as an estimate, unknown hardware stays unknown, and GPU offload is only
offered when the runtime actually ships a GPU backend *and* a vendor tool reports
VRAM.

Nothing here downloads or starts a model.  ``model_install`` uses the report as a
preflight so the UI can refuse an impossible install instead of failing halfway.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Iterable, Optional

from src.core.hardware import detect_hardware


# A conservative llama.cpp-shaped overhead.  We cannot know the exact KV-cache
# size without the architecture, so this is an estimate with low confidence.
_RUNTIME_OVERHEAD_MIB = 512
_KV_MIB_PER_1K_CONTEXT = 60.0
_DEFAULT_CONTEXT = 4096


def _int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _file_size_mib(files: Iterable[Dict[str, Any]]) -> Optional[float]:
    total = 0
    seen = False
    for item in files:
        if not isinstance(item, dict):
            continue
        if not str(item.get("path", "")).lower().endswith(".gguf"):
            continue
        size = _int(item.get("size"))
        if size is None:
            return None
        total += size
        seen = True
    return round(total / (1024 * 1024), 1) if seen else None


def estimate_fit(
    files: Iterable[Dict[str, Any]],
    *,
    context_size: Optional[int] = None,
    hardware: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return a compatibility report for one GGUF repository.

    ``verdict`` is one of ``runs``, ``runs_with_gpu_offload``,
    ``insufficient_ram``, ``insufficient_storage``, or ``unknown``.  It never
    claims a model runs when the required numbers are missing.
    """
    report = hardware if isinstance(hardware, dict) else detect_hardware()
    model_mib = _file_size_mib(files)
    context = _int(context_size) or _DEFAULT_CONTEXT
    context = max(512, min(context, 131072))

    ram = report.get("ram", {}) if isinstance(report.get("ram"), dict) else {}
    ram_total = _int(ram.get("total_mib"))
    ram_available = _int(ram.get("available_mib"))
    storage = report.get("storage", {}) if isinstance(report.get("storage"), dict) else {}
    storage_free = _int(storage.get("free_mib"))
    runtime = report.get("runtime", {}) if isinstance(report.get("runtime"), dict) else {}
    gpus = report.get("gpus") if isinstance(report.get("gpus"), list) else []

    kv_mib = round(context / 1024 * _KV_MIB_PER_1K_CONTEXT, 1)
    estimated_ram = None
    required_storage = None
    if model_mib is not None:
        estimated_ram = int(math.ceil(model_mib * 1.08 + kv_mib + _RUNTIME_OVERHEAD_MIB))
        required_storage = int(math.ceil(model_mib * 1.15))

    fits_total = (
        estimated_ram is not None and ram_total is not None and estimated_ram <= ram_total
    )
    fits_available = (
        estimated_ram is not None and ram_available is not None and estimated_ram <= ram_available
    )
    storage_ok = (
        required_storage is not None and storage_free is not None and required_storage <= storage_free
    )

    gpu_backends = {
        name: bool(runtime.get(name))
        for name in ("cuda", "vulkan", "rocm")
        if runtime.get(name)
    }
    measured_vram = [
        _int(gpu.get("vram_total_mib")) for gpu in gpus
        if isinstance(gpu, dict) and _int(gpu.get("vram_total_mib"))
    ]
    max_vram = max(measured_vram) if measured_vram else None
    gpu_offload_possible = bool(gpu_backends) and max_vram is not None
    full_gpu = bool(model_mib is not None and max_vram is not None and model_mib <= max_vram)
    partial_gpu = bool(model_mib is not None and max_vram is not None and model_mib > max_vram)

    verdict = "unknown"
    if model_mib is None:
        verdict = "unknown"
    elif required_storage is not None and storage_free is not None and not storage_ok:
        verdict = "insufficient_storage"
    elif fits_total and (fits_available or ram_available is None):
        verdict = "runs_with_gpu_offload" if gpu_offload_possible else "runs"
    elif ram_total is not None and estimated_ram is not None and estimated_ram > ram_total:
        verdict = "insufficient_ram"
    elif fits_total:
        verdict = "runs"
    elif ram_total is None:
        verdict = "unknown"

    runtime_estimate = _runtime_estimate(model_mib, report, gpu_offload_possible)

    return {
        "verdict": verdict,
        "model_size_mib": model_mib,
        "estimated_ram_mib": estimated_ram,
        "estimated_kv_cache_mib": kv_mib,
        "runtime_overhead_mib": _RUNTIME_OVERHEAD_MIB,
        "required_storage_mib": required_storage,
        "storage_free_mib": storage_free,
        "storage_ok": storage_ok,
        "ram_total_mib": ram_total,
        "ram_available_mib": ram_available,
        "fits_total_ram": fits_total,
        "fits_available_ram": fits_available,
        "gpu_offload_possible": gpu_offload_possible,
        "gpu_backends": gpu_backends,
        "gpu_vram_mib": max_vram,
        "full_gpu_offload": full_gpu,
        "partial_gpu_offload": partial_gpu,
        "runtime_estimate": runtime_estimate,
        "context_size": context,
        "confidence": "low",
        "note": (
            "RAM, storage and runtime numbers are estimates for this machine, "
            "not guarantees. KV-cache size depends on the model architecture; "
            "unknown hardware is reported as unknown rather than zero."
        ),
    }


def _runtime_estimate(
    model_mib: Optional[float],
    hardware: Dict[str, Any],
    gpu_offload: bool,
) -> Dict[str, Any]:
    if not model_mib or model_mib <= 0:
        return {"available": False, "basis": "model size unknown"}
    model_gib = model_mib / 1024
    cpu = hardware.get("cpu", {}) if isinstance(hardware.get("cpu"), dict) else {}
    cores = _int(cpu.get("physical_cores")) or _int(cpu.get("logical_cores")) or 4
    # Coarse llama.cpp CPU throughput heuristic.  It is intentionally a range
    # and labelled low-confidence rather than a single authoritative number.
    base = 45.0 * min(max(cores, 2), 16) / max(model_gib, 0.5)
    if gpu_offload:
        base *= 3.0
    low = max(0.5, round(base * 0.45, 1))
    high = round(base * 1.25, 1)
    return {
        "available": True,
        "low_tokens_per_sec": low,
        "high_tokens_per_sec": high,
        "basis": "rough llama.cpp heuristic from core count, model size and GPU offload",
        "confidence": "low",
    }


def verdict_label(verdict: str) -> str:
    return {
        "runs": "Runs on CPU",
        "runs_with_gpu_offload": "Runs with GPU offload",
        "insufficient_ram": "Not enough RAM",
        "insufficient_storage": "Not enough storage",
        "unknown": "Compatibility unknown",
    }.get(str(verdict), "Compatibility unknown")
