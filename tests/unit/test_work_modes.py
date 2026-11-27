from unittest.mock import Mock

def test_plan_mode_blocks_project_writes(tmp_path):
    from src.core.agent import Agent
    agent = Agent(Mock(), "test", str(tmp_path), work_mode="Plan")
    result = agent.execute_tool("write_file", {"path": "blocked.py", "content": "x"})
    assert result["success"] is False
    assert not (tmp_path / "blocked.py").exists()

def test_build_mode_allows_project_writes(tmp_path):
    from src.core.agent import Agent
    agent = Agent(Mock(), "test", str(tmp_path), work_mode="Build")
    result = agent.execute_tool("write_file", {"path": "allowed.py", "content": "x"})
    assert result["success"] is True
    assert (tmp_path / "allowed.py").exists()

def test_build_mode_uses_project_aware_planning_route(tmp_path):
    from src.core.agent import Agent
    agent = Agent(Mock(), "test", str(tmp_path), mode="developer", work_mode="Build")
    assert agent.mode == "developer"


def test_ask_mode_allows_a_mode_switch_request(tmp_path):
    from src.core.agent import Agent

    agent = Agent(Mock(), "test", str(tmp_path), work_mode="Ask")

    result = agent.execute_tool("request_mode_switch", {"mode": "Build"})

    assert result["success"] is True
    assert result["mode"] == "Build"
