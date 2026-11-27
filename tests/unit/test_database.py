from src.database.db import Database


def test_database_project(tmp_path):
    db = Database(
        str(tmp_path / "test.db")
    )

    project_id = db.register_project(
        "test",
        str(tmp_path),
    )

    project = db.get_project(project_id)

    assert project is not None
    assert project["name"] == "test"

    db.close()
