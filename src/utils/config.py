"""
Talven configuration.

Provides both the TalvenConfig dataclass and the load_config()
function for loading JSON configuration files with safe defaults.
"""
from dataclasses import dataclass
from pathlib import Path
import json
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[2]

CONFIG_PATH = ROOT / "talven.json"

# Safe defaults for the Talven GUI and local runtime.
_DEFAULTS: Dict[str, Any] = {
    "model_name": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m",
    "local_llm_model": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m",
    "server_host": "127.0.0.1",
    "server_port": 8081,
    "context_size": 2048,
    "max_tokens": 768,
    "model_profile": "balanced",
    "coding_workflow": "Auto",
    "project_path": str(ROOT / "data" / "projects"),
    "database_path": str(ROOT / "data" / "talven.db"),
    "web_search_enabled": True,
    "llm_provider": "local",
    "local_llm_base_url": "http://127.0.0.1:8081",
    "max_context_files": 10,
    "max_context_chars_per_file": 12000,
}


@dataclass
class TalvenConfig:
    model_name: str = "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m"
    server_host: str = "127.0.0.1"
    server_port: int = 8081
    context_size: int = 2048
    max_tokens: int = 768
    model_profile: str = "balanced"
    coding_workflow: str = "Auto"
    project_path: str = str(ROOT / "data" / "projects")
    database_path: str = str(ROOT / "data" / "talven.db")
    web_search_enabled: bool = True

    @classmethod
    def load(cls, path=CONFIG_PATH):
        path = Path(path)

        if not path.exists():
            config = cls()
            config.save(path)
            return config

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            valid = {
                key: value
                for key, value in data.items()
                if key in cls.__dataclass_fields__
            }
            return cls(**valid)
        except Exception:
            return cls()

    def save(self, path=CONFIG_PATH):
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    key: getattr(self, key)
                    for key in self.__dataclass_fields__
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
        }


# Compatibility import only; new code should use TalvenConfig.
TalvenConfig = TalvenConfig


def load_config(path=CONFIG_PATH) -> Dict[str, Any]:
    """
    Load the Talven configuration and return a plain dict.

    Merges defaults so callers can rely on all expected keys existing.
    """
    result = dict(_DEFAULTS)

    p = Path(path)

    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                result.update(data)
        except Exception:
            pass

    # Always ensure database_path and project_path are absolute.
    for key in ("database_path", "project_path"):
        value = result.get(key, "")
        if value and not Path(value).is_absolute():
            result[key] = str(ROOT / value)

    return result


def save_config(data: Dict[str, Any], path=CONFIG_PATH) -> None:
    """Save a config dict to the config file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(data, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
