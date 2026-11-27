"""
Unit tests for ForgeAI streaming behavior.
Updated for new agent that calls stream_chat directly.
"""
import sys
import os
import types
from unittest.mock import MagicMock
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def isolate_agent_checkpoint_data(tmp_path, monkeypatch):
    """Streaming tests should not persist fake tasks into app recovery history."""
    from src.core import agent as agent_module
    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path)


def make_streaming_provider(tokens=None):
    """Create a mock provider that streams specific tokens."""
    if tokens is None:
        tokens = ["Hello", " from", " ForgeAI", "!"]

    provider = MagicMock()
    provider.is_simple_request.return_value = False
    provider.is_available.return_value = True
    provider.chat.return_value = "".join(tokens)

    def mock_stream_chat(messages, temperature=0.2, max_tokens=768, on_token=None):
        for token in tokens:
            if on_token:
                on_token(token)
            yield token

    provider.stream_chat = mock_stream_chat
    return provider


def test_streaming_response_is_string(tmp_path):
    """run_stream must return a dict with a plain string response."""
    from src.core.agent import Agent

    provider = make_streaming_provider(["Hello", " world"])
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run_stream("hi")

    assert isinstance(result, dict)
    response = result.get("response", "")
    assert isinstance(response, str), (
        f"response must be str, got {type(response)}"
    )


def test_streaming_tokens_received(tmp_path):
    """on_token callback must be called with individual tokens."""
    from src.core.agent import Agent

    tokens_expected = ["Alpha", " Beta", " Gamma"]
    provider = make_streaming_provider(tokens_expected)

    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    received_tokens = []
    result = agent.run_stream(
        "test streaming",
        on_token=received_tokens.append,
    )

    assert result["success"] is True
    assert len(received_tokens) > 0


def test_streaming_generator_never_stored(tmp_path):
    """The final response stored in result must never be a generator."""
    from src.core.agent import Agent

    provider = make_streaming_provider(["chunk"])
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run_stream("test")
    response = result.get("response", "")

    assert not isinstance(response, types.GeneratorType), (
        "run_stream stored a generator instead of materializing it"
    )
    assert isinstance(response, str), (
        f"response must be str, got {type(response)}"
    )


def test_on_activity_called(tmp_path):
    """on_activity callback must be called during agent execution."""
    from src.core.agent import Agent

    provider = make_streaming_provider(["response"])
    provider.is_simple_request.return_value = True

    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    activities = []
    agent.run_stream(
        "hi",
        on_activity=activities.append,
    )

    assert len(activities) > 0


def test_streaming_error_does_not_raise(tmp_path):
    """run_stream must catch provider errors and return failure dict."""
    from src.core.agent import Agent

    provider = MagicMock()
    provider.is_simple_request.return_value = False
    provider.chat.side_effect = RuntimeError("Server is offline")

    def broken_stream(messages, temperature=0.2, max_tokens=768, on_token=None):
        raise RuntimeError("Server is offline")
        yield

    provider.stream_chat = broken_stream

    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run_stream("test")

    # stream_chat raises, fallback chat() also raises — should fail gracefully
    assert result["success"] is False
    assert "error" in result
    assert isinstance(result["error"], str)


def test_streaming_response_accumulates_all_tokens(tmp_path):
    """The full response must contain all streamed tokens joined."""
    from src.core.agent import Agent

    provider = make_streaming_provider(["Hello", ", ", "world", "!"])
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run_stream("hi")
    assert result["success"] is True
    assert result["response"] == "Hello, world!"
