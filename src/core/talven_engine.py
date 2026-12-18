"""Quiet local client for the Talven Rust runtime.

The engine protocol is JSON Lines over standard input/output.  No TCP listener
is opened and every subprocess is created without a console window, which keeps
it appropriate for the desktop application.

Discovery order is explicit so a packaged install, a release build, and a
developer's debug build all work without editing source:

1. ``TALVEN_ENGINE_BINARY`` environment override;
2. ``talven-engine/target/release/talven-engine.exe``;
3. ``talven-engine/target/debug/talven-engine.exe``;
4. ``runtime/talven-engine.exe`` (packaged desktop layout).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


ROOT = Path(__file__).resolve().parents[2]


def discover_engine_binary() -> Optional[Path]:
    override = os.environ.get("TALVEN_ENGINE_BINARY", "").strip()
    candidates: List[Path] = []
    if override:
        candidates.append(Path(override))
    candidates.extend([
        ROOT / "talven-engine" / "target" / "release" / "talven-engine.exe",
        ROOT / "talven-engine" / "target" / "debug" / "talven-engine.exe",
        ROOT / "runtime" / "talven-engine.exe",
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


ENGINE_BINARY = discover_engine_binary()


class TalvenEngineClient:
    def __init__(self, executable: Path | str | None = None) -> None:
        self.executable = Path(executable) if executable else discover_engine_binary()
        self.last_error = ""

    @property
    def available(self) -> bool:
        return bool(self.executable and Path(self.executable).is_file())

    def _failure(self, message: str) -> Dict[str, Any]:
        self.last_error = str(message)
        return {"ok": False, "event": "engine_unavailable", "error": str(message)}

    def request(self, payload: Dict[str, Any], timeout: int = 4) -> Dict[str, Any]:
        """Send one local request and bound *every* read by ``timeout``.

        A long-lived llama child must not be able to hold the response pipe
        open.  The read runs in a helper thread; on timeout the process is
        terminated and a structured failure is returned.
        """
        if not self.available:
            return self._failure(
                "Talven engine is not built yet. Build talven-engine or set TALVEN_ENGINE_BINARY.")
        started = time.perf_counter()
        wire_payload = dict(payload)
        correlation_id = ""
        try:
            from src.core import diagnostics as _diagnostics
            correlation_id = str(payload.get("correlation_id") or
                                 _diagnostics.current_correlation_id() or "")
            if correlation_id:
                wire_payload.setdefault("correlation_id", correlation_id)
            wire_params = wire_payload.get("params")
            if isinstance(wire_params, dict) and correlation_id and "correlation_id" not in wire_params:
                merged = dict(wire_params)
                merged["correlation_id"] = correlation_id
                wire_payload["params"] = merged
        except Exception:
            correlation_id = ""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = None
        try:
            process = subprocess.Popen(
                [str(self.executable), "--serve"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                creationflags=flags, cwd=str(ROOT),
            )
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps(wire_payload) + "\n")
            process.stdin.close()

            box: Dict[str, Any] = {}

            def _read() -> None:
                try:
                    box["line"] = process.stdout.readline()
                except Exception as exc:  # pragma: no cover - platform race
                    box["error"] = str(exc)

            reader = threading.Thread(target=_read, daemon=True)
            reader.start()
            reader.join(timeout=max(1, int(timeout)))
            if reader.is_alive():
                self._terminate(process)
                return self._failure(
                    f"The Talven engine did not respond within {timeout}s.")

            if box.get("error"):
                return self._failure(box["error"])
            line = str(box.get("line") or "").strip()
            if not line:
                return self._failure("The Talven engine returned no response.")
            result = json.loads(line)
            if not isinstance(result, dict):
                return self._failure("The Talven engine returned an invalid response.")
            try:
                from src.core import diagnostics as _diagnostics
                ok = bool(result.get("ok"))
                _diagnostics.log_event(
                    "engine", "engine_request",
                    f"{payload.get('action', '?')} -> {result.get('event', '?')}",
                    severity="INFO" if ok else "ERROR",
                    correlation_id=correlation_id or None,
                    duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
                    action=str(payload.get("action", "")),
                    ok=ok,
                    error=(None if ok else result.get("error")),
                )
            except Exception:
                pass
            return result
        except Exception as exc:
            return self._failure(str(exc))
        finally:
            if process is not None:
                self._terminate(process)

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        except Exception:
            pass
        for stream in (getattr(process, "stdout", None), getattr(process, "stdin", None)):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except Exception:
                pass

    def _call(self, action: str, params: Dict[str, Any] | None = None, timeout: int = 4) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "id": "desktop",
            "action": action,
            "protocol_version": 2,
            "timeout_ms": int(timeout) * 1000,
        }
        if params is not None:
            payload["params"] = params
        return self.request(payload, timeout)

    def status(self, timeout: int = 4) -> Dict[str, Any]:
        """Read the engine's structured state, returning a safe failure shape."""
        return self.request({"id": "desktop", "action": "status", "protocol_version": 2}, timeout)

    def ping(self, timeout: int = 4) -> Dict[str, Any]:
        return self._call("ping", {}, timeout)

    def capabilities(self, timeout: int = 4) -> Dict[str, Any]:
        return self._call("capabilities", {}, timeout)

    def replace_models(self, models: list[Dict[str, Any]], timeout: int = 4) -> Dict[str, Any]:
        """Persist a complete model catalog through the local Rust engine."""
        return self.request(
            {"id": "desktop", "action": "replace_models", "models": models, "protocol_version": 2},
            timeout,
        )

    def start_model(self, model_id: str, timeout: int = 4) -> Dict[str, Any]:
        return self.request(
            {"id": "desktop", "action": "start_model", "model_id": model_id, "protocol_version": 2},
            timeout,
        )

    def stop_model(self, model_id: str, timeout: int = 4) -> Dict[str, Any]:
        return self.request(
            {"id": "desktop", "action": "stop_model", "model_id": model_id, "protocol_version": 2},
            timeout,
        )

    def refresh_model_health(self, timeout: int = 4) -> Dict[str, Any]:
        return self.request(
            {"id": "desktop", "action": "refresh_model_health", "protocol_version": 2}, timeout
        )

    def stop_all(self, timeout: int = 8) -> Dict[str, Any]:
        """Stop every local model process Talven owns (used on full exit)."""
        return self.request(
            {"id": "desktop", "action": "stop_all", "protocol_version": 2}, timeout
        )

    # -- Typed runtime services (protocol version 2) ---------------------

    def hash_file(self, path: Path | str, timeout_ms: int = 30000) -> Dict[str, Any]:
        return self._call("hash_file", {"path": str(path), "timeout_ms": timeout_ms}, timeout=max(4, timeout_ms // 1000 + 2))

    def verify_and_place(self, source: Path | str, target: Path | str, *,
                         expected_size: int | None = None,
                         expected_sha256: str | None = None,
                         place: bool = True, move_source: bool = True,
                         remove_on_mismatch: bool = False,
                         timeout_ms: int | None = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "source": str(source), "target": str(target),
            "place": bool(place), "move_source": bool(move_source),
            "remove_on_mismatch": bool(remove_on_mismatch),
        }
        if expected_size is not None:
            params["expected_size"] = int(expected_size)
        if expected_sha256 is not None:
            params["expected_sha256"] = str(expected_sha256)
        if timeout_ms is not None:
            params["timeout_ms"] = int(timeout_ms)
        return self._call("verify_and_place", params, timeout=max(8, (timeout_ms or 0) // 1000 + 8))

    def atomic_write(self, path: Path | str, data: str | bytes) -> Dict[str, Any]:
        text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
        return self._call("atomic_write", {"path": str(path), "data": text})

    def estimate_fit(self, files: list[Dict[str, Any]], hardware: Dict[str, Any],
                     context_size: int | None = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"files": files, "hardware": hardware}
        if context_size is not None:
            params["context_size"] = int(context_size)
        return self._call("estimate_fit", params)

    def select_model_file(self, files: list[Dict[str, Any]], hardware: Dict[str, Any],
                          context_size: int | None = None, preferred_quant: str = "",
                          allow_low_memory: bool = False) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "files": files, "hardware": hardware,
            "preferred_quant": preferred_quant, "allow_low_memory": bool(allow_low_memory),
        }
        if context_size is not None:
            params["context_size"] = int(context_size)
        return self._call("select_model_file", params)

    def normalize_model(self, payload: Dict[str, Any], *, with_files: bool = False,
                        with_fit: bool = False, hardware: Dict[str, Any] | None = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"payload": payload, "with_files": bool(with_files), "with_fit": bool(with_fit)}
        if hardware is not None:
            params["hardware"] = hardware
        return self._call("normalize_model", params)

    def workspace_index(self, root: Path | str, **options: Any) -> Dict[str, Any]:
        params = {"root": str(root), **options}
        return self._call("workspace_index", params)

    def workspace_search(self, root: Path | str, query: str, **options: Any) -> Dict[str, Any]:
        params = {"root": str(root), "query": str(query), **options}
        return self._call("workspace_search", params)

    def journal_append(self, path: Path | str, events: list[Dict[str, Any]] | Dict[str, Any]) -> Dict[str, Any]:
        items = events if isinstance(events, list) else [events]
        return self._call("journal_append", {"path": str(path), "events": items})

    def journal_read(self, path: Path | str, *, offset: int = 0, limit: int = 200,
                     missing_ok: bool = True) -> Dict[str, Any]:
        return self._call("journal_read", {
            "path": str(path), "offset": int(offset), "limit": int(limit), "missing_ok": bool(missing_ok),
        })

    def journal_recover(self, path: Path | str) -> Dict[str, Any]:
        return self._call("journal_recover", {"path": str(path)})

    def checkpoint_save(self, directory: Path | str, name: str, payload: Any) -> Dict[str, Any]:
        return self._call("checkpoint_save", {"dir": str(directory), "name": str(name), "payload": payload})

    def checkpoint_load(self, directory: Path | str, name: str) -> Dict[str, Any]:
        return self._call("checkpoint_load", {"dir": str(directory), "name": str(name)})

    def recovery_report(self, directory: Path | str, journal: Path | str | None = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {"dir": str(directory)}
        if journal is not None:
            params["journal"] = str(journal)
        return self._call("recovery_report", params)
