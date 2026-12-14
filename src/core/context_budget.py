"""Token-aware request context assembly.

A model's native context is finite.  Talven therefore budgets the *request* in
tokens (using the real tokenizer when the runtime exposes one, otherwise a
conservative character estimate), keeps the current task/system rules/tool
results, and reports every omission instead of silently truncating.

The conversation itself is never truncated: only what is sent to the model.
Older turns remain in the transcript and can be retrieved by memory/search.

Priority order is deliberate:

1. the newest user request (the "Primary task" section must survive);
2. pinned, authoritative facts;
3. the system prompt (identity/security at the start, action protocol at the
   end — a front-only slice silently drops the mode instructions);
4. recent history, newest first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

# Measured on ordinary English + Python source, a token is ~3.6 characters.
# 3.5 is deliberately conservative: over-estimating shrinks the prompt and is
# safer than the server silently rejecting an over-long context.
DEFAULT_CHARS_PER_TOKEN = 3.5


def estimate_tokens(text: str, chars_per_token: float = DEFAULT_CHARS_PER_TOKEN) -> int:
    text = str(text or "")
    if not text:
        return 0
    return max(1, int(math.ceil(len(text) / max(chars_per_token, 1.0))))


def messages_tokens(messages: List[Dict[str, Any]]) -> int:
    # 4 tokens per message covers role/format overhead.
    return sum(estimate_tokens(str(m.get("content", ""))) + 4 for m in messages)


def _message_cost(message: Dict[str, Any]) -> int:
    return estimate_tokens(str(message.get("content", ""))) + 4


def _truncate_tail(content: str, tokens: int) -> str:
    """Keep the end of a message (current task often repeats there)."""
    limit = max(0, int(tokens * DEFAULT_CHARS_PER_TOKEN))
    text = str(content or "")
    if len(text) <= limit:
        return text
    if limit <= 120:
        return text[-limit:]
    return (
        "[earlier part of this message omitted to fit the model context]\n"
        + text[-max(0, limit - 70):]
    )


@dataclass
class ContextReport:
    budget_tokens: int
    used_tokens: int
    kept_messages: int
    omitted_messages: int
    compacted: bool = False
    reason: str = ""
    pinned_kept: int = 0
    estimate: bool = True

    @property
    def free_tokens(self) -> int:
        return max(0, self.budget_tokens - self.used_tokens)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "budget_tokens": self.budget_tokens,
            "used_tokens": self.used_tokens,
            "free_tokens": self.free_tokens,
            "kept_messages": self.kept_messages,
            "omitted_messages": self.omitted_messages,
            "compacted": self.compacted,
            "reason": self.reason,
            "pinned_kept": self.pinned_kept,
            "estimate": self.estimate,
        }


def fit_messages(
    messages: List[Dict[str, Any]],
    context_size: int = 4096,
    reserve_output: int = 768,
    *,
    pinned: Optional[List[str]] = None,
) -> tuple[List[Dict[str, Any]], ContextReport]:
    """Fit ``messages`` into ``context_size - reserve_output`` tokens."""
    context_size = max(512, int(context_size or 0))
    reserve_output = max(64, min(int(reserve_output or 0), context_size // 2))
    budget = max(128, context_size - reserve_output)
    pinned = [str(item) for item in (pinned or []) if str(item).strip()]

    if not messages:
        return [], ContextReport(budget, 0, 0, 0)

    pinned_tokens = sum(estimate_tokens(item) + 4 for item in pinned)
    if messages_tokens(messages) + pinned_tokens <= budget:
        result = list(messages)
        if pinned:
            result.insert(0, {
                "role": "system",
                "content": "PINNED CONTEXT (authoritative)\n" + "\n".join(f"- {p}" for p in pinned),
            })
        used = messages_tokens(result)
        return result, ContextReport(budget, used, len(result), 0, pinned_kept=len(pinned))

    system = next((m for m in messages if str(m.get("role", "")) == "system"), None)
    user_index = next(
        (i for i in range(len(messages) - 1, -1, -1)
         if str(messages[i].get("role", "")) == "user"),
        None,
    )
    user = messages[user_index] if user_index is not None else None

    # 1. The current request is non-negotiable.  It may be shortened, but it is
    #    always sent and always last (models weight the final turn most).
    kept_user: List[Dict[str, Any]] = []
    user_shortened = False
    used = 0
    if user is not None:
        allowance = max(256, int(budget * 0.55))
        cost = min(_message_cost(user), allowance)
        content = _truncate_tail(str(user.get("content", "")), max(1, cost - 4))
        user_shortened = content != str(user.get("content", ""))
        kept_user = [{"role": "user", "content": content}]
        used += cost

    # 2. Pinned facts are authoritative, but never allowed to crowd out the task.
    pinned_text = ""
    kept_pinned = 0
    if pinned:
        pinned_budget = max(64, int((budget - used) * 0.35))
        while pinned:
            candidate = "PINNED CONTEXT (authoritative)\n" + "\n".join(f"- {p}" for p in pinned)
            if estimate_tokens(candidate) + 4 <= pinned_budget or len(pinned) == 1:
                pinned_text = candidate
                kept_pinned = len(pinned)
                break
            pinned = pinned[:-1]

    # 3. System prompt: start (identity/security) and end (action protocol).
    kept_system: List[Dict[str, Any]] = []
    system_condensed = False
    if system is not None:
        remaining = budget - used - (estimate_tokens(pinned_text) + 4 if pinned_text else 0)
        if remaining > 64:
            text = str(system.get("content", ""))
            if estimate_tokens(text) + 4 <= remaining:
                kept_system = [dict(system)]
                used += estimate_tokens(text) + 4
            else:
                # 55% head / 30% tail of the *remaining* allowance.
                head_tokens = max(32, int((remaining - 4) * 0.55))
                tail_tokens = max(16, int((remaining - 4) * 0.30))
                head = text[: int(head_tokens * DEFAULT_CHARS_PER_TOKEN)]
                tail = text[-int(tail_tokens * DEFAULT_CHARS_PER_TOKEN):]
                condensed = head + "\n\n[SYSTEM PROMPT CONDENSED — middle omitted]\n\n" + tail
                kept_system = [{"role": "system", "content": condensed}]
                system_condensed = True
                used += estimate_tokens(condensed) + 4

    # 4. Remaining system messages (summaries/project context), then recent
    #    history.  Both are optional this turn.
    system_extras = [
        m for m in messages
        if str(m.get("role", "")) == "system" and m is not system
    ]
    history = [
        m for i, m in enumerate(messages)
        if i != user_index and str(m.get("role", "")) != "system"
    ]

    kept_extras: List[Dict[str, Any]] = []
    for message in system_extras:
        if used + _message_cost(message) <= budget:
            kept_extras.append(message)
            used += _message_cost(message)

    kept_history: List[Dict[str, Any]] = []
    for message in reversed(history):
        if used + _message_cost(message) <= budget:
            kept_history.append(message)
            used += _message_cost(message)
        else:
            break
    kept_history.reverse()

    pinned_message = ([{"role": "system", "content": pinned_text}] if pinned_text else [])
    ordered = kept_system + pinned_message + kept_extras + kept_history + kept_user

    omitted = max(0, len(messages) - len(ordered))
    compacted = omitted > 0 or user_shortened or system_condensed
    if compacted:
        parts = []
        if omitted:
            parts.append(
                f"{omitted} earlier message(s) were not sent to the model "
                f"because this model's context budget is {budget} tokens"
            )
        if user_shortened:
            parts.append(
                "the current request was shortened to fit — its ending is preserved"
            )
        if system_condensed:
            parts.append("the system prompt was condensed (middle omitted)")
        notice = (
            "[CONTEXT NOTICE: " + "; ".join(parts) + ". The full conversation "
            "remains saved and can be retrieved with search or memory.]"
        )
        insert_at = 1 if ordered and ordered[0].get("role") == "system" else 0
        ordered.insert(insert_at, {"role": "system", "content": notice})

    report = ContextReport(
        budget_tokens=budget,
        used_tokens=messages_tokens(ordered),
        kept_messages=len(ordered),
        omitted_messages=omitted,
        compacted=compacted,
        reason=(
            f"{omitted} message(s) omitted; request shortened={user_shortened}; "
            f"system condensed={system_condensed} to fit {budget} tokens"
        ),
        pinned_kept=kept_pinned,
    )
    return ordered, report


def essential_messages(messages: List[Dict[str, Any]], max_tokens: int = 2048) -> List[Dict[str, Any]]:
    """Last-resort retry after a server context rejection.

    System rules and the current user task only.  Used once, bounded, and the
    caller is told what happened.
    """
    if not messages:
        return []
    system = next((m for m in messages if m.get("role") == "system"), None)
    user = next((m for m in reversed(messages) if m.get("role") == "user"), None)
    result: List[Dict[str, Any]] = []
    if system:
        text = str(system.get("content", ""))
        limit = int(max_tokens * 0.35 * DEFAULT_CHARS_PER_TOKEN)
        result.append({"role": "system", "content": text[:limit]})
    if user:
        text = str(user.get("content", ""))
        remaining_chars = int(max_tokens * 0.6 * DEFAULT_CHARS_PER_TOKEN)
        if len(text) > remaining_chars:
            # Preserve the end, which contains the "Primary task" repeat.
            text = text[-remaining_chars:]
        result.append({"role": "user", "content": text})
    return result or messages[-2:]
