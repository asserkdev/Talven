from pathlib import Path

from src.tools.file_ops import (
    FileCreateTool,
    FileReadTool,
)


def test_file_create_and_read(tmp_path: Path):
    create = FileCreateTool()

    result = create.execute(
        None,
        {
            "path": "hello.txt",
            "content": "hello ForgeAI",
        },
        project_path=str(tmp_path),
    )

    assert result["success"] is True

    read = FileReadTool()

    result = read.execute(
        None,
        {
            "path": "hello.txt",
        },
        project_path=str(tmp_path),
    )

    assert result["success"] is True
    assert result["content"] == "hello ForgeAI"


def test_path_escape_is_blocked(tmp_path: Path):
    create = FileCreateTool()

    result = create.execute(
        None,
        {
            "path": "..\\outside.txt",
            "content": "blocked",
        },
        project_path=str(tmp_path),
    )

    assert result["success"] is False
