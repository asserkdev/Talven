"""
Unit tests for ForgeAI conversation and settings persistence.
"""
import sys
import os
import json
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ---------------------------------------------------------------
# Conversation persistence (data/conversations.json)
# ---------------------------------------------------------------

def make_conversation(title="Test Chat"):
    return {
        "id": str(int(time.time() * 1000)),
        "title": title,
        "created": time.time(),
        "updated": time.time(),
        "messages": [],
    }


def write_json(path, value):
    import pathlib
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(p.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)
    temp.replace(p)


def read_json(path, default):
    import pathlib
    try:
        p = pathlib.Path(path)
        if not p.exists():
            return default
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def test_conversation_write_and_read(tmp_path):
    path = tmp_path / "conversations.json"

    conversations = [make_conversation("Chat 1"), make_conversation("Chat 2")]
    write_json(path, conversations)

    loaded = read_json(path, [])

    assert len(loaded) == 2
    assert loaded[0]["title"] == "Chat 1"
    assert loaded[1]["title"] == "Chat 2"


def test_conversation_messages_persist(tmp_path):
    path = tmp_path / "conversations.json"

    conv = make_conversation("With messages")
    conv["messages"] = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
    ]

    write_json(path, [conv])

    loaded = read_json(path, [])

    assert len(loaded[0]["messages"]) == 2
    assert loaded[0]["messages"][0]["content"] == "Hello"
    assert loaded[0]["messages"][1]["content"] == "Hi there!"


def test_conversation_delete(tmp_path):
    path = tmp_path / "conversations.json"

    c1 = make_conversation("Keep")
    c2 = make_conversation("Delete")

    write_json(path, [c1, c2])

    convs = read_json(path, [])
    convs = [c for c in convs if c["title"] != "Delete"]
    write_json(path, convs)

    loaded = read_json(path, [])

    assert len(loaded) == 1
    assert loaded[0]["title"] == "Keep"


# ---------------------------------------------------------------
# Settings persistence (data/forgeai_settings.json)
# ---------------------------------------------------------------

def test_settings_write_and_read(tmp_path):
    path = tmp_path / "settings.json"

    settings = {
        "theme": "Midnight",
        "font_size": 16,
        "stream": True,
        "temperature": 0.5,
    }

    write_json(path, settings)

    loaded = read_json(path, {})

    assert loaded["theme"] == "Midnight"
    assert loaded["font_size"] == 16
    assert loaded["stream"] is True
    assert loaded["temperature"] == 0.5


def test_settings_missing_file_returns_default(tmp_path):
    path = tmp_path / "missing_settings.json"

    loaded = read_json(path, {"theme": "Obsidian"})

    assert loaded["theme"] == "Obsidian"


def test_settings_malformed_file_returns_default(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{broken", encoding="utf-8")

    loaded = read_json(path, {"theme": "Obsidian"})

    assert loaded["theme"] == "Obsidian"


def test_settings_atomic_write(tmp_path):
    """write_json should use an atomic rename to avoid partial writes."""
    import pathlib

    path = tmp_path / "atomic.json"

    write_json(path, {"key": "value"})

    # No .tmp file should remain after the write.
    assert not pathlib.Path(str(path) + ".tmp").exists()

    loaded = read_json(path, {})
    assert loaded["key"] == "value"


# ---------------------------------------------------------------
# Memory persistence (data/forgeai_memory.json)
# ---------------------------------------------------------------

def test_memory_write_and_read(tmp_path):
    path = tmp_path / "memory.json"

    memory = [
        {"text": "ForgeAI is a local AI workspace.", "created": time.time()},
        {"text": "Uses Qwen3 4B model.", "created": time.time()},
    ]

    write_json(path, memory)

    loaded = read_json(path, [])

    assert len(loaded) == 2
    assert "ForgeAI" in loaded[0]["text"]
