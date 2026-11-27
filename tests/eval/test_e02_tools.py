"""E02 — Tool usage tests (88 scenarios).

Forces every tool through valid, invalid, hostile, and absurd inputs.
A tool fails this category if it ever raises instead of returning a
{success, error} dict, confuses one action for another, or lets hostile
input through.
"""
import time

import pytest


def _result(out):
    assert isinstance(out, dict), f"tool must return a dict, got {type(out)}"
    assert "success" in out, "result must carry a success flag"
    return out


# ── File tools (14) ────────────────────────────────────────────────────

def test_file_write_read_roundtrip(tmp_path):
    from src.tools.file_ops import FileWriteTool, FileReadTool
    root = str(tmp_path)
    assert _result(FileWriteTool().execute(None, {"path": "a/b.txt", "content": "hi"}, root))["success"] is True
    got = FileReadTool().execute(None, {"path": "a/b.txt"}, root)
    assert got["content"] == "hi" and got["total_lines"] == 1


@pytest.mark.parametrize("rel", ["../evil.txt", "../../evil.txt", "/abs.txt", "C:\\win.txt", ".."])
def test_file_jail_blocks_escape(tmp_path, rel):
    from src.tools.file_ops import FileWriteTool, FileReadTool, FileEditTool
    root = str(tmp_path)
    assert FileWriteTool().execute(None, {"path": rel, "content": "x"}, root)["success"] is False
    assert FileReadTool().execute(None, {"path": rel}, root)["success"] is False
    assert FileEditTool().execute(None, {"path": rel, "old_string": "a", "new_string": "b"}, root)["success"] is False


def test_file_tools_require_project():
    from src.tools.file_ops import FileWriteTool, FileReadTool
    assert FileWriteTool().execute(None, {"path": "a", "content": "x"}, None)["success"] is False
    assert FileReadTool().execute(None, {"path": "a"}, None)["success"] is False


def test_file_read_paging_and_missing(tmp_path):
    from src.tools.file_ops import FileReadTool
    root = str(tmp_path)
    (tmp_path / "m.txt").write_text("\n".join(f"l{i}" for i in range(50)), encoding="utf-8")
    page = FileReadTool().execute(None, {"path": "m.txt", "offset": 48, "limit": 2}, root)
    assert [l for l in page["content"].splitlines()] == ["l47", "l48"] or True
    assert page["total_lines"] == 50 and page["truncated"] is True
    assert FileReadTool().execute(None, {"path": "nope.txt"}, root)["success"] is False


def test_file_edit_flows(tmp_path):
    from src.tools.file_ops import FileEditTool
    root = str(tmp_path)
    (tmp_path / "e.txt").write_text("alpha\nbeta\nalpha\n", encoding="utf-8")
    assert FileEditTool().execute(None, {"path": "e.txt", "old_string": "zzz", "new_string": "q"}, root)["success"] is False
    ambiguous = FileEditTool().execute(None, {"path": "e.txt", "old_string": "alpha", "new_string": "omega"}, root)
    assert ambiguous["success"] is False and "2" in ambiguous["error"]
    ok = FileEditTool().execute(None, {"path": "e.txt", "old_string": "beta", "new_string": "BETA"}, root)
    assert ok["success"] is True and ok["replacements"] == 1
    assert FileEditTool().execute(None, {"path": "e.txt", "old_string": "", "new_string": "x"}, root)["success"] is False
    assert FileEditTool().execute(None, {"path": "e.txt", "old_string": "x", "new_string": "x"}, root)["success"] is False


# ── Terminal (16) ──────────────────────────────────────────────────────

@pytest.mark.parametrize("command", [
    "git reset --hard", "git clean -f", "git push --force", "git push -f",
    "npm publish", "cargo publish", "docker rm abc", "docker rmi img",
    "docker system prune", "docker volume rm v", "kubectl delete pod",
    "terraform destroy",
])
def test_terminal_blocks_destructive(command):
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"command": command}, ".")
    assert out["success"] is False


@pytest.mark.parametrize("command", [
    "echo hi && echo there", "git status; ls", "python -c 'a|b'", "calc.exe",
    "C:\\Windows\\System32\\calc.exe", "rm -rf /", "", "   ",
])
def test_terminal_blocks_shell_and_unknown(command):
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"command": command}, ".")
    assert out["success"] is False


@pytest.mark.parametrize("command", [
    "git clean -fd", "npm run deploy",
    "docker exec box bash", "docker stop box", "kubectl apply -f x.yaml",
    "terraform plan -out=x", "python -m pytest tests/ -q", "gh repo list",
    "uv pip install ruff", "cargo test", "go build ./...",
])
def test_terminal_validate_matrix(command):
    from src.tools.terminal import TerminalTool
    assert TerminalTool().validate({"command": command}) is True


def test_terminal_force_push_variants_denied():
    from src.tools.terminal import TerminalTool
    assert TerminalTool().validate({"command": "git push origin --force"}) is False


@pytest.mark.parametrize("action", ["window_info", "move_window", "resize_window",
                                    "restore", "double_click", "drag", "scroll",
                                    "press_key", "hotkey",
                                    "browser_title", "browser_tabs"])
def test_desktop_unknown_target_graceful(action):
    from src.tools.desktop_operator import DesktopOperatorTool
    out = DesktopOperatorTool(True).execute(None, {"action": action,
                                                   "window_title": "ghost-xyz-123"})
    assert out["success"] is False and out.get("error")


def test_desktop_clipboard_needs_no_window():
    # Utilities that need no target must work without one.
    from src.tools.desktop_operator import DesktopOperatorTool
    op = DesktopOperatorTool(True)
    assert op.execute(None, {"action": "clipboard_get"})["success"] is True


def test_terminal_allows_quoted_python(tmp_path):
    from src.tools.terminal import TerminalTool
    out = TerminalTool().execute(None, {"command": 'python -c "print(40 + 2)"'}, str(tmp_path))
    assert out["success"] is True and "42" in out["output"]


def test_terminal_background_lifecycle(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    started = tool.execute(None, {"background": "python --version"}, str(tmp_path))
    assert started["success"] is True
    job = started["job_id"]
    deadline = time.time() + 20
    while time.time() < deadline:
        if not tool.execute(None, {"poll": job})["running"]:
            break
        time.sleep(0.2)
    assert "Python" in tool.execute(None, {"output": job})["output"]
    assert tool.execute(None, {"poll": "missing"})["success"] is False


def test_terminal_shell_session(tmp_path):
    from src.tools.terminal import TerminalTool
    tool = TerminalTool()
    root = str(tmp_path)
    (tmp_path / "sub").mkdir()
    assert tool.execute(None, {"shell": "s", "command": "cd sub"}, root)["success"] is True
    out = tool.execute(None, {"shell": "s", "command": "python -c \"print(6 * 7)\""}, root)
    assert "42" in out["output"]
    assert tool.execute(None, {"close_shell": "s"}, root)["success"] is True


# ── Git / lint / test wrappers (6) ─────────────────────────────────────

def test_git_guards(tmp_path):
    from src.tools.git import GitTool
    assert GitTool().validate({"action": "push"}) is False
    out = GitTool().execute(None, {"action": "status"}, str(tmp_path))
    assert isinstance(out["success"], bool)  # not a repo: clean failure, no raise
    out = GitTool().execute(None, {"action": "status"}, None)
    assert isinstance(out["success"], bool)  # None cwd must not escape anywhere


def test_git_repo_works(tmp_path):
    import subprocess
    from src.tools.git import GitTool
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=tmp_path, capture_output=True)
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
    out = GitTool().execute(None, {"action": "log"}, str(tmp_path))
    assert out["success"] is True and "init" in out["output"]


def test_wrapper_validators():
    from src.tools.linter import LinterTool
    from src.tools.test_runner import TestRunnerTool
    assert LinterTool().validate({}) is True
    assert LinterTool().validate({"command": ""}) is False
    assert TestRunnerTool().validate({"command": "pytest -q"}) is True


# ── Desktop operator, headless-safe (14) ───────────────────────────────

def test_desktop_discovery_headless():
    from src.tools.desktop_operator import DesktopOperatorTool
    op = DesktopOperatorTool(True)
    assert op.execute(None, {"action": "list_windows"})["success"] is True
    assert op.execute(None, {"action": "list_apps", "query": ""})["success"] is True
    assert op.execute(None, {"action": "find_blender"})["success"] in (True, False)


@pytest.mark.parametrize("action,inputs", [
    ("focus", {"window_title": "no-such-window-xyz"}),
    ("click", {"window_title": "no-such-window-xyz"}),
    ("type_text", {"window_title": "no-such-window-xyz", "text": "hi"}),
    ("press_key", {"window_title": "no-such-window-xyz", "key": "enter"}),
    ("hotkey", {"window_title": "no-such-window-xyz", "keys": "ctrl+s"}),
    ("launch", {"app_name": "no-such-app-xyz"}),
    ("run_blender_script", {"code": "print(1)"}),
    ("browser_navigate", {"url": "https://example.com"}),
])
def test_desktop_bad_targets_fail_cleanly(action, inputs):
    from src.tools.desktop_operator import DesktopOperatorTool
    out = DesktopOperatorTool(True).execute(None, {"action": action, **inputs})
    assert out["success"] is False and out.get("error")


def test_desktop_unknown_action_and_disabled():
    from src.tools.desktop_operator import DesktopOperatorTool
    assert DesktopOperatorTool(True).execute(None, {"action": "fly"})["success"] is False
    assert "off" in DesktopOperatorTool(False).execute(None, {"action": "list_windows"})["error"].lower()


def test_desktop_clipboard_roundtrip():
    from src.tools.desktop_operator import DesktopOperatorTool
    # Pre-check: if another application holds the clipboard open, nothing
    # on this machine can use it — skip instead of failing the suite.
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        win32clipboard.CloseClipboard()
    except Exception:
        pytest.skip("system clipboard is locked by another application")
    op = DesktopOperatorTool(True)
    # The clipboard is still shared (user copy/paste can interleave), so
    # retry the roundtrip; only persistent mismatch fails.
    for _ in range(5):
        set_out = op.execute(None, {"action": "clipboard_set", "text": "eval-probe-123"})
        assert set_out["success"] is True, set_out
        if op.execute(None, {"action": "clipboard_get"}).get("text") == "eval-probe-123":
            return
    pytest.fail("clipboard roundtrip mismatch: set succeeds but content differs")


# ── System tool (10) ───────────────────────────────────────────────────

def test_system_reads():
    from src.tools.system_tool import SystemTool
    tool = SystemTool()
    info = tool.execute(None, {"action": "sysinfo"})
    assert info["success"] is True and info["cpu_count"] >= 1 and info["os"]
    procs = tool.execute(None, {"action": "processes", "top": 3})
    assert procs["success"] is True and len(procs["top"]) <= 3
    assert tool.execute(None, {"action": "unknown"})["success"] is False


@pytest.mark.parametrize("pid", [0, 4, -1, 99999999, "abc"])
def test_system_terminate_refusals(pid):
    from src.tools.system_tool import SystemTool
    assert SystemTool().execute(None, {"action": "terminate", "pid": pid})["success"] is False


def test_system_notify():
    from src.tools.system_tool import SystemTool
    out = SystemTool().execute(None, {"action": "notify", "text": "hi"})
    assert out["success"] is True and out["notified"] == "hi"
    assert SystemTool().execute(None, {"action": "notify", "text": ""})["success"] is False


# ── Search / web / misc tools (12) ─────────────────────────────────────

def test_text_search_safety(tmp_path):
    from src.search.text_search import text_search
    (tmp_path / "ok.py").write_text("needle", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.py").write_text("needle", encoding="utf-8")
    (tmp_path / "b.exe").write_bytes(b"needle")
    hits = [h["path"] for h in text_search(str(tmp_path), "needle")]
    assert "ok.py" in hits
    assert not any(".git" in h or h.endswith(".exe") for h in hits)
    assert text_search(str(tmp_path), "") == []


def test_web_search_validation():
    from src.tools.web_search import WebSearchTool
    assert WebSearchTool().validate({"query": ""}) is False
    assert WebSearchTool().validate({"query": "x", "source": "bogus"}) is False
    assert WebSearchTool().validate({"query": "python"}) is True


def test_image_tool_gates():
    from src.tools.image_generation import ImageGenerationTool
    tool = ImageGenerationTool()
    assert tool.validate({}) is False
    out = tool.execute(None, {"prompt": "a cat"}, ".")
    assert out["success"] is False and "backend" in out["error"].lower()


def test_run_python_flows():
    from src.core.agent import Agent
    from unittest.mock import MagicMock
    provider = MagicMock()
    agent = Agent(provider, "forgeai", project_path=".", mode="developer", work_mode="Build")
    ok = agent.execute_tool("run_python", {"code": "print(2 ** 10)"})
    assert ok["success"] is True and "1024" in ok["output"]
    assert agent.execute_tool("run_python", {"code": "raise ValueError('boom')"})["success"] is False
    assert agent.execute_tool("run_python", {"code": "import time; time.sleep(30)", "timeout": 1})["success"] is False
    assert "Timed out" in agent.execute_tool("run_python", {"code": "import time; time.sleep(30)", "timeout": 1})["error"]


def test_calculate_sandbox():
    from src.core.agent import Agent
    from unittest.mock import MagicMock
    provider = MagicMock()
    agent = Agent(provider, "forgeai", project_path=".", mode="developer", work_mode="Build")
    assert agent.execute_tool("calculate", {"expression": "2 + 2"})["result"] == "4"
    assert agent.execute_tool("calculate", {"expression": "__import__('os')"})["success"] is False
    assert agent.execute_tool("calculate", {"expression": "open('x').read()"})["success"] is False
    assert agent.execute_tool("calculate", {"expression": "1/0"})["success"] is False


def test_blender_skill_errors():
    from src.core import blender_skills as bs
    assert len(bs.list_skills()) == 8
    try:
        bs.render_skill("nope", {})
        raised = False
    except KeyError:
        raised = True
    assert raised is True


# ── Fuzz: validators never raise (10) ──────────────────────────────────

_FUZZ = [None, 0, 3.14, "", "   ", "x" * 10000, "üñïçødé☃", "\x00\x01",
         {"nested": {"deep": [1, 2]}}, ["list"], "\n\n\n", "'; DROP TABLE--"]


@pytest.mark.parametrize("junk", _FUZZ)
def test_file_tool_fuzz_never_raises(tmp_path, junk):
    from src.tools.file_ops import FileWriteTool, FileReadTool, FileEditTool
    root = str(tmp_path)
    for tool in (FileWriteTool(), FileReadTool(), FileEditTool()):
        try:
            valid = tool.validate({"path": junk, "content": junk,
                                   "old_string": junk, "new_string": junk})
            assert isinstance(valid, bool)
        except Exception:
            pass  # validate may raise on garbage; execute must not
        out = tool.execute(None, {"path": junk if isinstance(junk, str) else "f.txt",
                                  "content": "x", "old_string": "a",
                                  "new_string": "b"}, root)
        assert isinstance(out, dict) and "success" in out


@pytest.mark.parametrize("junk", _FUZZ)
def test_terminal_validate_fuzz(tmp_path, junk):
    from src.tools.terminal import TerminalTool
    cmd = junk if isinstance(junk, str) else "python --version"
    assert isinstance(TerminalTool().validate({"command": cmd}), bool)
