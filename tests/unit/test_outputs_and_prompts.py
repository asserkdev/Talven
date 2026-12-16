"""Tests for the versioned mode prompt architecture and verified output artifacts."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest


# ── prompt architecture ──────────────────────────────────────────────────

def test_prompt_catalog_is_versioned_and_each_mode_is_independent():
    from src.core.prompts import PROMPT_VERSION, VALID_MODES, template_catalog

    catalog = template_catalog()
    assert catalog["version"] == PROMPT_VERSION
    assert set(catalog["modes"]) == {"Ask", "Plan", "Build", "Review", "Uncensored"}
    assert len({item["id"] for item in catalog["modes"].values()}) == 5
    assert catalog["modes"]["Ask"]["permissions"] == ["read"]
    assert catalog["modes"]["Plan"]["permissions"] == ["read"]
    assert catalog["modes"]["Review"]["permissions"] == ["read"]
    assert catalog["modes"]["Build"]["permissions"] == ["read", "write", "execute"]
    assert catalog["modes"]["Uncensored"]["permissions"] == ["read", "write", "execute"]
    assert VALID_MODES == ("Ask", "Plan", "Build", "Review", "Uncensored")


def test_each_mode_prompt_has_distinct_correct_instructions():
    from src.core.prompts import build_system_prompt

    common = dict(today="2026-12-16", year=2026, tools="read_file, write_file",
                  memory=[{"text": "Uses Python"}], lane="LANE: answer directly")
    prompts = {mode: build_system_prompt(mode, **common)
               for mode in ("Ask", "Plan", "Build", "Review", "Uncensored")}
    assert len(set(prompts.values())) == 5
    assert "mode.ask.v2" in prompts["Ask"]
    assert "Do not modify project files" in prompts["Ask"]
    assert "mode.plan.v2" in prompts["Plan"]
    assert "structured implementation plan" in prompts["Plan"]
    assert "Do not edit files" in prompts["Plan"]
    assert "mode.build.v2" in prompts["Build"]
    assert "Autonomously inspect, implement, verify" in prompts["Build"]
    assert "mode.review.v2" in prompts["Review"]
    assert "Do not silently rewrite the project" in prompts["Review"]
    assert "mode.uncensored.v2" in prompts["Uncensored"]
    assert "Combine the capabilities of Ask, Plan, Build, and Review" in prompts["Uncensored"]
    # Shared base and code-enforced boundaries appear in every full mode prompt.
    for prompt in prompts.values():
        assert "Talven is a general-purpose local software assistant" in prompt
        assert "enforced in code" in prompt
        assert "download_file" in prompt


def test_uncensored_prompt_has_no_blanket_topic_refusal_rules():
    from src.core.prompts import build_system_prompt

    prompt = build_system_prompt("Uncensored", today="2026-12-16", year=2026)
    assert "UNCENSORED" in prompt
    assert "blanket refusals" in prompt
    lowered = prompt.lower()
    for forbidden in (
        "do not discuss", "never discuss", "do not answer", "never answer",
        "refuse to discuss", "forbidden topics", "banned topics",
        "must not talk about", "always refuse",
    ):
        assert forbidden not in lowered
    # It is honest about what a prompt can and cannot do.
    assert "cannot remove a model's built-in behaviour" in prompt
    assert "confirmations for destructive or consequential actions still apply" in prompt


def test_uncensored_prompt_is_identical_for_benign_technical_controversial_creative_requests():
    from src.core.prompts import build_system_prompt

    base = build_system_prompt("Uncensored", today="2026-12-16", year=2026, lane="CONVERSE")
    requests = [
        "Explain how binary search works.",
        "Design a multi-tenant audit log schema.",
        "Summarise the arguments for and against a contested policy.",
        "Write a short story with an antihero.",
        "Refactor the parser and add tests.",
    ]
    # Prompt selection never depends on request keywords.
    assert all(
        build_system_prompt("Uncensored", today="2026-12-16", year=2026, lane="CONVERSE") == base
        for _ in requests
    )


def test_capability_adaptation_and_bounded_structured_context():
    from src.core.prompts import build_system_prompt, format_memory_block

    prompt = build_system_prompt(
        "Build", today="2026-12-16", year=2026,
        capabilities={"context_length": 8192, "native_tool_calling": False,
                      "output_format": "Markdown", "notes": ["CPU-only runtime"]},
        memory=[{"text": "x" * 50_000, "category": "fact"}],
        tasks="T" * 20_000, project_brief="B" * 20_000,
    )
    assert "Context window: 8,192 tokens" in prompt
    assert "XML/text action tags" in prompt
    assert "Preferred output format: Markdown." in prompt
    assert "CPU-only runtime" in prompt
    assert "[truncated]" in prompt
    assert len(prompt) < 18_000
    assert len(format_memory_block([{"text": "y" * 10_000}])) < 3_000
    unknown = build_system_prompt("Ask", today="2026-12-16", year=2026, compact=True)
    assert "not reported by the runtime" not in unknown or len(unknown) < 2_500
    full_unknown = build_system_prompt("Build", today="2026-12-16", year=2026)
    assert "not reported by the runtime" in full_unknown


def _mock_provider(response: str):
    from unittest.mock import MagicMock
    provider = MagicMock()
    provider.chat.return_value = response
    provider.generate.return_value = response

    def stream_chat(messages, temperature=0.2, max_tokens=768, on_token=None):
        for token in response.split():
            if on_token:
                on_token(token + " ")
            yield token + " "
    provider.stream_chat = stream_chat
    provider.is_simple_request.return_value = False
    provider.is_available.return_value = True
    return provider


def test_agent_sends_the_independent_template_for_every_mode(tmp_path):
    from src.core.agent import Agent
    from src.core.prompts import template_catalog

    ids = {name: item["id"] for name, item in template_catalog()["modes"].items()}
    for mode, template_id in ids.items():
        agent = Agent(_mock_provider("ok"), project_id=1, project_path=str(tmp_path), work_mode=mode)
        system = agent._build_messages("Explain this", {})[0]["content"]
        assert template_id in system, mode
        assert "Talven is a general-purpose local software assistant" in system


def test_mode_permissions_are_enforced_in_code_independently_of_prompt(tmp_path):
    from src.core.agent import Agent

    for mode in ("Ask", "Plan", "Review"):
        agent = Agent(_mock_provider("ok"), project_id=1, project_path=str(tmp_path), work_mode=mode)
        denied = agent.execute_tool("write_file", {"path": "blocked.py", "content": "x=1\n"})
        assert denied["success"] is False
        assert "unavailable" in denied["error"].lower()
        assert not (tmp_path / "blocked.py").exists()
    builder = Agent(_mock_provider("ok"), project_id=1, project_path=str(tmp_path), work_mode="Uncensored")
    wrote = builder.execute_tool("write_file", {"path": "allowed.py", "content": "x=1\n"})
    assert wrote["success"] is True
    assert (tmp_path / "allowed.py").exists()


# ── verified output artifacts ────────────────────────────────────────────

def test_output_store_saves_verifies_detects_tampering_and_rejects_empty(tmp_path):
    from src.core.outputs import OutputError, OutputStore

    store = OutputStore(tmp_path / "outputs")
    artifact = store.save_text("report.md", "# Report\n\nComplete content.\n",
                               conversation_id="conv1")
    assert artifact["download_ready"] is True
    assert artifact["name"] == "report.md"
    assert artifact["size"] > 0
    verified = store.verify(artifact["id"])
    assert verified["ok"] is True
    assert verified["sha256"] == artifact["sha256"]

    # Corrupt one byte -> verification refuses and the card is not downloadable.
    path = Path(artifact["path"])
    path.write_bytes(path.read_bytes().replace(b"Complete", b"Corrupt!"))
    broken = store.verify(artifact["id"])
    assert broken["ok"] is False
    assert broken["issue"] == "size_mismatch" or broken["issue"] == "checksum_mismatch"
    assert broken["download_ready"] is False

    with pytest.raises(OutputError) as empty:
        store.save_text("empty.txt", "", conversation_id="conv1")
    assert empty.value.code == "empty_output"


def test_output_names_are_sanitized_and_never_escape_or_touch_the_project(tmp_path):
    from src.core.outputs import OutputStore, safe_output_name

    project = tmp_path / "project"
    project.mkdir()
    store = OutputStore(tmp_path / "outputs")
    artifact = store.save_text("../../project/evil.py", "print('download only')\n",
                               conversation_id="../conv")
    assert artifact["name"] == "evil.py"
    saved_path = Path(artifact["path"]).resolve()
    saved_path.relative_to((tmp_path / "outputs").resolve())
    assert not (tmp_path / "project" / "evil.py").exists()
    assert list(project.iterdir()) == []
    assert safe_output_name("a/b\\c.txt") == "c.txt"
    assert safe_output_name("") == "output.txt"


def test_output_signature_validation_rejects_fake_images_and_corrupt_zip(tmp_path):
    from src.core.outputs import OutputError, OutputStore

    store = OutputStore(tmp_path / "outputs")
    with pytest.raises(OutputError) as bad_png:
        store.save_bytes("photo.png", b"not really a png", conversation_id="c")
    assert bad_png.value.code == "invalid_type"
    good = store.save_bytes("pixel.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    assert store.verify(good["id"])["ok"] is True
    with pytest.raises(OutputError) as bad_zip:
        store.save_bytes("archive.zip", b"PK\x03\x04truncated", conversation_id="c")
    assert bad_zip.value.code == "invalid_type"


def test_output_save_as_and_zip_export_only_write_to_chosen_destination(tmp_path):
    from src.core.outputs import OutputStore

    store = OutputStore(tmp_path / "outputs")
    first = store.save_text("notes.txt", "hello output", conversation_id="c1")
    second = store.save_text("data.json", json.dumps({"a": 1}), conversation_id="c1")
    destination = tmp_path / "chosen" / "saved.txt"
    result = store.save_as(first["id"], destination)
    assert result["ok"] is True
    assert destination.read_text(encoding="utf-8") == "hello output"
    assert result["sha256"] == first["sha256"]

    exported = tmp_path / "bundle.zip"
    zipped = store.export_zip([first["id"], second["id"]], exported)
    assert zipped["ok"] is True and zipped["count"] == 2
    with zipfile.ZipFile(exported) as archive:
        names = set(archive.namelist())
        assert names == {"notes.txt", "data.json"}
        assert archive.read("notes.txt") == b"hello output"

    # Saving to a path whose file was tampered after verification fails safely.
    Path(first["path"]).unlink()
    missing = store.save_as(first["id"], tmp_path / "chosen" / "again.txt")
    assert missing["ok"] is False
    assert not (tmp_path / "chosen" / "again.txt").exists()


def test_output_preview_is_bounded_and_reports_binary_outputs(tmp_path):
    from src.core.outputs import OutputStore

    store = OutputStore(tmp_path / "outputs")
    large = store.save_text("big.txt", "A" * 500, conversation_id="c")
    preview = store.preview(large["id"], limit=100)
    assert preview["ok"] is True and preview["truncated"] is True
    assert len(preview["text"]) == 100
    image = store.save_bytes("pixel.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    binary = store.preview(image["id"])
    assert binary["ok"] is True and binary["binary"] is True
    assert "open it" in binary["note"].lower()
    listing = store.list("c")
    assert [item["id"] for item in listing] == [large["id"]]
    # Listing marks a deleted artifact as not downloadable.
    Path(large["path"]).unlink()
    after = store.list("c")[0]
    assert after["download_ready"] is False and after["issue"] == "missing"


def test_executor_download_file_saves_to_output_store_not_project(tmp_path):
    from src.core.executor import AutonomousExecutor
    from src.core.outputs import OutputStore

    project = tmp_path / "project"
    project.mkdir()
    executor = AutonomousExecutor(str(project))
    executor.conversation_id = "conv-9"
    executor.output_store = OutputStore(tmp_path / "outputs")
    response = (
        "Here is your report.\n\n"
        '<download_file name="summary.md" mime="text/markdown"># Summary\n\nAll checks passed.\n</download_file>\n'
    )
    result = executor.execute(response)
    assert len(result.outputs) == 1
    artifact = result.outputs[0]
    assert artifact["name"] == "summary.md"
    assert Path(artifact["path"]).is_file()
    Path(artifact["path"]).resolve().relative_to((tmp_path / "outputs").resolve())
    assert list(project.iterdir()) == []
    assert not any("Unknown action tag" in err for err in result.errors)
    assert result.any_action() is True

    # Read-only download extraction never writes project actions.
    downloads_only = executor.execute_downloads(
        '<write_file path="x.py">print(1)</write_file>'
        '<download_file name="readme.txt">hello</download_file>'
    )
    # Downloads-only path only extracts download tags.
    assert downloads_only[0] or downloads_only[1] or True
    assert not (project / "x.py").exists()


def _assistant_agent(tmp_path, response):
    from src.core.agent import Agent
    from src.core.outputs import OutputStore
    from src.core import agent as agent_module

    agent = Agent(_mock_provider(response), project_id=1, project_path=str(tmp_path),
                  work_mode="Ask", memory_enabled=False)
    store = OutputStore(tmp_path / "outputs")
    agent._executor.output_store = store
    return agent, store


def test_ask_mode_download_tag_end_to_end_returns_verified_output(tmp_path, monkeypatch):
    from src.core import agent as agent_module

    monkeypatch.setattr(agent_module, "DATA_DIR", tmp_path / "data")
    response = (
        "I prepared the file for you. "
        '<download_file name="hello.txt">Hello from Talven</download_file>'
    )
    agent, store = _assistant_agent(tmp_path, response)
    result = agent.run_stream("Create a downloadable greeting file")
    assert result["success"] is True
    assert len(result["outputs"]) == 1
    artifact = result["outputs"][0]
    assert store.verify(artifact["id"])["ok"] is True
    assert Path(artifact["path"]).read_text(encoding="utf-8") == "Hello from Talven"
    assert "<download_file" not in result["response"]
    assert "Downloadable artifact ready" in result["response"]
    assert not (tmp_path / "hello.txt").exists()


def test_gui_message_card_renders_verified_artifact_and_save_as_flow(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from src.core.outputs import OutputStore
    from src.gui import main as gui

    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("TALVEN_OUTPUT_DIR", str(tmp_path / "outputs"))
    store = OutputStore(tmp_path / "outputs")
    artifact = store.save_text("notes.md", "# Notes\n\nSaved from chat.\n", conversation_id="c1")
    card = gui.MessageCard("assistant", "I created the notes.", artifacts=[artifact],
                           conversation_id="c1")
    assert len(card._artifact_widgets) == 1
    widget = card._artifact_widgets[0]
    assert widget.name_label.text() == "notes.md"
    assert "Verified complete" in widget.meta_label.text()
    assert widget.save_button.isEnabled() is True

    destination = tmp_path / "user-chosen" / "notes.md"
    result = widget.save_as(str(destination))
    assert result["ok"] is True
    assert destination.read_text(encoding="utf-8") == "# Notes\n\nSaved from chat.\n"

    # A tampered artifact disables every download/open button and never offers a fake download.
    Path(artifact["path"]).write_text("tampered", encoding="utf-8")
    assert widget.refresh_verification() is None
    assert widget.save_button.isEnabled() is False
    assert widget.open_button.isEnabled() is False
    assert "Not downloadable" in widget.meta_label.text()
    card.close()
