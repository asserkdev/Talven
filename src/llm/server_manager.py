from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Optional

import requests


class LocalServerManager:
    """Starts and stops the ForgeAI llama.cpp server."""

    def __init__(
        self,
        server_exe: str = "runtime/llama/llama-server.exe",
        model_repo: str = "lmstudio-community/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M",
        host: str = "127.0.0.1",
        port: int = 8080,
        context_size: int = 2048,
        ctx_size: int = 0,  # alias accepted by build_server_manager
        threads: int = 8,
        model: str = "",    # alias accepted by build_server_manager
    ):
        self.project_root = Path(__file__).resolve().parents[2]

        self.server_exe = (
            self.project_root / server_exe
        ).resolve()

        # Support both model_repo and model kwargs.
        # Only use the model alias when model_repo was not explicitly set.
        _default_repo = "lmstudio-community/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M"
        if model and model_repo == _default_repo:
            self.model_repo = model
        else:
            self.model_repo = model_repo
        self.host = host
        self.port = port
        # ctx_size overrides context_size when explicitly provided.
        self.context_size = ctx_size if ctx_size > 0 else context_size
        self.threads = threads

        self.process: Optional[subprocess.Popen] = None
        self.started_by_forgeai = False

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def is_ready(self) -> bool:
        try:
            response = requests.get(
                f"{self.base_url}/health",
                timeout=2,
            )
            return response.ok
        except requests.RequestException:
            return False

    def warmup(self) -> bool:
        """Send a tiny non-thinking request after startup."""
        try:
            response = requests.post(
                f"{self.base_url}/v1/chat/completions",
                json={
                    "model": self.model_repo,
                    "messages": [
                        {
                            "role": "user",
                            "content": "Reply with exactly: READY",
                        }
                    ],
                    "temperature": 0,
                    "max_tokens": 4,
                    "stream": False,
                    "chat_template_kwargs": {
                        "enable_thinking": False
                    },
                },
                timeout=30,
            )
            return response.ok
        except requests.RequestException:
            return False

    def start(self, wait: bool = True, timeout: int = 90, warmup: bool = False) -> bool:
        if self.is_ready():
            return True

        if not self.server_exe.exists():
            raise FileNotFoundError(
                f"llama-server.exe not found: {self.server_exe}"
            )

        command = [
            str(self.server_exe),
            "--hf-repo",
            self.model_repo,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--ctx-size",
            str(self.context_size),
            "--threads",
            str(self.threads),
            "--log-verbosity",
            "2",
        ]

        creationflags = 0

        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            creationflags = subprocess.CREATE_NO_WINDOW

        self.process = subprocess.Popen(
            command,
            cwd=str(self.server_exe.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        self.started_by_forgeai = True

        if not wait:
            return True

        deadline = time.time() + timeout

        while time.time() < deadline:
            if self.process.poll() is not None:
                return False

            if self.is_ready():
                if warmup:
                    return self.warmup()
                return True

            time.sleep(1)

        return False

    def stop(self) -> None:
        if not self.started_by_forgeai:
            return

        if self.process is None:
            return

        if self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()

        self.process = None
        self.started_by_forgeai = False
