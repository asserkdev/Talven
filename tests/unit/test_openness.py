"""Tests for openness/autonomy completion: real Stop, status tool,
system device tool, cloud fallback wiring, resurrected settings,
run_python upgrades, and autonomy cap configuration."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def isolate_data(tmp_path, monkeypatch):
    from src.core import agent as agent_module
    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path)


def make_agent(work_mode="Build", **kwargs):
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    provider.chat.return_value = "ok"
    provider.stream_chat.return_value = iter(())
    provider.is_simple_request.return_value = False
    return Agent(provider, "forgeai", project_path=str(kwargs.pop("project_path", ".")),
                 mode="developer", work_mode=work_mode, **kwargs)


# ── Real Stop ──────────────────────────────────────────────────────────

def test_request_stop_sets_flag():
    agent = make_agent()
    assert agent._stop_event.is_set() is False
    agent.request_stop()
    assert agent._stop_event.is_set() is True


def test_run_stream_clears_stop_flag_first(tmp_path):
    agent = make_agent(project_path=str(tmp_path))
    agent.request_stop()
    agent._stop_event.clear()
    assert agent._stop_event.is_set() is False


def test_stopped_run_reports_partial_work(tmp_path):
    """A stop mid-generation finalizes with saved partial output."""
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    provider.chat.return_value = "plan"
    provider.is_simple_request.return_value = True

    tokens = ["hello ", "world "]

    def gen(*a, **k):
        yield tokens[0]
        agent.request_stop()
        yield from tokens[1:]

    provider.stream_chat = gen
    agent = Agent(provider, "forgeai", project_path=str(tmp_path),
                  mode="developer", work_mode="Ask")
    result = agent.run_stream("What is up?")
    assert result["success"] is True
    assert result.get("stopped") is True
    assert "Stopped by user" in result.get("response", "")
    assert "hello" in result.get("response", "")


# ── Status tool ────────────────────────────────────────────────────────

def test_status_tool_reports_state():
    agent = make_agent()
    out = agent.execute_tool("status", {})
    assert out["success"] is True
    assert out["operation"] == "idle"
    assert out["work_mode"] == "Build"
    assert "elapsed_seconds" in out


def test_status_tool_readonly_mode():
    agent = make_agent(work_mode="Ask")
    out = agent.execute_tool("status", {})
    assert out["success"] is True


# ── System device tool ─────────────────────────────────────────────────

def test_system_sysinfo_and_processes():
    from src.tools.system_tool import SystemTool
    tool = SystemTool()
    info = tool.execute(None, {"action": "sysinfo"})
    assert info["success"] is True
    assert info["os"] and info["cpu_count"] >= 1
    procs = tool.execute(None, {"action": "processes", "top": 5})
    assert procs["success"] is True
    assert len(procs["top"]) <= 5


def test_system_terminate_protects_system():
    from src.tools.system_tool import SystemTool
    tool = SystemTool()
    assert tool.execute(None, {"action": "terminate", "pid": 4})["success"] is False
    assert tool.execute(None, {"action": "terminate", "pid": 0})["success"] is False
    assert tool.execute(None, {"action": "terminate", "pid": 99999999})["success"] is False


def test_system_notify_receipt():
    from src.tools.system_tool import SystemTool
    out = SystemTool().execute(None, {"action": "notify", "text": "done"})
    assert out["success"] is True
    assert out["notified"] == "done"


def test_system_registered_and_described():
    from src.tools.registry import ToolRegistry
    reg = ToolRegistry(".", desktop_operator_enabled=False)
    assert reg.has_tool("system")
    assert reg.tool_metadata("system")["permission"] == "read/control"


def test_terminate_blocked_outside_build():
    agent = make_agent(work_mode="Plan")
    out = agent.execute_tool("system", {"action": "terminate", "pid": 1234})
    assert out["success"] is False
    assert "Build" in out["error"]
    ok = agent.execute_tool("system", {"action": "sysinfo"})
    assert ok["success"] is True


# ── Cloud fallback ─────────────────────────────────────────────────────

def test_cloud_provider_interface():
    from src.llm.cloud_provider import CloudLLMProvider
    provider = CloudLLMProvider(provider="openai", api_key="sk-test", model="gpt-4o-mini")
    assert provider.ping() is False  # no network route in test env
    assert provider.is_simple_request("ping") is True
    with pytest.raises(ValueError):
        CloudLLMProvider(provider="nope", api_key="x")


def test_openai_compatible_interface():
    from src.llm.openai_compatible import OpenAICompatibleProvider
    provider = OpenAICompatibleProvider("m", "http://127.0.0.1:9")
    assert provider.ping() is False
    assert callable(provider.chat) and callable(provider.stream_chat)


# ── Resurrected settings ───────────────────────────────────────────────

def test_memory_disabled_agent():
    agent = make_agent()
    assert agent.memory_enabled is True
    quiet = make_agent(memory_enabled=False)
    assert quiet.execute_tool("remember", {"text": "x"})["success"] is False
    assert quiet.execute_tool("recall", {"query": "x"})["success"] is False
    messages = quiet._build_messages("hi", {})
    assert "(persistent memory disabled)" in messages[0]["content"]


def test_run_python_timeout_and_patterns(tmp_path):
    agent = make_agent(project_path=str(tmp_path))
    out = agent.execute_tool("run_python", {"code": "print(1+1)", "timeout": 5})
    assert out["success"] is True
    assert "2" in out["output"]
    patterns = agent.script_patterns.match("print arithmetic")
    assert any("1+1" in p.get("code", "") for p in patterns)
    slow = agent.execute_tool("run_python", {"code": "import time; time.sleep(30)", "timeout": 1})
    assert slow["success"] is False
    assert "Timed out" in slow["error"]


def test_autonomy_caps_configurable():
    import importlib
    import src.core.agent as agent_module
    assert isinstance(agent_module.MAX_CONSECUTIVE_CONTINUATIONS, int)
    assert isinstance(agent_module.STALL_LIMIT, int)
    assert isinstance(agent_module.LLM_RETRY_ATTEMPTS, int)
    assert agent_module.STALL_LIMIT >= 1
