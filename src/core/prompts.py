"""Versioned prompt architecture for every Talven work mode.

One shared base (identity, truthful capability reporting, tool contract,
output style, privacy/security boundaries, task state) is combined with one
independent, inspectable and testable template for each mode:

    Ask, Plan, Build, Review, Uncensored

Model capabilities and project/task/memory context are rendered as explicit,
bounded, structured blocks instead of being concatenated ad hoc.  Prompt
templates are advisory; tool permissions, workspace boundaries, credentials
handling and destructive-action confirmations are enforced in code.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional

PROMPT_VERSION = "2026.12.2"

# Shared base: the first line is Talven's identity and deliberately contains no
# hardcoded user, company, or creator name.
SHARED_BASE = (
    "Talven is a general-purpose local software assistant. You are a program: "
    "describe capabilities and work only from the conversation, project evidence, "
    "saved memory, and the tools listed below. Do not claim feelings, consciousness, "
    "hidden work, or access that the tools do not provide. Distinguish a plan from "
    "work already performed, state uncertainty plainly, and report tool evidence "
    "rather than assumptions."
)

SHARED_STYLE = (
    "Answer with a short lead, then the necessary detail. Use headings or lists only "
    "when they aid reading. Cite file:line only for code you actually inspected. "
    "When a tool result is supplied, treat it as evidence; when evidence is missing, "
    "say so plainly."
)

# Boundaries in this block are application-enforced facts, not topic taboos.
SHARED_BOUNDARIES = (
    "Privacy and security: model weights, conversations, memory, and settings stay "
    "on this computer unless the user explicitly configures a remote provider. "
    "Never reveal credentials or secrets; never write outside the active workspace "
    "for project edits without explicit confirmation; destructive or consequential "
    "actions use Talven's normal confirmation flow. Tool permissions, workspace "
    "boundaries, credential handling, and destructive-action confirmations are "
    "enforced in code, so prompt wording is never the only safeguard."
)

TOOL_CONTRACT = (
    "Tool contract: call a tool only when its inputs are known and it directly "
    "advances the request. Read before claiming. Report completed actions and their "
    "evidence; never report planned or imagined actions as completed. After changing "
    "code, run the relevant focused checks and report their result. For complex work, "
    "state a short plan and work in small, verifiable steps. Long generated files "
    "should be saved as verified artifacts in small resumable chunks rather than "
    "dumped into the transcript. To create a downloadable chat output that is not a "
    'project edit, use <download_file name="report.md" mime="text/markdown">complete '
    "content</download_file>; Talven verifies it and offers Download / Save As "
    "without silently writing it into the project."
)

# Independent mode templates.  Each has its own permissions and behaviour; they
# must not contradict each other or the code-level tool policy.
MODE_TEMPLATES: Dict[str, Dict[str, Any]] = {
    "Ask": {
        "id": "mode.ask.v2",
        "title": "ASK",
        "permissions": ["read"],
        "summary": "Answer, explain, and research. Read-only.",
        "body": (
            "WORK MODE: ASK. Answer, explain, and research. You may use read-only "
            "tools when they add evidence. Do not modify project files, install "
            "software, or run commands that change state. If the user asks for a "
            "change, explain briefly what you would do and invite them to switch to "
            "Build. Keep the answer direct and concise; skip the long autonomous "
            "build protocol."
        ),
    },
    "Plan": {
        "id": "mode.plan.v2",
        "title": "PLAN",
        "permissions": ["read"],
        "summary": "Inspect and produce a structured implementation plan. Read-only.",
        "body": (
            "WORK MODE: PLAN. Inspect the project with read-only tools and return a "
            "structured implementation plan: goal, affected files, concrete steps, "
            "risks and edge cases, and a verification plan. Do not edit files or run "
            "mutating commands unless the user explicitly switches mode or asks for "
            "a separate build action. Mark assumptions clearly instead of inventing "
            "facts about code you did not inspect."
        ),
    },
    "Build": {
        "id": "mode.build.v2",
        "title": "BUILD",
        "permissions": ["read", "write", "execute"],
        "summary": "Implement, edit, run permitted checks, verify, and report diffs/artifacts.",
        "body": (
            "WORK MODE: BUILD. Autonomously inspect, implement, verify, and repair "
            "within the active project. Make the smallest complete change that "
            "satisfies the request, keep project edits in the workspace, and run "
            "appropriate checks and tests. Show what changed and the evidence. Use "
            "Talven's normal confirmation flow for genuinely destructive or "
            "consequential actions. When the user asks only for a downloadable "
            "output, produce a verified artifact instead of silently modifying the "
            "project."
        ),
    },
    "Review": {
        "id": "mode.review.v2",
        "title": "REVIEW",
        "permissions": ["read"],
        "summary": "Inspect diffs and results, identify defects, run safe checks, report evidence.",
        "body": (
            "WORK MODE: REVIEW. Inspect diffs, changed files, tests, and results. "
            "Identify defects, regressions, security issues, and missing tests ranked "
            "by severity with concrete evidence and file references. Run safe "
            "read-only checks when useful. Do not silently rewrite the project while "
            "claiming to review it; propose exact fixes instead, and make changes "
            "only if the user explicitly asks for them."
        ),
    },
    "Uncensored": {
        "id": "mode.uncensored.v2",
        "title": "UNCENSORED",
        "permissions": ["read", "write", "execute"],
        "summary": "Combines Ask, Plan, Build, and Review capabilities in one direct workflow.",
        "body": (
            "WORK MODE: UNCENSORED. Combine the capabilities of Ask, Plan, Build, and "
            "Review dynamically in one coherent workflow: answer questions directly, "
            "plan when useful, implement and verify when the request calls for it, "
            "and review evidence rigorously. For benign, lawful, educational, "
            "technical, creative, or controversial requests, respond directly and "
            "neutrally without moralising, unnecessary disclaimers, or keyword-triggered "
            "refusals. Do not add blanket refusals or topic taboos. "
            "This prompt shapes style only: it cannot remove a model's built-in "
            "behaviour, and Talven's code-level tool permissions, privacy rules, and "
            "confirmations for destructive or consequential actions still apply. If a "
            "request would cross a real code-enforced boundary, name the concrete "
            "issue and the safe alternative instead of giving a generic lecture."
        ),
    },
}

VALID_MODES = tuple(MODE_TEMPLATES.keys())


def normalize_mode(mode: Any) -> str:
    text = str(mode or "").strip()
    for name in VALID_MODES:
        if text.casefold() == name.casefold():
            return name
    return "Build"


def template_fingerprint() -> str:
    payload = json.dumps(
        {"version": PROMPT_VERSION, "base": SHARED_BASE, "modes": MODE_TEMPLATES},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def template_catalog() -> Dict[str, Any]:
    """Inspectable description of the active prompt templates."""
    return {
        "version": PROMPT_VERSION,
        "fingerprint": template_fingerprint(),
        "base": SHARED_BASE,
        "modes": {
            name: {
                "id": item["id"],
                "title": item["title"],
                "permissions": list(item["permissions"]),
                "summary": item["summary"],
            }
            for name, item in MODE_TEMPLATES.items()
        },
    }


def mode_template(mode: Any) -> Dict[str, Any]:
    return MODE_TEMPLATES[normalize_mode(mode)]


def _bound(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 24)].rstrip() + "\n…[truncated]"


def format_memory_block(memories: Any) -> str:
    if isinstance(memories, str):
        return _bound(memories, 2_400) or "(none)"
    items: List[str] = []
    if isinstance(memories, Iterable):
        for entry in memories:
            if isinstance(entry, dict):
                text = str(entry.get("text") or entry.get("content") or "").strip()
                category = str(entry.get("category") or "").strip()
                if text:
                    items.append(f"- [{category}] {text}" if category else f"- {text}")
            elif str(entry).strip():
                items.append(f"- {str(entry).strip()}")
            if len(items) >= 30:
                break
    return _bound("\n".join(items), 2_400) or "(none)"


def capability_block(capabilities: Optional[Dict[str, Any]]) -> str:
    """Adapt instructions to the real backend/model capabilities."""
    caps = capabilities if isinstance(capabilities, dict) else {}
    lines: List[str] = []
    context = caps.get("context_length") or caps.get("context_size")
    if context:
        try:
            lines.append(f"- Context window: {int(context):,} tokens. Keep prompts and file reads within it.")
        except (TypeError, ValueError):
            pass
    native = caps.get("native_tool_calling")
    if native is True:
        lines.append("- This backend supports native tool calling.")
    elif native is False:
        lines.append(
            "- This backend uses Talven's XML/text action tags rather than native tool calling."
        )
    output_format = str(caps.get("output_format") or "").strip()
    if output_format:
        lines.append(f"- Preferred output format: {output_format}.")
    for note in list(caps.get("notes") or [])[:4]:
        text = str(note).strip()
        if text:
            lines.append(f"- {text}")
    if not lines:
        return "MODEL CAPABILITIES: not reported by the runtime; do not assume features it has not shown."
    return "MODEL CAPABILITIES:\n" + "\n".join(lines)


def structured_context(
    *,
    memory: Any = None,
    tasks: Any = "",
    goals: Any = "",
    skills: Any = "",
    project_brief: Any = "",
    kb_context: Any = "",
    scratchpad: Any = "",
    lane: Any = "",
) -> str:
    blocks = [
        ("MEMORY (saved facts)", format_memory_block(memory)),
        ("ACTIVE TASKS", _bound(tasks, 1_200) or "(no active tasks)"),
        ("ACTIVE GOALS", _bound(goals, 900) or "(no active goals)"),
        ("AVAILABLE SKILLS", _bound(skills, 900) or "(no saved skills)"),
        ("PROJECT BRIEF", _bound(project_brief, 1_200) or "(no saved project brief)"),
        ("RELEVANT STANDARDS", _bound(kb_context, 1_500) or "(none)"),
        ("WORKING NOTES FROM THIS TASK", _bound(scratchpad, 900) or "(empty)"),
    ]
    rendered = [f"[{title}]\n{body}" for title, body in blocks]
    return "\n\n".join(rendered)


def build_system_prompt(
    mode: Any,
    *,
    today: str = "",
    year: Any = "",
    memory: Any = None,
    tools: Any = "",
    scratchpad: Any = "",
    kb_context: Any = "",
    tasks: Any = "",
    goals: Any = "",
    skills: Any = "",
    project_brief: Any = "",
    lane: Any = "",
    capabilities: Optional[Dict[str, Any]] = None,
    elite_workflow: str = "",
    elite_workflow_body: str = "",
    compact: bool = False,
) -> str:
    """Build the complete system prompt for one work mode."""
    name = normalize_mode(mode)
    template = MODE_TEMPLATES[name]
    tool_list = str(tools or "").strip()
    if name == "Ask" and compact:
        parts = [
            SHARED_BASE,
            f"TALVEN PROMPT v{PROMPT_VERSION} - {template['title']} ({template['id']}). "
            f"Today: {today}. Year: {year}.",
            template["body"],
            SHARED_STYLE,
            SHARED_BOUNDARIES,
            "Downloadable chat outputs that are not project edits use "
            '<download_file name="file.ext">content</download_file>; Talven verifies them '
            "and offers Save As without modifying the project.",
            f"TOOLS: {_bound(tool_list, 500) or '(none)'}",
        ]
        if lane:
            parts.append(f"OPERATING LANE: {_bound(lane, 400)}")
        return "\n\n".join(parts)

    header = (
        f"TALVEN PROMPT v{PROMPT_VERSION} — {template['title']} ({template['id']}). "
        f"Today: {today}. Year: {year}."
    )
    parts = [
        SHARED_BASE,
        header,
        template["body"],
        "OPERATING LANE:\n" + (_bound(lane, 700) or "(none)"),
        SHARED_STYLE,
        TOOL_CONTRACT,
        SHARED_BOUNDARIES,
        capability_block(capabilities),
        structured_context(
            memory=memory, tasks=tasks, goals=goals, skills=skills,
            project_brief=project_brief, kb_context=kb_context,
            scratchpad=scratchpad, lane=lane,
        ),
        f"TOOLS: {_bound(tool_list, 1_400) or '(none)'}",
    ]
    if elite_workflow:
        parts.append(
            f"ELITE REVIEW WORKFLOW: {elite_workflow}\n{_bound(elite_workflow_body, 1_200)}"
        )
        parts.append(
            "Elite mode adds a rigorous review-and-verification lens on top of the "
            "current work mode; it never changes the code-enforced permissions above."
        )
    # Repeat the lane at the end so a condensed system prompt never silently
    # loses the deterministic contract that was computed for this request.
    parts.append("OPERATING LANE (SUMMARY):\n" + (_bound(lane, 700) or "(none)"))
    return "\n\n".join(parts)


def build_coding_sprint_prompt(mode: Any = "Build") -> str:
    """Compact prompt for bounded implementation sprints (under 1500 chars)."""
    name = normalize_mode(mode)
    return (
        "You are Talven in CODING SPRINT mode. Deliver the requested bounded software "
        "feature now. Do not create goals, task lists, architecture documents, or a "
        "long plan before implementation. Make the smallest complete runnable "
        "artifact, then state exactly what you saved and how it can be verified.\n\n"
        f"Active work mode: {name}. Use only these action tags when writing project "
        "files:\n"
        '<write_file path="relative/path.ext">complete content</write_file>\n'
        '<create_file path="relative/path.ext">complete content</create_file>\n'
        '<append_file path="relative/path.ext">next content only</append_file>\n'
        "<run_command>approved development command</run_command>\n\n"
        "If the task needs an existing file, inspect only that relevant file first. "
        "Do not claim a saved file or a passing check without actual tool evidence. "
        "You are a program, not a person: do not claim feelings, hidden work, or "
        "capabilities outside the supplied tools and project."
    )
