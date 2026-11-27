"""
Unit tests for ForgeAI configuration.
"""
import json
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def test_load_config_returns_dict(tmp_path):
    from src.utils.config import load_config

    result = load_config(tmp_path / "nonexistent.json")

    assert isinstance(result, dict)
    assert "database_path" in result
    assert "project_path" in result
    assert "local_llm_model" in result


def test_load_config_uses_file_values(tmp_path):
    from src.utils.config import load_config

    config_file = tmp_path / "forgeai.json"
    config_file.write_text(
        json.dumps({"server_port": 9999, "max_tokens": 512}),
        encoding="utf-8",
    )

    result = load_config(config_file)

    assert result["server_port"] == 9999
    assert result["max_tokens"] == 512


def test_load_config_malformed_file_uses_defaults(tmp_path):
    from src.utils.config import load_config

    bad_file = tmp_path / "bad.json"
    bad_file.write_text("not valid json {{{", encoding="utf-8")

    result = load_config(bad_file)

    assert isinstance(result, dict)
    assert "database_path" in result


def test_forgeai_config_dataclass_defaults():
    from src.utils.config import ForgeAIConfig

    config = ForgeAIConfig()
    assert config.server_host == "127.0.0.1"
    assert config.server_port == 8080
    # The desktop default deliberately favors a responsive local first token
    # over an unnecessarily large context window on typical machines.
    assert config.context_size == 2048
    assert config.model_profile == "balanced"
    assert config.coding_workflow == "Auto"


def test_forgeai_config_save_and_load(tmp_path):
    from src.utils.config import ForgeAIConfig

    path = tmp_path / "config.json"
    config = ForgeAIConfig(server_port=7777)
    config.save(path)

    loaded = ForgeAIConfig.load(path)
    assert loaded.server_port == 7777


def test_forgeai_config_invalid_file_uses_defaults(tmp_path):
    from src.utils.config import ForgeAIConfig

    path = tmp_path / "bad.json"
    path.write_text("!!!!", encoding="utf-8")

    config = ForgeAIConfig.load(path)
    assert config.server_port == 8080
