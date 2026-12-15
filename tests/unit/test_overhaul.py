"""Regression tests for the reliability / models / UI overhaul.

These target behaviours that previously failed silently:

* memory deduplication, secret refusal, and explicit "do not remember";
* token-aware context fitting that never drops the current task;
* per-conversation session state isolation;
* control-flow tools (ask-user, mode switch) instead of prose;
* sub-agent tool calls that actually execute;
* retry safety for side-effecting tools;
* honest web-search errors and real result parsing;
* model catalogue metadata and download planning;
* human Coach decisions.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest


# ── memory ────────────────────────────────────────────────────────────────

def test_memory_deduplicates_and_keeps_kind(tmp_path):
    from src.core.memory_store import add_memory, load_memories

    path = tmp_path / "memory.json"
    first = add_memory(path, "Always run pytest -q", kind="Workflows")
    second = add_memory(path, "always   RUN pytest -q", kind="Workflows")
    assert first["success"] and second["success"]
    assert second.get("deduplicated") is True
    entries = load_memories(path)
    assert len(entries) == 1
    assert entries[0]["kind"] == "Workflows"


def test_memory_refuses_secrets_and_explicit_refusals(tmp_path):
    from src.core.memory_store import add_memory

    path = tmp_path / "memory.json"
    assert add_memory(path, "api_key=sk-abcdefghijklmnopqrstuvwx")["success"] is False
    assert add_memory(path, "do not remember this")["success"] is False
    # A hedged claim is refused; a confirmed sentence that merely mentions a
    # possibility is not silently dropped.
    assert add_memory(path, "I think the port is 5432")["success"] is False
    assert add_memory(path, "The API might rate-limit above 10 rps")["success"] is True


def test_memory_recall_is_case_insensitive_and_preserves_legacy_shape(tmp_path):
    from src.core.memory_store import load_memories, recall_memories

    path = tmp_path / "memory.json"
    path.write_text(json.dumps([
        {"text": "PostgreSQL port", "kind": "Projects", "created": "2025-01-01"},
        {"content": "legacy entry", "created": "2025-01-02"},
        {"nope": 1},
        "string",
    ]), encoding="utf-8")
    entries = load_memories(path)
    assert [item["text"] for item in entries] == ["PostgreSQL port", "legacy entry"]
    assert recall_memories(path, "POSTGRESQL")[0]["text"] == "PostgreSQL port"


def test_memory_forget_all_and_query(tmp_path):
    from src.core.memory_store import add_memory, forget_memories, load_memories

    path = tmp_path / "memory.json"
    add_memory(path, "temporary fact")
    add_memory(path, "keep this")
    assert forget_memories(path, query="TEMPORARY")["removed"] == 1
    assert [item["text"] for item in load_memories(path)] == ["keep this"]
    assert forget_memories(path, all_items=True)["removed"] == 1
    assert load_memories(path) == []
    assert forget_memories(path, query="")["success"] is False


# ── context budget ────────────────────────────────────────────────────────

def test_context_fit_keeps_current_task_and_reports_omissions():
    from src.core.context_budget import fit_messages

    messages = [
        {"role": "system", "content": "RULES " * 5000},
        {"role": "user", "content": "old question"},
        {"role": "assistant", "content": "old answer"},
        {"role": "user", "content": "U" * 40000 + " DO THE THING"},
    ]
    fitted, report = fit_messages(messages, context_size=2048, reserve_output=256)
    assert fitted[-1]["role"] == "user"
    assert fitted[-1]["content"].endswith("DO THE THING")
    assert report.used_tokens <= report.budget_tokens
    assert report.compacted is True
    assert report.omitted_messages >= 0
    assert any("CONTEXT NOTICE" in str(item.get("content", "")) for item in fitted)


def test_context_fit_includes_pinned_facts():
    from src.core.context_budget import fit_messages

    messages = [{"role": "system", "content": "S" * 2000},
                {"role": "user", "content": "hello"}]
    fitted, report = fit_messages(
        messages, context_size=2048, reserve_output=256,
        pinned=["The user's name is Ada."],
    )
    assert report.pinned_kept == 1
    assert any("Ada" in str(item.get("content")) for item in fitted)


# ── session state ─────────────────────────────────────────────────────────

def test_session_state_is_isolated_per_conversation(tmp_path, monkeypatch):
    from src.core import session_state as module

    monkeypatch.setattr(module, "_STATE_FILE", tmp_path / "agent_state.json")
    module._SESSIONS_DIR = tmp_path / "sessions"
    first = module.SessionState.for_conversation("chat-a")
    first.start_task("build A", "chat-a")
    first.set_partial("partial A", autosave=True)

    second = module.SessionState.for_conversation("chat-b")
    assert second.conversation_id == "chat-b"
    assert second.partial_response == ""

    reloaded = module.SessionState.for_conversation("chat-a")
    assert reloaded.current_task == "build A"
    assert reloaded.partial_response == "partial A"
    assert module.conversation_state_path("chat-a").parent == tmp_path / "sessions"


def test_agent_set_conversation_reloads_isolated_state(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from src.core import session_state as module
    from src.core.agent import Agent

    monkeypatch.setattr(module, "_STATE_FILE", tmp_path / "agent_state.json")
    module._SESSIONS_DIR = tmp_path / "sessions"
    agent = Agent(MagicMock(), "talven", project_path=str(tmp_path))
    agent.set_conversation("chat-a", [{"role": "user", "content": "hi"}])
    agent.session_state.set_partial("belongs to A")
    agent.set_conversation("chat-b", [])
    assert agent.session_state.partial_response == ""
    agent.set_conversation("chat-a", [{"role": "user", "content": "hi"}])
    assert agent.session_state.partial_response == "belongs to A"


# ── interaction + registry ────────────────────────────────────────────────

def test_pending_question_store_roundtrip(tmp_path):
    from src.core.interaction import PendingQuestionStore

    store = PendingQuestionStore(tmp_path / "questions.json")
    store.put("a", "Which file?", ["one.py", "two.py"], original_request="fix it")
    store.put("b", "Which branch?")
    assert store.get("a")["original_request"] == "fix it"
    assert len(store.all_pending()) == 2
    assert store.pop("a")["question"] == "Which file?"
    assert store.get("a") is None
    assert store.purge(["b"]) == 1
    assert store.all_pending() == []


def test_request_user_input_raises_control_flow_exception(tmp_path):
    from src.core.interaction import AskUserNeeded
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry(tmp_path)
    with pytest.raises(AskUserNeeded) as info:
        registry.execute("request_user_input", {"question": "Which file?", "options": ["a", "b"]})
    assert info.value.question == "Which file?"
    assert info.value.options == ["a", "b"]


def test_mode_switch_tool_is_validated_and_build_requires_approval():
    from src.tools.request_mode_switch_tool import RequestModeSwitchTool

    tool = RequestModeSwitchTool()
    assert tool.validate({"mode": "plan"}) is True
    assert tool.validate({"mode": "nope"}) is False
    applied = tool.execute(None, {"mode": "plan"})
    assert applied["success"] and applied["mode"] == "Plan" and not applied["requires_approval"]
    build = tool.execute(None, {"mode": "build"})
    assert build["success"] and build["requires_approval"] is True
    assert tool.execute(None, {"mode": "bogus"})["success"] is False


def test_registry_never_retries_side_effecting_tool(tmp_path):
    from src.tools.registry import ToolRegistry

    class FailingWrite:
        calls = 0

        def execute(self, project_id, inputs, project_path=None):
            FailingWrite.calls += 1
            raise RuntimeError("disk exploded")

    registry = ToolRegistry.__new__(ToolRegistry)
    registry.project_path = Path(tmp_path)
    registry._tools = {"write_file": FailingWrite()}
    registry._health = {}
    registry._registration_errors = {}
    result = registry.execute("write_file", {"path": "x", "content": "y"})
    assert FailingWrite.calls == 1
    assert result["success"] is False
    assert result["outcome"] == "unknown"
    assert result["retryable"] is False


def test_registry_retries_read_only_transient_error(tmp_path):
    from src.tools.registry import ToolRegistry

    class FlakyRead:
        calls = 0

        def execute(self, project_id, inputs, project_path=None):
            FlakyRead.calls += 1
            if FlakyRead.calls == 1:
                raise RuntimeError("connection timed out")
            return {"success": True, "content": "ok"}

    registry = ToolRegistry.__new__(ToolRegistry)
    registry.project_path = Path(tmp_path)
    registry._tools = {"read_file": FlakyRead()}
    registry._health = {}
    registry._registration_errors = {}
    result = registry.execute("read_file", {"path": "x"})
    assert result["success"] is True
    assert FlakyRead.calls == 2


def test_one_broken_tool_does_not_hide_the_others(tmp_path, monkeypatch):
    from src.tools import request_user_input_tool
    from src.tools.registry import ToolRegistry

    class Broken:
        def __init__(self):
            raise RuntimeError("optional dependency missing")

    monkeypatch.setattr(request_user_input_tool, "RequestUserInputTool", Broken)
    registry = ToolRegistry(tmp_path)
    assert registry.has_tool("read_file")
    assert registry.has_tool("request_mode_switch")
    assert "request_user_input" in registry.registration_errors


# ── sub-agents ────────────────────────────────────────────────────────────

def test_subagent_parses_structured_tool_calls_only():
    from src.core.sub_agent import SubAgent

    calls = SubAgent._parse_tool_calls(
        'I will inspect it.\n```json\n{"tool": "read_file", "inputs": {"path": "a.py"}}\n```',
        ["read_file"],
    )
    assert calls == [{"tool": "read_file", "inputs": {"path": "a.py"}}]
    assert SubAgent._parse_tool_calls("I could run git status", ["git"]) == []


def test_subagent_executes_then_returns_final_answer():
    from src.core.sub_agent import SubAgent, SubAgentTask

    responses = iter([
        '{"tool": "read_file", "inputs": {"path": "a.py"}}',
        "The file contains a greeting.",
    ])

    class FakeLLM:
        def chat(self, messages, **kwargs):
            return next(responses)

    class FakeRegistry:
        TOOL_DESCRIPTIONS = {"read_file": "Read a file"}

        def __init__(self):
            self.calls = []

        def execute(self, name, inputs):
            self.calls.append((name, inputs))
            return {"success": True, "content": "hello"}

    agent = SubAgent(FakeLLM(), ".", SubAgentTask("Inspect a.py", tools=["read_file"]))
    agent.registry = FakeRegistry()
    result = agent.run()
    assert result.success is True
    assert result.response == "The file contains a greeting."
    assert agent.registry.calls == [("read_file", {"path": "a.py"})]


# ── web search ────────────────────────────────────────────────────────────

def test_web_search_rejects_unknown_source():
    from src.tools.web_search import WebSearchTool

    tool = WebSearchTool()
    assert tool.validate({"query": "x", "source": "google"}) is False
    assert tool.validate({"query": "python", "source": "brave"}) is True
    assert tool.validate({"query": ""}) is False


def test_web_search_reports_provider_failure_not_empty_results(monkeypatch, tmp_path):
    from src.tools import web_search

    def fail(*args, **kwargs):
        raise web_search.SearchError("offline", "No internet connection.")

    monkeypatch.setattr(web_search, "_duckduckgo", fail)
    tool = web_search.WebSearchTool(
        settings={"web_search_provider": "duckduckgo"},
        cache=web_search.SearchCache(tmp_path / "cache.json"),
    )
    result = tool.execute(None, {"query": "python", "source": "duckduckgo"})
    assert result["success"] is False
    assert result["error_code"] == "offline"
    assert "internet" in result["message"].lower()


def test_web_search_parses_real_duckduckgo_markup(monkeypatch, tmp_path):
    from src.tools import web_search

    markup = """
    <div class="result">
      <h2><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fpage">Example title</a></h2>
      <a class="result__snippet">A useful snippet about Python.</a>
    </div>
    """

    class Response:
        status_code = 200
        text = markup

    monkeypatch.setattr(web_search.requests, "get", lambda *a, **k: Response())
    results, meta = web_search._duckduckgo("python", 5, 1)
    assert results[0].url == "https://example.com/page"
    assert results[0].title == "Example title"
    assert "useful snippet" in results[0].snippet.lower()
    assert meta["provider"] == "duckduckgo-html"


# ── model catalogue + downloads ───────────────────────────────────────────

def test_catalog_normalises_gguf_metadata_and_uncensored_evidence():
    from src.core.model_catalog import normalize_model

    model = normalize_model({
        "id": "acme/Model-7B-GGUF",
        "tags": ["gguf", "uncensored", "license:apache-2.0"],
        "downloads": 42,
        "siblings": [
            {"rfilename": "model-Q4_K_M.gguf", "size": 4_000_000_000,
             "lfs": {"sha256": "b" * 64}},
            {"rfilename": "README.md", "size": 10},
        ],
    })
    data = model.to_dict()
    assert data["gguf"] is True
    assert data["uncensored_label"]
    assert data["license"] == "apache-2.0"
    assert data["files"][0]["quant"] == "Q4_K_M"
    assert data["files"][0]["size_mib"] > 3000


def test_catalog_search_uses_registry_metadata():
    from src.core.model_catalog import ModelCatalog

    class Session:
        def get(self, url, params=None, timeout=None, headers=None):
            class Response:
                status_code = 200
                def json(self):
                    return [{
                        "id": "acme/tiny-gguf",
                        "tags": ["gguf"],
                        "siblings": [{"rfilename": "tiny.gguf", "size": 1024}],
                    }]
            return Response()

    result = ModelCatalog(session=Session()).search("tiny")
    assert result["success"] is True
    assert result["results"][0]["id"] == "acme/tiny-gguf"


def test_download_plan_is_checked_before_transfer(tmp_path):
    from src.core.model_download import build_plan, model_directory

    plan = build_plan("acme/model", [
        {"path": "model-Q4_K_M.gguf", "size": 1024},
        {"path": "README.md", "size": 10},
    ], base=tmp_path / "models")
    assert len(plan.files) == 1
    assert plan.total_bytes == 1024
    assert plan.fits is True
    assert model_directory("acme/model", tmp_path / "models") == tmp_path / "models" / "acme" / "model"


def test_download_refuses_repository_without_gguf(monkeypatch, tmp_path):
    from src.core import model_download

    class Catalog:
        def details(self, model_id, token=""):
            return {"model": {"id": model_id, "files": [{"path": "model.safetensors"}]}}

    result = model_download.download_model(
        "acme/not-gguf", base=tmp_path, catalog=Catalog())
    assert result["success"] is False
    assert result["error_code"] == "no_gguf"


# ── Coach ─────────────────────────────────────────────────────────────────

def test_coach_records_human_decision_without_erasing_verdict(tmp_path):
    from src.core.coach import Coach, CoachReviewStore

    store = CoachReviewStore(tmp_path / "reviews.json")
    coach = Coach(store)
    review = coach.review(request="do work", changes=[], artifacts=[], tool_results=[])
    assert review["verdict"] == "review"
    decided = coach.decide("accepted", "Looks right", review_id=review["id"])
    assert decided["success"] is True
    stored = store.latest()
    assert stored["human_decision"] == "accepted"
    assert stored["human_note"] == "Looks right"
    assert stored["verdict"] == "review"
    assert coach.decide("nonsense")["success"] is False


# ── hardware ──────────────────────────────────────────────────────────────

def test_hardware_report_keeps_unknown_values_unknown():
    from src.core.hardware import detect_hardware

    report = detect_hardware()
    assert set(report) >= {"os", "cpu", "ram", "gpus", "storage", "runtime"}
    assert report["runtime"]["cpu"] is True
    assert "total_mib" in report["ram"]


# ── GUI streaming ─────────────────────────────────────────────────────────

def test_ai_worker_streams_tokens_in_build_mode():
    from src.gui.main import AIWorker

    class FakeAgent:
        work_mode = "Build"

        def run_stream(self, request, on_token=None, on_activity=None, on_thinking=None):
            on_token("hello ")
            on_token("world")
            return {"success": True, "response": "hello world"}

    worker = AIWorker(FakeAgent(), "build it", stream_enabled=True)
    tokens = []
    worker.token.connect(tokens.append)
    worker.run()
    assert "".join(tokens) == "hello world"

# ── Uncensored work mode ──────────────────────────────────────────────────

def test_uncensored_is_a_real_fifth_mode_with_approval():
    from src.core.interaction import (
        VALID_WORK_MODES, normalize_mode, can_modify, requires_approval,
    )
    assert "Uncensored" in VALID_WORK_MODES
    assert normalize_mode("uncensored") == "Uncensored"
    assert can_modify("Uncensored") is True
    assert can_modify("Ask") is False
    assert requires_approval("Uncensored") is True
    assert requires_approval("Plan") is False


def test_mode_switch_tool_offers_uncensored_and_requires_approval():
    from src.tools.request_mode_switch_tool import RequestModeSwitchTool

    tool = RequestModeSwitchTool()
    assert tool.validate({"mode": "Uncensored"}) is True
    result = tool.execute(None, {"mode": "uncensored"})
    assert result["success"] is True
    assert result["mode"] == "Uncensored"
    assert result["requires_approval"] is True
    assert "Uncensored" in tool.execute(None, {"mode": "bogus"})["available_modes"]


def test_uncensored_agent_can_write_files(tmp_path):
    from unittest.mock import Mock
    from src.core.agent import Agent

    agent = Agent(Mock(), "talven", str(tmp_path), work_mode="Uncensored")
    assert agent.work_mode == "Uncensored"
    assert agent.full_capability is True
    result = agent.execute_tool("write_file", {"path": "u.py", "content": "print(1)\n"})
    assert result["success"] is True
    assert (tmp_path / "u.py").exists()


def test_uncensored_prompt_is_defined_and_direct(tmp_path):
    from unittest.mock import Mock
    from src.core.agent import Agent

    agent = Agent(Mock(), "talven", str(tmp_path), work_mode="Uncensored")
    messages = agent._build_messages("Summarise this topic briefly", {})
    system = messages[0]["content"]
    assert "UNCENSORED" in system
    assert "blanket refusals" in system


def test_uncensored_run_control_and_os_treat_it_as_full_capability():
    from src.core.run_control import draft_run_control
    from src.core.operating_system import OperatingSystem

    control = draft_run_control("fix the parser", "Uncensored")
    assert control["work_mode"] == "Uncensored"
    assert any("implementation" in step.lower() for step in control["steps"])
    assert any("output file exists" in item for item in control["definition_of_done"])

    os_ = OperatingSystem()
    assert os_.preflight("write_file", {"path": "x", "content": "y"}, "Uncensored") is None
    assert os_.classify("fix the parser", "Uncensored") == "BUILD"
    assert os_.classify("explain the parser", "Uncensored") == "CONVERSE"
