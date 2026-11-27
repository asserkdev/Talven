"""Shared fixtures for the ForgeAI evaluation suite (tests/eval/).

Everything here is isolated: no test may touch the real data directory,
the network (mocked where needed), or a display.
"""
import os
import sys
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture
def mock_provider():
    provider = MagicMock()
    provider.chat.return_value = "ok"
    provider.stream_chat.return_value = iter(())
    provider.is_simple_request.return_value = False
    provider.is_available.return_value = True
    provider.ping.return_value = True
    provider.model_name = "eval-mock"
    provider.base_url = "http://127.0.0.1:9/v1"
    return provider


@pytest.fixture
def agent_module(tmp_path, monkeypatch):
    """The agent module with all persistent paths redirected to tmp."""
    from src.core import agent as am
    monkeypatch.setattr(am, "DATA_DIR", tmp_path)
    monkeypatch.setattr(am, "MEMORY_FILE", tmp_path / "forgeai_memory.json")
    import src.core.task_manager as tm_mod
    monkeypatch.setattr(tm_mod, "TASKS_FILE", tmp_path / "tasks.json")
    monkeypatch.setattr(tm_mod, "GOALS_FILE", tmp_path / "goals.json")
    import src.core.session_state as ss_mod
    monkeypatch.setattr(ss_mod, "_STATE_FILE", tmp_path / "agent_state.json")
    return am


@pytest.fixture
def eval_agent(agent_module, mock_provider, tmp_path):
    return agent_module.Agent(
        mock_provider, "forgeai", project_path=str(tmp_path),
        mode="developer", work_mode="Build")


def make_eval_agent(am, provider, project_path, work_mode="Build", **kwargs):
    return am.Agent(provider, "forgeai", project_path=str(project_path),
                    mode="developer", work_mode=work_mode, **kwargs)
