import subprocess

from src.core import runtime_metrics


def test_local_server_scan_suppresses_console_window(monkeypatch):
    seen = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(args, 0, '"llama-server.exe","1","Console","1","8,192 K"\n', "")

    monkeypatch.setattr(runtime_metrics.sys, "platform", "win32")
    monkeypatch.setattr(runtime_metrics.subprocess, "run", fake_run)
    monkeypatch.setattr(runtime_metrics.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    result = runtime_metrics.local_model_server_metrics()

    assert seen["creationflags"] == 0x08000000
    assert result["running"] is True
    assert result["rss_mib"] == 8.0
