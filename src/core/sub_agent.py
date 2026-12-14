"""
Talven Sub-Agent System

A SubAgent runs a focused, single-purpose task with its own context window
and tool access. The main Agent can spawn multiple SubAgents in parallel
threads and collect their results.

Usage:
    spawner = SubAgentSpawner(llm_provider, project_path)
    results = spawner.run_parallel([
        SubAgentTask("Read and summarize main.py", tools=["read_file"]),
        SubAgentTask("Check test results", tools=["test_runner"]),
        SubAgentTask("Check git status", tools=["git"]),
    ])
"""
from __future__ import annotations

import json
import threading
import time
import datetime
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from src.llm.provider import LLMProvider
from src.tools.registry import ToolRegistry


_TODAY = datetime.date.today().isoformat()


@dataclass
class SubAgentTask:
    """Specification for a focused sub-agent task."""
    goal: str
    tools: List[str] = field(default_factory=list)
    context: str = ""
    timeout: int = 60
    max_tool_calls: int = 3


@dataclass
class SubAgentResult:
    """Result from a sub-agent execution."""
    goal: str
    success: bool
    response: str
    tool_results: List[Dict] = field(default_factory=list)
    duration_seconds: float = 0.0
    error: str = ""


class SubAgent:
    """
    A focused agent that executes a single well-defined task.

    Each SubAgent has its own context window and tool registry.
    It uses a stripped-down prompt focused solely on its goal.
    """

    PROMPT = """\
You are a focused task-execution agent. You have ONE goal to complete.
Do not deviate. Do not explain what you're going to do — just do it.

TODAY: {today}
GOAL: {goal}

Available tools (use them to complete the goal):
{tool_list}

{context_section}

Tool protocol: to call a tool, emit ONE JSON object on its own line and
nothing else in that turn, for example:
{{"tool": "read_file", "inputs": {{"path": "src/main.py"}}}}
When the goal is complete, reply with a concise factual answer and no JSON.
Never claim a tool ran unless you emitted the call and saw its result.

Instructions:
1. Complete the goal using the tools provided.
2. If a tool fails, try an alternative approach.
3. Give a concise, factual answer. No padding.
4. If you cannot complete the goal, say exactly why.
"""

    def __init__(
        self,
        llm_provider: LLMProvider,
        project_path: str,
        task: SubAgentTask,
        on_status: Optional[Callable[[str], None]] = None,
    ):
        self.llm = llm_provider
        self.registry = ToolRegistry(project_path)
        self.task = task
        self.on_status = on_status
        self._tool_results: List[Dict] = []

    def _emit(self, msg: str) -> None:
        if self.on_status:
            try:
                self.on_status(f"[sub-agent] {msg}")
            except Exception:
                pass

    def _execute_tool(self, name: str, inputs: Dict) -> Dict:
        """Execute a tool if it is in this sub-agent's allowed list."""
        if self.task.tools and name not in self.task.tools:
            return {"success": False, "error": f"Tool {name!r} not in allowed list for this sub-agent"}
        return self.registry.execute(name, inputs)

    def _build_messages(self, extra_context: str = "") -> List[Dict]:
        tool_list = "\n".join(
            f"- {t}: {self.registry.TOOL_DESCRIPTIONS.get(t, t)}"
            for t in (self.task.tools or ["git", "test_runner", "list_files"])
        )
        context_section = ""
        if self.task.context:
            context_section = f"CONTEXT:\n{self.task.context}\n"
        if extra_context:
            context_section += f"\nPREVIOUS TOOL RESULTS:\n{extra_context}\n"
        system = self.PROMPT.format(
            today=_TODAY,
            goal=self.task.goal,
            tool_list=tool_list or "(no tools)",
            context_section=context_section,
        )
        return [{"role": "system", "content": system},
                {"role": "user", "content": self.task.goal}]

    @staticmethod
    def _parse_tool_calls(response: str, allowed: List[str], limit: int = 2) -> List[Dict]:
        """Extract structured tool calls from a model response.

        Only JSON objects with a ``tool`` name and object ``inputs`` count.
        A prose mention of a tool ("I could run git status") is not a call —
        the old substring matcher executed tools that were merely mentioned.
        """
        import re as _re

        candidates: List[Dict] = []
        seen: set = set()
        text = str(response or "")
        blocks: List[Any] = _re.findall(
            r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=_re.S)
        # Also accept bare JSON objects, including nested ``inputs`` objects.
        # A regex that stops at the first ``}`` misses every real tool call.
        decoder = json.JSONDecoder()
        for match in _re.finditer(r"\{", text):
            try:
                payload, _ = decoder.raw_decode(text[match.start():])
            except (json.JSONDecodeError, ValueError):
                continue
            blocks.append(payload)
        for block in blocks:
            if isinstance(block, str):
                try:
                    block = json.loads(block)
                except (json.JSONDecodeError, TypeError):
                    continue
            if not isinstance(block, dict):
                continue
            calls = block.get("tool_calls")
            payloads = calls if isinstance(calls, list) else [block]
            for item in payloads:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("tool") or item.get("name") or "").strip()
                inputs = item.get("inputs", item.get("arguments", {}))
                if isinstance(inputs, str):
                    try:
                        inputs = json.loads(inputs)
                    except (json.JSONDecodeError, TypeError):
                        inputs = {}
                if not isinstance(inputs, dict):
                    inputs = {}
                if not name or (allowed and name not in allowed):
                    continue
                key = (name, json.dumps(inputs, sort_keys=True, default=str))
                if key in seen:
                    continue
                seen.add(key)
                candidates.append({"tool": name, "inputs": inputs})
                if len(candidates) >= limit:
                    return candidates
        return candidates

    def run(self) -> SubAgentResult:
        start = time.monotonic()
        try:
            tool_context = ""
            tool_calls = 0

            # Simple agentic loop for the sub-agent (bounded tool calls).
            while tool_calls < max(1, int(self.task.max_tool_calls or 1)):
                messages = self._build_messages(tool_context)
                try:
                    response = self.llm.chat(messages, temperature=0.2, max_tokens=512)
                    if not isinstance(response, str):
                        response = str(response)
                except Exception as e:
                    return SubAgentResult(
                        goal=self.task.goal,
                        success=False,
                        response="",
                        error=str(e),
                        duration_seconds=time.monotonic() - start,
                    )

                allowed = list(self.task.tools or ["git", "test_runner", "list_files"])
                requested = self._parse_tool_calls(
                    response, allowed, limit=max(1, self.task.max_tool_calls - tool_calls)
                )
                if not requested:
                    # No structured call: this is the final answer.
                    return SubAgentResult(
                        goal=self.task.goal,
                        success=True,
                        response=response,
                        tool_results=self._tool_results,
                        duration_seconds=time.monotonic() - start,
                    )

                for call in requested:
                    name, inputs = call["tool"], call["inputs"]
                    if name not in allowed:
                        continue
                    self._emit(f"{name} {json.dumps(inputs)[:120]}")
                    result = self._execute_tool(name, inputs)
                    self._tool_results.append({"tool": name, "inputs": inputs, "result": result})
                    tool_context += (
                        f"\n{name} {json.dumps(inputs)[:200]} -> "
                        f"{json.dumps(result, default=str)[:1500]}\n"
                    )
                    tool_calls += 1
                    if not result.get("success", False) and tool_calls >= self.task.max_tool_calls:
                        break

            # Ran all tool calls, generate final summary
            messages = self._build_messages(tool_context)
            messages.append({"role": "user", "content": "Summarize your findings concisely."})
            try:
                final = self.llm.chat(messages, temperature=0.2, max_tokens=400)
                if not isinstance(final, str):
                    final = str(final)
            except Exception:
                final = tool_context[:500]

            return SubAgentResult(
                goal=self.task.goal,
                success=True,
                response=final,
                tool_results=self._tool_results,
                duration_seconds=time.monotonic() - start,
            )

        except Exception as exc:
            return SubAgentResult(
                goal=self.task.goal,
                success=False,
                response="",
                error=str(exc),
                duration_seconds=time.monotonic() - start,
            )


class SubAgentSpawner:
    """
    Spawns and coordinates multiple SubAgents.

    Sub-agents run in parallel threads (safe because they each have
    their own LLM client and registry — no shared mutable state).
    """

    def __init__(
        self,
        llm_provider: LLMProvider,
        project_path: str,
        on_status: Optional[Callable[[str], None]] = None,
    ):
        self.llm = llm_provider
        self.project_path = project_path
        self.on_status = on_status

    def run_parallel(
        self,
        tasks: List[SubAgentTask],
        timeout: int = 120,
    ) -> List[SubAgentResult]:
        """
        Run multiple sub-agent tasks in parallel threads.
        Returns results in the same order as tasks.
        """
        if not tasks:
            return []

        results: List[Optional[SubAgentResult]] = [None] * len(tasks)

        def run_task(index: int, task: SubAgentTask) -> None:
            agent = SubAgent(
                llm_provider=self.llm,
                project_path=self.project_path,
                task=task,
                on_status=self.on_status,
            )
            results[index] = agent.run()

        threads = [
            threading.Thread(target=run_task, args=(i, task), daemon=True)
            for i, task in enumerate(tasks)
        ]

        for t in threads:
            t.start()

        for t in threads:
            t.join(timeout=timeout)

        # Fill in any threads that timed out
        return [
            r if r is not None else SubAgentResult(
                goal=tasks[i].goal,
                success=False,
                response="",
                error="Sub-agent timed out",
            )
            for i, r in enumerate(results)
        ]

    def run_sequential(self, tasks: List[SubAgentTask]) -> List[SubAgentResult]:
        """Run sub-agent tasks one at a time."""
        return [
            SubAgent(
                llm_provider=self.llm,
                project_path=self.project_path,
                task=task,
                on_status=self.on_status,
            ).run()
            for task in tasks
        ]

    def format_results(self, results: List[SubAgentResult]) -> str:
        """Format sub-agent results into a readable summary for the main agent."""
        if not results:
            return "(no sub-agent results)"
        lines = []
        for i, r in enumerate(results, 1):
            status = "OK" if r.success else "FAILED"
            lines.append(f"### Sub-agent {i}: {r.goal} [{status}]")
            if r.success:
                lines.append(r.response[:1000])
            else:
                lines.append(f"Error: {r.error}")
            lines.append(f"Duration: {r.duration_seconds:.1f}s")
            lines.append("")
        return "\n".join(lines)
