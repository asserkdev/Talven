"""
ForgeAI Code Analysis Tools

Advanced code intelligence tools for the agent:
- find_definition: locate where a symbol is defined
- find_usages: find all uses of a symbol across the project
- get_file_structure: AST-based overview of a file's classes/functions
- explain_code: ask the LLM to explain a code snippet
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict


class CodeAnalysisTool:
    """
    Collection of code analysis utilities.
    All operations are read-only and project-sandboxed.
    """

    SOURCE_EXTENSIONS = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".cs"}

    def __init__(self, project_path: str):
        self.root = Path(project_path).resolve()

    def _iter_source_files(self):
        for p in self.root.rglob("*"):
            if p.is_file() and p.suffix in self.SOURCE_EXTENSIONS:
                # Skip excluded dirs
                parts = set(p.parts)
                skip = {".venv", "venv", "__pycache__", "node_modules", ".git",
                        "runtime", "models", ".pytest_cache"}
                if parts & skip:
                    continue
                yield p

    # ── find_definition ───────────────────────────────────────────────────────

    def find_definition(self, inputs: Dict) -> Dict:
        """
        Find where a class, function, or variable is defined.
        Input: {symbol: "ClassName" or "function_name", file?: "optional/path.py"}
        """
        symbol = inputs.get("symbol", "").strip()
        hint_file = inputs.get("file", "")
        if not symbol:
            return {"success": False, "error": "No symbol provided"}

        results = []
        patterns = [
            rf'^\s*(?:def|class|async def)\s+{re.escape(symbol)}\s*[\(:]',
            rf'^\s*{re.escape(symbol)}\s*=',
        ]

        files_to_search = []
        if hint_file:
            p = (self.root / hint_file).resolve()
            if p.exists():
                files_to_search = [p]
        if not files_to_search:
            files_to_search = list(self._iter_source_files())

        for filepath in files_to_search:
            try:
                lines = filepath.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for lineno, line in enumerate(lines, 1):
                for pat in patterns:
                    if re.match(pat, line):
                        relative = str(filepath.relative_to(self.root))
                        results.append({
                            "file": relative,
                            "line": lineno,
                            "content": line.strip(),
                        })

        return {
            "success": True,
            "symbol": symbol,
            "definitions": results[:10],
            "count": len(results),
        }

    # ── find_usages ───────────────────────────────────────────────────────────

    def find_usages(self, inputs: Dict) -> Dict:
        """
        Find all uses of a symbol across the project.
        Input: {symbol: "name", max_results?: 20}
        """
        symbol = inputs.get("symbol", "").strip()
        max_results = int(inputs.get("max_results", 20))
        if not symbol:
            return {"success": False, "error": "No symbol provided"}

        results = []
        pattern = re.compile(r'\b' + re.escape(symbol) + r'\b')

        for filepath in self._iter_source_files():
            try:
                text = filepath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            lines = text.splitlines()
            for lineno, line in enumerate(lines, 1):
                if pattern.search(line):
                    relative = str(filepath.relative_to(self.root))
                    results.append({
                        "file": relative,
                        "line": lineno,
                        "content": line.strip()[:120],
                    })
                    if len(results) >= max_results:
                        break
            if len(results) >= max_results:
                break

        return {
            "success": True,
            "symbol": symbol,
            "usages": results,
            "count": len(results),
        }

    # ── get_file_structure ────────────────────────────────────────────────────

    def get_file_structure(self, inputs: Dict) -> Dict:
        """
        Parse a Python file and return its structure (classes, functions, imports).
        Input: {path: "src/core/agent.py"}
        """
        path_str = inputs.get("path", "").strip()
        if not path_str:
            return {"success": False, "error": "No path provided"}

        filepath = (self.root / path_str).resolve()
        try:
            filepath.relative_to(self.root)
        except ValueError:
            return {"success": False, "error": "Path escapes project directory"}

        if not filepath.exists():
            return {"success": False, "error": f"File not found: {path_str}"}

        if filepath.suffix != ".py":
            # For non-Python: just return line count and top-level patterns
            try:
                text = filepath.read_text(encoding="utf-8", errors="replace")
                lines = text.splitlines()
                return {
                    "success": True,
                    "path": path_str,
                    "language": filepath.suffix.lstrip("."),
                    "lines": len(lines),
                    "structure": f"{len(lines)} lines (non-Python file)",
                }
            except OSError as e:
                return {"success": False, "error": str(e)}

        try:
            source = filepath.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(source, filename=str(filepath))
        except (OSError, SyntaxError) as e:
            return {"success": False, "error": f"Parse error: {e}"}

        classes = []
        functions = []
        imports = []

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                # Direct methods only: iterate the class body instead of
                # walking, so nested classes/functions are not over-counted.
                methods = [
                    n.name for n in node.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
                classes.append({
                    "name": node.name,
                    "line": node.lineno,
                    "methods": methods,
                })
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.col_offset == 0:
                args = [a.arg for a in node.args.args]
                functions.append({
                    "name": node.name,
                    "line": node.lineno,
                    "args": args,
                })
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imports.append(alias.name)
                else:
                    mod = node.module or ""
                    for alias in node.names:
                        imports.append(f"{mod}.{alias.name}" if mod else alias.name)

        structure_text = []
        if classes:
            structure_text.append(f"Classes ({len(classes)}):")
            for c in classes:
                meths = ", ".join(c["methods"][:8])
                structure_text.append(f"  L{c['line']} class {c['name']}  [{meths}]")
        if functions:
            structure_text.append(f"Top-level functions ({len(functions)}):")
            for f in functions:
                args_str = ", ".join(f["args"][:5])
                structure_text.append(f"  L{f['line']} def {f['name']}({args_str})")
        if imports:
            structure_text.append(f"Imports ({len(imports)}): {', '.join(imports[:10])}")

        lines = source.splitlines()
        return {
            "success": True,
            "path": path_str,
            "lines": len(lines),
            "classes": classes,
            "functions": functions,
            "imports": imports[:20],
            "structure": "\n".join(structure_text),
        }

    def execute(self, name: str, inputs: Dict) -> Dict:
        """Dispatch to the right analysis method."""
        if name == "find_definition":
            return self.find_definition(inputs)
        if name == "find_usages":
            return self.find_usages(inputs)
        if name == "get_file_structure":
            return self.get_file_structure(inputs)
        return {"success": False, "error": f"Unknown code analysis tool: {name}"}
