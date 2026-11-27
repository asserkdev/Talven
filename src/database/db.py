import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Optional

from .schema import SCHEMA


class Database:
    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self.conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
        )

        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")

        self._init_schema()

    def _init_schema(self):
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    def register_project(self, name: str, path: str) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO projects(name, path)
            VALUES (?, ?)
            """,
            (name, str(Path(path).resolve())),
        )

        self.conn.commit()
        return int(cursor.lastrowid)

    def get_project(self, project_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            """
            SELECT id, name, path
            FROM projects
            WHERE id = ?
            """,
            (project_id,),
        ).fetchone()

        return dict(row) if row else None

    def get_project_by_path(self, path: str):
        row = self.conn.execute(
            """
            SELECT id, name, path
            FROM projects
            WHERE path = ?
            """,
            (str(Path(path).resolve()),),
        ).fetchone()

        return dict(row) if row else None

    def upsert_file(
        self,
        project_id: int,
        path: str,
        content: str,
        language: str,
        content_hash: str,
        last_modified: str,
    ):
        self.conn.execute(
            """
            INSERT INTO files(
                project_id,
                path,
                content,
                language,
                content_hash,
                last_modified
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, path)
            DO UPDATE SET
                content = excluded.content,
                language = excluded.language,
                content_hash = excluded.content_hash,
                last_modified = excluded.last_modified
            """,
            (
                project_id,
                path,
                content,
                language,
                content_hash,
                last_modified,
            ),
        )

        self.conn.commit()

    def create_task(
        self,
        project_id: int,
        title: str,
        description: str = "",
        status: str = "pending",
        command: str = "",
        inputs: Optional[Dict[str, Any]] = None,
    ) -> int:
        cursor = self.conn.execute(
            """
            INSERT INTO tasks(
                project_id,
                title,
                description,
                status,
                command,
                inputs
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                project_id,
                title,
                description,
                status,
                command,
                json.dumps(inputs or {}),
            ),
        )

        self.conn.commit()
        return int(cursor.lastrowid)
