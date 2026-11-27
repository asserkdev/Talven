from typing import Any, Dict
import requests

from .provider import LLMProvider
from .local_llm import _normalize_base_url


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        model_name: str,
        base_url: str,
        api_key: str = "",
    ):
        self.model_name = model_name
        self.base_url = _normalize_base_url(base_url)
        self.api_key = api_key

    def generate(
        self,
        prompt: str,
        context: Dict[str, Any],
    ) -> str:
        headers = {}

        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json={
                "model": self.model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": prompt,
                    }
                ],
                "stream": False,
            },
            timeout=300,
        )

        response.raise_for_status()

        data = response.json()

        return data["choices"][0]["message"]["content"]

    def chat(self, messages, temperature: float = 0.3, max_tokens: int | None = None) -> str:
        """LLMProvider interface: non-streaming chat over /chat/completions."""
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json=payload,
            timeout=300,
        )
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices", [])
        if not choices:
            return ""
        return choices[0]["message"]["content"]

    def stream_chat(self, messages, temperature: float = 0.3,
                    max_tokens: int | None = None, on_token=None):
        """LLMProvider interface: streaming chat (SSE)."""
        headers = {"Accept": "text/event-stream"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        import json as _json
        response = requests.post(
            f"{self.base_url}/chat/completions",
            headers=headers,
            json=payload,
            stream=True,
            timeout=300,
        )
        response.raise_for_status()
        for line in response.iter_lines(decode_unicode=True):
            if not line or not line.strip().startswith("data:"):
                continue
            data_str = line.strip()[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = _json.loads(data_str)
                token = chunk["choices"][0]["delta"].get("content", "")
            except Exception:
                continue
            if token:
                if on_token:
                    try:
                        on_token(token)
                    except Exception:
                        pass
                yield token

    def is_available(self) -> bool:
        try:
            response = requests.get(f"{self.base_url}/models", timeout=5)
            return response.ok
        except requests.RequestException:
            return False

    def ping(self) -> bool:
        return self.is_available()
