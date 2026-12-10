"""
Unit tests for Talven Agent (using mock LLM provider).
Updated for new agent interface that uses stream_chat directly.
"""
import sys
import os
from unittest.mock import MagicMock, patch
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture(autouse=True)
def isolate_agent_checkpoint_data(tmp_path, monkeypatch):
    """Agent tests must not add synthetic work to the desktop application's history."""
    from src.core import agent as agent_module
    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path)


def make_mock_provider(response="Hello from Talven."):
    """Create a mock LLMProvider that returns a fixed response."""
    provider = MagicMock()
    provider.chat.return_value = response
    provider.generate.return_value = response

    def mock_stream_chat(messages, temperature=0.2, max_tokens=768, on_token=None):
        for token in response.split():
            token_with_space = token + " "
            if on_token:
                on_token(token_with_space)
            yield token_with_space

    provider.stream_chat = mock_stream_chat
    provider.is_simple_request.return_value = False
    provider.is_available.return_value = True
    return provider


def test_agent_construction(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    assert agent.project_id == 1
    assert str(agent.project_path) == str(tmp_path)


def test_agent_run_simple_request(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider("Hi there!")
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run("hi")

    assert isinstance(result, dict)
    assert "success" in result


def test_agent_fast_plan_test_request():
    from src.core.agent import Agent

    plan = Agent._fast_plan("run tests")
    assert any(s.get("tool") == "test_runner" for s in plan)


def test_agent_fast_plan_git_status():
    from src.core.agent import Agent

    plan = Agent._fast_plan("git status")
    assert any(s.get("tool") == "git" for s in plan)


def test_agent_fast_plan_uses_workspace_tools():
    from src.core.agent import Agent

    profile_plan = Agent._fast_plan("profile this project and tell me its framework")
    release_plan = Agent._fast_plan("run a release check before we ship")
    image_plan = Agent._fast_plan("generate an app icon for my project")

    assert any(step.get("tool") == "project_profile" for step in profile_plan)
    assert any(step.get("tool") == "release_check" for step in release_plan)
    assert any(step.get("tool") == "image_generate" for step in image_plan)


def test_fast_plan_calculation_excludes_a_following_instruction():
    from src.core.agent import Agent

    plan = Agent._fast_plan("Calculate 17 * 23. Give only the result.")

    assert plan == [{"tool": "calculate", "inputs": {"expression": "17 * 23"}}]


def test_agent_fast_plan_simple_returns_empty():
    from src.core.agent import Agent

    plan = Agent._fast_plan("hello")
    assert plan == []


def test_agent_plan_skips_llm_for_simple(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    plan = agent.plan("hi")

    assert plan == []


def test_agent_plan_never_spends_a_model_call_on_tool_selection(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(provider, project_id=1, project_path=str(tmp_path))

    plan = agent.plan("run the tests")

    assert any(step.get("tool") == "test_runner" for step in plan)
    provider.chat.assert_not_called()


def test_exact_command_request_routes_to_restricted_terminal(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Build")
    plan = agent.plan("Run the approved command `python --version`, then report its output.")

    assert plan == [{"tool": "terminal", "inputs": {"command": "python --version"}}]


def test_status_exposes_observable_execution_trace(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    agent._record_trace("Run started", "lifecycle")
    agent._record_trace("Tool completed: calculate", "tool")
    status = agent.execute_tool("status", {})

    assert status["success"] is True
    assert any(item["message"] == "Tool completed: calculate" for item in status["trace"])
    assert any(item["phase"] == "tool" for item in status["trace"])


def test_agent_streamed_response_is_not_sentence_truncated(tmp_path):
    from src.core.agent import Agent

    response = "First sentence. Second sentence. Third sentence. Fourth sentence."
    agent = Agent(make_mock_provider(response), project_id=1, project_path=str(tmp_path))

    result = agent.run_stream("hi")

    assert result["response"] == response


def test_agent_records_coach_action_for_every_tool_invocation(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    result = agent.execute_tool("calculate", {"expression": "2 + 2"})

    assert result["success"] is True
    assert agent.coach_actions[-1]["tool"] == "calculate"
    assert agent.coach_actions[-1]["status"] == "completed"
    assert agent.coach_actions[-1]["policy"] == "automatic"


def test_streamed_run_returns_its_completion_contract(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider("Completed."), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    agent.set_run_control({"limits": {"max_minutes": 2, "max_tool_calls": 2, "max_files": 1}, "approved": True})

    result = agent.run_stream("hello")

    assert result["run_control"]["limits"]["max_tool_calls"] == 2
    assert result["completion"]["state"] == "complete"


def test_streamed_run_enforces_the_approved_tool_call_limit(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider("Completed."), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    agent.plan = lambda _request: [
        {"tool": "calculate", "inputs": {"expression": "2 + 2"}},
        {"tool": "calculate", "inputs": {"expression": "3 + 3"}},
    ]
    agent.set_run_control({"limits": {"max_minutes": 2, "max_tool_calls": 1, "max_files": 1}, "approved": True})

    result = agent.run_stream("calculate two things")

    assert len(result["tool_results"]) == 1
    assert result["tool_results"][0]["result"]["result"] == "4"


def test_local_context_compaction_preserves_operating_lane_and_primary_task(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path))
    long_context = {"tool_results": [{"tool": "read_file", "result": {
        "success": True, "content": "x" * 8_000}}]}
    messages = agent._build_messages("Read this exact file", long_context)
    compact = agent._fit_local_context(messages)

    assert sum(len(str(item["content"])) for item in compact) <= 6_500
    assert "OPERATING LANE:" in compact[0]["content"]
    assert "Read this exact file" in compact[-1]["content"]


def test_ask_mode_uses_a_lightweight_prompt_without_build_protocol(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    prompt = agent._build_messages("Explain Python decorators", {})[0]["content"]

    assert "general-purpose local software assistant" in prompt
    assert "ARTIFACT-FIRST" not in prompt
    assert len(prompt) < 2_500


def test_explicit_file_read_does_not_attach_unrelated_search_context(tmp_path):
    from src.core.agent import Agent

    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    (tmp_path / "unrelated.py").write_text("VALUE = 1\n", encoding="utf-8")
    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    plan = [{"tool": "read_file", "inputs": {"path": "requirements.txt"}}]
    results = agent.execute_plan(plan)

    context = agent._build_context("Read requirements.txt", plan, results)

    assert context["files"] == []


def test_successful_calculation_does_not_trigger_project_search_context(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    result = agent.execute_tool("calculate", {"expression": "17 * 23"})

    context = agent._build_context("Calculate 17 * 23", [], [{"tool": "calculate", "result": result}])

    assert context["files"] == []


def test_ask_turn_does_not_create_a_recovery_checkpoint(tmp_path, monkeypatch):
    from src.core.agent import Agent
    from src.core.task_checkpoint import TaskCheckpointStore

    checkpoints = TaskCheckpointStore(tmp_path / "checkpoints.json")
    agent = Agent(make_mock_provider("391"), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    agent.checkpoints = checkpoints

    result = agent.run_stream("Calculate 17 * 23")

    assert result["success"] is True
    assert checkpoints.recent() == []


def test_ask_mode_does_not_build_a_project_summary(tmp_path, monkeypatch):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    monkeypatch.setattr(agent, "_build_project_summary", lambda: (_ for _ in ()).throw(AssertionError("unneeded")))

    agent._build_messages("Explain decorators", {})


def test_ask_mode_does_not_auto_index_the_project(tmp_path, monkeypatch):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Ask")
    monkeypatch.setattr(agent, "_build_search_index", lambda: (_ for _ in ()).throw(AssertionError("unneeded")))

    context = agent._build_context("Who are you?", [], [])

    assert context["files"] == []


def test_bounded_build_request_is_a_coding_sprint_not_a_long_mission(tmp_path):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Build")

    assert agent._is_coding_sprint("Make me a simple Tetris game") is True
    assert agent._is_mission_request("Make me a simple Tetris game") is False
    assert agent._is_mission_request("Build a full project with a multi-phase architecture") is True


def test_coding_sprint_uses_compact_prompt_and_skips_project_index(tmp_path, monkeypatch):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path), work_mode="Build")
    monkeypatch.setattr(agent, "_build_search_index", lambda: (_ for _ in ()).throw(AssertionError("unneeded")))
    context = agent._build_context("Create a simple local game", [], [])
    prompt = agent._build_messages("Create a simple local game", context)[0]["content"]

    assert context["files"] == []
    assert "CODING SPRINT mode" in prompt
    assert "AUTONOMOUS PROJECT CONTEXT" not in prompt
    assert len(prompt) < 1_500


def test_coding_sprint_does_not_create_a_mission_or_decompose(tmp_path, monkeypatch):
    from src.core.agent import Agent

    agent = Agent(make_mock_provider("Saved the requested artifact."), project_id=1,
                  project_path=str(tmp_path), work_mode="Build")
    monkeypatch.setattr(agent, "_ensure_mission_goal", lambda _request: (_ for _ in ()).throw(AssertionError("mission")))

    result = agent.run_stream("Make me a simple local game")

    assert result["success"] is True
    assert result["iterations"] == 1
    assert agent._mission_goal_id == ""


def test_model_command_tag_gets_one_output_followup_without_rerunning(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    responses = iter([
        "<run_command>python --version</run_command>",
        "The verified command output is Python.",
    ])

    def stream(messages, **_kwargs):
        yield next(responses)

    provider.stream_chat = stream
    agent = Agent(provider, project_id=1, project_path=str(tmp_path), work_mode="Build",
                  coding_workflow="Sprint")
    agent.plan = lambda _request: []
    result = agent.run_stream("Make a small script and use a command output before answering")

    commands = [entry for entry in result["tool_results"] if entry["tool"] == "terminal"]
    assert result["iterations"] == 2
    assert len(commands) == 1
    assert commands[0]["result"]["output"].startswith("Python ")


def test_manual_coding_workflow_overrides_automatic_scope_detection(tmp_path):
    from src.core.agent import Agent

    request = "Build a full project with a multi-phase architecture"
    sprint = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path),
                   work_mode="Build", coding_workflow="Sprint")
    project = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path),
                    work_mode="Build", coding_workflow="Project")
    mission = Agent(make_mock_provider(), project_id=1, project_path=str(tmp_path),
                    work_mode="Build", coding_workflow="Mission")

    assert sprint._is_coding_sprint(request) is True
    assert sprint._is_mission_request(request) is False
    assert project._is_coding_sprint("Make a small app") is False
    assert project._requires_workspace_context("Make a small app") is True
    assert mission._is_mission_request("Make a small app") is True


def test_agent_run_stream_returns_string(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider("Streamed response")
    provider.is_simple_request.return_value = True

    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    tokens = []
    result = agent.run_stream(
        "hi",
        on_token=lambda t: tokens.append(t),
    )

    assert isinstance(result, dict)
    assert "success" in result

    response = result.get("response", "")
    assert isinstance(response, str), f"response must be str, got {type(response)}"


def test_agent_execute_tool_missing(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.execute_tool("nonexistent_tool", {})
    assert result["success"] is False


def test_agent_can_forget_matching_memory(tmp_path, monkeypatch):
    from src.core import agent as agent_module
    from src.core.agent import Agent

    memory_file = tmp_path / "memory.json"
    memory_file.write_text('[{"text": "remove this"}, {"text": "keep this"}]', encoding="utf-8")
    monkeypatch.setattr(agent_module, "MEMORY_FILE", memory_file)
    agent = Agent(llm_provider=make_mock_provider(), project_id=1, project_path=str(tmp_path))

    result = agent.execute_tool("forget", {"query": "remove"})

    assert result["success"] is True
    assert result["removed"] == 1
    assert "keep this" in memory_file.read_text(encoding="utf-8")


def test_elite_passphrases_activate_and_deactivate(tmp_path):
    from src.core.agent import Agent

    agent = Agent(llm_provider=make_mock_provider(), project_id=1, project_path=str(tmp_path))
    assert agent.check_passphrase("/code:asser1909") is True
    assert agent.developer_unlocked is True
    assert agent.strip_passphrase("/code:asser1909 build this") == "build this"
    assert agent.check_passphrase("/shut:asser1909") is False
    assert agent.developer_unlocked is False


def test_elite_self_edit_is_audited_and_scoped(tmp_path, monkeypatch):
    from src.core import agent as agent_module
    from src.core.agent import Agent

    source = tmp_path / "src"
    source.mkdir()
    monkeypatch.setattr(agent_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(agent_module, "SRC_ROOT", source)
    monkeypatch.setattr(agent_module, "SELF_EDIT_AUDIT", tmp_path / "audit.json")
    agent = Agent(llm_provider=make_mock_provider(), project_id=1, project_path=str(tmp_path))
    result = agent.execute_tool("self_edit", {"path": "src/fix.py", "content": "VALUE = 1\n"})

    assert result["success"] is True
    assert (source / "fix.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert (tmp_path / "audit.json").exists()


def test_agent_run_does_not_raise_on_provider_error(tmp_path):
    from src.core.agent import Agent

    provider = MagicMock()
    provider.chat.side_effect = RuntimeError("network error")
    provider.generate.side_effect = RuntimeError("network error")
    provider.is_simple_request.return_value = False

    def broken_stream(messages, temperature=0.2, max_tokens=768, on_token=None):
        raise RuntimeError("network error")
        yield  # make generator

    provider.stream_chat = broken_stream

    agent = Agent(
        llm_provider=provider,
        project_id=1,
        project_path=str(tmp_path),
    )

    result = agent.run("debug something")

    # run() uses chat() which raises — should return failure
    assert result["success"] is False
    assert "error" in result


def test_agent_mode_developer_by_default(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(llm_provider=provider, project_id=1, project_path=str(tmp_path))
    assert agent.mode == "developer"


def test_agent_mode_chatbot(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(llm_provider=provider, project_id=1, project_path=str(tmp_path), mode="chatbot")
    assert agent.mode == "chatbot"


def test_agent_always_includes_talven_provenance(tmp_path, monkeypatch):
    from src.core.agent import Agent

    monkeypatch.setenv("TALVEN_COMPANY", "Other")
    monkeypatch.setenv("TALVEN_CREATOR", "Other")
    agent = Agent(llm_provider=make_mock_provider(), project_id=1, project_path=str(tmp_path))
    messages = agent._build_messages("Who made Talven?", {})
    content = messages[0]["content"]

    # Core philosophy: no hardcoded user/company/creator identity. The
    # identity line names neither the shipped default nor an override, because
    # Talven is deliberately identity-neutral and learns the company from what
    # the user teaches it (memory), not from the prompt template.
    provenance = content.split("\n")[0]
    assert "Cambric" not in provenance
    assert "Other" not in provenance
    assert "Asser Karim Gamal" not in content
    # General-purpose product identity remains.
    assert "Talven" in content
    assert "general-purpose" in content


def test_company_identity_is_not_hardcoded_in_source():
    """The provenance block must not name any company at all.

    Company facts reach the prompt through memory the user taught the agent,
    which is legitimate and expected. What must never happen is the identity
    line hardcoding a company, so this checks the source of the prompt itself
    rather than the assembled text.
    """
    from pathlib import Path

    import src.core.agent as agent_module

    source = Path(agent_module.__file__).read_text(encoding="utf-8")
    assert "Cambric" not in source
    assert "Asser Karim Gamal" not in source


def test_agent_set_mode(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider()
    agent = Agent(llm_provider=provider, project_id=1, project_path=str(tmp_path))
    agent.set_mode("chatbot")
    assert agent.mode == "chatbot"
    agent.set_mode("developer")
    assert agent.mode == "developer"


def test_agent_chatbot_mode_no_project_files(tmp_path):
    from src.core.agent import Agent

    provider = make_mock_provider("In chatbot mode")
    agent = Agent(llm_provider=provider, project_id=1, project_path=str(tmp_path), mode="chatbot")

    result = agent.run_stream("What is Python?")
    assert isinstance(result, dict)
    assert result.get("success") is True
    # Chatbot mode should not attach project files
    assert result.get("context_files", 0) == 0
