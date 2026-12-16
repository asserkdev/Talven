"""Talven-owned process, worker, and shutdown lifecycle.

Everything Talven starts on behalf of the user (local model servers, browser
automation sessions, helper processes) is registered here with the exact PID
and executable path that Talven launched.  Shutdown is bounded: request
graceful termination, wait briefly, then force-stop only the exact process
whose image still matches the recorded Talven-owned executable.  A recycled or
unrelated PID is never killed.

The registry and lock are persisted atomically under ``data/`` so a crash can
be detected and cleaned up safely on the next launch.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"

_IS_WINDOWS = os.name == "nt"

if _IS_WINDOWS:  # pragma: no cover - exercised on Windows hosts
    from ctypes import wintypes

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _PROCESS_TERMINATE = 0x0001
    _SYNCHRONIZE = 0x00100000
    _STILL_ACTIVE = 259
    _WM_CLOSE = 0x0010

    _kernel32 = ctypes.windll.kernel32
    _user32 = ctypes.windll.user32
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
    _kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    ]
    _kernel32.GetProcessTimes.restype = wintypes.BOOL
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    try:
        os.replace(temp, path)
    except OSError:
        # OneDrive can briefly refuse replace; fall back to a direct write.
        path.write_text(temp.read_text(encoding="utf-8"), encoding="utf-8")
        temp.unlink(missing_ok=True)


def _normalize_path(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.abspath(text))
    except Exception:
        return os.path.normcase(text)


def process_image(pid: int) -> str:
    """Return the full executable path for *pid*, or empty when unavailable."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return ""
    if pid <= 0:
        return ""
    if _IS_WINDOWS:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
            return ""
        finally:
            _kernel32.CloseHandle(handle)
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return ""


def process_creation_time(pid: int) -> Optional[float]:
    """Return the process creation timestamp (Unix seconds) when available."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0 or not _IS_WINDOWS:
        return None
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not _kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            return None
        ticks = (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
        # 100-nanosecond ticks since 1601-01-01.
        return ticks / 10_000_000 - 11_644_473_600
    finally:
        _kernel32.CloseHandle(handle)


def process_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if _IS_WINDOWS:
        handle = _kernel32.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, pid
        )
        if not handle:
            # Cannot query it: do not treat it as a Talven-owned live process.
            return False
        try:
            exit_code = wintypes.DWORD(0)
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == _STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _post_close_windows(pid: int) -> None:
    """Ask top-level windows owned by *pid* to close (graceful request)."""
    if not _IS_WINDOWS:
        return

    def _callback(hwnd, _lparam):
        owner = wintypes.DWORD(0)
        try:
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if int(owner.value) == pid:
                _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
        except Exception:
            pass
        return True

    try:
        callback = _WNDENUMPROC(_callback)
        _user32.EnumWindows(callback, 0)
    except Exception:
        pass


def _force_terminate_exact(pid: int, *, tree: bool = False) -> bool:
    """Force-terminate one exact PID after ownership verification.

    ``tree`` is only used for browser automation processes Talven launched
    with its own profile and whose renderer children must close with them.
    """
    if _IS_WINDOWS:
        if tree:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, text=True, timeout=6,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if not process_alive(pid):
                    return True
                time.sleep(0.05)
            return not process_alive(pid)
        handle = _kernel32.OpenProcess(
            _PROCESS_TERMINATE | _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE,
            False, pid,
        )
        if handle:
            try:
                _kernel32.TerminateProcess(handle, 1)
                _kernel32.WaitForSingleObject(handle, 2500)
            finally:
                _kernel32.CloseHandle(handle)
            return not process_alive(pid)
        # Fall back to an exact-PID taskkill (no wildcard, no image-name kill).
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True, text=True, timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if not process_alive(pid):
                    return True
                time.sleep(0.05)
            return not process_alive(pid) and result.returncode == 0
        except Exception:
            return False
    try:
        os.kill(pid, 9)
        return True
    except OSError:
        return False


def _graceful_signal(pid: int) -> None:
    if _IS_WINDOWS:
        _post_close_windows(pid)
        return
    try:
        os.kill(pid, 15)
    except OSError:
        pass


def executable_matches(record: Dict[str, Any]) -> bool:
    """Confirm the live PID still belongs to the executable Talven launched."""
    pid = int(record.get("pid") or 0)
    if not process_alive(pid):
        return False
    expected_raw = str(record.get("executable") or "").strip()
    if not expected_raw:
        return False
    actual = process_image(pid)
    if not actual:
        return False
    expected = os.path.normcase(expected_raw)
    actual_norm = os.path.normcase(actual)
    if os.path.dirname(expected):
        if _normalize_path(expected) != _normalize_path(actual_norm):
            return False
    else:
        if os.path.basename(actual_norm) != os.path.basename(expected):
            return False
    # Creation time guards against the narrowest PID-reuse race.
    recorded_created = record.get("created_at")
    if recorded_created:
        try:
            actual_created = process_creation_time(pid)
            if actual_created is not None:
                if abs(float(actual_created) - float(recorded_created)) > 3.0:
                    return False
        except (TypeError, ValueError):
            pass
    return True


class LifecycleManager:
    """Owner of every process/worker/cleanup Talven creates."""

    def __init__(self, data_dir: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.registry_path = self.data_dir / "owned_processes.json"
        self.lock_path = self.data_dir / "talven.lock"
        self.last_exit_path = self.data_dir / "last_exit.json"
        self._lock = threading.RLock()
        self._processes: Dict[int, Dict[str, Any]] = {}
        self._popen: Dict[int, Any] = {}
        self._workers: Dict[str, Dict[str, Any]] = {}
        self._cleanups: List[tuple[str, Callable[[], Any]]] = []
        self._load_registry()
        self.last_recovery: Dict[str, Any] = {}

    # ── persistence ─────────────────────────────────────────────────────
    def _load_registry(self) -> None:
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = []
        if isinstance(raw, dict):
            raw = raw.get("processes", [])
        if not isinstance(raw, list):
            raw = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("pid") or 0)
            except (TypeError, ValueError):
                continue
            if pid > 0:
                item["pid"] = pid
                self._processes[pid] = dict(item)

    def _persist(self) -> None:
        with self._lock:
            _atomic_write_json(
                self.registry_path,
                {"version": 1, "updated_at": time.time(),
                 "processes": list(self._processes.values())},
            )

    # ── process registry ────────────────────────────────────────────────
    def register_process(
        self,
        pid: int,
        *,
        kind: str,
        executable: str = "",
        name: str = "",
        popen: Any = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pid = int(pid)
        resolved = str(executable or "")
        if not resolved and popen is not None:
            args = getattr(popen, "args", None)
            if isinstance(args, (list, tuple)) and args:
                resolved = str(args[0])
        if resolved and not os.path.isabs(resolved):
            found = shutil.which(resolved)
            resolved = found or resolved
        if not resolved:
            resolved = process_image(pid)
        record = {
            "pid": pid,
            "kind": str(kind or "process"),
            "name": str(name or (os.path.basename(resolved) if resolved else f"pid-{pid}")),
            "executable": resolved,
            "started_at": time.time(),
            "created_at": process_creation_time(pid),
            "owner_pid": os.getpid(),
            "metadata": dict(metadata or {}),
        }
        with self._lock:
            self._processes[pid] = record
            if popen is not None:
                self._popen[pid] = popen
            self._persist()
        return dict(record)

    def unregister_process(self, pid: int) -> bool:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        with self._lock:
            existed = self._processes.pop(pid, None) is not None
            self._popen.pop(pid, None)
            if existed:
                self._persist()
        return existed

    def tracked(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._processes.values()]

    def owns_process(self, record: Dict[str, Any]) -> bool:
        pid = int(record.get("pid") or 0)
        if pid <= 0:
            return False
        popen = self._popen.get(pid)
        if popen is not None:
            try:
                if popen.poll() is None:
                    # A live handle we created is direct proof of ownership.
                    return executable_matches(record) or not process_image(pid)
            except Exception:
                pass
        return executable_matches(record)

    def stop_process(
        self,
        record: Dict[str, Any],
        *,
        grace: float = 2.0,
        force: bool = True,
    ) -> Dict[str, Any]:
        """Stop one tracked process gracefully, then force if still owned."""
        pid = int(record.get("pid") or 0)
        result: Dict[str, Any] = {
            "ok": False, "pid": pid, "kind": record.get("kind", ""),
            "name": record.get("name", ""), "status": "unknown", "error": "",
        }
        if pid <= 0:
            result["status"] = "invalid"
            result["error"] = "No valid PID was recorded."
            return result
        if pid == os.getpid():
            result["status"] = "refused_self"
            result["error"] = "Refusing to terminate Talven's own process."
            return result
        if not process_alive(pid):
            self.unregister_process(pid)
            result.update(ok=True, status="already_exited")
            return result
        if not self.owns_process(record):
            # Never touch a PID that no longer matches our recorded executable.
            self.unregister_process(pid)
            result.update(status="not_owned",
                          error=f"PID {pid} no longer matches {record.get('name') or 'the recorded executable'}; left running.")
            return result
        _graceful_signal(pid)
        deadline = time.monotonic() + max(0.0, float(grace))
        while time.monotonic() < deadline:
            if not process_alive(pid):
                self.unregister_process(pid)
                result.update(ok=True, status="stopped")
                return result
            time.sleep(0.05)
        if not force:
            result.update(status="still_running",
                          error=f"PID {pid} did not exit within {grace:.1f}s.")
            return result
        # Re-verify right before forcing to avoid a PID-reuse race.
        if not self.owns_process(record):
            self.unregister_process(pid)
            result.update(status="not_owned",
                          error=f"PID {pid} changed identity before termination; left running.")
            return result
        popen = self._popen.get(pid)
        if popen is not None:
            try:
                popen.kill()
            except Exception:
                pass
        killed = _force_terminate_exact(pid, tree=(record.get("kind") == "browser"))
        wait_until = time.monotonic() + 2.0
        while not killed and process_alive(pid) and time.monotonic() < wait_until:
            time.sleep(0.05)
            killed = not process_alive(pid)
        if killed or not process_alive(pid):
            self.unregister_process(pid)
            result.update(ok=True, status="forced")
            return result
        result.update(status="failed",
                      error=f"Talven could not stop its owned PID {pid} ({record.get('name', '')}).")
        return result

    # ── worker registry ────────────────────────────────────────────────
    def register_worker(
        self,
        name: str,
        *,
        stop: Optional[Callable[[], Any]] = None,
        join: Optional[Callable[[float], Any]] = None,
        is_running: Optional[Callable[[], bool]] = None,
    ) -> None:
        with self._lock:
            self._workers[name] = {
                "stop": stop, "join": join, "is_running": is_running,
            }

    def unregister_worker(self, name: str) -> None:
        with self._lock:
            self._workers.pop(name, None)

    def shutdown_workers(self, timeout: float = 4.0) -> Dict[str, Any]:
        with self._lock:
            workers = dict(self._workers)
        report: Dict[str, Any] = {"stopped": [], "still_running": []}

        def _running(entry: Dict[str, Any]) -> bool:
            check = entry.get("is_running")
            if callable(check):
                try:
                    return bool(check())
                except Exception:
                    return False
            return False

        active = {name: entry for name, entry in workers.items() if _running(entry)}
        for name, entry in active.items():
            stop = entry.get("stop")
            if callable(stop):
                try:
                    stop()
                except Exception:
                    pass
        deadline = time.monotonic() + max(0.0, float(timeout))
        for name, entry in active.items():
            remaining = max(0.0, deadline - time.monotonic())
            join = entry.get("join")
            if callable(join):
                try:
                    join(remaining)
                except Exception:
                    pass
            if _running(entry):
                report["still_running"].append(name)
            else:
                report["stopped"].append(name)
        return report

    # ── cleanup callbacks (hotkeys, logs, UI hooks) ────────────────────
    def register_cleanup(self, name: str, callback: Callable[[], Any]) -> None:
        with self._lock:
            self._cleanups = [item for item in self._cleanups if item[0] != name]
            self._cleanups.append((name, callback))

    def run_cleanups(self) -> Dict[str, Any]:
        with self._lock:
            cleanups = list(self._cleanups)
            self._cleanups = []
        report: Dict[str, Any] = {"completed": [], "failed": []}
        for name, callback in cleanups:
            try:
                callback()
                report["completed"].append(name)
            except Exception as exc:
                report["failed"].append({"name": name, "error": str(exc)})
        return report

    # ── lock / stale recovery ──────────────────────────────────────────
    def acquire_lock(self) -> Dict[str, Any]:
        existing = self.read_lock()
        if existing and int(existing.get("pid") or 0) not in (0, os.getpid()) \
                and process_alive(int(existing.get("pid") or 0)):
            return {"ok": False, "owner": existing,
                    "error": f"Talven lock is already held by PID {existing.get('pid')}."}
        payload = {"pid": os.getpid(), "started_at": time.time(),
                   "executable": process_image(os.getpid()) or sys.executable}
        try:
            _atomic_write_json(self.lock_path, payload)
        except OSError as exc:
            return {"ok": False, "error": f"Could not write Talven lock: {exc}"}
        return {"ok": True, "lock": payload}

    def read_lock(self) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def release_lock(self) -> bool:
        try:
            existing = self.read_lock()
            if existing and int(existing.get("pid") or 0) not in (0, os.getpid()):
                return False
            self.lock_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def recover_stale(
        self,
        *,
        engine_catalog: Optional[Path | str] = None,
        grace: float = 1.0,
    ) -> Dict[str, Any]:
        """Clean up Talven-owned leftovers from a previous crashed session.

        Only processes whose live executable still matches the recorded path
        (and process creation time when available) are terminated.  Unrelated
        processes, even if a stale PID was reused, are left untouched.
        """
        report: Dict[str, Any] = {
            "recovered": [], "unowned": [], "dead_removed": [],
            "stale_locks": [], "engine_orphans": [], "engine_catalog": "",
        }
        for record in self.tracked():
            pid = int(record.get("pid") or 0)
            if not process_alive(pid):
                self.unregister_process(pid)
                report["dead_removed"].append({"pid": pid, "kind": record.get("kind")})
                continue
            if not executable_matches(record):
                self.unregister_process(pid)
                report["unowned"].append({
                    "pid": pid, "kind": record.get("kind"),
                    "name": record.get("name"),
                })
                continue
            outcome = self.stop_process(record, grace=grace)
            report["recovered"].append({
                "pid": pid, "kind": record.get("kind"), "name": record.get("name"),
                "ok": outcome.get("ok"), "status": outcome.get("status"),
            })
            self._cleanup_browser_profile(record)

        lock = self.read_lock()
        if lock is not None:
            lock_pid = int(lock.get("pid") or 0)
            lock_exec = str(lock.get("executable") or "")
            stale = lock_pid != os.getpid() and (
                not process_alive(lock_pid)
                or (lock_exec and not _normalize_path(process_image(lock_pid)) == _normalize_path(lock_exec))
            )
            if stale:
                try:
                    self.lock_path.unlink(missing_ok=True)
                    report["stale_locks"].append({"pid": lock_pid})
                except OSError:
                    pass

        engine_report = self._recover_engine_catalog(engine_catalog, grace=grace)
        report["engine_orphans"] = engine_report.get("stopped", [])
        report["engine_catalog"] = engine_report.get("catalog", "")
        self._persist()
        self.last_recovery = report
        return report

    def _cleanup_browser_profile(self, record: Dict[str, Any]) -> None:
        if record.get("kind") != "browser":
            return
        profile = str((record.get("metadata") or {}).get("profile_dir") or "")
        if not profile:
            return
        try:
            import shutil as _shutil
            if Path(profile).is_dir() and "talven_cdp_" in Path(profile).name:
                _shutil.rmtree(profile, ignore_errors=True)
        except Exception:
            pass

    def _recover_engine_catalog(
        self, engine_catalog: Optional[Path | str], *, grace: float
    ) -> Dict[str, Any]:
        report: Dict[str, Any] = {"catalog": "", "stopped": []}
        candidates: List[Path] = []
        if engine_catalog:
            candidates.append(Path(engine_catalog))
        else:
            override = os.environ.get("TALVEN_ENGINE_CATALOG", "").strip()
            if override:
                candidates.append(Path(override))
            candidates.append(self.data_dir / "talven_models.json")
        catalog = next((path for path in candidates if path.is_file()), None)
        if catalog is None:
            return report
        report["catalog"] = str(catalog)
        try:
            state = json.loads(catalog.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return report
        if not isinstance(state, dict) or state.get("product") != "Talven":
            return report
        models = state.get("models")
        if not isinstance(models, list):
            return report
        server_exe = PROJECT_ROOT / "runtime" / "llama" / "llama-server.exe"
        changed = False
        for model in models:
            if not isinstance(model, dict):
                continue
            try:
                pid = int(model.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            if pid <= 0:
                continue
            record = {
                "pid": pid, "kind": "model", "executable": str(server_exe),
                "name": server_exe.name, "created_at": None,
            }
            if process_alive(pid) and server_exe.is_file() and executable_matches(record):
                outcome = self.stop_process(record, grace=grace)
                report["stopped"].append({
                    "pid": pid, "role": model.get("id"), "ok": outcome.get("ok"),
                    "status": outcome.get("status"),
                })
            # The old PID record is not valid for this fresh session.
            if model.get("pid") is not None:
                model["pid"] = None
                model["state"] = "stopped"
                model["detail"] = "Cleared stale process record after Talven restarted."
                changed = True
        if changed:
            try:
                _atomic_write_json(catalog, state)
            except OSError:
                pass
        return report

    # ── full shutdown ──────────────────────────────────────────────────
    def shutdown(
        self,
        *,
        keep_kinds: Iterable[str] = (),
        worker_timeout: float = 4.0,
        process_grace: float = 2.0,
    ) -> Dict[str, Any]:
        """Stop workers, cleanups, and owned processes; release the lock."""
        keep = {str(item) for item in keep_kinds}
        started = time.monotonic()
        report: Dict[str, Any] = {
            "started_at": time.time(), "keep_kinds": sorted(keep),
            "cleanups": {}, "workers": {"stopped": [], "still_running": []},
            "processes": [], "kept": [], "lock_released": False,
        }
        report["cleanups"] = self.run_cleanups()
        report["workers"] = self.shutdown_workers(worker_timeout)
        for record in self.tracked():
            kind = str(record.get("kind") or "")
            pid = int(record.get("pid") or 0)
            if kind in keep:
                if process_alive(pid):
                    report["kept"].append({"pid": pid, "kind": kind,
                                           "name": record.get("name")})
                else:
                    self.unregister_process(pid)
                continue
            outcome = self.stop_process(record, grace=process_grace)
            report["processes"].append(outcome)
            if outcome.get("ok"):
                self._cleanup_browser_profile(record)
        report["lock_released"] = self.release_lock()
        report["elapsed_s"] = round(time.monotonic() - started, 3)
        report["ok"] = not report["workers"].get("still_running") and all(
            item.get("ok") for item in report["processes"]
        )
        try:
            _atomic_write_json(self.last_exit_path, report)
        except OSError:
            pass
        return report


_DEFAULT_LIFECYCLE: Optional[LifecycleManager] = None
_DEFAULT_LIFECYCLE_LOCK = threading.Lock()


def get_lifecycle(data_dir: Optional[Path | str] = None) -> LifecycleManager:
    """Return the process-wide lifecycle owner, creating it on first use."""
    global _DEFAULT_LIFECYCLE
    with _DEFAULT_LIFECYCLE_LOCK:
        if _DEFAULT_LIFECYCLE is None or (data_dir is not None
                                         and Path(data_dir) != _DEFAULT_LIFECYCLE.data_dir):
            _DEFAULT_LIFECYCLE = LifecycleManager(data_dir)
        return _DEFAULT_LIFECYCLE


def reset_lifecycle() -> None:
    """Test helper: forget the process-wide manager without touching processes."""
    global _DEFAULT_LIFECYCLE
    with _DEFAULT_LIFECYCLE_LOCK:
        _DEFAULT_LIFECYCLE = None


def register_owned_process(pid: int, *, kind: str, executable: str = "",
                           name: str = "", popen: Any = None,
                           metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return get_lifecycle().register_process(
        pid, kind=kind, executable=executable, name=name, popen=popen, metadata=metadata,
    )
