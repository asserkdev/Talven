"""
ForgeAI Cloud LLM Provider

Fallback provider that uses OpenAI or Anthropic when the local
llama-server is unavailable.

Supports:
  - OpenAI (gpt-4o-mini default, any OpenAI-compatible model)
  - Anthropic (claude-3-haiku default)

Usage:
    provider = CloudLLMProvider(provider="openai", api_key="sk-...")
    if provider.is_available():
        response = provider.chat(messages)
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterator, List, Optional

import requests

from .provider import LLMProvider


class CloudLLMProvider(LLMProvider):
    """OpenAI or Anthropic cloud fallback provider."""

    DEFAULTS = {
        "openai":    {"model": "gpt-4o-mini",            "url": "https://api.openai.com/v1/chat/completions"},
        "anthropic": {"model": "claude-3-haiku-20240307", "url": "https://api.anthropic.com/v1/messages"},
    }

    def __init__(
        self,
        provider: str = "openai",
        api_key: str = "",
        model: str = "",
        timeout: int = 120,
    ):
        provider = provider.lower().strip()
        if provider not in self.DEFAULTS:
            raise ValueError(f"Unsupported provider: {provider!r}. Use 'openai' or 'anthropic'.")

        self.provider_name = provider
        self.api_key = api_key
        self.model = model or self.DEFAULTS[provider]["model"]
        self.url = self.DEFAULTS[provider]["url"]
        self.timeout = timeout

    # ── OpenAI ───────────────────────────────────────────────────────────────

    def _openai_chat(
        self,
        messages: List[Dict],
        temperature: float,
        max_tokens: int,
        stream: bool = False,
    ) -> requests.Response:
        return requests.post(
            self.url,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": stream,
            },
            timeout=self.timeout,
            stream=stream,
        )

    def _anthropic_chat(
        self,
        messages: List[Dict],
        temperature: float,
        max_tokens: int,
        stream: bool = False,
    ) -> requests.Response:
        # Anthropic separates system messages; tolerate malformed entries.
        system = ""
        filtered = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            if m.get("role") == "system":
                system += str(m.get("content", "")) + "\n"
            else:
                filtered.append(m)

        body: Dict[str, Any] = {
            "model": self.model,
            "messages": filtered,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if system:
            body["system"] = system.strip()
        if stream:
            body["stream"] = True

        return requests.post(
            self.url,
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=self.timeout,
            stream=stream,
        )

    # ── Public interface ──────────────────────────────────────────────────────

    def chat(
        self,
        messages: List[Dict],
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> str:
        try:
            if self.provider_name == "openai":
                resp = self._openai_chat(messages, temperature, max_tokens)
                resp.raise_for_status()
                data = resp.json()
                return data["choices"][0]["message"]["content"].strip()

            else:  # anthropic
                resp = self._anthropic_chat(messages, temperature, max_tokens)
                resp.raise_for_status()
                data = resp.json()
                return data["content"][0]["text"].strip()

        except requests.HTTPError as e:
            raise RuntimeError(f"{self.provider_name} API error: {e}") from e
        except requests.RequestException as e:
            # Connection errors, timeouts, DNS failures: report cleanly
            # instead of leaking transport tracebacks to the agent loop.
            raise RuntimeError(f"{self.provider_name} unreachable: {e}") from e

    def stream_chat(
        self,
        messages: List[Dict],
        temperature: float = 0.3,
        max_tokens: int = 2048,
        on_token: Optional[Any] = None,
    ) -> Iterator[str]:
        if self.provider_name == "openai":
            yield from self._stream_openai(messages, temperature, max_tokens, on_token)
        else:
            yield from self._stream_anthropic(messages, temperature, max_tokens, on_token)

    def _stream_openai(self, messages, temperature, max_tokens, on_token) -> Iterator[str]:
        resp = self._openai_chat(messages, temperature, max_tokens, stream=True)
        resp.raise_for_status()
        for line in resp.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                event = json.loads(data_str)
                content = event["choices"][0]["delta"].get("content", "")
                if content:
                    if on_token:
                        on_token(content)
                    yield content
            except (json.JSONDecodeError, KeyError):
                continue

    def _stream_anthropic(self, messages, temperature, max_tokens, on_token) -> Iterator[str]:
        resp = self._anthropic_chat(messages, temperature, max_tokens, stream=True)
        resp.raise_for_status()
        for line in resp.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            try:
                event = json.loads(data_str)
                if event.get("type") == "content_block_delta":
                    content = event.get("delta", {}).get("text", "")
                    if content:
                        if on_token:
                            on_token(content)
                        yield content
            except (json.JSONDecodeError, KeyError):
                continue

    def generate(self, prompt: str, context: Any = None) -> str:
        messages = []
        if context:
            if isinstance(context, str):
                messages.append({"role": "system", "content": context})
            elif isinstance(context, dict) and context.get("files"):
                import json as _json
                messages.append({"role": "system", "content": _json.dumps(context)[:3000]})
        messages.append({"role": "user", "content": prompt})
        return self.chat(messages)

    def is_available(self) -> bool:
        if not self.api_key:
            return False
        try:
            # Cheap availability check
            test = self.chat(
                [{"role": "user", "content": "Reply with: OK"}],
                temperature=0,
                max_tokens=5,
            )
            return bool(test)
        except Exception:
            return False

    def is_simple_request(self, request: str) -> bool:
        simple = {"hi", "hello", "hey", "yo", "thanks", "thank you", "ok", "okay", "ping"}
        return request.strip().lower() in simple

    def ping(self) -> bool:
        return self.is_available()
