"""Windows process-level smoke test for Talven's default full-exit path.

Run from the repository root:

    $env:QT_QPA_PLATFORM='offscreen'; python scripts/windows_exit_smoke.py

It launches a real TalvenWindow in an isolated temporary data directory,
spawns a real child process registered as a Talven-owned model process, then
closes the window with the default exit path and verifies the child process,
lock file, session flag, and exit report.  It never touches real user data.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    from PyQt6.QtCore import QCoreApplication
    from PyQt6.QtGui import QCloseEvent
    from PyQt6.QtWidgets import QApplication
    import src.gui.main as gui

    tmp = Path(tempfile.mkdtemp(prefix="talven-exit-smoke-"))
    gui.DATA = tmp
    gui.CONVERSATIONS_FILE = tmp / "conversations.json"
    gui.MEMORY_FILE = tmp / "memory.json"
    gui.SETTINGS_FILE = tmp / "settings.json"

    app = QApplication.instance() or QApplication([])
    window = gui.TalvenWindow()
    window._shutdown_owned_models = lambda: {"ok": True, "skipped": "smoke stub"}
    window._exit_decision = "stop"

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(90)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    window.lifecycle.register_process(
        child.pid, kind="model", executable=sys.executable, name="python.exe",
        popen=child,
    )
    window.closeEvent(QCloseEvent())
    QCoreApplication.processEvents()

    deadline = time.monotonic() + 6.0
    while child.poll() is None and time.monotonic() < deadline:
        time.sleep(0.05)
    child_alive = child.poll() is None
    if child_alive:
        child.kill()
        child.wait(timeout=3)
    report = window._exit_report
    flag = json.loads((tmp / "session.flag").read_text(encoding="utf-8"))
    last_exit = json.loads((tmp / "last_exit.json").read_text(encoding="utf-8"))
    result = {
        "child_terminated": not child_alive,
        "lock_released": not (tmp / "talven.lock").exists(),
        "clean_shutdown": flag.get("clean_shutdown") is True,
        "exit_ok": bool(report.get("lifecycle", {}).get("ok")),
        "processes_stopped": [
            {"pid": item.get("pid"), "status": item.get("status"),
             "ok": item.get("ok")}
            for item in last_exit.get("processes", [])
        ],
        "data_dir": str(tmp),
    }
    ok = (result["child_terminated"] and result["lock_released"]
          and result["clean_shutdown"] and result["exit_ok"]
          and any(item["pid"] == child.pid for item in result["processes_stopped"]))
    print(json.dumps({"ok": ok, **result}, indent=2))
    try:
        window.deleteLater()
    except Exception:
        pass
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
