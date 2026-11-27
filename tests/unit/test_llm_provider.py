"""
Unit tests for ForgeAI LLM provider and URL normalization.
"""
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def test_normalize_base_url_bare_host():
    from src.llm.local_llm import _normalize_base_url

    assert _normalize_base_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080/v1"


def test_normalize_base_url_trailing_slash():
    from src.llm.local_llm import _normalize_base_url

    assert _normalize_base_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080/v1"


def test_normalize_base_url_already_has_v1():
    from src.llm.local_llm import _normalize_base_url

    assert _normalize_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"


def test_normalize_base_url_v1_trailing_slash():
    from src.llm.local_llm import _normalize_base_url

    assert _normalize_base_url("http://127.0.0.1:8080/v1/") == "http://127.0.0.1:8080/v1"


def test_normalize_base_url_empty():
    from src.llm.local_llm import _normalize_base_url

    result = _normalize_base_url("")
    assert "/v1" in result
    assert "/v1/v1" not in result


def test_provider_base_url_never_has_double_v1():
    from src.llm.local_llm import LocalLLMProvider

    # Various bad inputs that previously caused /v1/v1 bugs.
    cases = [
        "http://127.0.0.1:8080",
        "http://127.0.0.1:8080/",
        "http://127.0.0.1:8080/v1",
        "http://127.0.0.1:8080/v1/",
    ]

    for url in cases:
        provider = LocalLLMProvider.__new__(LocalLLMProvider)
        from src.llm.local_llm import _normalize_base_url
        provider.base_url = _normalize_base_url(url)
        assert "/v1/v1" not in provider.base_url, (
            f"Double /v1 in URL from input: {url!r} → {provider.base_url!r}"
        )


def test_local_llm_provider_construction_no_network():
    """Provider can be constructed without a running server."""
    from src.llm.local_llm import LocalLLMProvider

    # _discover_server will silently fail if no server is running.
    provider = LocalLLMProvider(
        model_name="test-model",
        base_url="http://127.0.0.1:19999",  # definitely no server here
    )

    assert provider.base_url.endswith("/v1")
    assert "/v1/v1" not in provider.base_url


def test_llm_provider_url_method():
    """_url() must not add /v1 again."""
    from src.llm.local_llm import LocalLLMProvider

    provider = LocalLLMProvider.__new__(LocalLLMProvider)
    provider.base_url = "http://127.0.0.1:8080/v1"
    provider.model_name = "test"
    provider.timeout = 30
    provider.max_tokens = 256
    provider.default_temperature = 0.2

    chat_url = provider._url("chat/completions")

    assert chat_url == "http://127.0.0.1:8080/v1/chat/completions"
    assert "/v1/v1" not in chat_url


def test_provider_is_simple_request():
    from src.llm.provider import LLMProvider
    from src.llm.local_llm import LocalLLMProvider

    provider = LocalLLMProvider.__new__(LocalLLMProvider)
    provider.base_url = "http://127.0.0.1:8080/v1"
    provider.model_name = "test"
    provider.timeout = 30
    provider.max_tokens = 256
    provider.default_temperature = 0.2

    assert provider.is_simple_request("hi") is True
    assert provider.is_simple_request("hello") is True
    assert provider.is_simple_request("write a complex function") is False
