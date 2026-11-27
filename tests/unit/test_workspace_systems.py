"""Tests for the workspace architecture: capabilities, profile, recovery, review."""
import base64
from pathlib import Path


def test_capability_registry_has_explicit_safety_policy():
    from src.core.capabilities import default_registry

    registry = default_registry()
    assert registry.decision("read_file") == "automatic"
    assert registry.decision("git_push") == "confirm"
    assert registry.decision("unknown_action") == "blocked"


def test_project_profiler_detects_python_project(tmp_path):
    from src.core.project_profile import ProjectProfiler

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")

    profile = ProjectProfiler().profile(tmp_path)

    assert profile.framework == "Python"
    assert profile.test_command == "python -m pytest"
    assert "Python" in profile.languages


def test_project_profiler_detects_node_scripts(tmp_path):
    from src.core.project_profile import ProjectProfiler

    (tmp_path / "package.json").write_text('{"dependencies":{"next":"latest"},"scripts":{"test":"vitest","lint":"eslint .","build":"next build"}}', encoding="utf-8")
    (tmp_path / "app").mkdir()

    profile = ProjectProfiler().profile(tmp_path)

    assert profile.framework == "Next.js"
    assert profile.test_command == "npm test"
    assert profile.build_command == "npm run build"


def test_change_set_reports_diff_and_rolls_back(tmp_path):
    from src.core.change_review import ChangeSet

    file = tmp_path / "src" / "main.py"
    file.parent.mkdir()
    file.write_text("VALUE = 1\n", encoding="utf-8")
    changes = ChangeSet(tmp_path)
    changes.capture_before()
    file.write_text("VALUE = 2\n", encoding="utf-8")

    review = changes.changes()

    assert review[0]["path"] == "src/main.py"
    assert "-VALUE = 1" in review[0]["diff"]
    assert changes.rollback() == ["src/main.py"]
    assert file.read_text(encoding="utf-8") == "VALUE = 1\n"


def test_change_set_rollback_removes_files_added_after_snapshot(tmp_path):
    from src.core.change_review import ChangeSet

    changes = ChangeSet(tmp_path)
    changes.capture_before()
    added = tmp_path / "assets" / "generated" / "new.png"
    added.parent.mkdir(parents=True)
    added.write_bytes(b"image")

    assert changes.rollback() == ["assets/generated/new.png"]
    assert not added.exists()


def test_task_checkpoint_can_resume(tmp_path):
    from src.core.task_checkpoint import TaskCheckpointStore

    store = TaskCheckpointStore(tmp_path / "checkpoints.json")
    checkpoint = store.start("Fix tests", str(tmp_path), "chat-1")
    updated = store.update(checkpoint["id"], status="blocked", next_step="Ask for a token")

    assert updated and updated["status"] == "blocked"
    assert store.recent(str(tmp_path))[0]["next_step"] == "Ask for a token"


def test_checkpoint_store_purges_deleted_chat_records(tmp_path):
    from src.core.task_checkpoint import TaskCheckpointStore

    store = TaskCheckpointStore(tmp_path / "checkpoints.json")
    store.start("gone", str(tmp_path), "chat-a")
    kept = store.start("keep", str(tmp_path), "chat-b")

    assert store.purge_conversations(["chat-a"]) == 1
    assert [item["id"] for item in store.recent()] == [kept["id"]]


def test_checkpoint_store_purges_orphaned_chat_records(tmp_path):
    from src.core.task_checkpoint import TaskCheckpointStore

    store = TaskCheckpointStore(tmp_path / "checkpoints.json")
    store.start("gone", str(tmp_path), "missing-chat")
    kept = store.start("keep", str(tmp_path), "chat-b")

    assert store.purge_orphaned_conversations(["chat-b"]) == 1
    assert [item["id"] for item in store.recent()] == [kept["id"]]


def test_runtime_metrics_returns_a_safe_snapshot():
    from src.core.runtime_metrics import process_metrics

    metric = process_metrics()
    assert metric["pid"] > 0
    assert metric["rss_mib"] >= 0


def test_project_brief_is_saved_and_formatted_for_agent(tmp_path):
    from src.core.project_brief import ProjectBriefStore

    store = ProjectBriefStore(tmp_path / "briefs.json")
    saved = store.save(tmp_path, "Build a calm local coding assistant", "Use Python and add tests", "Do not send project files without consent")

    assert store.get(tmp_path)["goal"] == saved["goal"]
    context = store.format_for_agent(saved)
    assert "PRODUCT GOAL" in context
    assert "Do not send" in context


def test_prompt_library_keeps_defaults_and_custom_playbooks(tmp_path):
    from src.core.prompt_library import PromptLibrary

    library = PromptLibrary(tmp_path / "playbooks.json")
    custom = library.add("My migration", "Plan and test this migration: ")

    names = [item["name"] for item in library.list()]
    assert "Investigate a bug" in names
    assert custom["name"] in names


def test_task_manager_mission_board_state_round_trip(tmp_path):
    from src.core.task_manager import TaskManager

    manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    task = manager.create_task("Ship the update", "Run checks first", priority=4)
    manager.update_task(task.id, status="active")

    assert manager.get_active_tasks()[0].title == "Ship the update"


def test_task_manager_purges_only_deleted_chat_data(tmp_path):
    from src.core.task_manager import TaskManager

    manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    owned = manager.create_task("Chat task", "", conversation_id="chat-a")
    standalone = manager.create_task("Keep me", "")
    goal = manager.create_goal("Chat goal", "", conversation_id="chat-a")
    manager.link_task_to_goal(goal.id, owned.id)

    summary = manager.purge_conversation_data(["chat-a"])

    assert summary == {"tasks": 1, "goals": 1}
    assert [task.id for task in manager.get_all_tasks()] == [standalone.id]
    assert manager.get_all_goals() == []


def test_task_manager_removes_legacy_goal_when_all_linked_tasks_are_orphaned(tmp_path):
    from src.core.task_manager import TaskManager

    manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    task = manager.create_task("Old chat task", "", conversation_id="missing-chat")
    goal = manager.create_goal("Old mission", "")
    manager.link_task_to_goal(goal.id, task.id)

    summary = manager.purge_orphaned_conversation_data([])

    assert summary == {"tasks": 1, "goals": 1}
    assert manager.get_all_goals() == []


def test_task_manager_deletes_an_explicit_goal_and_its_linked_tasks(tmp_path):
    from src.core.task_manager import TaskManager

    manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    task = manager.create_task("Generated task", "")
    keep = manager.create_task("Keep task", "")
    goal = manager.create_goal("Generated goal", "")
    manager.link_task_to_goal(goal.id, task.id)

    assert manager.delete_goal_and_linked_tasks(goal.id) == {"tasks": 1, "goals": 1}
    assert [item.id for item in manager.get_all_tasks()] == [keep.id]


def test_task_prompt_context_is_scoped_to_its_conversation(tmp_path):
    from src.core.task_manager import TaskManager

    manager = TaskManager(tmp_path / "tasks.json", tmp_path / "goals.json")
    manager.create_task("Chat A only", "", conversation_id="chat-a")
    manager.create_task("Chat B only", "", conversation_id="chat-b")

    text = manager.format_tasks_for_agent("chat-a")

    assert "Chat A only" in text
    assert "Chat B only" not in text


def test_erase_forgeai_state_preserves_project_directory(tmp_path):
    from src.core.user_data import erase_forgeai_state

    projects = tmp_path / "projects"
    projects.mkdir()
    project_file = projects / "keep.txt"
    project_file.write_text("project material", encoding="utf-8")
    (tmp_path / "conversations.json").write_text("[]", encoding="utf-8")
    nested = tmp_path / "cache"
    nested.mkdir()
    (nested / "entry.txt").write_text("temporary", encoding="utf-8")

    result = erase_forgeai_state(tmp_path)

    assert result["errors"] == []
    assert "projects" in result["skipped"]
    assert project_file.exists()
    assert not (tmp_path / "conversations.json").exists()
    assert not nested.exists()


def test_image_generation_explains_missing_backend(tmp_path):
    from src.tools.image_generation import ImageGenerationTool

    result = ImageGenerationTool().execute(None, {"prompt": "an app icon"}, str(tmp_path))

    assert result["success"] is False
    assert "backend" in result["error"].lower()


def test_local_image_generation_saves_project_asset(tmp_path, monkeypatch):
    from src.tools.image_generation import ImageGenerationTool

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"images": [base64.b64encode(b"png-data").decode("ascii")]}

    called = {}

    def fake_post(url, **kwargs):
        called["url"] = url
        called["payload"] = kwargs["json"]
        return Response()

    monkeypatch.setattr("src.tools.image_generation.requests.post", fake_post)
    result = ImageGenerationTool().execute(None, {
        "prompt": "a blue application icon",
        "provider": "Local diffusion / FLUX",
        "endpoint": "http://127.0.0.1:7860",
        "preset": "icon",
    }, str(tmp_path))

    assert result["success"] is True
    assert called["url"] == "http://127.0.0.1:7860/sdapi/v1/txt2img"
    assert called["payload"]["width"] == 1024
    assert Path(result["path"]).read_bytes() == b"png-data"
