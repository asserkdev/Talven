"""
Talven Autonomous Execution Engine

Solves the core problem: small LLMs write code in chat instead of calling tools.

Solution:
1. The LLM is prompted to wrap file content in XML action tags
2. After every response, this engine parses those tags and executes them
3. Code blocks with obvious filenames are also auto-saved
4. The agent gets a feedback loop: files written, tests run, errors shown

The LLM just needs to output tags like:
  <write_file path="src/auth.py">
  ...code...
  </write_file>

  <run_command>pytest tests/ -v</run_command>

  <create_dir>src/auth</create_dir>

This works reliably even with 4B models because it's just text formatting,
not a structured function-call protocol.
"""
from __future__ import annotations

import re
import pathlib
from typing import Callable, Dict, List, Optional, Tuple
from src.tools.terminal import TerminalTool
from src.core.outputs import OutputError, OutputStore, save_download_tags


# ─────────────────────────────────────────────────────────────────────────────
# Action tag parsers
# ─────────────────────────────────────────────────────────────────────────────

# Matches: <write_file path="some/path.py">...content...</write_file>
_WRITE_TAG = re.compile(
    r'<write_file\s+path=["\']([^"\']+)["\']>\s*(.*?)\s*</write_file>',
    re.DOTALL | re.IGNORECASE,
)

# Matches: <create_file path="some/path.py">...content...</create_file>
_CREATE_TAG = re.compile(
    r'<create_file\s+path=["\']([^"\']+)["\']>\s*(.*?)\s*</create_file>',
    re.DOTALL | re.IGNORECASE,
)

# Append is the companion to write_file for work that is larger than a single
# model response.  It deliberately has its own tag: models can resume a cut-off
# artifact without re-sending (or accidentally overwriting) the first chunk.
_APPEND_TAG = re.compile(
    r'<append_file\s+path=["\']([^"\']+)["\']>\s*(.*?)\s*</append_file>',
    re.DOTALL | re.IGNORECASE,
)

# Matches: <run_command>pytest tests/ -v</run_command>
_CMD_TAG = re.compile(
    r'<run_command>(.*?)</run_command>',
    re.DOTALL | re.IGNORECASE,
)

# Matches: <create_dir>path/to/dir</create_dir>
_DIR_TAG = re.compile(
    r'<create_dir>(.*?)</create_dir>',
    re.DOTALL | re.IGNORECASE,
)

# Matches: <create_task>Task title here</create_task> or
# <create_task title="...">optional longer description</create_task>.
# Unlike file/command tags this creates a tracked Talven task so the
# model can plan visibly instead of only claiming to.
_TASK_TAG = re.compile(
    r'<create_task(?:\s+title=["\']([^"\']+)["\'])?\s*>(.*?)</create_task>',
    re.DOTALL | re.IGNORECASE,
)

# Matches code fences with a path hint in the comment or fence label:
# ```python  # src/auth.py
# or
# ```python  src/auth.py
_FENCE_WITH_PATH = re.compile(
    r'```(?:\w+)?\s*(?:#\s*)?([a-zA-Z0-9_./\\-]+\.[a-zA-Z0-9]{1,6})\s*\n(.*?)```',
    re.DOTALL,
)

# Matches fences where path is in an HTML comment above:
# <!-- src/auth.py -->
# ```python
_COMMENT_FENCE = re.compile(
    r'<!--\s*([a-zA-Z0-9_./\\-]+\.[a-zA-Z0-9]{1,6})\s*-->\s*\n```(?:\w+)?\n(.*?)```',
    re.DOTALL,
)

# ─────────────────────────────────────────────────────────────────────────────
# Execution engine
# ─────────────────────────────────────────────────────────────────────────────

class ExecutionResult:
    def __init__(self):
        self.files_written:  List[Tuple[str, int]] = []   # (path, size)
        self.commands_run:   List[Dict]             = []   # {cmd, rc, output}
        self.dirs_created:   List[str]              = []
        self.tasks_created:  List[str]              = []   # task titles
        self.outputs:        List[Dict]             = []   # verified downloadable artifacts
        self.errors:         List[str]              = []

    def any_action(self) -> bool:
        return bool(self.files_written or self.commands_run or self.dirs_created
                    or self.tasks_created or self.outputs)

    def summary(self) -> str:
        parts = []
        if self.files_written:
            names = ", ".join(f"`{p}`" for p, _ in self.files_written)
            parts.append(f"Written: {names}")
        if self.dirs_created:
            parts.append(f"Dirs created: {', '.join(self.dirs_created)}")
        if self.tasks_created:
            parts.append(f"Tasks created: {', '.join(self.tasks_created)}")
        if self.outputs:
            names = ", ".join(str(item.get("name", "output")) for item in self.outputs)
            parts.append(f"Downloadable outputs verified: {names}")
        if self.commands_run:
            for c in self.commands_run:
                rc = c.get("returncode", "?")
                parts.append(f"`{c['cmd']}` → exit {rc}")
                if c.get("output"):
                    parts.append(f"  Output: {c['output'][:300]}")
        if self.errors:
            for e in self.errors:
                parts.append(f"Error: {e}")
        return "\n".join(parts) if parts else "(no actions taken)"


def _safe_path(project_path: str, rel_path: str) -> Optional[pathlib.Path]:
    root = pathlib.Path(project_path).resolve()
    target = (root / rel_path.lstrip("/\\")).resolve()
    try:
        target.relative_to(root)
        return target
    except ValueError:
        return None


def _write_file(project_path: str, rel_path: str, content: str, result: ExecutionResult) -> None:
    target = _safe_path(project_path, rel_path)
    if target is None:
        result.errors.append(f"Path escapes project: {rel_path}")
        return
    try:
        # Filesystem safety: back up existing files before modification.
        try:
            from src.core.filesafety import BackupManager
            BackupManager().backup(target)
        except Exception:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        result.files_written.append((rel_path, len(content)))
    except Exception as e:
        result.errors.append(f"Write failed {rel_path}: {e}")


def _append_file(project_path: str, rel_path: str, content: str, result: ExecutionResult) -> None:
    target = _safe_path(project_path, rel_path)
    if target is None:
        result.errors.append(f"Path escapes project: {rel_path}")
        return
    try:
        # Back up once per file (first append); later appends are covered.
        try:
            from src.core.filesafety import BackupManager
            manager = BackupManager()
            if not manager.versions(target):
                manager.backup(target)
        except Exception:
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="") as handle:
            handle.write(content)
        result.files_written.append((rel_path, len(content)))
    except Exception as e:
        result.errors.append(f"Append failed {rel_path}: {e}")


def _run_command(project_path: str, cmd: str, result: ExecutionResult) -> None:
    if _run_tool_shim(project_path, cmd, result):
        # Inspection, not delivery: mark it so the agent's plan-only guard
        # does not mistake "I listed the files" for "I built something".
        for entry in result.commands_run:
            if entry.get("cmd") == cmd and "shim" not in entry:
                entry["shim"] = True
        return
    command_result = TerminalTool().execute(None, {"command": cmd, "timeout": 90}, project_path)
    if not command_result.get("success"):
        result.errors.append(command_result.get("error") or f"Command failed: {cmd}")
    result.commands_run.append({
        "cmd": cmd,
        "returncode": command_result.get("returncode"),
        "output": (command_result.get("output", "") + command_result.get("error", ""))[:2000],
    })


def _run_tool_shim(project_path: str, cmd: str, result: ExecutionResult) -> bool:
    """Small models often emit a *tool name* inside <run_command> (e.g.
    `<run_command>list_files</run_command>`) because the tool list is what
    they know. Instead of failing with 'not allowed', run the obvious
    read-only equivalent directly and record it as a completed command so
    validation and history stay truthful. Returns True when handled."""
    import re as _re
    match = _re.match(r"^\s*(list_files|read_file|search)\b\s*(.*)$", cmd,
                      re.DOTALL | re.IGNORECASE)
    if not match:
        return False
    name, rest = match.group(1).lower(), match.group(2).strip().strip("\"'")
    try:
        root = pathlib.Path(project_path).resolve()
        if name == "list_files":
            target = (root / rest) if rest else root
            target = target.resolve()
            try:
                target.relative_to(root)
            except ValueError:
                result.errors.append(f"Shim refused path escape: {rest}")
                return True
            names = sorted(str(p.relative_to(root)) for p in target.rglob("*")
                           if p.is_file())[:200]
            result.commands_run.append({
                "cmd": cmd, "returncode": 0,
                "output": f"{len(names)} file(s):\n" + "\n".join(names[:200]),
            })
            return True
        if name == "read_file":
            if not rest:
                result.errors.append("Shim needs a path: read_file <path>.")
                return True
            target = (root / rest).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                result.errors.append(f"Shim refused path escape: {rest}")
                return True
            text = target.read_text(encoding="utf-8", errors="replace")
            result.commands_run.append({
                "cmd": cmd, "returncode": 0,
                "output": f"{rest} ({len(text)} chars):\n{text[:6000]}",
            })
            return True
        if name == "search":
            if not rest:
                result.errors.append("Shim needs a query: search <text>.")
                return True
            try:
                from src.search.text_search import text_search
                hits = text_search(str(root), rest, max_results=20)
            except Exception as exc:
                result.errors.append(f"Shim search failed: {exc}")
                return True
            lines = [str(h.get("path", h)) for h in hits]
            result.commands_run.append({
                "cmd": cmd, "returncode": 0,
                "output": f"{len(lines)} match(es):\n" + "\n".join(lines),
            })
            return True
    except Exception as exc:
        result.errors.append(f"Shim failed for {cmd!r}: {exc}")
        return True
    return False


def _create_task(title: str, description: str, conversation_id: str,
                 result: ExecutionResult, goal_id: str = "") -> None:
    title = (title or "").strip().splitlines()[0][:160] if (title or "").strip() else ""
    description = (description or "").strip()[:2000]
    if not title and not description:
        result.errors.append("Empty <create_task> tag ignored: a title is required.")
        return
    if not title:
        title, description = description.splitlines()[0][:160], description
    try:
        from src.core.task_manager import TaskManager
        manager = TaskManager()
        task = manager.create_task(
            title=title or "Untitled task",
            description=description,
            conversation_id=conversation_id or "",
        )
        # Link to the active mission so the chain shows up in goal progress
        # instead of floating as unrelated tasks.
        if goal_id:
            try:
                manager.link_task_to_goal(goal_id, task.id)
            except Exception:
                pass
        result.tasks_created.append(task.title)
    except Exception as e:
        result.errors.append(f"Task creation failed: {e}")


class AutonomousExecutor:
    """
    Parses LLM response text and executes any action tags found.
    This is the bridge between "model shows code in chat" and "files actually get written".
    """

    def __init__(self, project_path: str, on_action: Optional[Callable[[str], None]] = None):
        self.project_path = project_path
        self.on_action = on_action
        # Set per run by the agent so created tasks link to the chat.
        self.conversation_id: str = ""
        # Optional: active mission goal the agent is working toward.
        self.goal_id: str = ""
        # Chat-generated files go to Talven's verified output store, never into
        # an arbitrary project path unless the model used a project write tag.
        self.output_store = OutputStore()

    def _emit(self, msg: str) -> None:
        if self.on_action:
            self.on_action(msg)

    def execute(self, response_text: str) -> ExecutionResult:
        result = ExecutionResult()
        if not response_text:
            return result

        # Recovery: persist a cut-off chunk immediately.  The agent then asks the
        # model to resume with append_file, so a long implementation never relies
        # on one huge chat response surviving intact. The resumable marker makes
        # clear the file is a partial chunk, not a complete artifact.
        for name in ("write_file", "create_file", "append_file"):
            if f"<{name}" in response_text and f"</{name}>" not in response_text:
                response_text += f"\n</{name}>\n<!-- TALVEN-TRUNCATED-CHUNK: resumed with append_file -->"

        # 1. XML-style write_file tags (most reliable)
        for m in _WRITE_TAG.finditer(response_text):
            path, content = m.group(1).strip(), m.group(2)
            self._emit(f"Writing {path}...")
            _write_file(self.project_path, path, content, result)

        for m in _CREATE_TAG.finditer(response_text):
            path, content = m.group(1).strip(), m.group(2)
            if not any(p == path for p, _ in result.files_written):
                self._emit(f"Creating {path}...")
                _write_file(self.project_path, path, content, result)

        for m in _APPEND_TAG.finditer(response_text):
            path, content = m.group(1).strip(), m.group(2)
            self._emit(f"Appending {path}...")
            _append_file(self.project_path, path, content, result)

        # 2. Code fences with explicit path hint in fence label or comment
        for m in _FENCE_WITH_PATH.finditer(response_text):
            path, content = m.group(1).strip(), m.group(2)
            if not any(p == path for p, _ in result.files_written):
                if self._looks_like_file_content(content, path):
                    self._emit(f"Extracting {path} from code fence...")
                    _write_file(self.project_path, path, content, result)

        for m in _COMMENT_FENCE.finditer(response_text):
            path, content = m.group(1).strip(), m.group(2)
            if not any(p == path for p, _ in result.files_written):
                self._emit(f"Extracting {path} from commented fence...")
                _write_file(self.project_path, path, content, result)

        # 3. run_command tags
        for m in _CMD_TAG.finditer(response_text):
            cmd = m.group(1).strip()
            self._emit(f"Running: {cmd}")
            _run_command(self.project_path, cmd, result)

        # 4. create_dir tags
        for m in _DIR_TAG.finditer(response_text):
            d = m.group(1).strip()
            target = _safe_path(self.project_path, d)
            if target:
                try:
                    target.mkdir(parents=True, exist_ok=True)
                    result.dirs_created.append(d)
                except Exception as e:
                    result.errors.append(f"Dir create failed: {e}")

        # 5. create_task tags — real tracked tasks, so "task chain created"
        #    claims are backed by the Tasks page instead of thin air.
        for m in _TASK_TAG.finditer(response_text):
            attr_title = (m.group(1) or "").strip()
            body = (m.group(2) or "").strip()
            self._emit(f"Creating task: {(attr_title or body.splitlines()[0] if body else 'untitled')[:80]}...")
            _create_task(attr_title or (body.splitlines()[0] if body else ""),
                         body if attr_title else "\n".join(body.splitlines()[1:]),
                         getattr(self, "conversation_id", ""), result,
                         getattr(self, "goal_id", ""))

        # 5b. download_file tags create verified downloadable outputs in
        #     Talven's output store (NOT in the project workspace).
        outputs, output_errors = self.execute_downloads(response_text)
        result.outputs.extend(outputs)
        result.errors.extend(output_errors)

        # 6. Unknown PAIRED action tags are surfaced as errors (fed back
        #    into the prompt via working memory) so the model learns the
        #    vocabulary instead of silently believing a no-op tag worked.
        #    Only paired <x>...</x> count — lone prose placeholders like
        #    <name> or <path> are not actions.
        for unknown in sorted(set(
                m.group(1).lower() for m in
                re.finditer(r"<([a-zA-Z_][a-zA-Z0-9_]*)\b[^<>]*>.*?</\1>",
                            response_text, re.DOTALL | re.IGNORECASE))):
            if unknown in ("write_file", "create_file", "append_file", "run_command",
                           "create_dir", "create_task", "download_file",
                           "code", "pre", "div", "span",
                           "p", "b", "i", "u", "a", "br", "hr", "h1", "h2", "h3",
                           "ul", "ol", "li", "table", "tr", "td", "strong", "em"):
                continue
            result.errors.append(
                f"Unknown action tag <{unknown}> ignored — supported: "
                "write_file, create_file, append_file, run_command, "
                "create_dir, create_task, download_file.")

        return result

    def execute_downloads(self, response_text: str) -> Tuple[List[Dict], List[str]]:
        """Save explicit <download_file> tags into the verified output store.

        Safe for read-only modes: only downloadable chat outputs are created and
        the project workspace is never touched.
        """
        if "<download_file" not in (response_text or "").lower():
            return [], []
        artifacts: List[Dict] = []
        errors: List[str] = []
        store = getattr(self, "output_store", None) or OutputStore()
        self.output_store = store
        saved, failures = save_download_tags(
            response_text, conversation_id=getattr(self, "conversation_id", ""), store=store,
        )
        for artifact in saved:
            self._emit(f"Verified output artifact: {artifact.get('name', 'output')} "
                       f"({artifact.get('size', 0)} bytes)")
            artifacts.append(artifact)
        for failure in failures:
            self._emit(f"Output artifact failed verification: {failure}")
            errors.append(f"Output artifact failed verification: {failure}")
        return artifacts, errors

    @staticmethod
    def _looks_like_file_content(content: str, path: str) -> bool:
        """Heuristic: is this code block likely a complete file?"""
        if len(content) < 50:
            return False
        ext = pathlib.Path(path).suffix.lower()
        # HTML files
        if ext in (".html", ".htm") and "<!DOCTYPE" in content:
            return True
        # Python files
        if ext == ".py" and any(kw in content for kw in
                                ["def ", "class ", "import ", "from "]):
            return True
        # JS/TS
        if ext in (".js", ".ts", ".jsx", ".tsx") and any(
                kw in content for kw in ["function", "const ", "export", "import"]):
            return True
        # Config/data files
        if ext in (".json", ".yaml", ".yml", ".toml", ".ini", ".env"):
            return True
        # Generic: if it's long enough and path has known ext
        if len(content) > 200 and ext in (
            ".py", ".js", ".ts", ".html", ".css", ".md", ".sql",
            ".sh", ".bat", ".txt", ".rs", ".go", ".java", ".cs",
        ):
            return True
        return False


# ─────────────────────────────────────────────────────────────────────────────
# System prompt addition
# ─────────────────────────────────────────────────────────────────────────────

ACTION_PROMPT = """

ARTIFACT-FIRST FILE PROTOCOL:
Do implementation work by writing project artifacts, not by pasting source into
ordinary chat. Start an artifact with:
<write_file path="path/to/file.ext">file content</write_file>
For a file that will not fit safely in one response, write the first chunk, then
continue it in later turns with:
<append_file path="path/to/file.ext">next content only</append_file>
Never repeat an earlier chunk. A partial artifact is saved automatically if a
response reaches its output limit. This is CHUNKING, not a restriction on file
size, project size, design complexity, or architecture. You may implement a
large system across as many complete files and append chunks as needed. Plan the
whole architecture first, then build it systematically. To run an approved development command use:
<run_command>pytest tests/</run_command>
<run_command> takes TERMINAL commands only (pytest, python, git, npm...).
Never put tool names like list_files, read_file, or search inside run_command;
to inspect the project, use <run_command>list_files</run_command> with no
arguments at all, or just ask for the file with read_file in chat.
To plan visibly, create one tracked task per phase with:
<create_task>Phase title - one line</create_task>
When the user asks for a downloadable file, report, image, or archive that is NOT
a project edit, emit a downloadable output with:
<download_file name="report.md" mime="text/markdown">complete content</download_file>
Talven verifies it and shows a Download / Save As card; it is never silently
written into the project. Project changes continue to use write_file/create_file.
Only these seven tags do anything: write_file, create_file, append_file,
run_command, create_dir, create_task, download_file. Anything else in <angle brackets>
is ignored.
Design documents are not implementation. A .md file describing an
architecture does not build anything — the user asked for a working
system, so the deliverables are runnable source files plus the command
that proves they run. Notes may come after the code, never instead of it.
Keep each artifact chunk focused and finish with a short plain-language status.
"""
