"""E12 — Project intelligence tests (30 scenarios).

Project analysis, profiling, health reporting, context awareness,
attachments, and code intelligence accuracy.
"""
import pytest


# ── Profiler matrix (10) ───────────────────────────────────────────────

def _project(tmp_path, files):
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def test_python_project_detected(tmp_path):
    from src.core.project_profile import ProjectProfiler
    root = _project(tmp_path, {"requirements.txt": "pytest\n",
                               "src/app.py": "def main(): pass\n",
                               "tests/test_app.py": "def test_x(): pass\n"})
    profile = ProjectProfiler().profile(root)
    assert "Python" in profile.languages


def test_node_project_detected(tmp_path):
    from src.core.project_profile import ProjectProfiler
    root = _project(tmp_path, {"package.json": '{"scripts": {"test": "jest"}}',
                               "index.js": "console.log(1);\n"})
    profile = ProjectProfiler().profile(root)
    assert "JavaScript" in profile.languages or "Node" in str(profile.framework)


def test_empty_project_safe(tmp_path):
    from src.core.project_profile import ProjectProfiler
    profile = ProjectProfiler().profile(tmp_path)
    assert profile is not None


def test_missing_project_safe(tmp_path):
    from src.core.project_profile import ProjectProfiler
    profile = ProjectProfiler().profile(tmp_path / "ghost")
    assert profile is not None


def test_huge_tree_profile_bounded(tmp_path):
    from src.core.project_profile import ProjectProfiler
    import time
    node = tmp_path / "node_modules" / "pkg"
    node.mkdir(parents=True)
    for i in range(30):
        (node / f"g{i}.js").write_text("var x = 1;\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("print(1)\n", encoding="utf-8")
    start = time.monotonic()
    profile = ProjectProfiler().profile(tmp_path)
    assert time.monotonic() - start < 20
    assert profile is not None


@pytest.mark.parametrize("files,check", [
    ({"Cargo.toml": "[package]\n", "src/main.rs": "fn main() {}\n"}, "Rust"),
    ({"go.mod": "module x\n", "main.go": "package main\n"}, "Go"),
    ({"app.sln": "x\n"}, ".NET"),
    ({"requirements.txt": "pytest\n"}, "Python"),
])
def test_stack_matrix(tmp_path, files, check):
    from src.core.project_profile import ProjectProfiler
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    profile = ProjectProfiler().profile(tmp_path)
    blob = f"{profile.languages} {profile.framework} {profile.package_manager}"
    assert check in blob, blob


# ── Brain / brief (6) ──────────────────────────────────────────────────

def test_brain_inspect_and_save(tmp_path):
    from src.core.project_brain import ProjectBrain
    root = _project(tmp_path, {"src/a.py": "# TODO: fix\nprint(1)\n"})
    data = ProjectBrain().inspect(str(root))
    assert isinstance(data, dict)
    saved = ProjectBrain().save(str(root))
    assert saved.exists()


def test_brain_lists_attention_files(tmp_path):
    from src.core.project_brain import ProjectBrain
    root = _project(tmp_path, {"src/a.py": "# TODO: fix\nprint(1)\n",
                               "src/b.py": "print(2)\n"})
    data = ProjectBrain().inspect(str(root))
    blob = str(data)
    assert "a.py" in blob


def test_brief_roundtrip(tmp_path):
    from src.core.project_brief import ProjectBriefStore
    store = ProjectBriefStore(tmp_path / "briefs.json")
    store.save(str(tmp_path), goal="Ship it", conventions="ruff", constraints="none")
    brief = store.get(str(tmp_path))
    assert brief["goal"] == "Ship it"
    assert ProjectBriefStore.format_for_agent({}) == ""
    assert ProjectBriefStore.format_for_agent(None) == ""
    assert "Ship it" in ProjectBriefStore.format_for_agent(brief)


def test_brief_overwrite_and_missing_project(tmp_path):
    from src.core.project_brief import ProjectBriefStore
    store = ProjectBriefStore(tmp_path / "briefs.json")
    store.save(str(tmp_path), goal="v1", conventions="", constraints="")
    store.save(str(tmp_path), goal="v2", conventions="", constraints="")
    assert store.get(str(tmp_path))["goal"] == "v2"
    assert store.get(str(tmp_path / "ghost")) == {}


# ── Code analysis accuracy (8) ─────────────────────────────────────────

def test_find_definition_and_usages(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool
    (tmp_path / "a.py").write_text("def target():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("from a import target\nprint(target())\n", encoding="utf-8")
    tool = CodeAnalysisTool(str(tmp_path))
    found = tool.find_definition({"symbol": "target"})
    assert found["success"] is True and found["count"] >= 1
    used = tool.find_usages({"symbol": "target"})
    assert used["success"] is True and used["count"] >= 2
    ghost = tool.find_definition({"symbol": "ghost_xyz"})
    assert ghost["success"] is True and ghost["count"] == 0
    assert tool.find_definition({})["success"] is False


def test_structure_counts_direct_methods_only(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool
    (tmp_path / "c.py").write_text(
        "class A:\n    def m1(self):\n        pass\n"
        "    class Inner:\n        def not_mine(self):\n            pass\n"
        "async def top():\n    pass\n", encoding="utf-8")
    out = CodeAnalysisTool(str(tmp_path)).get_file_structure({"path": "c.py"})
    assert out["success"] is True
    cls = next(c for c in out["classes"] if c["name"] == "A")
    assert cls["methods"] == ["m1"]
    assert "top" in [f["name"] for f in out["functions"]]


def test_structure_parse_error_safe(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool
    (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    assert CodeAnalysisTool(str(tmp_path)).get_file_structure({"path": "bad.py"})["success"] is False


# ── Attachments (6) ────────────────────────────────────────────────────

def test_attachment_describes_files(tmp_path):
    from src.core.attachments import AttachmentContext
    (tmp_path / "doc.py").write_text("print('hello')\n", encoding="utf-8")
    text = AttachmentContext().describe([str(tmp_path / "doc.py")])
    assert "doc.py" in text


def test_attachment_missing_and_empty():
    from src.core.attachments import AttachmentContext
    assert isinstance(AttachmentContext().describe(["/nope/missing.txt"]), str)
    assert isinstance(AttachmentContext().describe([]), str)


def test_attachment_size_units(tmp_path):
    from src.core.attachments import AttachmentContext
    from pathlib import Path
    small = tmp_path / "s.bin"
    small.write_bytes(b"x" * 500)
    assert AttachmentContext._size(Path(small)) == "500 B"
    big = tmp_path / "b.bin"
    big.write_bytes(b"x" * 2048)
    assert AttachmentContext._size(Path(big)) == "2.0 KB"


def test_attachment_folder_manifest(tmp_path):
    from src.core.attachments import AttachmentContext
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("# hi\n", encoding="utf-8")
    text = AttachmentContext().describe([str(tmp_path)])
    assert "a.py" in text and "b.md" in text


def test_code_imports_listed(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool
    (tmp_path / "m.py").write_text("import os\nfrom sys import path\n", encoding="utf-8")
    out = CodeAnalysisTool(str(tmp_path)).get_file_structure({"path": "m.py"})
    assert any("os" in imp for imp in out["imports"])


def test_find_usages_respects_cap(tmp_path):
    from src.core.code_analysis import CodeAnalysisTool
    big = "\n".join(f"print(target_{i})" for i in range(50))
    (tmp_path / "u.py").write_text("target = 1\n" + big + "\n", encoding="utf-8")
    out = CodeAnalysisTool(str(tmp_path)).find_usages({"symbol": "target", "max_results": 5})
    assert len(out["usages"]) <= 5
