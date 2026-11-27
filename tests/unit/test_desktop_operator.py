"""Safety tests for the optional desktop application operator."""


def test_desktop_operator_is_off_until_user_enables_it(tmp_path):
    from src.tools.desktop_operator import DesktopOperatorTool

    result = DesktopOperatorTool(enabled=False).execute(None, {"action": "list_windows"}, str(tmp_path))

    assert result["success"] is False
    assert "off" in result["error"].lower()


def test_desktop_operator_rejects_unknown_action():
    from src.tools.desktop_operator import DesktopOperatorTool

    assert DesktopOperatorTool(enabled=True).validate({"action": "format_disk"}) is False


def test_desktop_operator_knows_about_start_menu_discovery():
    from src.tools.desktop_operator import DesktopOperatorTool

    assert DesktopOperatorTool(enabled=True).validate({"action": "list_apps", "query": "Blender"}) is True


def test_desktop_operator_accepts_visible_user_interactions():
    from src.tools.desktop_operator import DesktopOperatorTool

    tool = DesktopOperatorTool(enabled=True)
    for action in ("double_click", "drag", "scroll", "hotkey"):
        assert tool.validate({"action": action}) is True


def test_desktop_operator_blocks_terminal_and_security_targets():
    from src.tools.desktop_operator import DesktopOperatorTool

    tool = DesktopOperatorTool(enabled=True)
    assert tool._blocked("Administrator: Windows PowerShell") is True
    assert tool._blocked("Windows Security") is True
    assert tool._blocked("Blender") is False


def test_registry_exposes_desktop_operator(tmp_path):
    from src.tools.registry import ToolRegistry

    registry = ToolRegistry(str(tmp_path), desktop_operator_enabled=False)
    assert registry.has_tool("desktop_operator") is True
