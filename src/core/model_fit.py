"""Honest model-fit estimates for a GGUF file on *this* machine.

The catalogue knows a file's size and quantisation.  This module turns that into
a compatibility report without pretending to be precise: every derived number is
labelled as an estimate, unknown hardware stays unknown, and GPU offload is only
offered when the runtime actually ships a GPU backend *and* a vendor tool reports
VRAM.

Repositories often publish several quantisations of the same model.  Summing
every file in a repository would be nonsense, so :func:`select_model_file`
groups shards into one candidate per quantisation and chooses a sensible file
that actually fits before anything is downloaded.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Optional

from src.core.hardware import detect_hardware


# A conservative llama.cpp-shaped overhead.  We cannot know the exact KV-cache
# size without the architecture, so this is an estimate with low confidence.
_RUNTIME_OVERHEAD_MIB = 512
_KV_MIB_PER_1K_CONTEXT = 60.0
_DEFAULT_CONTEXT = 4096
_SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)

# Lower is better when several quantisations fit in the same amount of memory.
_QUANT_PREFERENCE = {
    "Q4_K_M": 0, "Q4_K_S": 1, "Q5_K_M": 2, "Q3_K_M": 3,
    "Q5_K_S": 4, "Q4_0": 5, "Q6_K": 6, "Q8_0": 7, "Q2_K": 8,
    "F16": 9, "BF16": 10, "F32": 11,
}


def _int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_gguf(item: Dict[str, Any]) -> bool:
    return str(item.get("path", "")).lower().endswith(".gguf")


def _file_size_mib(files: Iterable[Dict[str, Any]]) -> Optional[float]:
    total = 0
    seen = False
    for item in files:
        if not isinstance(item, dict) or not _is_gguf(item):
            continue
        size = _int(item.get("size"))
        if size is None:
            return None
        total += size
        seen = True
    return round(total / (1024 * 1024), 1) if seen else None


def _quant_of(item: Dict[str, Any]) -> str:
    explicit = str(item.get("quant") or "").strip().upper()
    if explicit:
        return explicit
    match = re.search(
        r"(?i)\b(IQ\d(?:_[A-Z0-9]+)*|Q\d(?:_[A-Z0-9]+)*|F16|BF16|F32)\b",
        str(item.get("path", "")),
    )
    return match.group(1).upper() if match else ""


def _file_groups(files: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Group sharded GGUF files into one candidate per quantisation."""
    groups: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for raw in files:
        if not isinstance(raw, dict) or not _is_gguf(raw):
            continue
        path = str(raw.get("path") or "")
        size = _int(raw.get("size"))
        match = _SHARD_RE.search(path)
        if match:
            key = f"shards:{_SHARD_RE.sub('', path)}:{match.group(2)}"
        else:
            key = f"file:{path}"
        if key not in groups:
            groups[key] = {
                "key": key, "files": [], "size": 0, "size_known": True,
                "quant": _quant_of(raw),
            }
            order.append(key)
        group = groups[key]
        group["files"].append(raw)
        if size is None:
            group["size_known"] = False
        else:
            group["size"] += size
        if not group["quant"]:
            group["quant"] = _quant_of(raw)
    result = []
    for key in order:
        group = groups[key]
        group["size_bytes"] = group["size"] if group["size_known"] else None
        group["size_mib"] = (
            round(group["size"] / (1024 * 1024), 1) if group["size_known"] else None
        )
        # Shards are downloaded in numeric order.
        group["files"].sort(key=lambda item: str(item.get("path", "")))
        result.append(group)
    return result


def _estimate_with_report(
    files: Iterable[Dict[str, Any]],
    *,
    context_size: Optional[int],
    report: Dict[str, Any],
) -> Dict[str, Any]:
    files = [item for item in files if isinstance(item, dict)]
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
        required_storage is not None and storage_free is not None
        and required_storage <= storage_free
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

    reasons: List[str] = []
    verdict = "unknown"
    if not any(_is_gguf(item) for item in files):
        verdict = "unsupported"
        reasons.append("No GGUF file was supplied; the bundled llama.cpp runtime only loads GGUF.")
    elif model_mib is None:
        verdict = "unknown"
        reasons.append("The registry did not publish an exact file size, so fit cannot be estimated.")
    elif required_storage is not None and storage_free is not None and not storage_ok:
        verdict = "insufficient_storage"
        reasons.append(
            f"Needs about {required_storage:,} MiB free for download and temporary data; "
            f"only {storage_free:,} MiB is free."
        )
    elif fits_total and (fits_available or ram_available is None):
        verdict = "runs_with_gpu_offload" if gpu_offload_possible else "runs"
    elif ram_total is not None and estimated_ram is not None and estimated_ram > ram_total:
        verdict = "insufficient_ram"
        reasons.append(
            f"Needs about {estimated_ram:,} MiB RAM including a conservative KV-cache estimate; "
            f"this machine has {ram_total:,} MiB total."
        )
    elif fits_total:
        verdict = "runs"
    elif ram_total is None:
        verdict = "unknown"
        reasons.append("RAM could not be measured on this system.")

    recommendation = "Unknown"
    if verdict in {"runs", "runs_with_gpu_offload"}:
        recommendation = "Recommended"
        if fits_available and ram_available is not None and estimated_ram is not None:
            if estimated_ram > ram_available * 0.9:
                recommendation = "Tight"
                reasons.append(
                    "It fits in currently available RAM, but leaves less than 10% headroom."
                )
        elif not fits_available and ram_available is not None:
            recommendation = "Tight"
            reasons.append(
                "It fits the installed RAM, but not the RAM currently available; "
                "close other applications before loading it."
            )
        if gpu_offload_possible:
            reasons.append(
                "GPU offload is possible with the bundled backend and reported VRAM."
            )
    elif verdict in {"insufficient_ram", "insufficient_storage"}:
        recommendation = "Not recommended"
    elif verdict == "unsupported":
        recommendation = "Unsupported"

    runtime_estimate = _runtime_estimate(model_mib, report, gpu_offload_possible)

    return {
        "verdict": verdict,
        "recommendation": recommendation,
        "label": recommendation,
        "reasons": reasons,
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
        "estimated": True,
        "assumptions": {
            "runtime_overhead_mib": _RUNTIME_OVERHEAD_MIB,
            "kv_cache_mib_per_1024_context": _KV_MIB_PER_1K_CONTEXT,
            "storage_headroom_percent": 15,
            "context_size": context,
            "note": "Architecture-specific KV cache and runtime overhead are approximated.",
        },
        "note": (
            "RAM, storage and runtime numbers are estimates for this machine, "
            "not guarantees. KV-cache size depends on the model architecture; "
            "unknown hardware is reported as unknown rather than zero."
        ),
    }


def estimate_fit(
    files: Iterable[Dict[str, Any]],
    *,
    context_size: Optional[int] = None,
    hardware: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return a compatibility report for one GGUF file or quantisation group."""
    report = hardware if isinstance(hardware, dict) else detect_hardware()
    return _estimate_with_report(
        files, context_size=context_size, report=report,
    )


def _quant_rank(quant: str, preferred: str = "") -> int:
    quant = str(quant or "").strip().upper()
    preferred = str(preferred or "").strip().upper()
    if preferred and quant == preferred:
        return -1
    return _QUANT_PREFERENCE.get(quant, 20)


def select_model_file(
    files: Iterable[Dict[str, Any]],
    *,
    context_size: Optional[int] = None,
    hardware: Optional[Dict[str, Any]] = None,
    preferred_quant: str = "",
    allow_low_memory: bool = False,
) -> Optional[Dict[str, Any]]:
    """Choose one quantisation (and all of its shards) that fits this machine.

    Returns ``None`` when there is no GGUF candidate.  The result contains the
    chosen files, the grouped candidate metadata, and a fit report for exactly
    those files so preflight and download agree on one file set.
    """
    report = hardware if isinstance(hardware, dict) else detect_hardware()
    groups = _file_groups(files)
    if not groups:
        return None
    scored = []
    for group in groups:
        fit = _estimate_with_report(
            group["files"], context_size=context_size, report=report,
        )
        if fit["verdict"] in {"runs", "runs_with_gpu_offload"}:
            fit_rank = 0 if fit.get("recommendation") == "Recommended" else 1
        elif fit["verdict"] == "unknown":
            fit_rank = 2
        elif fit["verdict"] == "insufficient_ram":
            fit_rank = 3 if allow_low_memory else 5
        elif fit["verdict"] == "insufficient_storage":
            fit_rank = 4
        else:
            fit_rank = 6
        quant = _quant_of(group["files"][0])
        quant_rank = _quant_rank(quant, preferred_quant)
        size = group["size_bytes"] if group["size_bytes"] is not None else 1 << 62
        # Prefer a fitting, preferred quantisation; if nothing fits, prefer the
        # smallest valid quantisation rather than the largest.
        scored.append((
            fit_rank, quant_rank, size, group, fit, quant,
        ))
    scored.sort(
        key=lambda entry: (entry[0], entry[2] if entry[0] >= 2 else 0, entry[1], entry[2])
    )
    if scored and scored[0][0] >= 2:
        # Nothing is a comfortable fit; pick the smallest candidate.
        scored.sort(key=lambda entry: (entry[0], entry[2], entry[1]))
    best_rank, _qrank, _size, group, fit, quant = scored[0]
    return {
        "key": group["key"],
        "quant": quant,
        "files": group["files"],
        "size_bytes": group["size_bytes"],
        "size_mib": group["size_mib"],
        "fit": fit,
        "fits": best_rank == 0,
        "recommendation": fit.get("recommendation", "Unknown"),
        "available": fit.get("runtime_estimate", {}).get("available", False),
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
        "estimated": True,
        "low_tokens_per_sec": low,
        "high_tokens_per_sec": high,
        "basis": "rough llama.cpp heuristic from core count, model size and GPU offload",
        "confidence": "low",
        "assumptions": [
            "CPU-only unless a GPU backend and VRAM were both detected",
            "No competing CPU or GPU workload is running",
            "Actual speed depends on architecture, memory bandwidth and context length",
        ],
        "note": "This is a rough estimate, not a benchmark. Talven runs a measured benchmark after load.",
    }


def verdict_label(verdict: str) -> str:
    return {
        "runs": "Recommended",
        "runs_with_gpu_offload": "Recommended (GPU offload)",
        "insufficient_ram": "Not recommended",
        "insufficient_storage": "Not recommended (disk)",
        "unsupported": "Unsupported",
        "unknown": "Unknown",
    }.get(str(verdict), "Unknown")
