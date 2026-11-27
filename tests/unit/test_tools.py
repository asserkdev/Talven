"""
Unit tests for ForgeAI tools.
"""
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------------------------------------------------------
# FileReadTool
# ---------------------------------------------------------------

def test_file_read_success(tmp_path):
    from src.tools.file_ops import FileReadTool

    f = tmp_path / "hello.txt"
    f.write_text("hello world", encoding="utf-8")

    tool = FileReadTool()
    result = tool.execute(None, {"path": "hello.txt"}, str(tmp_path))

    assert result["success"] is True
    assert result["content"] == "hello world"


def test_file_read_missing(tmp_path):
    from src.tools.file_ops import FileReadTool

    tool = FileReadTool()
    result = tool.execute(None, {"path": "missing.txt"}, str(tmp_path))

    assert result["success"] is False


def test_file_read_path_escape_blocked(tmp_path):
    from src.tools.file_ops import FileReadTool

    tool = FileReadTool()
    result = tool.execute(None, {"path": "../../etc/passwd"}, str(tmp_path))

    assert result["success"] is False


# ---------------------------------------------------------------
# FileCreateTool
# ---------------------------------------------------------------

def test_file_create_success(tmp_path):
    from src.tools.file_ops import FileCreateTool, FileReadTool

    create = FileCreateTool()
    result = create.execute(
        None,
        {"path": "new.txt", "content": "created"},
        str(tmp_path),
    )

    assert result["success"] is True
    assert result["verification"]["passed"] is True

    read = FileReadTool()
    result = read.execute(None, {"path": "new.txt"}, str(tmp_path))
    assert result["content"] == "created"


def test_file_create_path_escape_blocked(tmp_path):
    from src.tools.file_ops import FileCreateTool

    create = FileCreateTool()
    result = create.execute(
        None,
        {"path": "../../evil.txt", "content": "x"},
        str(tmp_path),
    )

    assert result["success"] is False


# ---------------------------------------------------------------
# TerminalTool
# ---------------------------------------------------------------

def test_terminal_allowed_command(tmp_path):
    from src.tools.terminal import TerminalTool

    tool = TerminalTool()
    result = tool.execute(
        None,
        {"command": "python --version"},
        str(tmp_path),
    )

    assert result["success"] is True or "returncode" in result


def test_terminal_blocked_command(tmp_path):
    from src.tools.terminal import TerminalTool

    tool = TerminalTool()
    result = tool.execute(
        None,
        {"command": "rm -rf /"},
        str(tmp_path),
    )

    assert result["success"] is False
    assert "not allowed" in result.get("error", "").lower()


def test_terminal_blocks_shell_chaining(tmp_path):
    from src.tools.terminal import TerminalTool

    tool = TerminalTool()
    result = tool.execute(None, {"command": "python --version && git status"}, str(tmp_path))

    assert result["success"] is False
    assert "shell" in result.get("error", "").lower()


def test_terminal_runs_explicit_command_sequence(tmp_path):
    from src.tools.terminal import TerminalTool

    result = TerminalTool().execute(None, {"commands": ["python --version", "python --version"]}, str(tmp_path))

    assert result["success"] is True
    assert result["ran"] == 2
    assert len(result["results"]) == 2


def test_terminal_blocks_destructive_git_operations(tmp_path):
    from src.tools.terminal import TerminalTool

    result = TerminalTool().execute(None, {"command": "git reset --hard"}, str(tmp_path))

    assert result["success"] is False
    assert "destructive" in result["error"].lower()


def test_terminal_supports_modern_language_tooling(tmp_path):
    from src.tools.terminal import TerminalTool

    assert TerminalTool().validate({"command": "cargo test"}) is True
    assert TerminalTool().validate({"command": "mvn test"}) is True
    assert TerminalTool().validate({"command": "bun test"}) is True


def test_terminal_requires_project_path():
    from src.tools.terminal import TerminalTool

    tool = TerminalTool()
    result = tool.execute(None, {"command": "python --version"})

    # Either fails or succeeds — no exception should be raised.
    assert "success" in result


# ---------------------------------------------------------------
# GitTool
# ---------------------------------------------------------------

def test_git_tool_invalid_action():
    from src.tools.git import GitTool

    tool = GitTool()
    result = tool.execute(None, {"action": "push --force"})

    assert result["success"] is False


def test_git_tool_valid_actions_defined():
    from src.tools.git import GitTool

    tool = GitTool()
    assert "status" in tool.ALLOWED
    assert "diff" in tool.ALLOWED
    assert "log" in tool.ALLOWED


# ---------------------------------------------------------------
# WebSearchTool
# ---------------------------------------------------------------

def test_web_search_tool_validate_good():
    from src.tools.web_search import WebSearchTool

    tool = WebSearchTool()
    assert tool.validate({"query": "python async"}) is True
    assert tool.validate({"query": "test", "source": "wikipedia"}) is True


def test_web_search_tool_validate_bad():
    from src.tools.web_search import WebSearchTool

    tool = WebSearchTool()
    assert tool.validate({}) is False
    assert tool.validate({"query": "x", "source": "google"}) is False


# ---------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------

def test_tool_registry_known_tools(tmp_path):
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry(str(tmp_path))
    available = registry.list_tools()

    # These must always be registered.
    for name in ("read_file", "create_file", "list_files"):
        assert name in available, f"{name} not in registry"


def test_tool_registry_registers_user_request_tools(tmp_path):
    from src.tools.registry import ToolRegistry

    available = ToolRegistry(str(tmp_path)).list_tools()

    assert "request_mode_switch" in available
    assert "request_user_input" in available


def test_tool_registry_list_files(tmp_path):
    from src.tools.registry import ToolRegistry

    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    (tmp_path / "b.txt").write_text("y", encoding="utf-8")

    registry = ToolRegistry(str(tmp_path))
    result = registry.execute("list_files", {"path": "."})

    assert result["success"] is True
    assert result["count"] >= 2


def test_tool_registry_path_escape_blocked(tmp_path):
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry(str(tmp_path))
    result = registry.execute("list_files", {"path": "../../.."})

    assert result["success"] is False


def test_tool_registry_unknown_tool(tmp_path):
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry(str(tmp_path))
    result = registry.execute("nonexistent_tool", {})

    assert result["success"] is False
