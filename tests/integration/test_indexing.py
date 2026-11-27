from pathlib import Path

from src.database.db import Database
from src.indexing.indexer import FileIndexer


def test_index_project(tmp_path: Path):
    source = tmp_path / "example.py"
    source.write_text(
        "print('hello')",
        encoding="utf-8",
    )

    db = Database(
        str(tmp_path / "db.sqlite")
    )

    project_id = db.register_project(
        "test",
        str(tmp_path),
    )

    indexer = FileIndexer(db)

    count = indexer.index_project(
        project_id,
        str(tmp_path),
    )

    assert count >= 1

    db.close()
