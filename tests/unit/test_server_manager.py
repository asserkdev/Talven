"""
Unit tests for ForgeAI LocalServerManager.
"""
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def test_server_manager_construction():
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager(
        host="127.0.0.1",
        port=8080,
        context_size=4096,
        threads=8,
    )

    assert manager.host == "127.0.0.1"
    assert manager.port == 8080
    assert manager.context_size == 4096
    assert manager.threads == 8
    assert manager.process is None
    assert manager.started_by_forgeai is False


def test_server_manager_ctx_size_alias():
    """ctx_size kwarg should override context_size."""
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager(
        context_size=2048,
        ctx_size=4096,
    )

    assert manager.context_size == 4096


def test_server_manager_model_alias():
    """model kwarg should be accepted as alias for model_repo."""
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager(model="test-model")
    assert manager.model_repo == "test-model"


def test_server_manager_base_url():
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager(host="127.0.0.1", port=8080)
    assert manager.base_url == "http://127.0.0.1:8080"


def test_server_manager_is_ready_when_offline():
    """is_ready() should return False without a running server."""
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager(host="127.0.0.1", port=19999)
    assert manager.is_ready() is False


def test_server_manager_start_missing_exe():
    """start() should raise FileNotFoundError for a missing executable."""
    from src.llm.server_manager import LocalServerManager
    import pytest

    manager = LocalServerManager(
        server_exe="nonexistent/path/llama-server.exe",
        host="127.0.0.1",
        port=19999,
    )

    with pytest.raises(FileNotFoundError):
        manager.start()


def test_server_manager_stop_without_process():
    """stop() should be safe to call when no process was started."""
    from src.llm.server_manager import LocalServerManager

    manager = LocalServerManager()
    manager.stop()  # Should not raise
