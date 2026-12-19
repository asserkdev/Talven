"""Hardware-aware model orchestration and isolated sub-agent assignments (20.5).

The coordinator (the active chat model) can route bounded specialist tasks to
installed local models or configured remote models.  Routing is transparent:
every decision returns user-visible criteria and evidence, never hidden
reasoning.  Local model starts are preflighted against measured RAM/VRAM,
free disk, backend support, active assignments and KV-cache estimates and are
classified ``SAFE``, ``TIGHT``, ``UNSAFE`` or ``UNKNOWN``.  Remote content is
never selected silently: a remote candidate is returned for explicit approval
until the caller passes ``remote_approved=True``.

Assignments get an isolated id, scoped context/tools, a checkpoint record and
duplicate/write-conflict protection.  State is persisted atomically so an
interrupted run can be recovered.  All failures/results are recorded in the
bounded, redacted diagnostics store.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

CLASSIFICATIONS = ("SAFE", "TIGHT", "UNSAFE", "UNKNOWN", "REMOTE")
TASK_ROLES = (
    "research", "coding", "review", "testing", "planning", "documentation",
    "vision", "general",
)
ACTIVE_STATUSES = {"queued", "running"}
WRITE_TOOLS = {
    "write_file", "edit_file", "append_file", "delete_file", "apply_patch",
    "terminal", "run_python", "git_commit", "git_push", "install_software",
    "browser_submit", "self_edit", "rollback_changes",
}

ROLE_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "research": ("research", "investigate", "look up", "source", "browse",
                 "compare", "find out", "web"),
    "coding": ("implement", "code", "refactor", "fix", "bug", "feature",
               "write", "build", "add", "develop", "port"),
    "review": ("review", "audit", "inspect", "critique", "security check",
               "pull request", "diff"),
    "testing": ("test", "pytest", "coverage", "verify", "validate", "qa"),
    "planning": ("plan", "design", "architecture", "roadmap", "break down",
                 "strategy", "spec"),
    "documentation": ("document", "docs", "readme", "guide", "changelog",
                      "manual", "summarize", "summary"),
    "vision": ("image", "screenshot", "diagram", "picture", "photo", "visual",
               "ocr", "chart from"),
}

_GENERAL_ROLES = {"chat", "reasoning", "general", "analysis", "tools"}
_ALIASES = {
    "code": "coding", "programming": "coding", "coder": "coding",
    "docs": "documentation", "doc": "documentation",
    "test": "testing", "qa": "testing", "plan": "planning",
    "multimodal": "vision", "visual": "vision", "image": "vision",
    "reason": "reasoning",
}


def _now() -> float:
    return time.time()


def _iso(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or _now()))


def _mib_from_bytes(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        size = float(value)
        if size <= 0:
            return None
        return round(size / (1024 * 1024), 1)
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> Optional[float]:
    try:
        if value is None or isinstance(value, bool):
            return None
        num = float(value)
        return num if num == num else None
    except (TypeError, ValueError):
        return None


def normalize_role(value: Any) -> str:
    text = str(value or "").strip().casefold()
    text = _ALIASES.get(text, text)
    return text if text in TASK_ROLES else "general"


def infer_task_role(task: Any, role: Any = "") -> str:
    explicit = normalize_role(role)
    if explicit != "general":
        return explicit
    goal = str(task or "").casefold()
    best_role, best_hits = "general", 0
    for candidate, keywords in ROLE_KEYWORDS.items():
        hits = sum(1 for word in keywords if word in goal)
        if hits > best_hits:
            best_role, best_hits = candidate, hits
    return best_role


def _choice_capabilities(choice: Dict[str, Any]) -> set:
    caps = set()
    for key in ("roles", "capabilities"):
        for item in choice.get(key) or []:
            text = str(item or "").strip().casefold()
            if text:
                caps.add(_ALIASES.get(text, text))
    return caps


def _role_match(task_role: str, choice: Dict[str, Any]) -> Tuple[bool, str]:
    """Whether the model truly advertises the capability the task needs."""
    caps = _choice_capabilities(choice)
    task_role = normalize_role(task_role)
    if task_role == "vision":
        if "vision" in caps:
            return True, "vision capability advertised"
        return False, "no vision capability advertised"
    if task_role in {"coding", "testing"}:
        if "coding" in caps or "code" in caps:
            return True, f"{task_role} supported through coding capability"
        return False, "no coding capability advertised"
    if task_role == "review":
        if caps & {"coding", "reasoning"}:
            return True, "review supported through coding/reasoning capability"
        if "chat" in caps:
            return True, "general chat capability (no coding/reasoning hint)"
        return False, "no compatible chat capability advertised"
    if task_role in {"planning", "research", "documentation"}:
        if caps & {"chat", "reasoning", "coding"}:
            return True, f"{task_role} supported through chat/reasoning capability"
        return False, "no chat capability advertised"
    return (bool(caps) or True), "general chat task"


def _normalize_files(files: Any) -> List[str]:
    if files is None:
        return []
    if isinstance(files, (str, Path)):
        files = [files]
    result = []
    for item in files or []:
        text = str(item or "").strip().replace("\\", "/")
        while text.startswith("./"):
            text = text[2:]
        if text:
            result.append(text.casefold())
    return sorted(set(result))


def _side_effect_from_tools(tools: Iterable[str]) -> bool:
    for tool in tools or []:
        if str(tool or "").strip().casefold() in WRITE_TOOLS:
            return True
    return False


def _atomic_write(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            path.write_text(text, encoding="utf-8")
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        num = default
    return max(low, min(high, num))


class ModelOrchestrator:
    """Model router plus persistent, resource-aware sub-agent manager."""

    def __init__(
        self,
        settings: Optional[Dict[str, Any]] = None,
        *,
        state_path: Optional[Path | str] = None,
        hardware_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        choices_fn: Optional[Callable[..., List[Dict[str, Any]]]] = None,
        runner: Optional[Callable[[Dict[str, Any], threading.Event], Any]] = None,
        provider_factory: Optional[Callable[[Dict[str, Any]], Any]] = None,
        unload_fn: Optional[Callable[[str], Any]] = None,
        on_update: Optional[Callable[[Dict[str, Any]], None]] = None,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.settings: Dict[str, Any] = settings if isinstance(settings, dict) else {}
        root = Path(__file__).resolve().parents[2]
        self.state_path = Path(state_path) if state_path else (
            root / "data" / "orchestrator_state.json")
        self._hardware_fn = hardware_fn
        self._choices_fn = choices_fn
        self._runner = runner
        self._provider_factory = provider_factory
        self._unload_fn = unload_fn
        self._on_update = on_update
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._threads: Dict[str, threading.Thread] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._loaded_local_models: set = set()
        self._last_hardware: Optional[Dict[str, Any]] = None
        self._last_hardware_at = 0.0
        self._last_capacity: Optional[Dict[str, Any]] = None
        self.state: Dict[str, Any] = {
            "version": 1, "assignments": {}, "model_stats": {}, "order": [],
        }
        self._load_state()

    # ── persistence ──────────────────────────────────────────────────────────
    def _load_state(self) -> None:
        try:
            if not self.state_path.is_file():
                return
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            assignments = data.get("assignments")
            stats = data.get("model_stats")
            order = data.get("order")
            if isinstance(assignments, dict):
                self.state["assignments"] = {
                    str(k): v for k, v in assignments.items() if isinstance(v, dict)
                }
            if isinstance(stats, dict):
                self.state["model_stats"] = {
                    str(k): v for k, v in stats.items() if isinstance(v, dict)
                }
            if isinstance(order, list):
                self.state["order"] = [str(i) for i in order
                                       if str(i) in self.state["assignments"]]
        except Exception:
            self.state["assignments"] = {}
            self.state["model_stats"] = {}
            self.state["order"] = []

    def _save_state(self) -> None:
        with self._lock:
            try:
                _atomic_write(self.state_path, self.state)
            except Exception as exc:
                self._diag("orchestrator_state_save_failed", str(exc),
                           severity="ERROR")

    def _diag(self, event: str, message: str, *, severity: str = "INFO",
              operation_id: str = "", details: Optional[Dict[str, Any]] = None,
              duration_ms: Optional[float] = None) -> None:
        try:
            from src.core.diagnostics import log_event
            log_event("orchestrator", event, message, severity=severity,
                      operation_id=operation_id, duration_ms=duration_ms,
                      details=details)
        except Exception:
            pass

    # ── hardware / resource awareness ────────────────────────────────────────
    def _storage_base(self) -> Path:
        try:
            from src.core.model_storage import resolve_models_dir
            return resolve_models_dir(self.settings)
        except Exception:
            return Path(__file__).resolve().parents[2] / "models"

    def _detect_hardware(self, *, refresh: bool = False) -> Dict[str, Any]:
        if not refresh and self._last_hardware is not None and (
                self._now() - self._last_hardware_at < 2.0):
            return self._last_hardware
        try:
            if self._hardware_fn is not None:
                report = self._hardware_fn(self._storage_base())
            else:
                from src.core.hardware import detect_hardware
                report = detect_hardware(self._storage_base())
            if isinstance(report, dict):
                self._last_hardware = report
                self._last_hardware_at = self._now()
                return report
        except Exception:
            pass
        return self._last_hardware or {}

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    def _automation_hardware(self, hardware: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if isinstance(hardware, dict):
            self._last_hardware = hardware
            self._last_hardware_at = self._now()
            return hardware
        return self._detect_hardware()

    def _active_local_reserved(self, assignments: Optional[List[Dict[str, Any]]] = None) -> Tuple[int, float, int]:
        with self._lock:
            items = list(assignments) if assignments is not None else [
                a for a in self.state["assignments"].values()
                if a.get("status") in ACTIVE_STATUSES
            ]
        count, reserved = 0, 0.0
        for item in items:
            if not isinstance(item, dict) or item.get("status") not in ACTIVE_STATUSES:
                continue
            if not item.get("is_local", True):
                continue
            pre = item.get("preflight") if isinstance(item.get("preflight"), dict) else {}
            ram = _number(pre.get("estimated_ram_mib"))
            if ram is None:
                continue
            count += 1
            reserved += ram
        return count, round(reserved, 1), 0

    def preflight(
        self,
        choice: Dict[str, Any],
        *,
        context_size: Optional[int] = None,
        hardware: Optional[Dict[str, Any]] = None,
        assignments: Optional[List[Dict[str, Any]]] = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Classify a model load as SAFE/TIGHT/UNSAFE/UNKNOWN with evidence."""
        choice = choice if isinstance(choice, dict) else {}
        cfg = settings if isinstance(settings, dict) else self.settings
        is_local = str(choice.get("kind") or "local") != "remote" and choice.get(
            "is_local", True)
        if not is_local:
            return {
                "classification": "REMOTE", "applicable": False, "safe": True,
                "is_local": False, "model_id": choice.get("id", ""),
                "model_name": choice.get("name", ""),
                "estimated_ram_mib": None, "estimated_kv_mib": None,
                "evidence": [
                    "Remote API model: no local model load or local RAM/VRAM "
                    "allocation is required, but task content leaves this device "
                    f"to provider {choice.get('provider', 'remote')}."
                ],
                "privacy": choice.get("privacy", "Leaves this device"),
                "timestamp": self._now(), "timestamp_iso": _iso(self._now()),
            }

        ctx = _number(context_size) or _number(choice.get("context_length")) or 4096
        ctx = int(max(256, min(ctx, 262144)))
        report = self._automation_hardware(hardware)
        ram = report.get("ram") if isinstance(report.get("ram"), dict) else {}
        storage = report.get("storage") if isinstance(report.get("storage"), dict) else {}
        runtime = report.get("runtime") if isinstance(report.get("runtime"), dict) else {}
        gpus = [g for g in (report.get("gpus") or []) if isinstance(g, dict)]

        size_bytes = _number(choice.get("size_bytes"))
        model_mib = _mib_from_bytes(size_bytes)
        if model_mib is None:
            # Some catalogue records expose only the derived fit estimate;
            # accept an explicit estimate but label it as such.
            fit = choice.get("fit") if isinstance(choice.get("fit"), dict) else {}
            for key in ("estimated_ram_mib", "required_ram_mib", "ram_mib"):
                val = _number(fit.get(key))
                if val and val > 0:
                    model_mib = round(val, 1)
                    break
        local_path = str(choice.get("local_path") or "").strip()
        installed_file = False
        try:
            installed_file = bool(local_path and Path(local_path).is_file())
        except OSError:
            installed_file = False

        kv_mib = round(ctx / 1024.0 * 60.0, 1)
        overhead = 512
        estimated_ram: Optional[int] = None
        if model_mib is not None:
            estimated_ram = int(model_mib * 1.08 + kv_mib + overhead + 0.999)

        ram_total = _number(ram.get("total_mib"))
        ram_available = _number(ram.get("available_mib"))
        ram_total_i = int(ram_total) if ram_total is not None else None
        ram_avail_i = int(ram_available) if ram_available is not None else None
        active_count, active_reserved, _ = self._active_local_reserved(assignments)
        measured_server_mib = None
        server_running = False
        try:
            from src.core.runtime_metrics import local_model_server_metrics
            server = local_model_server_metrics()
            if isinstance(server, dict) and server.get("running"):
                server_running = True
                measured_server_mib = _number(server.get("rss_mib")) or None
        except Exception:
            pass
        # Running assignments already account for their own model loads.  If
        # this is an external/running server with no tracked assignment, count
        # its actual measured RSS as already occupied footprint.
        footprint_mib = active_reserved
        footprint_source = "sum of estimated active local assignments"
        if active_count == 0 and server_running and measured_server_mib:
            footprint_mib = measured_server_mib
            footprint_source = "measured llama-server RSS"
        ram_after_i: Optional[int] = None
        if ram_avail_i is not None:
            ram_after_i = int(round(ram_avail_i - footprint_mib))

        backends = [name for name in ("cpu", "cuda", "vulkan", "rocm") if runtime.get(name)]
        if not backends:
            backends = ["cpu"] if runtime.get("cpu") is not False else []
        gpu_backend = any(name in backends for name in ("cuda", "vulkan", "rocm"))
        vram_total = None
        vram_free = None
        for gpu in gpus:
            total = _number(gpu.get("vram_total_mib"))
            free = _number(gpu.get("vram_free_mib"))
            if total is not None:
                vram_total = max(vram_total or 0.0, total)
            if free is not None:
                vram_free = max(vram_free or 0.0, free)
        gpu_offload_possible = bool(gpu_backend and vram_free is not None and vram_free > 0)
        effective_model_ram = model_mib
        if gpu_offload_possible and model_mib is not None:
            offloaded = min(model_mib, max(0.0, vram_free or 0.0))
            effective_model_ram = max(0.0, model_mib - offloaded)
        effective_ram: Optional[int] = None
        if model_mib is not None:
            effective_ram = int(effective_model_ram * 1.08 + kv_mib + overhead + 0.999)

        storage_free = _number(storage.get("free_mib"))
        storage_free_i = int(storage_free) if storage_free is not None else None
        disk_required: Optional[int] = None
        if model_mib is not None:
            disk_required = 0 if installed_file else int(model_mib * 1.15 + 0.999)

        evidence: List[str] = []
        verdict = "UNKNOWN"
        if model_mib is None:
            evidence.append("Model size was not published; RAM/VRAM need is unknown and not treated as zero.")
        elif estimated_ram is None:
            evidence.append("Model size was not usable; RAM estimate unavailable.")
        elif ram_total_i is not None and estimated_ram > ram_total_i:
            verdict = "UNSAFE"
            evidence.append(
                f"Estimated need about {estimated_ram:,} MiB exceeds total physical RAM {ram_total_i:,} MiB.")
        elif disk_required is not None and storage_free_i is not None and disk_required > storage_free_i:
            verdict = "UNSAFE"
            evidence.append(
                f"Needs about {disk_required:,} MiB free disk for download; only {storage_free_i:,} MiB is free.")
        elif ram_avail_i is not None:
            need = effective_ram if effective_ram is not None else estimated_ram
            if footprint_mib and footprint_mib > 0:
                evidence.append(
                    f"Existing local footprint about {int(footprint_mib):,} MiB ({footprint_source}); "
                    f"{active_count} active local assignment(s).")
            if need > ram_avail_i or (ram_after_i is not None and need > ram_after_i):
                verdict = "UNSAFE"
                evidence.append(
                    f"Estimated additional need about {need:,} MiB exceeds available RAM "
                    f"after active work ({max(0, ram_after_i if ram_after_i is not None else ram_avail_i):,} MiB of "
                    f"{ram_avail_i:,} MiB available). Loading it could exhaust memory.")
            else:
                after = ram_after_i - need if ram_after_i is not None else ram_avail_i - need
                reserve = max(1024, int((ram_total_i or ram_avail_i) * 0.12))
                ratio_used = (need / ram_avail_i) if ram_avail_i > 0 else 1.0
                if after < reserve or ratio_used > 0.80:
                    verdict = "TIGHT"
                    evidence.append(
                        f"Estimated need about {need:,} MiB would leave {max(0, int(after)):,} MiB available "
                        f"below the {reserve:,} MiB safety reserve; loading is tight but not certainly fatal.")
                else:
                    verdict = "SAFE"
                    evidence.append(
                        f"Estimated need about {need:,} MiB fits in {max(0, int(after)):,} MiB remaining "
                        f"after reserving {int(footprint_mib):,} MiB for active models.")
        elif ram_total_i is not None and estimated_ram > ram_total_i:
            verdict = "UNSAFE"
        else:
            evidence.append("Available RAM could not be measured reliably; load capacity is unknown.")
        if disk_required == 0:
            evidence.append("Model file is already installed; no download space required.")
        elif disk_required is not None and storage_free_i is not None:
            evidence.append(
                f"Free disk at model storage: {storage_free_i:,} MiB; estimated download need {disk_required:,} MiB.")
        elif disk_required is not None:
            evidence.append("Free disk space could not be measured reliably.")
        if gpu_offload_possible:
            evidence.append(
                f"GPU offload backend {','.join(n for n in backends if n != 'cpu')} with measured free VRAM "
                f"{int(vram_free or 0):,} MiB; RAM estimate is reduced by an estimated offloaded portion.")
        else:
            evidence.append(
                "No measurable GPU offload available (runtime backends: "
                f"{', '.join(backends) or 'unknown'}); estimate assumes CPU/RAM use only.")
        if any(g.get("vendor") in {"Intel", "AMD"} for g in gpus):
            evidence.append("Shared/integrated GPU memory is not measurable with the current adapter API; it is not counted as free VRAM.")

        return {
            "classification": verdict,
            "applicable": True,
            "safe": verdict == "SAFE",
            "is_local": True,
            "model_id": choice.get("id", ""),
            "model_name": choice.get("name", ""),
            "context_size": ctx,
            "model_mib": round(model_mib, 1) if model_mib is not None else None,
            "estimated_kv_mib": kv_mib,
            "estimated_ram_mib": estimated_ram,
            "effective_estimated_ram_mib": effective_ram,
            "ram_total_mib": ram_total_i,
            "ram_available_mib": ram_avail_i,
            "ram_available_after_mib": ram_after_i,
            "active_reserved_mib": round(footprint_mib, 1),
            "active_local_tasks": active_count,
            "active_footprint_source": footprint_source,
            "server_running": server_running,
            "measured_server_rss_mib": measured_server_mib,
            "disk_required_mib": disk_required,
            "disk_free_mib": storage_free_i,
            "gpus": [
                {"vendor": g.get("vendor"), "name": g.get("name"),
                 "vram_total_mib": g.get("vram_total_mib"),
                 "vram_free_mib": g.get("vram_free_mib")}
                for g in gpus
            ],
            "vram_total_mib": int(vram_total) if vram_total is not None else None,
            "vram_free_mib": int(vram_free) if vram_free is not None else None,
            "shared_gpu_memory": "unknown",
            "backends": backends,
            "gpu_offload_possible": gpu_offload_possible,
            "evidence": evidence,
            "sources": {
                "ram": ram.get("source") or "unknown",
                "storage": storage.get("path") or "unknown",
                "runtime": runtime.get("evidence") or "unknown",
                "measurement": "estimated" if model_mib is not None else "unknown",
            },
            "timestamp": self._now(),
            "timestamp_iso": _iso(self._now()),
        }

    def compute_capacity(self, *, hardware: Optional[Dict[str, Any]] = None,
                         assignments: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """User-configured parallelism bounded by live resource pressure."""
        configured = _clamp_int(self.settings.get("max_parallel_agents", 3), 1, 8, 3)
        reserve_pct = _clamp_int(
            self.settings.get("orchestrator_ram_reserve_pct", 15), 0, 50, 15)
        report = self._automation_hardware(hardware)
        ram = report.get("ram") if isinstance(report.get("ram"), dict) else {}
        total = _number(ram.get("total_mib"))
        avail = _number(ram.get("available_mib"))
        effective = configured
        pressure = "unknown"
        evidence: List[str] = []
        ratio = None
        if avail is not None:
            reserve_mib = (total or avail) * reserve_pct / 100.0
            usable = avail - reserve_mib
            ratio = round(usable / total, 3) if total else round(usable / max(avail, 1.0), 3)
            evidence.append(
                f"Available RAM {int(avail):,} MiB; keeping {int(reserve_mib):,} MiB "
                f"({reserve_pct}%) free leaves {int(max(0, usable)):,} MiB usable.")
            if usable < 512 or ratio < 0.08:
                pressure, effective = "high", 1
                evidence.append("Resource pressure is HIGH; parallelism reduced to 1 agent.")
            elif usable < 1536 or ratio < 0.20:
                pressure, effective = "medium", min(configured, 2)
                evidence.append("Resource pressure is MEDIUM; parallelism capped at 2 agents.")
            else:
                pressure = "normal"
        else:
            evidence.append("Available RAM is unknown; using the configured parallelism without pressure reduction.")
        if self.settings.get("orchestrator_unload_idle", True):
            evidence.append("Idle local sub-agent models are unloaded when their assignments finish.")
        result = {
            "configured": configured, "effective": max(1, int(effective)),
            "pressure": pressure, "ram_usable_ratio": ratio,
            "ram_reserve_pct": reserve_pct, "evidence": evidence,
            "timestamp": self._now(),
        }
        self._last_capacity = result
        return result

    # ── routing ──────────────────────────────────────────────────────────────
    def _choices(self, settings: Dict[str, Any], hardware: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        try:
            if self._choices_fn is not None:
                result = self._choices_fn(settings, hardware=hardware)
            else:
                from src.core.model_selection import gather_model_choices
                result = gather_model_choices(settings, hardware=hardware)
            return [c for c in (result or []) if isinstance(c, dict)]
        except Exception as exc:
            self._diag("model_discovery_failed", f"Model discovery failed: {exc}",
                       severity="WARNING")
            return []

    def _coordinator(self, settings: Dict[str, Any], choices: List[Dict[str, Any]]) -> Dict[str, Any]:
        selected = None
        if isinstance(settings.get("default_model"), dict) and settings["default_model"]:
            selected = settings["default_model"]
        if not selected:
            for choice in choices:
                if choice.get("selected_global"):
                    selected = choice.get("selection") or choice
                    break
        if not selected:
            for choice in choices:
                if choice.get("ready") and choice.get("is_local", True):
                    selected = choice.get("selection") or choice
                    break
        return {
            "id": (selected or {}).get("id") or (selected or {}).get("model_id") or "coordinator",
            "name": (selected or {}).get("name") or "Current chat model",
            "kind": (selected or {}).get("kind", "local"),
            "role": "coordinator",
        }

    def _model_stats(self, model_id: str) -> Dict[str, Any]:
        stats = self.state.get("model_stats", {}).get(str(model_id))
        return stats if isinstance(stats, dict) else {}

    def route(
        self,
        task: Any,
        *,
        role: str = "",
        choices: Optional[List[Dict[str, Any]]] = None,
        hardware: Optional[Dict[str, Any]] = None,
        context_requirement: Optional[int] = None,
        privacy: str = "private",
        allow_remote: Optional[bool] = None,
        remote_approved: bool = False,
        assignments: Optional[List[Dict[str, Any]]] = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Choose a model for one subtask and explain the decision honestly."""
        cfg = settings if isinstance(settings, dict) else self.settings
        goal = task.get("goal", "") if isinstance(task, dict) else str(task or "")
        role_name = infer_task_role(goal, role)
        required_ctx = int(_number(context_requirement) or 4096)
        required_ctx = max(256, min(required_ctx, 262144))
        privacy_mode = str(privacy or "private").strip().casefold()
        if allow_remote is None:
            allow_remote = bool(cfg.get("orchestrator_allow_remote", False))
        if isinstance(hardware, dict) and hardware:
            hard = self._automation_hardware(hardware)
        else:
            hard = self._detect_hardware()
        choices_list = list(choices) if choices is not None else self._choices(cfg, hard)
        coordinator = self._coordinator(cfg, choices_list)
        capacity = self.compute_capacity(hardware=hard, assignments=assignments)

        evaluated: List[Dict[str, Any]] = []
        for raw in choices_list:
            choice = dict(raw)
            kind = "remote" if str(choice.get("kind") or "local") == "remote" or choice.get(
                "is_local") is False else "local"
            name = str(choice.get("name") or choice.get("id") or "Model")
            cid = str(choice.get("id") or name)
            reasons: List[str] = []
            eligible = True
            state = str(choice.get("state") or "")
            if state in {"not_installed", "downloading", "failed", "unavailable"}:
                eligible = False
                reasons.append(f"not selectable in state '{state or 'unknown'}'")
            compatible, compat_reason = _role_match(role_name, choice)
            if not compatible:
                eligible = False
                reasons.append(compat_reason)
            else:
                reasons.append(compat_reason)
            ctx_len = _number(choice.get("context_length"))
            if ctx_len is not None and ctx_len < required_ctx:
                eligible = False
                reasons.append(
                    f"context {int(ctx_len):,} tokens is below required {required_ctx:,}")
            elif ctx_len is not None:
                reasons.append(f"context {int(ctx_len):,} tokens meets requirement")
            pre: Dict[str, Any]
            if kind == "remote":
                pre = self.preflight(choice, context_size=required_ctx,
                                     hardware=hard or None, settings=cfg)
                if privacy_mode == "local_only":
                    eligible = False
                    reasons.append("privacy policy requires a local-only model")
                elif not allow_remote:
                    eligible = False
                    reasons.append("remote routing is disabled by the current policy")
                else:
                    reasons.append("remote routing allowed by policy; explicit content approval still required")
            else:
                pre_local_ctx = min(required_ctx, int(ctx_len)) if ctx_len else required_ctx
                pre = self.preflight(choice, context_size=pre_local_ctx,
                                     hardware=hard or None, assignments=assignments,
                                     settings=cfg)
                cls = pre.get("classification")
                if cls == "UNSAFE":
                    eligible = False
                    reasons.append("resource preflight UNSAFE: " + "; ".join(pre.get("evidence", [])[:1]))
                elif cls == "TIGHT":
                    reasons.append("resource preflight TIGHT: fits with little safety margin")
                elif cls == "UNKNOWN":
                    reasons.append("resource preflight UNKNOWN: capacity not measured reliably")
                else:
                    reasons.append("resource preflight SAFE")

            score = 50.0
            if compatible:
                score += 15.0
                if role_name != "general":
                    caps = _choice_capabilities(choice)
                    if role_name in caps:
                        score += 10.0
            cls = pre.get("classification")
            if cls == "SAFE":
                score += 10.0
            elif cls == "TIGHT":
                score -= 8.0
            elif cls == "UNKNOWN":
                score -= 4.0
            if kind == "local":
                score += 3.0
                if privacy_mode in {"private", "local_only"}:
                    score += 5.0
                if choice.get("ready"):
                    score += 3.0
                elif state in {"installed", "stopped"}:
                    score -= 1.0
            else:
                if privacy_mode in {"private", "local_only"}:
                    score -= 6.0
                cost = str(choice.get("cost") or "")
                score += -4.0 if ("$" in cost or "paid" in cost.casefold()) else 1.0
            latency = _number(choice.get("latency_ms"))
            if latency is not None:
                score += max(0.0, 8.0 - latency / 400.0)
                reasons.append(f"observed latency {latency:.0f} ms")
            else:
                reasons.append("latency not measured (unknown)")
            tps = _number(choice.get("tokens_per_sec"))
            if tps is not None:
                score += min(6.0, tps / 25.0)
                reasons.append(f"observed speed {tps:.1f} tokens/sec")
            else:
                reasons.append("speed not measured (unknown)")
            if ctx_len is not None:
                score += min(5.0, ctx_len / 65536.0 * 5.0)
            stats = self._model_stats(cid)
            attempts = _number(stats.get("attempts")) or 0
            if attempts > 0:
                success_rate = (_number(stats.get("successes")) or 0) / attempts
                score += (success_rate - 0.5) * 12.0
                reasons.append(f"observed task success {int((_number(stats.get('successes')) or 0))}/{int(attempts)}")
            else:
                reasons.append("no observed task success yet")
            evaluated.append({
                "id": cid, "name": name, "kind": kind,
                "provider": choice.get("provider", ""),
                "source": choice.get("source", ""),
                "state": state,
                "choice": choice,
                "capabilities": sorted(_choice_capabilities(choice)),
                "context_length": int(ctx_len) if ctx_len is not None else None,
                "cost": choice.get("cost", "unknown"),
                "privacy": choice.get("privacy", "unknown"),
                "latency_ms": latency, "tokens_per_sec": tps,
                "eligible": eligible, "score": round(score, 2),
                "reasons": reasons,
                "preflight": pre,
                "preflight_classification": cls,
                "is_coordinator_model": cid == coordinator.get("id"),
            })

        evaluated.sort(key=lambda item: (
            not item["eligible"], -item["score"],
            item["kind"] != "local", item["id"]))
        eligible = [item for item in evaluated if item["eligible"]]
        by_id = {item["id"]: item for item in evaluated}
        result: Dict[str, Any] = {
            "status": "no_candidate", "task_role": role_name,
            "privacy": privacy_mode, "required_context": required_ctx,
            "allow_remote": bool(allow_remote),
            "remote_approved": bool(remote_approved),
            "coordinator": coordinator, "capacity": capacity,
            "chosen": None, "remote_candidate": None,
            "candidates": [self._candidate_view(item) for item in evaluated],
            "evidence": [], "queued_reason": "", "reason": "",
            "requires_remote_approval": False,
            "timestamp": self._now(),
        }
        if not eligible:
            result["reason"] = (
                "No configured or installed model is eligible for this task. "
                + self._top_rejections(evaluated))
            result["evidence"].append(result["reason"])
            self._diag("model_route_none", result["reason"], severity="WARNING")
            return result

        top = eligible[0]
        coordinator_note = (
            f" Coordinator is {coordinator.get('name')}; the coordinator may "
            "also act as the specialist."
            if top["is_coordinator_model"] else
            f" Coordinator remains {coordinator.get('name')}."
        )
        evidence = [
            f"Task role: {role_name}; privacy policy: {privacy_mode}; required context: {required_ctx} tokens.",
            f"Selected {top['name']} ({top['kind']}, score {top['score']}): "
            + "; ".join(top["reasons"]) + ".",
            f"Capacity: {capacity.get('effective')} of {capacity.get('configured')} "
            f"configured parallel agent slots usable (pressure {capacity.get('pressure')}).",
            coordinator_note,
        ]
        if len(eligible) > 1:
            runner_up = eligible[1]
            evidence.append(
                f"Next candidate: {runner_up['name']} (score {runner_up['score']}, "
                f"{runner_up['preflight_classification']}).")
        result["evidence"] = evidence

        if top["kind"] == "remote" and not remote_approved:
            result["status"] = "needs_remote_approval"
            result["requires_remote_approval"] = True
            result["remote_candidate"] = self._candidate_view(top)
            result["reason"] = (
                f"The best eligible model is remote ({top['name']} via {top['provider']}). "
                "Sending task context to a remote provider requires explicit approval; "
                "nothing was sent and no local model was excluded from consideration.")
            result["evidence"].append(result["reason"])
            self._diag("model_route_remote_approval_required", result["reason"],
                       details={"model_id": top["id"], "role": role_name})
            return result

        chosen_full = top
        chosen = dict(chosen_full.get("choice") or {})
        for key, value in chosen_full.items():
            if key not in {"choice", "preflight"}:
                chosen[key] = value
        chosen["preflight"] = copy.deepcopy(chosen_full.get("preflight") or {})
        chosen["is_local"] = chosen_full["kind"] == "local"
        chosen["route_evidence"] = list(evidence)
        result["status"] = "selected"
        result["chosen"] = chosen
        result["reason"] = evidence[1]
        self._diag(
            "model_routed",
            f"Routed {role_name} task to {top['name']} ({top['kind']}); "
            f"preflight {top['preflight_classification']}",
            details={"model_id": top["id"], "role": role_name,
                     "kind": top["kind"], "score": top["score"],
                     "preflight": top["preflight_classification"]})
        return result

    @staticmethod
    def _candidate_view(item: Dict[str, Any]) -> Dict[str, Any]:
        pre = item.get("preflight") if isinstance(item.get("preflight"), dict) else {}
        return {
            "id": item["id"], "name": item["name"], "kind": item["kind"],
            "provider": item["provider"], "state": item["state"],
            "eligible": item["eligible"], "score": item["score"],
            "capabilities": item["capabilities"],
            "context_length": item["context_length"],
            "preflight_classification": item["preflight_classification"],
            "preflight_evidence": list(pre.get("evidence") or []),
            "estimated_ram_mib": pre.get("estimated_ram_mib"),
            "reasons": list(item["reasons"]),
            "is_coordinator_model": item["is_coordinator_model"],
            "cost": item["cost"], "privacy": item["privacy"],
        }

    @staticmethod
    def _top_rejections(evaluated: List[Dict[str, Any]]) -> str:
        parts = []
        for item in evaluated[:3]:
            reasons = [r for r in item.get("reasons", [])
                       if any(word in r for word in ("UNSAFE", "privacy", "disabled", "not selectable", "no ", "below"))]
            parts.append(f"{item['name']}: " + ("; ".join(reasons[:2]) or "ineligible"))
        return " | ".join(parts)

    # ── assignments ──────────────────────────────────────────────────────────
    def _assignment_list(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self.state["assignments"][i] for i in self.state.get("order", [])
                    if i in self.state["assignments"]]

    def _running(self) -> List[Dict[str, Any]]:
        return [a for a in self._assignment_list() if a.get("status") == "running"]

    def _active(self) -> List[Dict[str, Any]]:
        return [a for a in self._assignment_list() if a.get("status") in ACTIVE_STATUSES]

    def _has_write_conflict(self, assignment: Dict[str, Any],
                            running: Optional[List[Dict[str, Any]]] = None) -> Tuple[bool, Optional[str]]:
        mine = set(assignment.get("write_files") or [])
        my_side = bool(assignment.get("side_effect"))
        if not mine and not my_side:
            return False, None
        for other in running if running is not None else self._running():
            if other.get("id") == assignment.get("id"):
                continue
            theirs = set(other.get("write_files") or [])
            other_side = bool(other.get("side_effect"))
            if mine and theirs and (mine & theirs):
                return True, other.get("id")
            if (my_side or mine) and (other_side or theirs):
                if my_side or other_side:
                    return True, other.get("id")
        return False, None

    def submit(
        self,
        task: Any,
        *,
        role: str = "",
        tools: Optional[List[str]] = None,
        context: str = "",
        write_files: Optional[List[str]] = None,
        side_effect: Optional[bool] = None,
        privacy: Optional[str] = None,
        allow_remote: Optional[bool] = None,
        remote_approved: bool = False,
        context_requirement: Optional[int] = None,
        choices: Optional[List[Dict[str, Any]]] = None,
        hardware: Optional[Dict[str, Any]] = None,
        conversation_id: str = "",
        run_id: str = "",
        parent_task_id: str = "",
        max_tool_calls: int = 3,
        timeout: int = 90,
        project_path: str = "",
    ) -> Dict[str, Any]:
        spec = task if isinstance(task, dict) else {"goal": str(task or "")}
        goal = str(spec.get("goal") or spec.get("task") or "").strip()
        if not goal:
            return {"status": "invalid", "reason": "A non-empty task goal is required."}
        role_value = role or str(spec.get("role") or "")
        tools_list = list(tools if tools is not None else (spec.get("tools") or []))
        write_list = _normalize_files(
            write_files if write_files is not None else spec.get("write_files"))
        if side_effect is None:
            side_effect = spec.get("side_effect")
        if side_effect is None:
            side_effect = bool(write_list) or _side_effect_from_tools(tools_list)
        privacy_value = str(privacy or spec.get("privacy") or "private")
        if allow_remote is None:
            allow_remote = spec.get("allow_remote")
        if allow_remote is None:
            allow_remote = bool(self.settings.get("orchestrator_allow_remote", False))
        conv_id = str(conversation_id or spec.get("conversation_id") or "")
        run_id_value = str(run_id or spec.get("run_id") or "")
        with self._lock:
            runtime_assignments = self._active()
        route = self.route(
            goal, role=role_value, choices=choices, hardware=hardware,
            context_requirement=context_requirement or spec.get("context_requirement"),
            privacy=privacy_value, allow_remote=bool(allow_remote),
            remote_approved=bool(remote_approved), assignments=runtime_assignments,
            settings=self.settings)
        if route["status"] != "selected":
            return {"status": route["status"], "route": route, "reason": route["reason"]}
        chosen = route["chosen"]
        role_name = route["task_role"]
        duplicate_key = self._duplicate_key(role_name, goal, write_list)
        with self._lock:
            for existing in self._assignment_list():
                if existing.get("status") in ACTIVE_STATUSES and existing.get("duplicate_key") == duplicate_key:
                    return {
                        "status": "duplicate", "route": route,
                        "existing_id": existing["id"],
                        "reason": (
                            f"An identical {role_name} task is already "
                            f"{existing.get('status')} ({existing['id']}); duplicate work was prevented."),
                    }
            assignment_id = "sub-" + uuid.uuid4().hex[:10]
            now = self._now()
            preflight = chosen.get("preflight") if isinstance(chosen.get("preflight"), dict) else {}
            capacity = route["capacity"]
            assignment = {
                "id": assignment_id,
                "goal": goal,
                "role": role_name,
                "status": "queued",
                "progress": 0,
                "created": now, "updated": now, "started": None, "finished": None,
                "conversation_id": conv_id,
                "run_id": run_id_value,
                "parent_task_id": str(parent_task_id or spec.get("task_id") or ""),
                "model_id": chosen["id"], "model_name": chosen["name"],
                "model_kind": chosen["kind"], "provider": chosen.get("provider", ""),
                "model_ref": chosen.get("model_ref", ""),
                "is_local": bool(chosen.get("is_local", True)),
                "choice": {k: v for k, v in chosen.items() if k not in {"preflight"}},
                "selection": dict(chosen.get("selection") or {}),
                "preflight": preflight,
                "preflight_classification": chosen.get("preflight_classification"),
                "tools": tools_list,
                "context_scope": {
                    "conversation_id": conv_id, "run_id": run_id_value,
                    "project_path": str(project_path or spec.get("project_path")
                                         or self.settings.get("project_path") or "."),
                    "max_tool_calls": _clamp_int(max_tool_calls or spec.get("max_tool_calls"),
                                                 1, 12, 3),
                    "timeout": _clamp_int(timeout or spec.get("timeout"), 5, 600, 90),
                    "context_chars": len(str(context or spec.get("context") or "")),
                },
                "context_text": str(context or spec.get("context") or ""),
                "write_files": write_list,
                "side_effect": bool(side_effect),
                "duplicate_key": duplicate_key,
                "route_evidence": route["evidence"],
                "coordinator": route["coordinator"],
                "output": "", "error": "", "tool_results": [],
                "checkpoint": {"step": "queued", "updated": now},
                "can_start": False, "queue_reason": "",
            }
            running = self._running()
            conflict, blocker = self._has_write_conflict(assignment, running)
            if len(running) >= int(capacity["effective"]):
                assignment["queue_reason"] = (
                    f"Parallel limit reached ({len(running)}/{capacity['effective']} active, "
                    f"configured max {capacity['configured']}, pressure {capacity['pressure']}).")
            elif conflict:
                assignment["queue_reason"] = (
                    f"Queued behind {blocker}: overlapping write/side-effect work is sequenced.")
            else:
                assignment["can_start"] = True
            self.state["assignments"][assignment_id] = assignment
            self.state["order"].append(assignment_id)
            self._save_state()
        self._diag(
            "subagent_assignment_queued",
            f"Queued sub-agent {assignment_id} ({role_name}) on {chosen['name']}"
            + (f": {assignment['queue_reason']}" if assignment["queue_reason"] else ""),
            operation_id=assignment_id,
            details={"model_id": chosen["id"], "role": role_name,
                     "is_local": bool(chosen.get("is_local", True)),
                     "preflight": chosen.get("preflight_classification")})
        self._notify({"event": "assignment_queued", "assignment_id": assignment_id})
        return {
            "status": "queued", "assignment_id": assignment_id,
            "assignment": copy.deepcopy(assignment), "route": route,
            "can_start": assignment["can_start"],
            "queue_reason": assignment["queue_reason"],
        }

    @staticmethod
    def _duplicate_key(role: str, goal: str, files: List[str]) -> str:
        normalized = re.sub(r"\s+", " ", str(goal or "").casefold()).strip()
        payload = "|".join([str(role), normalized, ",".join(files)])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def can_start(self, assignment_id: str, *, hardware: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if not assignment or assignment.get("status") != "queued":
                return False, "Assignment is not queued."
            running = self._running()
        capacity = self.compute_capacity(hardware=hardware, assignments=self._active())
        if len(running) >= int(capacity["effective"]):
            return False, (
                f"Parallel limit reached ({len(running)}/{capacity['effective']}, "
                f"pressure {capacity['pressure']}).")
        conflict, blocker = self._has_write_conflict(assignment, running)
        if conflict:
            return False, f"Sequenced behind {blocker} for overlapping write/side-effect work."
        return True, ""

    def start_ready(self, *, hardware: Optional[Dict[str, Any]] = None,
                    runner: Optional[Callable[[Dict[str, Any], threading.Event], Any]] = None,
                    limit: Optional[int] = None) -> Dict[str, Any]:
        started: List[str] = []
        skipped: List[Dict[str, str]] = []
        with self._lock:
            queued = [a for a in self._assignment_list() if a.get("status") == "queued"]
        budget = None
        if limit is not None:
            budget = max(0, int(limit))
        candidate_ids = [a["id"] for a in queued]
        for aid in candidate_ids:
            if budget is not None and len(started) >= budget:
                break
            ok, reason = self.can_start(aid, hardware=hardware)
            with self._lock:
                assignment = self.state["assignments"].get(aid)
                if not assignment:
                    continue
                if not ok:
                    assignment["can_start"] = False
                    assignment["queue_reason"] = reason
                    skipped.append({"id": aid, "reason": reason})
                    continue
                assignment["status"] = "running"
                assignment["started"] = self._now()
                assignment["updated"] = self._now()
                assignment["progress"] = 5
                assignment["checkpoint"] = {
                    "step": "starting", "updated": self._now(),
                    "recovered": bool(assignment.get("recovered")),
                }
                event = threading.Event()
                self._cancel_events[aid] = event
                coordinator_id = self._coordinator(self.settings, []).get("id")
                if assignment.get("is_local") and assignment.get("model_id") != coordinator_id:
                    self._loaded_local_models.add(assignment["model_id"])
                self._save_state()
                started.append(aid)
                worker = threading.Thread(
                    target=self._run_assignment, args=(aid, runner or self._runner, event),
                    name=f"talven-{aid}", daemon=True)
                self._threads[aid] = worker
                worker.start()
        if skipped:
            self._save_state()
        return {"started": started, "skipped": skipped}

    def _run_assignment(self, assignment_id: str,
                        runner: Optional[Callable[[Dict[str, Any], threading.Event], Any]],
                        event: threading.Event) -> None:
        start = time.monotonic()
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            snapshot = copy.deepcopy(assignment) if assignment else None
            if snapshot is not None:
                self._save_state()
        if snapshot is None:
            return
        self._notify({"event": "assignment_started", "assignment_id": assignment_id,
                      "assignment": snapshot})
        result_obj: Any = None
        error = ""
        try:
            if runner is None and self._provider_factory is not None:
                runner = self.default_runner
            if runner is None:
                raise RuntimeError(
                    "No model runner is configured for sub-agent execution; "
                    "configure a provider factory or pass a runner.")
            result_obj = runner(snapshot, event)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        duration = round(time.monotonic() - start, 3)
        success, response, err, tool_results, result_error = self._normalize_result(
            result_obj, error)
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if assignment is None:
                return
            cancelled = event.is_set() or assignment.get("status") == "cancelled"
            assignment["finished"] = self._now()
            assignment["updated"] = self._now()
            assignment["duration_seconds"] = duration
            assignment["tool_results"] = tool_results
            assignment["output"] = str(response or "")[:16000]
            if cancelled:
                assignment["status"] = "cancelled"
                assignment["error"] = "Cancelled by user."
                assignment["output"] = ""
                assignment["progress"] = min(100, int(assignment.get("progress") or 0))
                assignment["checkpoint"] = {"step": "cancelled", "updated": self._now(),
                                            "tool_calls": len(tool_results), "duration_seconds": duration}
            elif success:
                assignment["status"] = "completed"
                assignment["progress"] = 100
                assignment["error"] = ""
                assignment["checkpoint"] = {"step": "completed", "updated": self._now(),
                                            "tool_calls": len(tool_results), "duration_seconds": duration}
            else:
                assignment["status"] = "failed"
                assignment["error"] = str(err or result_error or "Sub-agent failed")[:1000]
                assignment["checkpoint"] = {"step": "failed", "updated": self._now(),
                                            "tool_calls": len(tool_results),
                                            "error": assignment["error"][:300],
                                            "duration_seconds": duration}
            stats = self.state["model_stats"].setdefault(
                str(assignment["model_id"]),
                {"attempts": 0, "successes": 0, "failures": 0,
                 "total_duration_s": 0.0, "last_used": None})
            stats["attempts"] = int(stats.get("attempts") or 0) + 1
            if success and not cancelled:
                stats["successes"] = int(stats.get("successes") or 0) + 1
            else:
                stats["failures"] = int(stats.get("failures") or 0) + 1
            stats["total_duration_s"] = round(
                float(stats.get("total_duration_s") or 0.0) + duration, 3)
            stats["last_used"] = self._now()
            self._save_state()
            unloaded = self._maybe_unload_idle_locked()
        self._diag(
            "subagent_assignment_finished",
            f"Sub-agent {assignment_id} {assignment['status']} on {assignment['model_name']} "
            f"in {duration:.2f}s",
            severity="INFO" if assignment["status"] == "completed" else "WARNING",
            operation_id=assignment_id, duration_ms=duration * 1000.0,
            details={"status": assignment["status"], "role": assignment["role"],
                     "model_id": assignment["model_id"],
                     "is_local": assignment.get("is_local", True),
                     "tool_calls": len(tool_results)})
        self._notify({"event": "assignment_finished", "assignment_id": assignment_id,
                      "assignment": copy.deepcopy(assignment), "unloaded": unloaded})
        # A finished slot may unblock the next queued assignment (including one
        # that was sequenced behind a write/side-effect conflict).
        if assignment["status"] != "cancelled":
            try:
                self.start_ready(
                    runner=runner if runner is not None else self._runner, limit=1)
            except Exception as exc:
                self._diag("subagent_dispatch_failed",
                           f"Could not dispatch the next queued sub-agent: {exc}",
                           severity="WARNING", operation_id=assignment_id)
        with self._lock:
            self._threads.pop(assignment_id, None)
            self._cancel_events.pop(assignment_id, None)

    @staticmethod
    def _normalize_result(result_obj: Any, error: str) -> Tuple[bool, str, str, List[Any], str]:
        if result_obj is None:
            return False, "", error, [], error
        if hasattr(result_obj, "success"):
            success = bool(getattr(result_obj, "success", False))
            response = str(getattr(result_obj, "response", "") or "")
            err = str(getattr(result_obj, "error", "") or error or "")
            tools = list(getattr(result_obj, "tool_results", []) or [])
            return success, response, err, tools, err
        if isinstance(result_obj, dict):
            success = bool(result_obj.get("success", result_obj.get("ok", False)))
            response = str(result_obj.get("response", result_obj.get("output", "")) or "")
            err = str(result_obj.get("error", "") or error or "")
            tools = list(result_obj.get("tool_results", result_obj.get("tools", [])) or [])
            if not success and not err:
                err = str(result_obj.get("message") or "Sub-agent reported failure")
            return success, response, err, tools, err
        if isinstance(result_obj, str):
            return True, result_obj, "", [], ""
        return True, str(result_obj), "", [], ""

    def _maybe_unload_idle(self) -> List[str]:
        with self._lock:
            unloaded = self._maybe_unload_idle_locked()
        if unloaded:
            self._save_state()
            self._diag("subagent_model_unloaded",
                       f"Unloaded idle local sub-agent model(s): {', '.join(unloaded)}",
                       details={"models": unloaded})
        return unloaded

    def _maybe_unload_idle_locked(self) -> List[str]:
        if not bool(self.settings.get("orchestrator_unload_idle", True)):
            return []
        if self._unload_fn is None:
            return []
        coordinator_id = self._coordinator(self.settings, []).get("id")
        active_local = {
            str(a.get("model_id")) for a in self.state["assignments"].values()
            if a.get("status") in ACTIVE_STATUSES and a.get("is_local", True)
        }
        unloaded: List[str] = []
        for model_id in sorted(list(self._loaded_local_models)):
            if model_id in active_local or model_id == coordinator_id:
                continue
            try:
                result = self._unload_fn(model_id)
                if result is not False:
                    self._loaded_local_models.discard(model_id)
                    unloaded.append(model_id)
            except Exception as exc:
                self._diag("subagent_model_unload_failed",
                           f"Could not unload {model_id}: {exc}", severity="WARNING")
        return unloaded

    def cancel(self, assignment_id: str) -> Dict[str, Any]:
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if assignment is None:
                return {"status": "not_found", "assignment_id": assignment_id}
            if assignment.get("status") in {"completed", "failed", "cancelled"}:
                return {"status": assignment["status"], "assignment_id": assignment_id,
                        "assignment": copy.deepcopy(assignment)}
            was_running = assignment.get("status") == "running"
            if was_running:
                event = self._cancel_events.get(assignment_id)
                if event is not None:
                    event.set()
                assignment["cancel_requested"] = True
            else:
                assignment["status"] = "cancelled"
                assignment["finished"] = self._now()
                assignment["updated"] = self._now()
                assignment["error"] = "Cancelled before start."
                assignment["checkpoint"] = {"step": "cancelled", "updated": self._now()}
            self._save_state()
            view = copy.deepcopy(assignment)
        self._diag("subagent_assignment_cancelled",
                   f"Cancellation requested for {assignment_id} (running={was_running})",
                   operation_id=assignment_id,
                   details={"running": was_running})
        self._notify({"event": "assignment_cancelled", "assignment_id": assignment_id})
        return {"status": "cancel_requested" if was_running else "cancelled",
                "assignment_id": assignment_id, "assignment": view}

    def wait(self, timeout: Optional[float] = None) -> Dict[str, Any]:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                threads = [t for t in self._threads.values() if t.is_alive()]
            if not threads:
                break
            for thread in threads:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if remaining is not None and remaining <= 0:
                    return self.team_snapshot()
                thread.join(timeout=remaining)
            if deadline is not None and time.monotonic() >= deadline:
                break
        return self.team_snapshot()

    def recover(self) -> List[Dict[str, Any]]:
        recovered: List[Dict[str, Any]] = []
        with self._lock:
            for assignment in self.state["assignments"].values():
                if assignment.get("status") != "running":
                    continue
                assignment["status"] = "queued"
                assignment["recovered"] = True
                assignment["recovered_at"] = self._now()
                assignment["updated"] = self._now()
                assignment["queue_reason"] = "Recovered after an interrupted session; ready to resume from checkpoint."
                assignment["error"] = ""
                assignment["progress"] = min(int(assignment.get("progress") or 0), 50)
                checkpoint = assignment.get("checkpoint") if isinstance(
                    assignment.get("checkpoint"), dict) else {}
                checkpoint["step"] = "recovered"
                checkpoint["updated"] = self._now()
                assignment["checkpoint"] = checkpoint
                recovered.append(copy.deepcopy(assignment))
            if recovered:
                self._save_state()
        for item in recovered:
            self._notify({"event": "assignment_recovered", "assignment_id": item["id"]})
            self._diag("subagent_assignment_recovered",
                       f"Recovered interrupted sub-agent assignment {item['id']} to the queue",
                       operation_id=item["id"])
        return recovered

    def requeue(self, assignment_id: str) -> Dict[str, Any]:
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if assignment is None:
                return {"status": "not_found"}
            if assignment.get("status") == "running":
                return {"status": "running", "reason": "Cancel it before requeuing."}
            assignment["status"] = "queued"
            assignment["error"] = ""
            assignment["finished"] = None
            assignment["progress"] = 0
            assignment["updated"] = self._now()
            if isinstance(assignment.get("checkpoint"), dict):
                assignment["checkpoint"]["step"] = "requeued"
                assignment["checkpoint"]["updated"] = self._now()
            self._save_state()
            view = copy.deepcopy(assignment)
        self._diag("subagent_assignment_requeued", f"Requeued sub-agent assignment {assignment_id}",
                   operation_id=assignment_id)
        return {"status": "queued", "assignment": view}

    def record_checkpoint(self, assignment_id: str, step: str,
                          details: Optional[Dict[str, Any]] = None) -> bool:
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if assignment is None:
                return False
            checkpoint = assignment.get("checkpoint") if isinstance(
                assignment.get("checkpoint"), dict) else {}
            checkpoint.update({"step": str(step or "progress"), "updated": self._now()})
            if isinstance(details, dict) and details:
                checkpoint["details"] = details
            assignment["checkpoint"] = checkpoint
            assignment["updated"] = self._now()
            self._save_state()
        return True

    def _notify(self, event: Dict[str, Any]) -> None:
        if self._on_update is None:
            return
        try:
            self._on_update(copy.deepcopy(event))
        except Exception:
            pass

    # ── views / dispatch ─────────────────────────────────────────────────────
    def team_snapshot(self, *, hardware: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        hardware_report = hardware if isinstance(hardware, dict) else (
            self._last_hardware or {})
        capacity = self.compute_capacity(hardware=hardware_report, assignments=None)
        with self._lock:
            assignments = [copy.deepcopy(self.state["assignments"][i])
                           for i in self.state.get("order", [])
                           if i in self.state["assignments"]]
            coordinator = self._coordinator(self.settings, [])
            now = self._now()
        active, queued, recent = [], [], []
        for item in assignments:
            view = self._assignment_view(item, now)
            if item.get("status") == "running":
                active.append(view)
            elif item.get("status") == "queued":
                queued.append(view)
            else:
                recent.append(view)
        recent = recent[-10:][::-1]
        loaded_models = sorted({
            a["model_id"] for a in active if a.get("is_local", True)})
        return {
            "coordinator": coordinator,
            "active": active, "queued": queued, "recent": recent,
            "counts": {
                "active": len(active), "queued": len(queued),
                "completed": sum(1 for a in assignments if a.get("status") == "completed"),
                "failed": sum(1 for a in assignments if a.get("status") == "failed"),
                "cancelled": sum(1 for a in assignments if a.get("status") == "cancelled"),
            },
            "capacity": capacity,
            "loaded_local_models": loaded_models,
            "unloaded_models": sorted(self._loaded_local_models),
            "ram_available_mib": (hardware_report.get("ram") or {}).get("available_mib"),
            "timestamp": now,
        }

    @staticmethod
    def _assignment_view(item: Dict[str, Any], now: float) -> Dict[str, Any]:
        started = _number(item.get("started"))
        finished = _number(item.get("finished"))
        elapsed = None
        if started is not None:
            elapsed = round(max(0.0, (finished if finished is not None else now) - started), 1)
        ctx = item.get("context_scope") if isinstance(item.get("context_scope"), dict) else {}
        return {
            "id": item.get("id", ""), "goal": item.get("goal", ""),
            "role": item.get("role", "general"),
            "status": item.get("status", "queued"),
            "progress": int(item.get("progress") or 0),
            "model_id": item.get("model_id", ""),
            "model_name": item.get("model_name", ""),
            "model_kind": item.get("model_kind", "local"),
            "provider": item.get("provider", ""),
            "is_local": bool(item.get("is_local", True)),
            "preflight_classification": item.get("preflight_classification", "UNKNOWN"),
            "estimated_ram_mib": (item.get("preflight") or {}).get("estimated_ram_mib"),
            "tools": list(item.get("tools") or []),
            "write_files": list(item.get("write_files") or []),
            "side_effect": bool(item.get("side_effect")),
            "elapsed_seconds": elapsed,
            "duration_seconds": item.get("duration_seconds"),
            "output": str(item.get("output") or ""),
            "output_preview": str(item.get("output") or "")[:240],
            "error": str(item.get("error") or ""),
            "queue_reason": str(item.get("queue_reason") or ""),
            "checkpoint": copy.deepcopy(item.get("checkpoint") or {}),
            "conversation_id": item.get("conversation_id", ""),
            "run_id": item.get("run_id", ""),
            "recovered": bool(item.get("recovered")),
            "route_evidence": list(item.get("route_evidence") or []),
            "coordinator": item.get("coordinator") or {},
            "context_chars": ctx.get("context_chars", 0),
        }

    def default_runner(self, assignment: Dict[str, Any], cancel_event: threading.Event) -> Any:
        """Run one assignment through the isolated SubAgent implementation."""
        if cancel_event.is_set():
            return {"success": False, "error": "Cancelled before start."}
        provider = None
        if self._provider_factory is not None:
            provider = self._provider_factory(assignment.get("choice") or {})
        if provider is None:
            raise RuntimeError("No provider available for the selected sub-agent model.")
        from src.core.sub_agent import SubAgent, SubAgentTask
        scope = assignment.get("context_scope") or {}
        task = SubAgentTask(
            goal=assignment.get("goal", ""),
            tools=list(assignment.get("tools") or []),
            context=assignment.get("context_text", ""),
            timeout=int(scope.get("timeout", 90) or 90),
            max_tool_calls=int(scope.get("max_tool_calls", 3) or 3),
        )
        sub = SubAgent(
            llm_provider=provider,
            project_path=str(scope.get("project_path") or "."),
            task=task,
            on_status=lambda msg: self._record_progress(assignment["id"], msg),
        )
        return sub.run()

    def _record_progress(self, assignment_id: str, message: str) -> None:
        with self._lock:
            assignment = self.state["assignments"].get(assignment_id)
            if assignment is None or assignment.get("status") != "running":
                return
            assignment["updated"] = self._now()
            assignment["progress"] = min(90, int(assignment.get("progress") or 5) + 5)
            checkpoint = assignment.get("checkpoint") if isinstance(
                assignment.get("checkpoint"), dict) else {}
            checkpoint["step"] = str(message or "working")[:160]
            checkpoint["updated"] = self._now()
            assignment["checkpoint"] = checkpoint

    def run_tasks(
        self,
        tasks: List[Dict[str, Any]],
        *,
        role: str = "",
        privacy: str = "private",
        allow_remote: Optional[bool] = None,
        remote_approved: bool = False,
        timeout: float = 120.0,
        runner: Optional[Callable[[Dict[str, Any], threading.Event], Any]] = None,
        choices: Optional[List[Dict[str, Any]]] = None,
        hardware: Optional[Dict[str, Any]] = None,
        conversation_id: str = "",
        run_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Submit, schedule and collect a small batch of isolated tasks."""
        if not isinstance(tasks, list) or not tasks:
            return []
        submitted = []
        for raw_task in tasks[:8]:
            spec = raw_task if isinstance(raw_task, dict) else {"goal": str(raw_task)}
            if role and "role" not in spec:
                spec = {**spec, "role": role}
            res = self.submit(
                spec, choices=choices, hardware=hardware,
                privacy=str(spec.get("privacy") or privacy),
                allow_remote=allow_remote if "allow_remote" not in spec else spec.get("allow_remote"),
                remote_approved=remote_approved if "remote_approved" not in spec else bool(spec.get("remote_approved")),
                conversation_id=conversation_id, run_id=run_id,
                max_tool_calls=int(spec.get("max_tool_calls", 3) or 3),
                timeout=int(spec.get("timeout", 90) or 90),
                context=str(spec.get("context") or ""),
                tools=list(spec.get("tools") or []),
                write_files=spec.get("write_files"),
                side_effect=spec.get("side_effect"),
            )
            submitted.append((spec, res))
        if any(res.get("status") == "queued" for _spec, res in submitted):
            self.start_ready(hardware=hardware, runner=runner or self._runner)
        self.wait(timeout=timeout)
        output: List[Dict[str, Any]] = []
        for spec, res in submitted:
            status = res.get("status")
            aid = res.get("assignment_id") or res.get("existing_id")
            if status in {"needs_remote_approval", "no_candidate", "invalid"}:
                output.append({
                    "success": False, "status": status,
                    "goal": spec.get("goal", ""),
                    "error": res.get("reason", ""), "response": "",
                    "remote_candidate": (res.get("route") or {}).get("remote_candidate"),
                    "evidence": (res.get("route") or {}).get("evidence", []),
                })
                continue
            if status == "duplicate":
                with self._lock:
                    existing = copy.deepcopy(self.state["assignments"].get(aid) or {})
                output.append({
                    "success": existing.get("status") == "completed",
                    "status": "duplicate", "assignment_id": aid,
                    "goal": spec.get("goal", ""),
                    "model_name": existing.get("model_name", ""),
                    "response": existing.get("output", ""),
                    "error": "Duplicate of an active assignment; reused existing work.",
                    "evidence": existing.get("route_evidence", []),
                })
                continue
            with self._lock:
                assignment = copy.deepcopy(self.state["assignments"].get(aid) or {})
            output.append({
                "success": assignment.get("status") == "completed",
                "status": assignment.get("status", status),
                "assignment_id": aid,
                "goal": spec.get("goal", ""),
                "role": assignment.get("role", ""),
                "model_id": assignment.get("model_id", ""),
                "model_name": assignment.get("model_name", ""),
                "model_kind": assignment.get("model_kind", ""),
                "response": assignment.get("output", ""),
                "error": assignment.get("error", ""),
                "tool_results": assignment.get("tool_results", []),
                "evidence": assignment.get("route_evidence", []),
                "preflight": assignment.get("preflight_classification", ""),
                "queue_reason": assignment.get("queue_reason", ""),
            })
        return output
