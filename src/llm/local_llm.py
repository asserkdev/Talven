from typing import Any, Dict, Optional, Iterator
import json
import requests
from requests.adapters import HTTPAdapter

from .provider import LLMProvider


def _build_session() -> requests.Session:
    """Pooled HTTP session for the local server.

    Connection reuse matters because the agent makes several
    sequential calls per task; a fresh requests.post() re-does
    the TCP+HTTP handshake every time.

    NOTE: no urllib3 Retry adapter here. Retrying inside
    urllib3 buffers and re-processes SSE chunks, which made
    streaming ~2x slower on the local server. Transient
    failures are retried at the agent level instead
    (Agent._llm_chat / Agent._llm_stream).
    """
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def _normalize_base_url(url: str) -> str:
    """
    Normalize an OpenAI-compatible server base URL.

    Accepts anything like:
        http://127.0.0.1:8080
        http://127.0.0.1:8080/
        http://127.0.0.1:8080/v1
        http://127.0.0.1:8080/v1/

    Always returns:
        http://127.0.0.1:8080/v1
    """
    url = str(url or "").strip().rstrip("/")

    if not url:
        url = "http://127.0.0.1:8080"

    if url.endswith("/v1"):
        return url

    return url + "/v1"


class LocalLLMProvider(LLMProvider):
    """Client for the local llama.cpp OpenAI-compatible server."""

    def __init__(
        self,
        model_name: str = "lmstudio-community/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M",
        base_url: str = "http://127.0.0.1:8080",
        api_base: str = "",   # alias used by build_provider
        url: str = "",        # alias used by build_provider
        timeout: int = 180,
        max_tokens: int = 768,
        temperature: float = 0.2,
        model: str = "",      # alias used by build_provider
        model_id: str = "",   # alias used by build_provider
    ):
        # Accept whichever URL alias was provided.
        raw_url = base_url or api_base or url or "http://127.0.0.1:8080"

        # self.base_url always ends with /v1 — no further path prefixes needed.
        self.base_url = _normalize_base_url(raw_url)

        # Accept whichever model alias was provided.
        self.model_name = model_name or model or model_id
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.default_temperature = temperature

        # Reused across every call — keeps connections alive.
        self._session = _build_session()

        self._discover_server()

    def _discover_server(self) -> None:
        """Use the model actually loaded by llama.cpp when available."""
        try:
            # self.base_url already ends with /v1 — append /models directly.
            response = self._session.get(
                f"{self.base_url}/models",
                timeout=5,
            )
            response.raise_for_status()

            data = response.json()
            models = data.get("data", [])

            if models:
                discovered = models[0].get("id")
                if discovered:
                    self.model_name = discovered

        except requests.RequestException:
            # Server may be started after provider construction.
            pass

    def _url(self, path: str) -> str:
        """
        Build a full URL from a path relative to the API v1 root.

        self.base_url already ends with /v1, so paths must NOT include /v1.
        """
        return f"{self.base_url}/{path.lstrip('/')}"

    @staticmethod
    def _raise_for_status(response) -> None:
        """Keep llama.cpp's diagnostic body when it rejects a request."""
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            detail = (response.text or "").strip()[:1_500]
            if detail:
                raise RuntimeError(f"Local AI server HTTP {response.status_code}: {detail}") from exc
            raise

    def _chat_payload(
        self,
        messages,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        stream: bool = False,
    ) -> Dict[str, Any]:
        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens or self.max_tokens,
            "stream": stream,
        }

        # Qwen3-Instruct does not need the Thinking-model reasoning
        # pathway. Keeping this explicit also makes the provider safe
        # if a Qwen3 Thinking model is selected later.
        if "qwen3" in self.model_name.lower():
            payload["chat_template_kwargs"] = {
                "enable_thinking": False
            }

        return payload

    def _post_chat(
        self,
        messages,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        payload = self._chat_payload(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
        )

        # self.base_url already contains /v1, so the path is relative.
        response = self._session.post(
            self._url("chat/completions"),
            json=payload,
            timeout=self.timeout,
        )
        self._raise_for_status(response)
        return response.json()

    def chat(
        self,
        messages,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
    ) -> str:
        data = self._post_chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        choices = data.get("choices", [])
        if not choices:
            return ""

        message = choices[0].get("message", {})

        content = message.get("content") or ""

        if content:
            return content.strip()

        return (message.get("reasoning_content") or "").strip()

    def stream_chat(
        self,
        messages,
        temperature: float = 0.2,
        max_tokens: Optional[int] = None,
        on_token=None,
    ) -> Iterator[str]:
        payload = self._chat_payload(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )

        # self.base_url already contains /v1, so the path is relative.
        response = self._session.post(
            self._url("chat/completions"),
            json=payload,
            stream=True,
            timeout=self.timeout,
        )
        self._raise_for_status(response)

        for raw_line in response.iter_lines(decode_unicode=True):
            if not raw_line:
                continue

            line = raw_line.strip()

            if not line.startswith("data:"):
                continue

            data_text = line[5:].strip()

            if data_text == "[DONE]":
                break

            try:
                event = json.loads(data_text)
            except json.JSONDecodeError:
                continue

            choices = event.get("choices", [])
            if not choices:
                continue

            delta = choices[0].get("delta", {})

            content = delta.get("content")
            if content:
                if on_token:
                    on_token(content)
                yield content

    def generate(
        self,
        prompt: str,
        context: Optional[Any] = None,
    ) -> str:
        messages = []

        if context:
            messages.append({
                "role": "system",
                "content": self._format_context(context),
            })

        messages.append({
            "role": "user",
            "content": prompt,
        })

        return self.chat(messages, temperature=self.default_temperature)

    def generate_stream(
        self,
        prompt: str,
        context: Optional[Any] = None,
        on_token=None,
    ) -> Iterator[str]:
        messages = []

        if context:
            messages.append({
                "role": "system",
                "content": self._format_context(context),
            })

        messages.append({
            "role": "user",
            "content": prompt,
        })

        for token in self.stream_chat(messages, on_token=on_token):
            yield token

    def _format_context(self, context: Any) -> str:
        if isinstance(context, str):
            return context

        try:
            return json.dumps(
                context,
                indent=2,
                ensure_ascii=False,
            )
        except (TypeError, ValueError):
            return str(context)

    def is_available(self) -> bool:
        try:
            response = self._session.get(
                f"{self.base_url}/health",
                timeout=5,
            )
            return response.ok
        except requests.RequestException:
            return False

    def is_simple_request(self, request: str) -> bool:
        """Heuristic: short conversational messages don't need full context."""
        simple = {
            "hi", "hello", "hey", "yo", "thanks",
            "thank you", "ok", "okay", "ping",
        }
        return request.strip().lower() in simple

    def ping(self) -> bool:
        return self.is_available()
