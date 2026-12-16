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
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        process = None
        try:
            process = subprocess.Popen(
                [str(self.executable), "--serve"], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                creationflags=flags, cwd=str(ROOT),
            )
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(json.dumps(payload) + "\n")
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

    def status(self, timeout: int = 4) -> Dict[str, Any]:
        """Read the engine's structured state, returning a safe failure shape."""
        return self.request({"id": "desktop", "action": "status"}, timeout)

    def replace_models(self, models: list[Dict[str, Any]], timeout: int = 4) -> Dict[str, Any]:
        """Persist a complete model catalog through the local Rust engine."""
        return self.request(
            {"id": "desktop", "action": "replace_models", "models": models}, timeout,
        )

    def start_model(self, model_id: str, timeout: int = 4) -> Dict[str, Any]:
        return self.request({"id": "desktop", "action": "start_model", "model_id": model_id}, timeout)

    def stop_model(self, model_id: str, timeout: int = 4) -> Dict[str, Any]:
        return self.request({"id": "desktop", "action": "stop_model", "model_id": model_id}, timeout)

    def refresh_model_health(self, timeout: int = 4) -> Dict[str, Any]:
        return self.request({"id": "desktop", "action": "refresh_model_health"}, timeout)

    def stop_all(self, timeout: int = 8) -> Dict[str, Any]:
        """Stop every local model process Talven owns (used on full exit)."""
        return self.request({"id": "desktop", "action": "stop_all"}, timeout)
