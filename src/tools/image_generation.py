"""Image generation through an explicitly configured local or cloud provider."""
from __future__ import annotations

import base64
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import requests


class ImageGenerationTool:
    """Create an image asset and save it inside the active project.

    The tool intentionally never chooses a provider or sends a prompt to the
    network on its own. A user-configured endpoint or API key is required.
    """

    PRESETS = {
        "icon": "1024x1024",
        "hero": "1536x1024",
        "social": "1024x1024",
        "sprite": "1024x1024",
        "texture": "1024x1024",
    }

    def validate(self, inputs: Dict[str, Any]) -> bool:
        return bool(str(inputs.get("prompt", "")).strip())

    def execute(self, project_id, inputs, project_path=None):
        if not self.validate(inputs):
            return {"success": False, "error": "An image prompt is required."}

        settings = self._settings(inputs)
        provider = str(settings.get("provider", "None")).strip().lower()
        preset = str(inputs.get("preset", "icon")).lower()
        prompt = str(inputs["prompt"]).strip()
        size = self.PRESETS.get(preset, self.PRESETS["icon"])

        if provider in {"", "none", "local"}:
            return {
                "success": False,
                "error": "No image backend is configured. Add a local diffusion/FLUX endpoint or an OpenAI Images key in Settings.",
                "prompt": prompt,
                "preset": preset,
                "size": size,
            }
        if provider in {"local diffusion / flux", "local diffusion", "flux"}:
            return self._local_diffusion(prompt, size, preset, settings, project_path)
        if provider in {"openai images", "openai"}:
            return self._openai_images(prompt, size, preset, settings, project_path)
        return {"success": False, "error": f"Unknown image provider: {provider}. Choose a provider in Settings."}

    def _local_diffusion(self, prompt, size, preset, settings, project_path):
        endpoint = str(settings.get("endpoint", "")).strip().rstrip("/")
        if not endpoint:
            return {"success": False, "error": "No image backend endpoint is configured. For a local diffusion backend such as Automatic1111, enter its server URL in Settings, for example http://127.0.0.1:7860."}
        width, height = (int(part) for part in size.split("x"))
        try:
            response = requests.post(
                f"{endpoint}/sdapi/v1/txt2img",
                json={"prompt": prompt, "width": width, "height": height, "steps": 28, "cfg_scale": 7},
                timeout=180,
            )
            response.raise_for_status()
            payload = response.json()
            image = (payload.get("images") or [None])[0]
            if not image:
                raise ValueError("The local server returned no image data.")
            return self._save_image(image, preset, project_path, provider="Local diffusion / FLUX")
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            return {"success": False, "error": f"Local image generation failed: {exc}"}

    def _openai_images(self, prompt, size, preset, settings, project_path):
        api_key = str(settings.get("api_key", "")).strip()
        endpoint = str(settings.get("endpoint", "")).strip().rstrip("/") or "https://api.openai.com/v1"
        if not api_key:
            return {"success": False, "error": "An OpenAI Images API key is required in Settings before Talven can generate an image."}
        try:
            response = requests.post(
                f"{endpoint}/images/generations",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": "gpt-image-1", "prompt": prompt, "size": size, "output_format": "png"},
                timeout=180,
            )
            response.raise_for_status()
            data = response.json().get("data") or []
            image = data[0].get("b64_json") if data else None
            if not image:
                raise ValueError("The cloud provider returned no image data.")
            return self._save_image(image, preset, project_path, provider="OpenAI Images")
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            return {"success": False, "error": f"Cloud image generation failed: {exc}"}

    def _save_image(self, encoded, preset, project_path, provider):
        try:
            raw = base64.b64decode(str(encoded).split(",")[-1], validate=True)
        except (ValueError, TypeError) as exc:
            return {"success": False, "error": f"The image response was not valid PNG data: {exc}"}
        root = Path(project_path or Path.cwd()).resolve()
        destination = (root / "assets" / "generated").resolve()
        try:
            destination.relative_to(root)
            destination.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safe_preset = re.sub(r"[^a-z0-9_-]", "-", preset.lower()) or "image"
            output = destination / f"talven-{safe_preset}-{stamp}.png"
            output.write_bytes(raw)
        except OSError as exc:
            return {"success": False, "error": f"Talven generated the image but could not save it: {exc}"}
        return {"success": True, "message": f"Generated with {provider}.", "path": str(output), "provider": provider}

    @staticmethod
    def _settings(inputs):
        """Allow the planner and the workspace UI to share persisted settings."""
        configured = {
            "provider": inputs.get("provider"),
            "endpoint": inputs.get("endpoint"),
            "api_key": inputs.get("api_key"),
        }
        if any(value for value in configured.values()):
            return configured
        settings_path = Path(__file__).resolve().parents[2] / "data" / "talven_settings.json"
        try:
            stored = json.loads(settings_path.read_text(encoding="utf-8"))
            return {"provider": stored.get("image_provider"), "endpoint": stored.get("image_endpoint"), "api_key": stored.get("image_api_key")}
        except (OSError, json.JSONDecodeError):
            return configured
