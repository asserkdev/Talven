"""
ForgeAI Syntax Highlighter

Converts markdown text to HTML with syntax-highlighted code blocks.
Uses regex — no external dependencies.
Supports Python, JavaScript/TypeScript, and generic code.
"""
from __future__ import annotations

import html
import re


# ── Token colors (dark theme) ─────────────────────────────────────────────────
COLORS = {
    "keyword":   "#c792ea",
    "builtin":   "#82aaff",
    "string":    "#c3e88d",
    "comment":   "#546e7a",
    "number":    "#f78c6c",
    "decorator": "#ffcb6b",
    "class_name":"#ffcb6b",
    "func_name": "#82aaff",
    "operator":  "#89ddff",
    "default":   "#e9edf5",
}

PY_KEYWORDS = {
    "False","None","True","and","as","assert","async","await",
    "break","class","continue","def","del","elif","else","except",
    "finally","for","from","global","if","import","in","is",
    "lambda","nonlocal","not","or","pass","raise","return",
    "try","while","with","yield",
}

PY_BUILTINS = {
    "abs","all","any","bin","bool","bytes","callable","chr","dict",
    "dir","divmod","enumerate","eval","exec","filter","float","format",
    "frozenset","getattr","globals","hasattr","hash","help","hex","id",
    "input","int","isinstance","issubclass","iter","len","list","locals",
    "map","max","min","next","object","open","ord","pow","print","property",
    "range","repr","reversed","round","set","setattr","slice","sorted",
    "staticmethod","str","sum","super","tuple","type","vars","zip",
}

JS_KEYWORDS = {
    "break","case","catch","class","const","continue","debugger","default",
    "delete","do","else","export","extends","false","finally","for",
    "function","if","import","in","instanceof","let","new","null","return",
    "super","switch","this","throw","true","try","typeof","undefined",
    "var","void","while","with","yield","async","await","of","from",
    "static","get","set","interface","type","enum","implements","abstract",
}


def _span(text: str, color: str, extra: str = "") -> str:
    style = f"color:{color};"
    if extra:
        style += extra
    return f'<span style="{style}">{text}</span>'


def _highlight_python(code: str) -> str:
    lines = []
    for line in code.split("\n"):
        escaped = html.escape(line)

        # Comments
        m = re.match(r'^(\s*)(#.*)$', escaped)
        if m:
            lines.append(m.group(1) + _span(m.group(2), COLORS["comment"], "font-style:italic;"))
            continue

        # Decorators
        m = re.match(r'^(\s*)(@\w[\w.]*)(.*)$', escaped)
        if m:
            escaped = m.group(1) + _span(m.group(2), COLORS["decorator"]) + m.group(3)

        # Strings (triple first, then single/double)
        def replace_string(m):
            return _span(m.group(0), COLORS["string"])
        escaped = re.sub(r'&#x27;&#x27;&#x27;.*?&#x27;&#x27;&#x27;|&quot;&quot;&quot;.*?&quot;&quot;&quot;', replace_string, escaped)
        escaped = re.sub(r'&#x27;[^&#x27;]*&#x27;|&quot;[^&quot;]*&quot;', replace_string, escaped)

        # Numbers
        escaped = re.sub(r'\b(\d+\.?\d*)\b', lambda m: _span(m.group(0), COLORS["number"]), escaped)

        # Keywords and builtins
        def replace_word(m):
            word = m.group(0)
            if word in PY_KEYWORDS:
                return _span(word, COLORS["keyword"])
            if word in PY_BUILTINS:
                return _span(word, COLORS["builtin"])
            return word
        escaped = re.sub(r'\b[a-zA-Z_]\w*\b', replace_word, escaped)

        lines.append(escaped)
    return "\n".join(lines)


def _highlight_js(code: str) -> str:
    lines = []
    for line in code.split("\n"):
        escaped = html.escape(line)

        # Comments
        m = re.match(r'^(\s*)(//.*|/\*.*)$', escaped)
        if m:
            lines.append(m.group(1) + _span(m.group(2), COLORS["comment"], "font-style:italic;"))
            continue

        # Strings
        def replace_string(m):
            return _span(m.group(0), COLORS["string"])
        escaped = re.sub(r'`[^`]*`|&#x27;[^&#x27;]*&#x27;|&quot;[^&quot;]*&quot;', replace_string, escaped)

        # Numbers
        escaped = re.sub(r'\b(\d+\.?\d*)\b', lambda m: _span(m.group(0), COLORS["number"]), escaped)

        # Keywords
        def replace_word(m):
            word = m.group(0)
            if word in JS_KEYWORDS:
                return _span(word, COLORS["keyword"])
            return word
        escaped = re.sub(r'\b[a-zA-Z_]\w*\b', replace_word, escaped)

        lines.append(escaped)
    return "\n".join(lines)


def _highlight_generic(code: str) -> str:
    return html.escape(code)


def _highlight_block(lang: str, code: str) -> str:
    lang = lang.lower().strip()
    if lang in ("python", "py"):
        highlighted = _highlight_python(code)
    elif lang in ("javascript", "js", "typescript", "ts", "tsx", "jsx"):
        highlighted = _highlight_js(code)
    else:
        highlighted = _highlight_generic(code)

    bg = "#1a1f2e"
    border = "#2a3040"
    label = f'<span style="color:#546e7a;font-size:0.8em;">{html.escape(lang)}</span>' if lang else ""
    return (
        f'<div style="background:{bg};border:1px solid {border};border-radius:8px;'
        f'padding:12px;margin:8px 0;font-family:Cascadia Code,Consolas,monospace;'
        f'font-size:0.9em;overflow-x:auto;white-space:pre;">'
        f'{label}'
        f'<div style="color:{COLORS["default"]}">{highlighted}</div>'
        f'</div>'
    )


def _inline_markdown(text: str) -> str:
    """Convert inline markdown (bold, italic, code) to HTML."""
    # Inline code
    text = re.sub(r'`([^`]+)`', lambda m: f'<code style="background:#1a1f2e;padding:2px 5px;border-radius:4px;font-family:monospace;color:#c3e88d;">{html.escape(m.group(1))}</code>', text)
    # Bold
    text = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'__(.+?)__', r'<strong>\1</strong>', text)
    # Italic
    text = re.sub(r'\*(.+?)\*', r'<em>\1</em>', text)
    text = re.sub(r'_(.+?)_', r'<em>\1</em>', text)
    return text


def markdown_to_html(text: str, bg_color: str = "transparent", fg_color: str = "#e9edf5") -> str:
    """
    Convert markdown text to HTML with syntax-highlighted code blocks.
    Handles: code fences, headers, bold, italic, inline code, lists, horizontal rules.
    """
    if not text:
        return ""

    # An unclosed trailing fence (cut-off generation) still renders as a
    # code box instead of literal backticks.
    stripped = text.rstrip()
    if stripped.count("```") % 2 == 1:
        text = stripped + "\n```"

    # Split on code fences
    parts = re.split(r'(```(?:\w+)?\n.*?```)', text, flags=re.DOTALL)
    html_parts = []

    for part in parts:
        if part.startswith("```"):
            # Code block
            m = re.match(r'```(\w*)\n(.*?)```', part, re.DOTALL)
            if m:
                lang = m.group(1)
                code = m.group(2).rstrip("\n")
                html_parts.append(_highlight_block(lang, code))
            else:
                html_parts.append(f'<pre>{html.escape(part)}</pre>')
        else:
            # Regular markdown
            lines = part.split("\n")
            converted = []
            in_list = False

            for line in lines:
                # Headers
                hm = re.match(r'^(#{1,6})\s+(.*)', line)
                if hm:
                    level = len(hm.group(1))
                    sizes = {1: "1.6em", 2: "1.4em", 3: "1.2em", 4: "1.1em", 5: "1em", 6: "0.9em"}
                    weight = "700" if level <= 3 else "600"
                    content = _inline_markdown(html.escape(hm.group(2)))
                    converted.append(
                        f'<div style="font-size:{sizes.get(level,"1em")};font-weight:{weight};'
                        f'margin:12px 0 6px 0;">{content}</div>'
                    )
                    continue

                # Horizontal rule
                if re.match(r'^[-*_]{3,}$', line.strip()):
                    converted.append('<hr style="border:none;border-top:1px solid #2a3040;margin:12px 0;">')
                    continue

                # Task list item (- [ ] / - [x]): before plain bullets.
                tm = re.match(r'^(\s*)[-*+]\s+\[([ xX])\]\s+(.*)', line)
                if tm:
                    checked = tm.group(2).lower() == "x"
                    box = "☑" if checked else "☐"
                    color = "#2ecc8a" if checked else "#7b8698"
                    content = _inline_markdown(html.escape(tm.group(3)))
                    converted.append(
                        f'<div style="margin:3px 0 3px 20px;color:{color};">{box} {content}</div>')
                    continue

                # Unordered list item
                lm = re.match(r'^(\s*)[-*+]\s+(.*)', line)
                if lm:
                    content = _inline_markdown(html.escape(lm.group(2)))
                    converted.append(f'<div style="margin:3px 0 3px 20px;">• {content}</div>')
                    continue

                # Ordered list item (keep the number visible)
                om = re.match(r'^(\s*)(\d+)\.\s+(.*)', line)
                if om:
                    content = _inline_markdown(html.escape(om.group(3)))
                    converted.append(
                        f'<div style="margin:3px 0 3px 20px;">'
                        f'<span style="color:#82aaff;">{om.group(2)}.</span> {content}</div>')
                    continue

                # Blockquote
                if line.lstrip().startswith(">"):
                    content = _inline_markdown(html.escape(line.lstrip()[1:].strip()))
                    converted.append(
                        f'<div style="margin:4px 0;padding:6px 12px;'
                        f'border-left:3px solid #4d8fff;color:#aeb9cc;">{content}</div>')
                    continue

                # Tables: | a | b | rows (with optional :--- separator)
                if "|" in line and line.strip().startswith("|"):
                    cells = [c.strip() for c in line.strip().strip("|").split("|")]
                    if cells and all(re.match(r'^:?-{1,}:?$', c) for c in cells):
                        continue  # separator row: skip, header already emitted
                    tds = "".join(
                        f'<td style="border:1px solid #2a3040;padding:5px 10px;">'
                        f'{_inline_markdown(html.escape(c))}</td>' for c in cells)
                    converted.append(
                        f'<table style="border-collapse:collapse;margin:8px 0;">'
                        f'<tr>{tds}</tr></table>')
                    continue

                # Empty line
                if not line.strip():
                    converted.append('<div style="margin:6px 0;"></div>')
                    continue

                # Terminal command lines ($ ...) get a command look
                if line.lstrip().startswith("$ "):
                    content = html.escape(line.lstrip()[2:])
                    converted.append(
                        f'<div style="margin:4px 0;padding:7px 12px;background:#090d14;'
                        f'border:1px solid #222736;border-radius:7px;'
                        f'font-family:Cascadia Code,Consolas,monospace;'
                        f'font-size:0.9em;color:#d9e7f5;">'
                        f'<span style="color:#2ecc8a;">$</span> {content}</div>')
                    continue

                # Empty line
                if not line.strip():
                    converted.append('<div style="margin:6px 0;"></div>')
                    continue

                # Regular paragraph line
                content = _inline_markdown(html.escape(line))
                converted.append(f'<div style="margin:2px 0;">{content}</div>')

            html_parts.append("\n".join(converted))

    return (
        f'<div style="font-family:Segoe UI,system-ui,sans-serif;'
        f'color:{fg_color};background:{bg_color};line-height:1.7;">'
        + "".join(html_parts)
        + '</div>'
    )
