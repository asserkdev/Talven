"""
Integration tests for ForgeAI search and indexing.
"""
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------------------------------------------------------
# Text search
# ---------------------------------------------------------------

def test_text_search_finds_match(tmp_path):
    from src.search.text_search import text_search

    (tmp_path / "main.py").write_text(
        "def hello():\n    print('ForgeAI')",
        encoding="utf-8",
    )

    results = text_search(str(tmp_path), "ForgeAI")

    assert any("main.py" in r["path"] for r in results)


def test_text_search_no_match(tmp_path):
    from src.search.text_search import text_search

    (tmp_path / "main.py").write_text(
        "def hello():\n    pass",
        encoding="utf-8",
    )

    results = text_search(str(tmp_path), "ZZZZZNOMATCH")
    assert results == []


def test_text_search_empty_query(tmp_path):
    from src.search.text_search import text_search

    results = text_search(str(tmp_path), "")
    assert results == []


# ---------------------------------------------------------------
# Semantic search
# ---------------------------------------------------------------

def test_semantic_search_finds_relevant():
    from src.search.semantic_search import SemanticSearch

    search = SemanticSearch()
    search.add("auth.py", "class UserAuthentication:\n    def login(self, user):")
    search.add("db.py", "class Database:\n    def connect(self):")
    search.add("utils.py", "def format_string(s):\n    return s.strip()")

    results = search.search("authentication login")

    assert len(results) > 0
    assert results[0]["path"] == "auth.py"


def test_semantic_search_empty_query():
    from src.search.semantic_search import SemanticSearch

    search = SemanticSearch()
    search.add("file.py", "some content")

    results = search.search("")
    assert results == []


def test_semantic_search_no_documents():
    from src.search.semantic_search import SemanticSearch

    search = SemanticSearch()
    results = search.search("anything")
    assert results == []


def test_semantic_search_limit():
    from src.search.semantic_search import SemanticSearch

    search = SemanticSearch()
    for i in range(20):
        search.add(f"file{i}.py", f"content with keyword test_{i}")

    results = search.search("content keyword", limit=5)
    assert len(results) <= 5


# ---------------------------------------------------------------
# Context selector
# ---------------------------------------------------------------

def test_context_selector_deduplicates():
    from src.search.context_selector import ContextSelector

    selector = ContextSelector(max_files=5)

    semantic = [
        {"path": "a.py", "content": "x", "score": 5},
        {"path": "b.py", "content": "y", "score": 3},
    ]
    text = [
        {"path": "a.py", "content": "x"},  # duplicate
        {"path": "c.py", "content": "z"},
    ]

    selected = selector.select(semantic, text)
    paths = [item["path"] for item in selected]

    assert paths.count("a.py") == 1  # no duplicate
    assert "b.py" in paths
    assert "c.py" in paths


def test_context_selector_respects_max():
    from src.search.context_selector import ContextSelector

    selector = ContextSelector(max_files=2)

    semantic = [{"path": f"f{i}.py", "content": f"x{i}"} for i in range(10)]

    selected = selector.select(semantic, [])
    assert len(selected) <= 2


# ---------------------------------------------------------------
# File indexer
# ---------------------------------------------------------------

def test_file_indexer_indexes_project(tmp_path):
    from src.database.db import Database
    from src.indexing.indexer import FileIndexer

    (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Test project", encoding="utf-8")

    db = Database(str(tmp_path / "test.db"))
    project_id = db.register_project("test", str(tmp_path))

    indexer = FileIndexer(db)
    count = indexer.index_project(project_id, str(tmp_path))

    assert count >= 2

    db.close()


def test_file_indexer_ignores_pycache(tmp_path):
    from src.database.db import Database
    from src.indexing.indexer import FileIndexer

    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\x00" * 100)
    (tmp_path / "main.py").write_text("print('hello')", encoding="utf-8")

    db = Database(str(tmp_path / "test.db"))
    project_id = db.register_project("test2", str(tmp_path))

    indexer = FileIndexer(db)
    count = indexer.index_project(project_id, str(tmp_path))

    # Only the .py file should be counted, not the .pyc.
    assert count == 1

    db.close()
