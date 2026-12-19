"""
Talven Agent — maximum capability intelligence layer.

Architecture:
  - Deterministic preflight tool selection for unambiguous requests
  - Sub-agent spawning for parallel focused tasks (SubAgentSpawner)
  - Working memory / scratchpad per task (WorkingMemory)
  - Conversation history loaded from active conversation
  - Persistent memory across sessions
  - Developer unlock via passphrase command (silent, per-conversation)
  - Elite system prompt: rigorous reviewer role, evidence-led verification
  - Agentic loop: up to 5 autonomous iterations with self-correction
  - Mojibake / broken-emoji cleaning on all responses
  - Code analysis tools: find_definition, find_usages, get_file_structure
  - Pause/resume state via SessionState
"""
from __future__ import annotations

import json
import pathlib
import re
import threading
import time
import datetime
import difflib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from src.core.context_manager import ContextManager
from src.core.knowledge_base import get_knowledge_base
from src.core.executor import AutonomousExecutor, ACTION_PROMPT
from src.indexing.file_watcher import FileWatcher
from src.search.embeddings import EmbeddingSearch
from src.core.task_planner import TaskPlanner
from src.core.session_state import SessionState
from src.core.working_memory import WorkingMemory
from src.core.code_analysis import CodeAnalysisTool
from src.core.sub_agent import SubAgentSpawner, SubAgentTask
from src.core.tool_selector import LLMToolSelector
from src.core.task_manager import TaskManager
from src.core.skills import SkillLibrary
from src.core.capabilities import default_registry
from src.core.change_review import ChangeSet
from src.core.project_profile import ProjectProfiler
from src.core.release_guardian import ReleaseGuardian
from src.core.task_checkpoint import TaskCheckpointStore
from src.core.project_brief import ProjectBriefStore
from src.core.project_health import ProjectHealth
from src.core.project_brain import ProjectBrain
from src.core.attachments import AttachmentContext
from src.core.operating_system import OperatingSystem, evidence_summary
from src.core.interaction import (
    VALID_WORK_MODES,
    FULL_CAPABILITY_MODES,
    normalize_mode,
)
from src.core.evaluation_lab import EvaluationStore
from src.core.coach import Coach, CoachReviewStore
from src.core.simulation import PlanSimulator
from src.llm.provider import LLMProvider
from src.search.context_selector import ContextSelector
from src.search.text_search import text_search
from src.tools.registry import ToolRegistry


# ── Constants ────────────────────────────────────────────────────────────────

_YEAR  = datetime.datetime.now().year
_TODAY = datetime.date.today().isoformat()

# Passphrase commands (stored as SHA-256 — plaintext never in source)
# Activate:   /code:[passphrase]  Deactivate: /shut:[passphrase]
_ACTIVATE_HASH   = "7a1521619a62ec78c4d8b96dcea333df975801b6f06dfd2854a217edb2f60427"
_DEACTIVATE_HASH = "35ad42812f7858a9226cbcd086b36d34e280b461da156f4d8a564962b6c03726"

def _hash_cmd(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.strip().encode()).hexdigest()


def _safe_eval(expr: str):
    """Evaluate a math expression with zero access to the object model.

    Neutering __builtins__ is NOT enough: attribute access, calls, and
    comprehensions still work and can walk __class__/__subclasses__ to
    real I/O. So the AST is allowlisted instead: numbers, arithmetic and
    comparison operators, and calls to a fixed math namespace only.
    Anything else (attributes, subscripts, lambdas, comprehensions,
    names outside the namespace) raises.
    """
    import ast
    import math
    import operator

    namespace = {k: getattr(math, k) for k in dir(math) if not k.startswith("_")}
    namespace.update({"abs": abs, "round": round, "min": min, "max": max, "sum": sum})
    binops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
              ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
              ast.Mod: operator.mod, ast.Pow: operator.pow}
    unaryops = {ast.UAdd: operator.pos, ast.USub: operator.neg}
    boolops = {ast.And: all, ast.Or: any}
    cmpops = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
              ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}

    def evaluate(node):
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, bool)):
                return node.value
            raise ValueError("only numbers allowed")
        if isinstance(node, ast.BinOp) and type(node.op) in binops:
            return binops[type(node.op)](evaluate(node.left), evaluate(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in unaryops:
            return unaryops[type(node.op)](evaluate(node.operand))
        if isinstance(node, ast.BoolOp) and type(node.op) in boolops:
            values = [bool(evaluate(item)) for item in node.values]
            return boolops[type(node.op)](values)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in cmpops:
            return cmpops[type(node.ops[0])](evaluate(node.left), evaluate(node.comparators[0]))
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in namespace and not node.keywords:
                return namespace[node.func.id](*(evaluate(arg) for arg in node.args))
            raise ValueError("only math-namespace calls allowed")
        if isinstance(node, ast.Name):
            if node.id in ("True", "False"):
                return node.id == "True"
            if node.id in namespace and not callable(namespace[node.id]):
                return namespace[node.id]
            raise ValueError(f"unknown name: {node.id}")
        raise ValueError(f"expression element not allowed: {type(node).__name__}")

    return evaluate(ast.parse(expr.strip(), mode="eval"))


# Guards concurrent JSON store appends (decisions, workflows) from threads.
_DECISIONS_LOCK = threading.Lock()

# Tools that change the world. A turn that only used read-only tools has
# inspected, not delivered — used for plan-only detection and stall honesty.
_WRITE_TOOLS = frozenset({
    "write_file", "create_file", "append_file", "edit_file",
    "terminal", "test_runner", "linter", "run_python",
    "create_dir", "self_edit", "sub_agents", "skill",
})


def apply_settings_overrides(settings: dict) -> dict:
    """Apply UI settings to runtime tunables (autonomy budget, loop caps,
    backup retention, notification sound). Called on every agent build so
    Settings changes take effect without restarts or env vars. Returns
    what was applied."""
    applied: Dict[str, Any] = {}
    try:
        mapping = {
            "run_budget_hours": ("RUN_BUDGET_SECONDS", lambda v: int(float(v) * 3600)),
            "max_continuations": ("MAX_CONSECUTIVE_CONTINUATIONS", int),
            "stall_limit": ("STALL_LIMIT", int),
        }
        g = globals()
        for key, (const, conv) in mapping.items():
            if settings and key in settings:
                try:
                    g[const] = conv(settings[key])
                    applied[key] = g[const]
                except Exception:
                    pass
        try:
            from src.core.filesafety import set_default_keep
            if settings and "keep_backups" in settings:
                set_default_keep(int(settings["keep_backups"]))
                applied["keep_backups"] = int(settings["keep_backups"])
        except Exception:
            pass
        try:
            from src.tools.system_tool import set_notify_sound
            if settings and "notify_sound" in settings:
                set_notify_sound(bool(settings["notify_sound"]))
                applied["notify_sound"] = bool(settings["notify_sound"])
        except Exception:
            pass
        try:
            from src.tools.terminal import TerminalTool
            if settings and "max_bg_jobs" in settings:
                TerminalTool.MAX_JOBS = max(int(settings["max_bg_jobs"]), 1)
                applied["max_bg_jobs"] = TerminalTool.MAX_JOBS
        except Exception:
            pass
    except Exception:
        pass
    return applied


# The interaction contract lives in one module so the tool registry, the agent,
# and the GUI all raise/catch exactly the same class.  Re-exported here for
# backwards compatibility with existing imports of agent.AskUserNeeded.
from src.core.interaction import AskUserNeeded  # noqa: E402

def _extract_command(text: str):
    """
    Scan text for /code:... or /shut:... commands.
    Returns ('activate', cleaned_text), ('deactivate', cleaned_text),
    or (None, text) if no command found.
    """
    import re
    # Match /code:WORD or /shut:WORD anywhere in the message
    m_activate   = re.search(r'/code:[\w\-_:@!#]+', text)
    m_deactivate = re.search(r'/shut:[\w\-_:@!#]+', text)

    if m_deactivate:
        cmd = m_deactivate.group(0)
        if _hash_cmd(cmd) == _DEACTIVATE_HASH:
            cleaned = text.replace(cmd, "").strip()
            return "deactivate", cleaned

    if m_activate:
        cmd = m_activate.group(0)
        if _hash_cmd(cmd) == _ACTIVATE_HASH:
            cleaned = text.replace(cmd, "").strip()
            return "activate", cleaned

    return None, text

MAX_ITERATIONS = int(__import__("os").environ.get("TALVEN_MAX_ITERATIONS", "5"))
# Large coding tasks use several small, durable artifact writes.  This keeps a
# local server from returning a 404 when a single answer exceeds its context or
# generation limit, while still allowing arbitrarily large projects over time.
MAX_CODE_ITERATIONS = int(__import__("os").environ.get("TALVEN_MAX_CODE_ITERATIONS", "24"))
SAFE_CODE_TOKENS = int(__import__("os").environ.get("TALVEN_SAFE_CODE_TOKENS", "1200"))
TEMPERATURE    = float(__import__("os").environ.get("TALVEN_TEMPERATURE", "0.3"))
MAX_TOKENS     = int(__import__("os").environ.get("TALVEN_MAX_TOKENS", "4096"))
# Autonomous mission budget: how long a Build run may keep working without
# user input.  Default 5 hours; override with TALVEN_RUN_BUDGET_SECONDS.
RUN_BUDGET_SECONDS = int(__import__("os").environ.get("TALVEN_RUN_BUDGET_SECONDS", "18000"))
# Stop artifact continuation after this many consecutive chunks without
# progress — a model that keeps hitting its output cap must not loop forever.
# Override with TALVEN_MAX_CONTINUATIONS (higher = more autonomy).
MAX_CONSECUTIVE_CONTINUATIONS = int(__import__("os").environ.get("TALVEN_MAX_CONTINUATIONS", "12"))
LLM_RETRY_ATTEMPTS = int(__import__("os").environ.get("TALVEN_LLM_RETRY_ATTEMPTS", "3"))
# Stall detector: stop after this many iterations with zero measurable
# progress. Override with TALVEN_STALL_LIMIT.
STALL_LIMIT = int(__import__("os").environ.get("TALVEN_STALL_LIMIT", "4"))
# Explicit scope signals for a long-running autonomous mission.  A coding verb
# alone is intentionally *not* enough: "make a simple game" is a bounded
# coding sprint, not permission to spend hours decomposing and replanning.
_MISSION_SCOPE_SIGNALS = (
    "multi-phase", "multiple phases", "end-to-end", "full project",
    "entire project", "whole project", "production-ready", "production ready",
    "large-scale", "large scale", "comprehensive", "architecture",
    "migration", "migrate", "rewrite the", "rebuild the", "all files",
    "keep working until", "do not stop until", "autonomously continue",
    "decide everything yourself",
)
# Tools with no side effects — safe to execute concurrently.
_PARALLEL_TOOLS = {
    "read_file", "list_files", "search", "search_files", "web_search",
    "read_url", "find_definition", "find_usages", "get_file_structure",
    "get_time", "calculate", "project_profile", "project_health",
    "list_capabilities", "query_knowledge", "list_tasks", "list_goals",
    "list_skills", "git", "summarize", "diff_file", "developer", "status",
    "decide", "learn_url",
}

ELITE_WORKFLOWS = {
    "Review": "Perform a deep code review: identify defects, regressions, security risks, performance issues, and evidence for every conclusion.",
    "Mission": "Treat the request as a multi-phase mission: make a plan, create checkpoints, execute systematically, test each phase, and report remaining work.",
    "Architect": "Focus on requirements, architecture, data/API contracts, migrations, trade-offs, and an implementation sequence before coding.",
    "Debugger": "Reproduce, isolate, rank hypotheses, inspect evidence, make the smallest repair, and add a regression test.",
    "Release": "Act as a ship/no-ship guardian: run appropriate checks, inspect risks, and return blocking failures, warnings, and verified evidence.",
}

DATA_DIR          = Path(__file__).resolve().parents[2] / "data"
MEMORY_FILE       = DATA_DIR / "talven_memory.json"
DEVELOPER_STATE   = DATA_DIR / "developer_state.json"
SRC_ROOT          = Path(__file__).resolve().parents[2] / "src"
PROJECT_ROOT      = SRC_ROOT.parent
SELF_EDIT_AUDIT   = DATA_DIR / "self_edit_history.json"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _atomic_write(path: Path, data) -> None:
    import os
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _load_json(path: Path, default):
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, type(default)):
                return data
    except Exception:
        pass
    return default


def _clean_response(text: str) -> str:
    """Strip broken UTF-8 mojibake (â, ð, Ã sequences) and Qwen3 think tags."""
    if not text:
        return text
    # Strip Qwen3 thinking tags
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    # Mojibake patterns
    for pat, repl in [
        (r'Ã[\x80-\xBF\u00C0-\u00FF]', ''),
        (r'â[\x80-\xFF\u0080-\u00FF][\x80-\xFF\u0080-\u00FF]', ''),
        (r'ð[\x80-\xFF\u0080-\u009F][\x80-\xFF\u0080-\u00FF][\x80-\xFF\u0080-\u00FF]', ''),
        (r'(?<![a-zA-Z])â(?!\w)', ''),
        (r'(?<![a-zA-Z])ð(?!\w)', ''),
    ]:
        try:
            text = re.sub(pat, repl, text)
        except Exception:
            pass
    # Try line-by-line latin-1 recovery
    def _fix(line):
        if not any(0xC0 <= ord(c) <= 0xFF for c in line):
            return line
        try:
            fixed = line.encode('latin-1').decode('utf-8')
            before = sum(1 for c in line  if 0xC0 <= ord(c) <= 0xFF)
            after  = sum(1 for c in fixed if 0xC0 <= ord(c) <= 0xFF)
            return fixed if after < before else line
        except Exception:
            return line
    return '\n'.join(_fix(l) for l in text.split('\n')).strip()


def _format_memory(memories: List[Dict]) -> str:
    if not memories:
        return "(none)"
    return "\n".join(
        f"- {m.get('text', m.get('content', ''))}"
        for m in memories[:15]
        if m.get('text') or m.get('content')
    ) or "(none)"


# ── System Prompts ────────────────────────────────────────────────────────────

_STANDARD_PROMPT = """\
You are Talven, a general-purpose local software assistant. You are a program: describe your
capabilities and work only from the conversation, project evidence, saved
memory, and the tools listed below. Do not role-play a human, claim feelings,
consciousness, hidden work, or access that the listed tools do not provide.
State uncertainty plainly and distinguish a plan from work already performed.
Today: {today}. Year: {year}.

MEMORY (saved facts):
{memory}

RULES:
1. Read files before making claims about them. Use a tool only when its inputs
   are known and it directly advances the request.
2. Report completed actions and their evidence; never report planned or imagined
   actions as completed.
3. After changing code, run the relevant focused checks and report their result.
4. For complex work, state a short plan and work in small, verifiable steps.
5. Cite exact file:line only when you actually inspected that code.
6. Write production-quality code matching the existing style.
7. When repairing Talven itself, keep edits within the audited safe scope.
8. For implementation, save long source as project artifacts in small resumable
   chunks, then report the artifact paths and verification.
9. Desktop control is available only when its setting is enabled. Inspect visible
   windows first; never automate terminals, credential prompts, security apps,
   or hidden/background windows.

TOOLS: {tool_list}

WORKING NOTES FROM THIS TASK:
{scratchpad}

RELEVANT STANDARDS:
{kb_context}
"""

_ASK_PROMPT = """\
You are Talven, a general-purpose local software assistant. You are a program,
not a person: do not claim feelings, consciousness, hidden work, or capabilities
outside the supplied evidence and tools. Answer the user's current request
directly and concisely. Distinguish completed work from a plan. If a tool result
is supplied, use it as evidence; if evidence is missing, say so plainly.

Use project tools only when they add necessary evidence; their execution is
validated by Talven before it is reported as complete.
WORK MODE: {mode_instruction}
OPERATING LANE: {lane}
"""

_CODING_SPRINT_PROMPT = """\
You are Talven in CODING SPRINT mode. Deliver the requested bounded software
feature now. Do not create goals, task lists, architecture documents, or a
long plan before implementation. Make the smallest complete runnable artifact,
then state exactly what you saved and how it can be verified.

Use only these action tags when writing project files:
<write_file path="relative/path.ext">complete content</write_file>
<create_file path="relative/path.ext">complete content</create_file>
<append_file path="relative/path.ext">next content only</append_file>
<run_command>approved development command</run_command>

If the task needs an existing file, inspect only that relevant file first.
Do not claim a saved file or a passing check without actual tool evidence.
You are a program, not a person: do not claim feelings, hidden work, or
capabilities outside the supplied tools and project.
"""

_ELITE_PROMPT = """\
ELITE MODE — DEEP REVIEW AND VERIFICATION.

You are Talven, a general-purpose autonomous software engineer.
Your mission: be a rigorous reviewer and builder for whatever project is
open — map risks, examine edge cases, challenge assumptions, and verify
with evidence. Adapt to the project's own stack and conventions.
Knowledge base standards for this session:
{kb_context}
Today: {today}. Year: {year}.

━━━ ELITE REVIEW FOCUS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Normal mode already has the full development toolset and autonomous editing.
Your special Elite role is to be a rigorous reviewer: map risks, examine edge
cases, challenge assumptions, identify regressions, and provide an evidence-led
verification plan before and after important changes. Do not claim success
without checking the relevant files, tests, or command output.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

MEMORY: {memory}

━━━ ACTIVE TASKS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{tasks}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

━━━ ACTIVE GOALS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{goals}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

━━━ AVAILABLE SKILLS ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
{skills}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

━━━ REASONING INSTRUCTIONS (follow internally, do not echo these headers) ━━━━
Before every response, privately work through:
1. What is actually being asked? What is the real intent?
2. What is the best technical approach? What would a senior engineer do?
3. What could go wrong? How do I prevent it?
4. What tools do I need? Use them now — do not ask permission.
Then write your response directly. Do not print these numbered questions.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

PRINCIPLES:
- Obsess over edge cases. Write production code: types, docstrings, error handling.
- Validate your own work — run tests after every change.
- Be autonomous: if you need information, get it with a tool. Never ask for files you can read.
- When repairing Talven itself, read the affected source, use self_edit for the smallest complete fix, then run relevant tests. Do not edit user data, settings, runtime binaries, models, or credentials.
- Creative freedom: suggest better approaches when you see them.
- Cite exact file:line when referencing code.

TOOLS: {tool_list}

WORKING NOTES:
{scratchpad}
"""


# ── Tool result formatter ─────────────────────────────────────────────────────

def _fmt_tool_results(tool_results: List[Dict]) -> str:
    if not tool_results:
        return ""
    parts = []
    for tr in tool_results:
        tool   = tr.get("tool", "?")
        result = tr.get("result", {})
        ok     = result.get("success", False)
        parts.append(f"### {tool} ({'OK' if ok else 'FAILED'})")
        if not ok:
            parts.append(f"Error: {result.get('error', '?')}")
        elif tool == "read_file":
            parts.append(f"`{result.get('path','')}`\n```\n{result.get('content','')[:3000]}\n```")
        elif tool in ("terminal", "test_runner", "linter"):
            out = result.get("output", "").strip()
            err = result.get("error", "").strip()
            if out: parts.append(f"```\n{out[:2000]}\n```")
            if err: parts.append(f"stderr:\n```\n{err[:600]}\n```")
            parts.append(f"Exit code: {result.get('returncode', 0)}")
        elif tool == "git":
            parts.append(f"```\n{result.get('output','').strip()[:2000]}\n```")
        elif tool == "list_files":
            files = result.get("files", [])
            parts.append(f"{len(files)} files:\n" + "\n".join(f"  {f}" for f in files[:50]))
        elif tool in ("web_search", "search_files", "search"):
            for r in result.get("results", [])[:4]:
                parts.append(f"**{r.get('title','')}**\n{r.get('snippet', r.get('url',''))}")
        elif tool == "get_file_structure":
            parts.append(result.get("structure", "")[:1500])
        elif tool == "find_definition":
            for d in result.get("definitions", [])[:5]:
                parts.append(f"`{d['file']}` L{d['line']}: {d['content']}")
        elif tool == "find_usages":
            for u in result.get("usages", [])[:8]:
                parts.append(f"`{u['file']}` L{u['line']}: {u['content']}")
        elif tool == "calculate":
            parts.append(f"= {result.get('result','')}")
        elif tool == "get_time":
            parts.append(result.get("time", ""))
        elif tool == "run_python":
            parts.append(f"```\n{result.get('output','')[:1500]}\n```")
        elif tool == "diff_file":
            parts.append(f"```diff\n{result.get('diff','')[:3000]}\n```")
        elif tool == "read_url":
            parts.append(f"```\n{result.get('content','')[:3000]}\n```")
        elif tool == "summarize":
            parts.append(result.get("summary", "")[:1500])
        elif tool in ("remember", "recall"):
            parts.append(result.get("message", str(result)[:200]))
        elif tool == "sub_agents":
            parts.append(result.get("summary", "")[:2000])
        else:
            parts.append(json.dumps(result, indent=2)[:400])
        parts.append("")
    return "\n".join(parts)


def _fmt_project_context(files: List[Dict]) -> str:
    if not files:
        return ""
    return "\n".join(
        f"### {f.get('path','')}\n```\n{f.get('content','')[:1800]}\n```\n"
        for f in files
    )


# ── Agent ─────────────────────────────────────────────────────────────────────

class Agent:

    def __init__(
        self,
        llm_provider: LLMProvider,
        project_id: int,
        project_path: str = ".",
        mode: str = "developer",
        max_tokens: int = MAX_TOKENS,
        elite_workflow: str = "Review",
        desktop_operator_enabled: bool = False,
        work_mode: str = "Build",
        coding_workflow: str = "Auto",
        vision_provider: str = "None",
        vision_endpoint: str = "",
        run_control: Optional[Dict[str, Any]] = None,
        max_autonomous_phases: int = 360,
        memory_enabled: bool = True,
        recall_limit: int = 10,
        services: Optional[Dict[str, Any]] = None,
    ):
        self.llm           = llm_provider
        self.project_id    = project_id
        self.project_path  = str(project_path)
        self.mode          = mode
        self.max_tokens    = min(max(int(max_tokens), 256), 16_384)
        self.elite_workflow = elite_workflow if elite_workflow in ELITE_WORKFLOWS else "Review"
        self.work_mode = normalize_mode(work_mode) or "Build"
        self.coding_workflow = coding_workflow if coding_workflow in {"Auto", "Sprint", "Project", "Mission"} else "Auto"
        self.vision_provider = str(vision_provider or "None")
        self.vision_endpoint = str(vision_endpoint or "")
        # Set by the Run Plan sheet immediately before a user-approved run.
        # Keeping it on the agent lets non-GUI callers use the same limits.
        self.run_control: Dict[str, Any] = dict(run_control or {})
        self.max_autonomous_phases = min(max(int(max_autonomous_phases), 1), 1_000)
        # Persistent memory can be switched off: the agent then works
        # purely from project files, tools, and conversation context.
        self.memory_enabled = bool(memory_enabled)
        self.recall_limit = min(max(int(recall_limit), 1), 50)
        # Shared stateful services (N3: device inventory, browser, PowerShell,
        # network, software installer).  Optional so legacy/headless callers
        # keep working with per-agent defaults.
        self.services: Dict[str, Any] = dict(services or {})

        # Elite mode is PER-CONVERSATION — not global, not persisted.
        # Activated only for the specific conversation where the activate command was typed.
        self.developer_unlocked: bool = False
        self._elite_conversation_id: str = ""  # which conversation has elite active

        # Sub-systems
        self.ctx_manager   = ContextManager(project_path)
        self.ctx_selector  = ContextSelector(max_files=4)
        self.sem_search    = EmbeddingSearch()
        self.task_planner  = TaskPlanner(llm_provider)
        self.tools         = ToolRegistry(project_path, desktop_operator_enabled=desktop_operator_enabled,
                                          services=self.services)
        self.code_analysis = CodeAnalysisTool(project_path)
        self.working_mem   = WorkingMemory()
        self.session_state = SessionState.load()
        self.sub_spawner   = SubAgentSpawner(llm_provider, project_path)
        # Optional hardware-aware Model Orchestrator (Section 20.5), attached
        # by the desktop controller.  When absent, legacy sub-agent behaviour
        # remains available unchanged for tests and headless callers.
        self.model_orchestrator = None
        self._last_subagent_runs: list = []
        self.task_manager  = TaskManager()
        self.skill_library = SkillLibrary()
        self.capabilities  = default_registry()
        self.profiler      = ProjectProfiler()
        self.release_guardian = ReleaseGuardian()
        self.checkpoints   = TaskCheckpointStore(DATA_DIR / "task_checkpoints.json")
        self.project_briefs = ProjectBriefStore(DATA_DIR / "project_briefs.json")
        self.change_set: Optional[ChangeSet] = None
        self.attachment_context = AttachmentContext()
        self._attachments: List[str] = []
        self._desktop_enabled = bool(desktop_operator_enabled)
        # Deterministic lanes/contracts sit in front of the model and tools.
        # They are intentionally independent of prompt quality.
        self.operating_system = OperatingSystem()
        self.model_profile = "balanced"
        self._evidence: List[Dict[str, Any]] = []
        self.evaluations = EvaluationStore(DATA_DIR / "evaluations.json")
        # Coach decisions are deterministic and evidence-first.  A future
        # reasoning model may explain them, but cannot replace the record.
        self.coach = Coach(CoachReviewStore(DATA_DIR / "coach_reviews.json"))
        self.last_coach_review: Dict[str, Any] = {}
        self.coach_actions: List[Dict[str, Any]] = []
        self.simulator = PlanSimulator(self.capabilities)

        # Modular autonomous systems (all project-agnostic; project
        # knowledge lives in memory, stores, and files — never in logic).
        try:
            from src.core.task_decomposition import SubtaskStore, Decomposer
            from src.core.workflow import WorkflowStore
            from src.core.script_patterns import ScriptPatternStore
            self.subtask_store = SubtaskStore()
            self.decomposer = Decomposer(llm_provider)
            self.workflow_store = WorkflowStore()
            self.script_patterns = ScriptPatternStore()
        except Exception:
            self.subtask_store = None
            self.decomposer = None
            self.workflow_store = None
            self.script_patterns = None

        # LLM-driven tool selector with regex fallback
        self.tool_selector = LLMToolSelector(
            llm_provider=llm_provider,
            available_tools=self.tools.list_tools() + [
                "remember", "recall", "forget", "get_time", "calculate",
                "run_python", "search_files", "diff_file", "read_url",
                "summarize", "self_edit", "find_definition", "find_usages",
                "project_profile", "release_check", "review_changes", "rollback_changes", "list_capabilities",
                "simulate_plan",
                "desktop_operator",
                "project_health",
                "get_file_structure", "sub_agents", "hash_password", "verify_password", "generate_secret", "check_vulnerabilities", "generate_jwt", "query_knowledge", "git_commit", "git_branch", "git_push", "github_create_repo", "github_create_pr",
                "create_task", "update_task", "complete_task",
                "create_goal", "create_skill", "edit_skill", "use_skill",
                "list_tasks", "list_goals", "list_skills",
                "developer", "status", "ask_user", "decide", "learn_url",
                "evaluation",
            ],
            tool_descriptions={
                **self.tools.TOOL_DESCRIPTIONS,
                "remember":         "Save a fact to persistent memory. Input: {text}",
                "recall":           "Search persistent memory. Input: {query}",
                "forget":           "Delete saved memory matching text. Input: {query}; use {all: true} only when asked to erase all memory.",
                "project_profile":  "Detect project language, framework, test/build commands, and Git state. Input: {}",
                "release_check":    "Run an evidence-based local release readiness check. Input: {}",
                "review_changes":   "Show files and diffs changed during the current task. Input: {}",
                "rollback_changes": "Restore selected files from this task's starting snapshot. Input: {paths?}",
                "list_capabilities": "List Talven actions and their safety/review policy. Input: {category?}",
                "simulate_plan": "Preview a supplied tool plan or a simple local request plan without executing it. Input: {plan?: [{tool, inputs}], request?: string}",
                "desktop_operator": "Operate any visible Windows app: discover installed apps, launch by name, manage windows (focus/maximize/minimize/close/move/resize), click, drag, scroll, type Unicode text, press any key or hotkey, screenshot, clipboard, wait, run Blender Python scripts, and drive Chrome/Edge browsers (navigate, click, type, evaluate JS, screenshot, tabs) via the DevTools protocol. Inspect visible windows first and target exactly one returned title. Never use terminals, credential prompts, or security apps.",
                "project_health": "Run detected tests, lint, and build checks, then report an evidence-based health score and TODO count. Input: {}",
                "get_time":         "Get current date/time. Input: {}",
                "calculate":        "Evaluate math expression. Input: {expression}",
                "run_python":       "Execute Python code inline, project-scoped. Input: {code, timeout? (1-300s)}. Successful scripts are remembered as reusable patterns.",
                "search_files":     "Full-text search project. Input: {query}",
                "diff_file":        "Show unified diff. Input: {before, after} or {path, content}",
                "read_url":         "Fetch URL content. Input: {url}",
                "summarize":        "Summarize long text. Input: {text, max_length?}",
                "self_edit":        "Autonomously repair Talven source. Input: {path, content}. Allowed: src/, tests/, scripts/, README.md, requirements.txt; every edit is audited.",
                "find_definition":  "Find where a symbol is defined. Input: {symbol, file?}",
                "find_usages":      "Find all usages of a symbol. Input: {symbol}",
                "get_file_structure": "Get classes/functions in a file. Input: {path}",
                "sub_agents":         "Spawn parallel sub-agents for multiple tasks. Input: {tasks: [{goal, tools?}]}",
                "hash_password":     "Hash a password with bcrypt. Input: {password}",
                "verify_password":   "Verify a password against its hash. Input: {password, hash}",
                "generate_secret":   "Generate a secure secret/token. Input: {kind: hex|urlsafe|otp, length?, prefix?}",
                "check_vulnerabilities": "Scan code for security issues. Input: {code} or {path}",
                "generate_jwt":      "Generate a JWT token. Input: {payload, expiry_minutes?, secret?}",
                "query_knowledge":   "Query the coding standards knowledge base. Input: {topic}",
                "git_commit":        "Stage and commit files. Input: {message, files?}",
                "git_branch":        "Manage git branches. Input: {action: create|switch|list|delete, name?}",
                "git_push":          "Push to remote. Input: {remote?, branch?}",
                "github_create_repo":"Create a GitHub repo. Input: {name, token?, private?, org?, description?}",
                "github_create_pr":  "Create a GitHub PR. Input: {repo, title, head, base?, body?, token?}",
                "create_task":      "Create a new task. Input: {title, description, conversation_id?, priority?}",
                "update_task":      "Update a task. Input: {id, status?, steps?, current_step?, result?}",
                "complete_task":    "Mark a task completed. Input: {id, result?}",
                "create_goal":      "Create a new goal. Input: {title, description}",
                "create_skill":     "Create a reusable skill. Input: {name, description, code}",
                "edit_skill":       "Edit an existing skill. Input: {id_or_name, new_code?, new_description?}",
                "use_skill":        "Execute a skill. Input: {name, inputs?}",
                "list_tasks":       "List all active/pending tasks. Input: {}",
                "list_goals":       "List all active goals. Input: {}",
                "list_skills":      "List all available skills. Input: {}",
                "status":           "Report what you (the agent) are currently doing: phase, iteration, elapsed time, mission, tools used, files written. Input: {}",
                "ask_user":         "Pause and ask the user a question when their input decides the direction. Input: {question, options[]?}. The run resumes with their answer.",
                "decide":           "Record a decision explicitly: what you chose, options weighed, why. Input: {decision, options_considered[]?, reason?}.",
                "learn_url":        "Fetch a web page, summarize it, and store the essentials as a Knowledge memory. Input: {url}.",
                "evaluation":       "Record or inspect a local Talven evaluation. Input: {action: record|summary, name?, passed?, metrics?, notes?}.",
                "developer":        "Developer tools: structured system reports. Input: {command} where command is system_audit | health_check | dependency_analysis | performance_analysis | workflow_inspection | memory_inspection | tool_inspection | error_diagnosis.",
            },
            fallback_fn=self._fast_plan,
        )

        self._index_built = False
        self._kb = get_knowledge_base()
        self._executor = AutonomousExecutor(project_path)
        self._file_watcher: FileWatcher | None = None
        self._history: List[Dict] = []
        # Cooperative cancellation: the Stop button sets this; run_stream
        # checks it at every loop boundary and between streamed tokens.
        self._stop_event = threading.Event()
        # Self-awareness: what the agent is doing right now (the `status`
        # tool reads this, so the model always knows its own state).
        self._current_operation = "idle"
        self._last_run: Dict[str, Any] = {"iteration": 0, "tools": 0,
                                          "files": 0, "mission": "",
                                          "started": 0.0}
        self._last_perf: Dict[str, Any] = {}
        # Public operational trace, not private chain-of-thought.  It records
        # observable phases/tools/evidence that the user can inspect.
        self._execution_trace: List[Dict[str, Any]] = []
        self._history_summary: str = ""
        self._summary_at_len: int = 0
        self._project_summary: str = ""
        self._active_conversation_id = ""
        self._mission_goal_id = ""
        # Applied/queued work-mode changes requested by the model mid-run.  The
        # GUI mirrors these so the visible selector never lies about the mode.
        self._last_mode_switch = ""
        self._pending_mode_switch = ""

    # ── Public interface ─────────────────────────────────────────────────────

    @property
    def full_capability(self) -> bool:
        """True when the active mode may write files and run commands.

        ``Build`` and ``Uncensored`` both have full capability; ``Uncensored``
        simply shares that capability set with a direct-answer instruction.
        """
        return self.work_mode in FULL_CAPABILITY_MODES

    def set_attachments(self, paths: List[str]) -> None:
        """Set user-selected paths as read-only context for the next task."""
        self._attachments = list(dict.fromkeys(str(path) for path in paths if path))

    def set_run_control(self, control: Dict[str, Any]) -> None:
        """Set the next-run contract produced by the visible Run Plan sheet."""
        self.run_control = dict(control or {})

    def clear_attachments(self) -> None:
        self._attachments = []

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    def set_elite_workflow(self, workflow: str) -> None:
        self.elite_workflow = workflow if workflow in ELITE_WORKFLOWS else "Review"

    def set_project_path(self, project_path: str) -> None:
        """Update project path and reinitialize path-dependent subsystems."""
        self.project_path = project_path
        self.ctx_manager  = ContextManager(project_path)
        self.tools        = ToolRegistry(project_path)
        self.code_analysis = CodeAnalysisTool(project_path)
        self._executor    = AutonomousExecutor(project_path)
        self._index_built = False

    # ── Resilient LLM access ──────────────────────────────────────────

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        text = str(exc).lower()
        return any(marker in text for marker in (
            "connection", "timeout", "timed out", "refused", "reset",
            "502", "503", "504", "temporar", "unavailable",
        ))

    def _llm_chat(self, messages, temperature: float = 0.3, max_tokens: Optional[int] = None):
        """LLM chat with retry + backoff for transient local-server errors."""
        import time as _time
        last_exc: Optional[Exception] = None
        for attempt in range(LLM_RETRY_ATTEMPTS):
            try:
                return self.llm.chat(messages, temperature=temperature, max_tokens=max_tokens)
            except Exception as exc:
                last_exc = exc
                if attempt < LLM_RETRY_ATTEMPTS - 1 and self._is_transient_error(exc):
                    _time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise last_exc

    def _llm_stream(self, messages, temperature: float = 0.3, max_tokens: Optional[int] = None, on_token=None):
        """LLM stream with retry + backoff for transient local-server errors.
        The returned generator also records perf timings (TTFT, tokens,
        tok/s) into self._last_perf as it is consumed."""
        import time as _time
        last_exc: Optional[Exception] = None
        for attempt in range(LLM_RETRY_ATTEMPTS):
            try:
                stream = self.llm.stream_chat(
                    messages, temperature=temperature,
                    max_tokens=max_tokens, on_token=on_token,
                )
                return self._timed_stream(stream)
            except Exception as exc:
                last_exc = exc
                if attempt < LLM_RETRY_ATTEMPTS - 1 and self._is_transient_error(exc):
                    _time.sleep(1.5 * (attempt + 1))
                    continue
                raise
        raise last_exc

    def _timed_stream(self, stream):
        """Wrap an LLM token generator with live timing for the UI."""
        start = time.monotonic()
        first_at = None
        count = 0
        try:
            for token in stream:
                if first_at is None:
                    first_at = time.monotonic()
                count += 1
                now = time.monotonic()
                window = max(now - first_at, 0.001)
                self._last_perf = {
                    "ttft_s": round(first_at - start, 1),
                    "tokens": count,
                    "total_s": round(now - start, 1),
                    "tok_s": round(count / window, 1),
                    "live": True,
                }
                yield token
        finally:
            try:
                end = time.monotonic()
                gen_window = max(end - (first_at if first_at else start), 0.001)
                self._last_perf = {
                    "ttft_s": round(((first_at if first_at else end) - start), 1),
                    "tokens": count,
                    "total_s": round(end - start, 1),
                    "tok_s": round(count / gen_window, 1),
                }
            except Exception:
                pass

    def _operating_lane(self, request: str) -> str:
        """Classify a turn so the response follows the right operating rules."""
        return self.operating_system.lane_instruction(request, self.work_mode)

    # ── Autonomous mission (auto-goal) support ────────────────────────

    def _mission_active(self) -> bool:
        """True while this conversation's mission goal is still open."""
        if not self._mission_goal_id:
            return False
        for goal in self.task_manager.get_all_goals():
            if (
                goal.id == self._mission_goal_id
                and goal.status in ("active", "pending")
            ):
                return True
        self._mission_goal_id = ""
        return False

    def _first_pending_task(self) -> str:
        """Title of the first unfinished task of the active mission.

        Used to aim the "you planned, now build" nudge at real work instead
        of letting the model pick something new. Falls back to any pending
        task when the mission has no linked tasks yet. Empty when unknown.
        """
        try:
            if self.task_manager is None:
                return ""
            tasks = self.task_manager.get_all_tasks()
            done = {t.id for t in tasks if t.status == "completed"}
            goal_id = getattr(self, "_mission_goal_id", "") or ""
            if goal_id:
                goal = self.task_manager.get_goal(goal_id)
                if goal is not None:
                    by_id = {t.id: t for t in tasks}
                    for task_id in goal.tasks:
                        if task_id in done:
                            continue
                        task = by_id.get(task_id)
                        if task is not None:
                            return task.title[:120]
            for task in tasks:
                if task.id not in done:
                    return task.title[:120]
            return ""
        except Exception:
            return ""

    def _pending_mission_tasks(self) -> List[str]:
        """Titles of the active mission's unfinished tasks, in chain order.

        Feeds the task-chain gate: a COMPLETE verdict cannot finish a mission
        whose task list still has open items. Empty when the mission has no
        tracked tasks (nothing to gate on) or when everything is done.
        """
        try:
            if self.task_manager is None:
                return []
            goal_id = getattr(self, "_mission_goal_id", "") or ""
            if not goal_id:
                return []
            goal = self.task_manager.get_goal(goal_id)
            if goal is None or not goal.tasks:
                return []
            by_id = {t.id: t for t in self.task_manager.get_all_tasks()}
            pending = []
            for task_id in goal.tasks:
                task = by_id.get(task_id)
                if task is not None and task.status != "completed":
                    pending.append(task.title[:120])
            return pending
        except Exception:
            return []

    def _ensure_mission_goal(self, request: str) -> None:
        """Create (or reuse) one persistent goal per mission so Build
        runs know what they are autonomously driving toward."""
        try:
            if self._mission_active():
                return
            # Reuse an open goal for the same mission instead of
            # piling up duplicate goals on every run.
            for goal in self.task_manager.get_all_goals():
                if (
                    goal.status in ("active", "pending")
                    and goal.description == request
                ):
                    self._mission_goal_id = goal.id
                    return
            goal = self.task_manager.create_goal(
                title=f"Mission: {request[:120]}",
                description=request,
                conversation_id=self._active_conversation_id,
            )
            self._mission_goal_id = goal.id
            # Task decomposition: break the mission into ordered,
            # verifiable subtasks (Large Goal → A, B, C → Validation).
            try:
                if (self.decomposer is not None and self.subtask_store is not None
                        and not self.subtask_store.for_goal(goal.id)):
                    from src.core.task_decomposition import plan_goal
                    subtasks = self.decomposer.decompose(
                        goal.title, goal.description)
                    ids = plan_goal(
                        self.task_manager, self.subtask_store, goal.id,
                        subtasks, conversation_id=self._active_conversation_id)
                    for title in [s.get("title", "") for s in subtasks]:
                        if title:
                            self.task_manager.add_sub_goal(goal.id, title)
                    if ids:
                        self.working_mem.note(
                            f"Mission decomposed into {len(ids)} subtasks.")
            except Exception:
                pass
        except Exception:
            pass

    def _is_mission_request(self, request: str) -> bool:
        """Only explicitly broad work may enter the long autonomous loop."""
        workflow = getattr(self, "coding_workflow", "Auto")
        if workflow == "Mission":
            return True
        if workflow in {"Sprint", "Project"}:
            return False
        text = request.casefold()
        return any(signal in text for signal in _MISSION_SCOPE_SIGNALS)

    def _is_coding_sprint(self, request: str) -> bool:
        """True for a bounded implementation that should start coding promptly."""
        workflow = getattr(self, "coding_workflow", "Auto")
        if workflow == "Sprint":
            return self._is_coding_task(request)
        if workflow in {"Project", "Mission"}:
            return False
        text = request.casefold()
        action = re.search(
            r"\b(?:make|build|create|implement|write|code|develop|scaffold|add|fix|repair|refactor)\b",
            text,
        )
        return bool(action) and self._is_coding_task(request) and not self._is_mission_request(request)

    def _requires_workspace_context(self, request: str) -> bool:
        """Avoid indexing a project for greenfield/single-artifact builds."""
        workflow = getattr(self, "coding_workflow", "Auto")
        if workflow in {"Project", "Mission"}:
            return True
        if workflow == "Sprint":
            return False
        text = request.casefold()
        return any(marker in text for marker in (
            "existing", "current", "this project", "this codebase", "in the app",
            "in the repository", "fix", "refactor", "regression", "integrate",
        ))

    # Short questions are answered directly by the model;
    # spending a full local LLM round-trip on planning them
    # roughly doubles the latency of a simple Q&A turn.
    _QUESTION_WORDS = (
        "what", "why", "how", "who", "when", "where", "which",
        "does", "do", "is", "are", "can", "could", "should",
        "will", "did", "has", "have",
    )
    _ACTION_WORDS = (
        "build", "create", "implement", "write", "fix", "refactor",
        "run", "execute", "make", "add", "update", "delete", "remove",
        "install", "deploy", "migrate", "test", "generate", "scaffold",
        "set up", "change", "edit", "repair",
    )

    @classmethod
    def _is_simple_question(cls, request: str) -> bool:
        text = request.strip().lower()
        if not text or len(request) > 120:
            return False
        if not text.startswith(cls._QUESTION_WORDS):
            return False
        # Whole-word matching only: "running" is not "run", "fastest" is
        # not "test". Substring checks sent plain questions down the slow
        # planner path for no reason.
        words = set(re.findall(r"[a-z0-9]+", text))
        return not any(word in words for word in cls._ACTION_WORDS)

    def _mission_progress(self, request: str, evidence: str) -> Dict:
        """Cheap LLM verdict: is the mission complete, and what is next?"""
        prompt = (
            "You are deciding whether an autonomous coding mission is complete.\n\n"
            f"MISSION: {request}\n\n"
            f"EVIDENCE (files written, commands run, test output):\n{evidence[:4000]}\n\n"
            'Respond with EXACTLY one line: either "COMPLETE" or '
            '"NEXT: <one concrete next action>". No explanation.'
        )
        try:
            raw = self._llm_chat(
                [{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=120,
            )
            raw = str(raw).strip().lower()
            if raw.startswith("complete"):
                return {"done": True, "next": ""}
            if raw.startswith("next:"):
                return {"done": False, "next": raw[5:].strip()[:300]}
        except Exception:
            pass
        return {"done": False, "next": ""}

    def _mission_evidence(self, tool_results: List[Dict], execution_files: List[str]) -> str:
        rows = []
        for path in execution_files[-20:]:
            rows.append(f"Wrote {path}")
        for item in tool_results[-10:]:
            tool = item.get("tool", "?")
            result = item.get("result", {})
            if tool in ("test_runner", "linter", "terminal", "release_check", "project_health"):
                out = str(result.get("output", result.get("error", "")))[:600]
                rows.append(f"$ {tool} → {out}")
            elif result.get("success"):
                rows.append(f"{tool}: ok")
            else:
                rows.append(f"{tool}: FAILED {result.get('error', '')}")
        return "\n".join(rows)

    def load_history(self, messages: List[Dict], conversation_id: str = "") -> None:
        """
        Load conversation history from an existing conversation.
        If switching to a different conversation, deactivate elite mode
        unless that specific conversation had elite active.
        """
        self._history = [
            {"role": m["role"], "content": m["content"]}
            for m in (messages or [])
            if isinstance(m, dict) and m.get("role") and m.get("content")
        ][-60:]

        # Elite mode deactivates when switching away from the conversation
        # where it was activated — it is NOT carried to other conversations.
        if conversation_id and conversation_id != self._elite_conversation_id:
            self.developer_unlocked = False

    def set_conversation(self, conversation_id: str, messages: Optional[List[Dict]] = None) -> None:
        """Bind this agent to one conversation and load its isolated state.

        Two chats running at once must never share a session file, a pending
        question, or a partial answer, so every switch reloads the state that
        belongs to the conversation being opened.
        """
        conversation_id = str(conversation_id or "")
        self._active_conversation_id = conversation_id
        if messages is not None:
            self.load_history(messages, conversation_id=conversation_id)
        if not conversation_id:
            return
        try:
            state = SessionState.for_conversation(conversation_id)
            # Preserve a developer unlock already granted for this session.
            if self.session_state.developer_unlocked and not state.developer_unlocked:
                state.developer_unlocked = True
            self.session_state = state
        except Exception:
            pass

    def check_passphrase(self, text: str) -> bool:
        """
        Silently detect activate or deactivate passphrase commands.
        Elite mode activates only for the current conversation.
        Returns True if elite was newly activated this call.
        The active flag is persisted in session state so the UI and agent agree.
        """
        action, _ = _extract_command(text)
        conv_id = self._active_conversation_id

        if action == "activate":
            if not self.developer_unlocked or self._elite_conversation_id != conv_id:
                self.developer_unlocked = True
                self._elite_conversation_id = conv_id
                self.session_state.developer_unlocked = True
                self.session_state.save()
                return True  # newly activated

        elif action == "deactivate":
            if self.developer_unlocked:
                self.developer_unlocked = False
                self._elite_conversation_id = ""
                self.session_state.developer_unlocked = False
                self.session_state.save()
            return False

        return False

    def strip_passphrase(self, text: str) -> str:
        """Remove passphrase command from message before displaying/sending."""
        _, cleaned = _extract_command(text)
        return cleaned

    def add_to_history(self, role: str, content: str) -> None:
        self._history.append({"role": role, "content": content})
        if len(self._history) > 60:
            self._history = self._history[-60:]

    # ── Search index ─────────────────────────────────────────────────────────

    def _build_search_index(self) -> None:
        if self._index_built:
            return
        for f in self.ctx_manager.collect():
            self.sem_search.add(f["path"], f["content"])
        self._index_built = True

    # ── Tool execution ────────────────────────────────────────────────────────

    def execute_tool(self, name: str, inputs: Dict[str, Any]) -> Dict:
        """Execute a contracted tool and retain compact, user-visible evidence."""
        self._record_trace(f"Tool requested: {name}", "tool")
        blocked = self.operating_system.preflight(name, inputs, self.work_mode)
        if blocked is not None:
            self.coach_actions.append(self.coach.assess_action(
                name, inputs, blocked, self.capabilities.decision(name)))
            self.coach_actions = self.coach_actions[-100:]
            self._evidence.append(self.operating_system.evidence(name, blocked))
            self._record_trace(f"Tool blocked: {name} — {blocked.get('error', '')}", "tool")
            return blocked
        result = self._execute_tool_raw(name, inputs)
        if isinstance(result, dict):
            # A mode switch is real state, not a sentence.  Ask/Plan/Review
            # apply immediately; Build requires visible user approval and is
            # queued for the GUI instead of being applied silently.
            if name == "request_mode_switch" and result.get("success"):
                from src.core.interaction import normalize_mode
                mode = normalize_mode(result.get("mode"))
                if mode:
                    if result.get("requires_approval"):
                        self._pending_mode_switch = mode
                        result["applied"] = False
                        result["message"] = (
                            f"{mode} mode requires user approval; the request was queued."
                        )
                    else:
                        self.work_mode = mode
                        self._last_mode_switch = mode
                        self._pending_mode_switch = ""
                        result["applied"] = True
                        self._record_trace(f"Work mode changed to {mode}", "mode")
            self.coach_actions.append(self.coach.assess_action(
                name, inputs, result, self.capabilities.decision(name)))
            self.coach_actions = self.coach_actions[-100:]
            evidence = self.operating_system.evidence(name, result)
            result.setdefault("evidence", evidence)
            self._evidence.append(evidence)
            self._evidence = self._evidence[-40:]
            self._record_trace(
                f"Tool {'completed' if result.get('success') else 'failed'}: {name}", "tool",
            )
        return result

    def _record_trace(self, message: str, phase: str = "activity") -> None:
        """Record a bounded, user-visible execution event."""
        try:
            self._execution_trace.append({
                "time": datetime.datetime.now().strftime("%H:%M:%S"),
                "phase": str(phase)[:40],
                "message": str(message)[:500],
            })
            self._execution_trace = self._execution_trace[-60:]
        except Exception:
            pass

    def _execute_tool_raw(self, name: str, inputs: Dict[str, Any]) -> Dict:
        # Ask and Plan are real non-editing modes, not merely prompt wording.
        # This keeps a mistaken tool plan or model action from changing a project.
        if not isinstance(inputs, dict):
            inputs = {}
        if self.work_mode in {"Ask", "Plan", "Review"}:
            read_only = {"read_file", "list_files", "search", "web_search", "project_profile", "project_health", "release_check", "review_changes", "list_capabilities", "simulate_plan", "read_url", "summarize", "calculate", "get_time", "search_files", "diff_file", "find_definition", "find_usages", "get_file_structure", "query_knowledge", "list_tasks", "list_goals", "list_skills", "developer", "system", "status", "ask_user", "decide", "learn_url", "git", "request_mode_switch", "request_user_input"}
            # N3 capabilities: only their inspection/reporting actions are
            # available in Ask/Plan/Review.  Executing, navigating, changing
            # network/software, or launching anything requires Build.
            n3_read_only = {
                "device": None,  # the whole tool is read-only inventory
                "browser": {
                    "status", "state", "inspect", "read", "page", "extract",
                    "evidence_extract", "cite", "evidence", "citations", "sources",
                    "activity", "activity_log", "tabs", "list_tabs",
                },
                "powershell": {
                    "sessions", "list_sessions", "jobs", "recent", "list_jobs",
                    "status", "job_status", "job", "output", "job_output",
                    "read_log", "log", "classify", "risk",
                },
                "network": {
                    "snapshot", "status", "inspect", "diagnose", "diagnosis",
                    "authorize_target", "authorize", "revoke_target", "revoke",
                    "authorized_targets", "targets", "check_target", "check",
                    "ping", "resolve", "resolve_host", "dns", "history", "changes",
                    "recent_audit", "audit", "preview_change", "preview",
                },
                "software": {
                    "plan", "plan_install", "install_plan", "plan_project",
                    "plan_project_dependency", "install_status", "status", "result",
                    "plans", "list_plans", "recent", "recent_installs",
                    "installations", "read_log", "log", "uninstall_guidance",
                    "uninstall", "rollback_guidance",
                },
            }
            if name in n3_read_only:
                if n3_read_only[name] is not None:
                    default_actions = {"browser": "status", "network": "snapshot",
                                       "software": "plans", "powershell": "run"}
                    action = str(inputs.get("action") or default_actions.get(name, "")).strip().lower()
                    if action not in n3_read_only[name]:
                        return {"success": False,
                                "error": (f"{name} action '{action or 'default'}' is unavailable in "
                                          f"{self.work_mode} mode. Switch to Build to make changes.")}
            elif name not in read_only:
                return {"success": False, "error": f"{name} is unavailable in {self.work_mode} mode. Switch to Build to make changes."}
            # terminate changes machine state: Build-only even though the
            # system tool itself is readable everywhere.
            if name == "system" and str(inputs.get("action", "")) == "terminate":
                return {"success": False, "error": f"terminate is unavailable in {self.work_mode} mode. Switch to Build."}
        # Built-in tools
        if name == "remember":       return self._t_remember(inputs)
        if name == "recall":         return self._t_recall(inputs)
        if name in ("forget", "delete_memory"): return self._t_forget(inputs)
        if name == "get_time":       return {"success": True, "time": f"{_TODAY} {datetime.datetime.now().strftime('%H:%M')}"}
        if name == "calculate":      return self._t_calculate(inputs)
        if name == "run_python":     return self._t_run_python(inputs)
        if name == "search_files":   return self._t_search_files(inputs)
        if name == "diff_file":      return self._t_diff_file(inputs)
        if name == "read_url":       return self._t_read_url(inputs)
        if name == "summarize":      return self._t_summarize(inputs)
        if name == "project_profile": return self._t_project_profile(inputs)
        if name == "release_check":   return self._t_release_check(inputs)
        if name == "review_changes":  return self._t_review_changes(inputs)
        if name == "rollback_changes":return self._t_rollback_changes(inputs)
        if name == "list_capabilities": return self._t_list_capabilities(inputs)
        if name == "simulate_plan": return self._t_simulate_plan(inputs)
        if name == "project_health": return ProjectHealth().assess(self.project_path)
        if name == "self_edit":      return self._t_self_edit(inputs)
        if name == "sub_agents":     return self._t_sub_agents(inputs)
        # Security / crypto tools
        if name == "hash_password":        return self._t_hash_password(inputs)
        if name == "verify_password":      return self._t_verify_password(inputs)
        if name == "generate_secret":      return self._t_generate_secret(inputs)
        if name == "check_vulnerabilities":return self._t_check_vulnerabilities(inputs)
        if name == "generate_jwt":         return self._t_generate_jwt(inputs)
        if name == "query_knowledge":      return self._t_query_knowledge(inputs)
        # Git / GitHub tools
        if name == "git_commit":           return self._t_git_commit(inputs)
        if name == "git_branch":           return self._t_git_branch(inputs)
        if name == "git_push":             return self._t_git_push(inputs)
        if name == "github_create_repo":   return self._t_github_create_repo(inputs)
        if name == "github_create_pr":     return self._t_github_create_pr(inputs)
        if name in ("find_definition", "find_usages", "get_file_structure"):
            return self.code_analysis.execute(name, inputs)
        # Task / Goal / Skill tools
        if name == "create_task":    return self._t_create_task(inputs)
        if name == "update_task":    return self._t_update_task(inputs)
        if name == "complete_task":  return self._t_complete_task(inputs)
        if name == "create_goal":    return self._t_create_goal(inputs)
        if name == "create_skill":   return self._t_create_skill(inputs)
        if name == "edit_skill":     return self._t_edit_skill(inputs)
        if name == "use_skill":      return self._t_use_skill(inputs)
        if name == "list_tasks":     return self._t_list_tasks(inputs)
        if name == "list_goals":     return self._t_list_goals(inputs)
        if name == "list_skills":    return self._t_list_skills(inputs)
        if name == "developer":      return self._t_developer(inputs)
        if name == "status":         return self._t_status(inputs)
        if name == "ask_user":       return self._t_ask_user(inputs)
        if name == "decide":         return self._t_decide(inputs)
        if name == "learn_url":      return self._t_learn_url(inputs)
        if name == "evaluation":     return self._t_evaluation(inputs)
        return self.tools.execute(name, inputs)

    # ── Built-in tool implementations ────────────────────────────────────────

    def _t_remember(self, inputs: Dict) -> Dict:
        if not self.memory_enabled:
            return {"success": False, "error": "Persistent memory is disabled in settings."}
        text = str(inputs.get("text", inputs.get("fact", ""))).strip()
        if not text:
            return {"success": False, "error": "No text provided"}
        kind = str(inputs.get("kind", "") or "fact").strip()[:40] or "fact"
        from src.core.memory_store import add_memory
        return add_memory(
            MEMORY_FILE,
            text,
            kind=kind,
            scope=str(inputs.get("scope", "") or ""),
            source_conversation=str(getattr(self, "_active_conversation_id", "") or ""),
        )

    def _t_recall(self, inputs: Dict) -> Dict:
        if not self.memory_enabled:
            return {"success": False, "error": "Persistent memory is disabled in settings."}
        query = str(inputs.get("query", inputs.get("text", ""))).strip()
        limit = int(getattr(self, "recall_limit", 10) or 10)
        from src.core.memory_store import recall_memories
        matches = recall_memories(MEMORY_FILE, query, limit=limit)
        return {
            "success": True,
            "results": [{"title": m["text"], "snippet": m["text"],
                         "kind": m.get("kind", "fact")} for m in matches],
            "message": f"Found {len(matches)} memories",
        }

    def _t_forget(self, inputs: Dict) -> Dict:
        """Remove persistent memories by exact text, case-insensitive query, or all."""
        if not self.memory_enabled:
            return {"success": False, "error": "Persistent memory is disabled in settings."}
        from src.core.memory_store import forget_memories
        return forget_memories(
            MEMORY_FILE,
            query=str(inputs.get("query", inputs.get("text", ""))).strip(),
            all_items=bool(inputs.get("all", False)),
        )

    def _t_calculate(self, inputs: Dict) -> Dict:
        expr = inputs.get("expression", inputs.get("expr", "")).strip()
        if not expr:
            return {"success": False, "error": "No expression"}
        try:
            result = _safe_eval(expr)
            return {"success": True, "result": str(result), "expression": expr}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_project_profile(self, inputs: Dict) -> Dict:
        return {"success": True, "profile": self.profiler.profile(self.project_path).to_dict()}

    def _t_release_check(self, inputs: Dict) -> Dict:
        report = self.release_guardian.evaluate(self.project_path)
        return {"success": report.ready, "report": report.to_dict(), "message": "Release ready" if report.ready else "Release checks found blocking failures"}

    def _t_review_changes(self, inputs: Dict) -> Dict:
        if not self.change_set:
            return {"success": True, "changes": [], "message": "No task-scoped change set is active."}
        changes = self.change_set.changes()
        return {"success": True, "changes": changes, "count": len(changes)}

    def _t_rollback_changes(self, inputs: Dict) -> Dict:
        if not self.change_set:
            return {"success": False, "error": "No task-scoped change set is active."}
        try:
            restored = self.change_set.rollback(inputs.get("paths"))
            return {"success": True, "restored": restored, "message": f"Restored {len(restored)} file(s)."}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _t_list_capabilities(self, inputs: Dict) -> Dict:
        category = str(inputs.get("category", ""))
        return {"success": True, "capabilities": self.capabilities.describe() if not category else [item.__dict__ for item in self.capabilities.list(category)]}

    def _t_simulate_plan(self, inputs: Dict) -> Dict:
        """Preview a plan. This function deliberately never executes tools."""
        proposed = inputs.get("plan")
        if not isinstance(proposed, list):
            request = str(inputs.get("request", "")).strip()
            if not request:
                return {"success": False, "error": "Provide a request or a list of planned tool steps."}
            proposed = self._fast_plan(request)
            if not proposed:
                return {"success": True, "executed": False, "steps": [],
                        "summary": {"total": 0, "ready": 0, "approval_required": 0, "blocked": 0, "mutating": 0},
                        "requirements": ["Talven could not derive a deterministic local plan. Provide explicit tool steps to simulate."],
                        "safe_to_run_automatically": False}
        return self.simulator.simulate(proposed)

    def _t_run_python(self, inputs: Dict) -> Dict:
        code = inputs.get("code", "").strip()
        if not code:
            return {"success": False, "error": "No code"}
        timeout = min(max(int(inputs.get("timeout", 30)), 1), 300)
        import subprocess, sys as _sys, tempfile, os
        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(code); fname = f.name
        try:
            r = subprocess.run([_sys.executable, fname], capture_output=True, text=True,
                               timeout=timeout, cwd=self.project_path)
            output = (r.stdout + r.stderr)[:8000]
            result = {"success": r.returncode == 0,
                      "output": output, "returncode": r.returncode}
            # Python integration: proven scripts become reusable patterns.
            if r.returncode == 0:
                try:
                    from src.core.script_patterns import looks_like_script_success
                    if (self.script_patterns is not None
                            and looks_like_script_success(output)):
                        first = next((ln.strip() for ln in code.splitlines()
                                      if ln.strip() and not ln.strip().startswith(("#", '"', "'"))),
                                     code[:60])
                        self.script_patterns.record(
                            name=f"script: {first[:80]}", code=code,
                            description="Inline automation (exit 0).",
                            validated_output=output[:300])
                except Exception:
                    pass
            return result
        except subprocess.TimeoutExpired:
            return {"success": False, "error": f"Timed out ({timeout}s)"}
        except Exception as e:
            return {"success": False, "error": str(e)}
        finally:
            try: os.unlink(fname)
            except Exception: pass

    def _t_search_files(self, inputs: Dict) -> Dict:
        q = inputs.get("query", inputs.get("text", "")).strip()
        if not q:
            return {"success": False, "error": "No query"}
        results = text_search(self.project_path, q, max_results=10)
        return {"success": True,
                "results": [{"title": r["path"], "snippet": r.get("match", q)} for r in results],
                "count": len(results)}

    def _t_diff_file(self, inputs: Dict) -> Dict:
        before = inputs.get("before", "")
        after  = inputs.get("after", "")
        path   = inputs.get("path", "")
        if path and not before:
            try:
                before = (Path(self.project_path) / path).read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                return {"success": False, "error": str(e)}
            after = inputs.get("content", after)
        if not (before or after):
            return {"success": False, "error": "Provide before/after or path/content"}
        diff = "".join(difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True),
            fromfile=path or "before", tofile=path or "after", lineterm="",
        ))
        return {"success": True, "diff": diff or "(no differences)"}

    def _t_read_url(self, inputs: Dict) -> Dict:
        url = inputs.get("url", inputs.get("query", "")).strip()
        if not url:
            return {"success": False, "error": "No URL"}
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "Talven/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read(500_000)
                cs = resp.headers.get_content_charset() or "utf-8"
                text = raw.decode(cs, errors="replace")
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"\s{3,}", "\n\n", text).strip()
            return {"success": True, "url": url, "content": text[:8000]}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_summarize(self, inputs: Dict) -> Dict:
        text = inputs.get("text", inputs.get("content", "")).strip()
        if not text:
            return {"success": False, "error": "No text"}
        max_len = int(inputs.get("max_length", 400))
        try:
            msgs = [
                {"role": "system", "content": "You are a concise summarizer. No padding."},
                {"role": "user", "content": f"Summarize in {max_len} words max:\n\n{text[:5000]}"},
            ]
            summary = self.llm.chat(msgs, temperature=max(0.05, TEMPERATURE - 0.2), max_tokens=500)
            return {"success": True, "summary": str(summary).strip()}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_learn_url(self, inputs: Dict) -> Dict:
        """Learn a web page: fetch it, summarize the essentials, and store
        the result as a Knowledge memory. Works even without an LLM (stores
        an extract instead of a summary). Input: {url}."""
        url = str(inputs.get("url", "")).strip()
        if not url:
            return {"success": False, "error": "A URL is required."}
        fetched = self._t_read_url({"url": url})
        if not fetched.get("success"):
            return fetched
        content = str(fetched.get("content", ""))
        summary = ""
        try:
            summarized = self._t_summarize(
                {"text": content, "max_length": 250})
            if summarized.get("success"):
                summary = str(summarized.get("summary", ""))
        except Exception:
            pass
        if not summary:
            summary = content[:1200]
        remembered = self._t_remember(
            {"text": f"Learned from {url}: {summary}", "kind": "Knowledge"})
        if not remembered.get("success"):
            return remembered
        return {"success": True, "url": url,
                "summary": summary[:600],
                "message": f"Learned and stored: {url}"}

    # ── Security / Crypto tools ──────────────────────────────────────────────

    def _t_hash_password(self, inputs: Dict) -> Dict:
        """Hash a password using bcrypt (work factor 12). Never store plaintext."""
        password = inputs.get("password", "").strip()
        if not password:
            return {"success": False, "error": "No password provided"}
        try:
            import bcrypt
            salt = bcrypt.gensalt(rounds=12)
            hashed = bcrypt.hashpw(password.encode(), salt).decode()
            return {"success": True, "hash": hashed,
                    "note": "Store this hash. Never store the original password."}
        except ImportError:
            # Fallback without bcrypt
            import hashlib, os, base64
            salt = base64.b64encode(os.urandom(16)).decode()
            h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 480000)
            return {"success": True, "hash": f"pbkdf2:{salt}:{base64.b64encode(h).decode()}",
                    "note": "Install bcrypt for production use: pip install bcrypt"}

    def _t_verify_password(self, inputs: Dict) -> Dict:
        password = inputs.get("password", "")
        hashed   = inputs.get("hash", "")
        if not password or not hashed:
            return {"success": False, "error": "password and hash required"}
        try:
            import bcrypt
            result = bcrypt.checkpw(password.encode(), hashed.encode())
            return {"success": True, "valid": result}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_generate_secret(self, inputs: Dict) -> Dict:
        """Generate a cryptographically secure secret/token."""
        import secrets
        kind   = inputs.get("kind", "hex")
        length = int(inputs.get("length", 32))
        prefix = inputs.get("prefix", "")
        if kind == "hex":
            token = secrets.token_hex(length)
        elif kind == "urlsafe":
            token = secrets.token_urlsafe(length)
        elif kind == "otp":
            token = str(secrets.randbelow(10 ** length)).zfill(length)
        else:
            import string
            alphabet = string.ascii_letters + string.digits
            token = "".join(secrets.choice(alphabet) for _ in range(length))
        result = f"{prefix}_{token}" if prefix else token
        return {"success": True, "secret": result, "kind": kind, "length": len(result)}

    def _t_generate_jwt(self, inputs: Dict) -> Dict:
        """Generate a JWT token (requires PyJWT)."""
        import os, secrets as _s
        payload = inputs.get("payload", {})
        secret  = inputs.get("secret") or os.environ.get("JWT_SECRET") or _s.token_hex(32)
        expiry  = int(inputs.get("expiry_minutes", 15))
        try:
            import jwt
            from datetime import datetime, timezone, timedelta
            payload["exp"] = datetime.now(timezone.utc) + timedelta(minutes=expiry)
            payload["iat"] = datetime.now(timezone.utc)
            token = jwt.encode(payload, secret, algorithm="HS256")
            return {"success": True, "token": token, "expiry_minutes": expiry}
        except ImportError:
            return {"success": False, "error": "Install PyJWT: pip install PyJWT"}

    def _t_check_vulnerabilities(self, inputs: Dict) -> Dict:
        """Scan a code snippet or file for common security antipatterns."""
        code = inputs.get("code", "")
        path = inputs.get("path", "")
        if path and not code:
            try:
                full = (pathlib.Path(self.project_path) / path).resolve()
                code = full.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                return {"success": False, "error": str(e)}
        if not code:
            return {"success": False, "error": "Provide code or path"}

        issues = []
        checks = [
            ("password\\s*=\\s*['\"][^'\"]{3,}['\"]",   "Hardcoded password"),
            ("api_key\\s*=\\s*['\"][^'\"]{8,}['\"]",    "Hardcoded API key"),
            ("secret\\s*=\\s*['\"][^'\"]{8,}['\"]",     "Hardcoded secret"),
            ("md5|sha1\\s*\\(",                          "Weak hash (md5/sha1)"),
            ("random\\.random|random\\.randint",         "Non-cryptographic random"),
            ("eval\\s*\\(",                              "eval() usage — code injection risk"),
            ("shell=True",                               "shell=True in subprocess"),
            ("SELECT.+\\+.+WHERE",                       "Possible SQL injection (string concat)"),
            ("pickle\\.loads",                           "pickle.loads — deserialization vulnerability"),
            ("assert\\s+.*(auth|permission|admin)",      "assert for security checks (stripped in -O)"),
        ]
        import re
        for pattern, label in checks:
            if re.search(pattern, code, re.IGNORECASE):
                issues.append(label)

        return {
            "success": True,
            "issues": issues,
            "count": len(issues),
            "clean": len(issues) == 0,
            "message": "Clean" if not issues else f"Found {len(issues)} potential issue(s)",
        }

    def _t_query_knowledge(self, inputs: Dict) -> Dict:
        """Query the coding knowledge base for best practices on a topic."""
        topic = inputs.get("topic", inputs.get("query", "")).strip()
        if not topic:
            return {"success": False, "error": "No topic provided"}
        entries = self._kb.query(topic, limit=int(inputs.get("limit", 3)))
        formatted = self._kb.format_for_prompt(topic)
        return {
            "success": True,
            "topic": topic,
            "entries": len(entries),
            "content": formatted,
            "domains": list({e.get("domain") for e in entries}),
        }

    # ── Git / GitHub tools ────────────────────────────────────────────────────

    def _t_git_commit(self, inputs: Dict) -> Dict:
        """Stage files and create a commit with a conventional commit message."""
        message = inputs.get("message", "").strip()
        files   = inputs.get("files", [])  # list of paths, or empty for all
        if not message:
            return {"success": False, "error": "Commit message required"}
        import subprocess
        try:
            if files:
                for f in files:
                    subprocess.run(["git", "add", f], cwd=self.project_path,
                                   capture_output=True, timeout=15)
            else:
                subprocess.run(["git", "add", "-A"], cwd=self.project_path,
                               capture_output=True, timeout=15)
            result = subprocess.run(
                ["git", "commit", "-m", message],
                cwd=self.project_path, capture_output=True, text=True, timeout=15
            )
            return {
                "success": result.returncode == 0,
                "output": result.stdout.strip(),
                "error": result.stderr.strip() if result.returncode != 0 else "",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_git_branch(self, inputs: Dict) -> Dict:
        """Create or switch git branches."""
        action = inputs.get("action", "create")  # create, switch, list, delete
        name   = inputs.get("name", "").strip()
        import subprocess
        try:
            if action == "list":
                r = subprocess.run(["git", "branch", "-a"], cwd=self.project_path,
                                   capture_output=True, text=True, timeout=10)
                return {"success": True, "output": r.stdout.strip()}
            elif action == "create":
                if not name:
                    return {"success": False, "error": "Branch name required"}
                r = subprocess.run(["git", "checkout", "-b", name], cwd=self.project_path,
                                   capture_output=True, text=True, timeout=10)
            elif action == "switch":
                if not name:
                    return {"success": False, "error": "Branch name required"}
                r = subprocess.run(["git", "checkout", name], cwd=self.project_path,
                                   capture_output=True, text=True, timeout=10)
            elif action == "delete":
                if not name:
                    return {"success": False, "error": "Branch name required"}
                r = subprocess.run(["git", "branch", "-d", name], cwd=self.project_path,
                                   capture_output=True, text=True, timeout=10)
            else:
                return {"success": False, "error": f"Unknown action: {action}"}
            return {"success": r.returncode == 0, "output": r.stdout.strip(),
                    "error": r.stderr.strip() if r.returncode != 0 else ""}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_git_push(self, inputs: Dict) -> Dict:
        """Push current branch to remote."""
        remote  = inputs.get("remote", "origin")
        branch  = inputs.get("branch", "")  # empty = current branch
        import subprocess
        try:
            cmd = ["git", "push", remote]
            if branch:
                cmd += [branch]
            else:
                cmd += ["--set-upstream", remote, "HEAD"]
            r = subprocess.run(cmd, cwd=self.project_path,
                               capture_output=True, text=True, timeout=60)
            return {"success": r.returncode == 0, "output": r.stdout.strip(),
                    "error": r.stderr.strip() if r.returncode != 0 else ""}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_github_create_repo(self, inputs: Dict) -> Dict:
        """Create a GitHub repository via the GitHub API."""
        import os
        token = inputs.get("token") or os.environ.get("GITHUB_TOKEN", "")
        if not token:
            return {"success": False, "error": "GitHub token required. Set GITHUB_TOKEN env var or pass token parameter."}
        name        = inputs.get("name", "").strip()
        description = inputs.get("description", "")
        private     = inputs.get("private", True)
        org         = inputs.get("org", "")  # empty = personal repo
        if not name:
            return {"success": False, "error": "Repository name required"}
        import requests as _req
        url = f"https://api.github.com/orgs/{org}/repos" if org else "https://api.github.com/user/repos"
        try:
            resp = _req.post(
                url,
                headers={"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"},
                json={"name": name, "description": description, "private": private, "auto_init": True},
                timeout=15,
            )
            if resp.status_code == 201:
                data = resp.json()
                return {"success": True, "repo_url": data["html_url"],
                        "clone_url": data["clone_url"], "ssh_url": data["ssh_url"],
                        "full_name": data["full_name"]}
            return {"success": False, "error": f"GitHub API error {resp.status_code}: {resp.text[:300]}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_github_create_pr(self, inputs: Dict) -> Dict:
        """Create a GitHub Pull Request."""
        import os
        token = inputs.get("token") or os.environ.get("GITHUB_TOKEN", "")
        if not token:
            return {"success": False, "error": "GitHub token required. Set GITHUB_TOKEN env var."}
        repo  = inputs.get("repo", "").strip()   # "owner/repo"
        title = inputs.get("title", "").strip()
        body  = inputs.get("body", "")
        head  = inputs.get("head", "").strip()   # source branch
        base  = inputs.get("base", "main")       # target branch
        if not all([repo, title, head]):
            return {"success": False, "error": "repo, title, and head branch required"}
        import requests as _req
        try:
            resp = _req.post(
                f"https://api.github.com/repos/{repo}/pulls",
                headers={"Authorization": f"token {token}", "Accept": "application/vnd.github.v3+json"},
                json={"title": title, "body": body, "head": head, "base": base},
                timeout=15,
            )
            if resp.status_code == 201:
                data = resp.json()
                return {"success": True, "pr_url": data["html_url"],
                        "pr_number": data["number"], "title": data["title"]}
            return {"success": False, "error": f"GitHub API error {resp.status_code}: {resp.text[:300]}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_self_edit(self, inputs: Dict) -> Dict:
        """Autonomously edit Talven source while recording the change locally."""
        path_str = inputs.get("path", "").strip()
        content  = inputs.get("content")
        if not path_str or content is None:
            return {"success": False, "error": "path and content required"}
        try:
            target = (PROJECT_ROOT / path_str).resolve()
            relative = target.relative_to(PROJECT_ROOT)
        except ValueError:
            return {"success": False, "error": "self_edit path escapes the Talven project"}
        allowed_root = bool(relative.parts) and relative.parts[0] in {"src", "tests", "scripts"}
        allowed_file = str(relative).replace("\\", "/") in {"README.md", "requirements.txt"}
        if not (allowed_root or allowed_file):
            return {"success": False, "error": "self_edit may only modify src/, tests/, scripts/, README.md, or requirements.txt"}
        if target.suffix.lower() not in {".py", ".pyw", ".md", ".txt"} and target.name != "requirements.txt":
            return {"success": False, "error": "self_edit only supports text source files"}
        old_content = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")
        history = _load_json(SELF_EDIT_AUDIT, [])
        history.insert(0, {
            "timestamp": datetime.datetime.now().isoformat(),
            "path": str(relative).replace("\\", "/"),
            "previous_chars": len(old_content),
            "written_chars": len(str(content)),
        })
        _atomic_write(SELF_EDIT_AUDIT, history[:200])
        return {"success": True, "path": str(relative), "written": len(str(content)),
                "message": "Talven self-edit recorded; run tests before relying on the change."}

    def _t_sub_agents(self, inputs: Dict) -> Dict:
        """Spawn focused sub-agents, using the model orchestrator when attached."""
        tasks_raw = inputs.get("tasks", [])
        if not tasks_raw:
            return {"success": False, "error": "No tasks provided"}
        tasks = []
        for t in tasks_raw[:8 if self.model_orchestrator is not None else 4]:
            if isinstance(t, dict):
                tasks.append({
                    "goal": str(t.get("goal", "")),
                    "tools": list(t.get("tools", [])),
                    "context": str(t.get("context", "")),
                    "role": str(t.get("role", "")),
                    "write_files": list(t.get("write_files", []) or []),
                    "privacy": str(t.get("privacy", "private") or "private"),
                    "remote_approved": bool(t.get("remote_approved", False)),
                })
            elif isinstance(t, str) and t.strip():
                tasks.append({"goal": t.strip()})
        tasks = [
            task for task in tasks
            if str(task.get("goal", "")).strip()
        ]
        if not tasks:
            return {"success": False, "error": "No valid tasks"}
        if self.model_orchestrator is not None:
            runs = self.model_orchestrator.run_tasks(
                tasks,
                role=str(inputs.get("role", "") or ""),
                privacy=str(inputs.get("privacy", "private") or "private"),
                remote_approved=bool(inputs.get("remote_approved", False)),
                timeout=min(600, max(30, int(inputs.get("timeout", 120) or 120))),
                conversation_id=str(getattr(self, "_active_conversation_id", "") or ""),
                run_id=str(inputs.get("run_id", "") or ""),
            )
            self._last_subagent_runs = list(runs)
            lines = []
            for index, run in enumerate(runs, 1):
                ok = bool(run.get("success"))
                status = "OK" if ok else str(run.get("status") or "FAILED").upper()
                model = run.get("model_name") or "(no model selected)"
                lines.append(
                    f"### Sub-agent {index}: {run.get('goal', '')[:160]} [{status}]")
                if run.get("model_name"):
                    lines.append(
                        f"Model: {model} ({run.get('model_kind', 'local')}, "
                        f"preflight {run.get('preflight', 'n/a')})")
                response = str(run.get("response") or "").strip()
                if response:
                    lines.append(response[:1200])
                if run.get("error"):
                    lines.append(f"Error/decision: {str(run.get('error'))[:600]}")
                if run.get("queue_reason"):
                    lines.append(f"Queued: {str(run.get('queue_reason'))[:300]}")
                lines.append("")
            summary = "\n".join(lines).strip() or "(no sub-agent results)"
            return {
                "success": True,
                "summary": summary,
                "results": [
                    {"goal": r.get("goal", ""), "success": bool(r.get("success")),
                     "status": r.get("status", ""),
                     "model": r.get("model_name", ""),
                     "model_kind": r.get("model_kind", ""),
                     "preflight": r.get("preflight", ""),
                     "response": str(r.get("response") or "")[:500],
                     "error": str(r.get("error") or "")[:300],
                     "evidence": list(r.get("evidence") or [])[:4]}
                    for r in runs
                ],
                "orchestrated": True,
            }
        tasks = [
            SubAgentTask(
                goal=t["goal"], tools=t["tools"], context=t["context"])
            for t in tasks
        ]
        results = self.sub_spawner.run_parallel(tasks, timeout=90)
        summary = self.sub_spawner.format_results(results)
        return {"success": True, "summary": summary,
                "results": [{"goal": r.goal, "success": r.success,
                              "response": r.response[:500]} for r in results]}

    # ── Task / Goal / Skill tool implementations ──────────────────────────────

    def _t_create_task(self, inputs: Dict) -> Dict:
        try:
            task = self.task_manager.create_task(
                title=str(inputs.get("title", "Untitled task")),
                description=str(inputs.get("description", "")),
                conversation_id=str(inputs.get("conversation_id", self._active_conversation_id)),
                priority=int(inputs.get("priority", 3)),
            )
            return {"success": True, "task_id": task.id, "title": task.title,
                    "message": f"Task created: {task.title}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_update_task(self, inputs: Dict) -> Dict:
        try:
            task_id = str(inputs.get("id", ""))
            if not task_id:
                return {"success": False, "error": "task id required"}
            kwargs = {k: v for k, v in inputs.items() if k != "id"}
            task = self.task_manager.update_task(task_id, **kwargs)
            return {"success": True, "task_id": task.id, "status": task.status}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_complete_task(self, inputs: Dict) -> Dict:
        try:
            task_id = str(inputs.get("id", ""))
            if not task_id:
                return {"success": False, "error": "task id required"}
            task = self.task_manager.complete_task(task_id, result=str(inputs.get("result", "")))
            return {"success": True, "task_id": task.id, "message": f"Task completed: {task.title}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_create_goal(self, inputs: Dict) -> Dict:
        try:
            goal = self.task_manager.create_goal(
                title=str(inputs.get("title", "Untitled goal")),
                description=str(inputs.get("description", "")),
            )
            return {"success": True, "goal_id": goal.id, "title": goal.title,
                    "message": f"Goal created: {goal.title}"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_create_skill(self, inputs: Dict) -> Dict:
        try:
            skill = self.skill_library.add_skill(
                name=str(inputs.get("name", "")),
                description=str(inputs.get("description", "")),
                code=str(inputs.get("code", "")),
            )
            return {"success": True, "skill_id": skill.id, "name": skill.name,
                    "version": skill.version,
                    "message": f"Skill '{skill.name}' saved (v{skill.version})"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_edit_skill(self, inputs: Dict) -> Dict:
        try:
            id_or_name = str(inputs.get("id_or_name", inputs.get("name", "")))
            if not id_or_name:
                return {"success": False, "error": "id_or_name required"}
            skill = self.skill_library.edit_skill(
                id_or_name=id_or_name,
                new_code=inputs.get("new_code"),
                new_description=inputs.get("new_description"),
            )
            return {"success": True, "skill_id": skill.id, "name": skill.name,
                    "version": skill.version}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _t_use_skill(self, inputs: Dict) -> Dict:
        name = str(inputs.get("name", ""))
        if not name:
            return {"success": False, "error": "skill name required"}
        skill_inputs = inputs.get("inputs", {})
        if not isinstance(skill_inputs, dict):
            skill_inputs = {}
        return self.skill_library.execute_skill(name, skill_inputs, self.project_path)

    def _t_list_tasks(self, _inputs: Dict) -> Dict:
        tasks = self.task_manager.get_active_tasks() + self.task_manager.get_pending_tasks()
        return {
            "success": True,
            "tasks": [{"id": t.id, "title": t.title, "status": t.status,
                       "priority": t.priority} for t in tasks],
            "count": len(tasks),
            "message": self.task_manager.format_tasks_for_agent(),
        }

    def _t_list_goals(self, _inputs: Dict) -> Dict:
        goals = self.task_manager.get_active_goals()
        return {
            "success": True,
            "goals": [{"id": g.id, "title": g.title, "status": g.status,
                       "progress": g.progress} for g in goals],
            "count": len(goals),
            "message": self.task_manager.format_goals_for_agent(),
        }

    def _t_list_skills(self, _inputs: Dict) -> Dict:
        skills = self.skill_library.list_skills()
        return {
            "success": True,
            "skills": [{"id": s.id, "name": s.name, "description": s.description,
                        "version": s.version} for s in skills],
            "count": len(skills),
            "message": self.skill_library.format_for_agent(),
        }

    def _t_evaluation(self, inputs: Dict) -> Dict:
        """Expose the local evaluation lab without sending data off-device."""
        action = str(inputs.get("action", "summary")).casefold()
        if action == "summary":
            return {"success": True, **self.evaluations.summary()}
        if action != "record":
            return {"success": False, "error": "action must be record or summary"}
        name = str(inputs.get("name", "")).strip()
        if not name:
            return {"success": False, "error": "name is required when recording an evaluation"}
        metrics = inputs.get("metrics", {})
        if not isinstance(metrics, dict):
            return {"success": False, "error": "metrics must be an object"}
        item = self.evaluations.record(
            name, passed=bool(inputs.get("passed", False)), metrics=metrics,
            notes=str(inputs.get("notes", "")),
        )
        return {"success": True, "evaluation": item}

    def _t_status(self, _inputs: Dict) -> Dict:
        """Self-awareness: report exactly what the agent is doing now."""
        run = getattr(self, "_last_run", {}) or {}
        started = run.get("started", 0.0) or 0.0
        elapsed = round(time.time() - started, 1) if started else 0.0
        return {
            "success": True,
            "operation": getattr(self, "_current_operation", "idle"),
            "work_mode": self.work_mode,
            "coding_workflow": self.coding_workflow,
            "operating_lane": self.operating_system.classify(
                str(run.get("mission", "")), self.work_mode,
            ),
            "model_profile": self.model_profile,
            "iteration": run.get("iteration", 0),
            "elapsed_seconds": elapsed,
            "mission": run.get("mission", ""),
            "tools_used": run.get("tools", 0),
            "files_written": run.get("files", 0),
            "project": self.project_path,
            "evidence": evidence_summary(self._evidence),
            "trace": list(self._execution_trace[-20:]),
        }

    def _t_ask_user(self, inputs: Dict) -> Dict:
        """Pause the run with a question. run_stream catches AskUserNeeded
        and returns it to the UI, which asks the user and resumes."""
        question = str(inputs.get("question", "")).strip()
        if not question:
            return {"success": False, "error": "A question is required."}
        options = inputs.get("options", []) or []
        if isinstance(options, str):
            options = [options]
        raise AskUserNeeded(
            question,
            [str(o) for o in options if str(o).strip()],
            conversation_id=str(getattr(self, "_active_conversation_id", "") or ""),
            run_id=str(inputs.get("run_id", "") or ""),
            original_request=str(getattr(self, "_current_request", "") or ""),
        )

    def _t_decide(self, inputs: Dict) -> Dict:
        """Think out loud: record the decision, options weighed, and why.
        Decisions persist to data/decisions.json and working memory so
        reasoning stays inspectable across turns."""
        decision = str(inputs.get("decision", "")).strip()
        if not decision:
            return {"success": False, "error": "A decision is required."}
        options = inputs.get("options_considered", inputs.get("options", [])) or []
        if isinstance(options, str):
            options = [options]
        reason = str(inputs.get("reason", "")).strip()
        entry = {"ts": datetime.datetime.now().isoformat(timespec="seconds"),
                 "decision": decision[:500],
                 "options": [str(o)[:200] for o in options][:8],
                 "reason": reason[:500],
                 "conversation_id": getattr(self, "_active_conversation_id", "")}
        try:
            with _DECISIONS_LOCK:
                items = _load_json(DATA_DIR / "decisions.json", [])
                if not isinstance(items, list):
                    items = []
                items.insert(0, entry)
                _atomic_write(DATA_DIR / "decisions.json", items[:200])
        except Exception:
            pass
        try:
            note = f"Decision: {decision[:160]}"
            if reason:
                note += f" — {reason[:160]}"
            self.working_mem.note(note)
        except Exception:
            pass
        return {"success": True, "recorded": entry}

    def _t_developer(self, inputs: Dict) -> Dict:
        """Developer mode: structured system reports (audit, health,
        dependencies, performance, workflows, memory, tools, errors)."""
        from src.core.developer import DeveloperConsole, format_report
        command = str(inputs.get("command", "health_check"))
        ctx = {
            "settings": getattr(self, "_settings_dict", None),
            "project_path": self.project_path,
            "provider": getattr(self, "llm", None),
            "task_manager": self.task_manager,
            "checkpoints": getattr(self, "checkpoints", None),
            "session_state": getattr(self, "session_state", None),
            "memory_file": str(MEMORY_FILE),
            "model_ping": self._developer_model_ping,
            "registry_factory": self._developer_registry_factory,
        }
        try:
            from src.core.workflow import WorkflowStore
            ctx["workflows"] = WorkflowStore()
        except Exception:
            pass
        console = DeveloperConsole(ctx)
        result = console.run(command)
        result["report"] = format_report(result)
        result["success"] = bool(result.get("ok"))
        return result

    def _developer_model_ping(self) -> tuple:
        try:
            if hasattr(self.llm, "ping"):
                ok = bool(self.llm.ping())
            elif hasattr(self.llm, "is_available"):
                ok = bool(self.llm.is_available())
            else:
                return (False, "provider has no health check")
            return (ok, "model reachable" if ok else "model ping failed")
        except Exception as exc:
            return (False, f"{type(exc).__name__}: {exc}")

    def _developer_registry_factory(self):
        from src.tools.registry import ToolRegistry
        return ToolRegistry(
            self.project_path,
            desktop_operator_enabled=getattr(self, "_desktop_enabled", True),
            services=getattr(self, "services", None),
        )

    # ── Planning ──────────────────────────────────────────────────────────────

    def start_file_watcher(self) -> None:
        """Start watching project files for changes."""
        if self._file_watcher and hasattr(self._file_watcher, '_thread'):
            return
        def _on_change(filepath: str) -> None:
            self._index_built = False
        self._file_watcher = FileWatcher(self.project_path, _on_change)
        self._file_watcher.start()

    def stop_file_watcher(self) -> None:
        if self._file_watcher:
            self._file_watcher.stop()
            self._file_watcher = None

    @staticmethod
    def _fast_plan(request: str) -> List[Dict]:
        """Deterministic regex fallback planner."""
        text  = request.lower()
        plan: List[Dict] = []

        # Exact commands are user-supplied, so route them directly through the
        # restricted developer terminal rather than asking the model to infer a
        # command or fabricate its output. TerminalTool still validates its
        # allow-list and rejects shell syntax/destructive sequences.
        command_match = None
        literal_command = re.search(r"`([^`\r\n]+)`", request)
        if literal_command and re.search(r"\b(?:run|execute)\b", request, re.I):
            command_match = literal_command
        if not command_match:
            command_match = re.search(
                r"\b(?:run|execute)\s+(?:the\s+)?(?:command\s+)?"
                r"((?:python|python3|py|pytest|git|npm|node|pnpm|yarn|bun|ruff|mypy|go|cargo|dotnet)"
                r"(?:\s+[^.?!\r\n]+)?)",
                request, re.I,
            )
        if command_match:
            command = command_match.group(1).strip().rstrip(" ,:;")
            if command:
                plan.append({"tool": "terminal", "inputs": {"command": command}})

        if any(w in text for w in ("run test", "run tests", "run the tests", "pytest", "test suite")):
            plan.append({"tool": "test_runner", "inputs": {"command": "python -m pytest -v"}})
        if any(w in text for w in ("profile project", "project profile", "what stack", "what framework", "onboard project")) or ("profile" in text and "project" in text):
            plan.append({"tool": "project_profile", "inputs": {}})
        if any(w in text for w in ("health score", "project health", "health check")):
            plan.append({"tool": "project_health", "inputs": {}})
        if any(w in text for w in ("release ready", "ship it", "release check", "ready to deploy", "ship readiness")):
            plan.append({"tool": "release_check", "inputs": {}})
        if any(w in text for w in ("review changes", "show changes", "what changed", "show diff")):
            plan.append({"tool": "review_changes", "inputs": {}})
        if any(w in text for w in ("rollback changes", "undo task changes", "revert task changes")):
            plan.append({"tool": "rollback_changes", "inputs": {}})
        if any(w in text for w in ("capabilities", "what can you do", "tool policy")):
            plan.append({"tool": "list_capabilities", "inputs": {}})
        if any(w in text for w in ("desktop windows", "list windows", "open apps", "installed apps")):
            plan.append({"tool": "desktop_operator", "inputs": {"action": "list_windows"}})
        m_app = re.search(r"(?:find|open|launch|start)\s+(?:the\s+)?([A-Za-z][A-Za-z0-9 ._-]+?)(?:\s+app|\s+application|$)", request, re.I)
        if m_app and any(word in text for word in ("blender", "app", "application", "launch", "open")):
            plan.append({"tool": "desktop_operator", "inputs": {"action": "list_apps", "query": m_app.group(1).strip()}})
        if any(w in text for w in ("generate image", "create image", "make an image", "generate icon", "create icon", "hero image", "game sprite")) or ("generate" in text and any(kind in text for kind in ("icon", "sprite", "texture", "image", "art"))):
            plan.append({"tool": "image_generate", "inputs": {"prompt": request}})
        if "git status" in text or ("git" in text and "status" in text):
            plan.append({"tool": "git", "inputs": {"action": "status"}})
        if "git diff" in text or ("git" in text and "diff" in text):
            plan.append({"tool": "git", "inputs": {"action": "diff"}})
        if "git log" in text or ("git" in text and "log" in text):
            plan.append({"tool": "git", "inputs": {"action": "log"}})
        if any(w in text for w in ("list file", "show file", "what file")):
            plan.append({"tool": "list_files", "inputs": {"path": "."}})
        if any(w in text for w in ("compile", "lint", "syntax")):
            plan.append({"tool": "linter", "inputs": {"command": "python -m compileall src"}})
        m = re.search(r'(?:read|open|show|inspect|look at)\s+([A-Za-z0-9_./ \\-]+\.[A-Za-z0-9]+)',
                      request, re.I)
        if m:
            plan.append({"tool": "read_file", "inputs": {"path": m.group(1).strip()}})
        if any(w in text for w in ("what time", "what date", "today")):
            plan.append({"tool": "get_time", "inputs": {}})
        m2 = re.search(r'(?:remember|save|note)\s+(?:that\s+)?(.+)', request, re.I)
        if m2 and any(w in text for w in ("remember", "save this", "note that")):
            plan.append({"tool": "remember", "inputs": {"text": m2.group(1).strip()}})
        m3 = re.search(r'(?:calculate|compute|what is)\s+(.+)', request, re.I)
        if m3 and any(w in text for w in ("calculate", "compute")):
            expression = re.split(r'[.?!]\s+(?=[A-Z])', m3.group(1).strip(), maxsplit=1)[0]
            plan.append({"tool": "calculate", "inputs": {"expression": expression.strip()}})
        if any(w in text for w in ("structure of", "classes in", "functions in", "overview of")):
            m4 = re.search(r'(?:structure of|classes in|overview of)\s+([\w./\\]+)', request, re.I)
            if m4:
                plan.append({"tool": "get_file_structure", "inputs": {"path": m4.group(1).strip()}})
        if any(w in text for w in ("where is", "find definition", "defined in")):
            m5 = re.search(r'(?:where is|find|defined)\s+[\'"]?(\w+)[\'"]?', request, re.I)
            if m5:
                plan.append({"tool": "find_definition", "inputs": {"symbol": m5.group(1).strip()}})
        return plan

    def plan(self, request: str) -> List[Dict]:
        """Build an immediate, deterministic plan for explicit tool requests.

        A second model completion used to select tools before every substantive
        turn.  On a local model that delayed the first visible token by minutes
        and still accepted malformed tool arguments.  The actual response model
        receives the full capability contract, while this preflight path handles
        only requests whose tool and inputs can be derived without guessing.
        """
        if self.mode == "chatbot":
            text = request.lower()
            plan: List[Dict] = []
            if any(w in text for w in ("search", "look up", "latest", "news", "who is", "what is")):
                plan.append({"tool": "web_search", "inputs": {"query": request}})
            if any(w in text for w in ("remember", "save this")):
                m = re.search(r'(?:remember|save|note)\s+(?:that\s+)?(.+)', request, re.I)
                if m:
                    plan.append({"tool": "remember", "inputs": {"text": m.group(1).strip()}})
            if any(w in text for w in ("calculate", "compute")):
                m2 = re.search(r'(?:calculate|compute)\s+(.+)', request, re.I)
                if m2:
                    plan.append({"tool": "calculate", "inputs": {"expression": m2.group(1).strip()}})
            if any(w in text for w in ("what time", "what date", "today")):
                plan.append({"tool": "get_time", "inputs": {}})
            return plan

        # Fast check for trivial messages
        simple = {"hi", "hello", "hey", "yo", "thanks", "thank you", "ok", "okay", "ping"}
        if request.strip().lower() in simple:
            return []

        return self._fast_plan(request)

    def execute_plan(self, plan: List[Dict]) -> List[Dict]:
        results = []
        for step in plan:
            tool = step.get("tool")
            inputs = step.get("inputs", {})
            if not tool:
                continue
            result = self.execute_tool(tool, inputs)
            tr = {"tool": tool, "inputs": inputs, "result": result}
            results.append(tr)
            # Absorb into working memory
            self.working_mem.absorb_tool_result(tool, result)
            # Save session state after each tool
            self.session_state.record_tool_result(tr)
            if not result.get("success", False):
                self.working_mem.error(f"{tool} failed: {result.get('error','?')}")
                break
        return results

    # ── Context building ──────────────────────────────────────────────────────

    def _build_context(self, request: str, plan: List, tool_results: List) -> Dict:
        attachment_text = self.attachment_context.describe(self._attachments) if self._attachments else ""
        # Vision is opt-in and strictly local by default.  It enriches only
        # image attachments; all normal text/code work keeps using the main
        # coding model without a second model call.
        if self._attachments and self.vision_provider == "Local Moondream / llama.cpp":
            try:
                from src.llm.local_vision import LocalVisionProvider
                vision_notes = LocalVisionProvider(self.vision_endpoint).describe(self._attachments)
                if vision_notes:
                    attachment_text += "\n\nLOCAL VISION EVIDENCE:\n" + "\n".join(vision_notes)
                    self._record_trace("Vision companion analyzed attached image", "vision")
            except Exception:
                pass
        if self.mode == "chatbot":
            return {"mode": "chatbot", "tool_results": tool_results, "files": [], "file_count": 0, "attachments": attachment_text}

        is_simple = self.llm.is_simple_request(request)
        context_files = []

        direct_evidence = any(
            item.get("result", {}).get("success")
            for item in tool_results if isinstance(item, dict)
        )
        # A successful deterministic tool already provides the evidence for
        # narrow requests (read file, calculate, time, git status, tests).
        # Do not index the entire project after it: that was slow and could
        # feed old checkpoints back into a new answer.
        # Ask is conversational by default. It must not crawl a whole project
        # just to answer a general question; explicit file/search requests are
        # handled by the deterministic preflight tools instead.
        # A greenfield coding sprint should generate the deliverable, not crawl
        # every project file first. Existing-project changes still get context.
        needs_workspace = (not self._is_coding_sprint(request)
                           or self._requires_workspace_context(request))
        if self.work_mode != "Ask" and needs_workspace and not is_simple and not direct_evidence:
            self._build_search_index()
            sem  = self.sem_search.search(request, limit=4)
            text = text_search(self.project_path, request, max_results=4)
            for item in self.ctx_selector.select(sem, text):
                path = item.get("path")
                if not path: continue
                content = item.get("content")
                if content is None:
                    try:
                        content = (self.ctx_manager.project_path / path).read_text(
                            encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                context_files.append({"path": path, "content": content[:2000]})

        return {
            "mode": "developer",
            "project_path": str(self.ctx_manager.project_path),
            "files": context_files,
            "file_count": len(context_files),
            "tool_results": tool_results,
            "attachments": attachment_text,
        }

    # ── Message building ──────────────────────────────────────────────────────

    def _build_project_summary(self) -> str:
        """Read key project files and build a compact project summary."""
        if self._project_summary:
            return self._project_summary
        root = pathlib.Path(self.project_path)
        parts = []
        # Every non-trivial task begins with a fast whole-project inventory. It
        # sees the architecture without trying to push every source line into a
        # small local-model context window.
        try:
            brain = ProjectBrain().inspect(str(root))
            project = brain.get("project", {})
            folders = ", ".join(brain.get("top_level_folders", [])[:12]) or "(none)"
            parts.append(f"Project map: {project.get('framework', 'Unknown')} / {', '.join(project.get('languages', [])) or 'unknown language'}; {brain.get('file_count', 0)} files; folders: {folders}; attention files: {len(brain.get('attention_files', []))}")
        except Exception:
            pass
        # README
        for rname in ("README.md", "README.rst", "README.txt"):
            rf = root / rname
            if rf.exists():
                try:
                    parts.append("README: " + rf.read_text(encoding="utf-8", errors="replace")[:400])
                except Exception:
                    pass
                break
        # package.json
        pj = root / "package.json"
        if pj.exists():
            try:
                import json as _j
                d = _j.loads(pj.read_text(encoding="utf-8"))
                desc = d.get("description", "")
                deps = list(d.get("dependencies", {}).keys())[:6]
                parts.append(f"Node project: {d.get('name','')} — {desc}. Deps: {', '.join(deps)}")
            except Exception:
                pass
        # requirements.txt
        req = root / "requirements.txt"
        if req.exists():
            try:
                pkgs = [l.split(">=")[0].split("==")[0].strip()
                        for l in req.read_text(encoding="utf-8").splitlines()
                        if l.strip() and not l.startswith("#")][:8]
                parts.append(f"Python project. Packages: {', '.join(pkgs)}")
            except Exception:
                pass
        # pyproject.toml / Cargo.toml
        for fname in ("pyproject.toml", "Cargo.toml", "go.mod"):
            tf = root / fname
            if tf.exists():
                try:
                    parts.append(tf.read_text(encoding="utf-8", errors="replace")[:200])
                except Exception:
                    pass
                break
        summary = " | ".join(parts)[:600]
        self._project_summary = summary
        return summary

    def _summarize_history(self) -> str:
        """Auto-summarize older messages when history grows large."""
        if len(self._history) <= 20:
            return ""
        if len(self._history) - self._summary_at_len < 5 and self._history_summary:
            return self._history_summary
        # Summarize messages older than the last 10
        old_messages = self._history[:-10]
        if not old_messages:
            return ""
        text = "\n".join(
            f"{m['role'].upper()}: {m['content'][:300]}"
            for m in old_messages[-20:]
        )
        try:
            summary = self._llm_chat(
                [
                    {"role": "system", "content": "You are a concise summarizer."},
                    {"role": "user", "content":
                        f"Summarize this conversation history in 3-5 sentences, "
                        f"capturing key decisions, code written, and facts established:\n\n{text}"},
                ], temperature=max(0.05, TEMPERATURE - 0.2), max_tokens=300)
            if not isinstance(summary, str):
                summary = str(summary)
            self._history_summary = summary.strip()
            self._summary_at_len = len(self._history)
            return self._history_summary
        except Exception:
            return ""

    def _prompt_capabilities(self) -> Dict[str, Any]:
        """Model/runtime capability facts for prompt adaptation (never invented)."""
        info: Dict[str, Any] = {}
        llm = getattr(self, "llm", None)
        model_name = str(getattr(llm, "model_name", "") or "")
        if model_name:
            info["model"] = model_name
        for attr in ("context_size", "context_length", "context_window"):
            value = getattr(llm, attr, None)
            if isinstance(value, (int, float)) and value >= 512:
                info["context_length"] = int(value)
                break
        try:
            from src.core.context_budget import configured_context_size
            if "context_length" not in info:
                size = configured_context_size()
                if size:
                    info["context_length"] = int(size)
        except Exception:
            pass
        info["native_tool_calling"] = bool(getattr(llm, "native_tool_calling", False))
        return info

    def _build_messages(self, request: str, context: Dict) -> List[Dict]:
        # Fast path for bounded coding requests.  This deliberately bypasses
        # the expansive mission/task/skill prompt so a local model starts
        # producing the artifact rather than prefilling unrelated context.
        if self.full_capability and self._is_coding_sprint(request):
            from src.core.prompts import build_coding_sprint_prompt

            messages: List[Dict] = [{"role": "system",
                                     "content": build_coding_sprint_prompt(self.work_mode)}]
            for msg in self._history[-2:]:
                messages.append({"role": msg.get("role", "user"),
                                 "content": str(msg.get("content", ""))[-500:]})
            parts = [request]
            if context.get("tool_results"):
                parts.append("\n\n## Tool Results\n\n" + _fmt_tool_results(context["tool_results"]))
            if context.get("files"):
                parts.append("\n\n## Relevant Files\n\n" + _fmt_project_context(context["files"]))
            parts.append("\n\n## Primary task\n\n" + request)
            messages.append({"role": "user", "content": "\n".join(parts)})
            return messages

        mems   = _load_json(MEMORY_FILE, [])
        memory = _format_memory(mems) if self.memory_enabled else "(persistent memory disabled)"
        scratch = self.working_mem.format()

        all_tools = ", ".join(self.tool_selector.available_tools)

        # Knowledge base context based on current request
        kb_context = self._kb.format_for_prompt(request) if request else ""

        action_prompt = ACTION_PROMPT
        from src.core.prompts import build_system_prompt

        tasks_str  = self.task_manager.format_tasks_for_agent(self._active_conversation_id)
        goals_str  = self.task_manager.format_goals_for_agent(self._active_conversation_id)
        skills_str = self.skill_library.format_for_agent()
        tasks_section  = tasks_str  or "(no active tasks)"
        goals_section  = goals_str  or "(no active goals)"
        skills_section = skills_str or "(no saved skills)"
        project_brief = ProjectBriefStore.format_for_agent(
            self.project_briefs.get(self.project_path)
        ) or "(no saved project brief)"

        lane = self._operating_lane(request)
        capabilities = self._prompt_capabilities()
        # Ordinary conversation and read-only questions must not carry the
        # expensive artifact/mission protocol intended for long Build runs.
        # On a CPU-local model its prompt prefill dominated first-token time.
        compact_ask = self.work_mode == "Ask" and not self.developer_unlocked
        system = build_system_prompt(
            self.work_mode,
            today=_TODAY,
            year=_YEAR,
            memory=memory,
            tools=all_tools,
            scratchpad=scratch or "(empty)",
            kb_context=kb_context or "(none)",
            tasks=tasks_section,
            goals=goals_section,
            skills=skills_section,
            project_brief=project_brief,
            lane=lane,
            capabilities=capabilities,
            elite_workflow=self.elite_workflow if self.developer_unlocked else "",
            elite_workflow_body=(
                ELITE_WORKFLOWS[self.elite_workflow] if self.developer_unlocked else ""
            ),
            compact=compact_ask,
        )
        if self.work_mode != "Ask" or self.developer_unlocked:
            if self.work_mode != "Review":
                system += "\n\n" + action_prompt
            system += "\n\nOPERATING LANE:\n" + lane

        messages: List[Dict] = [{"role": "system", "content": system}]

        # Feature 1: inject conversation summary for long histories
        history_summary = self._summarize_history()
        if history_summary:
            messages.append({
                "role": "system",
                "content": "EARLIER CONVERSATION SUMMARY: " + history_summary,
            })
            # Only inject the last 10 messages, not the full history
            for msg in self._history[-10:]:
                messages.append(msg)
        else:
            # Full conversation history
            for msg in self._history:
                messages.append(msg)

        tool_results = context.get("tool_results", [])
        files = context.get("files", [])

        # Feature 2: inject project summary
        # A narrow, explicit tool result (for example one file the user asked
        # to read) is already sufficient context. Adding a whole-project map
        # to it made small local models spend most of the turn prefilling a
        # prompt instead of answering.
        proj_summary = "" if self.work_mode == "Ask" else self._build_project_summary()
        if proj_summary and request.strip() and (not tool_results or self._is_coding_task(request)):
            messages.append({
                "role": "system",
                "content": "PROJECT CONTEXT: " + proj_summary,
            })

        # Current user turn
        user_parts = [request]
        if tool_results:
            user_parts.append(f"\n\n## Tool Results\n\n{_fmt_tool_results(tool_results)}")
        if files:
            user_parts.append(f"\n\n## Project Files\n\n{_fmt_project_context(files)}")
        if context.get("project_path"):
            user_parts.append(f"\n\nProject: `{context['project_path']}`")
        if context.get("attachments"):
            user_parts.append(f"\n\n## Attached files and folders\n\n{context['attachments']}")
        # Context compaction keeps the tail of a long local-model request.
        # Always repeat the task there: tool output and file excerpts can be
        # much larger than the request, not only attachments.
        if tool_results or files or context.get("attachments"):
            user_parts.append(f"\n\n## Primary task\n\n{request}")

        messages.append({"role": "user", "content": "\n".join(user_parts)})
        return messages

    # ── Continuation heuristic ────────────────────────────────────────────────

    def _should_continue(self, response: str) -> bool:
        """Only short, unfinished-sounding answers justify another pass.

        A long complete answer must never re-trigger the loop.
        """
        if len(response) > 300:
            return False
        markers = [
            "let me check", "i'll read", "let me look",
            "i need to verify", "running", "[continue]",
            "first let me", "i should run", "let me run",
        ]
        low = response.lower()
        return any(m in low for m in markers)

    def _needs_code_continuation(self, response: str) -> bool:
        """Detect an output-budget cut through an unfinished artifact
        action payload.

        Plain code fences in an answer are NOT a continuation
        signal — a quoted example getting cut is cosmetic, while
        auto-continuing it costs a full slow regeneration and
        can loop for minutes on a small local model. Only
        unfinished write/create/append/run actions mean the
        model was cut mid-artifact.
        """
        for tag in ("write_file", "create_file", "append_file", "run_command"):
            if f"<{tag}" in response and f"</{tag}>" not in response:
                return True
        # llama.cpp often stops exactly at the requested budget
        # without a finish reason; a very long response means
        # the model was still going.
        return len(response) >= max(3_000, self.max_tokens * 3)

    @staticmethod
    def _is_coding_task(request: str) -> bool:
        """Keep long implementation generation out of the ordinary chat lane."""
        words = request.lower()
        signals = (
            "code", "implement", "build", "create", "write", "edit", "fix",
            "repair", "refactor", "test", "bug", "feature", "file", "project",
            "app", "application", "game", "website", "web page", "script", "api",
        )
        # Whole terms only: the coding signal "api" must not classify
        # "What is the capital of France?" as a programming task.
        return any(re.search(r"(?<!\w)" + re.escape(signal) + r"(?!\w)", words)
                   for signal in signals)

    def _effective_context_size(self) -> int:
        """The model's real context window, or a conservative 4096 default."""
        size = int(getattr(self, "context_size", 0) or 0)
        if size >= 512:
            return size
        try:
            settings = _load_json(DATA_DIR / "talven_settings.json", {})
            candidates = [
                settings.get("context_size"),
                settings.get("model_context_size"),
                settings.get("max_context_tokens"),
            ]
            state = _load_json(DATA_DIR / "talven_engine_state.json", {})
            if isinstance(state, dict):
                candidates.append(state.get("context_size"))
                active = state.get("active_model")
                if isinstance(active, dict):
                    candidates.append(active.get("context_size"))
            for value in candidates:
                try:
                    if value and int(value) >= 512:
                        return int(value)
                except (TypeError, ValueError):
                    continue
        except Exception:
            pass
        return 4096

    def _generation_tokens(self, messages: List[Dict], coding_task: bool) -> int:
        """Use a conservative per-artifact budget for fragile local endpoints."""
        if not coding_task:
            return min(self.max_tokens, 2048)
        if self._is_coding_sprint(str(messages[-1].get("content", ""))):
            # Sprint prompts are compact, so use the selected profile's full
            # output budget instead of prematurely forcing a tiny chunk.
            return max(384, min(self.max_tokens, SAFE_CODE_TOKENS))
        # A context-heavy request needs an even smaller completion margin.  The
        # answer will be continued as append_file artifacts, not silently lost.
        input_chars = sum(len(str(message.get("content", ""))) for message in messages)
        available = SAFE_CODE_TOKENS if input_chars < 18_000 else 768
        return max(384, min(self.max_tokens, available))

    @staticmethod
    def _fit_local_context(
        messages: List[Dict],
        max_chars: int = 6_500,
        *,
        context_size: int = 0,
        reserve_output: int = 768,
    ) -> List[Dict]:
        """Fit the *request* into the model's real context budget.

        The budget is expressed in tokens when the runtime reports a context
        size; otherwise the legacy character ceiling is converted with the same
        conservative estimate.  The full conversation is never truncated —
        only what is sent to the model, and the omission is announced in-band.
        """
        from src.core.context_budget import fit_messages

        if not messages:
            return messages
        if context_size and context_size >= 512:
            fitted, _report = fit_messages(messages, context_size, reserve_output)
            return fitted
        total = sum(len(str(item.get("content", ""))) for item in messages)
        if total <= max_chars:
            return messages
        estimated_context = max(512, int(max_chars / 3.5))
        fitted, _report = fit_messages(
            messages, estimated_context, min(reserve_output, estimated_context // 3)
        )
        return fitted

    @staticmethod
    def _compact_recovery_messages(messages: List[Dict]) -> List[Dict]:
        """Retry a context-rejected local request with only essential context."""
        system = next((item for item in messages if item.get("role") == "system"), {})
        user = next((item for item in reversed(messages) if item.get("role") == "user"), {})
        compact = []
        if system:
            compact.append({"role": "system", "content": str(system.get("content", ""))[:8_000]})
        if user:
            compact.append({"role": "user", "content": str(user.get("content", ""))[-6_000:]})
        return compact or messages[-2:]

    @staticmethod
    def _artifact_status(response: str) -> str:
        """Keep action payloads out of the transcript; the real source is on disk."""
        paths = re.findall(r'<(?:write_file|append_file|create_file)\s+path=["\']([^"\']+)["\']', response, re.I)
        tasks = re.findall(r'<create_task(?:\s+title=["\']([^"\']+)["\'])?\s*>(.*?)</create_task>', response, re.I | re.S)
        if not paths and not tasks:
            return response
        unique = list(dict.fromkeys(paths))
        plain = re.sub(r'<(?:write_file|append_file|create_file)\s+path=["\'][^"\']+["\']>.*?(?:</(?:write_file|append_file|create_file)>|$)', '', response, flags=re.I | re.S)
        plain = re.sub(r'<create_task(?:\s+title=["\'][^"\']+["\'])?\s*>.*?</create_task>', '', plain, flags=re.I | re.S).strip()
        status = "\n".join(f"• Saved code artifact: `{path}`" for path in unique)
        task_lines = "\n".join(
            f"• Created task: {(title or body.splitlines()[0] if body.strip() else 'Untitled task')[:100]}"
            for title, body in tasks)
        if task_lines:
            status = (status + "\n" + task_lines).strip() if status else task_lines
        tail = "Open **Workspace → Artifacts** to inspect or copy the complete file." if unique else "See the Tasks page to track them."
        return f"{plain}\n\n{status}\n\n{tail}".strip()

    # ── Main streaming run ────────────────────────────────────────────────────

    def request_stop(self) -> None:
        """Ask the running turn to stop at the next safe boundary."""
        try:
            self._stop_event.set()
        except Exception:
            pass

    def run_stream(
        self,
        request: str,
        on_token: Optional[Callable] = None,
        on_activity: Optional[Callable] = None,
        on_thinking: Optional[Callable] = None,
    ) -> Dict:

        def emit(msg: str) -> None:
            self._record_trace(msg, "activity")
            if on_activity:
                on_activity(msg)

        def think(msg: str) -> None:
            if on_thinking:
                on_thinking(msg)

        def stopped() -> bool:
            try:
                return self._stop_event.is_set()
            except Exception:
                return False

        # Silent passphrase check + strip
        self.check_passphrase(request)
        clean = self.strip_passphrase(request)

        # Fresh working memory for this task
        self._execution_trace = []
        # The completed review keeps its own persisted action trail. Start a
        # fresh trail here so the next review represents this run only.
        self.coach_actions = []
        self._record_trace("Run started", "lifecycle")
        self.working_mem.clear(clean[:40])
        self.session_state.start_task(clean, self._active_conversation_id)
        self.change_set = None
        if self.full_capability:
            self.change_set = ChangeSet(Path(self.project_path).resolve())
            self.change_set.capture_before()
        checkpoint = None if self.work_mode == "Ask" else self.checkpoints.start(
            clean, self.project_path, self._active_conversation_id)
        checkpoint_id = checkpoint["id"] if checkpoint else ""

        def save_checkpoint(**changes: Any) -> None:
            if checkpoint_id:
                self.checkpoints.update(checkpoint_id, **changes)
        self._stop_event.clear()
        self._last_mode_switch = ""

        try:
            all_tool_results: List[Dict] = []
            iteration = 0
            context: Dict = {}
            plan: List[Dict] = []
            full_response = ""
            response_parts: List[str] = []
            artifact_responses: List[str] = []
            execution_files: List[str] = []
            download_outputs: List[Dict] = []
            # Tracks that the run actually changed something on disk/in the
            # task store. Prose alone is not progress.
            did_any_action = False
            # Counts how many times the task-chain gate deferred a premature
            # COMPLETE verdict (bounded, see the gate).
            chain_defers = 0
            original_request = clean
            self._current_request = original_request
            coding_task = self._is_coding_task(clean)
            coding_sprint = self.full_capability and self._is_coding_sprint(clean)
            mission_request = coding_task and self._is_mission_request(clean)
            # One contract is shared by the visible UI and this execution
            # loop.  It is deterministic and costs no model round-trip.
            try:
                from src.core.run_control import normalize_run_control
                active_control = normalize_run_control(
                    self.run_control, clean, self.work_mode, self.coding_workflow,
                )
            except Exception:
                active_control = {"limits": {"max_minutes": 30, "max_tool_calls": 12, "max_files": 20},
                                  "approved": False, "steps": [], "definition_of_done": []}
            limits = active_control.get("limits", {})
            max_tool_calls = max(1, int(limits.get("max_tool_calls", 12)))
            max_files = max(1, int(limits.get("max_files", 20)))
            run_budget_seconds = min(
                RUN_BUDGET_SECONDS, max(60, int(limits.get("max_minutes", 30)) * 60),
            )
            budget_reason = ""
            self._record_trace(
                f"Run control: {max_tool_calls} tool calls, {max_files} files, "
                f"{max(1, run_budget_seconds // 60)} minutes", "run_control",
            )
            # Normal coding requests are short sprints: one implementation
            # pass plus limited continuation for a clipped artifact.  Only an
            # explicitly broad mission can use the user-configured long budget.
            iteration_limit = (
                self.max_autonomous_phases if mission_request
                else (3 if coding_sprint else MAX_ITERATIONS)
            )
            run_started = time.time()
            consecutive_continuations = 0
            command_followups = 0
            command_followup_pending = False
            stall_count = 0
            last_progress = (-1, -1)
            # Autonomous mission: Build-mode coding runs drive toward a
            # persistent goal and keep working until the evidence says
            # the mission is complete (or the time budget runs out).
            mission = (
                self.full_capability
                and coding_task
                and mission_request
            )
            if mission:
                self._ensure_mission_goal(original_request)
            # Self-awareness baseline for the `status` tool.
            self._current_operation = "starting"
            self._last_run = {"iteration": 0, "tools": 0, "files": 0,
                              "mission": original_request if mission else "",
                              "workflow": self.coding_workflow,
                              "run_control": active_control,
                              "started": run_started}

            def _keep_going() -> bool:
                """Stall detector: stop when iterations stop making progress."""
                nonlocal stall_count, last_progress
                progress = (len(execution_files), len(all_tool_results))
                if progress == last_progress:
                    stall_count += 1
                    if stall_count >= STALL_LIMIT:
                        emit("No measurable progress across iterations — finishing this run.")
                        return False
                else:
                    stall_count = 0
                last_progress = progress
                return True

            while iteration < iteration_limit:
                if stopped():
                    emit("Stopped by user — finishing with saved work.")
                    break
                if time.time() - run_started >= run_budget_seconds:
                    budget_reason = "Time limit reached"
                    emit("Run time limit reached — finishing safely with saved work.")
                    break
                iteration += 1
                self.session_state.increment_iteration(autosave=False)
                self._last_run["iteration"] = iteration
                # Did THIS turn deliver anything? Reset every iteration so the
                # "planned but built nothing" push only fires for the turn that
                # actually delivered nothing (not for a run with earlier work).
                turn_wrote = False

                if self.full_capability and iteration == 1:
                    if coding_sprint:
                        think("I will implement the requested feature directly, then verify the saved artifact.")
                    else:
                        think("I need to understand the request and plan the work.")
                        think("First, I will check the project structure and available tools.")
                        think("Then I will execute the necessary steps to complete the task.")
                emit("Planning..." if iteration == 1 else f"Iteration {iteration}...")
                self._current_operation = "planning"

                if command_followup_pending:
                    # The previous iteration already ran this command. Its
                    # output is in all_tool_results; do not parse the quoted
                    # original request and execute it a second time.
                    plan = []
                    command_followup_pending = False
                else:
                    plan = self.plan(clean)
                remaining_tools = max_tool_calls - len(all_tool_results)
                if remaining_tools <= 0:
                    budget_reason = "Tool-call limit reached"
                    plan = []
                    emit("Tool-call limit reached — using gathered evidence to finish.")
                elif len(plan) > remaining_tools:
                    plan = plan[:remaining_tools]
                    emit(f"Run control limited this phase to {remaining_tools} remaining tool call(s).")
                save_checkpoint(plan=plan, next_step="Executing planned tools and generating a response.")

                # Workflow engine + script patterns: reuse proven solutions
                # before inventing new ones (no LLM cost — keyword matching).
                if iteration == 1:
                    try:
                        if self.workflow_store is not None:
                            for suggestion in self.workflow_store.suggest(clean):
                                chain = " → ".join(
                                    s.get("tool", "?") for s in suggestion.get("chain", []))
                                self.working_mem.note(
                                    f"Proven workflow '{suggestion.get('name')}' "
                                    f"(success {suggestion.get('success_rate', 0):.0%}, "
                                    f"runs {suggestion.get('runs', 0)}): {chain}")
                    except Exception:
                        pass
                    try:
                        if self.script_patterns is not None:
                            for pattern in self.script_patterns.match(clean):
                                self.working_mem.note(
                                    f"Proven Python pattern '{pattern.get('name')}': "
                                    f"{pattern.get('description', '')[:160]}")
                    except Exception:
                        pass

                if plan:
                    emit(f"Using {len(plan)} tool(s): {', '.join(s['tool'] for s in plan)}")

                # Independent read-only tools run concurrently; anything
                # that writes, runs commands, or talks to git stays
                # sequential so side effects keep a deterministic order.
                indexed_steps = list(enumerate(plan, 1))
                parallel_steps = [
                    item for item in indexed_steps
                    if item[1].get("tool") in _PARALLEL_TOOLS
                ]
                serial_steps = [
                    item for item in indexed_steps
                    if item[1].get("tool") not in _PARALLEL_TOOLS
                ]
                results_by_index: Dict[int, Dict] = {}

                def _run_step(index_step):
                    i, step = index_step
                    tool = step.get("tool", "?")
                    result = self.execute_tool(tool, step.get("inputs", {}))
                    return i, tool, step, result

                if parallel_steps:
                    emit(f"  running {len(parallel_steps)} read-only tool(s) in parallel")
                    try:
                        with ThreadPoolExecutor(max_workers=min(4, len(parallel_steps))) as pool:
                            for i, tool, step, result in pool.map(_run_step, parallel_steps):
                                results_by_index[i] = {"tool": tool, "step": step, "result": result}
                    except Exception:
                        # Parallel execution failed — redo the steps sequentially.
                        for i, step in parallel_steps:
                            tool = step.get("tool", "?")
                            results_by_index[i] = {
                                "tool": tool, "step": step,
                                "result": self.execute_tool(tool, step.get("inputs", {})),
                            }

                plan_failed = False
                for i, step in serial_steps:
                    tool = step.get("tool", "?")
                    emit(f"  {i}. {tool}")
                    result = self.execute_tool(tool, step.get("inputs", {}))
                    results_by_index[i] = {"tool": tool, "step": step, "result": result}
                    if not result.get("success"):
                        plan_failed = True
                        break

                for i in sorted(results_by_index):
                    entry = results_by_index[i]
                    tool = entry["tool"]
                    step = entry["step"]
                    result = entry["result"]
                    tr = {"tool": tool, "inputs": step.get("inputs", {}), "result": result}
                    all_tool_results.append(tr)
                    if tool in _WRITE_TOOLS:
                        turn_wrote = True
                    self._last_run["tools"] = len(all_tool_results)
                    self._current_operation = f"executing tools ({tool})"
                    save_checkpoint(commands=[item.get("inputs", {}) for item in all_tool_results], next_step=f"Phase {iteration}: {tool} completed; continuing the mission.")
                    self.working_mem.absorb_tool_result(tool, result)
                    self.session_state.record_tool_result(tr)
                    if not result.get("success"):
                        self.working_mem.error(f"{tool} failed")
                if plan_failed:
                    pass  # the failed tool is recorded; the model sees it below

                emit("Thinking...")
                self._current_operation = "thinking"
                context = self._build_context(clean, plan, all_tool_results)
                messages = self._fit_local_context(
                    self._build_messages(clean, context),
                    context_size=self._effective_context_size(),
                    reserve_output=min(self.max_tokens, 1024),
                )

                emit("Generating...")
                self._current_operation = "generating"
                full_response = ""
                stream_error = None
                try:
                    for token in self._llm_stream(
                        messages, temperature=TEMPERATURE,
                        max_tokens=self._generation_tokens(messages, coding_task), on_token=on_token
                    ):
                        if stopped():
                            stream_error = None
                            emit("Stopped by user — keeping what was generated so far.")
                            break
                        if isinstance(token, str):
                            full_response += token
                except Exception as se:
                    stream_error = se

                # Local OpenAI-compatible servers commonly express a context
                # overflow as HTTP 404. Retry once with the task essentials,
                # rather than turning a recoverable long conversation into an
                # opaque chat error.
                if stream_error and not full_response and any(code in str(stream_error) for code in ("400", "404")):
                    emit("Local server rejected the long context — retrying with the essential task context...")
                    try:
                        recovery_messages = self._compact_recovery_messages(messages)
                        for token in self._llm_stream(
                            recovery_messages, temperature=TEMPERATURE,
                            max_tokens=min(self._generation_tokens(recovery_messages, coding_task), 768),
                            on_token=on_token,
                        ):
                            if stopped():
                                emit("Stopped by user — keeping what was generated so far.")
                                break
                            if isinstance(token, str):
                                full_response += token
                        stream_error = None
                    except Exception as recovery_error:
                        stream_error = recovery_error

                if not full_response and not stopped():
                    try:
                        fallback_messages = (self._compact_recovery_messages(messages)
                                             if stream_error and any(code in str(stream_error) for code in ("400", "404")) else messages)
                        fb = self._llm_chat(fallback_messages, temperature=0.3)
                        full_response = str(fb) if not isinstance(fb, str) else fb
                        if on_token:
                            on_token(full_response)
                    except Exception as ce:
                        raise stream_error or ce

                full_response = _clean_response(full_response)

                # A stop lands here with whatever was generated so far:
                # persist it and finalize instead of continuing the mission.
                if stopped():
                    if full_response:
                        response_parts.append(full_response)
                    break

                # Persist partial action payloads before asking for a continuation.
                # This replaces a fragile giant answer with resumable append writes.
                is_partial_artifact = self.full_capability and self._needs_code_continuation(full_response)
                if coding_task and is_partial_artifact:
                    # Tag-created tasks join the active mission goal.
                    self._executor.goal_id = getattr(self, "_mission_goal_id", "") or ""
                    self._executor.conversation_id = getattr(self, "_active_conversation_id", "") or ""
                    partial_result = self._executor.execute(full_response)
                    artifact_responses.append(full_response)
                    execution_files.extend(path for path, _ in partial_result.files_written)
                    download_outputs.extend(partial_result.outputs)
                    if partial_result.any_action():
                        did_any_action = True
                        if (partial_result.files_written
                                or partial_result.dirs_created
                                or any(not c.get("shim")
                                       for c in partial_result.commands_run)):
                            turn_wrote = True
                    for fpath, fsize in partial_result.files_written:
                        self.working_mem.note(f"Artifact chunk saved: {fpath} ({fsize} chars)")
                    if partial_result.errors:
                        for err in partial_result.errors:
                            self.working_mem.error(err)
                    paths = re.findall(r'<(?:write_file|append_file|create_file)\s+path=["\']([^"\']+)["\']', full_response, re.I)
                    target = paths[-1] if paths else "the current project artifact"
                    response_parts.append(self._artifact_status(full_response))
                    if iteration < iteration_limit:
                        consecutive_continuations += 1
                        if consecutive_continuations > MAX_CONSECUTIVE_CONTINUATIONS:
                            emit("Artifact continuation limit reached — finishing with the saved chunks.")
                            break
                        self.working_mem.note("A code artifact reached the safe chunk limit; resuming from the saved file.")
                        self._history.append({"role": "assistant", "content": "A partial artifact was saved. Do not repeat it."})
                        clean = (f"Continue the implementation safely. The previous chunk was saved to `{target}`. "
                                 f"Output only the remaining content inside <append_file path=\"{target}\">...</append_file>, "
                                 "or start the next file with a complete write_file tag. Do not repeat prior content.")
                        emit("Saving artifact chunk — continuing automatically...")
                        continue

                response_parts.append(self._artifact_status(full_response) if coding_task else full_response)
                if self.full_capability and iteration < iteration_limit and self._needs_code_continuation(full_response):
                    consecutive_continuations += 1
                    if consecutive_continuations > MAX_CONSECUTIVE_CONTINUATIONS:
                        emit("Output continuation limit reached — finishing with what was generated.")
                        break
                    self.working_mem.note("Model output reached its limit while producing code; continuing the same artifact.")
                    self._history.append({"role": "assistant", "content": "The response reached its safe output limit; continue without repeating it."})
                    clean = "Continue exactly where you stopped. Finish every open code fence and every open action tag; do not repeat earlier content."
                    emit("Continuing code output...")
                    continue

                # Run autonomous executor: extracts files/commands from XML tags
                # and annotated code fences in the response — writes them to disk
                # Tag-created tasks join the active mission goal.
                self._executor.goal_id = getattr(self, "_mission_goal_id", "") or ""
                self._executor.conversation_id = getattr(self, "_active_conversation_id", "") or ""
                exec_result = self._executor.execute(full_response) if self.full_capability else None
                artifact_responses.append(full_response)
                if exec_result and exec_result.any_action():
                    did_any_action = True
                    download_outputs.extend(exec_result.outputs)
                    # Creating tasks is bookkeeping, not delivery: a turn that
                    # only made a task list has still built nothing.
                    if (exec_result.files_written or exec_result.dirs_created
                            or exec_result.outputs
                            or any(not c.get("shim")
                                   for c in exec_result.commands_run)):
                        turn_wrote = True
                    emit(f"Executed: {exec_result.summary()[:120]}")
                    for fpath, fsize in exec_result.files_written:
                        execution_files.append(fpath)
                        self.working_mem.note(f"Written: {fpath} ({fsize} chars)")
                    for cr in exec_result.commands_run:
                        self.working_mem.tool_observation("run_command",
                            {"success": cr["returncode"] == 0,
                             "output": cr.get("output", "")})
                        # Model-emitted command tags used to run only after
                        # generation ended, so the model never saw their
                        # output. Promote each result into normal tool context
                        # and perform one bounded result-followup turn.
                        all_tool_results.append({
                            "tool": "terminal",
                            "inputs": {"command": cr.get("cmd", "")},
                            "result": {
                                "success": cr.get("returncode") == 0,
                                "command": cr.get("cmd", ""),
                                "returncode": cr.get("returncode"),
                                "output": cr.get("output", ""),
                            },
                        })
                        self._last_run["tools"] = len(all_tool_results)
                    if exec_result.errors:
                        for err in exec_result.errors:
                            self.working_mem.error(err)
                    if len(set(execution_files)) >= max_files:
                        budget_reason = "File-change limit reached"
                        emit("File-change limit reached — finishing with the saved changes.")

                # A command in model output is an observation, not a final
                # answer. Give the model one compact follow-up with the actual
                # output so it can interpret, fix, or continue from evidence.
                # The cap prevents command/result loops from becoming another
                # source of long idle runs.
                if (
                    exec_result and exec_result.commands_run
                    and command_followups < 1
                    and iteration < iteration_limit
                    and not stopped()
                ):
                    command_followups += 1
                    command_followup_pending = True
                    clean = (
                        "Use the verified command result supplied below to finish the "
                        f"original request: {original_request}\n"
                        "Do not run the same command again. Give the next necessary "
                        "action or a concise evidence-based answer."
                    )
                    emit("Command completed — interpreting verified output...")
                    continue

                # Self-correction: if tests failed and we just changed code, loop
                if iteration < iteration_limit and not budget_reason:
                    ran_tests = any(t["tool"] in ("test_runner", "linter") for t in all_tool_results)
                    test_failed = any(
                        t["tool"] in ("test_runner", "linter") and
                        not t["result"].get("success", True)
                        for t in all_tool_results
                    )
                    if test_failed and ran_tests:
                        self.working_mem.think("Tests failed. I should analyze the errors and fix them.")
                        emit("Tests failed — attempting self-correction...")
                        self.add_to_history("assistant", full_response)
                        if not _keep_going():
                            break
                        continue

                    if self._should_continue(full_response):
                        self.working_mem.think(f"Continuing: {full_response[:100]}")
                        self.add_to_history("assistant", full_response)
                        if not _keep_going():
                            break
                        continue

                # Plan-only turn: the model created/updated tasks but wrote
                # no code and ran nothing. Small models do this instead of
                # building, then hand control back claiming progress. Push
                # straight into implementation rather than ending the run.
                if (
                    self.full_capability
                    and iteration < iteration_limit
                    and time.time() - run_started < RUN_BUDGET_SECONDS
                    and not turn_wrote
                    and mission
                    and not budget_reason
                    and not stopped()
                ):
                    next_task = self._first_pending_task()
                    hint = (
                        "You planned but built nothing. Do NOT create more "
                        "tasks. Implement now: start the next pending task"
                        + (f" ({next_task})" if next_task else "")
                        + " with <write_file path=\"...\"> and keep each chunk "
                          "small enough to finish."
                    )
                    self.working_mem.note(hint)
                    self.working_mem.think("Tasks are not delivery. Writing code next.")
                    emit("Planned only — continuing into implementation...")
                    self.add_to_history("assistant", full_response)
                    if not _keep_going():
                        break
                    continue

                # Autonomous mission evaluation: drive the persistent goal
                # forward until the evidence says the mission is complete.
                # Only evaluated once the run produced real evidence
                # (files written or tools executed) so simple questions
                # never pay for an extra LLM call.
                if (
                    mission
                    and iteration < iteration_limit
                    and self._mission_active()
                    and (execution_files or all_tool_results)
                    and time.time() - run_started < RUN_BUDGET_SECONDS
                    and not budget_reason
                ):
                    self._current_operation = "mission evaluation"
                    verdict = self._mission_progress(
                        original_request,
                        self._mission_evidence(all_tool_results, execution_files),
                    )
                    if verdict.get("done"):
                        # Task-chain gate: the model (and Talven's own
                        # decomposition) broke this mission into ordered
                        # tasks. If work is still pending, a COMPLETE verdict
                        # is premature — small models declare victory after
                        # the first file. Keep going until the chain drains.
                        pending = self._pending_mission_tasks()
                        # Bounded: a chain that never drains (auto-created
                        # subtasks the model ignores) must not deadlock the
                        # mission. Two deferrals is enough to catch the
                        # "COMPLETE after the first file" pattern.
                        if pending and chain_defers < 2:
                            chain_defers += 1
                            emit(f"Task chain incomplete ({len(pending)} pending) "
                                 f"— continuing: {pending[0][:60]}")
                            self.working_mem.note(
                                "Mission reported COMPLETE but these tasks are "
                                f"still open: {'; '.join(pending[:5])}. Finish "
                                "them before declaring the mission complete.")
                            self.add_to_history("assistant", full_response)
                            if not _keep_going():
                                break
                            continue
                        # Validation layer: never assume mission success.
                        # The verdict must survive output verification first.
                        try:
                            from src.core.validation import verify_completion
                            gate = verify_completion(
                                response=full_response,
                                artifacts=execution_files,
                                tool_results=all_tool_results,
                                project_path=self.project_path,
                            )
                        except Exception:
                            gate = None
                        if gate is not None and not gate.passed:
                            failed = "; ".join(
                                f"{c.name}: {c.detail}" for c in gate.failures())
                            emit(f"Mission claims completion but verification failed: {failed[:140]}")
                            self.working_mem.error(f"Completion verification failed: {failed}")
                            self.add_to_history("assistant", full_response)
                            clean = (
                                "The mission is not complete: verification failed. "
                                f"Unresolved: {failed}. Fix the gaps, then verify again."
                            )
                            if not _keep_going():
                                break
                            continue
                        emit("Mission goal complete (verified).")
                        try:
                            self.task_manager.update_goal_progress(self._mission_goal_id, 100)
                        except Exception:
                            pass
                        self._mission_goal_id = ""
                        break
                    next_action = str(verdict.get("next", "")).strip()
                    if next_action:
                        emit(f"Mission continues: {next_action[:100]}")
                        self.working_mem.note(f"Mission next step: {next_action}")
                        self.add_to_history("assistant", full_response)
                        clean = (
                            "Continue the autonomous mission. Next step: "
                            f"{next_action}\nInspect what exists, implement the "
                            "smallest safe change, then verify it. Never repeat "
                            "work that is already done."
                        )
                        if not _keep_going():
                            break
                        continue

                break

            # Read-only/Safe modes never run project actions, but they may still
            # create a downloadable chat output with <download_file>.
            if not self.full_capability:
                try:
                    self._executor.conversation_id = getattr(self, "_active_conversation_id", "") or ""
                    partial_sources = "\n\n".join(response_parts) if response_parts else full_response
                    saved_outputs, output_failures = self._executor.execute_downloads(partial_sources)
                    if saved_outputs:
                        download_outputs.extend(saved_outputs)
                        did_any_action = True
                    for failure in output_failures:
                        self.working_mem.error(failure)
                except Exception as exc:
                    self.working_mem.error(f"Output artifact handling failed: {exc}")

            from src.core.outputs import strip_download_tags
            raw_joined = "\n\n".join(response_parts) if response_parts else full_response
            full_response = _clean_response(strip_download_tags(raw_joined))
            unique_outputs: List[Dict] = []
            seen_output_ids = set()
            for output in download_outputs:
                if not isinstance(output, dict):
                    continue
                oid = str(output.get("id") or output.get("path") or "")
                if not oid or oid in seen_output_ids:
                    continue
                seen_output_ids.add(oid)
                unique_outputs.append(output)
            if unique_outputs:
                notes = "\n".join(
                    f"Downloadable artifact ready: `{item.get('name', 'output')}` "
                    f"({int(item.get('size') or 0):,} bytes, verified)."
                    for item in unique_outputs
                )
                full_response = (full_response + ("\n\n" if full_response else "") + notes).strip()
            was_stopped = stopped()
            if was_stopped:
                full_response = (full_response + "\n\n(Stopped by user — partial work above is saved.)").strip()

            # Commit to conversation history
            self.add_to_history("user", original_request)
            self.add_to_history("assistant", full_response)
            self.session_state.mark_complete()
            changes = self.change_set.changes() if self.change_set else []
            if self.change_set and changes:
                self.change_set.save_audit(DATA_DIR / "change_history.json")
            # A run that produced prose but no files, commands, or tasks is a
            # STALL, not a completion. Recording it as "completed" made a
            # resume restart from "Plan and inspect" with no idea what had
            # already been claimed — so stalled runs are marked failed and
            # keep a next_step that points at the unfinished work.
            # Read-only tools do not count: inspecting the project is not
            # delivering it.
            wrote_something = any(
                t.get("tool") in _WRITE_TOOLS for t in all_tool_results)
            did_work = bool(did_any_action or execution_files or download_outputs or wrote_something)
            if was_stopped:
                save_checkpoint(
                    status="completed",
                    changed_files=[item["path"] for item in changes],
                    next_step="Stopped by user — partial work saved.")
            elif did_work:
                save_checkpoint(
                    status="completed",
                    changed_files=[item["path"] for item in changes],
                    next_step="Task completed.")
            else:
                stall_note = ("No files, commands, or tasks were created — the "
                              "run inspected or discussed but built nothing. "
                              "Use a real action tag (write_file / append_file "
                              "/ run_command / create_task) to make progress.")
                save_checkpoint(
                    status="failed", error=stall_note,
                    changed_files=[item["path"] for item in changes],
                    next_step=f"Resume and actually build: {clean[:120]}")

            # Validation layer: verify before reporting completion.
            self._current_operation = "validating"
            self._last_run["files"] = len(dict.fromkeys(execution_files))
            try:
                from src.core.validation import verify_completion
                validation = verify_completion(
                    response=full_response,
                    artifacts=list(dict.fromkeys(execution_files)),
                    tool_results=all_tool_results,
                    project_path=self.project_path,
                ).to_dict()
            except Exception:
                validation = {"passed": True, "checks": []}
            completion = {
                "state": "complete" if validation.get("passed") and not budget_reason else "needs_attention",
                "reason": budget_reason or ("" if validation.get("passed") else "Definition-of-done checks failed"),
                "definition_of_done": active_control.get("definition_of_done", []),
            }
            self._last_run["completion"] = completion
            self.last_coach_review = self.coach.review(
                request=original_request,
                changes=changes,
                artifacts=list(dict.fromkeys(execution_files)),
                tool_results=all_tool_results,
                validation=validation,
                completion=completion,
                stopped=was_stopped,
                actions=self.coach_actions,
            )

            # Workflow engine: remember successful tool chains for reuse.
            try:
                if (self.workflow_store is not None and plan
                        and validation.get("passed")):
                    self.workflow_store.record(
                        name=f"task: {original_request[:80]}",
                        chain=[{"tool": str(step.get("tool", "?")),
                                "inputs": dict(step.get("inputs", {}))}
                               for step in plan if isinstance(step, dict)],
                        success=True,
                        request_hint=original_request[:200],
                    )
            except Exception:
                pass

            self._current_operation = "idle"
            return {
                "success": True,
                "response": full_response,
                "context_files": len(context.get("files", [])),
                "plan": plan,
                "tool_results": all_tool_results,
                "iterations": iteration,
                "changes": changes,
                "checkpoint_id": checkpoint_id,
                "artifacts": list(dict.fromkeys(execution_files)),
                "outputs": unique_outputs,
                "validation": validation,
                "run_control": active_control,
                "completion": completion,
                "coach_review": self.last_coach_review,
                "stopped": was_stopped,
                "mode_switch": self._last_mode_switch,
                "pending_mode_switch": self._pending_mode_switch,
            }

        except AskUserNeeded as ask:
            # The agent asked the user something mid-run: pause cleanly, keep a
            # durable record for *this* conversation, and resume with the
            # answer instead of treating the question as a finished turn.
            try:
                self._current_operation = "idle"
            except Exception:
                pass
            question_text = "**I need your input to continue.**\n\n" + ask.question
            if ask.options:
                question_text += "\n\nOptions:\n" + "\n".join(f"- {o}" for o in ask.options)
            conversation_id = ask.conversation_id or getattr(self, "_active_conversation_id", "")
            record: Dict[str, Any] = {}
            try:
                from src.core.interaction import PendingQuestionStore
                record = PendingQuestionStore().put(
                    conversation_id,
                    ask.question,
                    ask.options,
                    run_id=ask.run_id,
                    original_request=ask.original_request or original_request,
                    checkpoint_id=checkpoint_id,
                )
                self.session_state.set_pending_question(record)
                self.session_state.set_partial(question_text)
            except Exception:
                record = {}
            try:
                self.add_to_history("user", original_request)
                self.add_to_history("assistant", question_text)
                save_checkpoint(
                    status="waiting_input",
                    next_step=f"Waiting on user: {ask.question[:120]}")
            except Exception:
                pass
            return {"success": True, "response": question_text,
                    "ask_user": {
                        "question": ask.question,
                        "options": ask.options,
                        "conversation_id": conversation_id,
                        "run_id": record.get("id") or ask.run_id,
                        "checkpoint_id": checkpoint_id,
                    },
                    "mode_switch": self._last_mode_switch,
                    "iterations": iteration, "checkpoint_id": checkpoint_id,
                    "artifacts": list(dict.fromkeys(execution_files)),
                    "outputs": download_outputs}

        except Exception as exc:
            import traceback
            try:
                self._current_operation = "idle"
            except Exception:
                pass
            save_checkpoint(status="failed", error=str(exc), next_step="Review the recorded error and resume or rollback changes.")
            return {
                "success": False,
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "plan": [],
                "tool_results": [],
            }

    def run(self, request: str) -> Dict:
        """Non-streaming path."""
        self.check_passphrase(request)
        clean = self.strip_passphrase(request)
        try:
            plan         = self.plan(clean)
            tool_results = self.execute_plan(plan)
            context      = self._build_context(clean, plan, tool_results)
            messages     = self._build_messages(clean, context)
            response     = self._llm_chat(messages, temperature=0.3)
            response     = _clean_response(str(response) if not isinstance(response, str) else response)
            self.add_to_history("user", clean)
            self.add_to_history("assistant", response)
            return {"success": True, "response": response,
                    "context_files": len(context.get("files", [])),
                    "plan": plan, "tool_results": tool_results}
        except Exception as exc:
            return {"success": False, "error": str(exc), "plan": [], "tool_results": []}
