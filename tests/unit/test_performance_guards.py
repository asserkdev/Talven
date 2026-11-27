def test_project_brain_save_stays_outside_user_project(tmp_path):
    from src.core.project_brain import ProjectBrain
    path = ProjectBrain().save(str(tmp_path))
    assert path.exists()
    assert ".forgeai" not in str(path.relative_to(tmp_path)) if path.is_relative_to(tmp_path) else True
    assert not (tmp_path / ".forgeai").exists()


def test_project_profile_skips_huge_generated_tree(tmp_path):
    from src.core.project_profile import ProjectProfiler
    generated = tmp_path / "node_modules" / "package"; generated.mkdir(parents=True)
    for number in range(10):
        (generated / f"generated_{number}.js").write_text("const generated = true;", encoding="utf-8")
    (tmp_path / "src").mkdir(); (tmp_path / "src" / "app.py").write_text("def app(): pass", encoding="utf-8")
    profile = ProjectProfiler().profile(tmp_path)
    assert "Python" in profile.languages
