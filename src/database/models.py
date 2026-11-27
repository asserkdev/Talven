from dataclasses import dataclass
from typing import Optional


@dataclass
class Project:
    id: int
    name: str
    path: str


@dataclass
class FileRecord:
    id: int
    project_id: int
    path: str
    language: str
    content_hash: str
    last_modified: Optional[str] = None


@dataclass
class Task:
    id: int
    project_id: int
    title: str
    status: str
