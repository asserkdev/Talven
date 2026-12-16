"""Full-exit lifecycle tests: exact process ownership, stale recovery, exit UI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _spawn_sleeper():
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _wait_dead(proc, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return False


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_lifecycle_stops_exact_owned_child_and_removes_registry(tmp_path):
    from src.core.lifecycle import LifecycleManager, process_alive

    lifecycle = LifecycleManager(tmp_path)
    proc = _spawn_sleeper()
    try:
        record = lifecycle.register_process(
            proc.pid, kind="helper", executable=sys.executable, name="python.exe",
            popen=proc)
        assert lifecycle.owns_process(record) is True
        result = lifecycle.stop_process(record, grace=0.6)
        assert result["ok"] is True
        assert result["status"] in ("stopped", "forced")
        assert _wait_dead(proc)
        assert lifecycle.tracked() == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_lifecycle_refuses_to_stop_pid_that_matches_a_different_image(tmp_path):
    from src.core.lifecycle import LifecycleManager

    lifecycle = LifecycleManager(tmp_path)
    proc = _spawn_sleeper()
    try:
        record = lifecycle.register_process(
            proc.pid, kind="model", executable=str(tmp_path / "other.exe"),
            name="other.exe")
        result = lifecycle.stop_process(record, grace=0.2)
        assert result["ok"] is False
        assert result["status"] == "not_owned"
        assert proc.poll() is None, "unrelated live process must never be killed"
        # The stale record was removed so it is never retried.
        assert lifecycle.tracked() == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_stale_recovery_cleans_verified_orphans_and_dead_entries_only(tmp_path):
    from src.core.lifecycle import LifecycleManager, process_alive

    data = tmp_path / "data"
    data.mkdir()
    first = LifecycleManager(data)
    owned = _spawn_sleeper()
    unrelated = _spawn_sleeper()
    try:
        # Simulate a previous crashed run whose registry was left on disk.
        first.register_process(owned.pid, kind="helper", executable=sys.executable,
                               name="python.exe", popen=owned)
        first.register_process(999_999, kind="helper", executable=sys.executable,
                               name="python.exe")
        first.register_process(unrelated.pid, kind="browser",
                               executable=str(tmp_path / "chrome.exe"),
                               name="chrome.exe")
        (data / "talven.lock").write_text(
            json.dumps({"pid": 999_998, "executable": sys.executable}), encoding="utf-8")

        fresh = LifecycleManager(data)
        report = fresh.recover_stale(engine_catalog=tmp_path / "missing.json")
        assert len(report["recovered"]) == 1
        assert report["recovered"][0]["pid"] == owned.pid
        assert _wait_dead(owned)
        assert report["engine_orphans"] == []
        assert report["stale_locks"] == [{"pid": 999_998}]
        assert unrelated.poll() is None, "mismatched PID must be left running"
        assert not (data / "talven.lock").exists()
        assert fresh.tracked() == []
    finally:
        for proc in (owned, unrelated):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)


def test_engine_catalog_orphans_clear_stale_pid_and_only_stop_verified_server(tmp_path):
    from src.core.lifecycle import LifecycleManager as LM

    catalog = tmp_path / "talven_models.json"
    proc = _spawn_sleeper()
    try:
        catalog.write_text(json.dumps({
            "product": "Talven", "engine": "talven-engine", "version": "0.1.0",
            "models": [{
                "id": "coding", "label": "Qwen", "role": "coding", "state": "loading",
                "endpoint": "http://127.0.0.1:8081", "pid": proc.pid,
                "model_ref": "x", "estimated_ram_mib": 1, "detail": "old",
            }, {
                "id": "reasoning", "label": "Phi", "role": "reasoning", "state": "loading",
                "endpoint": "http://127.0.0.1:8082", "pid": 999_997,
                "model_ref": "y", "estimated_ram_mib": 1, "detail": "old",
            }],
        }), encoding="utf-8")
        lifecycle = LM(tmp_path)
        report = lifecycle.recover_stale(engine_catalog=catalog, grace=0.3)
        # The live PID belongs to python.exe, not Talven's llama-server.exe:
        # it is never terminated, but the stale PID record is cleared.
        assert report["engine_orphans"] == []
        assert proc.poll() is None
        state = json.loads(catalog.read_text(encoding="utf-8"))
        assert all(model["pid"] is None for model in state["models"])
        assert all(model["state"] == "stopped" for model in state["models"])
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_worker_shutdown_requests_stop_and_reports_promptly(tmp_path):
    from src.core.lifecycle import LifecycleManager

    lifecycle = LifecycleManager(tmp_path)
    state = {"running": True, "stop_calls": 0}

    class Worker:
        def stop(self):
            state["stop_calls"] += 1
            state["running"] = False

        def join(self, timeout):
            return None

        def is_running(self):
            return state["running"]

    worker = Worker()
    lifecycle.register_worker("download", stop=worker.stop, join=worker.join,
                              is_running=worker.is_running)
    report = lifecycle.shutdown_workers(timeout=1.0)
    assert state["stop_calls"] == 1
    assert report["stopped"] == ["download"]
    assert report["still_running"] == []

    stubborn = {"running": True}
    lifecycle.register_worker(
        "hung", stop=lambda: None, join=lambda timeout: None,
        is_running=lambda: stubborn["running"])
    report = lifecycle.shutdown_workers(timeout=0.05)
    assert report["still_running"] == ["hung"]


def test_shutdown_writes_report_releases_lock_and_honors_keep_kinds(tmp_path):
    from src.core.lifecycle import LifecycleManager

    lifecycle = LifecycleManager(tmp_path)
    assert lifecycle.acquire_lock()["ok"] is True
    proc = _spawn_sleeper()
    try:
        lifecycle.register_process(proc.pid, kind="model", executable=sys.executable,
                                   name="python.exe", popen=proc)
        report = lifecycle.shutdown(keep_kinds={"model"})
        assert report["lock_released"] is True
        assert len(report["kept"]) == 1
        assert proc.poll() is None, "kept model process must remain alive"
        assert not (tmp_path / "talven.lock").exists()
        saved = json.loads((tmp_path / "last_exit.json").read_text(encoding="utf-8"))
        assert saved["keep_kinds"] == ["model"]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def _make_window(app, monkeypatch, tmp_path):
    import src.gui.main as m
    monkeypatch.setattr(m, "DATA", tmp_path)
    monkeypatch.setattr(m, "CONVERSATIONS_FILE", tmp_path / "conversations.json")
    monkeypatch.setattr(m, "MEMORY_FILE", tmp_path / "memory.json")
    monkeypatch.setattr(m, "SETTINGS_FILE", tmp_path / "settings.json")
    win = m.TalvenWindow()
    win._shutdown_calls = []

    def fake_shutdown_models():
        kept = bool(win.settings.get("keep_engine_running"))
        win._shutdown_calls.append(kept)
        result = {"ok": True, "kept": kept}
        if kept:
            result["note"] = "keep_engine_running is enabled; model server left running."
        return result

    win._shutdown_owned_models = fake_shutdown_models
    return win


class _FakeWorker:
    def __init__(self, partial=""):
        self.running = True
        self.stop_calls = 0
        self.wait_calls = []
        self._streamed_text = partial
        self.agent = None

    def isRunning(self):
        return self.running

    def request_stop(self):
        self.stop_calls += 1

    def wait(self, timeout=0):
        self.wait_calls.append(timeout)
        self.running = False


def test_default_close_with_active_generation_stops_work_and_releases_lock(app, monkeypatch, tmp_path):
    from PyQt6.QtGui import QCloseEvent
    from src.core.lifecycle import LifecycleManager

    win = _make_window(app, monkeypatch, tmp_path)
    win._exit_decision = "stop"
    worker = _FakeWorker("partial generation")
    win.workers["conv-1"] = worker
    win.closeEvent(QCloseEvent())
    assert worker.stop_calls == 1
    assert worker.wait_calls and worker.wait_calls[0] <= 4000
    report = win._exit_report
    assert report["choice"] == "stop"
    assert "FakeWorker" in report["workers_stopped"] or "_FakeWorker" in str(report["workers_stopped"])
    assert win.settings.get("keep_engine_running") is False
    assert win._shutdown_calls == [False]
    flag = json.loads((tmp_path / "session.flag").read_text(encoding="utf-8"))
    assert flag["clean_shutdown"] is True
    assert json.loads((tmp_path / "last_exit.json").read_text(encoding="utf-8"))["lock_released"] is True
    assert not (tmp_path / "talven.lock").exists()
    win.deleteLater()


def test_active_download_close_checkpoint_saves_partial_and_cancels_download(app, monkeypatch, tmp_path):
    from PyQt6.QtGui import QCloseEvent
    from src.core import task_checkpoint as checkpoint_module

    from src.core import session_state as session_module
    monkeypatch.setattr(
        checkpoint_module.TaskCheckpointStore, "__init__",
        lambda self, path=None: setattr(self, "path", tmp_path / "checkpoints.json"))
    monkeypatch.setattr(session_module, "_STATE_FILE", tmp_path / "agent_state.json")

    win = _make_window(app, monkeypatch, tmp_path)
    win._exit_decision = "checkpoint"
    win.active_conversation = {
        "id": "conv-active", "title": "Active chat", "created": time.time(),
        "updated": time.time(),
        "messages": [{"role": "user", "content": "Write the report", "timestamp": time.time()}],
    }
    win.conversations = [win.active_conversation]
    worker = _FakeWorker("Half-written report")
    win.workers["conv-active"] = worker

    class DownloadWorker:
        def __init__(self):
            self.running = True
            self.cancelled = False
            self.wait_timeout = None

        def isRunning(self):
            return self.running

        def cancel(self):
            self.cancelled = True

        def wait(self, timeout=0):
            self.wait_timeout = timeout
            self.running = False

    download = DownloadWorker()
    win._model_download_worker = download
    win.closeEvent(QCloseEvent())
    assert download.cancelled is True
    assert download.wait_timeout <= 4000
    report = win._exit_report
    assert report["choice"] == "checkpoint"
    checkpoint = report["checkpointed"][0]
    assert checkpoint["conversation_id"] == "conv-active"
    assert "Half-written report" in checkpoint["partial"]
    messages = json.loads((tmp_path / "conversations.json").read_text(encoding="utf-8"))
    conv = next(item for item in messages if item.get("id") == "conv-active")
    assert conv["messages"][-1]["role"] == "assistant"
    assert conv["messages"][-1]["content"] == "Half-written report"
    assert conv["messages"][-1]["interrupted"] is True
    saved_checkpoints = json.loads((tmp_path / "checkpoints.json").read_text(encoding="utf-8"))
    assert saved_checkpoints[0]["status"] == "active"
    assert saved_checkpoints[0]["conversation_id"] == "conv-active"
    stored = json.loads((tmp_path / "active_work.json").read_text(encoding="utf-8"))
    assert stored["items"][0]["partial"] == "Half-written report"
    win.deleteLater()


def test_close_minimizes_only_when_tray_opt_in_and_exit_from_tray_fully_closes(app, monkeypatch, tmp_path):
    from PyQt6.QtGui import QCloseEvent
    import src.gui.main as m
    from src.core.lifecycle import LifecycleManager

    win = _make_window(app, monkeypatch, tmp_path)

    class FakeTray:
        available = True
        icon = None

        def __init__(self):
            self.notifications = []

        def notify(self, text, kind="normal", title="Talven"):
            self.notifications.append(text)
            return True

    tray = FakeTray()
    win.tray = tray
    win.settings["close_to_tray"] = True
    event = QCloseEvent()
    win.closeEvent(event)
    assert event.isAccepted() is False, "tray opt-in close should hide, not exit"
    assert tray.notifications and "Exit Talven" in tray.notifications[0]
    assert win._exit_report == {}
    # Exit from the tray must run the full bounded shutdown.
    monkeypatch.setattr(m.QApplication, "quit", lambda *a, **k: None)
    win.quit_from_tray()
    assert win._exit_report.get("choice") == "stop"
    assert win._exit_report.get("lifecycle", {}).get("lock_released") is True
    assert json.loads((tmp_path / "session.flag").read_text(encoding="utf-8"))["clean_shutdown"] is True
    win.deleteLater()


def test_settings_keep_engine_running_is_off_by_default_and_opt_in(app, monkeypatch, tmp_path):
    import src.gui.main as m

    win = _make_window(app, monkeypatch, tmp_path)
    assert win.settings.get("keep_engine_running") is False
    win._quitting = True
    win.deleteLater()

    dialog = m.SettingsDialog({})
    try:
        assert hasattr(dialog, "keep_engine_running")
        assert dialog.keep_engine_running.isChecked() is False
        dialog.keep_engine_running.setChecked(True)
        dialog.save()
        assert dialog.settings["keep_engine_running"] is True
    finally:
        dialog.close()
    tray_source = (Path(__file__).resolve().parents[2] / "src" / "gui" / "tray.py").read_text(
        encoding="utf-8")
    assert "Exit Talven" in tray_source
    assert "Open Talven" in tray_source


def test_close_with_keep_engine_running_keeps_model_kind(app, monkeypatch, tmp_path):
    from PyQt6.QtGui import QCloseEvent

    win = _make_window(app, monkeypatch, tmp_path)
    win.settings["keep_engine_running"] = True
    captured = {}

    class RecordingLifecycle:
        data_dir = tmp_path

        def shutdown(self, **kwargs):
            captured.update(kwargs)
            return {"ok": True, "kept": []}

    win.lifecycle = RecordingLifecycle()
    win.closeEvent(QCloseEvent())
    assert captured["keep_kinds"] == {"model"}
    assert win._shutdown_calls == [True]
    assert "note" in win._exit_report["engine"]
    win.deleteLater()
