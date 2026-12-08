"""Quiet local client for the Talven Rust runtime.

The initial engine protocol uses JSON Lines over standard input/output.  No
TCP listener is opened and every subprocess is created without a console
window, which keeps it appropriate for the desktop application.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Dict


ROOT = Path(__file__).resolve().parents[2]
ENGINE_BINARY = ROOT / "talven-engine" / "target" / "debug" / "talven-engine.exe"


class TalvenEngineClient:
    def __init__(self, executable: Path | str = ENGINE_BINARY) -> None:
        self.executable = Path(executable)

    def request(self, payload: Dict[str, Any], timeout: int = 4) -> Dict[str, Any]:
        """Send one local request without opening a visible console window."""
        if not self.executable.is_file():
            return {"ok": False, "event": "engine_unavailable", "error": "Talven engine is not built yet."}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            completed = subprocess.run(
                [str(self.executable), "--serve"], input=json.dumps(payload) + "\n",
                capture_output=True, text=True, timeout=timeout, check=False,
                creationflags=flags, cwd=str(ROOT),
            )
            line = next((item for item in completed.stdout.splitlines() if item.strip()), "")
            result = json.loads(line) if line else {}
            if not isinstance(result, dict):
                raise ValueError("Talven engine returned an invalid response")
            return result
        except Exception as exc:
            return {"ok": False, "event": "engine_unavailable", "error": str(exc)}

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
