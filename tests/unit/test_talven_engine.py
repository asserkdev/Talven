from src.core.talven_engine import TalvenEngineClient


def test_engine_client_reports_unbuilt_engine_without_throwing(tmp_path):
    result = TalvenEngineClient(tmp_path / "missing.exe").status()
    assert result["ok"] is False
    assert result["event"] == "engine_unavailable"


def test_engine_client_exposes_a_generic_request_surface(tmp_path):
    result = TalvenEngineClient(tmp_path / "missing.exe").request({"action": "models"})
    assert result["ok"] is False
    assert result["event"] == "engine_unavailable"


def test_engine_client_can_request_a_catalog_replacement(tmp_path):
    result = TalvenEngineClient(tmp_path / "missing.exe").replace_models([])
    assert result["ok"] is False
    assert result["event"] == "engine_unavailable"


def test_engine_client_can_request_a_model_start(tmp_path):
    result = TalvenEngineClient(tmp_path / "missing.exe").start_model("coding")
    assert result["ok"] is False
    assert result["event"] == "engine_unavailable"


def test_engine_client_can_request_a_health_refresh(tmp_path):
    result = TalvenEngineClient(tmp_path / "missing.exe").refresh_model_health()
    assert result["ok"] is False
    assert result["event"] == "engine_unavailable"
