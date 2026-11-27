from pathlib import Path


def test_text_attachment_is_read_only_and_includes_a_bounded_excerpt(tmp_path):
    from src.core.attachments import AttachmentContext

    source = tmp_path / "notes.txt"
    source.write_text("hello ForgeAI", encoding="utf-8")
    result = AttachmentContext().describe([str(source)])

    assert "USER-SELECTED ATTACHMENTS" in result
    assert "hello ForgeAI" in result
    assert source.read_text(encoding="utf-8") == "hello ForgeAI"


def test_folder_attachment_lists_files_without_generated_or_git_trees(tmp_path):
    from src.core.attachments import AttachmentContext

    (tmp_path / "keep.py").write_text("print('ok')", encoding="utf-8")
    ignored = tmp_path / "node_modules"
    ignored.mkdir()
    (ignored / "generated.js").write_text("ignored", encoding="utf-8")

    result = AttachmentContext().describe([str(tmp_path)])

    assert "keep.py" in result
    assert "generated.js" not in result
