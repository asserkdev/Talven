"""Evidence-based local project health report."""
from __future__ import annotations
from pathlib import Path
from src.core.project_profile import ProjectProfiler
from src.tools.terminal import TerminalTool

class ProjectHealth:
    def assess(self, project_path: str) -> dict:
        root = Path(project_path).resolve(); profile = ProjectProfiler().profile(root).to_dict()
        checks, score = [], 100
        for label, command in (("Tests", profile.get("test_command")), ("Lint", profile.get("lint_command")), ("Build", profile.get("build_command"))):
            if not command:
                checks.append({"name": label, "status": "not configured", "detail": "No conventional command detected."}); score -= 5; continue
            result = TerminalTool().execute(None, {"command": command, "timeout": 180}, str(root))
            ok = bool(result.get("success")); checks.append({"name": label, "status": "passed" if ok else "failed", "detail": (result.get("output") or result.get("error") or "")[-800:]})
            if not ok: score -= 25
        todos = 0
        try:
            ignored = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "runtime", "models"}
            scanned = 0
            for base, dirs, names in __import__("os").walk(root):
                dirs[:] = [name for name in dirs if name not in ignored]
                for name in names:
                    scanned += 1
                    if scanned > 20_000: break
                    file = Path(base) / name
                    try:
                        if file.stat().st_size >= 1_000_000: continue
                        text = file.read_text(encoding="utf-8", errors="ignore")
                        todos += text.count("TODO") + text.count("FIXME")
                    except OSError: continue
                if scanned > 20_000: break
        except OSError: pass
        if todos: score -= min(15, todos)
        return {"success": True, "score": max(0, score), "checks": checks, "todos": todos, "profile": profile}
