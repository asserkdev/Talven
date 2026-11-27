"""Optional local image understanding through an OpenAI-compatible server.

This is deliberately a companion, not a replacement for ForgeAI's primary
coding model.  It turns user-selected image attachments into bounded text
evidence which the main agent can then reason about alongside the request.
"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Iterable, List

import requests


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class LocalVisionProvider:
    """Small, dependency-free client for a local llama.cpp vision endpoint."""

    def __init__(self, endpoint: str = "http://127.0.0.1:18420", timeout: int = 50):
        base = str(endpoint or "").strip().rstrip("/")
        self.base_url = (base or "http://127.0.0.1:18420") + ("" if base.endswith("/v1") else "/v1")
        self.timeout = max(5, int(timeout))
        self._session = requests.Session()

    def _model_id(self) -> str:
        response = self._session.get(f"{self.base_url}/models", timeout=5)
        response.raise_for_status()
        data = response.json()
        models = data.get("data", []) if isinstance(data, dict) else []
        if not models or not models[0].get("id"):
            raise RuntimeError("The local vision server did not report a loaded model.")
        return str(models[0]["id"])

    @staticmethod
    def _image_url(path: Path) -> str:
        raw = path.read_bytes()
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError(f"{path.name} is larger than 15 MB")
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

    def describe(self, paths: Iterable[str], prompt: str = "Describe this image accurately for a software assistant.") -> List[str]:
        """Return concise local descriptions for up to two selected images.

        Failures are isolated per attachment.  An unavailable companion must
        never prevent the primary text model from responding.
        """
        descriptions: List[str] = []
        try:
            model = self._model_id()
        except Exception:
            return descriptions
        for raw_path in paths:
            path = Path(raw_path)
            if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file():
                continue
            try:
                payload = {
                    "model": model,
                    "messages": [{"role": "user", "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": self._image_url(path)}},
                    ]}],
                    "temperature": 0,
                    "max_tokens": 120,
                    "stream": False,
                }
                response = self._session.post(
                    f"{self.base_url}/chat/completions", json=payload, timeout=self.timeout,
                )
                response.raise_for_status()
                data = response.json()
                choices = data.get("choices", []) if isinstance(data, dict) else []
                text = str((choices[0].get("message", {}) if choices else {}).get("content", "")).strip()
                if text:
                    descriptions.append(f"- Vision analysis of {path.name}: {text[:1_500]}")
            except Exception:
                continue
            if len(descriptions) >= 2:
                break
        return descriptions
