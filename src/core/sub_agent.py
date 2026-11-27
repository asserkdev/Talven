"""
ForgeAI Sub-Agent System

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
from typing import Callable, Dict, List, Optional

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

Instructions:
1. Complete the goal using the tools provided.
2. If a tool fails, try an alternative approach.
3. Give a concise, factual answer. No padding.
4. If you cannot complete the goal, say exactly why.

Respond with your findings after using any needed tools.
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
        """Execute a tool if it's in the allowed list."""
        if self.task.tools and name not in self.task.tools:
            return {"success": False, "error": f"Tool {name!r} not in allowed list for this sub-agent"}
        return self.registry.execute(name, inputs)

    def _build_messages(self, extra_context: str = "") -> List[Dict]:
        tool_list = "\n".join(
            f"- {t}: {self.registry.TOOL_DESCRIPTIONS.get(t, t)}"
            for t in (self.task.tools or list(self.registry.list_tools()))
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

    def run(self) -> SubAgentResult:
        start = time.monotonic()
        try:
            tool_context = ""
            tool_calls = 0

            # Simple agentic loop for the sub-agent (max 3 tool calls)
            for _ in range(self.task.max_tool_calls):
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

                # Check if the response requests a tool call.
                # Word-boundary matching: plain substring checks misfire
                # ("git" inside "legitimate"). An empty tool list means
                # the default read-only set, never "no tools at all".
                import re as _re
                lowered = response.lower()
                candidate_tools = self.task.tools or ["git", "test_runner", "list_files"]
                tool_called = False
                for tool_name in candidate_tools:
                    if not _re.search(r"(?<![a-z0-9_])" + _re.escape(tool_name) + r"(?![a-z0-9_])", lowered):
                        continue
                        # Try to extract simple inputs from the response
                        # For now just run the most obvious tool for common patterns
                        if tool_name == "git" and "status" in response.lower():
                            result = self._execute_tool("git", {"action": "status"})
                            tool_context += f"\n{tool_name}: {json.dumps(result, indent=2)[:800]}\n"
                            self._tool_results.append({"tool": tool_name, "result": result})
                            tool_called = True
                            tool_calls += 1
                            break
                        elif tool_name == "test_runner":
                            result = self._execute_tool("test_runner", {"command": "python -m pytest -q --tb=short"})
                            tool_context += f"\n{tool_name}: {json.dumps(result, indent=2)[:1500]}\n"
                            self._tool_results.append({"tool": tool_name, "result": result})
                            tool_called = True
                            tool_calls += 1
                            break
                        elif tool_name == "list_files":
                            result = self._execute_tool("list_files", {"path": "."})
                            tool_context += f"\n{tool_name}: {json.dumps(result, indent=2)[:800]}\n"
                            self._tool_results.append({"tool": tool_name, "result": result})
                            tool_called = True
                            tool_calls += 1
                            break

                if not tool_called:
                    # No more tool calls needed — we have a final answer
                    return SubAgentResult(
                        goal=self.task.goal,
                        success=True,
                        response=response,
                        tool_results=self._tool_results,
                        duration_seconds=time.monotonic() - start,
                    )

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
