"""
ForgeAI Working Memory / Scratchpad

A rolling per-task scratchpad the agent writes to during execution.
Gets injected into each subsequent LLM call so the model can build
on its own intermediate thoughts — like a notepad it carries through a task.

Different from conversation history (which is full turn-by-turn messages)
and persistent memory (which stores facts across sessions).
This is pure within-task working memory that clears when the task completes.
"""
from __future__ import annotations

import time
from typing import Dict, List


class WorkingMemory:
    """
    Rolling scratchpad for the current task.

    The agent can write thoughts, intermediate results, and decisions.
    All entries are injected into the next LLM prompt as context.
    Cleared automatically when a new task starts.
    """

    MAX_ENTRIES = 30        # Keep last N entries to avoid context overflow
    MAX_ENTRY_LEN = 500     # Truncate individual entries

    def __init__(self):
        self._entries: List[Dict] = []
        self._task_id: str = ""

    # ── Write ────────────────────────────────────────────────────────────────

    def think(self, thought: str) -> None:
        """Record an intermediate thought."""
        self._add("thought", thought)

    def note(self, fact: str) -> None:
        """Record a factual observation."""
        self._add("note", fact)

    def decision(self, text: str) -> None:
        """Record a decision the agent made."""
        self._add("decision", text)

    def tool_observation(self, tool: str, summary: str) -> None:
        """Record a summary observation from a tool result."""
        self._add("tool_observation", f"[{tool}] {summary}")

    def error(self, text: str) -> None:
        """Record an error or failure."""
        self._add("error", text)

    def _add(self, kind: str, content: str) -> None:
        entry = {
            "kind": kind,
            "content": str(content)[:self.MAX_ENTRY_LEN],
            "ts": time.time(),
        }
        self._entries.append(entry)
        if len(self._entries) > self.MAX_ENTRIES:
            self._entries = self._entries[-self.MAX_ENTRIES:]

    # ── Read / Format ────────────────────────────────────────────────────────

    def format(self) -> str:
        """Format scratchpad for injection into the LLM prompt."""
        if not self._entries:
            return ""
        lines = ["=== Working Memory (your notes from this task) ==="]
        for e in self._entries:
            kind = e["kind"].upper()
            content = e["content"]
            lines.append(f"[{kind}] {content}")
        return "\n".join(lines)

    def is_empty(self) -> bool:
        return len(self._entries) == 0

    def clear(self, task_id: str = "") -> None:
        """Clear scratchpad for a new task."""
        self._entries = []
        self._task_id = task_id

    def __len__(self) -> int:
        return len(self._entries)

    # ── Extract summaries from tool results ──────────────────────────────────

    def absorb_tool_result(self, tool: str, result: Dict) -> None:
        """
        Automatically extract a 1-line summary from a tool result
        and store it as a tool_observation.
        """
        if not result.get("success"):
            self.error(f"{tool} failed: {result.get('error', 'unknown error')[:200]}")
            return

        if tool == "test_runner":
            output = result.get("output", "")
            # Extract pass/fail summary
            match_line = ""
            for line in reversed(output.split("\n")):
                if "passed" in line or "failed" in line or "error" in line:
                    match_line = line.strip()
                    break
            self.tool_observation(tool, match_line or output[:200])

        elif tool == "git":
            output = result.get("output", "").strip()
            self.tool_observation(tool, output[:300])

        elif tool == "read_file":
            path = result.get("path", "?")
            content = result.get("content", "")
            lines = content.count("\n") + 1
            self.tool_observation(tool, f"Read {path} ({lines} lines, {len(content)} chars)")

        elif tool == "list_files":
            count = result.get("count", 0)
            files = result.get("files", [])
            top = ", ".join(files[:5])
            self.tool_observation(tool, f"{count} files. First few: {top}")

        elif tool in ("web_search", "search_files"):
            results = result.get("results", [])
            self.tool_observation(tool, f"{len(results)} results found")

        elif tool == "calculate":
            expr = result.get("expression", "")
            val = result.get("result", "")
            self.tool_observation(tool, f"{expr} = {val}")

        elif tool == "run_python":
            output = result.get("output", "").strip()
            rc = result.get("returncode", 0)
            self.tool_observation(tool, f"exit={rc}  {output[:200]}")

        else:
            self.tool_observation(tool, str(result)[:200])
