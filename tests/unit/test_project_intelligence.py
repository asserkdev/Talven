def test_project_brain_maps_local_project(tmp_path):
    from src.core.project_brain import ProjectBrain
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "app.py").write_text("# TODO: improve\n", encoding="utf-8")
    result = ProjectBrain().inspect(str(tmp_path))
    assert result["success"] is True
    assert "src" in result["top_level_folders"]
    assert "src/app.py" in result["attention_files"]
    assert "src/app.py" in result["file_manifest"]

def test_project_health_returns_evidence_shape(tmp_path):
    from src.core.project_health import ProjectHealth
    result = ProjectHealth().assess(str(tmp_path))
    assert result["success"] is True
    assert 0 <= result["score"] <= 100
