"""
Tests for new ForgeAI systems:
- Sub-agent spawner
- LLM tool selector
- Working memory
- Code analysis
"""
import sys, os, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ── Working Memory ────────────────────────────────────────────────────────────

def test_working_memory_basic():
    from src.core.working_memory import WorkingMemory
    wm = WorkingMemory()
    assert wm.is_empty()
    wm.think("step 1")
    wm.note("found bug in auth.py")
    assert len(wm) == 2
    fmt = wm.format()
    assert "step 1" in fmt
    assert "found bug" in fmt


def test_working_memory_clear():
    from src.core.working_memory import WorkingMemory
    wm = WorkingMemory()
    wm.think("temporary")
    wm.clear("new task")
    assert wm.is_empty()


def test_working_memory_absorb_test_runner():
    from src.core.working_memory import WorkingMemory
    wm = WorkingMemory()
    result = {
        "success": True,
        "output": "test_foo.py::test_bar PASSED\n5 passed in 1.2s",
        "returncode": 0,
    }
    wm.absorb_tool_result("test_runner", result)
    assert len(wm) == 1
    assert "passed" in wm.format().lower()


def test_working_memory_absorb_failure():
    from src.core.working_memory import WorkingMemory
    wm = WorkingMemory()
    wm.absorb_tool_result("terminal", {"success": False, "error": "command not found"})
    assert "error" in wm.format().lower() or "failed" in wm.format().lower()


def test_working_memory_max_entries():
    from src.core.working_memory import WorkingMemory
    wm = WorkingMemory()
    wm.MAX_ENTRIES = 5
    for i in range(10):
        wm.think(f"thought {i}")
    assert len(wm) <= 5


# ── LLM Tool Selector ─────────────────────────────────────────────────────────

def test_tool_selector_parse_valid_json():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = '[{"tool": "list_files", "inputs": {"path": "."}}]'

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["list_files", "read_file", "git"],
        tool_descriptions={"list_files": "list files"},
    )
    plan = sel.select("show me the files")
    assert len(plan) == 1
    assert plan[0]["tool"] == "list_files"


def test_tool_selector_rejects_unknown_tool():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = '[{"tool": "rm_rf", "inputs": {}}]'

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["list_files"],
        tool_descriptions={},
    )
    plan = sel.select("delete everything")
    assert plan == []


def test_tool_selector_rejects_malformed_known_tool():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = '[{"tool": "read_file", "inputs": {}}]'

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["read_file"],
        tool_descriptions={},
    )

    assert sel.select("read a file") == []


def test_tool_selector_empty_plan():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = '[]'

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["list_files"],
        tool_descriptions={},
    )
    plan = sel.select("hi")
    assert plan == []


def test_tool_selector_fallback_on_llm_failure():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.side_effect = RuntimeError("network error")

    fallback_called = []
    def fallback(request):
        fallback_called.append(request)
        return [{"tool": "git", "inputs": {"action": "status"}}]

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["git"],
        tool_descriptions={},
        fallback_fn=fallback,
    )
    plan = sel.select("git status")
    assert len(fallback_called) == 1
    assert plan[0]["tool"] == "git"


def test_tool_selector_handles_qwen3_think_tags():
    from src.core.tool_selector import LLMToolSelector
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = (
        '<think>I should list files</think>'
        '[{"tool": "list_files", "inputs": {"path": "."}}]'
    )

    sel = LLMToolSelector(
        llm_provider=prov,
        available_tools=["list_files"],
        tool_descriptions={},
    )
    plan = sel.select("what files exist")
    assert len(plan) == 1
    assert plan[0]["tool"] == "list_files"


# ── Sub-agent system ──────────────────────────────────────────────────────────

def test_sub_agent_task_runs(tmp_path):
    from src.core.sub_agent import SubAgent, SubAgentTask
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = "The git status shows no changes."

    task = SubAgentTask(goal="Check git status", tools=["git"])
    agent = SubAgent(
        llm_provider=prov,
        project_path=str(tmp_path),
        task=task,
    )
    result = agent.run()
    assert result.goal == "Check git status"
    assert isinstance(result.success, bool)
    assert isinstance(result.response, str)
    assert result.duration_seconds >= 0


def test_sub_agent_spawner_parallel(tmp_path):
    from src.core.sub_agent import SubAgentSpawner, SubAgentTask
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = "Done."

    spawner = SubAgentSpawner(prov, str(tmp_path))
    tasks = [
        SubAgentTask(goal="Task A"),
        SubAgentTask(goal="Task B"),
    ]
    results = spawner.run_parallel(tasks, timeout=30)
    assert len(results) == 2
    assert results[0].goal == "Task A"
    assert results[1].goal == "Task B"


def test_sub_agent_spawner_format_results(tmp_path):
    from src.core.sub_agent import SubAgentSpawner, SubAgentTask, SubAgentResult
    from unittest.mock import MagicMock

    prov = MagicMock()
    prov.chat.return_value = "Found 3 issues."

    spawner = SubAgentSpawner(prov, str(tmp_path))
    results = [
        SubAgentResult(goal="Analyze code", success=True, response="Looks good"),
        SubAgentResult(goal="Check tests", success=False, response="", error="timeout"),
    ]
    formatted = spawner.format_results(results)
    assert "Analyze code" in formatted
    assert "Check tests" in formatted
    assert "FAILED" in formatted


# ── Code Analysis ─────────────────────────────────────────────────────────────

def test_code_analysis_find_definition(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool

    (tmp_path / "auth.py").write_text(
        "class UserAuth:\n    def login(self): pass\n\ndef check_token(t): return True\n",
        encoding="utf-8",
    )
    tool = CodeAnalysisTool(str(tmp_path))
    result = tool.find_definition({"symbol": "UserAuth"})
    assert result["success"]
    assert result["count"] >= 1
    assert any("UserAuth" in d["content"] for d in result["definitions"])


def test_code_analysis_find_usages(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool

    (tmp_path / "main.py").write_text(
        "from auth import UserAuth\nauth = UserAuth()\nauth.login()\n",
        encoding="utf-8",
    )
    tool = CodeAnalysisTool(str(tmp_path))
    result = tool.find_usages({"symbol": "UserAuth"})
    assert result["success"]
    assert result["count"] >= 1


def test_code_analysis_get_file_structure(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool

    (tmp_path / "models.py").write_text(
        "import os\n\nclass User:\n    def save(self): pass\n    def delete(self): pass\n\ndef get_user(id): return None\n",
        encoding="utf-8",
    )
    tool = CodeAnalysisTool(str(tmp_path))
    result = tool.get_file_structure({"path": "models.py"})
    assert result["success"]
    assert result["lines"] >= 1
    assert any(c["name"] == "User" for c in result["classes"])
    assert any(f["name"] == "get_user" for f in result["functions"])
    assert "os" in result["imports"]


def test_code_analysis_missing_file(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool

    tool = CodeAnalysisTool(str(tmp_path))
    result = tool.get_file_structure({"path": "nonexistent.py"})
    assert result["success"] is False


def test_code_analysis_path_escape_blocked(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool

    tool = CodeAnalysisTool(str(tmp_path))
    result = tool.get_file_structure({"path": "../../etc/passwd"})
    assert result["success"] is False
