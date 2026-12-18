"""Structured, secret-safe diagnostics and Developer Mode logging.

Two bounded JSON Lines sinks live under ``data/logs``:

* ``fatal.jsonl`` always records minimal sanitized fatal errors and critical
  application failures, even when Developer Mode is off, so a user can recover.
* ``diagnostics.jsonl`` records rich structured events only while Developer
  Mode is enabled (timestamp, severity, subsystem, event, message, correlation
  and run/conversation identifiers, duration, exception chain and redacted
  details).

Secrets are redacted *before* a record is written and again when a support
bundle is assembled.  Correlation identifiers flow through a ``contextvars``
scope and are forwarded to the Rust engine so one operation can be traced
end-to-end.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import platform
import re
import sys
import threading
import time
import traceback
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LOG_DIR = PROJECT_ROOT / "data" / "logs"
FATAL_LOG_NAME = "fatal.jsonl"
DIGEST_LOG_NAME = "diagnostics.jsonl"
RUST_LOG_NAME = "engine-rust.jsonl"

SUBSYSTEMS: Tuple[str, ...] = (
    "application", "gui", "engine", "model_runtime", "agent", "subagent",
    "browser", "network", "tools", "terminal", "downloads", "persistence",
    "errors", "installer",
)
SEVERITIES: Tuple[str, ...] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}

# Keys whose values must never be written or exported.
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(api[_-]?key|access[_-]?key|secret|token|password|passwd|pwd|"
    r"authorization|cookie|credential|private[_-]?key|wifi[_-]?key|"
    r"wlan[_-]?key|keyring|bearer)"
)

# Textual secret shapes: provider keys, authorization headers, password=...
_TEXT_SECRET_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{6,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(?:sk|ant|rk|pk)-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"(?i)\bgh[pousr]_[A-Za-z0-9]{10,}"), "[REDACTED]"),
    (re.compile(r"(?i)\bAKIA[0-9A-Z]{12,}\b"), "[REDACTED]"),
    (re.compile(r"(?i)(authorization|proxy-authorization)\s*[:=]\s*[^\r\n,;]+"),
     r"\1: [REDACTED]"),
    (re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|secret[_-]?key|password|passwd|"
        r"pwd|token|secret|wifi[_-]?key)\b\s*[:=]\s*[\"']?[^\s\"',;]+"),
     r"\1=[REDACTED]"),
    (re.compile(r"(?i)\b(?:key=clear|key\s+clear)\b"), "[REDACTED]"),
    (re.compile(r"(?i)<keyMaterial>[^<]*</keyMaterial>"), "<keyMaterial>[REDACTED]</keyMaterial>"),
    (re.compile(r"(?i)\b(keyMaterial|psk|pre[_-]?shared[_-]?key)\b\s*[:=]\s*[^\s\"'<,;]+"),
     r"\1=[REDACTED]"),
    (re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.S),
     "[REDACTED PRIVATE KEY]"),
)

# Settings that are safe to include verbatim in a support bundle.  Everything
# else is exported as a type/structure marker only.
_SAFE_CONFIG_KEYS = {
    "theme", "accent", "density", "font_size", "animations", "reduce_motion",
    "proximity_effects", "developer_mode", "developer_log_level",
    "developer_log_max_mb", "performance_overlay", "work_mode",
    "coding_workflow", "model_profile", "server_host", "server_port",
    "ctx_size", "threads", "response_max_tokens", "stream", "memory_enabled",
    "cloud_provider", "image_provider", "vision_provider", "allow_tools",
    "desktop_operator_enabled", "sidebar_collapsed", "start_home",
    "auto_title", "show_timestamps", "enter_to_send", "tray_enabled",
    "close_to_tray", "keep_engine_running", "notify_system",
    "notify_background", "notify_sound", "model_storage_configured",
}

_correlation_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "talven_correlation_id", default="")
_context_var: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "talven_diag_context", default=None)


def new_correlation_id(prefix: str = "op") -> str:
    """Create a short unique correlation identifier for one operation."""
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def current_correlation_id() -> str:
    return _correlation_var.get() or ""


def current_context() -> Dict[str, Any]:
    return dict(_context_var.get() or {})


@contextlib.contextmanager
def correlation_scope(correlation_id: Optional[str] = None,
                      **fields: Any) -> Iterator[str]:
    """Bind a correlation id and optional run/chat/task identifiers."""
    ident = correlation_id or new_correlation_id()
    inherited = current_context()
    inherited.update({key: value for key, value in fields.items() if value is not None})
    corr_token = _correlation_var.set(ident)
    ctx_token = _context_var.set(inherited)
    try:
        yield ident
    finally:
        _correlation_var.reset(corr_token)
        _context_var.reset(ctx_token)


@contextlib.contextmanager
def bind_context(**fields: Any) -> Iterator[Dict[str, Any]]:
    """Add fields (conversation_id, run_id, subsystem, ...) to log events."""
    merged = current_context()
    merged.update({key: value for key, value in fields.items() if value is not None})
    token = _context_var.set(merged)
    try:
        yield merged
    finally:
        _context_var.reset(token)


@contextlib.contextmanager
def operation_context(prefix: str = "op", **fields: Any) -> Iterator[str]:
    ident = new_correlation_id(prefix)
    with correlation_scope(ident, operation_id=fields.pop("operation_id", ident),
                           **fields) as value:
        yield value


def redact_text(value: Any) -> str:
    """Remove secret-shaped substrings from text before storage/display."""
    text = str(value if value is not None else "")
    if not text:
        return ""
    for pattern, replacement in _TEXT_SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_value(value: Any, *, key: str = "") -> Any:
    """Recursively redact dictionaries/lists using both keys and text shapes."""
    if key and _SENSITIVE_KEY_RE.search(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        clean: Dict[str, Any] = {}
        for item_key, item_value in value.items():
            text_key = str(item_key)
            if _SENSITIVE_KEY_RE.search(text_key):
                clean[text_key] = "[REDACTED]"
            else:
                clean[text_key] = redact_value(item_value, key=text_key)
        return clean
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_text(value)


def sanitize_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Return a copy of a structured record with all secret fields removed."""
    clean: Dict[str, Any] = {}
    for key, value in record.items():
        if _SENSITIVE_KEY_RE.search(str(key)):
            clean[key] = "[REDACTED]"
        elif key == "exception" and isinstance(value, dict):
            # Preserve only the keys actually present so minimal fatal
            # records written with Developer Mode off stay minimal.
            clean_exc: Dict[str, Any] = {}
            if "type" in value:
                clean_exc["type"] = redact_text(value.get("type", ""))
            if "message" in value:
                clean_exc["message"] = redact_text(value.get("message", ""))
            if isinstance(value.get("chain"), list):
                clean_exc["chain"] = [
                    redact_text(item) for item in value.get("chain") or []
                ]
            if "stack" in value:
                clean_exc["stack"] = redact_text(value.get("stack", ""))
            clean[key] = clean_exc
        elif key in {"message", "error"} and value is not None:
            clean[key] = redact_text(value)
        else:
            clean[key] = redact_value(value, key=str(key))
    return clean


def _utc_now() -> Tuple[str, float]:
    now = time.time()
    stamp = datetime.fromtimestamp(now, tz=timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")
    return stamp, now


def _rotate_if_needed(path: Path, max_bytes: int, max_files: int,
                      incoming: int) -> None:
    try:
        current = path.stat().st_size if path.exists() else 0
    except OSError:
        current = 0
    if current + incoming <= max_bytes or max_bytes <= 0:
        return
    keep = max(1, int(max_files))
    oldest = path.with_name(f"{path.name}.{keep - 1}")
    try:
        if oldest.exists():
            oldest.unlink()
    except OSError:
        pass
    for index in range(keep - 2, 0, -1):
        source = path.with_name(f"{path.name}.{index}")
        target = path.with_name(f"{path.name}.{index + 1}")
        if source.exists():
            try:
                os.replace(source, target)
            except OSError:
                pass
    if path.exists():
        try:
            os.replace(path, path.with_name(f"{path.name}.1"))
        except OSError:
            pass


class DiagnosticStore:
    """Bounded, rotating, redacting JSONL diagnostic sink."""

    def __init__(self, log_dir: Path | str = DEFAULT_LOG_DIR, *,
                 developer_mode: bool = False, max_bytes: int = 8 * 1024 * 1024,
                 max_files: int = 4, level: str = "INFO") -> None:
        self.log_dir = Path(log_dir)
        self.developer_mode = bool(developer_mode)
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self.max_files = max(1, int(max_files))
        self.level = str(level or "INFO").upper()
        self._lock = threading.RLock()

    # -- configuration -------------------------------------------------
    @property
    def fatal_path(self) -> Path:
        return self.log_dir / FATAL_LOG_NAME

    @property
    def diagnostics_path(self) -> Path:
        return self.log_dir / DIGEST_LOG_NAME

    @property
    def rust_path(self) -> Path:
        return self.log_dir / RUST_LOG_NAME

    def configure(self, *, developer_mode: Optional[bool] = None,
                  max_bytes: Optional[int] = None, max_files: Optional[int] = None,
                  level: Optional[str] = None) -> None:
        with self._lock:
            if developer_mode is not None:
                self.developer_mode = bool(developer_mode)
            if max_bytes is not None:
                self.max_bytes = max(64 * 1024, int(max_bytes))
            if max_files is not None:
                self.max_files = max(1, int(max_files))
            if level is not None:
                self.level = str(level or "INFO").upper()
            self._sync_env()
            self.maintenance()

    def _sync_env(self) -> None:
        """Tell the Rust engine where to write correlated structured logs."""
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            os.environ["TALVEN_RUST_LOG_FILE"] = str(self.rust_path)
            os.environ["TALVEN_DEVELOPER_MODE"] = "1" if self.developer_mode else "0"
            os.environ["TALVEN_RUST_LOG_MAX_BYTES"] = str(self.max_bytes)
        except OSError:
            pass

    def maintenance(self) -> None:
        with self._lock:
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                if self.rust_path.exists():
                    _rotate_if_needed(self.rust_path, self.max_bytes,
                                      self.max_files, 0)
            except OSError:
                pass

    # -- writing -------------------------------------------------------
    def _enabled_for(self, severity: str, fatal: bool) -> Tuple[bool, bool]:
        """Return (write_diagnostics, write_fatal)."""
        if fatal or severity == "CRITICAL":
            return self.developer_mode, True
        if not self.developer_mode:
            return False, False
        threshold = _SEVERITY_RANK.get(self.level, 1)
        if _SEVERITY_RANK.get(severity, 1) < threshold:
            return False, False
        return True, False

    def record(self, subsystem: str, event: str, message: str = "", *,
               severity: str = "INFO", **fields: Any) -> Optional[Dict[str, Any]]:
        severity = str(severity or "INFO").upper()
        if severity not in _SEVERITY_RANK:
            severity = "INFO"
        fatal = bool(fields.pop("fatal", False)) or severity == "CRITICAL"
        write_diag, write_fatal = self._enabled_for(severity, fatal)
        if not write_diag and not write_fatal:
            return None
        developer_mode_on = bool(self.developer_mode)

        context = current_context()
        stamp, now = _utc_now()
        error_obj = fields.pop("error", None)
        exception_info = fields.pop("exception", None)
        if error_obj is not None:
            message = f"{message}: {error_obj}" if message else str(error_obj)
        if exception_info is None and fields.pop("exc_info", False):
            exc_type, exc_value, exc_tb = sys.exc_info()
            if exc_type is not None:
                chain = []
                seen = exc_value
                while seen is not None and len(chain) < 6:
                    chain.append(f"{type(seen).__name__}: {seen}")
                    seen = seen.__cause__ or seen.__context__
                exception_info = {
                    "type": exc_type.__name__,
                    "message": "".join(
                        traceback.format_exception_only(exc_type, exc_value)).strip(),
                    "chain": chain,
                    "stack": "".join(traceback.format_exception(
                        exc_type, exc_value, exc_tb))[-12_000:],
                }
        if isinstance(exception_info, BaseException):
            exception_info = {
                "type": type(exception_info).__name__,
                "message": str(exception_info),
                "chain": [f"{type(exception_info).__name__}: {exception_info}"],
                "stack": "".join(traceback.format_exception(
                    type(exception_info), exception_info,
                    exception_info.__traceback__))[-12_000:],
            }
        if isinstance(exception_info, dict) and not self.developer_mode:
            # Minimal sanitized fatal record: keep type + short message only.
            exception_info = {
                "type": str(exception_info.get("type", ""))[:120],
                "message": redact_text(exception_info.get("message", ""))[:300],
            }

        correlation_value = fields.pop("correlation_id", "")
        explicit_details = fields.pop("details", None)
        entry: Dict[str, Any] = {
            "ts": stamp,
            "timestamp": now,
            "severity": severity,
            "subsystem": str(subsystem or "application"),
            "event": str(event or "event"),
            "message": redact_text(message)[:4000],
        }
        if developer_mode_on:
            entry["correlation_id"] = current_correlation_id() or correlation_value
        if developer_mode_on:
            for key in ("conversation_id", "run_id", "task_id", "operation_id",
                        "model_id", "tool", "duration_ms"):
                value = fields.pop(key, None)
                if value is None:
                    value = context.get(key)
                if value is not None:
                    entry[key] = redact_value(value, key=key)
        if exception_info:
            entry["exception"] = exception_info
        # With Developer Mode off, a fatal record stays minimal: no rich
        # details/prompt identifiers beyond the sanitized message above.
        if developer_mode_on:
            merged_details: Dict[str, Any] = {}
            if isinstance(explicit_details, dict):
                merged_details.update(explicit_details)
            elif explicit_details is not None:
                merged_details["details"] = explicit_details
            merged_details.update(fields)
            if merged_details:
                entry["details"] = redact_value(merged_details)
        entry = sanitize_record(entry)
        line = json.dumps(entry, ensure_ascii=False, default=str) + "\n"

        with self._lock:
            try:
                self.log_dir.mkdir(parents=True, exist_ok=True)
                encoded = len(line.encode("utf-8"))
                if write_diag:
                    _rotate_if_needed(self.diagnostics_path, self.max_bytes,
                                      self.max_files, encoded)
                    with self.diagnostics_path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                if write_fatal:
                    _rotate_if_needed(self.fatal_path, self.max_bytes,
                                      self.max_files, encoded)
                    with self.fatal_path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                self._sync_env()
            except OSError:
                return None
        return entry

    # -- reading -------------------------------------------------------
    def _read_jsonl(self, path: Path) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        if not path.exists():
            return records
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(value, dict):
                        records.append(sanitize_record(value))
        except OSError:
            pass
        return records

    def read_all(self) -> List[Dict[str, Any]]:
        """Read every retained log (rotated first, current last)."""
        records: List[Dict[str, Any]] = []
        with self._lock:
            for base in (self.fatal_path, self.diagnostics_path, self.rust_path):
                # Rotation shifts .1 -> .2, so the newest old file is .1;
                # read the highest index first, then down to .1, then current.
                rotated = sorted(
                    [item for item in self.log_dir.glob(f"{base.name}.*") if
                     item.name[len(base.name) + 1:].isdigit()],
                    key=lambda item: int(item.name.rsplit(".", 1)[1]),
                    reverse=True)
                for path in rotated:
                    records.extend(self._read_jsonl(path))
                records.extend(self._read_jsonl(base))
        return records

    def recent(self, limit: int = 300, *, severity: str = "",
               subsystem: str = "", search: str = "") -> List[Dict[str, Any]]:
        """Return newest-first records filtered by level/subsystem/search."""
        records = self.read_all()
        severity = str(severity or "").upper().strip()
        subsystem = str(subsystem or "").lower().strip()
        needle = str(search or "").lower().strip()
        filtered: List[Dict[str, Any]] = []
        for record in records:
            if severity and str(record.get("severity", "")).upper() != severity:
                continue
            if subsystem and str(record.get("subsystem", "")).lower() != subsystem:
                continue
            if needle:
                haystack = " ".join(str(record.get(key, "")) for key in (
                    "event", "message", "subsystem", "correlation_id",
                    "conversation_id", "run_id", "task_id", "operation_id",
                    "model_id", "tool")).lower()
                if needle not in haystack:
                    continue
            filtered.append(record)
        filtered.sort(key=lambda item: float(item.get("timestamp") or 0.0),
                      reverse=True)
        return filtered[:max(1, int(limit))]

    def counts(self) -> Dict[str, int]:
        records = self.read_all()
        by_severity = {name: 0 for name in SEVERITIES}
        for record in records:
            severity = str(record.get("severity", "INFO")).upper()
            by_severity[severity] = by_severity.get(severity, 0) + 1
        return {"total": len(records), **by_severity}

    # -- support bundles ----------------------------------------------
    def _config_structure(self, settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        structure: Dict[str, Any] = {}
        for key, value in (settings or {}).items():
            if key in _SAFE_CONFIG_KEYS:
                structure[key] = redact_value(value, key=key)
            elif _SENSITIVE_KEY_RE.search(str(key)):
                structure[key] = "[REDACTED]"
            else:
                if isinstance(value, dict):
                    structure[key] = {"__type__": "object", "keys": sorted(
                        str(item) for item in value.keys())[:20]}
                elif isinstance(value, (list, tuple)):
                    structure[key] = {"__type__": "array", "length": len(value)}
                elif isinstance(value, bool):
                    structure[key] = {"__type__": "boolean"}
                elif isinstance(value, (int, float)):
                    structure[key] = {"__type__": "number"}
                else:
                    structure[key] = {"__type__": "string", "length": len(str(value))}
        return structure

    def build_bundle_files(self, *, settings: Optional[Dict[str, Any]] = None,
                           app_version: str = "") -> Dict[str, str]:
        manifest = {
            "product": "Talven",
            "app_version": str(app_version or "unknown"),
            "generated_at": _utc_now()[0],
            "developer_mode": bool(self.developer_mode),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "redaction": (
                "API keys, tokens, passwords, cookies, authorization headers "
                "and saved network credentials are redacted before writing and "
                "again on export. Private prompt content is not included."),
            "files": ["manifest.json", "config_structure.json", "diagnostics.jsonl",
                      "fatal.jsonl", "engine-rust.jsonl"],
        }
        files: Dict[str, str] = {
            "manifest.json": json.dumps(manifest, indent=2, ensure_ascii=False),
            "config_structure.json": json.dumps(
                self._config_structure(settings), indent=2, ensure_ascii=False),
        }
        for name, path in (("diagnostics.jsonl", self.diagnostics_path),
                           ("fatal.jsonl", self.fatal_path),
                           ("engine-rust.jsonl", self.rust_path)):
            lines: List[str] = []
            if path.exists():
                with self._lock:
                    for raw in path.read_text(
                            encoding="utf-8", errors="replace").splitlines():
                        raw = raw.strip()
                        if not raw:
                            continue
                        try:
                            value = json.loads(raw)
                            if isinstance(value, dict):
                                value = sanitize_record(value)
                            lines.append(json.dumps(value, ensure_ascii=False))
                        except ValueError:
                            lines.append(redact_text(raw))
            files[name] = "\n".join(lines) + ("\n" if lines else "")
        return files

    def preview_bundle(self, *, settings: Optional[Dict[str, Any]] = None,
                       app_version: str = "") -> str:
        """Human-readable, already-redacted preview shown before export."""
        files = self.build_bundle_files(settings=settings, app_version=app_version)
        counts = {}
        for name, text in files.items():
            counts[name] = len([line for line in text.splitlines() if line.strip()])
        lines = [
            "Talven diagnostic support bundle preview",
            "All secrets are redacted before export (api keys, tokens, "
            "passwords, cookies, authorization, Wi-Fi keys).",
            "",
            "Files:",
        ]
        for name in sorted(files):
            lines.append(f"  {name}: {counts.get(name, 0)} line(s), "
                         f"{len(files[name].encode('utf-8'))} bytes")
        sample = [line for line in files.get("diagnostics.jsonl", "").splitlines()
                  if line.strip()][-5:]
        if sample:
            lines.append("")
            lines.append("Most recent diagnostics (redacted):")
            lines.extend(f"  {line[:240]}" for line in sample)
        return "\n".join(lines)

    def export_bundle(self, destination: Path | str, *,
                      settings: Optional[Dict[str, Any]] = None,
                      app_version: str = "") -> Dict[str, Any]:
        target = Path(destination)
        files = self.build_bundle_files(settings=settings, app_version=app_version)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for name, text in files.items():
                    zf.writestr(name, text)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(target), "files": sorted(files)}


# Module-level default store used by the application and engines.
_default_store = DiagnosticStore()


def configure_diagnostics(*, log_dir: Optional[Path | str] = None,
                          developer_mode: Optional[bool] = None,
                          max_bytes: Optional[int] = None,
                          max_files: Optional[int] = None,
                          level: Optional[str] = None) -> DiagnosticStore:
    global _default_store
    if log_dir is not None and Path(log_dir) != _default_store.log_dir:
        previous = _default_store
        _default_store = DiagnosticStore(
            log_dir, developer_mode=previous.developer_mode,
            max_bytes=previous.max_bytes, max_files=previous.max_files,
            level=previous.level)
    _default_store.configure(
        developer_mode=developer_mode, max_bytes=max_bytes,
        max_files=max_files, level=level)
    return _default_store


def get_store() -> DiagnosticStore:
    return _default_store


def set_developer_mode(enabled: bool, **kwargs: Any) -> DiagnosticStore:
    return configure_diagnostics(developer_mode=bool(enabled), **kwargs)


def developer_mode_enabled() -> bool:
    return bool(_default_store.developer_mode)


def log_event(subsystem: str, event: str, message: str = "", *,
              severity: str = "INFO", **fields: Any) -> Optional[Dict[str, Any]]:
    return _default_store.record(subsystem, event, message, severity=severity,
                                 **fields)


def log_fatal(subsystem: str, event: str, message: str = "",
              error: Any = None, **fields: Any) -> Optional[Dict[str, Any]]:
    return _default_store.record(subsystem, event, message, severity="CRITICAL",
                                 fatal=True, error=error, **fields)


def recent_events(limit: int = 300, **filters: Any) -> List[Dict[str, Any]]:
    return _default_store.recent(limit, **filters)


def diagnostics_counts() -> Dict[str, int]:
    return _default_store.counts()


def install_exception_hooks(store: Optional[DiagnosticStore] = None) -> None:
    """Record uncaught main/thread exceptions as sanitized fatal entries.

    This always stays active (even with Developer Mode off) so a crash leaves
    a minimal, secret-safe recovery record.  Existing hook behavior is kept
    for the interactive terminal, but stack traces are never printed into the
    chat UI or written unredacted.
    """
    import threading

    target = store or _default_store
    previous_sys = sys.excepthook
    previous_thread = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb):
        try:
            target.record(
                "errors", "uncaught_exception",
                f"{getattr(exc_type, '__name__', 'Exception')}: {exc_value}",
                severity="CRITICAL", fatal=True,
                exception={
                    "type": getattr(exc_type, "__name__", "Exception"),
                    "message": redact_text(str(exc_value))[:300],
                    "chain": [],
                    "stack": redact_text("".join(traceback.format_exception(
                        exc_type, exc_value, exc_tb))[-12_000:]),
                })
        except Exception:
            pass
        try:
            if previous_sys is not None and previous_sys is not _sys_hook:
                previous_sys(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    def _thread_hook(args):
        try:
            target.record(
                "errors", "uncaught_thread_exception",
                f"{getattr(args.exc_type, '__name__', 'Exception')}: {args.exc_value}",
                severity="CRITICAL", fatal=True,
                exception={
                    "type": getattr(args.exc_type, "__name__", "Exception"),
                    "message": redact_text(str(args.exc_value))[:300],
                    "chain": [],
                    "stack": redact_text("".join(traceback.format_exception(
                        args.exc_type, args.exc_value, args.exc_traceback))[-12_000:]),
                })
        except Exception:
            pass
        try:
            if previous_thread is not None and previous_thread is not _thread_hook:
                previous_thread(args)
        except Exception:
            pass

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


def record_exception(subsystem: str, event: str, message: str,
                     exc: BaseException, **fields: Any) -> Optional[Dict[str, Any]]:
    """Convenience helper for recording a caught exception with its chain."""
    return _default_store.record(
        subsystem, event, message, severity=fields.pop("severity", "ERROR"),
        exception=exc, **fields)
