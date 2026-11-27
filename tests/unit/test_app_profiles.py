def test_creative_app_profiles_are_available():
    from src.core.app_profiles import APP_PROFILES
    assert "Blender" in APP_PROFILES
    assert "VS Code" in APP_PROFILES
