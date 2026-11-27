"""Regression tests for resumable, artifact-first implementation output."""


def test_executor_appends_a_resumed_artifact(tmp_path):
    from src.core.executor import AutonomousExecutor

    executor = AutonomousExecutor(str(tmp_path))
    first = executor.execute('<write_file path="src/demo.py">def hello():\n    return "hel')
    second = executor.execute('<append_file path="src/demo.py">lo"\n</append_file>')

    assert first.files_written
    assert second.files_written
    assert (tmp_path / "src" / "demo.py").read_text(encoding="utf-8") == 'def hello():\n    return "hello"'


def test_executor_uses_safe_terminal_for_commands(tmp_path):
    from src.core.executor import AutonomousExecutor

    result = AutonomousExecutor(str(tmp_path)).execute('<run_command>git reset --hard</run_command>')

    assert result.errors
    assert "destructive" in result.errors[0].lower()


def test_artifact_status_hides_large_action_payload_from_chat():
    from src.core.agent import Agent

    response = '<write_file path="main.py">print("a very large artifact")</write_file>Done.'
    rendered = Agent._artifact_status(response)

    assert "Saved code artifact" in rendered
    assert "print(" not in rendered


def test_coding_generation_uses_a_safe_resumable_budget():
    from src.core.agent import Agent, SAFE_CODE_TOKENS

    agent = object.__new__(Agent)
    agent.max_tokens = 4096

    assert agent._generation_tokens([{"content": "implement a feature"}], True) == SAFE_CODE_TOKENS
    assert agent._generation_tokens([{"content": "x" * 20_000}], True) < SAFE_CODE_TOKENS


def test_local_context_is_compacted_without_limiting_artifact_work():
    from src.core.agent import Agent

    messages = [
        {"role": "system", "content": "system " * 2_000},
        {"role": "user", "content": "implementation " * 2_000},
    ]
    compact = Agent._fit_local_context(messages)
    assert sum(len(item["content"]) for item in compact) <= 11_000
    assert "implementation" in compact[-1]["content"]
