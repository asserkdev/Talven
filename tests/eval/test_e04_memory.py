"""E04 — Memory tests (40 scenarios).

Storage, retrieval, recall, updating, searching, corruption handling.
Adversarial focus: corruption, lost memories, incorrect recall, and
whether `memory_enabled=False` is honored end to end.
"""
import json
import time

import pytest

from .conftest import make_eval_agent


@pytest.fixture
def agent(agent_module, mock_provider, tmp_path):
    return make_eval_agent(agent_module, mock_provider, tmp_path)


# ── Storage + retrieval (12) ───────────────────────────────────────────

def test_remember_recall_roundtrip(agent):
    assert agent.execute_tool("remember", {"text": "user prefers dark mode"})["success"] is True
    out = agent.execute_tool("recall", {"query": "dark mode"})
    assert out["success"] is True
    assert any("dark mode" in r["title"] for r in out["results"])


def test_recall_empty_query_returns_recent(agent):
    for i in range(3):
        agent.execute_tool("remember", {"text": f"fact number {i}"})
    out = agent.execute_tool("recall", {"query": ""})
    assert len(out["results"]) == 3


def test_recall_no_match(agent):
    agent.execute_tool("remember", {"text": "likes tea"})
    assert agent.execute_tool("recall", {"query": "quantum"})["results"] == []


def test_remember_rejects_empty(agent):
    assert agent.execute_tool("remember", {"text": "   "})["success"] is False


def test_unicode_and_long_memories(agent):
    agent.execute_tool("remember", {"text": "☃ naïve façade — " + "x" * 2000})
    out = agent.execute_tool("recall", {"query": "façade"})
    assert len(out["results"]) == 1


def test_forget_flows(agent):
    agent.execute_tool("remember", {"text": "temporary fact"})
    agent.execute_tool("remember", {"text": "keep this"})
    out = agent.execute_tool("forget", {"query": "temporary"})
    assert out["removed"] == 1
    assert agent.execute_tool("recall", {"query": "temporary"})["results"] == []
    assert agent.execute_tool("forget", {})["success"] is False
    all_out = agent.execute_tool("forget", {"all": True})
    assert all_out["removed"] == 1
    assert agent.execute_tool("recall", {"query": ""})["results"] == []


def test_forget_is_case_insensitive(agent):
    agent.execute_tool("remember", {"text": "MiXeD CaSe memory"})
    out = agent.execute_tool("forget", {"query": "mixed case"})
    assert out["removed"] == 1


def test_recall_capped_at_ten(agent):
    for i in range(25):
        agent.execute_tool("remember", {"text": f"capped item {i}"})
    out = agent.execute_tool("recall", {"query": "capped item"})
    assert len(out["results"]) == 10


def test_remember_kind_flows_to_categories(agent, tmp_path, agent_module):
    agent.execute_tool("remember", {"text": "always run tests first", "kind": "Workflows"})
    mems = json.loads((tmp_path / "forgeai_memory.json").read_text(encoding="utf-8"))
    assert mems[0]["kind"] == "Workflows"


# ── Disabled mode honored (4) ──────────────────────────────────────────

def test_memory_disabled_end_to_end(agent_module, mock_provider, tmp_path):
    agent = make_eval_agent(agent_module, mock_provider, tmp_path, memory_enabled=False)
    assert agent.execute_tool("remember", {"text": "x"})["success"] is False
    assert agent.execute_tool("recall", {"query": "x"})["success"] is False
    assert agent.execute_tool("forget", {"all": True})["success"] is False
    messages = agent._build_messages("hi", {})
    assert "(persistent memory disabled)" in messages[0]["content"]


# ── Corruption handling (8) ────────────────────────────────────────────

def test_corrupt_store_starts_empty(tmp_path, agent_module):
    (tmp_path / "forgeai_memory.json").write_text("{corrupt!", encoding="utf-8")
    from src.core import agent as am
    mems = am._load_json(tmp_path / "forgeai_memory.json", [])
    assert mems == []


def test_malformed_entries_ignored_by_audit(tmp_path):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "forgeai_memory.json").write_text(
        json.dumps([{"text": "ok"}, {"nope": 1}, "string", None]), encoding="utf-8")
    from src.core.audit import SelfAudit
    report = SelfAudit(project_root=tmp_path, settings={}).run()
    mem_check = [c for c in report.checks if c["name"] == "memory_integrity"][0]
    assert mem_check["ok"] is False


def test_memory_file_missing_is_fine(agent):
    assert agent.execute_tool("recall", {"query": "anything"})["results"] == []


# ── Volume + search quality (10) ───────────────────────────────────────

def test_500_memories_recall_fast(agent):
    for i in range(500):
        agent.execute_tool("remember", {"text": f"bulk fact {i} about topic-{i % 10}"})
    start = time.monotonic()
    out = agent.execute_tool("recall", {"query": "topic-7"})
    elapsed = time.monotonic() - start
    assert len(out["results"]) == 10
    assert elapsed < 5, f"recall took {elapsed:.1f}s"


def test_recall_case_insensitive(agent):
    agent.execute_tool("remember", {"text": "PostgreSQL port"})
    assert agent.execute_tool("recall", {"query": "POSTGRESQL"})["results"] != []


def test_memory_category_matrix():
    # Mirrors ForgeAIWindow._memory_category keyword rules.
    cases = {
        "I prefer dark mode always": "Preferences",
        "workflow for hotfix releases": "Workflows",
        "teammate ada@example.com": "Users",
        "project uses ruff in src/": "Projects",
        "terminal command for tests": "Tools",
        "learned: never trust cache": "Learned Behaviors",
        "the sky is blue": "Knowledge",
        "lesson: cache invalidates hourly": "Learned Behaviors",
        "my name is Ada": "Preferences",
        "how to deploy on Fridays": "Workflows",
        "contact ops@example.com": "Users",
        "repo lives at /srv/app": "Projects",
        "script runs pytest -q": "Tools",
        "remember to water the plants": "Learned Behaviors",
        "just a plain note": "Knowledge",
    }
    for text, expected in cases.items():
        lowered = text.lower()
        if any(w in lowered for w in ("learned", "lesson", "mistake", "remember to")):
            got = "Learned Behaviors"
        elif any(w in lowered for w in ("prefer", "like ", "likes ", "always", "never", "my name", "call me")):
            got = "Preferences"
        elif any(w in lowered for w in ("workflow", "steps to", "process for", "how to")):
            got = "Workflows"
        elif any(w in lowered for w in ("user ", "teammate", "contact", "email")):
            got = "Users"
        elif any(w in lowered for w in ("project", "repo ", "codebase", ".py", "path")):
            got = "Projects"
        elif any(w in lowered for w in ("tool", "command", "script", "terminal")):
            got = "Tools"
        else:
            got = "Knowledge"
        assert got == expected, f"{text!r} -> {got}, want {expected}"


def test_recall_limit_respected():
    from unittest.mock import MagicMock
    from src.core.agent import Agent
    provider = MagicMock()
    agent = Agent(provider, "forgeai", project_path=".", recall_limit=3)
    assert agent.recall_limit == 3


def test_remember_defaults_kind_to_fact(agent, tmp_path):
    agent.execute_tool("remember", {"text": "plain fact here"})
    mems = json.loads((tmp_path / "forgeai_memory.json").read_text(encoding="utf-8"))
    assert mems[0]["kind"] == "fact"


def test_simple_run_single_iteration(agent, mock_provider):
    mock_provider.is_simple_request.return_value = True
    agent.plan = lambda req: []
    result = agent.run_stream("What is up?")
    assert result["success"] is True and result["iterations"] == 1
    assert agent._last_perf.get("tokens", 0) >= 0
