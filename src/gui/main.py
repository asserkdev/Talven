from __future__ import annotations

import json
import os
import sys
import time
import traceback
import inspect
import re
import threading
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any

from PyQt6.QtCore import (
    Qt,
    QThread,
    pyqtSignal,
    QTimer,
    QSize,
)
from PyQt6.QtGui import (
    QAction,
    QIcon,
    QKeySequence,
)
from PyQt6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QFrame,
    QLabel,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QStackedWidget,
    QListWidget,
    QListWidgetItem,
    QLineEdit,
    QTextEdit,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QSplitter,
    QScrollArea,
    QComboBox,
    QCheckBox,
    QSpinBox,
    QTabWidget,
    QFormLayout,
    QGroupBox,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QMenu,
    QStatusBar,
    QSizePolicy,
    QProgressBar,
    QProgressDialog,
    QDialog,
    QDialogButtonBox,
)


ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
ASSETS = ROOT / "assets"

SETTINGS_FILE = DATA / "talven_settings.json"
CONVERSATIONS_FILE = DATA / "conversations.json"
MEMORY_FILE = DATA / "talven_memory.json"
TERMINAL_HISTORY_FILE = DATA / "terminal_history.json"

HOST = "127.0.0.1"
PORT = 8081

SERVER_BASE = f"http://{HOST}:{PORT}"
API_BASE = f"{SERVER_BASE}/v1"

def _get_server_base(settings: dict) -> str:
    """Build server URL from settings, falling back to defaults."""
    host = settings.get("server_host", HOST) or HOST
    port = int(settings.get("server_port", PORT) or PORT)
    return f"http://{host}:{port}"

def _get_api_base(settings: dict) -> str:
    return _get_server_base(settings) + "/v1"

MODEL_REPO = "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m"

# One transparent source mark is used throughout Talven's own UI.  A Windows
# shortcut will use an ICO derivative of the same mark at release time.
ICON = ASSETS / "talven-logo.png"
_single_instance_mutex = None

PROJECT_TEMPLATES = {
    "Python Library": {
        "dirs": ["src", "tests"],
        "files": {
            "README.md": "# My Python Library\n\nA Python library.\n",
            "requirements.txt": "pytest>=8.0\n",
            "src/__init__.py": '"""My library."""\n',
            "tests/__init__.py": "",
            "tests/test_basic.py": "def test_placeholder():\n    assert True\n",
        },
    },
    "FastAPI App": {
        "dirs": ["app", "tests"],
        "files": {
            "README.md": "# FastAPI App\n",
            "requirements.txt": "fastapi>=0.100\nuvicorn>=0.20\npytest>=8.0\n",
            "app/__init__.py": "",
            "app/main.py": "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get(\"/\")\ndef root():\n    return {\"message\": \"Hello\"}\n",
            "tests/__init__.py": "",
        },
    },
    "React App": {
        "dirs": ["src", "public"],
        "files": {
            "README.md": "# React App\n",
            "package.json": '{"name": "my-app", "version": "1.0.0"}\n',
            "src/index.js": "// React entry point\n",
            "public/index.html": "<!DOCTYPE html>\n<html><head><title>App</title></head><body><div id=\"root\"></div></body></html>\n",
        },
    },
    "Empty Project": {
        "dirs": [],
        "files": {"README.md": "# New Project\n"},
    },
}

EXCLUDED = {
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "runtime",
    "models",
    "backup",
    ".talven",
}



def _load_conversations(path):
    """
    Load conversations from disk, handling both formats:
      - flat list (current format)       [ {id, title, messages...}, ... ]
      - legacy dict (old format)         {"conversations": [...], ...}
    Any entry that is not a dict is silently dropped so a corrupted file
    can never crash the application on startup.
    """
    raw = read_json(path, [])

    if isinstance(raw, dict):
        # Legacy format: {"conversations": [...], "active_id": ...}
        raw = raw.get("conversations", [])

    if not isinstance(raw, list):
        return []

    return [c for c in raw if isinstance(c, dict)]


def _load_memory(path):
    """Load memory list defensively."""
    raw = read_json(path, [])

    if not isinstance(raw, list):
        return []

    return [m for m in raw if isinstance(m, dict)]


def read_json(path: Path, default):
    try:
        if not path.exists():
            return default
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)
    temp.replace(path)


def api_healthy() -> bool:
    try:
        req = urllib.request.Request(
            f"{API_BASE}/models",
            headers={"Accept": "application/json"},
        )
        # The first /models hit after a cold start can take a
        # moment while llama.cpp loads model metadata.
        with urllib.request.urlopen(req, timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


def normalize_base_url(url: str) -> str:
    """
    Normalize OpenAI-compatible URLs.

    Accepts:
        http://127.0.0.1:8080
        http://127.0.0.1:8080/
        http://127.0.0.1:8080/v1
        http://127.0.0.1:8080/v1/

    Always returns:
        http://127.0.0.1:8080/v1
    """
    url = str(url or "").strip().rstrip("/")

    if not url:
        url = SERVER_BASE

    if url.endswith("/v1"):
        return url

    return url + "/v1"


def construct(cls, values: dict):
    """
    Construct existing Talven backend classes without assuming
    one exact historical constructor signature.
    """
    try:
        sig = inspect.signature(cls.__init__)
        params = sig.parameters

        kwargs = {}

        for name, value in values.items():
            if name in params:
                kwargs[name] = value

        return cls(**kwargs)

    except Exception:
        # Compatibility fallbacks.
        try:
            return cls(**values)
        except Exception:
            return cls()


def build_server_manager(settings=None):
    try:
        from src.llm.server_manager import LocalServerManager

        exe = ROOT / "runtime" / "llama" / "llama-server.exe"
        cfg = settings or {}

        repo    = cfg.get("model_repo", MODEL_REPO) or MODEL_REPO
        host    = cfg.get("server_host", HOST) or HOST
        port    = int(cfg.get("server_port", PORT) or PORT)
        ctx     = int(cfg.get("ctx_size", 2048) or 2048)
        threads = int(cfg.get("threads", 8) or 8)

        values = {
            "server_exe": str(exe),
            "model_repo": repo,
            "model": repo,
            "host": host,
            "port": port,
            "ctx_size": ctx,
            "threads": threads,
        }

        return construct(LocalServerManager, values)

    except Exception:
        return None


def build_provider(settings=None):
    """
    Build the existing local provider while ensuring that the base URL
    contains /v1 exactly once.
    """
    candidates = [
        ("src.llm.local_llm", "LocalLLMProvider"),
        ("src.llm.openai_compatible", "OpenAICompatibleProvider"),
    ]

    cfg = settings or {}
    base_url = _get_api_base(cfg)
    model_name = cfg.get("model_repo", MODEL_REPO) or MODEL_REPO
    response_max_tokens = int(cfg.get("response_max_tokens", 768) or 768)

    for module_name, class_name in candidates:
        try:
            module = __import__(module_name, fromlist=[class_name])
            cls = getattr(module, class_name)

            values = {
                "base_url": base_url,
                "api_base": base_url,
                "url": base_url,
                "model": model_name,
                "model_name": model_name,
                "model_id": model_name,
                "temperature": 0.2,
                "max_tokens": response_max_tokens,
            }

            provider = construct(cls, values)

            # Correct common mutable attributes (_normalize_base_url
            # guarantees /v1 exactly once).
            for attr in ("base_url", "api_base", "url"):
                if hasattr(provider, attr):
                    try:
                        # Normalise: ensure /v1 is present exactly once
                        from src.llm.local_llm import _normalize_base_url
                        setattr(provider, attr, _normalize_base_url(base_url))
                    except Exception:
                        pass

            return provider

        except Exception:
            continue

    return None


def build_agent(provider, project_path: Path, mode: str = "developer", settings=None):
    from src.core.agent import Agent, apply_settings_overrides

    # Settings → runtime tunables (budget, caps, backups, sound).
    try:
        apply_settings_overrides(settings or {})
    except Exception:
        pass

    values = {
        "project_path": project_path,
        "project_id": "talven",
        "llm_provider": provider,
        "mode": mode,
        "max_tokens": int((settings or {}).get("response_max_tokens", 768) or 768),
        "elite_workflow": (settings or {}).get("elite_workflow", "Review"),
        "desktop_operator_enabled": bool((settings or {}).get("desktop_operator_enabled", True)),
        "work_mode": (
            (settings or {}).get("work_mode")
            if (settings or {}).get("work_mode") in {"Ask", "Plan", "Build", "Review", "Uncensored"}
            else {"Read-only": "Ask", "Balanced": "Plan", "Full project": "Build"}.get(
                (settings or {}).get("autonomy_level"), "Build")
        ),
        "coding_workflow": (settings or {}).get("coding_workflow", "Auto"),
        "vision_provider": (settings or {}).get("vision_provider", "None"),
        "vision_endpoint": (settings or {}).get("vision_endpoint", ""),
        "max_autonomous_phases": int((settings or {}).get("max_autonomous_phases", 360) or 360),
        "memory_enabled": bool((settings or {}).get("memory_enabled", True)),
        "recall_limit": int((settings or {}).get("recall_limit", 10) or 10),
    }

    return construct(Agent, values)


class ServerWorker(QThread):
    ready = pyqtSignal(bool, str)

    def __init__(self, settings=None):
        super().__init__()
        self._settings_ref = settings or {}

    def run(self):
        try:
            if api_healthy():
                self.ready.emit(True, "Local AI server already running")
                return

            # The Rust engine is the single owner of Talven-started model
            # processes. Do not revive the legacy manager or attach to an
            # unrelated process on the former app's 8080 port.
            from src.core.talven_engine import TalvenEngineClient
            engine = TalvenEngineClient()
            started = engine.start_model("coding")
            if not started.get("ok"):
                self.ready.emit(False, started.get("error", "Could not start Talven's coding model"))
                return

            # Initial model download and CPU loading are longer than a chat
            # response. This loop is off the UI thread and Models immediately
            # reports LOADING instead of looking frozen.
            deadline = time.time() + 300

            while time.time() < deadline:
                if api_healthy():
                    self.ready.emit(True, "Local AI is ready")
                    return
                engine.refresh_model_health()
                time.sleep(0.4)

            self.ready.emit(
                False,
                "Coding model is still downloading or loading; check Models for its live state"
            )

        except Exception as exc:
            self.ready.emit(False, str(exc))


class AIWorker(QThread):
    token = pyqtSignal(str)
    activity = pyqtSignal(str)
    finished = pyqtSignal(object)

    def __init__(self, agent, request, stream_enabled: bool = True, conv_id: str = ""):
        super().__init__()
        self.agent = agent
        self.request = request
        self._conv_id = conv_id or ""
        self._stop_requested = False
        self._stream_enabled = bool(stream_enabled)

    def request_stop(self):
        self._stop_requested = True
        try:
            if self.agent is not None and hasattr(self.agent, "request_stop"):
                self.agent.request_stop()
        except Exception:
            pass

    def run(self):
        try:
            self.activity.emit("Thinking")

            # Accumulate streamed tokens here so the GUI never needs
            # to call toPlainText() on a widget that may be deleted.
            self._streamed_text = ""

            def _on_token(tok):
                # Stream in every work mode.  Build runs used to hide tokens
                # here, which made long projects look frozen; source files are
                # still saved as durable artifacts by the agent.
                self._streamed_text += str(tok)
                # The "stream" setting: when off, tokens accumulate silently
                # and the full answer appears at once when finished.
                if self._stream_enabled:
                    self.token.emit(tok)

            result = self.agent.run_stream(
                self.request,
                on_token=_on_token,
                on_activity=self.activity.emit,
            )

            # Attach accumulated text so on_ai_finished can use it
            # directly without touching the streaming card widget.
            if isinstance(result, dict):
                if result.get("success") and not result.get("response"):
                    result = dict(result)
                    result["response"] = self._streamed_text
                self.finished.emit(result)
            else:
                self.finished.emit({
                    "success": True,
                    "response": self._streamed_text or str(result),
                })

        except Exception as exc:
            self.finished.emit({
                "success": False,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })


class ModelLibraryWorker(QThread):
    """Search the model catalogue off the UI thread."""

    results = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, query: str, *, gguf_only: bool = True,
                 uncensored_only: bool = False, page: int = 1,
                 category: str = "all", provider: str = "all") -> None:
        super().__init__()
        self.query = query
        self.gguf_only = gguf_only
        self.uncensored_only = uncensored_only
        self.page = page
        self.category = category
        self.provider = provider

    def run(self) -> None:
        try:
            from src.core.model_catalog import CatalogError, ModelCatalog

            payload = ModelCatalog().search(
                self.query,
                page=self.page,
                gguf_only=self.gguf_only,
                uncensored_only=self.uncensored_only,
                category=self.category,
                provider=self.provider,
            )
            self.results.emit(payload)
        except Exception as exc:
            message = getattr(exc, "message", str(exc))
            self.failed.emit(str(message))


class ModelDownloadWorker(QThread):
    """Download one model repository without blocking the desktop."""

    progress = pyqtSignal(object)
    completed = pyqtSignal(object)

    def __init__(self, model_id: str, *, token: str = "") -> None:
        super().__init__()
        self.model_id = model_id
        self.token = token
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            from src.core.model_download import download_model

            result = download_model(
                self.model_id,
                token=self.token,
                progress=self.progress.emit,
                cancel=self._cancel,
            )
            self.completed.emit(result)
        except Exception as exc:
            self.completed.emit({"success": False, "error": str(exc)})


class ModelInstallWorker(QThread):
    """Run the full Download & Use pipeline off the UI thread."""

    progress = pyqtSignal(object)
    completed = pyqtSignal(object)

    def __init__(self, model_id: str, *, role: str = "coding", token: str = "",
                 provider: str = "") -> None:
        super().__init__()
        self.model_id = model_id
        self.role = role
        self.token = token
        self.provider = provider
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            from src.core.model_install import install_and_use

            kwargs = {
                "role": self.role,
                "token": self.token,
                "progress": self.progress.emit,
                "cancel": self._cancel,
                "ready_timeout": 180.0,
            }
            if self.provider:
                kwargs["provider"] = self.provider
            result = install_and_use(self.model_id, **kwargs)
            self.completed.emit(result)
        except Exception as exc:
            self.completed.emit({"success": False, "stage": "internal", "error": str(exc)})


class ModelReconnectWorker(QThread):
    """Validate the saved model selection and reconnect off the UI thread."""

    completed = pyqtSignal(object)

    def run(self) -> None:
        try:
            from src.core.model_install import reconnect_selection

            result = reconnect_selection(ready_timeout=60.0)
            self.completed.emit(result)
        except Exception as exc:
            self.completed.emit({"success": False, "reconnected": False,
                                 "error": str(exc)})


class EvaluationWorker(QThread):
    """Run one local benchmark without modifying the visible conversation."""
    progress = pyqtSignal(str)
    finished = pyqtSignal(object)

    def __init__(self, source_agent, scenario):
        super().__init__()
        self.source_agent = source_agent
        self.scenario = dict(scenario)

    def run(self):
        try:
            from src.core.agent import Agent
            self.progress.emit(f"Running: {self.scenario.get('name', 'evaluation')}")
            # A fresh Ask-mode agent prevents the benchmark from changing the
            # current chat's task state, history, or project files.
            agent = Agent(
                self.source_agent.llm,
                project_id=self.source_agent.project_id,
                project_path=self.source_agent.project_path,
                mode="developer",
                max_tokens=self.source_agent.max_tokens,
                work_mode="Ask",
            )
            profile_id = str(self.scenario.get("profile", "balanced"))
            try:
                from src.core.operating_system import OperatingSystem
                profile = OperatingSystem.profile(profile_id)
                agent.model_profile = profile_id
                agent.max_tokens = int(profile["max_tokens"])
            except Exception:
                profile_id = "balanced"
            started = time.monotonic()
            result = agent.run_stream(str(self.scenario.get("request", "")))
            elapsed = round(time.monotonic() - started, 2)
            response = str(result.get("response", "")) if isinstance(result, dict) else ""
            plan = result.get("plan", []) if isinstance(result, dict) else []
            expected_tool = str(self.scenario.get("expected_tool", ""))
            expected_text = str(self.scenario.get("must_contain", ""))
            used_tools = [str(step.get("tool", "")) for step in plan if isinstance(step, dict)]
            text_ok = expected_text.casefold() in response.casefold() if expected_text else True
            tool_ok = expected_tool in used_tools if expected_tool else not used_tools
            passed = bool(result.get("success")) and text_ok and tool_ok
            perf = getattr(agent, "_last_perf", {}) or {}
            metrics = {
                "elapsed_s": elapsed,
                "ttft_s": perf.get("ttft_s"),
                "stream_chunks": perf.get("tokens"),
                "stream_chunks_per_s": perf.get("tok_s"),
                "tool_accuracy": tool_ok,
                "response_accuracy": text_ok,
                "profile": profile_id,
            }
            item = self.source_agent.evaluations.record(
                str(self.scenario.get("name", "Unnamed evaluation")),
                passed=passed, metrics=metrics,
                notes=(f"Expected tool: {expected_tool or 'none'}; used: "
                       f"{', '.join(used_tools) or 'none'}; response excerpt: {response[:300]}"),
            )
            self.finished.emit({"success": True, "passed": passed, "record": item,
                                "response": response, "plan": plan})
        except Exception as exc:
            self.finished.emit({"success": False, "error": str(exc)})


class Toast(QFrame):
    def __init__(self, parent, text, kind="normal", animated=True, duration_ms=4000):
        super().__init__(parent)

        self.setObjectName("Toast")
        if kind == "error":
            self.setStyleSheet("QFrame#Toast { border: 1px solid #e84e4e; }")
        elif kind == "success":
            self.setStyleSheet("QFrame#Toast { border: 1px solid #2ecc8a; }")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.Tool
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)

        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)

        self._animated = bool(animated)
        if self._animated:
            try:
                from PyQt6.QtWidgets import QGraphicsOpacityEffect
                from PyQt6.QtCore import QPropertyAnimation
                effect = QGraphicsOpacityEffect(self)
                self.setGraphicsEffect(effect)
                self._fade = QPropertyAnimation(effect, b"opacity", self)
                self._fade.setDuration(180)
                self._fade.setStartValue(0.0)
                self._fade.setEndValue(1.0)
            except Exception:
                self._animated = False

        QTimer.singleShot(max(int(duration_ms), 500), self.close)

    def showEvent(self, event):
        super().showEvent(event)
        try:
            if self._animated:
                self._fade.start()
        except Exception:
            pass


class ChatPopout(QMainWindow):
    """A conversation in its own window (second monitor friendly).

    Sends through the main window's pipeline for its conversation, so all
    routing, workers, and history stay in one place. Refreshes live via
    the main window's conversation_updated signal.
    """

    def __init__(self, main, conv_id):
        super().__init__(main)
        self._main = main
        self._conv_id = conv_id
        self.setWindowTitle("Talven Chat")
        self.resize(560, 700)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        self.title_label = QLabel("")
        self.title_label.setObjectName("ConversationTitle")
        root.addWidget(self.title_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("ChatScroll")
        self.content = QWidget()
        self.layout = QVBoxLayout(self.content)
        self.layout.setContentsMargins(12, 12, 12, 12)
        self.layout.setSpacing(10)
        self.scroll.setWidget(self.content)
        root.addWidget(self.scroll, 1)

        composer = QHBoxLayout()
        self.input = QTextEdit()
        self.input.setPlaceholderText("Message this chat…")
        self.input.setMaximumHeight(90)
        composer.addWidget(self.input, 1)
        send = QPushButton("➤")
        send.setObjectName("PrimaryButton")
        send.setFixedSize(44, 44)
        send.clicked.connect(self.send)
        composer.addWidget(send)
        root.addLayout(composer)

        try:
            main.conversation_updated.connect(self._on_updated)
        except Exception:
            pass
        try:
            main._fix_scroll_viewports(central)
        except Exception:
            pass
        self.refresh()

    def _conv(self):
        try:
            for conversation in self._main.conversations:
                if conversation.get("id") == self._conv_id:
                    return conversation
        except Exception:
            pass
        return None

    def refresh(self):
        conv = self._conv()
        if conv is None:
            self.title_label.setText("(deleted)")
            return
        self.setWindowTitle(f"Talven — {conv.get('title', 'Chat')}")
        self.title_label.setText(conv.get("title", "Chat"))
        while self.layout.count():
            item = self.layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        try:
            show_time = bool(self._main.settings.get("show_timestamps", False))
        except Exception:
            show_time = False
        for i, message in enumerate(conv.get("messages", [])):
            stamp = ""
            try:
                if show_time and message.get("timestamp"):
                    stamp = time.strftime(
                        "%H:%M", time.localtime(float(message["timestamp"])))
            except Exception:
                stamp = ""
            try:
                card = MessageCard(
                    message.get("role", "assistant"),
                    message.get("content", ""), msg_index=i,
                    show_time=show_time, timestamp=stamp)
                self.layout.addWidget(card)
            except Exception:
                pass
        self.layout.addStretch()
        try:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
        except Exception:
            pass

    def _on_updated(self, conv_id):
        if conv_id == self._conv_id:
            self.refresh()

    def send(self):
        text = self.input.toPlainText().strip()
        if not text:
            return
        try:
            main = self._main
            for conversation in main.conversations:
                if conversation.get("id") == self._conv_id:
                    main.active_conversation = conversation
                    break
            else:
                main.show_toast("This chat was deleted.", kind="error")
                return
            main.render_conversation()
            main.refresh_chat_list()
            main.input.setPlainText(text)
            self.input.clear()
            main.send_message()
        except Exception as exc:
            try:
                self._main.show_toast(f"Could not send: {exc}", kind="error")
            except Exception:
                pass

    def closeEvent(self, event):
        try:
            main = self._main
            if getattr(main, "_popouts", None) is not None:
                main._popouts.pop(self._conv_id, None)
        except Exception:
            pass
        super().closeEvent(event)


class ArtifactCard(QFrame):
    """Verified downloadable chat output with Preview/Open/Copy/Save As."""

    def __init__(self, artifact, *, store=None, parent=None):
        super().__init__(parent)
        self.setObjectName("ArtifactCard")
        self.artifact = dict(artifact) if isinstance(artifact, dict) else {}
        self.artifact_id = str(self.artifact.get("id") or "")
        from src.core.outputs import OutputStore
        self.store = store or OutputStore()
        self._verification = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_label = QLabel(str(self.artifact.get("name") or "output"))
        self.name_label.setObjectName("CardTitle")
        self.name_label.setWordWrap(True)
        self.name_label.setToolTip(str(self.artifact.get("path") or ""))
        top.addWidget(self.name_label, 1)
        kind = str(self.artifact.get("kind") or "file")
        self.kind_label = QLabel(kind.upper())
        self.kind_label.setObjectName("SmallLabel")
        top.addWidget(self.kind_label)
        outer.addLayout(top)

        self.meta_label = QLabel("Checking file...")
        self.meta_label.setObjectName("Muted")
        self.meta_label.setWordWrap(True)
        outer.addWidget(self.meta_label)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.preview_button = QPushButton("Preview")
        self.preview_button.setObjectName("CardAction")
        self.preview_button.setToolTip("Preview this output without changing it")
        self.preview_button.clicked.connect(self.preview)
        actions.addWidget(self.preview_button)
        self.open_button = QPushButton("Open")
        self.open_button.setObjectName("CardAction")
        self.open_button.setToolTip("Open the verified file with its default desktop app")
        self.open_button.clicked.connect(self.open_external)
        actions.addWidget(self.open_button)
        self.copy_button = QPushButton("Copy")
        self.copy_button.setObjectName("CardAction")
        self.copy_button.setToolTip("Copy the complete text of this output")
        self.copy_button.clicked.connect(self.copy_content)
        actions.addWidget(self.copy_button)
        actions.addStretch()
        self.save_button = QPushButton("Save As...")
        self.save_button.setObjectName("CardAction")
        self.save_button.setToolTip("Download this verified output to a destination you choose")
        self.save_button.clicked.connect(self.save_as)
        actions.addWidget(self.save_button)
        outer.addLayout(actions)
        self.refresh_verification()

    def refresh_verification(self):
        if not self.artifact_id:
            self._verification = {"ok": False, "error": "Output artifact has no id."}
        else:
            try:
                self._verification = self.store.refresh(self.artifact_id)
            except Exception as exc:
                self._verification = {"ok": False, "error": str(exc)}
        ok = bool(self._verification.get("ok"))
        size = int(self._verification.get("size") or self.artifact.get("size") or 0)
        if ok:
            self.meta_label.setText(
                f"Verified complete - {size:,} bytes - SHA-256 {str(self._verification.get('sha256', ''))[:12]}...")
        else:
            self.meta_label.setText(
                "Not downloadable: " + str(self._verification.get("error") or "verification failed"))
        for button in (self.open_button, self.copy_button, self.save_button, self.preview_button):
            button.setEnabled(ok)
        self.copy_button.setVisible(bool(self._verification.get("previewable")))
        return self._verification if ok else None

    def preview(self):
        check = self.refresh_verification()
        if not check:
            return
        result = self.store.preview(self.artifact_id)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Preview - {check.get('name', 'output')}")
        dialog.resize(720, 520)
        layout = QVBoxLayout(dialog)
        viewer = QTextEdit()
        viewer.setReadOnly(True)
        viewer.setObjectName("TerminalOutput")
        if result.get("binary"):
            viewer.setPlainText(str(result.get("note") or "Binary output. Use Open to view it."))
        else:
            viewer.setPlainText(str(result.get("text") or ""))
        layout.addWidget(viewer, 1)
        if result.get("note"):
            note = QLabel(str(result["note"]))
            note.setObjectName("Muted")
            layout.addWidget(note)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def open_external(self):
        check = self.refresh_verification()
        if not check:
            return
        try:
            from PyQt6.QtCore import QUrl
            from PyQt6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(check["path"])))
        except Exception as exc:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast(f"Could not open output: {exc}", kind="error")

    def copy_content(self):
        check = self.refresh_verification()
        if not check:
            return
        try:
            text = self.store.read_text(self.artifact_id)
            QApplication.clipboard().setText(text)
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast("Output copied to clipboard.")
        except Exception as exc:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast(f"Could not copy output: {exc}", kind="error")

    def save_as(self, destination=None):
        check = self.refresh_verification()
        if not check:
            return {"ok": False, "error": "Output is not verification-ready."}
        if destination is None:
            default_dir = ""
            try:
                from PyQt6.QtCore import QStandardPaths
                default_dir = QStandardPaths.writableLocation(
                    QStandardPaths.StandardLocation.DownloadLocation) or ""
            except Exception:
                default_dir = ""
            if not default_dir:
                default_dir = str(Path.home() / "Downloads")
            suggested = str(Path(default_dir) / str(check.get("name") or "output"))
            destination, _selected = QFileDialog.getSaveFileName(
                self, "Save output as", suggested)
            if not destination:
                return {"ok": False, "cancelled": True}
        result = self.store.save_as(self.artifact_id, destination)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            if result.get("ok"):
                parent.show_toast(f"Saved {result.get('name')} to {result.get('path')}.", kind="success")
            else:
                parent.show_toast(f"Could not save output: {result.get('error')}", kind="error")
        return result


class MessageCard(QFrame):
    """Chat message card with syntax highlighting, regenerate, branch, and rating."""

    regenerate_requested = pyqtSignal(int)
    branch_requested     = pyqtSignal(int)
    rating_submitted     = pyqtSignal(int, int)
    edit_requested       = pyqtSignal(int)

    def __init__(self, role, text="", parent=None, msg_index=0, show_time=False, timestamp="",
                 artifacts=None, conversation_id=""):
        super().__init__(parent)

        self.role = role
        self._stream_text = text
        self.msg_index = msg_index
        self.conversation_id = str(conversation_id or "")
        self._artifact_widgets = []

        self.setObjectName(
            "UserMessage" if role == "user" else "AssistantMessage"
        )

        # Outer layout with comfortable padding
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(8)

        # ── Name row ──────────────────────────────────────────────
        name_label = QLabel("You" if role == "user" else "Talven")
        name_label.setObjectName("MessageName")

        name_row = QHBoxLayout()
        name_row.addWidget(name_label)
        if show_time and timestamp:
            time_label = QLabel(str(timestamp))
            time_label.setObjectName("Muted")
            name_row.addWidget(time_label)
        name_row.addStretch()

        if role == "assistant":
            copy_code = QPushButton("Copy code")
            copy_code.setObjectName("CardAction")
            copy_code.setFixedHeight(22)
            copy_code.setToolTip("Copy all code blocks from this response")
            copy_code.clicked.connect(self.copy_code)
            name_row.addWidget(copy_code)
            copy_all = QPushButton("Copy")
            copy_all.setObjectName("CardAction")
            copy_all.setFixedHeight(22)
            copy_all.setToolTip("Copy the full response as plain text")
            copy_all.clicked.connect(self.copy_text)
            name_row.addWidget(copy_all)
            speak = QPushButton("🔊")
            speak.setObjectName("CardAction")
            speak.setFixedHeight(22)
            speak.setToolTip("Read this response aloud")
            speak.clicked.connect(self.speak)
            name_row.addWidget(speak)
            for btn_text, sig in [
                ("Retry",  lambda: self.regenerate_requested.emit(self.msg_index)),
                ("Branch", lambda: self.branch_requested.emit(self.msg_index)),
                ("+1",     lambda: self.rating_submitted.emit(self.msg_index, 1)),
                ("-1",     lambda: self.rating_submitted.emit(self.msg_index, -1)),
            ]:
                btn = QPushButton(btn_text)
                btn.setObjectName("CardAction")
                btn.setFixedHeight(22)
                btn.clicked.connect(sig)
                name_row.addWidget(btn)
        else:
            copy_all = QPushButton("Copy")
            copy_all.setObjectName("CardAction")
            copy_all.setFixedHeight(22)
            copy_all.setToolTip("Copy this message as plain text")
            copy_all.clicked.connect(self.copy_text)
            name_row.addWidget(copy_all)
            edit = QPushButton("Edit")
            edit.setObjectName("CardAction")
            edit.setFixedHeight(22)
            edit.setToolTip("Edit this message and continue from here")
            edit.clicked.connect(lambda: self.edit_requested.emit(self.msg_index))
            name_row.addWidget(edit)

        outer.addLayout(name_row)

        # ── Content browser ───────────────────────────────────────
        self.browser = QTextBrowser()
        self.browser.setOpenExternalLinks(True)
        self.browser.setReadOnly(True)
        self.browser.setObjectName("MessageText")
        self.browser.setFrameShape(QFrame.Shape.NoFrame)
        # Viewports paint the OS palette (white) by default; keep it
        # transparent so the message card background shows through.
        try:
            self.browser.viewport().setAutoFillBackground(False)
        except Exception:
            pass

        # Remove the scrollbar — the card itself will be tall enough
        self.browser.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.browser.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        # Size policy: expand horizontally, minimum vertically
        self.browser.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Minimum,
        )

        # Connect document size changes to height recalculation
        self.browser.document().documentLayout().documentSizeChanged.connect(
            self._update_height
        )

        if text:
            try:
                from src.gui.highlighter import markdown_to_html
                self.browser.setHtml(markdown_to_html(text))
            except Exception:
                self.browser.setMarkdown(text)

        outer.addWidget(self.browser)

        self.artifacts_container = QWidget()
        self._artifacts_layout = QVBoxLayout(self.artifacts_container)
        self._artifacts_layout.setContentsMargins(0, 4, 0, 0)
        self._artifacts_layout.setSpacing(6)
        self.artifacts_container.hide()
        outer.addWidget(self.artifacts_container)
        if artifacts:
            self.set_artifacts(artifacts)

    def set_artifacts(self, artifacts):
        """Show verified downloadable artifact cards instead of inline dumps."""
        while self._artifacts_layout.count():
            item = self._artifacts_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._artifact_widgets = []
        cards = []
        for artifact in artifacts or []:
            if not isinstance(artifact, dict):
                continue
            card = ArtifactCard(artifact, parent=self.artifacts_container)
            cards.append(card)
            self._artifact_widgets.append(card)
            self._artifacts_layout.addWidget(card)
        self.artifacts_container.setVisible(bool(cards))

    def _update_height(self, size):
        """Resize browser height to match document content exactly."""
        h = int(size.height())
        if h > 0:
            self.browser.setFixedHeight(h + 4)

    def set_text(self, text):
        self._stream_text = text
        try:
            from src.gui.highlighter import markdown_to_html
            self.browser.setHtml(markdown_to_html(text))
        except Exception:
            self.browser.setMarkdown(text)

    def copy_code(self):
        """Copy complete fenced code blocks without truncating them for display."""
        blocks = re.findall(r"```[^\n]*\n(.*?)```", self._stream_text, flags=re.DOTALL)
        text = "\n\n".join(blocks) if blocks else self._stream_text
        QApplication.clipboard().setText(text)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            parent.show_toast("Code copied to clipboard." if blocks else "Response copied to clipboard.")

    def copy_text(self):
        """Copy the whole message, independent of the rendered selection."""
        QApplication.clipboard().setText(self._stream_text)
        parent = self.window()
        if hasattr(parent, "show_toast"):
            parent.show_toast("Message copied to clipboard.")

    def speak(self):
        """Read this response aloud via Windows speech."""
        try:
            ok = speak_text(self._stream_text)
        except Exception:
            ok = False
        if not ok:
            parent = self.window()
            if hasattr(parent, "show_toast"):
                parent.show_toast("Speech is unavailable on this machine.", kind="error")


class TaskRunCard(QFrame):
    """Compact, Codex-style task surface: status first, details on demand."""
    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("TaskRunCard")
        outer = QVBoxLayout(self); outer.setContentsMargins(14, 12, 14, 12); outer.setSpacing(8)
        header = QHBoxLayout()
        self.title = QLabel(title[:120]); self.title.setObjectName("RunTitle"); header.addWidget(self.title, 1)
        self.status = QLabel("Starting"); self.status.setObjectName("RunStatus"); header.addWidget(self.status)
        self.toggle = QToolButton(); self.toggle.setText("Hide details"); self.toggle.setCheckable(True); self.toggle.toggled.connect(self._toggle); header.addWidget(self.toggle)
        outer.addLayout(header)
        self.tabs = QTabWidget()
        self.overview = QTextBrowser(); self.overview.setObjectName("MessageText")
        self.activity = QTextEdit(); self.activity.setReadOnly(True); self.activity.setObjectName("TerminalOutput")
        self.artifacts = QTextBrowser(); self.artifacts.setObjectName("MessageText")
        self.checks = QTextEdit(); self.checks.setReadOnly(True); self.checks.setObjectName("TerminalOutput")
        for view in (self.overview, self.activity, self.artifacts, self.checks):
            try:
                view.viewport().setAutoFillBackground(False)
            except Exception:
                pass
        self.tabs.addTab(self.overview, "Overview")
        self.tabs.addTab(self.activity, "Activity")
        self.tabs.addTab(self.artifacts, "Artifacts")
        self.tabs.addTab(self.checks, "Checks")
        outer.addWidget(self.tabs)
        self.overview.setHtml("<p><b>Mission created.</b> Talven is mapping the project before it changes anything.</p>")

    def _toggle(self, hidden: bool):
        self.tabs.setVisible(not hidden); self.toggle.setText("Show details" if hidden else "Hide details")

    def add_event(self, text: str):
        """Record a task-run event.

        NOTE: must NOT be named `event` — that overrides QFrame.event
        (Qt's event delivery) and crashes the app when Qt delivers any
        event before `self.activity` exists.
        """
        try:
            self.activity.append(str(text))
            self.status.setText(str(text)[:70])
        except RuntimeError:
            # Widget was deleted mid-run (e.g. conversation cleared).
            pass

    def finish(self, result: dict):
        if not result.get("success"):
            self.status.setText("Needs attention")
            self.overview.setHtml("<p><b>Mission stopped.</b> Open Activity for the recorded error and use the checkpoint to continue or repair it.</p>")
            self.checks.setPlainText(result.get("error", "Unknown error")); return
        artifacts = result.get("artifacts", [])
        changes = result.get("changes", [])
        tools = result.get("tool_results", [])
        completion = result.get("completion", {}) or {}
        complete = completion.get("state", "complete") == "complete"
        self.status.setText("Complete" if complete else "Needs attention")
        reason = str(completion.get("reason", "")).strip()
        heading = "Mission complete." if complete else "Run needs attention."
        detail = "Use the tabs to inspect actions, artifacts, and verification evidence."
        if reason:
            detail = f"<b>Reason:</b> {reason}<br>{detail}"
        self.overview.setHtml(f"<p><b>{heading}</b> {result.get('iterations', 0)} phases, {len(changes)} changed files, {len(artifacts)} saved artifacts.</p><p>{detail}</p>")
        self.artifacts.setHtml("<br>".join(f"• <b>{path}</b>" for path in artifacts) or "No saved code artifacts were recorded.")
        checks = []
        for item in tools:
            if item.get("tool") in {"test_runner", "linter", "terminal", "release_check", "project_health"}:
                outcome = item.get("result", {}); checks.append(f"$ {item.get('tool')}\n{outcome.get('output', outcome.get('error', str(outcome)))[:3000]}")
        self.checks.setPlainText("\n\n".join(checks) or "No verification command ran in this phase.")


class SettingsDialog(QDialog):
    changed = pyqtSignal(dict)

    def __init__(self, settings, parent=None):
        super().__init__(parent)

        self.settings = dict(settings)

        self.setWindowTitle("Talven Settings")
        self.resize(900, 650)

        root = QVBoxLayout(self)

        tabs = QTabWidget()
        root.addWidget(tabs)

        # General
        general = QWidget()
        form = QFormLayout(general)

        self.start_home = QCheckBox()
        self.start_home.setChecked(
            self.settings.get("start_home", True)
        )

        self.auto_title = QCheckBox()
        self.auto_title.setChecked(
            self.settings.get("auto_title", True)
        )

        form.addRow("Open on Home", self.start_home)
        form.addRow("Automatic chat titles", self.auto_title)

        self.confirm_bulk_delete = QCheckBox()
        self.confirm_bulk_delete.setChecked(
            self.settings.get("confirm_bulk_delete", True)
        )
        form.addRow("Confirm bulk delete", self.confirm_bulk_delete)

        self.toast_seconds = QSpinBox()
        self.toast_seconds.setRange(1, 10)
        self.toast_seconds.setValue(int(self.settings.get("toast_seconds", 4)))
        form.addRow("Toast duration (s)", self.toast_seconds)

        tabs.addTab(general, "General")

        # Appearance
        appearance = QWidget()
        af = QFormLayout(appearance)

        self.theme = QComboBox()
        self.theme.addItems([
            "Obsidian",
            "Graphite",
            "Midnight",
            "Light",
        ])
        self.theme.setCurrentText(
            self.settings.get("theme", "Obsidian")
        )

        self.accent = QComboBox()
        self.accent.addItems([
            "Electric Blue",
            "Violet",
            "Cyan",
            "Emerald",
            "Amber",
        ])
        self.accent.setCurrentText(
            self.settings.get("accent", "Electric Blue")
        )

        self.density = QComboBox()
        self.density.addItems([
            "Comfortable",
            "Compact",
            "Spacious",
        ])
        self.density.setCurrentText(
            self.settings.get("density", "Comfortable")
        )

        self.font_size = QSpinBox()
        self.font_size.setRange(10, 22)
        self.font_size.setValue(
            int(self.settings.get("font_size", 14))
        )

        self.animations = QCheckBox()
        self.animations.setChecked(
            self.settings.get("animations", True)
        )

        af.addRow("Theme", self.theme)
        af.addRow("Accent", self.accent)
        af.addRow("Density", self.density)
        af.addRow("Font size", self.font_size)
        af.addRow("Animations", self.animations)

        tabs.addTab(appearance, "Appearance")

        # Chat
        chat = QWidget()
        cf = QFormLayout(chat)

        self.show_timestamps = QCheckBox()
        self.show_timestamps.setChecked(
            self.settings.get("show_timestamps", False)
        )

        self.stream = QCheckBox()
        self.stream.setChecked(
            self.settings.get("stream", True)
        )

        self.enter_to_send = QCheckBox()
        self.enter_to_send.setChecked(
            self.settings.get("enter_to_send", False)
        )

        cf.addRow("Show timestamps", self.show_timestamps)
        cf.addRow("Stream responses", self.stream)
        cf.addRow("Enter sends message", self.enter_to_send)

        self.auto_read = QCheckBox()
        self.auto_read.setChecked(self.settings.get("auto_read", False))
        cf.addRow("Read replies aloud", self.auto_read)

        self.notify_background = QCheckBox()
        self.notify_background.setChecked(
            self.settings.get("notify_background", True)
        )
        notify_note = QLabel("Toast + sound when a background chat finishes while you work elsewhere.")
        notify_note.setObjectName("Muted"); notify_note.setWordWrap(True)
        cf.addRow("Background finish alerts", self.notify_background); cf.addRow("", notify_note)

        self.notify_system = QCheckBox()
        self.notify_system.setChecked(self.settings.get("notify_system", True))
        system_note = QLabel("Desktop notifications for finished tasks, questions that need you, and important errors — shown even when the window is hidden.")
        system_note.setObjectName("Muted"); system_note.setWordWrap(True)
        cf.addRow("Desktop notifications", self.notify_system); cf.addRow("", system_note)

        self.close_to_tray = QCheckBox()
        self.close_to_tray.setChecked(self.settings.get("close_to_tray", False))
        tray_note = QLabel("Off by default: closing the window exits Talven. When enabled, closing keeps Talven running in the notification area so background runs and the quick prompt keep working.")
        tray_note.setObjectName("Muted"); tray_note.setWordWrap(True)
        cf.addRow("Keep running when closed", self.close_to_tray); cf.addRow("", tray_note)

        self.keep_engine_running = QCheckBox()
        self.keep_engine_running.setChecked(
            bool(self.settings.get("keep_engine_running", False)))
        engine_note = QLabel(
            "Off by default: exiting Talven stops its local model server so no "
            "background engine remains. When enabled, exiting leaves the local "
            "model server running (it keeps using RAM/VRAM and its local port) "
            "so the next launch can start faster.")
        engine_note.setObjectName("Muted"); engine_note.setWordWrap(True)
        cf.addRow("Keep local model engine running", self.keep_engine_running)
        cf.addRow("", engine_note)

        tabs.addTab(chat, "Chat")

        # AI
        ai = QWidget()
        aif = QFormLayout(ai)

        self.model_repo_edit = QLineEdit()
        self.model_repo_edit.setText(
            self.settings.get("model_repo", MODEL_REPO)
        )
        self.model_repo_edit.setPlaceholderText("e.g. lmstudio-community/Qwen3-4B-GGUF:Q4_K_M")
        self.model_repo_edit.setToolTip(
            "HuggingFace model repo for llama-server --hf-repo\n"
            "Change this to switch models. Restart required."
        )

        self.server_host_edit = QLineEdit()
        self.server_host_edit.setText(
            self.settings.get("server_host", "127.0.0.1")
        )

        self.server_port_edit = QSpinBox()
        self.server_port_edit.setRange(1024, 65535)
        self.server_port_edit.setValue(
            int(self.settings.get("server_port", 8080))
        )

        self.ctx_size_edit = QSpinBox()
        self.ctx_size_edit.setRange(512, 32768)
        self.ctx_size_edit.setSingleStep(512)
        self.ctx_size_edit.setValue(
            int(self.settings.get("ctx_size", 2048))
        )

        self.threads_edit = QSpinBox()
        self.threads_edit.setRange(1, 32)
        self.threads_edit.setValue(
            int(self.settings.get("threads", 8))
        )

        self.temperature = QDoubleSpinBoxCompat()
        self.temperature.setValue(
            float(self.settings.get("temperature", 0.2))
        )

        self.response_max_tokens = QSpinBox()
        self.response_max_tokens.setRange(256, 16384)
        self.response_max_tokens.setSingleStep(256)
        self.response_max_tokens.setValue(int(self.settings.get("response_max_tokens", 768)))

        self.default_model_profile = QComboBox()
        self.default_model_profile.addItem("Quick chat", "quick")
        self.default_model_profile.addItem("Balanced local", "balanced")
        self.default_model_profile.addItem("Local coding", "coding")
        self.default_model_profile.addItem("Low-RAM", "low_ram")
        profile_index = self.default_model_profile.findData(self.settings.get("model_profile", "balanced"))
        self.default_model_profile.setCurrentIndex(max(profile_index, 0))
        self.default_model_profile.setToolTip(
            "Default local profile. Context and thread changes are applied after restarting the local server."
        )

        self.default_coding_workflow = QComboBox()
        self.default_coding_workflow.addItems(["Auto", "Sprint", "Project", "Mission"])
        self.default_coding_workflow.setCurrentText(self.settings.get("coding_workflow", "Auto"))
        self.default_coding_workflow.setToolTip(
            "Default coding workflow. Sprint implements bounded features immediately; "
            "Project inspects existing code; Mission enables long autonomous work."
        )

        model_note = QLabel("Restart Talven after changing model settings.")
        model_note.setObjectName("Muted")
        model_note.setWordWrap(True)

        aif.addRow("Model repo / path", self.model_repo_edit)
        aif.addRow("Server host", self.server_host_edit)
        aif.addRow("Server port", self.server_port_edit)
        aif.addRow("Context size (tokens)", self.ctx_size_edit)
        aif.addRow("CPU threads", self.threads_edit)
        aif.addRow("Temperature", self.temperature)
        aif.addRow("Max response tokens", self.response_max_tokens)
        aif.addRow("Default model profile", self.default_model_profile)
        aif.addRow("Default coding workflow", self.default_coding_workflow)

        cloud_label = QLabel("── Cloud Fallback (when local is offline) ──")
        cloud_label.setObjectName("Muted")
        aif.addRow("", cloud_label)

        self.cloud_provider = QComboBox()
        self.cloud_provider.addItems(["None", "OpenAI", "Anthropic"])
        self.cloud_provider.setCurrentText(self.settings.get("cloud_provider", "None"))

        self.cloud_api_key = QLineEdit()
        self.cloud_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.cloud_api_key.setText(self.settings.get("cloud_api_key", ""))
        self.cloud_api_key.setPlaceholderText("sk-... or ant-...")

        self.cloud_model_edit = QLineEdit()
        self.cloud_model_edit.setText(self.settings.get("cloud_model", ""))
        self.cloud_model_edit.setPlaceholderText("gpt-4o-mini / claude-3-haiku-...")

        aif.addRow("Cloud provider", self.cloud_provider)
        aif.addRow("API key", self.cloud_api_key)
        aif.addRow("Cloud model", self.cloud_model_edit)
        self.elite_workflow = QComboBox()
        self.elite_workflow.addItems(["Review", "Mission", "Architect", "Debugger", "Release"])
        self.elite_workflow.setCurrentText(self.settings.get("elite_workflow", "Review"))
        self.elite_workflow.setToolTip("The specialist behavior used after the private Elite command. Normal mode retains the full development toolset.")
        aif.addRow("Elite workflow", self.elite_workflow)
        aif.addRow("", model_note)

        tabs.addTab(ai, "AI")

        # Media
        media = QWidget()
        media_form = QFormLayout(media)
        media_help = QLabel("Configure optional image generation and local image understanding. Talven only contacts a vision service when you attach an image.")
        media_help.setObjectName("Muted"); media_help.setWordWrap(True)
        self.image_provider = QComboBox(); self.image_provider.addItems(["None", "Local diffusion / FLUX", "OpenAI Images"])
        self.image_provider.setCurrentText(self.settings.get("image_provider", "None"))
        self.image_endpoint = QLineEdit(); self.image_endpoint.setText(self.settings.get("image_endpoint", "")); self.image_endpoint.setPlaceholderText("http://127.0.0.1:7860 or provider endpoint")
        self.image_api_key = QLineEdit(); self.image_api_key.setEchoMode(QLineEdit.EchoMode.Password); self.image_api_key.setText(self.settings.get("image_api_key", "")); self.image_api_key.setPlaceholderText("Optional cloud API key")
        media_form.addRow("", media_help); media_form.addRow("Image provider", self.image_provider); media_form.addRow("Endpoint", self.image_endpoint); media_form.addRow("API key", self.image_api_key)
        self.vision_provider = QComboBox(); self.vision_provider.addItems(["None", "Local Moondream / llama.cpp"])
        self.vision_provider.setCurrentText(self.settings.get("vision_provider", "None"))
        self.vision_provider.setToolTip("Uses a local image-understanding model only for attached images; it never replaces the coding model.")
        self.vision_endpoint = QLineEdit(); self.vision_endpoint.setText(self.settings.get("vision_endpoint", "http://127.0.0.1:18420")); self.vision_endpoint.setPlaceholderText("http://127.0.0.1:18420")
        media_form.addRow("Vision companion", self.vision_provider); media_form.addRow("Vision endpoint", self.vision_endpoint)
        self.default_image_preset = QComboBox(); self.default_image_preset.addItems(["icon", "hero", "social", "sprite", "texture"])
        self.default_image_preset.setCurrentText(str(self.settings.get("default_image_preset", "icon")))
        media_form.addRow("Default preset", self.default_image_preset)
        tabs.addTab(media, "Media")

        # Memory
        memory = QWidget()
        mf = QFormLayout(memory)

        self.memory_enabled = QCheckBox()
        self.memory_enabled.setChecked(
            self.settings.get("memory_enabled", True)
        )

        mf.addRow("Persistent memory", self.memory_enabled)

        self.recall_limit = QSpinBox()
        self.recall_limit.setRange(1, 50)
        self.recall_limit.setValue(int(self.settings.get("recall_limit", 10)))
        mf.addRow("Recall search depth", self.recall_limit)

        tabs.addTab(memory, "Memory")

        # Projects
        projects = QWidget()
        pf = QFormLayout(projects)

        self.hide_technical = QCheckBox()
        self.hide_technical.setChecked(
            self.settings.get("hide_technical", True)
        )

        pf.addRow("Hide technical folders", self.hide_technical)

        self.max_tree_depth = QSpinBox()
        self.max_tree_depth.setRange(1, 8)
        self.max_tree_depth.setValue(int(self.settings.get("max_tree_depth", 4)))
        pf.addRow("Explorer depth", self.max_tree_depth)

        tabs.addTab(projects, "Projects")

        # Tools
        tools = QWidget()
        tf = QFormLayout(tools)

        self.allow_tools = QCheckBox()
        self.allow_tools.setChecked(
            self.settings.get("allow_tools", True)
        )

        self.chatbot_mode_setting = QCheckBox()
        self.chatbot_mode_setting.setChecked(
            self.settings.get("chatbot_mode", False)
        )

        tf.addRow("Enable Talven tools", self.allow_tools)
        tf.addRow("Default to Chatbot mode", self.chatbot_mode_setting)

        self.show_run_plan = QCheckBox()
        self.show_run_plan.setChecked(self.settings.get("show_run_plan", True))
        plan_note = QLabel("Before a Build run, show its editable steps, limits, and definition of done. Ask and Review remain immediate.")
        plan_note.setObjectName("Muted"); plan_note.setWordWrap(True)
        tf.addRow("Show Run Plan before Build", self.show_run_plan)
        tf.addRow("", plan_note)

        self.task_max_minutes = QSpinBox()
        self.task_max_minutes.setRange(1, 240)
        self.task_max_minutes.setValue(int(self.settings.get("task_max_minutes", 30)))
        self.task_max_tool_calls = QSpinBox()
        self.task_max_tool_calls.setRange(1, 100)
        self.task_max_tool_calls.setValue(int(self.settings.get("task_max_tool_calls", 12)))
        self.task_max_files = QSpinBox()
        self.task_max_files.setRange(1, 200)
        self.task_max_files.setValue(int(self.settings.get("task_max_files", 20)))
        tf.addRow("Default run time (minutes)", self.task_max_minutes)
        tf.addRow("Default tool-call limit", self.task_max_tool_calls)
        tf.addRow("Default file-change limit", self.task_max_files)

        self.desktop_operator_enabled = QCheckBox()
        self.desktop_operator_enabled.setChecked(self.settings.get("desktop_operator_enabled", True))
        desktop_note = QLabel("Lets Talven visibly control installed Windows apps using the mouse and keyboard. It will not automate terminals, credential prompts, or security apps. Restart Talven after changing this setting.")
        desktop_note.setObjectName("Muted"); desktop_note.setWordWrap(True)
        tf.addRow("Allow desktop app control", self.desktop_operator_enabled)
        tf.addRow("", desktop_note)

        self.autonomy_level = QComboBox()
        self.autonomy_level.addItems(["Read-only", "Balanced", "Full project"])
        self.autonomy_level.setCurrentText(self.settings.get("autonomy_level", "Full project"))
        autonomy_note = QLabel("A coarse permission preset. The Default work mode below is what the composer actually starts in; you can still change the mode per message.")
        autonomy_note.setObjectName("Muted"); autonomy_note.setWordWrap(True)
        tf.addRow("Default autonomy", self.autonomy_level); tf.addRow("", autonomy_note)

        self.default_work_mode = QComboBox()
        self.default_work_mode.addItems(["Ask", "Plan", "Build", "Review", "Uncensored"])
        saved_work_mode = self.settings.get("work_mode", "")
        if saved_work_mode not in {"Ask", "Plan", "Build", "Review", "Uncensored"}:
            saved_work_mode = {"Read-only": "Ask", "Balanced": "Plan", "Full project": "Build"}.get(
                self.settings.get("autonomy_level"), "Build")
        self.default_work_mode.setCurrentText(saved_work_mode)
        work_mode_note = QLabel(
            "Mode the composer starts in. Uncensored combines Ask, Plan, Build and Review with direct "
            "answers; it can write files and run commands only after you approve each full run.")
        work_mode_note.setObjectName("Muted"); work_mode_note.setWordWrap(True)
        tf.addRow("Default work mode", self.default_work_mode); tf.addRow("", work_mode_note)

        self.max_autonomous_phases = QSpinBox()
        self.max_autonomous_phases.setRange(1, 1000)
        self.max_autonomous_phases.setValue(int(self.settings.get("max_autonomous_phases", 360)))
        phase_note = QLabel("Maximum durable Build phases for one mission. Each phase saves its progress and can continue large architecture work without depending on one chat response.")
        phase_note.setObjectName("Muted"); phase_note.setWordWrap(True)
        tf.addRow("Autonomous phase budget", self.max_autonomous_phases); tf.addRow("", phase_note)

        self.max_bg_jobs = QSpinBox()
        self.max_bg_jobs.setRange(1, 10)
        self.max_bg_jobs.setValue(int(self.settings.get("max_bg_jobs", 5)))
        bg_note = QLabel("How many detached terminal jobs (servers, watchers, suites) may run at once.")
        bg_note.setObjectName("Muted"); bg_note.setWordWrap(True)
        tf.addRow("Max background jobs", self.max_bg_jobs); tf.addRow("", bg_note)

        tabs.addTab(tools, "Tools")

        # Shortcuts
        shortcuts = QWidget()
        sf = QFormLayout(shortcuts)

        sf.addRow(
            "New chat",
            QLabel("Ctrl + N")
        )
        sf.addRow(
            "Command palette",
            QLabel("Ctrl + K")
        )
        sf.addRow(
            "Settings",
            QLabel("Ctrl + ,")
        )
        sf.addRow(
            "Send",
            QLabel("Ctrl + Enter")
        )

        self.quick_prompt_shortcut = QLineEdit(
            str(self.settings.get("quick_prompt_shortcut", "Ctrl+Alt+Space")))
        self.quick_prompt_shortcut.setPlaceholderText("Ctrl+Alt+Space")
        self.quick_prompt_shortcut.setToolTip(
            "System-wide shortcut that opens the Quick prompt window from any application. "
            "Needs at least one modifier (Ctrl, Alt, Shift or Win).")
        sf.addRow("Quick prompt (global)", self.quick_prompt_shortcut)
        hotkey_note = QLabel(
            "A system-wide shortcut is registered with Windows. If another application "
            "already owns the combination, Talven says so and falls back to an in-app shortcut.")
        hotkey_note.setObjectName("Muted"); hotkey_note.setWordWrap(True)
        sf.addRow("", hotkey_note)

        tabs.addTab(shortcuts, "Shortcuts")

        # Advanced
        advanced = QWidget()
        xf = QFormLayout(advanced)

        self.debug = QCheckBox()
        self.debug.setChecked(
            self.settings.get("debug", False)
        )

        xf.addRow("Debug information", self.debug)

        self.run_budget_hours = QSpinBox()
        self.run_budget_hours.setRange(1, 72)
        self.run_budget_hours.setValue(int(self.settings.get("run_budget_hours", 5)))
        budget_note = QLabel("Maximum hours one autonomous Build run may work without you. Applies on next run.")
        budget_note.setObjectName("Muted"); budget_note.setWordWrap(True)
        xf.addRow("Run budget (hours)", self.run_budget_hours); xf.addRow("", budget_note)

        self.max_continuations = QSpinBox()
        self.max_continuations.setRange(1, 100)
        self.max_continuations.setValue(int(self.settings.get("max_continuations", 12)))
        xf.addRow("Max output continuations", self.max_continuations)

        self.stall_limit = QSpinBox()
        self.stall_limit.setRange(1, 20)
        self.stall_limit.setValue(int(self.settings.get("stall_limit", 4)))
        stall_note = QLabel("Stop a run after this many iterations with zero measurable progress (files written / tools used).")
        stall_note.setObjectName("Muted"); stall_note.setWordWrap(True)
        xf.addRow("Stall limit", self.stall_limit); xf.addRow("", stall_note)

        self.keep_backups = QSpinBox()
        self.keep_backups.setRange(1, 20)
        self.keep_backups.setValue(int(self.settings.get("keep_backups", 5)))
        xf.addRow("Backup versions kept", self.keep_backups)

        self.notify_sound = QCheckBox()
        self.notify_sound.setChecked(self.settings.get("notify_sound", True))
        xf.addRow("Notification sound", self.notify_sound)

        erase_note = QLabel("Deletes Talven's local conversations, memory, task history, playbooks, project briefs, settings, and audit records. It does not delete your projects, models, runtime, or the application.")
        erase_note.setObjectName("Muted"); erase_note.setWordWrap(True)
        erase = QPushButton("Remove all Talven data")
        erase.setObjectName("DangerButton")
        erase.clicked.connect(self.remove_all_data)
        xf.addRow("Local data", erase_note)
        xf.addRow("", erase)

        tabs.addTab(advanced, "Advanced")

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save |
            QDialogButtonBox.StandardButton.Cancel
        )

        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)

        root.addWidget(buttons)

    def save(self):
        self.settings.update({
            "start_home": self.start_home.isChecked(),
            "auto_title": self.auto_title.isChecked(),
            "confirm_bulk_delete": self.confirm_bulk_delete.isChecked(),
            "toast_seconds": self.toast_seconds.value(),
            "theme": self.theme.currentText(),
            "accent": self.accent.currentText(),
            "density": self.density.currentText(),
            "font_size": self.font_size.value(),
            "animations": self.animations.isChecked(),
            "show_timestamps": self.show_timestamps.isChecked(),
            "stream": self.stream.isChecked(),
            "enter_to_send": self.enter_to_send.isChecked(),
            "notify_background": self.notify_background.isChecked(),
            "notify_system": self.notify_system.isChecked(),
            "close_to_tray": self.close_to_tray.isChecked(),
            "keep_engine_running": self.keep_engine_running.isChecked(),
            "quick_prompt_shortcut": self.quick_prompt_shortcut.text().strip() or "Ctrl+Alt+Space",
            "auto_read": self.auto_read.isChecked(),
            "temperature": self.temperature.value(),
            "response_max_tokens": self.response_max_tokens.value(),
            "model_profile": self.default_model_profile.currentData() or "balanced",
            "coding_workflow": self.default_coding_workflow.currentText(),
            "model_repo": self.model_repo_edit.text().strip(),
            "server_host": self.server_host_edit.text().strip(),
            "server_port": self.server_port_edit.value(),
            "ctx_size": self.ctx_size_edit.value(),
            "threads": self.threads_edit.value(),
            "cloud_provider": self.cloud_provider.currentText(),
            "cloud_api_key": self.cloud_api_key.text().strip(),
            "cloud_model": self.cloud_model_edit.text().strip(),
            "elite_workflow": self.elite_workflow.currentText(),
            "image_provider": self.image_provider.currentText(),
            "image_endpoint": self.image_endpoint.text().strip(),
            "image_api_key": self.image_api_key.text().strip(),
            "vision_provider": self.vision_provider.currentText(),
            "vision_endpoint": self.vision_endpoint.text().strip(),
            "default_image_preset": self.default_image_preset.currentText(),
            "memory_enabled": self.memory_enabled.isChecked(),
            "recall_limit": self.recall_limit.value(),
            "hide_technical": self.hide_technical.isChecked(),
            "max_tree_depth": self.max_tree_depth.value(),
            "allow_tools": self.allow_tools.isChecked(),
            "show_run_plan": self.show_run_plan.isChecked(),
            "task_max_minutes": self.task_max_minutes.value(),
            "task_max_tool_calls": self.task_max_tool_calls.value(),
            "task_max_files": self.task_max_files.value(),
            "chatbot_mode": self.chatbot_mode_setting.isChecked(),
            "desktop_operator_enabled": self.desktop_operator_enabled.isChecked(),
            "autonomy_level": self.autonomy_level.currentText(),
            "work_mode": self.default_work_mode.currentText(),
            "max_autonomous_phases": self.max_autonomous_phases.value(),
            "max_bg_jobs": self.max_bg_jobs.value(),
            "run_budget_hours": self.run_budget_hours.value(),
            "max_continuations": self.max_continuations.value(),
            "stall_limit": self.stall_limit.value(),
            "keep_backups": self.keep_backups.value(),
            "notify_sound": self.notify_sound.isChecked(),
            "debug": self.debug.isChecked(),
        })

        write_json(SETTINGS_FILE, self.settings)
        self.changed.emit(self.settings)
        self.accept()

    def remove_all_data(self):
        first = QMessageBox.warning(
            self, "Remove all Talven data?",
            "This permanently removes Talven's local chats, memories, settings, task history, playbooks, project briefs, and audit history. Your projects and models are not affected.",
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if first != QMessageBox.StandardButton.Yes:
            return
        phrase, ok = QInputDialog.getText(self, "Final confirmation", "Type ERASE TALVEN DATA to continue:")
        if not ok or phrase.strip() != "ERASE TALVEN DATA":
            QMessageBox.information(self, "Data kept", "Talven data was not removed.")
            return
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            from src.core.user_data import erase_talven_state
            result = erase_talven_state(DATA)
            if result["errors"]:
                QMessageBox.critical(
                    self, "Some data could not be removed",
                    "Talven removed what it could, but these items were locked:\n\n" + "\n".join(result["errors"]),
                )
                return
            # Reset in-memory state immediately so the wipe is visible even
            # before the restart — then quit for real, not just close.
            try:
                parent = self.parent()
                if parent is not None and hasattr(parent, "conversations"):
                    parent.conversations = []
                    parent.memory = []
                    try:
                        parent.refresh_all()
                    except Exception:
                        pass
            except Exception:
                pass
            preserved = "\n\nPreserved: data\\projects (project content is never treated as Talven application data)." if result["skipped"] else ""
            QMessageBox.information(self, "Talven data removed", "Talven's local data was removed. Talven will now close; reopen it to start fresh." + preserved)
            try:
                from PyQt6.QtWidgets import QApplication
                QApplication.instance().quit()
            except Exception:
                pass
            try:
                if self.parent():
                    self.parent().close()
                else:
                    self.close()
            except Exception:
                pass
        except OSError as exc:
            QMessageBox.critical(self, "Could not remove data", str(exc))


class QDoubleSpinBoxCompat(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setSingleStep(1)

    def value(self):
        return super().value() / 10.0

    def setValue(self, value):
        super().setValue(int(float(value) * 10))


class TalvenWindow(QMainWindow):
    # Emitted whenever a conversation's transcript changes (any chat,
    # foreground or background) so pop-out windows stay live.
    conversation_updated = pyqtSignal(str)

    def __init__(self):
        super().__init__()

        self.settings = read_json(
            SETTINGS_FILE,
            {
                "theme": "Obsidian",
                "accent": "Electric Blue",
                "density": "Comfortable",
                "font_size": 14,
                "animations": True,
                "start_home": True,
                "auto_title": True,
                "stream": True,
                "memory_enabled": True,
                "hide_technical": True,
                "allow_tools": True,
                "temperature": 0.2,
                "chatbot_mode": False,
                "enter_to_send": True,
                "close_to_tray": False,
                "tray_enabled": False,
                "keep_engine_running": False,
            },
        )
        # Regenerate a missing settings file (e.g. after "remove all data")
        # and backfill new keys, so required-file checks never fail on a
        # healthy install and new settings always have values.
        try:
            if not isinstance(self.settings, dict):
                self.settings = {}
            _defaults = {
                "theme": "Obsidian", "accent": "Electric Blue",
                "density": "Comfortable", "font_size": 14,
                "animations": True, "start_home": True, "auto_title": True,
                "stream": True, "memory_enabled": True, "hide_technical": True,
                "allow_tools": True, "temperature": 0.2, "chatbot_mode": False,
                "show_run_plan": True,
                "task_max_minutes": 30, "task_max_tool_calls": 12, "task_max_files": 20,
                "enter_to_send": True, "auto_read": False, "work_mode": "Build",
                "project_path": str(ROOT), "show_timestamps": False,
                "response_max_tokens": 768,
                "model_repo": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF:q5_k_m",
                "server_host": "127.0.0.1", "server_port": 8081,
                "ctx_size": 2048, "threads": 8,
                "cloud_provider": "None", "cloud_api_key": "", "cloud_model": "",
                "elite_workflow": "Review",
                "image_provider": "None", "image_endpoint": "", "image_api_key": "",
                "vision_provider": "None", "vision_endpoint": "http://127.0.0.1:18420",
                "desktop_operator_enabled": True, "autonomy_level": "Full project",
                "max_autonomous_phases": 360, "run_budget_hours": 5,
                "max_continuations": 12, "stall_limit": 4, "keep_backups": 5,
                "notify_sound": True, "notify_system": True,
                "confirm_bulk_delete": True,
                "toast_seconds": 4, "notify_background": True,
                "close_to_tray": False, "tray_enabled": False,
                "keep_engine_running": False,
                "quick_prompt_shortcut": "Ctrl+Alt+Space",
                "default_image_preset": "icon", "recall_limit": 10,
                "max_tree_depth": 4, "max_bg_jobs": 5, "debug": False,
            }
            changed = False
            for key, value in _defaults.items():
                if key not in self.settings:
                    self.settings[key] = value
                    changed = True
            if changed or not SETTINGS_FILE.exists():
                write_json(SETTINGS_FILE, self.settings)
        except Exception:
            pass

        self.conversations = _load_conversations(CONVERSATIONS_FILE)

        self.memory = _load_memory(MEMORY_FILE)

        # Restart survival: if the previous session did not shut down
        # cleanly, the startup briefing will report interrupted work.
        self._unclean_shutdown = False
        try:
            flag_path = DATA / "session.flag"
            if flag_path.exists():
                try:
                    import json as _json
                    flag = _json.loads(flag_path.read_text(encoding="utf-8"))
                    self._unclean_shutdown = not bool(flag.get("clean_shutdown", True))
                except Exception:
                    self._unclean_shutdown = True
            flag_path.write_text('{"clean_shutdown": false}', encoding="utf-8")
        except Exception:
            pass

        self.active_conversation = None
        self.current_worker = None
        self.current_assistant_card = None
        self.current_run_card = None
        # Parallel chats: every live run is tracked by conversation id so
        # the user can switch chats (or start new ones) mid-generation.
        # current_* mirror the ACTIVE conversation for the timer/stop/composer.
        self.workers: dict = {}
        self._agents: dict = {}
        self._popouts: dict = {}
        self.server_worker = None
        self.agent = None
        self.provider = None
        self.pending_attachments: list[str] = []
        self._server_retries = 0
        self._cloud_fallback = False
        # Structured activity log for the command-center Activity page:
        # [{ts, category, text}]. The legacy activity_list widget is
        # still fed so nothing that reads it breaks.
        self._activity_log: list[dict] = []
        self._activity_filter = "All"
        self._activity_search = ""
        self._tasks_filter = "All"
        self._health_cache: dict | None = None
        self._health_cache_ts: float = 0.0

        self.project_path = Path(
            self.settings.get(
                "project_path",
                str(ROOT)
            )
        )

        self.setWindowTitle("Talven")
        self.setMinimumSize(1180, 760)
        self.resize(1440, 900)

        if ICON.exists():
            self.setWindowIcon(QIcon(str(ICON)))

        self.build_ui()
        self.apply_theme()
        self.install_shortcuts()
        self.refresh_all()

        # The notification area and the system-wide quick prompt are optional;
        # both degrade to no-ops when the platform cannot provide them.
        self.tray = None
        self._hotkey = None
        self.quick_popup = None
        self._quitting = False
        self._exit_decision = None
        self._exit_finalized = False
        self._exit_report = {}
        self._waiting_for_exit = False
        self._exit_wait_started = 0.0
        self._exit_wait_timer = None
        self._saved_drafts = {}
        try:
            from src.core.lifecycle import LifecycleManager
            self.lifecycle = LifecycleManager(DATA)
            self.lifecycle.acquire_lock()
            drafts = read_json(DATA / "drafts.json", {})
            self._saved_drafts = drafts if isinstance(drafts, dict) else {}
        except Exception:
            self.lifecycle = None
        try:
            from src.gui.tray import TrayController

            if (self.settings.get("close_to_tray", False)
                    or self.settings.get("tray_enabled", False)):
                self.tray = TrayController(self)
                if not self.tray.setup(self.windowIcon()):
                    self.tray = None
        except Exception:
            self.tray = None
        self._setup_global_hotkey()
        # Restore chatbot mode toggle state
        if self.settings.get("chatbot_mode", False):
            self.mode_button.setChecked(True)
            self.mode_button.setText("Chat")

        # Heartbeat: if the local server dies mid-session,
        # restart it and rebuild the agent automatically.
        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(30_000)
        self._heartbeat.timeout.connect(self._check_server_heartbeat)
        self._heartbeat.start()

        # Working indicator: while a run is active the activity label shows
        # the live phase plus elapsed seconds, like a running command.
        self._run_started = 0.0
        self._activity_base = "Idle"
        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._tick_elapsed)

        # Runtime telemetry is intentionally slower than token rendering. It
        # remains useful when idle and has negligible UI/process overhead.
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setInterval(5_000)
        self._telemetry_timer.timeout.connect(self._refresh_runtime_telemetry)
        self._telemetry_timer.start()

        # Chores: scheduled + file-triggered autonomous work, every 30s.
        self._chores_timer = QTimer(self)
        self._chores_timer.setInterval(30_000)
        self._chores_timer.timeout.connect(self._tick_chores)
        self._chores_timer.start()

        # "Open on Home" setting: start on Chat instead when disabled.
        try:
            if not self.settings.get("start_home", True):
                QTimer.singleShot(0, lambda: self.navigate(1))
        except Exception:
            pass

        # Qt's offscreen platform is used for deterministic GUI tests. Those
        # windows inject mock agents and must never trigger a real first-run
        # model download/load simply because their event loop is pumped.
        # Normal desktop launches retain automatic Coding-role startup.
        if os.environ.get("QT_QPA_PLATFORM", "").casefold() != "offscreen":
            QTimer.singleShot(200, self.start_ai)
            QTimer.singleShot(1_500, self.reconnect_saved_model)

    def _try_cloud_fallback(self) -> bool:
        """Complete the Cloud Fallback feature: when the local server is
        down and a cloud provider is configured, keep working through it
        instead of going offline."""
        try:
            provider_name = str(self.settings.get("cloud_provider", "None"))
            api_key = str(self.settings.get("cloud_api_key", ""))
            model = str(self.settings.get("cloud_model", ""))
            if provider_name == "None" or not api_key:
                return False
            from src.llm.cloud_provider import CloudLLMProvider
            provider = CloudLLMProvider(provider=provider_name.lower(),
                                        api_key=api_key, model=model)
            if not provider.is_available():
                self.log_activity(
                    f"Cloud fallback ({provider_name}) unreachable — staying offline.")
                return False
            self.provider = provider
            _mode = "chatbot" if self.settings.get("chatbot_mode", False) else "developer"
            self.agent = build_agent(self.provider, self.project_path, _mode, self.settings)
            self._agents = {}
            try:
                active_id = (self.active_conversation or {}).get("id", "")
                if active_id:
                    self._agents[active_id] = self.agent
            except Exception:
                pass
            self._cloud_fallback = True
            self.ai_status.setText("Cloud fallback")
            self.ai_status.setProperty("ready", True)
            self.inspector_ai.setText(f"Cloud: {provider_name}")
            self.sidebar_model_status.setText(f"Cloud {provider_name} ({provider.model})")
            self.home_ai_card.value_label.setText("CLOUD")
            self.status.showMessage(f"Using cloud fallback: {provider_name}")
            self.log_activity(
                f"Local server offline — cloud fallback active ({provider_name} / {provider.model}).")
            self.refresh_style(self.ai_status)
            try:
                self._refresh_chat_context()
            except Exception:
                pass
            return True
        except Exception as exc:
            self.log_activity(f"Cloud fallback failed: {exc}")
            return False

    def _check_server_heartbeat(self):
        if self.agent is None and not self._agents:
            return  # startup path handles its own retries
        if self.workers:
            return  # runs in flight; never disturb the server mid-generation
        if getattr(self, "_cloud_fallback", False):
            # On cloud fallback: switch back only when local recovers.
            try:
                if api_healthy():
                    self.log_activity("Local server recovered — leaving cloud fallback.")
                    self._cloud_fallback = False
                    self.agent = None
                    self._agents = {}
                    self._server_retries = 0
                    self.start_ai()
            except Exception:
                pass
            return
        if api_healthy():
            return
        self.log_activity("Local AI server heartbeat failed — restarting...")
        self.agent = None
        self._agents = {}
        self._server_retries = 0
        self.start_ai()

    EXIT_WAIT_LIMIT_S = 120.0

    def _active_exit_work(self):
        """Return labels for live chat runs, model downloads, or server starts."""
        labels = []
        for cid, worker in list(getattr(self, "workers", {}).items()):
            try:
                if worker is not None and worker.isRunning():
                    labels.append(f"chat run ({cid})")
            except Exception:
                pass
        for attr in ("_model_download_worker", "server_worker"):
            worker = getattr(self, attr, None)
            try:
                if worker is not None and worker.isRunning():
                    labels.append(attr.lstrip("_").replace("_", " "))
            except Exception:
                pass
        return labels

    @staticmethod
    def _stop_worker_bounded(worker, timeout_ms=3500):
        """Request stop/cancel and wait a bounded time for one worker."""
        if worker is None:
            return True
        try:
            running = worker.isRunning()
        except Exception:
            running = False
        if not running:
            return True
        for method_name in ("cancel", "request_stop"):
            method = getattr(worker, method_name, None)
            if callable(method):
                try:
                    method()
                except Exception:
                    pass
        try:
            if hasattr(worker, "wait"):
                worker.wait(int(timeout_ms))
        except Exception:
            pass
        try:
            return not worker.isRunning()
        except Exception:
            return True

    def _ask_exit_decision(self, active):
        """Active work exists: let the user wait, stop, checkpoint, or cancel."""
        from PyQt6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setWindowTitle("Talven is still working")
        box.setIcon(QMessageBox.Icon.Question)
        box.setText("Talven still has active work: " + ", ".join(active[:4]))
        box.setInformativeText(
            "Choose how to exit. Active work is never discarded silently.")
        wait_btn = box.addButton("Wait for completion",
                                 QMessageBox.ButtonRole.AcceptRole)
        stop_btn = box.addButton("Stop now",
                                 QMessageBox.ButtonRole.DestructiveRole)
        checkpoint_btn = box.addButton("Checkpoint && Exit",
                                       QMessageBox.ButtonRole.ActionRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(wait_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is wait_btn:
            return "wait"
        if clicked is stop_btn:
            return "stop"
        if clicked is checkpoint_btn:
            return "checkpoint"
        return "cancel"

    def _checkpoint_exit_work(self):
        """Save resumable partial state for every live run before stopping it."""
        saved = []
        try:
            from src.core.task_checkpoint import TaskCheckpointStore
            checkpoints = TaskCheckpointStore()
        except Exception:
            checkpoints = None
        for cid, worker in list(getattr(self, "workers", {}).items()):
            try:
                if worker is None or not worker.isRunning():
                    continue
            except Exception:
                continue
            conversation = next(
                (c for c in self.conversations if c.get("id") == cid), None)
            partial = str(getattr(worker, "_streamed_text", "") or "")
            title = "Interrupted chat run"
            try:
                messages = (conversation or {}).get("messages", [])
                for message in reversed(messages):
                    if message.get("role") == "user":
                        title = str(message.get("content", ""))[:80] or title
                        break
            except Exception:
                pass
            if partial and conversation is not None:
                try:
                    last = conversation.get("messages", [])[-1] if conversation.get("messages") else {}
                    if not (last.get("role") == "assistant"
                            and last.get("content") == partial):
                        conversation.setdefault("messages", []).append({
                            "role": "assistant",
                            "content": partial,
                            "timestamp": time.time(),
                            "interrupted": True,
                            "checkpointed_at_exit": True,
                        })
                        conversation["updated"] = time.time()
                except Exception:
                    pass
            checkpoint_id = ""
            try:
                if checkpoints is not None:
                    item = checkpoints.start(
                        title=title, project_path=str(self.project_path),
                        conversation_id=cid)
                    checkpoints.update(
                        item["id"], status="active",
                        next_step="Resume from the partial response saved on exit.",
                        changed_files=[], error="")
                    checkpoint_id = item["id"]
            except Exception:
                pass
            saved.append({"conversation_id": cid, "checkpoint_id": checkpoint_id,
                          "partial": partial[:4000]})
        for cid, worker in list(getattr(self, "workers", {}).items()):
            if not worker or not getattr(worker, "isRunning", lambda: False)():
                continue
            partial = str(getattr(worker, "_streamed_text", "") or "")
            try:
                from src.core.session_state import SessionState
                state = SessionState.for_conversation(str(cid))
                if partial:
                    state.set_partial(partial, autosave=True)
                else:
                    state.add_event("Checkpointed while active at Talven exit.",
                                    phase="exit_checkpoint", autosave=True)
                state.save()
            except Exception:
                pass
        try:
            import json as _json
            (DATA / "active_work.json").write_text(
                _json.dumps({"saved_at": time.time(), "items": saved}, indent=2),
                encoding="utf-8")
        except Exception:
            pass
        return saved

    def _shutdown_owned_models(self):
        """Stop every local model process Talven's engine owns."""
        if bool(self.settings.get("keep_engine_running", False)):
            return {"ok": True, "kept": True,
                    "note": "keep_engine_running is enabled; model server left running."}
        try:
            if self.lifecycle is not None:
                try:
                    if Path(self.lifecycle.data_dir).resolve() != (ROOT / "data").resolve():
                        return {"ok": True, "skipped": "isolated data directory"}
                except Exception:
                    pass
            from src.core.talven_engine import TalvenEngineClient
            engine = TalvenEngineClient()
            if not engine.available:
                return {"ok": True, "skipped": "engine binary unavailable"}
            status = engine.status(timeout=4) or {}
            state = status.get("state") if isinstance(status, dict) else {}
            server_exe = ROOT / "runtime" / "llama" / "llama-server.exe"
            for model in (state or {}).get("models", []) or []:
                try:
                    pid = int(model.get("pid") or 0)
                except (TypeError, ValueError):
                    pid = 0
                if pid > 0 and self.lifecycle is not None:
                    try:
                        self.lifecycle.register_process(
                            pid, kind="model", executable=str(server_exe),
                            name="llama-server.exe")
                    except Exception:
                        pass
            result = engine.stop_all(timeout=12)
            return result if isinstance(result, dict) else {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _finalize_exit(self, choice="stop"):
        """Bounded full exit: save state, stop workers, engine, and owned processes."""
        if getattr(self, "_exit_finalized", False):
            return getattr(self, "_exit_report", {})
        self._exit_finalized = True
        self._quitting = True
        started = time.monotonic()
        report = {"choice": choice, "started_at": time.time()}
        for timer_name in ("_heartbeat", "_elapsed_timer", "_exit_wait_timer"):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        self._waiting_for_exit = False
        try:
            if self._hotkey is not None:
                self._hotkey.unregister()
        except Exception:
            pass
        try:
            if getattr(self, "quick_popup", None) is not None:
                self.quick_popup.hide()
        except Exception:
            pass
        try:
            if self.tray is not None and self.tray.icon is not None:
                self.tray.icon.hide()
        except Exception:
            pass

        if choice == "checkpoint":
            try:
                report["checkpointed"] = self._checkpoint_exit_work()
            except Exception as exc:
                report["checkpoint_error"] = str(exc)

        workers = []
        seen = set()
        for worker in (list(getattr(self, "workers", {}).values())
                       + [getattr(self, "_model_download_worker", None),
                          getattr(self, "server_worker", None)]):
            if worker is None or id(worker) in seen:
                continue
            seen.add(id(worker))
            workers.append(worker)
        stopped, unresolved = [], []
        for worker in workers:
            try:
                if not worker.isRunning():
                    continue
            except Exception:
                continue
            ok = self._stop_worker_bounded(worker, 3500)
            (stopped if ok else unresolved).append(type(worker).__name__)
        report["workers_stopped"] = stopped
        report["workers_unresolved"] = unresolved

        # Persist conversations, memory, and any composer draft.
        try:
            active_id = (self.active_conversation or {}).get("id", "") or "new"
            draft = ""
            try:
                draft = self.input.toPlainText()
            except Exception:
                pass
            drafts = dict(getattr(self, "_saved_drafts", {}) or {})
            if draft.strip():
                drafts[str(active_id)] = draft
            write_json(DATA / "drafts.json", drafts)
        except Exception:
            pass
        try:
            write_json(CONVERSATIONS_FILE, self.conversations)
        except Exception:
            pass
        try:
            write_json(MEMORY_FILE, self.memory)
        except Exception:
            pass

        report["engine"] = self._shutdown_owned_models()
        keep = {"model"} if bool(self.settings.get("keep_engine_running", False)) else set()
        if self.lifecycle is not None:
            try:
                report["lifecycle"] = self.lifecycle.shutdown(
                    keep_kinds=keep, worker_timeout=1.0, process_grace=2.0)
            except Exception as exc:
                report["lifecycle_error"] = str(exc)
        else:
            report["lifecycle"] = {"ok": True, "skipped": True}
        report["unresolved_workers"] = unresolved
        report["elapsed_s"] = round(time.monotonic() - started, 3)
        try:
            (DATA / "session.flag").write_text(
                json.dumps({"clean_shutdown": True,
                            "exited_at": time.time(),
                            "unresolved_workers": unresolved}),
                encoding="utf-8")
        except Exception:
            pass
        self._exit_report = report
        return report

    def _start_exit_wait(self) -> bool:
        if getattr(self, "_waiting_for_exit", False):
            return True
        if not self._active_exit_work():
            return False
        self._waiting_for_exit = True
        self._exit_wait_started = time.monotonic()
        if self._exit_wait_timer is None:
            self._exit_wait_timer = QTimer(self)
            self._exit_wait_timer.setInterval(250)
            self._exit_wait_timer.timeout.connect(self._poll_exit_wait)
        self._exit_wait_timer.start()
        try:
            self.show_toast(
                "Talven will exit when the active work finishes. "
                "Close again to choose Stop or Checkpoint.")
        except Exception:
            pass
        return True

    def _poll_exit_wait(self):
        if not self._active_exit_work():
            try:
                self._exit_wait_timer.stop()
            except Exception:
                pass
            self._waiting_for_exit = False
            self._exit_decision = None
            self._quitting = False
            self.close()
            return
        if time.monotonic() - self._exit_wait_started > self.EXIT_WAIT_LIMIT_S:
            try:
                self._exit_wait_timer.stop()
            except Exception:
                pass
            self._waiting_for_exit = False
            try:
                self.show_toast(
                    "Active work is still running after waiting. Close again to "
                    "Stop or Checkpoint.", kind="warning")
            except Exception:
                pass

    def closeEvent(self, event):
        """Default close fully exits Talven; tray mode is explicit opt-in."""
        if getattr(self, "_quitting", False):
            self._finalize_exit(getattr(self, "_exit_decision", None) or "stop")
            self._exit_decision = None
        else:
            tray_mode = (getattr(self, "tray", None) is not None
                         and getattr(self.tray, "available", False)
                         and bool(self.settings.get("close_to_tray", False)))
            if tray_mode:
                # Explicit opt-in only: minimize to the notification area.
                try:
                    event.ignore()
                    self.hide()
                    self.tray.notify(
                        "Talven is still running. Choose Exit Talven from the "
                        "tray menu to quit fully.", title="Talven")
                    return
                except Exception:
                    pass
            active = self._active_exit_work()
            decision = getattr(self, "_exit_decision", None)
            if active and decision is None:
                if getattr(self, "_waiting_for_exit", False):
                    try:
                        self._exit_wait_timer.stop()
                    except Exception:
                        pass
                    self._waiting_for_exit = False
                if getattr(self, "_suppress_exit_prompt", False):
                    decision = "stop"
                else:
                    decision = self._ask_exit_decision(active)
                if decision == "cancel":
                    event.ignore()
                    return
                if decision == "wait":
                    if self._start_exit_wait():
                        event.ignore()
                        return
                    decision = "stop"
                self._exit_decision = None
            elif decision:
                self._exit_decision = None
            final_choice = decision or "stop"
            self._finalize_exit(final_choice)
        try:
            event.accept()
            super().closeEvent(event)
        except Exception:
            pass

    def _restore_draft_for_active(self):
        """Restore a saved draft only when the composer is empty."""
        try:
            if self.input.toPlainText().strip():
                return
            drafts = getattr(self, "_saved_drafts", {}) or {}
            key = "new" if not self.active_conversation else str(
                self.active_conversation.get("id", "new"))
            text = str(drafts.get(key, "") or "")
            if text:
                self.input.setPlainText(text)
        except Exception:
            pass

    def _startup_briefing(self) -> None:
        """Know what happened around you: unclean shutdowns, interrupted
        checkpoints/sessions/goals, and where to resume them."""
        try:
            if getattr(self, "_unclean_shutdown", False):
                self.log_activity(
                    "Recovered from an unclean shutdown — checking for interrupted work.")
        except Exception:
            pass
        try:
            from src.core.recovery import find_interrupted
            from src.core.task_checkpoint import TaskCheckpointStore
            from src.core.session_state import SessionState
            from src.core.task_manager import TaskManager
            interrupted = find_interrupted(
                TaskCheckpointStore(), SessionState.load(), TaskManager())
            waiting = [c for c in interrupted.get("checkpoints", [])
                       if c.get("status") == "active"]
            failed = [c for c in interrupted.get("checkpoints", [])
                      if c.get("status") == "failed"]
            if waiting:
                self.log_activity(
                    f"Resume available: {len(waiting)} interrupted checkpoint(s). "
                    + "; ".join(f"{c.get('title', '')} — {c.get('next_step', '')}"[:120]
                                for c in waiting[:3]))
            if failed:
                self.log_activity(
                    f"{len(failed)} failed checkpoint(s) available for repair in Tasks.")
            session_task = interrupted.get("session_task")
            if session_task:
                self.log_activity(
                    f"Unfinished session task: {str(session_task.get('task', ''))[:100]} "
                    f"(iteration {session_task.get('iteration', 0)}).")
            goals = interrupted.get("active_goals", [])
            if goals:
                self.log_activity(
                    f"{len(goals)} active mission goal(s): "
                    + "; ".join(g.get("title", "")[:80] for g in goals[:3]))
            resumable = len(waiting) + len(failed) + (1 if session_task else 0)
            if resumable:
                self.show_toast(
                    f"{resumable} interrupted item(s) — open Tasks to resume.")
            elif not getattr(self, "_unclean_shutdown", False):
                self.log_activity("Startup briefing: no interrupted work. Clean slate.")
        except Exception as exc:
            self.log_activity(f"Startup briefing failed: {exc}")

    def _log_startup_report(self) -> None:
        """Run the dependency-aware startup checks and log one line
        per module. Full activation requires every critical module OK."""
        from src.core.startup import StartupManager, format_report
        from src.core.developer import DeveloperConsole
        console = DeveloperConsole({
            "settings": self.settings,
            "model_ping": lambda: (api_healthy(), "model reachable"
                                   if api_healthy() else "model not responding"),
            "registry_factory": lambda: self.agent.tools if self.agent else None,
        })
        descriptors = console._default_descriptors()
        manager = StartupManager()
        for desc in descriptors:
            manager.register(desc)
        report = manager.run(wait_seconds=8.0, retry_interval=1.0)
        for line in format_report(report).splitlines():
            self.log_activity("Startup: " + line)
        # Debug setting: dump the effective runtime configuration once.
        try:
            if self.settings.get("debug"):
                self.log_activity(
                    "Debug config: model=%s threads=%s ctx=%s mode=%s project=%s" % (
                        self.settings.get("model_repo", "?"),
                        self.settings.get("threads", "?"),
                        self.settings.get("ctx_size", "?"),
                        self.settings.get("work_mode",
                                          self.settings.get("autonomy_level", "?")),
                        self.settings.get("project_path", "?")))
        except Exception:
            pass

    # --------------------------------------------------------
    # UI construction
    # --------------------------------------------------------

    def build_ui(self):
        central = QWidget()
        central.setObjectName("Root")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = self.build_header()
        root.addWidget(self.header)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        root.addLayout(body, 1)

        self.sidebar = self.build_sidebar()
        body.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)

        self.inspector = self.build_inspector()
        body.addWidget(self.inspector)
        # Project details are useful when requested, but should not permanently
        # steal a quarter of the working area from a chat or code task.
        self.inspector.hide()

        self.home_page = self.build_home()
        self.chat_page = self.build_chat()
        self.tasks_page = self.build_tasks()
        self.projects_page = self.build_projects()
        self.memory_page = self.build_memory()
        self.tools_page = self.build_tools()
        self.workspace_page = self.build_workspace()
        self.agents_page = self.build_agents()
        self.models_page = self.build_models()
        self.health_page = self.build_health()
        self.activity_page = self.build_activity()

        self.stack.addWidget(self.home_page)
        self.stack.addWidget(self.chat_page)
        self.stack.addWidget(self.tasks_page)
        self.stack.addWidget(self.projects_page)
        self.stack.addWidget(self.memory_page)
        self.stack.addWidget(self.tools_page)
        self.stack.addWidget(self.workspace_page)
        self.stack.addWidget(self.agents_page)
        self.stack.addWidget(self.models_page)
        self.stack.addWidget(self.health_page)
        self.stack.addWidget(self.activity_page)

        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status.showMessage("Starting Talven...")

        # Viewports paint with the OS palette (white) by default and Qt
        # stylesheets cannot target them reliably — switch every scroll
        # viewport to transparent so the themed widget behind shows
        # through. This removes the white rectangles from dark themes.
        self._fix_scroll_viewports(central)

    @staticmethod
    def _fix_scroll_viewports(root):
        try:
            from PyQt6.QtWidgets import QAbstractScrollArea
            for area in root.findChildren(QAbstractScrollArea):
                try:
                    area.viewport().setAutoFillBackground(False)
                except Exception:
                    pass
                # QScrollArea.setWidget() forces auto-fill on the content
                # widget, which then paints the OS palette color: undo it.
                try:
                    content = area.widget() if hasattr(area, "widget") else None
                    if content is not None:
                        content.setAutoFillBackground(False)
                except Exception:
                    pass
        except Exception:
            pass

    def build_header(self):
        frame = QFrame()
        frame.setObjectName("Header")

        layout = QHBoxLayout(frame)
        layout.setContentsMargins(18, 0, 14, 0)

        mark = QLabel()
        mark.setObjectName("BrandMark")
        if ICON.exists():
            mark.setPixmap(QIcon(str(ICON)).pixmap(QSize(26, 26)))
        mark.setFixedSize(30, 30)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(mark)

        brand = QLabel("Talven")
        brand.setObjectName("Brand")
        layout.addWidget(brand)

        product = QLabel("LOCAL DEVELOPMENT WORKSPACE")
        product.setObjectName("BrandSub")
        layout.addWidget(product)

        layout.addStretch()

        self.ai_status = QLabel("Connecting")
        self.ai_status.setObjectName("AIStatus")
        layout.addWidget(self.ai_status)

        project = QToolButton()
        project.setText(self.project_path.name)
        project.setToolTip("Change active project")
        project.clicked.connect(self.choose_project)
        project.setObjectName("HeaderProject")
        layout.addWidget(project)
        self.header_project = project

        palette = QToolButton()
        palette.setText("⌘")
        palette.setToolTip("Command palette (Ctrl+K)")
        palette.clicked.connect(self.command_palette)
        palette.setObjectName("HeaderButton")
        layout.addWidget(palette)

        self.sidebar_toggle = QToolButton()
        self.sidebar_toggle.setText("☰")
        self.sidebar_toggle.setToolTip("Toggle sidebar (Ctrl+[)")
        self.sidebar_toggle.clicked.connect(self.toggle_sidebar)
        self.sidebar_toggle.setObjectName("HeaderButton")
        layout.addWidget(self.sidebar_toggle)

        # Inspector toggle
        self.inspector_toggle = QToolButton()
        self.inspector_toggle.setText("Details")
        self.inspector_toggle.setToolTip("Show project details (Ctrl+])")
        self.inspector_toggle.clicked.connect(self.toggle_inspector)
        self.inspector_toggle.setObjectName("HeaderButton")
        layout.addWidget(self.inspector_toggle)

        settings_btn = QToolButton()
        settings_btn.setText("⚙")
        settings_btn.setToolTip("Settings")
        settings_btn.clicked.connect(self.open_settings)
        settings_btn.setObjectName("HeaderButton")
        layout.addWidget(settings_btn)

        return frame

    def build_sidebar(self):
        frame = QFrame()
        frame.setObjectName("Sidebar")
        frame.setFixedWidth(212)

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 14, 12, 14)
        layout.setSpacing(4)

        new_btn = QPushButton("+  New chat")
        new_btn.setObjectName("NewChatButton")
        new_btn.clicked.connect(self.new_chat)
        layout.addWidget(new_btn)

        self.nav_buttons = []

        # Talven is an autonomous AI platform, not a chatbot: the
        # navigation exposes operations (tasks, agents, models, health)
        # alongside conversation. Indices match the page stack order.
        groups = [
            ("OPERATE", [("Home", 0), ("Chat", 1), ("Tasks", 2)]),
            ("BUILD", [("Projects", 3), ("Memory", 4), ("Tools", 5), ("Artifacts", 6)]),
            ("SYSTEM", [("Agents", 7), ("Models", 8), ("Health", 9), ("Activity", 10)]),
        ]

        for heading, items in groups:
            section = QLabel(heading)
            section.setObjectName("NavSection")
            layout.addWidget(section)
            for text, index in items:
                button = QPushButton(text)
                button.setObjectName("NavButton")
                button.setProperty("page_index", index)
                button.clicked.connect(
                    lambda checked=False, i=index:
                    self.navigate(i)
                )
                layout.addWidget(button)
                self.nav_buttons.append(button)

        settings_nav = QPushButton("Settings")
        settings_nav.setObjectName("NavButton")
        settings_nav.clicked.connect(self.open_settings)
        layout.addWidget(settings_nav)

        layout.addStretch()

        self.sidebar_ai = QFrame()
        self.sidebar_ai.setObjectName("SidebarCard")
        sl = QVBoxLayout(self.sidebar_ai)
        sl.setContentsMargins(12, 10, 12, 10)
        lbl = QLabel("LOCAL AI")
        lbl.setObjectName("SmallLabel")
        sl.addWidget(lbl)
        self.sidebar_model_status = QLabel("Checking connection…")
        self.sidebar_model_status.setObjectName("Muted")
        self.sidebar_model_status.setWordWrap(True)
        sl.addWidget(self.sidebar_model_status)
        layout.addWidget(self.sidebar_ai)

        return frame

    def build_inspector(self):
        frame = QFrame()
        frame.setObjectName("Inspector")
        frame.setFixedWidth(285)

        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("ChatScroll")
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 18, 16, 18)
        layout.setSpacing(12)

        title = QLabel("Agent Control Center")
        title.setObjectName("PanelTitle")
        layout.addWidget(title)

        project_card = QFrame()
        project_card.setObjectName("InfoCard")
        pl = QVBoxLayout(project_card)

        self.inspector_project = QLabel(self.project_path.name)
        self.inspector_project.setObjectName("CardTitle")
        self.inspector_project.setWordWrap(True)

        pl.addWidget(self.inspector_project)

        self.inspector_path = QLabel(str(self.project_path))
        self.inspector_path.setObjectName("Muted")
        self.inspector_path.setWordWrap(True)

        pl.addWidget(self.inspector_path)

        change = QPushButton("Change project")
        change.clicked.connect(self.choose_project)
        pl.addWidget(change)

        layout.addWidget(project_card)

        ai_card = QFrame()
        ai_card.setObjectName("InfoCard")
        al = QVBoxLayout(ai_card)

        label = QLabel("AI ENGINE")
        label.setObjectName("SmallLabel")
        al.addWidget(label)

        self.inspector_ai = QLabel("Connecting...")
        self.inspector_ai.setObjectName("CardTitle")
        al.addWidget(self.inspector_ai)

        self.inspector_endpoint = QLabel(API_BASE)
        self.inspector_endpoint.setObjectName("Muted")
        self.inspector_endpoint.setWordWrap(True)
        al.addWidget(self.inspector_endpoint)

        layout.addWidget(ai_card)

        # A compact operational surface: observable state, not hidden model
        # reasoning. These views update while the chat is running.
        control_tabs = QTabWidget()
        control_tabs.setObjectName("InspectorTabs")
        state_tab = QWidget(); state_layout = QVBoxLayout(state_tab)
        self.inspector_state = QTextEdit(); self.inspector_state.setReadOnly(True)
        self.inspector_state.setObjectName("TerminalOutput")
        state_layout.addWidget(self.inspector_state)
        control_tabs.addTab(state_tab, "State")
        timeline_tab = QWidget(); timeline_layout = QVBoxLayout(timeline_tab)
        self.inspector_timeline = QTextEdit(); self.inspector_timeline.setReadOnly(True)
        self.inspector_timeline.setObjectName("TerminalOutput")
        timeline_layout.addWidget(self.inspector_timeline)
        control_tabs.addTab(timeline_tab, "Timeline")
        evidence_tab = QWidget(); evidence_layout = QVBoxLayout(evidence_tab)
        self.inspector_evidence = QTextEdit(); self.inspector_evidence.setReadOnly(True)
        self.inspector_evidence.setObjectName("TerminalOutput")
        evidence_layout.addWidget(self.inspector_evidence)
        control_tabs.addTab(evidence_tab, "Evidence")
        control_tabs.setMinimumHeight(235)
        layout.addWidget(control_tabs)

        activity_card = QFrame()
        activity_card.setObjectName("InfoCard")
        vl = QVBoxLayout(activity_card)

        label = QLabel("CURRENT ACTIVITY")
        label.setObjectName("SmallLabel")
        vl.addWidget(label)

        self.activity_now = QLabel("Idle")
        self.activity_now.setObjectName("CardTitle")
        vl.addWidget(self.activity_now)

        layout.addWidget(activity_card)

        # Live run telemetry: what the visible chat's agent is doing right
        # now — operation, elapsed, iteration, tools, files, mission.
        run_card = QFrame()
        run_card.setObjectName("InfoCard")
        rl = QVBoxLayout(run_card)

        run_label = QLabel("LIVE RUN")
        run_label.setObjectName("SmallLabel")
        rl.addWidget(run_label)

        self.inspector_run = QLabel("Idle — no run in this chat")
        self.inspector_run.setObjectName("CardTitle")
        self.inspector_run.setWordWrap(True)
        rl.addWidget(self.inspector_run)

        self.inspector_run_detail = QLabel("")
        self.inspector_run_detail.setObjectName("Muted")
        self.inspector_run_detail.setWordWrap(True)
        rl.addWidget(self.inspector_run_detail)

        layout.addWidget(run_card)

        # All live runs across chats, so background work stays visible.
        runs_card = QFrame()
        runs_card.setObjectName("InfoCard")
        rsl = QVBoxLayout(runs_card)

        runs_label = QLabel("ALL RUNS")
        runs_label.setObjectName("SmallLabel")
        rsl.addWidget(runs_label)

        self.inspector_runs = QLabel("None running")
        self.inspector_runs.setObjectName("Muted")
        self.inspector_runs.setWordWrap(True)
        rsl.addWidget(self.inspector_runs)

        layout.addWidget(runs_card)

        telemetry_card = QFrame()
        telemetry_card.setObjectName("InfoCard")
        tl = QVBoxLayout(telemetry_card)
        telemetry_label = QLabel("LIVE PERFORMANCE")
        telemetry_label.setObjectName("SmallLabel")
        tl.addWidget(telemetry_label)
        self.inspector_runtime = QLabel("Measuring…")
        self.inspector_runtime.setObjectName("CardTitle")
        self.inspector_runtime.setWordWrap(True)
        tl.addWidget(self.inspector_runtime)
        self.inspector_runtime_detail = QLabel("Updates every 5 seconds")
        self.inspector_runtime_detail.setObjectName("Muted")
        self.inspector_runtime_detail.setWordWrap(True)
        tl.addWidget(self.inspector_runtime_detail)
        layout.addWidget(telemetry_card)

        layout.addStretch()

        return frame

    def _refresh_inspector_runs(self):
        """Refresh the inspector run cards (called every elapsed tick)."""
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            worker = self.workers.get(active_id)
            if worker is None:
                if hasattr(self, "inspector_run"):
                    self.inspector_run.setText("Idle — no run in this chat")
                if hasattr(self, "inspector_run_detail"):
                    self.inspector_run_detail.setText("")
            else:
                agent = getattr(worker, "agent", None)
                op = getattr(agent, "_current_operation", "working") if agent else "working"
                run = getattr(agent, "_last_run", {}) if agent else {}
                elapsed = ""
                try:
                    started = (run or {}).get("started", 0.0) or 0.0
                    if started:
                        elapsed = f" • {max(int(time.time() - started), 0)}s"
                except Exception:
                    pass
                if hasattr(self, "inspector_run"):
                    self.inspector_run.setText(f"{op}{elapsed}")
                if hasattr(self, "inspector_run_detail"):
                    parts = []
                    try:
                        if run:
                            parts.append(f"iteration {run.get('iteration', 0)}")
                            parts.append(f"{run.get('tools', 0)} tools")
                            parts.append(f"{run.get('files', 0)} files")
                            if run.get("mission"):
                                parts.append("mission")
                    except Exception:
                        pass
                    self.inspector_run_detail.setText("  •  ".join(parts))
            if hasattr(self, "inspector_runs"):
                if not self.workers:
                    self.inspector_runs.setText("None running")
                else:
                    lines = []
                    for cid, worker in self.workers.items():
                        title = ""
                        for conversation in self.conversations:
                            if conversation.get("id") == cid:
                                title = conversation.get("title", "")[:28]
                                break
                        agent = getattr(worker, "agent", None)
                        op = getattr(agent, "_current_operation", "working") if agent else "working"
                        marker = "◉ " if cid == active_id else "○ "
                        lines.append(f"{marker}{title or cid[:8]} — {op}")
                    self.inspector_runs.setText("\n".join(lines))
        except Exception:
            pass
        self._refresh_agent_control_center()

    def _refresh_agent_control_center(self):
        """Render inspectable agent state, execution timeline, and evidence."""
        if not hasattr(self, "inspector_state"):
            return
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            worker = self.workers.get(active_id)
            agent = getattr(worker, "agent", None) if worker else self.agent
            if agent is None:
                self.inspector_state.setPlainText("Talven is connecting to the selected model.")
                self.inspector_timeline.setPlainText("No active execution trace.")
                self.inspector_evidence.setPlainText("No evidence yet.")
                return
            run = getattr(agent, "_last_run", {}) or {}
            operation = getattr(agent, "_current_operation", "idle")
            state = [
                f"Operation: {operation}",
                f"Mode: {getattr(agent, 'work_mode', '—')}",
                f"Workflow: {getattr(agent, 'coding_workflow', 'Auto')}",
                f"Model profile: {getattr(agent, 'model_profile', 'balanced')}",
                f"Iteration: {run.get('iteration', 0)}",
                f"Tools: {run.get('tools', 0)}  •  Files: {run.get('files', 0)}",
                f"Conversation messages: {len(getattr(agent, '_history', []) or [])}",
                f"Attachments: {len(getattr(agent, '_attachments', []) or [])}",
            ]
            limits = (run.get("run_control", {}) or {}).get("limits", {})
            if limits:
                state.append(f"Run limits: {limits.get('max_minutes', '?')} min • {limits.get('max_tool_calls', '?')} tools • {limits.get('max_files', '?')} files")
            completion = run.get("completion", {}) or {}
            if completion:
                state.append(f"Completion: {completion.get('state', 'unknown')}{(': ' + str(completion.get('reason'))) if completion.get('reason') else ''}")
            if run.get("mission"):
                state.append("Mission: active")
            self.inspector_state.setPlainText("\n".join(state))

            trace = list(getattr(agent, "_execution_trace", []) or [])[-30:]
            if trace:
                self.inspector_timeline.setPlainText("\n".join(
                    f"{item.get('time', '')}  [{item.get('phase', 'activity')}]\n{item.get('message', '')}"
                    for item in reversed(trace)
                ))
            else:
                self.inspector_timeline.setPlainText("No execution events in this chat yet.")

            evidence = list(getattr(agent, "_evidence", []) or [])[-20:]
            if evidence:
                lines = []
                for item in reversed(evidence):
                    marker = "PASS" if item.get("verified") else "FAIL"
                    line = f"[{marker}] {item.get('tool', '?')}\n{item.get('verification', '')}"
                    if item.get("path"):
                        line += f"\n{item['path']}"
                    if item.get("error"):
                        line += f"\n{item['error']}"
                    lines.append(line)
                self.inspector_evidence.setPlainText("\n\n".join(lines))
            else:
                self.inspector_evidence.setPlainText("No verified tool evidence in this chat yet.")
        except Exception as exc:
            try:
                self.inspector_state.setPlainText(f"Control Center unavailable: {exc}")
            except Exception:
                pass

    def _refresh_runtime_telemetry(self):
        """Show current process RAM and live generation speed every five seconds."""
        try:
            from src.core.runtime_metrics import process_metrics, local_model_server_metrics
            metric = process_metrics()
            model_metric = local_model_server_metrics()
            active_id = (self.active_conversation or {}).get("id", "")
            worker = self.workers.get(active_id)
            agent = getattr(worker, "agent", None) if worker else self.agent
            perf = getattr(agent, "_last_perf", {}) or {}
            model_ram = (f" • model {model_metric.get('rss_mib', 0.0):.1f} MiB"
                         if model_metric.get("running") else " • model offline")
            ram = f"App RAM: {metric.get('rss_mib', 0.0):.1f} MiB" + model_ram
            profile = getattr(agent, "model_profile", "balanced") if agent else "balanced"
            try:
                run = getattr(agent, "_last_run", {}) or {}
                lane = agent.operating_system.classify(str(run.get("mission", "")), agent.work_mode)
            except Exception:
                lane = ""
            if perf.get("live"):
                speed = f" • {perf.get('tok_s', 0):.1f} tok/s live"
                detail = (f"{perf.get('tokens', 0)} chunks • "
                          f"TTFT {perf.get('ttft_s', 0):.1f}s • "
                          f"running {perf.get('total_s', 0):.1f}s")
            elif perf:
                speed = f" • {perf.get('tok_s', 0):.1f} tok/s last reply"
                detail = (f"{perf.get('tokens', 0)} chunks • "
                          f"TTFT {perf.get('ttft_s', 0):.1f}s • "
                          f"total {perf.get('total_s', 0):.1f}s")
            else:
                speed, detail = " • no active generation", "Token speed appears after the first model token."
            if hasattr(self, "inspector_runtime"):
                self.inspector_runtime.setText(ram + speed + f" • {profile}")
            if hasattr(self, "inspector_runtime_detail"):
                evidence_count = len(getattr(agent, "_evidence", []) or []) if agent else 0
                suffix = f" • lane {lane} • {evidence_count} evidence records" if lane else ""
                self.inspector_runtime_detail.setText(detail + suffix)
            if hasattr(self, "perf_label") and perf:
                prefix = "LIVE " if perf.get("live") else ""
                self.perf_label.setText(
                    f"{prefix}{perf.get('total_s', 0):.1f}s • {perf.get('tokens', 0)} tok • "
                    f"{perf.get('tok_s', 0):.1f} tok/s")
        except Exception:
            pass

    # --------------------------------------------------------
    # Command-center helpers (shared data + widgets for the
    # Home/Tasks/Projects/Memory/Tools/Agents/Models/Health pages)
    # --------------------------------------------------------

    ACTIVITY_CATEGORIES = ["All", "Tasks", "Tools", "Memory", "System",
                           "Errors", "Warnings", "Models", "Projects"]

    MEMORY_CATEGORIES = ["All", "Knowledge", "Workflows", "Users",
                         "Preferences", "Projects", "Tools", "Learned Behaviors"]

    def _page_header(self, parent, title, subtitle="", actions=()):
        """Standard page header: title + subtitle + action buttons."""
        head = QHBoxLayout()
        titles = QVBoxLayout()
        t = QLabel(title)
        t.setObjectName("PageTitle")
        titles.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("Muted")
            s.setWordWrap(True)
            titles.addWidget(s)
        head.addLayout(titles, 1)
        for text, handler, primary in actions:
            btn = QPushButton(text)
            if primary:
                btn.setObjectName("PrimaryButton")
            btn.clicked.connect(handler)
            head.addWidget(btn)
        parent.addLayout(head)
        return head

    def _empty_state(self, parent, text, actions=()):
        """No page should appear dead: show actions when there is no data."""
        box = QFrame()
        box.setObjectName("InfoCard")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(20, 22, 20, 22)
        layout.setSpacing(10)
        label = QLabel(text)
        label.setObjectName("Muted")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(label)
        if actions:
            row = QHBoxLayout()
            row.addStretch()
            for text_btn, handler, primary in actions:
                btn = QPushButton(text_btn)
                if primary:
                    btn.setObjectName("PrimaryButton")
                btn.clicked.connect(handler)
                row.addWidget(btn)
            row.addStretch()
            layout.addLayout(row)
        parent.addWidget(box)
        return box

    def _read_data_json(self, name, default):
        try:
            return read_json(DATA / name, default)
        except Exception:
            return default

    # -- tasks ------------------------------------------------------
    def _task_lists(self):
        raw = self._read_data_json("tasks.json", [])
        if not isinstance(raw, list):
            raw = []
        buckets = {"active": [], "pending": [], "completed": [], "failed": []}
        for item in raw:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status", "pending"))
            buckets.setdefault(status, []).append(item)
        goals_raw = self._read_data_json("goals.json", [])
        goals = [g for g in goals_raw if isinstance(g, dict)]
        return buckets, goals

    # -- memory -----------------------------------------------------
    def _memory_entries(self):
        entries = []
        for item in (self.memory or []):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            created = item.get("created", item.get("ts", ""))
            try:
                stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(created)))
            except Exception:
                stamp = str(created or "—")
            entries.append({
                "text": text,
                "stamp": stamp,
                "kind": str(item.get("kind", "")),
            })
        return entries

    def _memory_category(self, entry):
        kind = (entry.get("kind") or "").strip().lower()
        known = {c.lower(): c for c in self.MEMORY_CATEGORIES if c != "All"}
        if kind in known:
            return known[kind]
        text = entry.get("text", "").lower()
        # Deliberate annotations ("learned:", "lesson:") outrank generic
        # preference words — "learned: never trust cache" is a lesson that
        # happens to contain "never", not a preference.
        if any(w in text for w in ("learned", "lesson", "mistake", "remember to")):
            return "Learned Behaviors"
        if any(w in text for w in ("prefer", "like ", "likes ", "always", "never", "my name", "call me")):
            return "Preferences"
        if any(w in text for w in ("workflow", "steps to", "process for", "how to")):
            return "Workflows"
        if any(w in text for w in ("user ", "teammate", "contact", "email")):
            return "Users"
        if any(w in text for w in ("project", "repo ", "codebase", ".py", "path")):
            return "Projects"
        if any(w in text for w in ("tool", "command", "script", "terminal")):
            return "Tools"
        return "Knowledge"

    # -- activity ---------------------------------------------------
    @staticmethod
    def _categorize_activity(text):
        lowered = str(text).lower()
        if any(w in lowered for w in ("error", "fail", "exception", "crash", "traceback", "could not")):
            return "Errors"
        if any(w in lowered for w in ("warn", "retry", "fallback", "slow", "timeout")):
            return "Warnings"
        if any(w in lowered for w in ("tool", "using ", "executed", "command", "pytest")):
            return "Tools"
        if any(w in lowered for w in ("memory", "remember", "recall")):
            return "Memory"
        if any(w in lowered for w in ("model", "server", "llm", "startup", "heartbeat", "ready")):
            return "Models"
        if any(w in lowered for w in ("task", "goal", "mission", "checkpoint", "plan")):
            return "Tasks"
        if any(w in lowered for w in ("project", "file", "artifact", "brief")):
            return "Projects"
        return "System"

    # -- tools ------------------------------------------------------
    def _tool_stats(self):
        try:
            if self.agent is not None and hasattr(self.agent, "tools"):
                status = self.agent.tools.tool_status()
                tools = status.get("tools", [])
                runs = sum(t.get("health", {}).get("runs", 0) for t in tools)
                failures = sum(t.get("health", {}).get("failures", 0) for t in tools)
                return {"total": len(tools),
                        "available": sum(1 for t in tools if t.get("available")),
                        "runs": runs, "failures": failures, "tools": tools}
        except Exception:
            pass
        try:
            from src.core.capabilities import default_registry
            tools = default_registry().list()
            return {"total": len(tools),
                    "available": len(tools), "runs": 0, "failures": 0,
                    "tools": [{"name": t.name, "description": t.description,
                               "available": True,
                               "health": {"runs": 0, "failures": 0, "success_rate": 1.0}}
                              for t in tools]}
        except Exception:
            return {"total": 0, "available": 0, "runs": 0, "failures": 0, "tools": []}

    # -- models -----------------------------------------------------
    def _model_info(self):
        info = {"name": "—", "endpoint": API_BASE, "status": "Offline",
                "ctx": str(self.settings.get("ctx_size", 2048)),
                "threads": str(self.settings.get("threads", 8))}
        try:
            if self.provider is not None:
                info["name"] = str(getattr(self.provider, "model_name",
                                           getattr(self.provider, "model", "—")))
                info["endpoint"] = str(getattr(self.provider, "base_url",
                                               getattr(self.provider, "url", API_BASE)))
            if self.agent is not None:
                info["status"] = "Ready" if api_healthy() else "Starting…"
            else:
                info["status"] = "Connecting…"
        except Exception:
            pass
        return info

    # -- projects ---------------------------------------------------
    def _project_registry(self):
        raw = self._read_data_json("projects.json", [])
        return raw if isinstance(raw, list) else []

    def _register_project(self, path):
        try:
            entry_path = str(Path(path).resolve())
            items = self._project_registry()
            for item in items:
                if isinstance(item, dict) and item.get("path") == entry_path:
                    item["last_open"] = time.time()
                    break
            else:
                items.insert(0, {"path": entry_path,
                                 "name": Path(entry_path).name,
                                 "added": time.time(), "last_open": time.time()})
            write_json(DATA / "projects.json", items[:50])
        except Exception:
            pass

    def _project_stats(self, path):
        stats = {"files": 0, "last_activity": "—"}
        try:
            root = Path(path)
            excluded = {".git", ".venv", "venv", "node_modules", "__pycache__",
                        "runtime", "models", "dist", "build", ".talven"}
            count = 0
            newest = 0.0
            for base, dirs, names in __import__("os").walk(root):
                dirs[:] = [d for d in dirs if d not in excluded]
                for name in names:
                    try:
                        newest = max(newest, (Path(base) / name).stat().st_mtime)
                    except Exception:
                        pass
                    count += 1
                    if count > 50_000:
                        break
                if count > 50_000:
                    break
            stats["files"] = count
            if newest:
                stats["last_activity"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(newest))
        except Exception:
            pass
        return stats

    # -- artifacts --------------------------------------------------
    def _recent_artifacts(self, limit=8):
        """Recent outputs from change history (files + when they changed)."""
        raw = self._read_data_json("change_history.json", [])
        if not isinstance(raw, list):
            return []
        items = []
        for entry in reversed(raw):
            if not isinstance(entry, dict):
                continue
            changes = entry.get("changes", entry.get("files", []))
            stamp = entry.get("created", entry.get("timestamp", entry.get("saved", entry.get("ts", ""))))
            if isinstance(changes, list):
                for change in changes:
                    path = change.get("path") if isinstance(change, dict) else str(change)
                    if path:
                        items.append({"path": str(path), "stamp": str(stamp or "—")})
            if len(items) >= limit:
                break
        return items[:limit]

    # -- health -----------------------------------------------------
    def _health_snapshot(self, max_age=60.0):
        """Cached self-audit so opening Home/Health stays instant."""
        now = time.time()
        if self._health_cache and (now - self._health_cache_ts) < max_age:
            return self._health_cache
        snapshot = {"score": -1, "issues": [], "recommendations": [],
                    "checks": [], "error": ""}
        try:
            from src.core.audit import SelfAudit
            report = SelfAudit(
                settings=self.settings,
                registry_factory=(lambda: self.agent.tools
                                  if self.agent is not None else None),
            ).run()
            snapshot = report.to_dict()
            self._health_cache = snapshot
            self._health_cache_ts = now
        except Exception as exc:
            snapshot["error"] = str(exc)
        return snapshot

    # --------------------------------------------------------
    # Home
    # --------------------------------------------------------

    def build_home(self):
        # Command center: "What is Talven doing right now?" in 5 seconds.
        # No hero marketing — operational awareness only.
        page = QWidget()

        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(14)

        self._page_header(
            outer, "Command Center",
            "Live operational status across tasks, models, memory, and tools.",
            actions=[
                ("+ New task", self._go_new_task, False),
                ("+ New chat", self.new_chat, False),
                ("Open project", self.choose_project, True),
            ],
        )

        cards = QGridLayout()
        cards.setSpacing(12)

        self.home_health_card = self.make_stat_card("SYSTEM HEALTH", "—", "Self-audit score")
        self.home_tasks_card = self.make_stat_card("RUNNING TASKS", "0", "Active right now")
        self.home_model_card = self.make_stat_card("ACTIVE MODEL", "—", "Inference engine")
        self.home_alerts_card = self.make_stat_card("ALERTS", "0", "Critical issues")

        self.home_ai_card = self.make_stat_card("AI ENGINE", "Connecting...", "Local model server")
        self.home_project_card = self.make_stat_card("PROJECT", self.project_path.name, "Current workspace")
        self.home_chats_card = self.make_stat_card("CONVERSATIONS", str(len(self.conversations)), "Saved locally")
        self.home_memory_card = self.make_stat_card("MEMORY", str(len(self.memory)), "Persistent entries")

        for i, card in enumerate((self.home_health_card, self.home_tasks_card,
                                  self.home_model_card, self.home_alerts_card)):
            cards.addWidget(card, 0, i)
        for i, card in enumerate((self.home_ai_card, self.home_project_card,
                                  self.home_chats_card, self.home_memory_card)):
            cards.addWidget(card, 1, i)
        outer.addLayout(cards)

        cols = QHBoxLayout()
        cols.setSpacing(12)

        left_box = QVBoxLayout()
        left_title = QLabel("Recent activity")
        left_title.setObjectName("SectionTitle")
        left_box.addWidget(left_title)
        self.home_activity_list = QListWidget()
        self.home_activity_list.setObjectName("RecentList")
        self.home_activity_list.setMaximumHeight(220)
        left_box.addWidget(self.home_activity_list)
        cols.addLayout(left_box, 1)

        right_box = QVBoxLayout()
        right_title = QLabel("Recent outputs")
        right_title.setObjectName("SectionTitle")
        right_box.addWidget(right_title)
        self.home_outputs_list = QListWidget()
        self.home_outputs_list.setObjectName("RecentList")
        self.home_outputs_list.setMaximumHeight(220)
        right_box.addWidget(self.home_outputs_list)
        cols.addLayout(right_box, 1)

        outer.addLayout(cols, 1)

        return page

    def _go_new_task(self):
        self.navigate(2)
        try:
            if hasattr(self, "task_title_input"):
                self.task_title_input.setFocus()
        except Exception:
            pass

    def refresh_home(self):
        try:
            snapshot = self._health_snapshot()
            score = snapshot.get("score", -1)
            critical = [i for i in snapshot.get("issues", [])
                        if isinstance(i, dict) and i.get("severity") == "critical"]
            if hasattr(self, "home_health_card"):
                self.home_health_card.value_label.setText(
                    f"{score}/100" if score >= 0 else "—")
                try:
                    if critical:
                        first = critical[0]
                        self.home_health_card.sub_label.setText(
                            f"{first.get('area', '')}: {first.get('message', '')}"[:90])
                    else:
                        self.home_health_card.sub_label.setText("All systems nominal")
                except Exception:
                    pass
            if hasattr(self, "home_alerts_card"):
                self.home_alerts_card.value_label.setText(str(len(critical)))
        except Exception:
            pass
        try:
            buckets, _goals = self._task_lists()
            if hasattr(self, "home_tasks_card"):
                self.home_tasks_card.value_label.setText(str(len(buckets["active"])))
        except Exception:
            pass
        try:
            info = self._model_info()
            if hasattr(self, "home_model_card"):
                name = info.get("name", "—")
                short = name.split("/")[-1].split(":")[0][:22] if name != "—" else "—"
                self.home_model_card.value_label.setText(short)
            if hasattr(self, "home_ai_card"):
                self.home_ai_card.value_label.setText(info.get("status", "—"))
        except Exception:
            pass
        try:
            if hasattr(self, "home_project_card"):
                self.home_project_card.value_label.setText(self.project_path.name)
        except Exception:
            pass
        self.update_counts()
        try:
            if hasattr(self, "home_activity_list"):
                self.home_activity_list.clear()
                for entry in (self._activity_log or [])[:8]:
                    self.home_activity_list.addItem(
                        f"[{entry.get('ts', '')}] {entry.get('text', '')}")
                if not (self._activity_log or []):
                    self.home_activity_list.addItem("No activity yet — send a message or run a task.")
        except Exception:
            pass
        try:
            if hasattr(self, "home_outputs_list"):
                self.home_outputs_list.clear()
                outputs = self._recent_artifacts(8)
                for item in outputs:
                    self.home_outputs_list.addItem(
                        f"{item.get('path', '')}  •  {item.get('stamp', '')}")
                if not outputs:
                    self.home_outputs_list.addItem("No outputs yet — Build something to see artifacts here.")
        except Exception:
            pass

    def make_stat_card(self, label, value, subtitle):
        frame = QFrame()
        frame.setObjectName("StatCard")

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(20, 18, 20, 18)

        l = QLabel(label)
        l.setObjectName("SmallLabel")
        layout.addWidget(l)

        v = QLabel(value)
        v.setObjectName("StatValue")
        layout.addWidget(v)

        s = QLabel(subtitle)
        s.setObjectName("Muted")
        layout.addWidget(s)

        frame.value_label = v
        frame.sub_label = s
        return frame

    # --------------------------------------------------------
    # Tasks — dedicated task center
    # --------------------------------------------------------

    TASK_STATUSES = ("All", "Running", "Queued", "Completed", "Failed")
    _TASK_STATE_MAP = {"Running": "active", "Queued": "pending",
                       "Completed": "completed", "Failed": "failed"}

    def build_tasks(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Tasks",
            "Running, queued, completed, and failed work — with inspection and history.",
            actions=[("Chores…", self.manage_chores, False),
                     ("Refresh", self.refresh_tasks, False)],
        )

        # ── New task ──
        new_row = QHBoxLayout()
        self.task_title_input = QLineEdit()
        self.task_title_input.setPlaceholderText("New task title…")
        new_row.addWidget(self.task_title_input, 2)
        self.task_desc_input = QLineEdit()
        self.task_desc_input.setPlaceholderText("Description (optional)…")
        new_row.addWidget(self.task_desc_input, 3)
        self.task_priority_input = QComboBox()
        self.task_priority_input.addItems(["1", "2", "3", "4", "5"])
        self.task_priority_input.setCurrentText("3")
        new_row.addWidget(self.task_priority_input)
        create_btn = QPushButton("+ Create task")
        create_btn.setObjectName("PrimaryButton")
        create_btn.clicked.connect(self.create_task_from_ui)
        new_row.addWidget(create_btn)
        outer.addLayout(new_row)

        # ── Filters ──
        filter_row = QHBoxLayout()
        self.tasks_filter = QComboBox()
        self.tasks_filter.addItems(self.TASK_STATUSES)
        self.tasks_filter.setCurrentText(getattr(self, "_tasks_filter", "All"))
        self.tasks_filter.currentTextChanged.connect(self._on_tasks_filter)
        filter_row.addWidget(self.tasks_filter)
        self.tasks_search = QLineEdit()
        self.tasks_search.setPlaceholderText("Filter tasks…")
        self.tasks_search.textChanged.connect(self._on_tasks_filter)
        filter_row.addWidget(self.tasks_search, 1)
        self.tasks_count_label = QLabel("")
        self.tasks_count_label.setObjectName("Muted")
        filter_row.addWidget(self.tasks_count_label)
        outer.addLayout(filter_row)

        self.tasks_scroll = QScrollArea()
        self.tasks_scroll.setWidgetResizable(True)
        self.tasks_scroll.setObjectName("ChatScroll")
        self.tasks_container = QWidget()
        self.tasks_layout = QVBoxLayout(self.tasks_container)
        self.tasks_layout.setContentsMargins(0, 0, 0, 0)
        self.tasks_layout.setSpacing(8)
        self.tasks_scroll.setWidget(self.tasks_container)
        outer.addWidget(self.tasks_scroll, 1)

        return page

    def _on_tasks_filter(self, *_args):
        try:
            self._tasks_filter = self.tasks_filter.currentText()
            self._tasks_search_text = self.tasks_search.text().lower().strip()
        except Exception:
            pass
        self.refresh_tasks()

    def create_task_from_ui(self):
        try:
            from src.core.task_manager import TaskManager
            title = self.task_title_input.text().strip()
            if not title:
                self.show_toast("Give the task a title first.")
                return
            TaskManager().create_task(
                title=title,
                description=self.task_desc_input.text().strip(),
                priority=int(self.task_priority_input.currentText() or 3),
            )
            self.task_title_input.clear()
            self.task_desc_input.clear()
            self.log_activity(f"Task created: {title}")
            self.refresh_tasks()
        except Exception as exc:
            self.show_toast(f"Could not create task: {exc}")

    def refresh_tasks(self):
        if not hasattr(self, "tasks_layout"):
            return
        while self.tasks_layout.count():
            item = self.tasks_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        try:
            buckets, goals = self._task_lists()
        except Exception:
            buckets, goals = {"active": [], "pending": [],
                              "completed": [], "failed": []}, []
        filt = getattr(self, "_tasks_filter", "All")
        query = getattr(self, "_tasks_search_text", "")

        def visible(items):
            out = []
            for t in items:
                if not isinstance(t, dict):
                    continue
                if query and query not in (
                        str(t.get("title", "")) + str(t.get("description", ""))).lower():
                    continue
                out.append(t)
            return out

        total = 0
        # Goals with nested sub-goals first (mission tracking).
        active_goals = [g for g in goals if isinstance(g, dict)
                        and g.get("status") in ("active", "pending")]
        if active_goals and filt in ("All", "Running", "Queued"):
            section = QLabel("Active goals")
            section.setObjectName("SectionTitle")
            self.tasks_layout.addWidget(section)
            for goal in active_goals[:10]:
                self.tasks_layout.addWidget(self._make_goal_card(goal))
                total += 1

        groups = [("Running", buckets["active"]), ("Queued", buckets["pending"]),
                  ("Completed", buckets["completed"]), ("Failed", buckets["failed"])]
        shown_any = False
        for label, items in groups:
            if filt != "All" and filt != label:
                continue
            items = visible(items)
            if not items:
                continue
            shown_any = True
            section = QLabel(label)
            section.setObjectName("SectionTitle")
            self.tasks_layout.addWidget(section)
            for task in items[:40]:
                self.tasks_layout.addWidget(self._make_task_row(task))
                total += 1

        if not shown_any and not (active_goals and filt in ("All", "Running", "Queued")):
            self._empty_state(
                self.tasks_layout,
                "No tasks here yet. Create the first one above — large goals "
                "are broken into verifiable subtasks automatically.",
                actions=[("+ New chat", self.new_chat, False)],
            )
        try:
            self.tasks_count_label.setText(f"{total} shown")
        except Exception:
            pass
        self.tasks_layout.addStretch()

    def _make_goal_card(self, goal):
        card = QFrame()
        card.setObjectName("InfoCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)
        row = QHBoxLayout()
        title = QLabel(f"🎯 {goal.get('title', 'Goal')}")
        title.setObjectName("CardTitle")
        title.setWordWrap(True)
        row.addWidget(title, 1)
        progress = int(goal.get("progress", 0) or 0)
        badge = QLabel(f"{progress}%")
        badge.setObjectName("ToolStatus")
        row.addWidget(badge)
        layout.addLayout(row)
        for sub in (goal.get("sub_goals", []) or [])[:8]:
            line = QLabel(f"• {sub}")
            line.setObjectName("Muted")
            line.setWordWrap(True)
            layout.addWidget(line)
        linked = goal.get("tasks", []) or []
        if linked:
            info = QLabel(f"{len(linked)} linked task(s)")
            info.setObjectName("Muted")
            layout.addWidget(info)
        return card

    def _make_task_row(self, task):
        card = self._make_task_card(task)
        try:
            layout = card.layout()
            meta = []
            created = str(task.get("created", ""))[:16].replace("T", " ")
            if created.strip():
                meta.append(f"Started {created}")
            try:
                import datetime as _dt
                start = _dt.datetime.fromisoformat(str(task.get("created", "")))
                end = _dt.datetime.fromisoformat(
                    str(task.get("updated", task.get("created", ""))))
                secs = max(int((end - start).total_seconds()), 0)
                if secs >= 60:
                    meta.append(f"Duration {secs // 60}m {secs % 60}s")
                elif secs > 0:
                    meta.append(f"Duration {secs}s")
            except Exception:
                pass
            conv = str(task.get("conversation_id", ""))
            if conv:
                meta.append(f"Chat {conv[-6:]}")
            result = str(task.get("result", ""))
            if result:
                meta.append(result[:100])
            if meta:
                meta_lbl = QLabel("  •  ".join(meta))
                meta_lbl.setObjectName("Muted")
                meta_lbl.setWordWrap(True)
                layout.addWidget(meta_lbl)
            inspect = QPushButton("Inspect")
            inspect.clicked.connect(
                lambda checked=False, t=dict(task): self.inspect_task(t))
            layout.addWidget(inspect)
        except Exception:
            pass
        return card

    def inspect_task(self, task):
        """Detailed inspection: full fields, steps, history, subtasks."""
        try:
            from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QVBoxLayout as _VL
            lines = [f"Title: {task.get('title', '')}",
                     f"Status: {task.get('status', '')}",
                     f"Priority: {task.get('priority', '')}",
                     f"Created: {task.get('created', '')}",
                     f"Updated: {task.get('updated', '')}",
                     f"Conversation: {task.get('conversation_id', '')}",
                     "", f"Description: {task.get('description', '')}"]
            steps = task.get("steps", []) or []
            if steps:
                lines.append("")
                lines.append("Steps:")
                for i, step in enumerate(steps, 1):
                    mark = "✓" if i <= int(task.get("current_step", 0) or 0) else "·"
                    lines.append(f"  {mark} {step}")
            if task.get("result"):
                lines.append("")
                lines.append(f"Result: {task.get('result')}")
            try:
                from src.core.task_decomposition import SubtaskStore
                store = SubtaskStore()
                subs = store.for_goal(task.get("id", ""))
                if subs:
                    lines.append("")
                    lines.append("Linked subtasks:")
                    for tid, info in subs.items():
                        lines.append(f"  [{info.get('status', '?')}] {tid[:8]}")
            except Exception:
                pass
            try:
                from src.core.task_checkpoint import TaskCheckpointStore
                history = [c for c in TaskCheckpointStore().recent(limit=50)
                           if isinstance(c, dict)]
                if history:
                    lines.append("")
                    lines.append("Recent execution history:")
                    for cp in history[:5]:
                        lines.append(f"  [{cp.get('status', '?')}] {cp.get('title', '')}")
            except Exception:
                pass
            dlg = QDialog(self)
            dlg.setWindowTitle("Task inspection")
            dlg.resize(560, 480)
            layout = _VL(dlg)
            browser = QTextBrowser()
            browser.setObjectName("MessageText")
            browser.setPlainText("\n".join(lines))
            layout.addWidget(browser)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dlg.reject)
            layout.addWidget(buttons)
            dlg.exec()
        except Exception as exc:
            self.show_toast(f"Inspection failed: {exc}")

    # --------------------------------------------------------
    # Chat
    # --------------------------------------------------------

    def build_chat(self):
        page = QWidget()

        root = QHBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = QFrame()
        left.setObjectName("ChatListPanel")
        left.setFixedWidth(238)

        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 14, 12, 14)

        top = QHBoxLayout()

        title = QLabel("Chats")
        title.setObjectName("PanelTitle")
        top.addWidget(title)

        self.chat_count = QLabel("")
        self.chat_count.setObjectName("Muted")
        top.addWidget(self.chat_count)

        top.addStretch()

        clear_all = QToolButton()
        clear_all.setText("🗑")
        clear_all.setToolTip("Delete ALL conversations (asks first)")
        clear_all.setObjectName("DangerAction")
        clear_all.setFixedSize(34, 34)
        clear_all.clicked.connect(self.delete_all_chats)
        top.addWidget(clear_all)

        plus = QPushButton("+")
        plus.setFixedSize(34, 34)
        plus.clicked.connect(self.new_chat)
        top.addWidget(plus)

        ll.addLayout(top)

        self.chat_search = QLineEdit()
        self.chat_search.setPlaceholderText("Search conversations...")
        self.chat_search.textChanged.connect(
            self.refresh_chat_list
        )
        ll.addWidget(self.chat_search)

        self.chat_list = QListWidget()
        self.chat_list.setObjectName("ConversationList")
        self.chat_list.itemClicked.connect(
            self.select_conversation
        )
        ll.addWidget(self.chat_list, 1)

        root.addWidget(left)

        conversation = QFrame()
        conversation.setObjectName("ConversationPanel")

        cl = QVBoxLayout(conversation)
        cl.setContentsMargins(24, 18, 24, 18)
        cl.setSpacing(10)

        title_row = QHBoxLayout()

        self.chat_title = QLabel("New conversation")
        self.chat_title.setObjectName("ConversationTitle")
        self.chat_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_row.addWidget(self.chat_title, 1)

        # Command-center visibility: which model is answering.
        self.chat_model_label = QLabel("model: …")
        self.chat_model_label.setObjectName("ToolStatus")
        title_row.addWidget(self.chat_model_label)

        task_btn = QToolButton()
        task_btn.setText("+ Task")
        task_btn.setToolTip("Create a task from the composer text (or the last message)")
        task_btn.clicked.connect(self.create_task_from_chat)
        task_btn.setObjectName("ChatAction")
        title_row.addWidget(task_btn)

        self.auto_read_button = QToolButton()
        self.auto_read_button.setText("🔊")
        self.auto_read_button.setCheckable(True)
        self.auto_read_button.setChecked(bool(self.settings.get("auto_read", False)))
        self.auto_read_button.setToolTip("Read replies aloud automatically")
        self.auto_read_button.setObjectName("ChatAction")
        self.auto_read_button.clicked.connect(self.toggle_auto_read)
        title_row.addWidget(self.auto_read_button)

        copy_btn = QToolButton()
        copy_btn.setText("Copy")
        copy_btn.setToolTip("Copy full conversation as plain text")
        copy_btn.clicked.connect(self.copy_chat)
        copy_btn.setObjectName("ChatAction")
        title_row.addWidget(copy_btn)

        export_btn = QToolButton()
        export_btn.setText("Export")
        export_btn.setToolTip("Export conversation as Markdown file")
        export_btn.clicked.connect(self.export_conversation)
        export_btn.setObjectName("ChatAction")
        title_row.addWidget(export_btn)

        rename = QToolButton()
        rename.setText("Rename")
        rename.clicked.connect(self.rename_chat)
        rename.setObjectName("ChatAction")
        title_row.addWidget(rename)

        delete = QToolButton()
        delete.setText("Delete")
        delete.clicked.connect(self.delete_chat)
        delete.setObjectName("DangerAction")
        title_row.addWidget(delete)

        popout = QToolButton()
        popout.setText("🗗")
        popout.setToolTip("Open this chat in its own window")
        popout.clicked.connect(self.pop_out_chat)
        popout.setObjectName("ChatAction")
        title_row.addWidget(popout)

        cl.addLayout(title_row)

        # Context indicators: project, mode, memory, tools.
        self.chat_context = QLabel("")
        self.chat_context.setObjectName("Muted")
        self.chat_context.setWordWrap(True)
        cl.addWidget(self.chat_context)

        self.chat_scroll = QScrollArea()
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setObjectName("ChatScroll")

        self.chat_content = QWidget()
        self.chat_layout = QVBoxLayout(self.chat_content)
        self.chat_layout.setContentsMargins(20, 20, 20, 20)
        self.chat_layout.setSpacing(12)
        self.chat_layout.addStretch()

        self.chat_scroll.setWidget(self.chat_content)

        cl.addWidget(self.chat_scroll, 1)

        # Feature 11: jump-to-bottom button
        self.jump_btn = QPushButton("Latest", self.chat_scroll)
        self.jump_btn.setObjectName("JumpButton")
        self.jump_btn.setFixedSize(80, 28)
        self.jump_btn.clicked.connect(self.scroll_chat_bottom)
        self.jump_btn.hide()
        def _on_scroll_val(value):
            bar = self.chat_scroll.verticalScrollBar()
            show = value < bar.maximum() - 60 and bar.maximum() > 100
            self.jump_btn.setVisible(show)
            if show:
                self.jump_btn.move(
                    self.chat_scroll.width() - 90,
                    self.chat_scroll.height() - 44,
                )
        self.chat_scroll.verticalScrollBar().valueChanged.connect(_on_scroll_val)

        # ── Elite Mode banner ─────────────────────────────────────────
        self.elite_banner = QLabel("⚡ ELITE MODE ⚡")
        self.elite_banner.setObjectName("EliteBanner")
        self.elite_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.elite_banner.setVisible(False)
        cl.addWidget(self.elite_banner)

        composer = QFrame()
        composer.setObjectName("Composer")

        compose_layout = QVBoxLayout(composer)
        compose_layout.setContentsMargins(12, 8, 12, 8)
        compose_layout.setSpacing(6)

        # Row 0: attachment chips, each with its own remove button.
        # Hidden entirely when there is nothing attached.
        self.chips_container = QWidget()
        self.chips_row = QHBoxLayout(self.chips_container)
        self.chips_row.setContentsMargins(0, 0, 0, 0)
        self.chips_row.setSpacing(6)
        self.chips_container.setVisible(False)
        compose_layout.addWidget(self.chips_container)

        # Row 1: input + send side by side.
        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self.input = QTextEdit()
        self.input.setPlaceholderText(
            "Ask Talven anything about your project..."
        )
        self.input.setMinimumHeight(64)
        self.input.setMaximumHeight(140)
        self.input.installEventFilter(self)
        input_row.addWidget(self.input, 1)

        self.send_button = QToolButton()
        self.send_button.setText("➤")
        self.send_button.setObjectName("PrimaryButton")
        self.send_button.setToolTip("Send message (Ctrl+Enter)")
        self.send_button.setFixedSize(44, 44)
        self.send_button.clicked.connect(self.send_message)
        input_row.addWidget(
            self.send_button, 0, Qt.AlignmentFlag.AlignBottom)

        compose_layout.addLayout(input_row)

        # Row 2: compact toolbar — one attach button, mode, stop.
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        def _tool_button(text, tooltip, object_name="ComposerAction"):
            btn = QToolButton()
            btn.setText(text)
            btn.setObjectName(object_name)
            btn.setToolTip(tooltip)
            btn.setFixedHeight(30)
            return btn

        attach_btn = _tool_button("📎 Attach", "Attach files or a folder as read-only context")
        attach_menu = QMenu(attach_btn)
        files_action = attach_menu.addAction("Attach files…")
        files_action.triggered.connect(self.attach_files)
        folder_action = attach_menu.addAction("Attach folder…")
        folder_action.triggered.connect(self.attach_folder)
        attach_btn.setMenu(attach_menu)
        attach_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        toolbar.addWidget(attach_btn)

        capture_btn = _tool_button("📷", "Screenshot the foreground window into this chat")
        capture_btn.clicked.connect(self.capture_window_to_chat)
        toolbar.addWidget(capture_btn)

        self.mode_button = _tool_button("Dev", "Toggle between Developer and Chatbot mode", "ModeButton")
        self.mode_button.setCheckable(True)
        self.mode_button.setChecked(False)
        self.mode_button.clicked.connect(self.toggle_mode)
        toolbar.addWidget(self.mode_button)

        self.work_mode_selector = QComboBox()
        self.work_mode_selector.addItems(["Ask", "Plan", "Build", "Review", "Uncensored"])
        default_work_mode = self.settings.get("work_mode", "")
        if default_work_mode not in {"Ask", "Plan", "Build", "Review", "Uncensored"}:
            default_work_mode = {"Read-only": "Ask", "Balanced": "Plan", "Full project": "Build"}.get(
                self.settings.get("autonomy_level"), "Build")
        self.work_mode_selector.setCurrentText(default_work_mode)
        self.work_mode_selector.setToolTip(
            "Ask explains, Plan researches without edits, Build works autonomously, "
            "Review inspects changes, Uncensored combines all four capabilities with "
            "direct answers (still requires approval to write or run commands)."
        )
        self.work_mode_selector.setMaximumWidth(130)
        toolbar.addWidget(self.work_mode_selector)

        self.coding_workflow_selector = QComboBox()
        self.coding_workflow_selector.addItems(["Auto", "Sprint", "Project", "Mission"])
        saved_workflow = self.settings.get("coding_workflow", "Auto")
        self.coding_workflow_selector.setCurrentText(
            saved_workflow if saved_workflow in {"Auto", "Sprint", "Project", "Mission"} else "Auto"
        )
        self.coding_workflow_selector.setToolTip(
            "Coding workflow: Auto chooses by request scope; Sprint writes a bounded feature directly; "
            "Project reads relevant existing code first; Mission enables long autonomous task planning."
        )
        self.coding_workflow_selector.setMaximumWidth(105)
        toolbar.addWidget(self.coding_workflow_selector)

        # Mode controls permissions; profile controls the local-model budget.
        self.model_profile_selector = QComboBox()
        self.model_profile_selector.addItem("Quick", "quick")
        self.model_profile_selector.addItem("Balanced", "balanced")
        self.model_profile_selector.addItem("Coding", "coding")
        self.model_profile_selector.addItem("Low-RAM", "low_ram")
        saved_profile = self.settings.get("model_profile", "balanced")
        profile_index = self.model_profile_selector.findData(saved_profile)
        self.model_profile_selector.setCurrentIndex(max(profile_index, 0))
        self.model_profile_selector.setToolTip(
            "Local model profile. Response budget applies now; context and threads apply after server restart."
        )
        self.model_profile_selector.setMaximumWidth(105)
        toolbar.addWidget(self.model_profile_selector)

        self.model_role_selector = QComboBox()
        self.model_role_selector.addItem("Coding", "coding")
        self.model_role_selector.addItem("Reasoning", "reasoning")
        saved_role = self.settings.get("chat_model_role", "coding")
        self.model_role_selector.setCurrentIndex(max(self.model_role_selector.findData(saved_role), 0))
        self.model_role_selector.setToolTip(
            "Coding uses Talven's Qwen endpoint. Reasoning uses Phi-4 only after its Models card reports READY."
        )
        self.model_role_selector.setMaximumWidth(105)
        toolbar.addWidget(self.model_role_selector)

        toolbar.addStretch()

        self.perf_label = QLabel("")
        self.perf_label.setObjectName("Muted")
        self.perf_label.setToolTip("Last turn: total time, tokens, tokens/sec")
        toolbar.addWidget(self.perf_label)

        self.stop_button = _tool_button("■ Stop", "Stop generation")
        self.stop_button.setEnabled(False)
        # The stop button only appears while the visible chat runs.
        self.stop_button.setVisible(False)
        self.stop_button.clicked.connect(self.stop_generation)
        toolbar.addWidget(self.stop_button)

        compose_layout.addLayout(toolbar)

        cl.addWidget(composer)

        root.addWidget(conversation, 1)

        return page

    def update_elite_banner(self, active: bool) -> None:
        """Show or hide the gold ELITE MODE banner above the composer."""
        if hasattr(self, "elite_banner"):
            self.elite_banner.setVisible(bool(active))

    def eventFilter(self, obj, event):
        if obj is self.input:
            if event.type() == event.Type.KeyPress:
                key = event.key()
                mods = event.modifiers()
                ctrl = Qt.KeyboardModifier.ControlModifier
                shift = Qt.KeyboardModifier.ShiftModifier

                # Ctrl+Enter always sends
                if key == Qt.Key.Key_Return and mods & ctrl:
                    self.send_message()
                    return True

                # Enter alone sends (when enter_to_send is enabled)
                if key == Qt.Key.Key_Return and not (mods & shift) and not (mods & ctrl):
                    if self.settings.get("enter_to_send", True):
                        self.send_message()
                        return True

                # Shift+Enter inserts newline
                if key == Qt.Key.Key_Return and mods & shift:
                    cursor = self.input.textCursor()
                    cursor.insertText("\n")
                    return True

        return super().eventFilter(obj, event)

    # --------------------------------------------------------
    # Projects
    # --------------------------------------------------------

    def build_projects(self):
        # Projects as first-class objects: cards with live stats plus a
        # detail view (Overview / Files / Tasks / Memories / Outputs /
        # Activity) for the current project. Never an empty white panel.
        page = QWidget()

        root = QVBoxLayout(page)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(12)

        self._page_header(
            root, "Projects",
            "Every known workspace with health, activity, and detail views.",
            actions=[
                ("Open project", self.choose_project, False),
                ("New from template", self.new_from_template, True),
            ],
        )

        cards_title = QLabel("Known projects")
        cards_title.setObjectName("SectionTitle")
        root.addWidget(cards_title)

        self.project_cards_scroll = QScrollArea()
        self.project_cards_scroll.setWidgetResizable(True)
        self.project_cards_scroll.setObjectName("ChatScroll")
        self.project_cards_scroll.setMaximumHeight(210)
        self.project_cards_container = QWidget()
        self.project_cards_layout = QHBoxLayout(self.project_cards_container)
        self.project_cards_layout.setContentsMargins(0, 0, 0, 0)
        self.project_cards_layout.setSpacing(12)
        self.project_cards_scroll.setWidget(self.project_cards_container)
        root.addWidget(self.project_cards_scroll)

        detail_title = QLabel("Current project")
        detail_title.setObjectName("SectionTitle")
        root.addWidget(detail_title)

        self.project_tabs = QTabWidget()
        root.addWidget(self.project_tabs, 1)

        # Overview tab
        overview_tab = QWidget()
        overview_layout = QVBoxLayout(overview_tab)
        self.project_overview = QTextBrowser()
        self.project_overview.setObjectName("MessageText")
        overview_layout.addWidget(self.project_overview)
        self.project_tabs.addTab(overview_tab, "Overview")

        # Files tab (existing explorer + preview, preserved)
        files_tab = QWidget()
        files_root = QHBoxLayout(files_tab)
        files_root.setContentsMargins(0, 0, 0, 0)
        files_root.setSpacing(0)

        explorer = QFrame()
        explorer.setObjectName("ExplorerPanel")
        explorer.setMinimumWidth(320)

        el = QVBoxLayout(explorer)
        el.setContentsMargins(16, 16, 16, 16)

        title = QLabel("Project Explorer")
        title.setObjectName("PanelTitle")
        el.addWidget(title)

        path = QLabel(str(self.project_path))
        path.setObjectName("Muted")
        path.setWordWrap(True)
        el.addWidget(path)
        self.project_label = path

        self.project_tree = QTreeWidget()
        self.project_tree.setHeaderHidden(True)
        self.project_tree.itemClicked.connect(
            self.preview_project_file
        )
        el.addWidget(self.project_tree, 1)

        files_root.addWidget(explorer, 1)

        preview = QFrame()
        preview.setObjectName("PreviewPanel")

        pl = QVBoxLayout(preview)
        pl.setContentsMargins(18, 18, 18, 18)

        self.preview_title = QLabel("File preview")
        self.preview_title.setObjectName("PanelTitle")
        pl.addWidget(self.preview_title)

        self.preview = QTextBrowser()
        self.preview.setObjectName("CodePreview")
        pl.addWidget(self.preview, 1)

        files_root.addWidget(preview, 2)
        self.project_tabs.addTab(files_tab, "Files")

        # Tasks tab
        tasks_tab = QWidget()
        tasks_layout = QVBoxLayout(tasks_tab)
        self.project_tasks_list = QListWidget()
        self.project_tasks_list.setObjectName("RecentList")
        tasks_layout.addWidget(self.project_tasks_list)
        self.project_tabs.addTab(tasks_tab, "Tasks")

        # Memories tab
        mem_tab = QWidget()
        mem_layout = QVBoxLayout(mem_tab)
        self.project_memory_list = QListWidget()
        self.project_memory_list.setObjectName("RecentList")
        mem_layout.addWidget(self.project_memory_list)
        self.project_tabs.addTab(mem_tab, "Memories")

        # Outputs tab
        out_tab = QWidget()
        out_layout = QVBoxLayout(out_tab)
        self.project_outputs_list = QListWidget()
        self.project_outputs_list.setObjectName("RecentList")
        out_layout.addWidget(self.project_outputs_list)
        self.project_tabs.addTab(out_tab, "Outputs")

        # Activity tab
        act_tab = QWidget()
        act_layout = QVBoxLayout(act_tab)
        self.project_activity_list = QListWidget()
        self.project_activity_list.setObjectName("RecentList")
        act_layout.addWidget(self.project_activity_list)
        self.project_tabs.addTab(act_tab, "Activity")

        return page

    def refresh_projects(self):
        if not hasattr(self, "project_cards_layout"):
            return
        # The current project is always known, even before first register.
        try:
            self._register_project(self.project_path)
        except Exception:
            pass
        while self.project_cards_layout.count():
            item = self.project_cards_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        try:
            known = self._project_registry()
        except Exception:
            known = []
        seen = set()
        cards = []
        for entry in known:
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            if entry["path"] in seen:
                continue
            seen.add(entry["path"])
            cards.append(entry)
        current = str(Path(self.project_path).resolve())
        if current not in seen:
            cards.insert(0, {"path": current, "name": Path(current).name,
                             "last_open": time.time()})
        buckets, _goals = self._task_lists()
        active_count = len(buckets["active"])
        mem_entries = self._memory_entries()
        if not cards:
            self._empty_state(
                self.project_cards_layout,
                "No projects yet. Open a project folder or create one from a template.",
                actions=[("Open project", self.choose_project, True)],
            )
        for entry in cards[:12]:
            self.project_cards_layout.addWidget(
                self._make_project_card(entry, active_count, mem_entries))
        self.project_cards_layout.addStretch()
        self._refresh_project_detail(active_count, mem_entries)

    def _make_project_card(self, entry, active_count, mem_entries):
        path = str(entry.get("path", ""))
        name = str(entry.get("name") or Path(path).name if path else "Unknown")
        card = QFrame()
        card.setObjectName("InfoCard")
        card.setMinimumWidth(250)
        card.setMaximumWidth(300)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        title = QLabel(name)
        title.setObjectName("CardTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        current = path == str(Path(self.project_path).resolve())
        status = QLabel("● Current" if current else "○ Known")
        status.setObjectName("ToolStatus" if current else "Muted")
        layout.addWidget(status)
        try:
            stats = self._project_stats(path) if Path(path).exists() else {"files": 0, "last_activity": "—"}
        except Exception:
            stats = {"files": 0, "last_activity": "—"}
        hits = sum(1 for m in mem_entries if name.lower() in m.get("text", "").lower()) if name else 0
        mem_line = "1 related memory" if hits == 1 else f"{hits} related memories"
        for line in (f"{stats['files']:,} files",
                     f"{active_count} workspace active task(s)",
                     mem_line,
                     f"Last activity: {stats['last_activity']}"):
            lbl = QLabel(line)
            lbl.setObjectName("Muted")
            layout.addWidget(lbl)
        if not current:
            open_btn = QPushButton("Open")
            open_btn.clicked.connect(
                lambda checked=False, p=path: self.open_registered_project(p))
            layout.addWidget(open_btn)
        return card

    def open_registered_project(self, path):
        try:
            if not Path(path).exists():
                self.show_toast("That project folder no longer exists.")
                return
            self.project_path = Path(path)
            self.settings["project_path"] = str(path)
            write_json(SETTINGS_FILE, self.settings)
            self._register_project(path)
            if self.agent is not None:
                try:
                    self.agent.project_path = str(path)
                except Exception:
                    pass
            if hasattr(self, "header_project"):
                self.header_project.setText(Path(path).name)
            if hasattr(self, "project_label"):
                self.project_label.setText(str(path))
            self.refresh_project_tree()
            self.refresh_projects()
            self.log_activity(f"Opened project: {Path(path).name}")
        except Exception as exc:
            self.show_toast(f"Could not open project: {exc}")

    def _refresh_project_detail(self, active_count, mem_entries):
        name = self.project_path.name
        # Overview
        try:
            if hasattr(self, "project_overview"):
                stats = self._project_stats(self.project_path)
                lines = [f"<h2>{name}</h2>",
                         f"<p>{self.project_path}</p>",
                         f"<p><b>Files:</b> {stats['files']:,} &nbsp; "
                         f"<b>Last activity:</b> {stats['last_activity']}</p>",
                         f"<p><b>Workspace active tasks:</b> {active_count} &nbsp; "
                         f"<b>Related memories:</b> "
                         f"{sum(1 for m in mem_entries if name.lower() in m.get('text', '').lower())}</p>"]
                try:
                    from src.core.project_profile import ProjectProfiler
                    profile = ProjectProfiler().profile(self.project_path).to_dict()
                    langs = profile.get("languages", [])
                    lines.append(f"<p><b>Languages:</b> {', '.join(langs) if langs else '—'} &nbsp; "
                                 f"<b>Framework:</b> {profile.get('framework') or '—'}</p>")
                    lines.append(f"<p><b>Tests:</b> {profile.get('test_command') or 'not detected'} &nbsp; "
                                 f"<b>Lint:</b> {profile.get('lint_command') or 'not detected'}</p>")
                except Exception:
                    pass
                self.project_overview.setHtml("".join(lines))
        except Exception:
            pass
        # Tasks
        try:
            if hasattr(self, "project_tasks_list"):
                self.project_tasks_list.clear()
                buckets, goals = self._task_lists()
                shown = 0
                for task in (buckets["active"] + buckets["pending"])[:20]:
                    self.project_tasks_list.addItem(
                        f"[{task.get('status', '?').upper()}] {task.get('title', '')}")
                    shown += 1
                for goal in [g for g in goals if isinstance(g, dict)
                             and g.get("status") in ("active", "pending")][:10]:
                    self.project_tasks_list.addItem(
                        f"🎯 {goal.get('title', '')} ({goal.get('progress', 0)}%)")
                    shown += 1
                if not shown:
                    self.project_tasks_list.addItem("No active tasks — create one from the Tasks page.")
        except Exception:
            pass
        # Memories
        try:
            if hasattr(self, "project_memory_list"):
                self.project_memory_list.clear()
                hits = [m for m in mem_entries if name.lower() in m.get("text", "").lower()]
                for m in hits[:30]:
                    self.project_memory_list.addItem(f"{m.get('stamp', '')}  {m.get('text', '')[:140]}")
                if not hits:
                    self.project_memory_list.addItem("No memories mention this project yet.")
        except Exception:
            pass
        # Outputs
        try:
            if hasattr(self, "project_outputs_list"):
                self.project_outputs_list.clear()
                outputs = self._recent_artifacts(20)
                for item in outputs:
                    self.project_outputs_list.addItem(
                        f"{item.get('path', '')}  •  {item.get('stamp', '')}")
                if not outputs:
                    self.project_outputs_list.addItem("No outputs recorded yet.")
        except Exception:
            pass
        # Activity
        try:
            if hasattr(self, "project_activity_list"):
                self.project_activity_list.clear()
                hits = [e for e in (self._activity_log or [])
                        if name.lower() in e.get("text", "").lower()][:20]
                for e in hits:
                    self.project_activity_list.addItem(f"[{e.get('ts', '')}] {e.get('text', '')}")
                if not hits:
                    self.project_activity_list.addItem("No logged activity mentions this project yet.")
        except Exception:
            pass

    # --------------------------------------------------------
    # Memory
    # --------------------------------------------------------

    def build_memory(self):
        # Talven's brain: categories, search, filters, statistics,
        # timestamps, and source tracking — an intelligence database.
        page = QWidget()

        root = QVBoxLayout(page)
        root.setContentsMargins(28, 22, 28, 22)
        root.setSpacing(12)

        self._page_header(
            root, "Memory",
            "What Talven retains between conversations, organized by category.",
            actions=[
                ("+ Add memory", self.add_memory, True),
                ("+ Learn URL", self.learn_url_dialog, False),
                ("Refresh", self.refresh_memory, False),
            ],
        )

        self.memory_stats = QLabel("")
        self.memory_stats.setObjectName("Muted")
        self.memory_stats.setWordWrap(True)
        root.addWidget(self.memory_stats)

        filter_row = QHBoxLayout()
        self.memory_category = QComboBox()
        self.memory_category.addItems(self.MEMORY_CATEGORIES)
        self.memory_category.currentTextChanged.connect(self._on_memory_filter)
        filter_row.addWidget(self.memory_category)
        self.memory_search = QLineEdit()
        self.memory_search.setPlaceholderText("Search memories…")
        self.memory_search.textChanged.connect(self._on_memory_filter)
        filter_row.addWidget(self.memory_search, 1)
        root.addLayout(filter_row)

        self.memory_list = QListWidget()
        self.memory_list.setObjectName("MemoryList")
        root.addWidget(self.memory_list, 1)

        bottom = QHBoxLayout()
        delete = QPushButton("Delete selected")
        delete.clicked.connect(self.delete_memory)
        bottom.addWidget(delete)
        bottom.addStretch()
        root.addLayout(bottom)

        self._memory_view: list[dict] = []
        self._memory_filter = "All"
        self._memory_search_text = ""
        return page

    def learn_url_dialog(self):
        """One-click web learning: fetch → summarize → Knowledge memory."""
        url, ok = QInputDialog.getText(
            self, "Learn a web page", "URL:")
        if not ok or not url.strip():
            return
        if self.agent is None:
            self.show_toast("Agent is still starting — try again in a moment.")
            return
        try:
            result = self.agent.execute_tool("learn_url", {"url": url.strip()})
        except Exception as exc:
            self.show_toast(f"Could not learn that page: {exc}", kind="error")
            return
        if result.get("success"):
            self.refresh_memory()
            self.show_toast("Page learned and stored as Knowledge.", kind="success")
            self.log_activity(f"Learned URL: {url.strip()[:100]}")
        else:
            self.show_toast(f"Could not learn that page: {result.get('error', '')[:120]}",
                            kind="error")

    def _reflection_llm(self, agent):
        """One cheap LLM pass over recent activity → stored lessons.
        Returns (saved_count, error_or_empty). Thread-safe (no widgets)."""
        entries = (getattr(self, "_activity_log", []) or [])[:40]
        activity_text = "\n".join(
            f"[{e.get('category', '')}] {e.get('text', '')}" for e in entries)
        if not activity_text.strip():
            return 0, "nothing to reflect on"
        past = []
        try:
            import json as _json
            decisions_path = DATA / "decisions.json"
            if decisions_path.exists():
                raw = _json.loads(decisions_path.read_text(encoding="utf-8"))
                past = raw[:10] if isinstance(raw, list) else []
        except Exception:
            pass
        prompt = (
            "Reflect briefly on this recent Talven activity and list up to 5 "
            "durable lessons (workflows that worked, mistakes to avoid, user "
            "preferences). Reply ONLY as short bullet lines, no padding.\n\n"
            "ACTIVITY:\n" + activity_text[:3000])
        if past:
            prompt += ("\n\nPAST DECISIONS:\n" + "\n".join(
                str(d.get("decision", "")) for d in past if isinstance(d, dict)
            )[:1000])
        summary = agent._llm_chat(
            [{"role": "user", "content": prompt}], temperature=0.2)
        saved = 0
        for line in str(summary).splitlines():
            lesson = line.strip("-• \t").strip()
            if len(lesson) > 12 and saved < 5:
                result = agent.execute_tool(
                    "remember", {"text": lesson[:300], "kind": "Learned Behaviors"})
                if result.get("success"):
                    saved += 1
        return saved, ""

    def run_reflection(self, manual=False, agent=None):
        """Think alone: review recent activity, decisions, and failures with
        one cheap LLM call and store durable lessons as Learned Behaviors."""
        worker_agent = agent or self.agent
        if worker_agent is None:
            self.show_toast("Agent is still starting.", kind="error")
            return
        self.log_activity("Reflection started (one quick model pass)…")

        def _do():
            try:
                saved, error = self._reflection_llm(worker_agent)
                if error == "nothing to reflect on":
                    QTimer.singleShot(
                        0, lambda: self.show_toast("Nothing to reflect on yet."))
                    return
                QTimer.singleShot(
                    0, lambda: self._reflection_done(saved, error))
            except Exception as exc:
                QTimer.singleShot(
                    0, lambda: self.show_toast(f"Reflection failed: {exc}",
                                              kind="error"))

        import threading as _threading
        _threading.Thread(target=_do, daemon=True).start()

    def _reflection_done(self, saved, error):
        if error:
            self.show_toast(f"Reflection failed: {error}", kind="error")
            return
        self.log_activity(f"Reflection complete: {saved} lesson(s) stored.")
        self.show_toast(f"Reflection stored {saved} lesson(s).",
                        kind="success" if saved else "normal")
        try:
            self.refresh_memory()
        except Exception:
            pass

    def capture_window_to_chat(self):
        """Screenshot the foreground window into the composer, plus the
        visible-window list as text the (text-only) model can use today."""
        try:
            from src.tools.desktop_operator import DesktopOperatorTool
            op = None
            if self.agent is not None and hasattr(self.agent, "tools"):
                try:
                    op = self.agent.tools.get("desktop_operator")
                except Exception:
                    op = None
            if op is None:
                op = DesktopOperatorTool(
                    bool(self.settings.get("desktop_operator_enabled", True)))
            shot = op.execute(None, {"action": "screenshot"})
            if not shot.get("success"):
                self.show_toast(
                    f"Capture failed: {str(shot.get('error', ''))[:100]}", kind="error")
                return
            path = str(shot.get("path", ""))
            if path:
                self.pending_attachments = list(
                    dict.fromkeys(self.pending_attachments + [path]))
                self._refresh_attachment_label()
            names = []
            try:
                windows = op.execute(None, {"action": "list_windows"})
                if windows.get("success"):
                    for window in (windows.get("windows", []) or [])[:15]:
                        title = window.get("title", "") if isinstance(window, dict) else str(window)
                        if title:
                            names.append(title)
            except Exception:
                pass
            note = f"\n({shot['note']})" if shot.get("note") else ""
            if names:
                prefix = (f"Attached a screenshot of the foreground window.{note}\n"
                          f"Visible windows include: {'; '.join(names[:10])}\n\nMy question: ")
            else:
                prefix = f"Attached a screenshot.{note}\n\nMy question: "
            self.navigate(1)
            if not self.input.toPlainText().strip():
                self.input.setPlainText(prefix)
            self.input.setFocus()
            self.show_toast("Screenshot attached — ask about it.", kind="success")
        except Exception as exc:
            self.show_toast(f"Capture failed: {exc}", kind="error")

    def _tick_chores(self):
        """Run due chores into their service conversations (observable,
        resumable, skippable when the previous run is still going)."""
        try:
            from src.core.chores import ChoreStore
            store = ChoreStore()
            try:
                self._seed_reflection_chore(store)
            except Exception:
                pass
            if self.provider is None:
                return
            for chore in store.list():
                try:
                    if not store.check_due(chore):
                        continue
                    if str(chore.get("kind", "prompt")) == "reflection":
                        self._run_reflection_chore(store, chore)
                    else:
                        self._run_prompt_chore(store, chore)
                except Exception as exc:
                    self.log_activity(f"Chore failed: {exc}")
        except Exception:
            pass

    def _seed_reflection_chore(self, store):
        names = [c.get("name") for c in store.list()]
        if "Nightly reflection" not in names:
            chore = store.add(
                "Nightly reflection",
                "Review today's activity and store durable lessons.",
                {"type": "interval", "minutes": 1440})
            chore["kind"] = "reflection"
            store.update(chore["id"], enabled=False, kind="reflection")
            self.log_activity(
                "Seeded a disabled 'Nightly reflection' chore — enable it in Tasks → Chores.")

    def _chore_service_conv(self, chore):
        title = f"Chore: {chore.get('name', 'task')}"
        for conversation in self.conversations:
            if conversation.get("title") == title:
                return conversation
        service = {"id": f"chore-{chore.get('id', int(time.time() * 1000))}",
                   "title": title, "created": time.time(),
                   "updated": time.time(), "messages": []}
        self.conversations.insert(0, service)
        return service

    def _run_prompt_chore(self, store, chore):
        service = self._chore_service_conv(chore)
        conv_id = service["id"]
        if self.workers.get(conv_id) is not None:
            self.log_activity(
                f"Chore '{chore.get('name')}' skipped — previous run still going.")
            return
        agent = self._conversation_agent(conv_id)
        if agent is None:
            return
        try:
            agent.work_mode = "Build"
        except Exception:
            pass
        prompt = str(chore.get("prompt", "")).strip()
        service["messages"].append({
            "role": "user",
            "content": f"[Scheduled chore — {time.strftime('%Y-%m-%d %H:%M')}]\n{prompt}",
            "timestamp": time.time()})
        service["updated"] = time.time()
        write_json(CONVERSATIONS_FILE, self.conversations)
        worker = AIWorker(agent, prompt, stream_enabled=False, conv_id=conv_id)
        self.workers[conv_id] = worker
        worker.token.connect(lambda tok, cid=conv_id: self.on_token(tok, cid))
        worker.activity.connect(lambda msg, cid=conv_id: self.on_activity(msg, cid))
        worker.finished.connect(lambda result, cid=conv_id: self.on_ai_finished(result, cid))
        store.mark_ran(chore)
        self.log_activity(f"Chore started: {chore.get('name')}")
        worker.start()
        self.refresh_chat_list()

    def _run_reflection_chore(self, store, chore):
        service = self._chore_service_conv(chore)
        agent = self._conversation_agent(service["id"])
        if agent is None:
            return
        store.mark_ran(chore)
        self.log_activity(f"Chore started: {chore.get('name')}")
        self.run_reflection(manual=False, agent=agent)

    def manage_chores(self):
        """Chore management dialog: list, add, toggle, run now, delete."""
        from src.core.chores import ChoreStore
        store = ChoreStore()
        dlg = QDialog(self)
        dlg.setWindowTitle("Chores — scheduled autonomous work")
        dlg.resize(620, 420)
        layout = QVBoxLayout(dlg)
        hint = QLabel("Interval chores run on a clock; file-watch chores run when listed files change. Runs land in a visible 'Chore: …' conversation and skip while the previous run is still going.")
        hint.setObjectName("Muted"); hint.setWordWrap(True)
        layout.addWidget(hint)
        chore_list = QListWidget()
        chore_list.setObjectName("RecentList")
        layout.addWidget(chore_list, 1)

        def refresh():
            chore_list.clear()
            for chore in store.list():
                state = "ON " if chore.get("enabled", True) else "OFF"
                last = chore.get("last_run", 0) or 0
                try:
                    seen = time.strftime("%m-%d %H:%M", time.localtime(float(last))) if last else "never"
                except Exception:
                    seen = "never"
                item = QListWidgetItem(
                    f"[{state}] {chore.get('name', '')} — {store.describe_trigger(chore)} "
                    f"(last: {seen}, runs: {chore.get('run_count', 0)})")
                item.setData(Qt.ItemDataRole.UserRole, chore.get("id", ""))
                chore_list.addItem(item)

        def selected_id():
            item = chore_list.currentItem()
            return item.data(Qt.ItemDataRole.UserRole) if item else ""

        def add_chore():
            name, ok = QInputDialog.getText(dlg, "New chore", "Name:")
            if not ok or not name.strip():
                return
            prompt, ok = QInputDialog.getMultiLineText(
                dlg, "New chore", "What should Talven do each time?")
            if not ok or not prompt.strip():
                return
            kind, ok = QInputDialog.getItem(
                dlg, "Trigger", "Run when:",
                ["Every N minutes", "When files change"], 0, False)
            if not ok:
                return
            if kind.startswith("Every"):
                minutes, ok = QInputDialog.getInt(
                    dlg, "Interval", "Minutes between runs:", 60, 1, 10080)
                if not ok:
                    return
                store.add(name.strip(), prompt.strip(),
                          {"type": "interval", "minutes": minutes})
            else:
                paths, ok = QInputDialog.getMultiLineText(
                    dlg, "Watch paths", "One file or folder per line:")
                if not ok or not paths.strip():
                    return
                store.add(name.strip(), prompt.strip(),
                          {"type": "filewatch",
                           "paths": [p.strip() for p in paths.splitlines() if p.strip()]})
            refresh()

        def toggle_chore():
            cid = selected_id()
            if not cid:
                return
            for chore in store.list():
                if chore.get("id") == cid:
                    store.update(cid, enabled=not chore.get("enabled", True))
                    break
            refresh()

        def run_now():
            cid = selected_id()
            if not cid:
                return
            for chore in store.list():
                if chore.get("id") == cid:
                    if str(chore.get("kind", "prompt")) == "reflection":
                        self._run_reflection_chore(store, chore)
                    else:
                        self._run_prompt_chore(store, chore)
                    break
            refresh()

        def delete_chore():
            cid = selected_id()
            if not cid:
                return
            store.remove(cid)
            refresh()

        buttons = QHBoxLayout()
        for label, handler in (("Add…", add_chore), ("Enable/Disable", toggle_chore),
                               ("Run now", run_now), ("Delete", delete_chore)):
            button = QPushButton(label)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        refresh()
        dlg.exec()

    def _on_memory_filter(self, *_args):
        try:
            self._memory_filter = self.memory_category.currentText()
            self._memory_search_text = self.memory_search.text().lower().strip()
        except Exception:
            pass
        self.refresh_memory()

    def delete_memory(self):
        row = self.memory_list.currentRow() if hasattr(self, "memory_list") else -1
        view = getattr(self, "_memory_view", [])
        if row < 0 or row >= len(view):
            return
        target = view[row]
        try:
            self.memory = [m for m in self.memory
                           if not (isinstance(m, dict)
                                   and str(m.get("text", "")) == target.get("text", "")
                                   and str(m.get("created", m.get("ts", ""))) == target.get("raw_stamp", ""))]
        except Exception:
            return
        write_json(MEMORY_FILE, self.memory)
        self.refresh_memory()
        self.refresh_all()

    def refresh_memory(self):
        if not hasattr(self, "memory_list"):
            return
        entries = self._memory_entries()
        # Attach raw stamp + category for filtering and deletion mapping.
        enriched = []
        raw_items = [m for m in (self.memory or []) if isinstance(m, dict)
                     and str(m.get("text", "")).strip()]
        for item, entry in zip(raw_items, entries):
            entry["raw_stamp"] = str(item.get("created", item.get("ts", "")))
            entry["category"] = self._memory_category(entry)
            enriched.append(entry)
        counts: dict[str, int] = {}
        for entry in enriched:
            counts[entry["category"]] = counts.get(entry["category"], 0) + 1
        try:
            parts = [f"{len(enriched)} total"]
            parts += [f"{cat}: {counts.get(cat, 0)}" for cat in self.MEMORY_CATEGORIES
                      if cat != "All" and counts.get(cat)]
            self.memory_stats.setText("  •  ".join(parts))
        except Exception:
            pass
        filt = getattr(self, "_memory_filter", "All")
        query = getattr(self, "_memory_search_text", "")
        view = [e for e in enriched
                if (filt == "All" or e["category"] == filt)
                and (not query or query in e["text"].lower())]
        self._memory_view = view
        self.memory_list.clear()
        for entry in view[:500]:
            self.memory_list.addItem(
                f"[{entry['stamp']}] [{entry['category']}] {entry['text'][:220]}")
        if not view:
            self.memory_list.addItem(
                "No memories match — add the first one with + Add memory.")

    # --------------------------------------------------------
    # Tools
    # --------------------------------------------------------

    def build_tools(self):
        # Tool command center: categories, search, health, usage, permissions.
        page = QWidget()

        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Tools",
            "Every capability available to the agent — health, usage, and permissions.",
            actions=[("Refresh", self.refresh_tools, False)],
        )

        self.tools_summary = QLabel("")
        self.tools_summary.setObjectName("Muted")
        self.tools_summary.setWordWrap(True)
        outer.addWidget(self.tools_summary)

        filter_row = QHBoxLayout()
        self.tools_category = QComboBox()
        self.tools_category.addItems(["All", "read", "write", "execute", "control"])
        self.tools_category.currentTextChanged.connect(self._on_tools_filter)
        filter_row.addWidget(self.tools_category)
        self.tools_search = QLineEdit()
        self.tools_search.setPlaceholderText("Search tools…")
        self.tools_search.textChanged.connect(self._on_tools_filter)
        filter_row.addWidget(self.tools_search, 1)
        outer.addLayout(filter_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("ChatScroll")

        self.tools_container = QWidget()
        self.tools_grid = QGridLayout(self.tools_container)
        self.tools_grid.setSpacing(12)
        scroll.setWidget(self.tools_container)
        outer.addWidget(scroll, 1)

        self._tools_perm_filter = "All"
        self._tools_search_text = ""
        return page

    def _on_tools_filter(self, *_args):
        try:
            self._tools_perm_filter = self.tools_category.currentText()
            self._tools_search_text = self.tools_search.text().lower().strip()
        except Exception:
            pass
        self.refresh_tools()

    def refresh_tools(self):
        if not hasattr(self, "tools_grid"):
            return
        while self.tools_grid.count():
            item = self.tools_grid.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        stats = self._tool_stats()
        tools = stats.get("tools", [])
        try:
            self.tools_summary.setText(
                f"{stats.get('available', 0)}/{stats.get('total', 0)} available  •  "
                f"{stats.get('runs', 0)} runs this session  •  "
                f"{stats.get('failures', 0)} failures")
        except Exception:
            pass
        perm = getattr(self, "_tools_perm_filter", "All")
        query = getattr(self, "_tools_search_text", "")

        def meta_of(tool):
            if isinstance(tool, dict) and "permission" in tool:
                return tool
            name = tool.get("name", "?") if isinstance(tool, dict) else str(tool)
            try:
                if self.agent is not None and hasattr(self.agent, "tools"):
                    return self.agent.tools.tool_metadata(name)
            except Exception:
                pass
            return {"name": name,
                    "description": tool.get("description", "") if isinstance(tool, dict) else "",
                    "permission": "read", "available": True,
                    "health": {"runs": 0, "failures": 0, "success_rate": 1.0,
                               "last_used": "", "last_error": ""}}

        shown = 0
        for tool in tools:
            meta = meta_of(tool)
            if perm != "All" and meta.get("permission") != perm:
                continue
            hay = (meta.get("name", "") + meta.get("description", "")).lower()
            if query and query not in hay:
                continue
            self.tools_grid.addWidget(self._make_tool_card(meta), shown // 2, shown % 2)
            shown += 1
        if not shown:
            lbl = QLabel("No tools match — adjust the search or configure providers in Settings.")
            lbl.setObjectName("Muted")
            self.tools_grid.addWidget(lbl, 0, 0)

    def _make_tool_card(self, meta):
        card = QFrame()
        card.setObjectName("ToolCard")
        layout = QVBoxLayout(card)
        layout.setSpacing(4)

        head = QHBoxLayout()
        name_label = QLabel(meta.get("name", "?"))
        name_label.setObjectName("ToolName")
        head.addWidget(name_label, 1)
        avail = bool(meta.get("available", True))
        dot = QLabel("● ON" if avail else "○ OFF")
        dot.setObjectName("ToolStatus" if avail else "Muted")
        head.addWidget(dot)
        layout.addLayout(head)

        desc = QLabel(str(meta.get("description", ""))[:220])
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        health = meta.get("health", {}) if isinstance(meta.get("health"), dict) else {}
        runs = health.get("runs", 0)
        rate = health.get("success_rate", 1.0)
        last_used = health.get("last_used") or "never"
        perm = meta.get("permission", "?")
        info = QLabel(f"Health {rate:.0%} ({runs} runs)  •  {perm}  •  Last used {last_used}")
        info.setObjectName("Muted")
        info.setWordWrap(True)
        layout.addWidget(info)
        if health.get("last_error"):
            err = QLabel(f"Last error: {health['last_error'][:120]}")
            err.setObjectName("Muted")
            err.setWordWrap(True)
            layout.addWidget(err)

        row = QHBoxLayout()
        diag = QPushButton("Diagnose")
        diag.clicked.connect(
            lambda checked=False, n=meta.get("name", ""): self.diagnose_tool(n))
        row.addWidget(diag)
        row.addStretch()
        layout.addLayout(row)
        return card

    def diagnose_tool(self, name):
        try:
            if self.agent is not None and hasattr(self.agent, "tools"):
                result = self.agent.execute_tool(
                    "developer", {"command": "tool_inspection"})
                tools = (result.get("tools") or result.get("report") or "")
                hits = [t for t in (self.agent.tools.tool_status().get("tools", []))
                        if t.get("name") == name]
                detail = hits[0] if hits else {"name": name}
                self.show_toast(
                    f"{name}: available={detail.get('available')} "
                    f"permission={detail.get('permission')} "
                    f"runs={detail.get('health', {}).get('runs', 0)} "
                    f"errors={detail.get('health', {}).get('last_error') or 'none'}")
                self.log_activity(f"Tool diagnosis: {name} -> {detail.get('health', {})}")
                return
        except Exception as exc:
            self.show_toast(f"Diagnosis failed: {exc}")

    # --------------------------------------------------------
    # Workspace: profile, plan/checkpoints, changes, terminal, tests, research
    # --------------------------------------------------------

    def build_workspace(self):
        # Artifacts: every file, image, report, asset, log, and export the
        # agent produces — with creation date, source task, previews, and
        # filtering. The operational tabs below stay available.
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Artifacts",
            "Files, images, code, reports, generated assets, logs, and exports — with source and previews.",
            actions=[("Refresh", self.refresh_artifacts, False)],
        )

        tabs = QTabWidget()
        self.workspace_tabs = tabs
        outer.addWidget(tabs, 1)

        profile_tab = QWidget(); profile_layout = QVBoxLayout(profile_tab)
        self.workspace_profile = QTextBrowser(); self.workspace_profile.setObjectName("MessageText")
        profile_layout.addWidget(self.workspace_profile)
        tabs.addTab(profile_tab, "Project")

        brief_tab = QWidget(); brief_layout = QVBoxLayout(brief_tab)
        brief_intro = QLabel("Give Talven the durable context that should guide every coding task in this project. These notes remain local and are included in normal and Elite agent work.")
        brief_intro.setObjectName("Muted"); brief_intro.setWordWrap(True)
        brief_layout.addWidget(brief_intro)
        self.brief_goal = QTextEdit(); self.brief_goal.setPlaceholderText("Product goal — what this project should achieve")
        self.brief_goal.setMaximumHeight(115)
        self.brief_conventions = QTextEdit(); self.brief_conventions.setPlaceholderText("Conventions — architecture, style, preferred libraries, testing expectations")
        self.brief_conventions.setMaximumHeight(150)
        self.brief_constraints = QTextEdit(); self.brief_constraints.setPlaceholderText("Constraints — privacy, compatibility, budget, things Talven must never change")
        self.brief_constraints.setMaximumHeight(150)
        for label, editor in (("Goal", self.brief_goal), ("Conventions", self.brief_conventions), ("Constraints", self.brief_constraints)):
            brief_layout.addWidget(QLabel(label)); brief_layout.addWidget(editor)
        brief_save = QPushButton("Save project brief"); brief_save.setObjectName("PrimaryButton"); brief_save.clicked.connect(self.save_project_brief)
        brief_layout.addWidget(brief_save); brief_layout.addStretch()
        tabs.addTab(brief_tab, "Project brief")

        plan_tab = QWidget(); plan_layout = QVBoxLayout(plan_tab)
        plan_layout.addWidget(QLabel("Interrupted or completed tasks can be reviewed and resumed from their checkpoint."))
        self.workspace_checkpoints = QListWidget(); self.workspace_checkpoints.setObjectName("ActivityList")
        plan_layout.addWidget(self.workspace_checkpoints, 1)
        resume = QPushButton("Resume selected checkpoint")
        resume.clicked.connect(self.resume_workspace_checkpoint)
        plan_layout.addWidget(resume)
        tabs.addTab(plan_tab, "Plan & recovery")

        evidence_tab = QWidget(); evidence_layout = QVBoxLayout(evidence_tab)
        evidence_intro = QLabel("Verified tool results and local evaluation outcomes. This is evidence from Talven actions, not model confidence.")
        evidence_intro.setObjectName("Muted"); evidence_intro.setWordWrap(True)
        evidence_layout.addWidget(evidence_intro)
        self.workspace_evidence = QTextEdit(); self.workspace_evidence.setReadOnly(True); self.workspace_evidence.setObjectName("TerminalOutput")
        evidence_layout.addWidget(self.workspace_evidence, 1)
        refresh_evidence = QPushButton("Refresh evidence")
        refresh_evidence.clicked.connect(self.refresh_workspace_evidence)
        evidence_layout.addWidget(refresh_evidence)
        tabs.addTab(evidence_tab, "Evidence")

        evaluation_tab = QWidget(); evaluation_layout = QVBoxLayout(evaluation_tab)
        evaluation_help = QLabel("Run a local repeatable scenario in an isolated Ask-mode agent. Results are saved without altering this chat or project files.")
        evaluation_help.setObjectName("Muted"); evaluation_help.setWordWrap(True)
        evaluation_layout.addWidget(evaluation_help)
        self.workspace_evaluation_list = QListWidget(); self.workspace_evaluation_list.setObjectName("ActivityList")
        evaluation_layout.addWidget(self.workspace_evaluation_list, 1)
        self.workspace_evaluation_result = QTextEdit(); self.workspace_evaluation_result.setReadOnly(True); self.workspace_evaluation_result.setMaximumHeight(180); self.workspace_evaluation_result.setObjectName("TerminalOutput")
        evaluation_layout.addWidget(self.workspace_evaluation_result)
        custom_form = QGroupBox("Custom scenario")
        custom_layout = QFormLayout(custom_form)
        self.evaluation_name = QLineEdit(); self.evaluation_name.setPlaceholderText("Example: Requirements file route")
        self.evaluation_request = QTextEdit(); self.evaluation_request.setPlaceholderText("Prompt sent to Talven"); self.evaluation_request.setMaximumHeight(70)
        self.evaluation_expected_text = QLineEdit(); self.evaluation_expected_text.setPlaceholderText("Optional phrase the response must contain")
        self.evaluation_expected_tool = QLineEdit(); self.evaluation_expected_tool.setPlaceholderText("Optional tool name, for example read_file")
        self.evaluation_profile = QComboBox()
        for label, value in (("Quick", "quick"), ("Balanced", "balanced"), ("Coding", "coding"), ("Low-RAM", "low_ram")):
            self.evaluation_profile.addItem(label, value)
        custom_layout.addRow("Name", self.evaluation_name)
        custom_layout.addRow("Prompt", self.evaluation_request)
        custom_layout.addRow("Required text", self.evaluation_expected_text)
        custom_layout.addRow("Expected tool", self.evaluation_expected_tool)
        custom_layout.addRow("Profile", self.evaluation_profile)
        save_custom = QPushButton("Save custom scenario"); save_custom.clicked.connect(self.save_workspace_evaluation)
        custom_layout.addRow("", save_custom)
        evaluation_layout.addWidget(custom_form)
        evaluation_actions = QHBoxLayout()
        self.workspace_run_evaluation = QPushButton("Run selected scenario"); self.workspace_run_evaluation.setObjectName("PrimaryButton"); self.workspace_run_evaluation.clicked.connect(self.run_workspace_evaluation)
        evaluation_refresh = QPushButton("Refresh results"); evaluation_refresh.clicked.connect(self.refresh_workspace_evaluations)
        evaluation_actions.addWidget(self.workspace_run_evaluation); evaluation_actions.addWidget(evaluation_refresh); evaluation_actions.addStretch()
        evaluation_layout.addLayout(evaluation_actions)
        tabs.addTab(evaluation_tab, "Evaluations")

        simulation_tab = QWidget(); simulation_layout = QVBoxLayout(simulation_tab)
        simulation_help = QLabel("Preview a simple request without running commands, changing files, controlling apps, or contacting a service. Talven marks every step that needs review or confirmation.")
        simulation_help.setObjectName("Muted"); simulation_help.setWordWrap(True)
        simulation_layout.addWidget(simulation_help)
        self.simulation_request = QTextEdit(); self.simulation_request.setPlaceholderText("Example: Run the tests, then inspect the project profile")
        self.simulation_request.setMaximumHeight(100); simulation_layout.addWidget(self.simulation_request)
        self.simulation_result = QTextEdit(); self.simulation_result.setReadOnly(True); self.simulation_result.setObjectName("TerminalOutput")
        simulation_layout.addWidget(self.simulation_result, 1)
        simulate_button = QPushButton("Simulate safely"); simulate_button.setObjectName("PrimaryButton"); simulate_button.clicked.connect(self.run_workspace_simulation)
        simulation_layout.addWidget(simulate_button)
        tabs.addTab(simulation_tab, "Simulation")

        changes_tab = QWidget(); changes_layout = QVBoxLayout(changes_tab)
        self.workspace_changes = QTextBrowser(); self.workspace_changes.setObjectName("MessageText")
        changes_layout.addWidget(self.workspace_changes, 1)
        change_actions = QHBoxLayout()
        review = QPushButton("Review current changes"); review.clicked.connect(self.review_workspace_changes)
        rollback = QPushButton("Rollback task changes"); rollback.clicked.connect(self.rollback_workspace_changes)
        accept = QPushButton("Coach: Accept"); accept.clicked.connect(lambda: self.record_coach_decision("accepted"))
        reject = QPushButton("Coach: Reject"); reject.clicked.connect(lambda: self.record_coach_decision("rejected"))
        request_changes = QPushButton("Coach: Request changes"); request_changes.clicked.connect(lambda: self.record_coach_decision("changes_requested"))
        change_actions.addWidget(review); change_actions.addWidget(rollback)
        change_actions.addWidget(accept); change_actions.addWidget(reject); change_actions.addWidget(request_changes)
        change_actions.addStretch()
        changes_layout.addLayout(change_actions)
        tabs.addTab(changes_tab, "Changes")

        artifacts_tab = QWidget(); artifacts_layout = QVBoxLayout(artifacts_tab)
        artifact_help = QLabel("Complete artifacts saved in the active project. Select a file to preview the real saved source with its creation date and source task.")
        artifact_help.setObjectName("Muted"); artifact_help.setWordWrap(True); artifacts_layout.addWidget(artifact_help)
        artifact_filter = QHBoxLayout()
        self.artifact_search = QLineEdit(); self.artifact_search.setPlaceholderText("Filter artifacts…")
        self.artifact_search.textChanged.connect(self._apply_artifact_filter)
        self.artifact_type = QComboBox()
        self.artifact_type.addItems(["All", "Code", "Images", "Docs", "Data", "Other"])
        self.artifact_type.currentTextChanged.connect(self._apply_artifact_filter)
        self.artifact_count = QLabel(""); self.artifact_count.setObjectName("Muted")
        artifact_filter.addWidget(self.artifact_search, 1)
        artifact_filter.addWidget(self.artifact_type)
        artifact_filter.addWidget(self.artifact_count)
        artifacts_layout.addLayout(artifact_filter)
        artifact_split = QSplitter(Qt.Orientation.Horizontal)
        self.workspace_artifact_list = QListWidget(); self.workspace_artifact_list.setObjectName("ActivityList")
        self.workspace_artifact_list.currentItemChanged.connect(self.open_workspace_artifact)
        artifact_split.addWidget(self.workspace_artifact_list)
        artifact_right = QWidget(); artifact_right_layout = QVBoxLayout(artifact_right); artifact_right_layout.setContentsMargins(8, 0, 0, 0)
        self.workspace_artifact_path = QLabel("Select an artifact"); self.workspace_artifact_path.setObjectName("Muted")
        self.workspace_artifact_meta = QLabel(""); self.workspace_artifact_meta.setObjectName("Muted"); self.workspace_artifact_meta.setWordWrap(True)
        self.workspace_artifact_source = QTextEdit(); self.workspace_artifact_source.setReadOnly(True); self.workspace_artifact_source.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap); self.workspace_artifact_source.setObjectName("TerminalOutput")
        artifact_actions = QHBoxLayout()
        copy_artifact = QPushButton("Copy complete file"); copy_artifact.clicked.connect(self.copy_workspace_artifact)
        refresh_artifacts = QPushButton("Refresh artifacts"); refresh_artifacts.clicked.connect(self.refresh_workspace_artifacts)
        artifact_actions.addWidget(copy_artifact); artifact_actions.addWidget(refresh_artifacts); artifact_actions.addStretch()
        artifact_right_layout.addWidget(self.workspace_artifact_path); artifact_right_layout.addWidget(self.workspace_artifact_meta); artifact_right_layout.addWidget(self.workspace_artifact_source, 1); artifact_right_layout.addLayout(artifact_actions)
        artifact_split.addWidget(artifact_right); artifact_split.setSizes([280, 820])
        artifacts_layout.addWidget(artifact_split, 1)
        tabs.addTab(artifacts_tab, "Artifacts")

        terminal_tab = QWidget(); terminal_layout = QVBoxLayout(terminal_tab)
        terminal_help = QLabel("Run approved development tools in the active project. For multiple steps, write one command per line; Talven runs them in sequence and stops at the first failure.")
        terminal_help.setObjectName("Muted"); terminal_help.setWordWrap(True); terminal_layout.addWidget(terminal_help)
        command_row = QHBoxLayout()
        self.workspace_command = QTextEdit(); self.workspace_command.setPlaceholderText("Example: python -m pytest tests -q\ngit status")
        self.workspace_command.setMaximumHeight(94)
        run_command = QPushButton("Run"); run_command.setObjectName("PrimaryButton"); run_command.clicked.connect(self.run_workspace_command)
        command_row.addWidget(self.workspace_command, 1); command_row.addWidget(run_command)
        terminal_layout.addLayout(command_row)
        terminal_quick = QHBoxLayout()
        for label, command in (("Git status", "git status"), ("Tests", "python -m pytest -q"), ("Python version", "python --version"), ("Install project", "pip install -r requirements.txt")):
            quick = QPushButton(label); quick.clicked.connect(lambda checked=False, value=command: self.run_terminal_quick(value)); terminal_quick.addWidget(quick)
        terminal_quick.addStretch(); terminal_layout.addLayout(terminal_quick)
        self.workspace_terminal_output = QTextEdit(); self.workspace_terminal_output.setReadOnly(True); self.workspace_terminal_output.setObjectName("MessageText")
        terminal_layout.addWidget(self.workspace_terminal_output, 1)
        self.workspace_terminal_history = QComboBox(); self.workspace_terminal_history.setPlaceholderText("Recent commands")
        self.workspace_terminal_history.activated.connect(self.select_terminal_history)
        terminal_layout.addWidget(self.workspace_terminal_history)
        tabs.addTab(terminal_tab, "Terminal")

        tests_tab = QWidget(); tests_layout = QVBoxLayout(tests_tab)
        self.workspace_test_summary = QLabel("Use the discovered project test/lint/build commands."); self.workspace_test_summary.setObjectName("Muted"); self.workspace_test_summary.setWordWrap(True)
        tests_layout.addWidget(self.workspace_test_summary)
        test_actions = QHBoxLayout()
        for label, action in (("Run tests", self.run_workspace_tests), ("Run lint", self.run_workspace_lint), ("Release check", self.run_workspace_release_check)):
            button = QPushButton(label); button.clicked.connect(action); test_actions.addWidget(button)
        test_actions.addStretch(); tests_layout.addLayout(test_actions)
        self.workspace_test_output = QTextEdit(); self.workspace_test_output.setReadOnly(True); self.workspace_test_output.setObjectName("MessageText")
        tests_layout.addWidget(self.workspace_test_output, 1)
        tabs.addTab(tests_tab, "Tests & release")

        health_tab = QWidget(); health_layout = QVBoxLayout(health_tab)
        health_intro = QLabel("Run real test, lint, and build commands to calculate project health. The score reflects evidence from this machine, not AI confidence.")
        health_intro.setObjectName("Muted"); health_intro.setWordWrap(True); health_layout.addWidget(health_intro)
        health_actions = QHBoxLayout()
        health_run = QPushButton("Run health check"); health_run.setObjectName("PrimaryButton"); health_run.clicked.connect(self.run_workspace_health)
        fix_green = QPushButton("Fix until green"); fix_green.clicked.connect(self.fix_until_green)
        health_actions.addWidget(health_run); health_actions.addWidget(fix_green); health_actions.addStretch(); health_layout.addLayout(health_actions)
        self.workspace_health_output = QTextBrowser(); self.workspace_health_output.setObjectName("MessageText"); health_layout.addWidget(self.workspace_health_output, 1)
        tabs.addTab(health_tab, "Project health")

        brain_tab = QWidget(); brain_layout = QVBoxLayout(brain_tab)
        brain_intro = QLabel("A local architecture map built from the actual project structure, stack, commands, and files that need attention. Refresh it whenever the project changes.")
        brain_intro.setObjectName("Muted"); brain_intro.setWordWrap(True); brain_layout.addWidget(brain_intro)
        brain_refresh = QPushButton("Refresh project brain"); brain_refresh.clicked.connect(self.refresh_project_brain); brain_layout.addWidget(brain_refresh)
        self.workspace_brain_output = QTextBrowser(); self.workspace_brain_output.setObjectName("MessageText"); brain_layout.addWidget(self.workspace_brain_output, 1)
        tabs.addTab(brain_tab, "Project brain")

        desktop_tab = QWidget(); desktop_layout = QVBoxLayout(desktop_tab)
        desktop_note = QLabel("Control is visible and targets one app window at a time. Enable desktop app control in Settings before launching or operating an app. Blender and browsers have dedicated workflows. Talven never controls terminals, password prompts, or security apps.")
        desktop_note.setObjectName("Muted"); desktop_note.setWordWrap(True); desktop_layout.addWidget(desktop_note)
        desktop_search = QHBoxLayout(); self.workspace_desktop_query = QLineEdit(); self.workspace_desktop_query.setPlaceholderText("Find installed app, for example Blender")
        find_apps = QPushButton("Find installed apps"); find_apps.clicked.connect(self.find_desktop_apps)
        list_windows = QPushButton("Refresh open windows"); list_windows.clicked.connect(self.refresh_desktop_windows)
        desktop_search.addWidget(self.workspace_desktop_query, 1); desktop_search.addWidget(find_apps); desktop_search.addWidget(list_windows); desktop_layout.addLayout(desktop_search)
        profile_row = QHBoxLayout(); profile_row.addWidget(QLabel("App profile")); self.workspace_app_profile = QComboBox()
        from src.core.app_profiles import profile_names
        self.workspace_app_profile.addItems(["None"] + profile_names())
        use_profile = QPushButton("Use profile in chat"); use_profile.clicked.connect(self.use_desktop_profile)
        profile_row.addWidget(self.workspace_app_profile); profile_row.addWidget(use_profile); profile_row.addStretch(); desktop_layout.addLayout(profile_row)
        self.workspace_desktop_apps = QListWidget(); self.workspace_desktop_apps.setObjectName("ActivityList"); desktop_layout.addWidget(self.workspace_desktop_apps, 1)
        desktop_actions = QHBoxLayout(); launch_desktop = QPushButton("Launch selected app"); launch_desktop.setObjectName("PrimaryButton"); launch_desktop.clicked.connect(self.launch_selected_desktop_app)
        desktop_actions.addWidget(launch_desktop); desktop_actions.addStretch(); desktop_layout.addLayout(desktop_actions)
        desktop_layout.addWidget(QLabel("Visible windows"))
        self.workspace_desktop_windows = QListWidget(); self.workspace_desktop_windows.setObjectName("ActivityList"); desktop_layout.addWidget(self.workspace_desktop_windows, 1)
        window_actions = QHBoxLayout()
        focus_window = QPushButton("Focus selected window"); focus_window.clicked.connect(self.focus_selected_desktop_window)
        capture_window = QPushButton("Capture selected window"); capture_window.clicked.connect(self.capture_selected_desktop_window)
        use_window = QPushButton("Use selected window in chat"); use_window.clicked.connect(self.use_selected_desktop_window)
        window_actions.addWidget(focus_window); window_actions.addWidget(capture_window); window_actions.addWidget(use_window); window_actions.addStretch(); desktop_layout.addLayout(window_actions)
        self.workspace_desktop_status = QTextBrowser(); self.workspace_desktop_status.setObjectName("MessageText"); self.workspace_desktop_status.setPlainText("No desktop activity yet."); desktop_layout.addWidget(self.workspace_desktop_status, 1)
        tabs.addTab(desktop_tab, "Desktop operator")

        research_tab = QWidget(); research_layout = QVBoxLayout(research_tab)
        search_row = QHBoxLayout()
        self.workspace_research_query = QLineEdit(); self.workspace_research_query.setPlaceholderText("Search official documentation, GitHub examples, or the web")
        self.workspace_research_scope = QComboBox(); self.workspace_research_scope.addItems(["General web", "Official documentation", "GitHub examples"])
        search_button = QPushButton("Research"); search_button.clicked.connect(self.run_workspace_research)
        search_row.addWidget(self.workspace_research_query, 1); search_row.addWidget(self.workspace_research_scope); search_row.addWidget(search_button)
        research_layout.addLayout(search_row)
        self.workspace_research_output = QTextBrowser(); self.workspace_research_output.setObjectName("MessageText")
        research_layout.addWidget(self.workspace_research_output, 1)
        tabs.addTab(research_tab, "Research")

        media_tab = QWidget(); media_layout = QVBoxLayout(media_tab)
        media_layout.addWidget(QLabel("Create icons, hero art, social graphics, sprites, or textures with a configured image backend."))
        self.workspace_image_prompt = QTextEdit(); self.workspace_image_prompt.setPlaceholderText("Describe the image you want to generate..."); self.workspace_image_prompt.setMaximumHeight(130)
        media_layout.addWidget(self.workspace_image_prompt)
        image_row = QHBoxLayout()
        self.workspace_image_preset = QComboBox(); self.workspace_image_preset.addItems(["icon", "hero", "social", "sprite", "texture"])
        try:
            self.workspace_image_preset.setCurrentText(str(self.settings.get("default_image_preset", "icon")))
        except Exception:
            pass
        image_button = QPushButton("Generate image"); image_button.setObjectName("PrimaryButton"); image_button.clicked.connect(self.run_workspace_image_generation)
        image_row.addWidget(QLabel("Preset")); image_row.addWidget(self.workspace_image_preset); image_row.addWidget(image_button); image_row.addStretch()
        media_layout.addLayout(image_row)
        self.workspace_image_status = QTextBrowser(); self.workspace_image_status.setObjectName("MessageText")
        self.workspace_image_status.setPlainText("No image backend is configured yet. Add a local diffusion/FLUX endpoint or cloud image provider in Settings to enable generation.")
        media_layout.addWidget(self.workspace_image_status, 1)
        tabs.addTab(media_tab, "Media")

        preview_tab = QWidget(); preview_layout = QVBoxLayout(preview_tab)
        self.workspace_preview_url = QLineEdit(); self.workspace_preview_url.setPlaceholderText("http://localhost:3000")
        open_preview = QPushButton("Open preview in browser"); open_preview.clicked.connect(self.open_workspace_preview)
        preview_layout.addWidget(QLabel("Run your development server in Terminal, then open its local URL here."))
        preview_layout.addWidget(self.workspace_preview_url); preview_layout.addWidget(open_preview); preview_layout.addStretch()
        tabs.addTab(preview_tab, "Preview")

        playbook_tab = QWidget(); playbook_layout = QVBoxLayout(playbook_tab)
        playbook_layout.addWidget(QLabel("Choose a repeatable workflow, add your specifics, and send it to Talven. Custom playbooks remain local."))
        self.playbook_list = QListWidget(); self.playbook_list.itemSelectionChanged.connect(self.preview_playbook)
        playbook_layout.addWidget(self.playbook_list, 1)
        self.playbook_preview = QTextEdit(); self.playbook_preview.setPlaceholderText("Select a playbook, then add your task details here.")
        self.playbook_preview.setMaximumHeight(160); playbook_layout.addWidget(self.playbook_preview)
        playbook_actions = QHBoxLayout()
        use_playbook = QPushButton("Use in chat"); use_playbook.setObjectName("PrimaryButton"); use_playbook.clicked.connect(self.use_playbook)
        save_playbook = QPushButton("Save as playbook"); save_playbook.clicked.connect(self.save_playbook)
        playbook_actions.addWidget(use_playbook); playbook_actions.addWidget(save_playbook); playbook_actions.addStretch(); playbook_layout.addLayout(playbook_actions)
        tabs.addTab(playbook_tab, "Playbooks")

        mission_tab = QWidget(); mission_layout = QVBoxLayout(mission_tab)
        mission_intro = QLabel("Turn a larger goal into visible work. Talven reads pending and active tasks before it plans, so this board guides autonomous work across chats.")
        mission_intro.setObjectName("Muted"); mission_intro.setWordWrap(True); mission_layout.addWidget(mission_intro)
        new_task_row = QHBoxLayout()
        self.mission_task_title = QLineEdit(); self.mission_task_title.setPlaceholderText("Add a task, for example: migrate settings safely")
        add_task = QPushButton("Add task"); add_task.setObjectName("PrimaryButton"); add_task.clicked.connect(self.add_mission_task)
        new_task_row.addWidget(self.mission_task_title, 1); new_task_row.addWidget(add_task); mission_layout.addLayout(new_task_row)
        self.mission_task_list = QListWidget(); mission_layout.addWidget(self.mission_task_list, 1)
        mission_actions = QHBoxLayout()
        for label, status in (("Start", "active"), ("Complete", "completed"), ("Pause", "pending"), ("Mark failed", "failed")):
            action = QPushButton(label); action.clicked.connect(lambda checked=False, state=status: self.set_mission_task_status(state)); mission_actions.addWidget(action)
        mission_actions.addStretch(); mission_layout.addLayout(mission_actions)
        tabs.addTab(mission_tab, "Mission board")

        audit_tab = QWidget(); audit_layout = QVBoxLayout(audit_tab)
        audit_layout.addWidget(QLabel("A local timeline of task changes and Talven self-repairs. Review evidence before keeping or sharing work."))
        self.audit_timeline = QTextBrowser(); self.audit_timeline.setObjectName("MessageText"); audit_layout.addWidget(self.audit_timeline, 1)
        refresh_audit = QPushButton("Refresh audit timeline"); refresh_audit.clicked.connect(self.refresh_audit_timeline); audit_layout.addWidget(refresh_audit)
        tabs.addTab(audit_tab, "Audit timeline")

        # Artifacts first: outputs are the point of this page.
        tabs.insertTab(0, artifacts_tab, "Artifacts")
        tabs.setCurrentIndex(0)

        return page

    def _workspace_agent_tool(self, name, inputs):
        if self.agent:
            return self.agent.execute_tool(name, inputs)
        return {"success": False, "error": "Talven agent is still starting."}

    def refresh_workspace(self):
        try:
            from src.core.project_profile import ProjectProfiler
            from src.core.task_checkpoint import TaskCheckpointStore
            profile = ProjectProfiler().profile(self.project_path).to_dict()
            lines = [f"<h2>{profile['name']}</h2>"]
            for label, key in (("Languages", "languages"), ("Framework", "framework"), ("Package manager", "package_manager"), ("Tests", "test_command"), ("Lint", "lint_command"), ("Build", "build_command"), ("Git branch", "branch"), ("Remote", "remote"), ("Key folders", "key_directories")):
                value = profile.get(key, "")
                if isinstance(value, list): value = ", ".join(value) or "—"
                lines.append(f"<p><b>{label}:</b> {value or '—'}</p>")
            self.workspace_profile.setHtml("".join(lines))
            if hasattr(self, "brief_goal"):
                from src.core.project_brief import ProjectBriefStore
                brief = ProjectBriefStore().get(self.project_path)
                self.brief_goal.setPlainText(brief.get("goal", ""))
                self.brief_conventions.setPlainText(brief.get("conventions", ""))
                self.brief_constraints.setPlainText(brief.get("constraints", ""))
            self.workspace_test_summary.setText(f"Tests: {profile.get('test_command') or 'not detected'}\nLint: {profile.get('lint_command') or 'not detected'}\nBuild: {profile.get('build_command') or 'not detected'}")
            self.workspace_checkpoints.clear()
            for item in TaskCheckpointStore().recent(str(self.project_path)):
                label = f"[{item.get('status', '?').upper()}] {item.get('title', '')}\nNext: {item.get('next_step', '')}"
                row = QListWidgetItem(label); row.setData(Qt.ItemDataRole.UserRole, item); self.workspace_checkpoints.addItem(row)
            self.review_workspace_changes(silent=True)
            self.refresh_playbooks()
            self.refresh_mission_tasks()
            self.refresh_audit_timeline()
            self.refresh_workspace_artifacts()
            self.refresh_workspace_evidence()
            self.refresh_workspace_evaluations()
            # Project Brain can read thousands of files. It is intentionally
            # refreshed only when its own tab/button is requested, never as a
            # side effect of opening Workspace or sending a message.
            if hasattr(self, "workspace_terminal_history"):
                history = read_json(TERMINAL_HISTORY_FILE, [])
                self.workspace_terminal_history.clear()
                self.workspace_terminal_history.addItems(history if isinstance(history, list) else [])
        except Exception as exc:
            self.log_activity(f"Workspace refresh failed: {exc}")

    def refresh_artifacts(self):
        """Artifacts page entry point: rebuild the list and show it first."""
        try:
            self.refresh_workspace_artifacts()
            if hasattr(self, "workspace_tabs"):
                for i in range(self.workspace_tabs.count()):
                    if self.workspace_tabs.tabText(i) == "Artifacts":
                        self.workspace_tabs.setCurrentIndex(i)
                        break
        except Exception:
            pass

    def refresh_workspace_evidence(self):
        """Render local tool evidence and benchmark outcomes for the workspace."""
        if not hasattr(self, "workspace_evidence"):
            return
        try:
            agent = self.agent
            records = list(getattr(agent, "_evidence", []) or [])[-20:] if agent else []
            lines = ["TOOL EVIDENCE", "=" * 56]
            if not records:
                lines.append("No tool evidence in this chat yet.")
            for item in reversed(records):
                marker = "PASS" if item.get("verified") else "FAIL"
                line = f"[{marker}] {item.get('tool', '?')} — {item.get('verification', '')}"
                if item.get("path"):
                    line += f"\n  path: {item['path']}"
                if item.get("error"):
                    line += f"\n  error: {item['error']}"
                lines.append(line)
            lines.extend(["", "COACH REVIEW", "=" * 56])
            review = getattr(agent, "last_coach_review", {}) if agent else {}
            if not review:
                try:
                    from src.core.coach import CoachReviewStore
                    review = CoachReviewStore().latest() or {}
                except Exception:
                    review = {}
            if review:
                verdict = str(review.get("verdict", "review")).upper()
                lines.append(f"[{verdict}] {review.get('summary', '')}")
                for reason in review.get("reasons", [])[:5]:
                    lines.append(f"- {reason}")
                evidence = review.get("evidence", {})
                lines.append("Evidence: " + ", ".join(
                    f"{key.replace('_', ' ')}={value}" for key, value in evidence.items()))
                actions = review.get("actions", [])
                if actions:
                    lines.append("Recent Coach action trail:")
                    for action in actions[-8:]:
                        lines.append(f"  [{str(action.get('status', '?')).upper()}] {action.get('tool', '?')} ({action.get('policy', '?')})")
            else:
                lines.append("No completed-run Coach review yet.")
            lines.extend(["", "EVALUATION LAB", "=" * 56])
            if agent and hasattr(agent, "evaluations"):
                summary = agent.evaluations.summary(limit=20)
                rate = summary.get("pass_rate")
                rate_text = f"{rate * 100:.0f}%" if isinstance(rate, (int, float)) else "no runs"
                lines.append(f"{summary.get('passed', 0)}/{summary.get('count', 0)} passed ({rate_text})")
                for record in summary.get("records", [])[:8]:
                    lines.append(
                        f"[{'PASS' if record.get('passed') else 'FAIL'}] {record.get('name', 'Unnamed')}"
                    )
            else:
                lines.append("Evaluation store not ready.")
            self.workspace_evidence.setPlainText("\n\n".join(lines))
        except Exception as exc:
            self.workspace_evidence.setPlainText(f"Evidence unavailable: {exc}")

    def refresh_workspace_evaluations(self):
        """Show the built-in scenarios plus a compact, persisted result history."""
        if not hasattr(self, "workspace_evaluation_list"):
            return
        try:
            from src.core.evaluation_lab import default_scenarios
            self.workspace_evaluation_list.clear()
            summary = self.agent.evaluations.summary(limit=50) if self.agent else {"records": []}
            recent = {item.get("name"): item for item in summary.get("records", [])}
            custom = self.agent.evaluations.custom_scenarios() if self.agent else []
            for scenario in [*default_scenarios(), *custom]:
                last = recent.get(scenario["name"])
                status = "not run" if not last else ("PASS" if last.get("passed") else "FAIL")
                prefix = "Custom • " if str(scenario.get("id", "")).startswith("custom-") else ""
                profile = scenario.get("profile", "balanced")
                label = f"[{status}] {prefix}{scenario['name']} ({profile})\n{scenario['description']}"
                row = QListWidgetItem(label)
                row.setData(Qt.ItemDataRole.UserRole, scenario)
                self.workspace_evaluation_list.addItem(row)
            rate = summary.get("pass_rate")
            history = f"{summary.get('passed', 0)}/{summary.get('count', 0)} passed"
            if isinstance(rate, (int, float)):
                history += f" ({rate * 100:.0f}%)"
            if hasattr(self, "workspace_evaluation_result") and not self.workspace_evaluation_result.toPlainText().strip():
                self.workspace_evaluation_result.setPlainText(f"Evaluation history: {history}\nSelect a scenario and run it locally.")
        except Exception as exc:
            if hasattr(self, "workspace_evaluation_result"):
                self.workspace_evaluation_result.setPlainText(f"Evaluation scenarios unavailable: {exc}")

    def run_workspace_simulation(self):
        request = self.simulation_request.toPlainText().strip() if hasattr(self, "simulation_request") else ""
        if not request:
            self.show_toast("Describe the task to simulate first."); return
        result = self._workspace_agent_tool("simulate_plan", {"request": request})
        if not result.get("success"):
            self.simulation_result.setPlainText(result.get("error", "Simulation could not be prepared.")); return
        summary = result.get("summary", {})
        lines = ["DRY RUN — NOTHING WAS EXECUTED", "=" * 56,
                 f"Steps: {summary.get('total', 0)} • Ready: {summary.get('ready', 0)} • Review/confirm: {summary.get('approval_required', 0)} • Blocked: {summary.get('blocked', 0)}"]
        for step in result.get("steps", []):
            lines.append(f"[{str(step.get('status', '?')).upper()}] {step.get('position')}. {step.get('description')}")
        for requirement in result.get("requirements", []):
            lines.append(f"\nReview note: {requirement}")
        self.simulation_result.setPlainText("\n".join(lines))

    def save_workspace_evaluation(self):
        """Create a reusable local scenario from the Evaluation Lab editor."""
        if not self.agent:
            self.show_toast("Talven is still starting.")
            return
        try:
            scenario = self.agent.evaluations.save_scenario({
                "name": self.evaluation_name.text(),
                "request": self.evaluation_request.toPlainText(),
                "must_contain": self.evaluation_expected_text.text(),
                "expected_tool": self.evaluation_expected_tool.text(),
                "profile": self.evaluation_profile.currentData() or "balanced",
                "description": "Custom local regression scenario.",
            })
            self.evaluation_name.clear(); self.evaluation_request.clear()
            self.evaluation_expected_text.clear(); self.evaluation_expected_tool.clear()
            self.refresh_workspace_evaluations()
            self.workspace_evaluation_result.setPlainText(
                f"Saved custom scenario: {scenario['name']}\n"
                "Select it in the list, then run it locally."
            )
            self.show_toast("Custom evaluation scenario saved.")
        except ValueError as exc:
            self.show_toast(str(exc))
        except Exception as exc:
            self.show_toast(f"Could not save scenario: {exc}")

    def run_workspace_evaluation(self):
        """Start one asynchronous, isolated local benchmark."""
        item = getattr(self, "workspace_evaluation_list", None)
        scenario_item = item.currentItem() if item else None
        if scenario_item is None:
            self.show_toast("Select an evaluation scenario first.")
            return
        if getattr(self, "evaluation_worker", None) is not None and self.evaluation_worker.isRunning():
            self.show_toast("An evaluation is already running.")
            return
        if not self.agent:
            self.show_toast("Talven is still starting.")
            return
        scenario = scenario_item.data(Qt.ItemDataRole.UserRole) or {}
        self.workspace_run_evaluation.setEnabled(False)
        self.workspace_evaluation_result.setPlainText(f"Running {scenario.get('name', 'scenario')}…")
        self.evaluation_worker = EvaluationWorker(self.agent, scenario)
        self.evaluation_worker.progress.connect(self.workspace_evaluation_result.setPlainText)
        self.evaluation_worker.finished.connect(self.on_workspace_evaluation_finished)
        self.evaluation_worker.start()

    def on_workspace_evaluation_finished(self, result):
        try:
            self.workspace_run_evaluation.setEnabled(True)
            if not result.get("success"):
                self.workspace_evaluation_result.setPlainText(f"Evaluation failed: {result.get('error', 'unknown error')}")
                return
            record = result.get("record", {})
            metrics = record.get("metrics", {})
            status = "PASS" if result.get("passed") else "FAIL"
            self.workspace_evaluation_result.setPlainText(
                f"{status}: {record.get('name', 'evaluation')}\n"
                f"TTFT: {metrics.get('ttft_s', '—')}s • Total: {metrics.get('elapsed_s', '—')}s\n"
                f"Tool accuracy: {metrics.get('tool_accuracy')} • Response accuracy: {metrics.get('response_accuracy')}\n\n"
                f"Response:\n{str(result.get('response', ''))[:1000]}"
            )
            self.refresh_workspace_evaluations()
            self.refresh_workspace_evidence()
        except Exception:
            pass

    ARTIFACT_TYPES = {
        "Code": {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".json",
                 ".yaml", ".yml", ".toml", ".rs", ".go", ".java", ".cs",
                 ".cpp", ".c", ".h", ".sql", ".sh", ".bat", ".ps1"},
        "Images": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".ico"},
        "Docs": {".md", ".txt", ".rst", ".pdf", ".docx"},
        "Data": {".csv", ".jsonl", ".xml", ".db", ".sqlite"},
    }

    def _artifact_kind(self, path):
        suffix = Path(path).suffix.lower()
        for kind, suffixes in self.ARTIFACT_TYPES.items():
            if suffix in suffixes:
                return kind
        return "Other"

    def refresh_workspace_artifacts(self):
        """List actual source artifacts, never a truncated chat reconstruction."""
        if not hasattr(self, "workspace_artifact_list"):
            return
        root = Path(self.project_path).resolve()
        allowed = {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".json", ".md", ".yaml", ".yml", ".toml", ".rs", ".go", ".java", ".cs", ".cpp", ".c", ".h", ".sql", ".sh", ".bat", ".ps1", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".ico", ".txt", ".rst", ".csv", ".jsonl", ".xml", ".log"}
        ignored = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".talven"}
        items = []
        try:
            for base, dirs, names in os.walk(root):
                dirs[:] = [name for name in dirs if name not in ignored]
                for name in names:
                    path = Path(base) / name
                    if path.suffix.lower() in allowed:
                        items.append(path)
                    if len(items) >= 1_200:
                        break
                if len(items) >= 1_200:
                    break
        except (OSError, ValueError):
            return
        try:
            items.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        except Exception:
            pass
        self._artifact_paths = [str(p) for p in items[:600]]
        self._apply_artifact_filter()

    def _apply_artifact_filter(self):
        if not hasattr(self, "workspace_artifact_list"):
            return
        try:
            query = self.artifact_search.text().lower().strip() \
                if hasattr(self, "artifact_search") else ""
            kind = self.artifact_type.currentText() \
                if hasattr(self, "artifact_type") else "All"
        except Exception:
            query, kind = "", "All"
        selected = self.workspace_artifact_list.currentItem().data(Qt.ItemDataRole.UserRole) if self.workspace_artifact_list.currentItem() else ""
        self.workspace_artifact_list.clear()
        shown = 0
        for str_path in getattr(self, "_artifact_paths", []):
            try:
                rel = str(Path(str_path).relative_to(Path(self.project_path).resolve()))
            except Exception:
                rel = str_path
            if query and query not in rel.lower():
                continue
            if kind != "All" and self._artifact_kind(str_path) != kind:
                continue
            item = QListWidgetItem(f"{rel}  •  {self._artifact_kind(str_path)}")
            item.setData(Qt.ItemDataRole.UserRole, str_path)
            self.workspace_artifact_list.addItem(item)
            if str_path == selected:
                self.workspace_artifact_list.setCurrentItem(item)
            shown += 1
        try:
            total = len(getattr(self, "_artifact_paths", []))
            self.artifact_count.setText(f"{shown}/{total}")
        except Exception:
            pass
        if shown == 0 and hasattr(self, "workspace_artifact_source"):
            self.workspace_artifact_source.setPlainText(
                "No artifacts match. Build something first — outputs appear here with date and source.")

    def open_workspace_artifact(self, current, previous=None):
        if not current:
            return
        path = Path(current.data(Qt.ItemDataRole.UserRole))
        try:
            root = Path(self.project_path).resolve()
            path.resolve().relative_to(root)
            source = path.read_text(encoding="utf-8", errors="replace")
            self.workspace_artifact_path.setText(f"{path.relative_to(root)}  •  {len(source):,} characters")
            self.workspace_artifact_source.setPlainText(source)
            # Metadata: modification date + source task from change history.
            try:
                stamp = time.strftime("%Y-%m-%d %H:%M",
                                      time.localtime(path.stat().st_mtime))
            except Exception:
                stamp = "—"
            origin = ""
            try:
                rel = str(path.relative_to(root)).replace("\\", "/")
                for entry in reversed(self._read_data_json("change_history.json", [])):
                    if not isinstance(entry, dict):
                        continue
                    for change in (entry.get("changes", []) or []):
                        if isinstance(change, dict) and str(change.get("path", "")).replace("\\", "/") == rel:
                            origin = f"Changed {entry.get('created', '')[:16].replace('T', ' ')}"
                            break
                    if origin:
                        break
            except Exception:
                pass
            if hasattr(self, "workspace_artifact_meta"):
                self.workspace_artifact_meta.setText(
                    f"Modified {stamp}" + (f"  •  Source: {origin}" if origin else ""))
        except Exception as exc:
            self.workspace_artifact_path.setText("Artifact unavailable")
            self.workspace_artifact_source.setPlainText(str(exc))

    def copy_workspace_artifact(self):
        text = self.workspace_artifact_source.toPlainText()
        if not text:
            self.show_toast("Select an artifact first.")
            return
        QApplication.clipboard().setText(text)
        self.show_toast("Complete artifact copied.")

    def refresh_project_brain(self):
        if not hasattr(self, "workspace_brain_output"): return
        try:
            from src.core.project_brain import ProjectBrain
            brain = ProjectBrain(); data = brain.inspect(str(self.project_path)); brain.save(str(self.project_path))
            project = data["project"]
            html = [f"<h2>{project.get('name', 'Project')}</h2>", f"<p><b>Stack:</b> {project.get('framework', 'Unknown')} &nbsp; <b>Languages:</b> {', '.join(project.get('languages', [])) or '—'} &nbsp; <b>Mapped files:</b> {data.get('file_count', 0):,}</p>", f"<h3>Architecture</h3><p><b>Folders:</b> {', '.join(data['top_level_folders']) or '—'}<br><b>Files:</b> {', '.join(data['top_level_files'][:30]) or '—'}</p>", f"<h3>Needs attention</h3><p>{'<br>'.join(data['attention_files']) or 'No TODO/FIXME markers found.'}</p>"]
            self.workspace_brain_output.setHtml(''.join(html))
        except Exception as exc: self.workspace_brain_output.setPlainText(str(exc))

    def run_workspace_health(self):
        if not hasattr(self, "workspace_health_output"): return
        self.workspace_health_output.setPlainText("Running detected project checks…")
        try:
            from src.core.project_health import ProjectHealth
            result = ProjectHealth().assess(str(self.project_path)); lines = [f"<h2>Health score: {result['score']} / 100</h2>", f"<p><b>TODO/FIXME markers:</b> {result['todos']}</p>"]
            for check in result["checks"]:
                detail = check.get("detail", "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                lines.append(f"<h3>{check['name']}: {check['status'].upper()}</h3><pre>{detail or 'No output.'}</pre>")
            self.workspace_health_output.setHtml(''.join(lines))
        except Exception as exc: self.workspace_health_output.setPlainText(f"Health check failed: {exc}")

    def fix_until_green(self):
        self.navigate(1)
        self.work_mode_selector.setCurrentText("Build")
        self.input.setPlainText("Run the project health checks. Diagnose every failing test, lint, or build check, then autonomously repair the smallest correct set of files. Continue until the relevant checks pass. Do not stop after analysis; write artifacts, verify them, and report the final evidence.")
        self.input.setFocus(); self.show_toast("Fix Until Green is prepared in Build mode. Send it to start the autonomous repair run.")

    def _desktop_tool(self, inputs):
        from src.tools.desktop_operator import DesktopOperatorTool
        return DesktopOperatorTool(bool(self.settings.get("desktop_operator_enabled", True))).execute(None, inputs, str(self.project_path))

    def find_desktop_apps(self):
        result = self._desktop_tool({"action": "list_apps", "query": self.workspace_desktop_query.text().strip()})
        if not result.get("success"):
            self.workspace_desktop_status.setPlainText(result.get("error", "Unable to inspect installed apps.")); return
        self.workspace_desktop_apps.clear()
        for app in result.get("apps", []):
            item = QListWidgetItem(app["name"]); item.setData(Qt.ItemDataRole.UserRole, app["path"]); self.workspace_desktop_apps.addItem(item)
        self.workspace_desktop_status.setPlainText(f"Found {result.get('count', 0)} matching installed app entries. Select one, then launch it visibly.")

    def refresh_desktop_windows(self):
        result = self._desktop_tool({"action": "list_windows"})
        if not result.get("success"):
            self.workspace_desktop_status.setPlainText(result.get("error", "Unable to inspect windows.")); return
        self.workspace_desktop_windows.clear()
        for item in result.get("windows", []):
            row = QListWidgetItem(item["title"])
            row.setData(Qt.ItemDataRole.UserRole, item["title"])
            self.workspace_desktop_windows.addItem(row)
        self.workspace_desktop_status.setPlainText(f"Found {self.workspace_desktop_windows.count()} visible windows. Select one to focus, capture, or prepare for a Talven task.")

    def launch_selected_desktop_app(self):
        item = self.workspace_desktop_apps.currentItem()
        if not item: self.show_toast("Select an installed app first."); return
        result = self._desktop_tool({"action": "launch", "app_path": item.data(Qt.ItemDataRole.UserRole)})
        self.workspace_desktop_status.setPlainText(result.get("message") if result.get("success") else result.get("error", "Could not launch app."))

    def _selected_desktop_window_title(self):
        item = self.workspace_desktop_windows.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def focus_selected_desktop_window(self):
        title = self._selected_desktop_window_title()
        if not title: self.show_toast("Refresh open windows and select one first."); return
        result = self._desktop_tool({"action": "focus", "window_title": title})
        self.workspace_desktop_status.setPlainText("Focused selected window." if result.get("success") else result.get("error", "Could not focus the window."))

    def capture_selected_desktop_window(self):
        title = self._selected_desktop_window_title()
        if not title: self.show_toast("Refresh open windows and select one first."); return
        result = self._desktop_tool({"action": "screenshot", "window_title": title})
        self.workspace_desktop_status.setPlainText(f"Saved local screen capture: {result.get('path')}" if result.get("success") else result.get("error", "Could not capture the window."))

    def use_selected_desktop_window(self):
        title = self._selected_desktop_window_title()
        if not title: self.show_toast("Refresh open windows and select one first."); return
        self.navigate(1); self.work_mode_selector.setCurrentText("Build")
        self.input.setPlainText(f"Operate the visible window titled {title!r}. Inspect it first, then carry out this task: ")
        self.input.setFocus(); self.show_toast("Desktop task prepared in Build mode.")

    def use_desktop_profile(self):
        name = self.workspace_app_profile.currentText()
        if name == "None": self.show_toast("Choose an app profile first."); return
        from src.core.app_profiles import APP_PROFILES
        self.navigate(1); self.work_mode_selector.setCurrentText("Build")
        self.input.setPlainText(f"Use the {name} desktop profile. {APP_PROFILES[name]} Start by finding or focusing the visible {name} window, then carry out this task: ")
        self.input.setFocus(); self.show_toast(f"{name} workflow prepared in Build mode.")

    def save_project_brief(self):
        from src.core.project_brief import ProjectBriefStore
        ProjectBriefStore().save(
            self.project_path,
            self.brief_goal.toPlainText(),
            self.brief_conventions.toPlainText(),
            self.brief_constraints.toPlainText(),
        )
        self.show_toast("Project brief saved. Talven will use it in future work.")

    def refresh_playbooks(self):
        if not hasattr(self, "playbook_list"):
            return
        from src.core.prompt_library import PromptLibrary
        self.playbook_list.clear()
        for item in PromptLibrary().list():
            row = QListWidgetItem(item["name"])
            row.setData(Qt.ItemDataRole.UserRole, item)
            self.playbook_list.addItem(row)

    def preview_playbook(self):
        item = self.playbook_list.currentItem()
        if item:
            self.playbook_preview.setPlainText(item.data(Qt.ItemDataRole.UserRole).get("prompt", ""))

    def use_playbook(self):
        prompt = self.playbook_preview.toPlainText().strip()
        if not prompt:
            self.show_toast("Choose a playbook or write a prompt first."); return
        self.navigate(1); self.input.setPlainText(prompt); self.input.setFocus()
        self.show_toast("Playbook prepared in chat.")

    def save_playbook(self):
        prompt = self.playbook_preview.toPlainText().strip()
        name, ok = QInputDialog.getText(self, "Save playbook", "Name:")
        if not ok or not name.strip():
            return
        try:
            from src.core.prompt_library import PromptLibrary
            PromptLibrary().add(name, prompt)
            self.refresh_playbooks(); self.show_toast("Playbook saved locally.")
        except ValueError as exc:
            self.show_toast(str(exc))

    def refresh_mission_tasks(self):
        if not hasattr(self, "mission_task_list"):
            return
        from src.core.task_manager import TaskManager
        self.mission_task_list.clear()
        order = {"active": 0, "pending": 1, "failed": 2, "completed": 3, "cancelled": 4}
        for task in sorted(TaskManager().get_all_tasks(), key=lambda item: (order.get(item.status, 9), -item.priority, item.updated)):
            row = QListWidgetItem(f"[{task.status.upper()}]  {task.title}\nPriority {task.priority}/5 — {task.description[:160]}")
            row.setData(Qt.ItemDataRole.UserRole, task.id); self.mission_task_list.addItem(row)

    def add_mission_task(self):
        title = self.mission_task_title.text().strip()
        if not title:
            self.show_toast("Write a task title first."); return
        from src.core.task_manager import TaskManager
        TaskManager().create_task(title, "Created from the Mission board.", priority=3)
        self.mission_task_title.clear(); self.refresh_mission_tasks(); self.show_toast("Task added to Talven's mission board.")

    def set_mission_task_status(self, status):
        item = self.mission_task_list.currentItem()
        if not item:
            self.show_toast("Select a task first."); return
        from src.core.task_manager import TaskManager
        TaskManager().update_task(item.data(Qt.ItemDataRole.UserRole), status=status)
        self.refresh_mission_tasks(); self.show_toast(f"Task marked {status}.")

    def refresh_audit_timeline(self):
        if not hasattr(self, "audit_timeline"):
            return
        events = []
        for label, path in (("Task change", DATA / "change_history.json"), ("Talven self-edit", DATA / "self_edit_history.json")):
            raw = read_json(path, [])
            if not isinstance(raw, list):
                continue
            for entry in raw[:40]:
                if not isinstance(entry, dict):
                    continue
                when = entry.get("created") or entry.get("timestamp") or entry.get("updated") or "Unknown time"
                changes = entry.get("changes", [])
                detail = f"{len(changes)} changed file(s)" if isinstance(changes, list) else str(entry.get("path") or entry.get("action") or "Recorded event")
                events.append((str(when), label, detail))
        events.sort(key=lambda event: event[0], reverse=True)
        if not events:
            self.audit_timeline.setPlainText("No recorded task changes or Talven self-repairs yet."); return
        html = "".join(f"<p><b>{kind}</b><br>{when}<br><span>{detail}</span></p>" for when, kind, detail in events[:80])
        self.audit_timeline.setHtml(html)

    def resume_workspace_checkpoint(self):
        item = self.workspace_checkpoints.currentItem()
        if not item: self.show_toast("Select a checkpoint first."); return
        checkpoint = item.data(Qt.ItemDataRole.UserRole) or {}
        prompt = f"Resume this interrupted Talven task: {checkpoint.get('title', '')}. Next step: {checkpoint.get('next_step', '')}. Review its saved plan and changes before proceeding."
        self.navigate(1); self.input.setPlainText(prompt); self.input.setFocus(); self.show_toast("Checkpoint prepared in chat.")

    def review_workspace_changes(self, silent=False):
        result = self._workspace_agent_tool("review_changes", {})
        if not result.get("success"):
            if not silent: self.show_toast(result.get("error", "Could not review changes."))
            return
        changes = result.get("changes", [])
        if not changes:
            self.workspace_changes.setPlainText("No task-scoped changes recorded yet. Start a Talven task, then review its edits here."); return
        text = []
        try:
            from src.core.coach import CoachReviewStore
            review = getattr(self.agent, "last_coach_review", {}) if self.agent else {}
            review = review or CoachReviewStore().latest() or {}
            if review:
                text.append(
                    f"COACH: {str(review.get('verdict', 'review')).upper()} — {review.get('summary', '')}\n"
                    + "\n".join(f"• {reason}" for reason in review.get("reasons", [])[:5])
                )
        except Exception:
            pass
        for change in changes:
            text.append(f"{change['kind'].upper()}: {change['path']}\n{change['diff'][:8000]}")
        self.workspace_changes.setPlainText("\n\n".join(text))

    def record_coach_decision(self, decision):
        """Record the owner's decision on the latest Coach review.

        The deterministic verdict stays intact; only a human-decision field is
        added.  No files are changed by this action.
        """
        try:
            from src.core.coach import Coach, CoachReviewStore

            store = CoachReviewStore()
            review = getattr(self.agent, "last_coach_review", {}) if self.agent else {}
            review = review or store.latest() or {}
            if not review.get("id"):
                self.show_toast("There is no Coach review to decide on yet.")
                return
            note = ""
            if decision == "changes_requested":
                note, ok = QInputDialog.getMultiLineText(
                    self, "Request changes",
                    "What should the agent change before this is accepted?")
                if not ok:
                    return
            result = Coach(store).decide(
                decision, note, review_id=str(review.get("id", "")))
            if not result.get("success"):
                self.show_toast(result.get("error", "Could not record the Coach decision."))
                return
            if self.agent is not None:
                self.agent.last_coach_review = result.get("review", review)
            self.show_toast("Coach review marked " + decision.replace("_", " ") + ".")
            self.review_workspace_changes(silent=True)
        except Exception as exc:
            self.show_toast(f"Could not record the Coach decision: {exc}")

    def rollback_workspace_changes(self):
        result = self._workspace_agent_tool("rollback_changes", {})
        self.show_toast(result.get("message", result.get("error", "Rollback failed.")))
        self.review_workspace_changes(silent=True)

    def run_workspace_command(self):
        commands = [line.strip() for line in self.workspace_command.toPlainText().splitlines() if line.strip()]
        if not commands: return
        result = self._workspace_agent_tool("terminal", {"commands": commands, "timeout": 180})
        sections = []
        for item in result.get("results", [result]):
            command = " ".join(item.get("command", [])) if isinstance(item.get("command"), list) else str(item.get("command", ""))
            state = "PASS" if item.get("success") else "FAIL"
            sections.append(f"[{state}] $ {command}\n{item.get('output', '')}\n{item.get('error', '')}".strip())
        self.workspace_terminal_output.setPlainText("\n\n".join(sections))
        self._remember_terminal_commands(commands)
        self.log_activity(f"Terminal: {commands[0]}")

    def run_terminal_quick(self, command):
        self.workspace_command.setPlainText(command); self.run_workspace_command()

    def _remember_terminal_commands(self, commands):
        history = read_json(TERMINAL_HISTORY_FILE, [])
        history = history if isinstance(history, list) else []
        for command in reversed(commands):
            if command in history: history.remove(command)
            history.insert(0, command)
        write_json(TERMINAL_HISTORY_FILE, history[:50])
        if hasattr(self, "workspace_terminal_history"):
            self.workspace_terminal_history.clear(); self.workspace_terminal_history.addItems(history[:50])

    def select_terminal_history(self, index):
        command = self.workspace_terminal_history.itemText(index)
        if command: self.workspace_command.setPlainText(command)

    def _run_profile_command(self, kind):
        try:
            from src.core.project_profile import ProjectProfiler
            profile = ProjectProfiler().profile(self.project_path)
            command = getattr(profile, f"{kind}_command", "")
            if not command: self.show_toast(f"No {kind} command was detected for this project."); return
            result = self._workspace_agent_tool("terminal", {"command": command, "timeout": 180})
            self.workspace_test_output.setPlainText(f"$ {command}\n\n{result.get('output', '')}\n{result.get('error', '')}".strip())
        except Exception as exc: self.show_toast(str(exc))

    def run_workspace_tests(self): self._run_profile_command("test")
    def run_workspace_lint(self): self._run_profile_command("lint")

    def run_workspace_release_check(self):
        result = self._workspace_agent_tool("release_check", {})
        report = result.get("report", {})
        lines = ["RELEASE READY" if report.get("ready") else "RELEASE NOT READY"]
        for check in report.get("checks", []): lines.append(f"\n[{ 'PASS' if check.get('passed') else 'FAIL' }] {check.get('name')}\n{check.get('output', '')}")
        self.workspace_test_output.setPlainText("\n".join(lines))

    def run_workspace_research(self):
        query = self.workspace_research_query.text().strip()
        if not query: return
        scope = self.workspace_research_scope.currentText()
        if scope == "Official documentation": query = "official documentation " + query
        elif scope == "GitHub examples": query = "site:github.com " + query
        result = self._workspace_agent_tool("web_search", {"query": query, "source": "web"})
        if not result.get("success"): self.workspace_research_output.setPlainText(result.get("error", "Search failed.")); return
        html = "".join(f"<p><a href='{item.get('url', '')}'>{item.get('title', '')}</a><br>{item.get('snippet', '')}</p>" for item in result.get("results", []))
        self.workspace_research_output.setHtml(html or "No results found.")

    def run_workspace_image_generation(self):
        prompt = self.workspace_image_prompt.toPlainText().strip()
        if not prompt: self.show_toast("Describe the image you want to generate."); return
        result = self._workspace_agent_tool("image_generate", {
            "prompt": prompt,
            "preset": self.workspace_image_preset.currentText(),
            "provider": self.settings.get("image_provider", "None"),
            "endpoint": self.settings.get("image_endpoint", ""),
            "api_key": self.settings.get("image_api_key", ""),
        })
        if result.get("success"):
            self.workspace_image_status.setPlainText(f"Image generation completed. Saved to:\n{result.get('path', '')}")
        else:
            self.workspace_image_status.setPlainText(result.get("error", "Image generation failed."))

    def open_workspace_preview(self):
        url = self.workspace_preview_url.text().strip()
        if not url: return
        if not url.startswith(("http://", "https://")): url = "http://" + url
        import webbrowser
        webbrowser.open(url); self.show_toast("Preview opened in your browser.")

    # --------------------------------------------------------
    # Agents — internal agent systems management
    # --------------------------------------------------------

    AGENT_SYSTEMS = (
        ("Planner", "Breaks requests into tool plans; LLM selector with instant regex fallback."),
        ("Executor", "Runs artifact actions and approved commands; writes files with backups."),
        ("Auditor", "Self-audit and validation layer; verifies before completion."),
        ("Memory Manager", "Working scratchpad plus persistent memory with recall."),
        ("Tool Manager", "Registry, health tracking, permissions, and capabilities."),
        ("Recovery Manager", "Checkpoints, session resume, crash handling, rollback."),
    )

    def build_agents(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Agents",
            "Talven's internal systems today; architected for future multi-agent fleets.",
            actions=[("Reflect now", self.run_reflection, False),
                     ("Refresh", self.refresh_agents, False)],
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("ChatScroll")
        self.agents_container = QWidget()
        self.agents_layout = QVBoxLayout(self.agents_container)
        self.agents_layout.setContentsMargins(0, 0, 0, 0)
        self.agents_layout.setSpacing(8)
        scroll.setWidget(self.agents_container)
        outer.addWidget(scroll, 1)
        return page

    def refresh_agents(self):
        if not hasattr(self, "agents_layout"):
            return
        while self.agents_layout.count():
            item = self.agents_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        agent = getattr(self, "agent", None)
        try:
            buckets, _goals = self._task_lists()
            running = len(buckets["active"])
        except Exception:
            running = 0
        live_runs = dict(getattr(self, "workers", {}) or {})
        current = "Idle"
        try:
            if live_runs:
                parts = []
                for cid, worker in live_runs.items():
                    title = ""
                    for conversation in self.conversations:
                        if conversation.get("id") == cid:
                            title = conversation.get("title", "")[:30]
                            break
                    wagent = getattr(worker, "agent", None)
                    op = getattr(wagent, "_current_operation", "") if wagent else ""
                    parts.append(f"{title or cid[:8]}" + (f" ({op})" if op and op != "idle" else ""))
                current = f"Executing {len(live_runs)} run(s): " + "; ".join(parts)
        except Exception:
            pass
        for name, desc in self.AGENT_SYSTEMS:
            card = QFrame()
            card.setObjectName("InfoCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 12, 14, 12)
            layout.setSpacing(4)
            head = QHBoxLayout()
            title = QLabel(name)
            title.setObjectName("CardTitle")
            head.addWidget(title, 1)
            alive = agent is not None
            dot = QLabel("● READY" if alive else "○ WAITING")
            dot.setObjectName("ToolStatus" if alive else "Muted")
            head.addWidget(dot)
            layout.addLayout(head)
            about = QLabel(desc)
            about.setObjectName("Muted")
            about.setWordWrap(True)
            layout.addWidget(about)
            detail_parts = [f"Current task: {current}"]
            try:
                if name == "Memory Manager" and agent is not None:
                    detail_parts.append(f"{len(self._memory_entries())} persistent memories")
                if name == "Tool Manager":
                    stats = self._tool_stats()
                    detail_parts.append(
                        f"{stats.get('available', 0)}/{stats.get('total', 0)} tools available")
                if name == "Recovery Manager":
                    from src.core.recovery import find_interrupted
                    interrupted = find_interrupted(
                        getattr(agent, "checkpoints", None),
                        getattr(agent, "session_state", None), None)
                    n = len(interrupted.get("checkpoints", []))
                    detail_parts.append(f"{n} checkpoint(s) resumable" if n else "nothing interrupted")
                if name == "Auditor":
                    snap = self._health_snapshot()
                    detail_parts.append(f"health {snap.get('score', '—')}/100")
                if name == "Planner" and running:
                    detail_parts.append(f"{running} task(s) running")
            except Exception:
                pass
            detail = QLabel("  •  ".join(detail_parts))
            detail.setObjectName("Muted")
            detail.setWordWrap(True)
            layout.addWidget(detail)
            self.agents_layout.addWidget(card)
        self.agents_layout.addStretch()

    # --------------------------------------------------------
    # Models — model management (language / image / voice / specialized)
    # --------------------------------------------------------

    def build_models(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Models",
            "Talven model roles, local performance profiles, and evaluation evidence.",
            actions=[("Refresh", self.refresh_models, False)],
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("ChatScroll")
        self.models_container = QWidget()
        self.models_layout = QVBoxLayout(self.models_container)
        self.models_layout.setContentsMargins(0, 0, 0, 0)
        self.models_layout.setSpacing(8)
        scroll.setWidget(self.models_container)
        outer.addWidget(scroll, 1)
        return page

    def refresh_models(self):
        if not hasattr(self, "models_layout"):
            return
        while self.models_layout.count():
            item = self.models_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        info = self._model_info()
        loaded = []
        try:
            import urllib.request as _url, json as _json
            req = _url.Request(f"{API_BASE}/models", headers={"Accept": "application/json"})
            with _url.urlopen(req, timeout=5) as response:
                data = _json.loads(response.read().decode("utf-8", "replace"))
                for entry in data.get("data", []):
                    if isinstance(entry, dict) and entry.get("id"):
                        loaded.append(str(entry["id"]))
        except Exception:
            pass
        active_name = info.get("name", "—")
        if active_name != "—" and active_name not in loaded:
            loaded.insert(0, active_name)

        def model_card(name, category, status, extra=""):
            card = QFrame()
            card.setObjectName("InfoCard")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 12, 14, 12)
            layout.setSpacing(4)
            head = QHBoxLayout()
            title = QLabel(name)
            title.setObjectName("CardTitle")
            title.setWordWrap(True)
            head.addWidget(title, 1)
            color = {"Active": "#2ecc8a", "Loaded": "#4d8fff"}.get(status, "#7b8698")
            badge = QLabel(status.upper())
            badge.setStyleSheet(
                f"color: {color}; background: {color}22; border: 1px solid {color}44; "
                "border-radius: 4px; padding: 2px 8px; font-size: 10px; font-weight: 700;")
            head.addWidget(badge)
            layout.addLayout(head)
            sub = QLabel(f"{category}" + (f"  •  {extra}" if extra else ""))
            sub.setObjectName("Muted")
            sub.setWordWrap(True)
            layout.addWidget(sub)
            return card

        section = QLabel("Language models")
        section.setObjectName("SectionTitle")
        self.models_layout.addWidget(section)
        if loaded:
            for name in loaded[:10]:
                status = "Active" if name == active_name else "Loaded"
                extra = (f"{info.get('endpoint', '')}  •  ctx {info.get('ctx', '')}  •  "
                         f"{info.get('threads', '')} threads" if status == "Active" else "local server")
                self.models_layout.addWidget(model_card(name, "Language model", status, extra))
        else:
            self._empty_state(
                self.models_layout,
                "No models report as loaded. Start the local server from Home, "
                "or configure a cloud provider in Settings.",
                actions=[("Open Settings", self.open_settings, True)],
            )
        # Replace empty future-category placeholders with the controls that
        # actually change local model behaviour today.
        telemetry = QFrame(); telemetry.setObjectName("InfoCard")
        telemetry_layout = QVBoxLayout(telemetry)
        telemetry_layout.addWidget(QLabel("TALVEN RUNTIME TELEMETRY", objectName="SmallLabel"))
        try:
            from src.core.runtime_metrics import process_metrics, local_model_server_metrics
            desktop = process_metrics(); server = local_model_server_metrics()
            server_text = (f"{server.get('rss_mib', 0.0):.1f} MiB" if server.get("running")
                           else "not running")
            telemetry_text = (
                f"Talven desktop: {desktop.get('rss_mib', 0.0):.1f} MiB\n"
                f"Local model server: {server_text}\n"
                f"Configured context: {self.settings.get('ctx_size', 2048)}  •  "
                f"threads: {self.settings.get('threads', 8)}  •  "
                f"max response: {self.settings.get('response_max_tokens', 768)}"
            )
        except Exception:
            telemetry_text = "Telemetry is temporarily unavailable."
        telemetry_label = QLabel(telemetry_text); telemetry_label.setObjectName("Muted"); telemetry_label.setWordWrap(True)
        telemetry_layout.addWidget(telemetry_label)
        self.models_layout.addWidget(telemetry)

        engine_card = QFrame(); engine_card.setObjectName("InfoCard")
        engine_layout = QVBoxLayout(engine_card)
        engine_layout.addWidget(QLabel("TALVEN ENGINE", objectName="SmallLabel"))
        engine_state = {"ok": False, "error": "Talven engine has not responded."}
        models = []
        try:
            from src.core.talven_engine import TalvenEngineClient
            engine_client = TalvenEngineClient()
            engine_client.refresh_model_health()
            engine_state = engine_client.status()
            payload = engine_state.get("state", {}) if engine_state.get("ok") else {}
            models = payload.get("models", []) if isinstance(payload, dict) else []
            if engine_state.get("ok"):
                roles = ", ".join(f"{item.get('label', item.get('role', '?'))}: {item.get('state', '?')}" for item in models)
                engine_text = f"Ready • {payload.get('engine', 'talven-engine')} {payload.get('version', '')}\n{roles}"
            else:
                engine_text = f"Unavailable • {engine_state.get('error', 'No engine response')}"
        except Exception as exc:
            engine_text = f"Unavailable • {exc}"
        engine_label = QLabel(engine_text); engine_label.setObjectName("Muted"); engine_label.setWordWrap(True)
        engine_layout.addWidget(engine_label)
        self.models_layout.addWidget(engine_card)

        role_title = QLabel("Talven model roles")
        role_title.setObjectName("SectionTitle")
        self.models_layout.addWidget(role_title)
        if engine_state.get("ok"):
            for item in models:
                card = QFrame(); card.setObjectName("InfoCard")
                layout = QHBoxLayout(card); layout.setContentsMargins(14, 10, 14, 10)
                text_layout = QVBoxLayout()
                title = QLabel(str(item.get("label", item.get("id", "Model"))))
                title.setObjectName("CardTitle")
                text_layout.addWidget(title)
                role = str(item.get("role", "model")).replace("_", " ").title()
                memory = int(item.get("estimated_ram_mib", 0) or 0)
                reference = str(item.get("model_ref") or "No model selected")
                detail = QLabel(f"{role} • approx. {memory:,} MiB when loaded\n{reference}\n{item.get('detail', '')}")
                detail.setObjectName("Muted"); detail.setWordWrap(True)
                text_layout.addWidget(detail)
                layout.addLayout(text_layout, 1)
                state = QLabel(str(item.get("state", "stopped")).upper())
                state.setObjectName("SmallLabel")
                layout.addWidget(state, 0, Qt.AlignmentFlag.AlignTop)
                configure = QPushButton("Configure")
                configure.clicked.connect(
                    lambda checked=False, record=dict(item): self.configure_talven_model(record)
                )
                layout.addWidget(configure, 0, Qt.AlignmentFlag.AlignBottom)
                if item.get("role") in {"coding", "reasoning"}:
                    view_log = QPushButton("View log")
                    view_log.clicked.connect(
                        lambda checked=False, record=dict(item): self.show_talven_model_log(record)
                    )
                    layout.addWidget(view_log, 0, Qt.AlignmentFlag.AlignBottom)
                manages_process = item.get("role") in {"coding", "reasoning"}
                # PID ownership is the safety boundary. A failed role may
                # still have a stuck fetch process; show Stop so the user can
                # end it before selecting Start again.
                running = bool(item.get("pid"))
                if manages_process:
                    lifecycle = QPushButton("Stop" if running else "Start")
                    lifecycle.clicked.connect(
                        lambda checked=False, record=dict(item), stop=bool(running):
                        self.control_talven_model(record, stop=stop)
                    )
                    layout.addWidget(lifecycle, 0, Qt.AlignmentFlag.AlignBottom)
                else:
                    external = QLabel("EXTERNAL")
                    external.setObjectName("SmallLabel")
                    layout.addWidget(external, 0, Qt.AlignmentFlag.AlignBottom)
                self.models_layout.addWidget(card)
        else:
            unavailable = QLabel("Build the Talven engine to activate the persistent model catalog.")
            unavailable.setObjectName("Muted")
            self.models_layout.addWidget(unavailable)

        # Saved active selection + verification state.  Restart reconnects to
        # this exact model or reports what is wrong; it never silently swaps in
        # a different model.
        try:
            from src.core.model_install import (
                library_usage, read_selection, remove_model, verify_installed_model,
            )
            saved_selection = read_selection()
            if isinstance(saved_selection, dict) and saved_selection.get("model_id"):
                verification = verify_installed_model(saved_selection)
                active_card = QFrame(); active_card.setObjectName("InfoCard")
                active_layout = QVBoxLayout(active_card)
                active_layout.setContentsMargins(14, 12, 14, 12)
                active_layout.setSpacing(6)
                header = QHBoxLayout()
                active_title = QLabel("Active model selection")
                active_title.setObjectName("CardTitle")
                header.addWidget(active_title, 1)
                ok = bool(verification.get("ok"))
                badge = QLabel("VERIFIED" if ok else "NEEDS ATTENTION")
                badge.setStyleSheet(
                    "color: #2ecc8a;" if ok else "color: #e8a33d;")
                header.addWidget(badge)
                active_layout.addLayout(header)
                smoke = saved_selection.get("smoke_test") if isinstance(saved_selection.get("smoke_test"), dict) else {}
                active_text = (
                    f"{saved_selection.get('label') or saved_selection.get('model_id')} "
                    f"({saved_selection.get('provider') or 'huggingface'}) • role "
                    f"{saved_selection.get('role', 'coding')} • "
                    f"{'smoke test recorded' if smoke.get('ok') else 'no smoke test recorded'}\n"
                )
                if ok:
                    active_text += f"File verified: {verification.get('model_ref')}"
                else:
                    active_text += (f"{verification.get('error', 'Selection could not be verified.')} "
                                    f"{verification.get('action', '')}")
                active_label = QLabel(active_text)
                active_label.setObjectName("Muted"); active_label.setWordWrap(True)
                active_layout.addWidget(active_label)
                active_buttons = QHBoxLayout()
                reverify = QPushButton("Re-verify")
                reverify.setToolTip("Re-check that the selected model file exists and matches its recorded size and SHA-256.")
                reverify.clicked.connect(self.reverify_saved_model)
                active_buttons.addWidget(reverify)
                active_buttons.addStretch()
                active_layout.addLayout(active_buttons)
                self.models_layout.addWidget(active_card)
            else:
                active_note = QLabel(
                    "No model is selected yet. Search the catalogue below and choose Download & Use; "
                    "Talven will download, validate, install, start, verify and remember one model.")
                active_note.setObjectName("Muted"); active_note.setWordWrap(True)
                self.models_layout.addWidget(active_note)

            usage = library_usage()
            storage_card = QFrame(); storage_card.setObjectName("InfoCard")
            storage_layout = QVBoxLayout(storage_card)
            storage_layout.setContentsMargins(14, 12, 14, 12)
            storage_layout.setSpacing(6)
            storage_title = QLabel("Model library storage")
            storage_title.setObjectName("CardTitle")
            storage_layout.addWidget(storage_title)
            storage_label = QLabel(
                f"{usage.get('total_mib', 0):,.1f} MiB used in {usage.get('base', 'models/')}. "
                "Model weights stay on this computer and are never uploaded.")
            storage_label.setObjectName("Muted"); storage_label.setWordWrap(True)
            storage_layout.addWidget(storage_label)
            for entry in (usage.get("models") or [])[:6]:
                row = QHBoxLayout()
                partial = entry.get("partial_bytes") or 0
                detail = f"{entry.get('model_id') or entry.get('name')} — {entry.get('total_bytes', 0) / (1024 ** 2):,.1f} MiB"
                if partial:
                    detail += " (includes an interrupted partial download)"
                item_label = QLabel(detail)
                item_label.setObjectName("Muted"); item_label.setWordWrap(True)
                row.addWidget(item_label, 1)
                remove_btn = QPushButton("Remove")
                remove_btn.setToolTip("Delete this model's files from Talven's model library. Refused while the model is active.")
                remove_btn.clicked.connect(
                    lambda checked=False, mid=str(entry.get("model_id") or ""):
                    self.remove_library_model(mid))
                row.addWidget(remove_btn)
                storage_layout.addLayout(row)
            if not usage.get("models"):
                empty_lib = QLabel("The model library is empty.")
                empty_lib.setObjectName("Muted")
                storage_layout.addWidget(empty_lib)
            self.models_layout.addWidget(storage_card)
        except Exception as exc:
            library_error = QLabel(f"Saved model status is unavailable: {exc}")
            library_error.setObjectName("Muted"); library_error.setWordWrap(True)
            self.models_layout.addWidget(library_error)

        section = QLabel("Model library")
        section.setObjectName("SectionTitle")
        self.models_layout.addWidget(section)
        library_card = QFrame(); library_card.setObjectName("InfoCard")
        library_layout = QVBoxLayout(library_card)
        library_layout.setContentsMargins(14, 12, 14, 12)
        library_layout.setSpacing(8)
        intro = QLabel(
            "Search real GGUF repositories, inspect quantisation and file size, "
            "download with resume and checksum verification, then assign the file "
            "to a Talven role. Weights are stored in models/ and never uploaded."
        )
        intro.setObjectName("Muted"); intro.setWordWrap(True)
        library_layout.addWidget(intro)
        search_row = QHBoxLayout()
        self.model_library_query = QLineEdit()
        self.model_library_query.setPlaceholderText(
            "Search Hugging Face GGUF models, e.g. qwen2.5-coder 7b")
        self.model_library_query.returnPressed.connect(self.search_model_library)
        search_row.addWidget(self.model_library_query, 1)
        self.model_library_category = QComboBox()
        self.model_library_category.addItem("All GGUF", "all")
        self.model_library_category.addItem("Uncensored", "uncensored")
        self.model_library_category.addItem("Checksummed only", "verified")
        self.model_library_category.setToolTip(
            "Dedicated catalogue categories. 'Uncensored' filters to repositories the "
            "publisher labels uncensored, abliterated, or unfiltered; that label is not "
            "proof that the model never refuses.")
        search_row.addWidget(self.model_library_category)
        self.model_library_provider = QComboBox()
        self.model_library_provider.addItem("All sources", "all")
        try:
            from src.core.model_catalog import PROVIDER_INFO
            for provider_id, info in PROVIDER_INFO.items():
                self.model_library_provider.addItem(info["label"], provider_id)
                self.model_library_provider.setItemData(
                    self.model_library_provider.count() - 1,
                    info["note"], Qt.ItemDataRole.ToolTipRole)
        except Exception:
            self.model_library_provider.addItem("Hugging Face", "huggingface")
            self.model_library_provider.addItem("Ollama library", "ollama")
            self.model_library_provider.addItem("ModelScope", "modelscope")
        self.model_library_provider.setToolTip(
            "Choose a model source. Each source reads live metadata from its own public registry API.")
        search_row.addWidget(self.model_library_provider)
        self.model_library_search_button = QPushButton("Search")
        self.model_library_search_button.clicked.connect(self.search_model_library)
        search_row.addWidget(self.model_library_search_button)
        library_layout.addLayout(search_row)
        self.model_library_status = QLabel("")
        self.model_library_status.setObjectName("Muted"); self.model_library_status.setWordWrap(True)
        library_layout.addWidget(self.model_library_status)
        self.model_library_results_box = QVBoxLayout()
        self.model_library_results_box.setSpacing(6)
        library_layout.addLayout(self.model_library_results_box)
        self.models_layout.addWidget(library_card)

        section = QLabel("Performance profiles")
        section.setObjectName("SectionTitle")
        self.models_layout.addWidget(section)
        try:
            from src.core.operating_system import OperatingSystem
            profiles = OperatingSystem.profiles()
        except Exception:
            profiles = []
        active_profile = self.settings.get("model_profile", "balanced")
        for profile in profiles:
            card = QFrame(); card.setObjectName("InfoCard")
            layout = QHBoxLayout(card); layout.setContentsMargins(14, 10, 14, 10)
            text_layout = QVBoxLayout()
            name = QLabel(profile.get("label", profile.get("id", "Profile"))); name.setObjectName("CardTitle")
            text_layout.addWidget(name)
            details = QLabel(
                f"ctx {profile.get('context_size')} • {profile.get('threads')} threads • "
                f"{profile.get('max_tokens')} response tokens"
            ); details.setObjectName("Muted")
            text_layout.addWidget(details)
            layout.addLayout(text_layout, 1)
            button = QPushButton("Active" if profile.get("id") == active_profile else "Apply")
            button.setEnabled(profile.get("id") != active_profile)
            button.clicked.connect(lambda checked=False, value=profile.get("id"): self.apply_model_profile(value))
            layout.addWidget(button)
            self.models_layout.addWidget(card)

        evaluation_card = QFrame(); evaluation_card.setObjectName("InfoCard")
        evaluation_layout = QVBoxLayout(evaluation_card)
        evaluation_layout.addWidget(QLabel("EVALUATION GUIDANCE", objectName="SmallLabel"))
        try:
            summary = self.agent.evaluations.summary(limit=50) if self.agent else {"count": 0, "passed": 0}
            evaluation_text = f"{summary.get('passed', 0)}/{summary.get('count', 0)} local evaluation runs passed. "
            evaluation_text += "Use Workspace → Evaluations to compare profiles on real scenarios."
        except Exception:
            evaluation_text = "Use Workspace → Evaluations to compare profiles on real scenarios."
        guidance = QLabel(evaluation_text); guidance.setObjectName("Muted"); guidance.setWordWrap(True)
        evaluation_layout.addWidget(guidance)
        self.models_layout.addWidget(evaluation_card)
        self.models_layout.addStretch()

    # ── saved model lifecycle ───────────────────────────────────────────────
    def reconnect_saved_model(self):
        """Validate and reconnect the saved model on startup, off the UI thread."""
        try:
            from src.core.model_install import read_selection
            if not isinstance(read_selection(), dict):
                return
            worker = getattr(self, "_model_reconnect_worker", None)
            if worker is not None and worker.isRunning():
                return
            worker = ModelReconnectWorker()
            self._model_reconnect_worker = worker
            worker.completed.connect(self._model_reconnected)
            worker.start()
        except Exception:
            pass

    def _model_reconnected(self, result):
        if not isinstance(result, dict):
            return
        if result.get("success"):
            self.show_toast(
                f"Reconnected to saved model {result.get('model_id')}.", kind="success")
            self.refresh_models()
        elif result.get("model_id") or result.get("issue"):
            self.show_toast(
                f"Saved model could not be reconnected: {result.get('error', 'unknown error')}",
                kind="error")

    def reverify_saved_model(self):
        try:
            from src.core.model_install import read_selection, verify_installed_model
            result = verify_installed_model(read_selection())
            if result.get("ok"):
                self.show_toast("Saved model files verified.", kind="success")
            else:
                self.show_toast(f"{result.get('error')} {result.get('action', '')}".strip(), kind="error")
            self.refresh_models()
        except Exception as exc:
            self.show_toast(f"Could not verify the saved model: {exc}", kind="error")

    def remove_library_model(self, model_id):
        try:
            from src.core.model_install import remove_model
            answer = QMessageBox.question(
                self, "Remove model from library",
                f"Delete the installed files for {model_id} from Talven's model library?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            result = remove_model(model_id)
            if result.get("success"):
                self.show_toast(f"Removed {model_id} from the model library.", kind="success")
            else:
                self.show_toast(result.get("error", "Could not remove the model."), kind="error")
            self.refresh_models()
        except Exception as exc:
            self.show_toast(f"Could not remove the model: {exc}", kind="error")

    # ── model library ───────────────────────────────────────────────────────
    def _clear_model_library_results(self):
        box = getattr(self, "model_library_results_box", None)
        if box is None:
            return
        while box.count():
            item = box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def search_model_library(self):
        if not hasattr(self, "model_library_results_box"):
            return
        query = self.model_library_query.text().strip()
        self._clear_model_library_results()
        self.model_library_status.setText("Searching the model registry…")
        self.model_library_search_button.setEnabled(False)
        category = self.model_library_category.currentData() or "all"
        provider = self.model_library_provider.currentData() or "all"
        worker = ModelLibraryWorker(query, category=category, provider=provider)
        self._model_library_worker = worker
        worker.results.connect(self._show_model_library_results)
        worker.failed.connect(self._model_library_failed)
        worker.finished.connect(lambda: self.model_library_search_button.setEnabled(True))
        worker.start()

    def _model_library_failed(self, message):
        self.model_library_status.setText(f"Model search failed: {message}")
        self.model_library_search_button.setEnabled(True)

    def _show_model_library_results(self, payload):
        self._clear_model_library_results()
        self.model_library_search_button.setEnabled(True)
        if not isinstance(payload, dict) or not payload.get("results"):
            self.model_library_status.setText(
                "No GGUF repositories matched this search. Try broader terms.")
            return
        error_bits = payload.get("provider_errors") or {}
        error_text = ""
        if isinstance(error_bits, dict) and error_bits:
            error_text = " Unavailable sources: " + "; ".join(
                f"{name}: {info.get('message', 'failed')}"
                for name, info in error_bits.items() if isinstance(info, dict)
            ) + "."
        self.model_library_status.setText(
            f"{payload.get('count', 0)} result(s) from {payload.get('source', 'the registry')}. "
            "Sizes and quantisations come from each registry; nothing is downloaded until you choose a model."
            + error_text)

        from src.core.model_download import model_directory

        for item in payload.get("results", [])[:12]:
            card = QFrame(); card.setObjectName("InfoCard")
            row = QHBoxLayout(card); row.setContentsMargins(12, 10, 12, 10)
            text_layout = QVBoxLayout(); text_layout.setSpacing(3)
            title = QLabel(str(item.get("id", "Model"))); title.setObjectName("CardTitle")
            title.setWordWrap(True)
            text_layout.addWidget(title)
            files = [entry for entry in (item.get("files") or [])
                     if str(entry.get("path", "")).lower().endswith(".gguf")]
            selected = item.get("selected_file") if isinstance(item.get("selected_file"), dict) else {}
            quant = selected.get("quant") or (files[0].get("quant") if files else "")
            size_mib = selected.get("size_mib")
            if size_mib is None and files:
                size_mib = files[0].get("size_mib")
            size_text = f"{size_mib / 1024:.1f} GiB" if size_mib else "size unknown"
            label = str(item.get("uncensored_label") or "")
            fit = item.get("fit") if isinstance(item.get("fit"), dict) else {}
            meta_block = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            registry = meta_block.get("registry_reported", {}) if isinstance(meta_block, dict) else {}
            sources = item.get("sources") if isinstance(item.get("sources"), list) else []
            source_text = item.get("provider_label") or item.get("source") or "registry"
            if len(sources) > 1:
                source_text += f" (+{len(sources) - 1} other source{'s' if len(sources) > 2 else ''})"
            line_one = " • ".join(part for part in (
                source_text,
                f"publisher {item.get('publisher') or 'unknown'}",
                f"licence {item.get('license') or 'unknown'}",
                f"{quant or 'GGUF'}",
                size_text,
            ) if part)
            context = item.get("context_length")
            context_text = (f"context {int(context):,} ({item.get('context_source') or 'source unknown'})"
                            if context else "context unknown")
            ram = fit.get("estimated_ram_mib")
            fit_bits = [
                str(fit.get("recommendation") or str(fit.get("verdict") or "unknown").replace("_", " ")),
                (f"~{int(ram):,} MiB RAM estimated" if ram else "RAM unknown"),
                ("checksum available" if registry.get("has_checksum") else "no checksum"),
            ]
            line_two = " • ".join(fit_bits) + f" • {context_text}"
            reasons = fit.get("reasons") if isinstance(fit.get("reasons"), list) else []
            if reasons:
                line_two += "\n" + " ".join(str(reason) for reason in reasons[:2])
            line_three = (f"{int(item.get('downloads', 0)):,} downloads • "
                          f"updated {str(item.get('updated', ''))[:10] or 'unknown'}")
            if label:
                line_three += (f"\nUncensored claim: {label} — publisher claim, "
                               "not proof of refusal behaviour.")
            details = QLabel(f"{line_one}\n{line_two}\n{line_three}")
            details.setObjectName("Muted"); details.setWordWrap(True)
            text_layout.addWidget(details)
            row.addLayout(text_layout, 1)

            local_dir = model_directory(str(item.get("id", "")))
            installed = [path for path in local_dir.rglob("*.gguf") if path.is_file()] \
                if local_dir.exists() else []
            if installed:
                state = QLabel("DOWNLOADED"); state.setObjectName("SmallLabel")
                row.addWidget(state, 0, Qt.AlignmentFlag.AlignTop)
            action_text = "Verify & Use" if installed else "Download & Use"
            download = QPushButton(action_text)
            download.setToolTip(
                "Inspect, download with resume and checksum verification, validate every "
                "GGUF shard, register it, start the runtime, verify readiness and run a "
                "small smoke-test completion before activating it.")
            download.clicked.connect(
                lambda checked=False, mid=str(item.get("id", "")),
                lbl=str(item.get("title", "")),
                prov=str(item.get("source", "")):
                self.download_catalog_model(mid, lbl, provider=prov))
            row.addWidget(download, 0, Qt.AlignmentFlag.AlignBottom)
            self.model_library_results_box.addWidget(card)

    def download_catalog_model(self, model_id, label="", provider=""):
        if getattr(self, "_model_download_worker", None) is not None \
                and self._model_download_worker.isRunning():
            self.show_toast("Another model download is already running.")
            return
        dialog = QProgressDialog(
            f"Inspecting {label or model_id}…", "Cancel", 0, 100, self)
        dialog.setWindowTitle("Download & Use")
        dialog.setMinimumWidth(480)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setValue(0)
        worker = ModelInstallWorker(model_id, role="coding", provider=provider)
        self._model_download_worker = worker
        self._model_download_dialog = dialog
        dialog.canceled.connect(worker.cancel)
        worker.progress.connect(
            lambda data, d=dialog: self._model_download_progress(data, d))
        worker.completed.connect(
            lambda result, d=dialog: self._model_download_completed(result, d))
        worker.start()
        dialog.show()

    def _model_download_progress(self, data, dialog):
        try:
            if not isinstance(data, dict) or dialog is None:
                return
            stage = str(data.get("stage") or "download")
            message = data.get("message")
            percent = data.get("percent")
            name = str(data.get("file", "")).split("/")[-1]
            if percent is not None:
                dialog.setValue(int(percent))
                dialog.setLabelText(f"{stage.replace('_', ' ').title()}: {name} — {percent:.1f}%")
            elif message:
                dialog.setLabelText(str(message))
            elif name:
                dialog.setLabelText(f"{stage.replace('_', ' ').title()}: {name}…")
        except RuntimeError:
            pass

    def _model_download_completed(self, result, dialog):
        try:
            dialog.setValue(100)
            dialog.close()
        except RuntimeError:
            pass
        if not isinstance(result, dict) or not result.get("success"):
            stage = str((result or {}).get("stage") or "download")
            error = (result or {}).get("error", "Unknown download error.")
            smoke = (result or {}).get("smoke_test") if isinstance((result or {}).get("smoke_test"), dict) else {}
            diagnostic = ""
            if stage == "smoke_test" and smoke.get("checks"):
                diagnostic = " Checks: " + ", ".join(
                    f"{name}={info.get('status') if isinstance(info, dict) else info}"
                    for name, info in smoke["checks"].items())
            self.model_library_status.setText(
                f"Download & Use failed during {stage}: {error}{diagnostic}. "
                "The previous working model was left in place.")
            self.show_toast(f"Model install failed ({stage}): {error}", kind="error")
            return
        total = int(((result.get("downloaded") or {}).get("total_bytes")) or 0)
        fit = result.get("fit") if isinstance(result.get("fit"), dict) else {}
        ram = fit.get("estimated_ram_mib") or 0
        smoke = result.get("smoke_test") if isinstance(result.get("smoke_test"), dict) else {}
        selected = result.get("selected_file") if isinstance(result.get("selected_file"), dict) else {}
        smoke_text = ("smoke test passed" if smoke.get("ok") and not smoke.get("skipped")
                      else "smoke test skipped (test engine)" if smoke.get("skipped") else "smoke test failed")
        self.model_library_status.setText(
            f"{result.get('summary') or result.get('model_id')} installed for the "
            f"{result.get('role', 'coding')} role from {result.get('provider', 'huggingface')}. "
            f"{total / (1024 ** 3):.1f} GiB present; ~{int(ram):,} MiB RAM estimated; "
            f"{selected.get('quant') or 'GGUF'}; {smoke_text}."
        )
        self.show_toast("Model installed, verified and ready.", kind="success")
        self.refresh_models()
        self.search_model_library()

    def assign_downloaded_model(self, model_id):
        """Assign a downloaded GGUF to the coding role and start it safely."""
        try:
            import copy

            from src.core.model_download import model_directory
            from src.core.model_install import validate_gguf_file
            from src.core.model_fit import estimate_fit
            from src.core.talven_engine import TalvenEngineClient

            directory = model_directory(model_id)
            files = sorted(directory.rglob("*.gguf")) if directory.exists() else []
            if not files:
                raise RuntimeError("No downloaded GGUF file was found for this model.")
            # Sharded models must be opened through their first shard.
            main_file = next(
                (path for path in files if "-00001-of-" in path.name), files[0])
            validation = validate_gguf_file(main_file)
            if not validation.get("ok"):
                raise RuntimeError(validation.get("error", "The file is not a valid GGUF model."))
            client = TalvenEngineClient()
            status = client.status()
            if not status.get("ok"):
                raise RuntimeError(status.get("error", "The Talven engine is unavailable."))
            previous = copy.deepcopy(status.get("state", {}).get("models", []))
            models = copy.deepcopy(previous)
            coding = next((item for item in models if item.get("id") == "coding"), None)
            if coding is None:
                raise RuntimeError("The Talven engine has no coding role to assign.")
            if coding.get("pid") and coding.get("state") == "ready":
                raise RuntimeError(
                    "Stop the running coding model first, then assign the new file.")
            fit = estimate_fit(
                [{"path": str(path), "size": path.stat().st_size} for path in files])
            coding.update({
                "label": str(model_id).split("/")[-1],
                "model_ref": str(main_file),
                "state": "stopped",
                "pid": None,
                "estimated_ram_mib": int(fit.get("estimated_ram_mib") or 0),
                "context_size": int(coding.get("context_size") or 4096),
                "detail": f"Downloaded by Talven to {directory}",
            })
            saved = client.replace_models(models)
            if not saved.get("ok"):
                raise RuntimeError(saved.get("error", "The engine did not save the assignment."))
            started = client.start_model("coding")
            if not started.get("ok"):
                try:
                    client.replace_models(previous)
                except Exception:
                    pass
                raise RuntimeError(started.get("error", "The engine refused to start the model."))
            self.show_toast("Coding model assigned and starting.", kind="success")
            self.refresh_models()
        except Exception as exc:
            self.show_toast(f"Could not assign the model: {exc}", kind="error")

    def configure_talven_model(self, record):
        """Persist an explicit model role configuration through talven-engine."""
        role = str(record.get("role", "model")).replace("_", " ").title()
        label, accepted = QInputDialog.getText(
            self, f"Configure {role}", "Display name:",
            QLineEdit.EchoMode.Normal, str(record.get("label", "")),
        )
        if not accepted:
            return
        model_ref, accepted = QInputDialog.getText(
            self, f"Configure {role}", "Model reference or local path:",
            QLineEdit.EchoMode.Normal, str(record.get("model_ref") or ""),
        )
        if not accepted:
            return
        endpoint, accepted = QInputDialog.getText(
            self, f"Configure {role}", "Local endpoint (leave blank when not applicable):",
            QLineEdit.EchoMode.Normal, str(record.get("endpoint") or ""),
        )
        if not accepted:
            return
        try:
            from src.core.talven_engine import TalvenEngineClient
            result = TalvenEngineClient().status()
            state = result.get("state", {}) if result.get("ok") else {}
            models = [dict(item) for item in state.get("models", [])]
            for item in models:
                if item.get("id") == record.get("id"):
                    item["label"] = label.strip() or item.get("label", "Model")
                    item["model_ref"] = model_ref.strip() or None
                    item["endpoint"] = endpoint.strip() or None
                    item["state"] = "stopped"
                    item["detail"] = "Configured in Talven catalog; start the model from Model Manager when installed."
                    break
            saved = TalvenEngineClient().replace_models(models)
            if not saved.get("ok"):
                raise RuntimeError(saved.get("error", "The Talven engine did not save this model."))
            self.refresh_models()
            self.show_toast(f"{role} model configuration saved.", kind="success")
        except Exception as exc:
            self.show_toast(f"Could not save model configuration: {exc}", kind="error")

    def control_talven_model(self, record, *, stop=False):
        """Start or stop only the PID Talven recorded for this model role."""
        role = str(record.get("role", "model")).replace("_", " ").title()
        try:
            from src.core.talven_engine import TalvenEngineClient
            client = TalvenEngineClient()
            result = client.stop_model(str(record.get("id", ""))) if stop else client.start_model(str(record.get("id", "")))
            if not result.get("ok"):
                raise RuntimeError(result.get("error", "Talven could not control this local model."))
            self.refresh_models()
            if stop:
                self.show_toast(f"{role} model stopped.", kind="success")
            else:
                self.show_toast(f"{role} model is starting. The first download or load can take several minutes.", kind="success")
        except Exception as exc:
            self.show_toast(f"Could not control {role.lower()} model: {exc}", kind="error")

    def show_talven_model_log(self, record):
        """Display Talven-captured llama runtime output without a console window."""
        model_id = str(record.get("id", "model"))
        path = DATA / "logs" / f"{model_id}.log"
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            if not content.strip():
                content = "The model has not produced runtime output yet."
        except FileNotFoundError:
            content = "No runtime log exists yet. Start this model once to create one."
        except Exception as exc:
            content = f"Could not read the model log: {exc}"
        dialog = QMessageBox(self)
        dialog.setWindowTitle(f"Talven runtime log — {record.get('label', model_id)}")
        dialog.setText(f"Log file: {path}")
        dialog.setDetailedText(content[-16_000:])
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.exec()

    def apply_model_profile(self, profile_id):
        """Apply one named safe profile; server values activate after restart."""
        try:
            from src.core.operating_system import OperatingSystem
            profile = OperatingSystem.profile(str(profile_id))
            self.settings.update({
                "model_profile": str(profile_id),
                "ctx_size": int(profile["context_size"]),
                "threads": int(profile["threads"]),
                "response_max_tokens": int(profile["max_tokens"]),
            })
            write_json(SETTINGS_FILE, self.settings)
            # A profile is a workspace preference, so keep every already-open
            # chat consistent rather than silently leaving background chats on
            # the old response budget.
            agents = [self.agent] if self.agent is not None else []
            agents.extend(getattr(self, "_agents", {}).values())
            for agent in {id(item): item for item in agents if item is not None}.values():
                agent.model_profile = str(profile_id)
                agent.max_tokens = int(profile["max_tokens"])
            if hasattr(self, "model_profile_selector"):
                index = self.model_profile_selector.findData(profile_id)
                if index >= 0:
                    self.model_profile_selector.setCurrentIndex(index)
            self.refresh_models()
            self.show_toast("Profile applied. Restart Talven to apply context and thread changes.")
        except Exception as exc:
            self.show_toast(f"Could not apply profile: {exc}")

    # --------------------------------------------------------
    # System Health — dedicated diagnostics dashboard
    # --------------------------------------------------------

    def build_health(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "System Health",
            "Every diagnostic in one place: score, tests, crashes, performance, storage, and recommendations.",
            actions=[("Re-run audit", self._rerun_health, True)],
        )

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("ChatScroll")
        self.health_container = QWidget()
        self.health_layout = QVBoxLayout(self.health_container)
        self.health_layout.setContentsMargins(0, 0, 0, 0)
        self.health_layout.setSpacing(8)
        scroll.setWidget(self.health_container)
        outer.addWidget(scroll, 1)
        return page

    def _rerun_health(self):
        self._health_cache = None
        self.refresh_health()

    def _health_section(self, title, lines):
        box = QFrame()
        box.setObjectName("InfoCard")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)
        head = QLabel(title)
        head.setObjectName("CardTitle")
        layout.addWidget(head)
        for line in lines:
            lbl = QLabel(line)
            lbl.setObjectName("Muted")
            lbl.setWordWrap(True)
            layout.addWidget(lbl)
        self.health_layout.addWidget(box)

    def refresh_health(self):
        if not hasattr(self, "health_layout"):
            return
        while self.health_layout.count():
            item = self.health_layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        snapshot = self._health_snapshot(max_age=0.0)
        score = snapshot.get("score", -1)
        score_card = self.make_stat_card(
            "OVERALL HEALTH", f"{score}/100" if score >= 0 else "—",
            "Self-audit score")
        self.health_layout.addWidget(score_card)
        issues = snapshot.get("issues", []) if isinstance(snapshot.get("issues"), list) else []
        crit = [i for i in issues if isinstance(i, dict) and i.get("severity") == "critical"]
        warn = [i for i in issues if isinstance(i, dict) and i.get("severity") == "warning"]
        self._health_section("Tests & checks", [
            f"{sum(1 for c in snapshot.get('checks', []) if isinstance(c, dict) and c.get('ok'))}"
            f"/{len(snapshot.get('checks', []))} checks passing"]
            + [f"✓ {c.get('name')}: {c.get('detail', '')}"[:140]
               for c in snapshot.get("checks", []) if isinstance(c, dict) and c.get("ok")][:12]
            + ([f"✗ {c.get('name')}: {c.get('detail', '')}"[:140]
                for c in snapshot.get("checks", []) if isinstance(c, dict) and not c.get("ok")]
               if any(isinstance(c, dict) and not c.get("ok") for c in snapshot.get("checks", []))
               else ["No failing checks."]))
        # Crash statistics
        crash_lines: list[str] = []
        try:
            log = DATA / "crash.log"
            if log.exists():
                entries = log.read_text(encoding="utf-8", errors="replace").splitlines()
                crash_lines = [f"{len([l for l in entries if l.startswith('[')])} recorded crash event(s), "
                               f"{len(entries)} log lines"]
                crash_lines += entries[-3:] if entries else []
            else:
                crash_lines = ["No crashes recorded."]
        except Exception as exc:
            crash_lines = [f"Crash log unreadable: {exc}"]
        self._health_section("Crash statistics", crash_lines)
        # Performance
        perf = []
        try:
            from src.core.task_checkpoint import TaskCheckpointStore
            durations = []
            for cp in TaskCheckpointStore().recent(limit=20):
                if isinstance(cp, dict) and cp.get("created") and cp.get("updated"):
                    try:
                        import datetime as _dt
                        a = _dt.datetime.fromisoformat(str(cp["created"])[:19])
                        b = _dt.datetime.fromisoformat(str(cp["updated"])[:19])
                        if (b - a).total_seconds() >= 0:
                            durations.append((b - a).total_seconds())
                    except Exception:
                        pass
            if durations:
                durations.sort()
                perf.append(f"{len(durations)} recent tasks, median "
                            f"{durations[len(durations)//2]:.0f}s")
            else:
                perf.append("No timed tasks yet.")
        except Exception:
            perf.append("Performance data unavailable.")
        info = self._model_info()
        perf.append(f"Model: {info.get('name', '—')} ({info.get('status', '—')})")
        self._health_section("Performance", perf)
        # Memory / tools / database / dependencies / config
        mem = self._memory_entries()
        self._health_section("Memory", [f"{len(mem)} persistent entries"])
        stats = self._tool_stats()
        self._health_section("Tool health", [
            f"{stats.get('available', 0)}/{stats.get('total', 0)} tools available, "
            f"{stats.get('runs', 0)} runs, {stats.get('failures', 0)} failures"])
        try:
            stores = [p for p in DATA.glob("*.json")]
            bad = []
            for p in stores:
                try:
                    __import__("json").loads(p.read_text(encoding="utf-8"))
                except Exception:
                    bad.append(p.name)
            self._health_section("Database health", [
                f"{len(stores)} stores, {len(bad)} corrupt" if bad
                else f"{len(stores)} stores, all parse"])
        except Exception:
            pass
        try:
            from src.core.developer import DeveloperConsole
            dep = DeveloperConsole({"settings": self.settings}).dependency_analysis()
            self._health_section("Dependencies", [
                f"Load order: {' → '.join(dep.get('order', []))}"[:200]
                or "No graph available"])
        except Exception:
            pass
        warn_lines = []
        for i in crit:
            warn_lines.append("[critical] %s: %s" % (i.get("area"), i.get("message", ""))[:160])
        for i in warn[:10]:
            warn_lines.append("[warning] %s: %s" % (i.get("area"), i.get("message", ""))[:160])
        self._health_section("Warnings", warn_lines or ["No warnings."])
        recs = snapshot.get("recommendations", []) or []
        self._health_section("Recommendations", recs[:10] or ["Nothing to recommend."])
        self.health_layout.addStretch()

    # --------------------------------------------------------
    # Activity
    # --------------------------------------------------------

    def build_activity(self):
        # Activity command center: sidebar categories instead of
        # overflowing tabs, plus search and log export.
        page = QWidget()

        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 22, 28, 22)
        outer.setSpacing(12)

        self._page_header(
            outer, "Activity",
            "Everything Talven does — filterable, searchable, exportable.",
            actions=[("Export log", self.export_activity_log, False)],
        )

        search_row = QHBoxLayout()
        self.activity_search = QLineEdit()
        self.activity_search.setPlaceholderText("Search activity…")
        self.activity_search.textChanged.connect(self._on_activity_filter)
        search_row.addWidget(self.activity_search, 1)
        self.activity_count = QLabel("")
        self.activity_count.setObjectName("Muted")
        search_row.addWidget(self.activity_count)
        outer.addLayout(search_row)

        body = QHBoxLayout()
        body.setSpacing(12)

        self.activity_categories = QListWidget()
        self.activity_categories.setObjectName("RecentList")
        self.activity_categories.setFixedWidth(150)
        for category in self.ACTIVITY_CATEGORIES:
            self.activity_categories.addItem(category)
        self.activity_categories.setCurrentRow(0)
        self.activity_categories.itemClicked.connect(self._on_activity_filter)
        body.addWidget(self.activity_categories)

        self.activity_list = QListWidget()
        self.activity_list.setObjectName("ActivityList")
        body.addWidget(self.activity_list, 1)

        outer.addLayout(body, 1)
        return page

    def _on_activity_filter(self, *_args):
        try:
            item = self.activity_categories.currentItem()
            self._activity_filter = item.text() if item else "All"
            self._activity_search = self.activity_search.text().lower().strip()
        except Exception:
            pass
        self.refresh_activity()

    def refresh_activity(self):
        if not hasattr(self, "activity_list"):
            return
        filt = getattr(self, "_activity_filter", "All")
        query = getattr(self, "_activity_search", "")
        entries = getattr(self, "_activity_log", []) or []
        shown = [e for e in entries
                 if (filt == "All" or e.get("category") == filt)
                 and (not query or query in e.get("text", "").lower())]
        self.activity_list.clear()
        for entry in shown[:300]:
            self.activity_list.addItem(
                f"{entry.get('ts', '')}   [{entry.get('category', '')}]   {entry.get('text', '')}")
        if not shown:
            self.activity_list.addItem(
                "No activity in this view yet — run a task or send a message.")
        try:
            self.activity_count.setText(f"{len(shown)} shown")
        except Exception:
            pass

    def export_activity_log(self):
        try:
            path, _ = QFileDialog.getSaveFileName(
                self, "Export activity log",
                str(Path.home() / "talven-activity.log"),
                "Log files (*.log);;All files (*)")
            if not path:
                return
            entries = getattr(self, "_activity_log", []) or []
            with open(path, "w", encoding="utf-8") as fh:
                for entry in reversed(entries):
                    fh.write(f"{entry.get('ts', '')} [{entry.get('category', '')}] "
                             f"{entry.get('text', '')}\n")
            self.show_toast(f"Exported {len(entries)} entries.")
            self.log_activity(f"Activity log exported ({len(entries)} entries).")
        except Exception as exc:
            self.show_toast(f"Export failed: {exc}")

    def _make_task_card(self, task: dict) -> QFrame:
        """Build a single task card widget."""
        card = QFrame()
        card.setObjectName("InfoCard")

        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(6)

        # Title row
        title_row = QHBoxLayout()

        title_lbl = QLabel(task.get("title", "Untitled"))
        title_lbl.setObjectName("CardTitle")
        title_row.addWidget(title_lbl, 1)

        # Status badge
        status = task.get("status", "pending")
        status_colors = {
            "active":    "#4d8fff",
            "pending":   "#e8a84e",
            "completed": "#2ecc8a",
            "failed":    "#e84e4e",
            "cancelled": "#7b8698",
        }
        badge_color = status_colors.get(status, "#7b8698")
        badge = QLabel(status.upper())
        badge.setStyleSheet(
            f"color: {badge_color}; background: {badge_color}22; "
            f"border: 1px solid {badge_color}44; border-radius: 4px; "
            "padding: 2px 8px; font-size: 10px; font-weight: 700;"
        )
        title_row.addWidget(badge)

        layout.addLayout(title_row)

        # Description
        desc = task.get("description", "")
        if desc:
            desc_lbl = QLabel(desc[:120] + ("..." if len(desc) > 120 else ""))
            desc_lbl.setObjectName("Muted")
            desc_lbl.setWordWrap(True)
            layout.addWidget(desc_lbl)

        # Priority stars + progress row
        bottom_row = QHBoxLayout()

        priority = int(task.get("priority", 3))
        stars = "★" * priority + "☆" * (5 - priority)
        priority_lbl = QLabel(stars)
        priority_lbl.setStyleSheet("color: #e8a84e; font-size: 11px;")
        bottom_row.addWidget(priority_lbl)

        bottom_row.addStretch()

        # Steps progress
        steps = task.get("steps", [])
        current_step = int(task.get("current_step", 0))
        if steps:
            progress_lbl = QLabel(f"Step {current_step}/{len(steps)}")
            progress_lbl.setObjectName("Muted")
            bottom_row.addWidget(progress_lbl)

        layout.addLayout(bottom_row)

        return card

    def refresh_tasks_panel(self):
        """Reload tasks — delegates to the Tasks command center so one
        code path renders tasks everywhere."""
        try:
            self.refresh_tasks()
        except Exception:
            pass

    # --------------------------------------------------------
    # Navigation
    # --------------------------------------------------------

    def navigate(self, index):
        try:
            index = int(index)
        except Exception:
            return
        if index < 0 or index >= self.stack.count():
            return
        self.stack.setCurrentIndex(index)

        for button in self.nav_buttons:
            button.setProperty(
                "active",
                button.property("page_index") == index
            )
            button.style().unpolish(button)
            button.style().polish(button)

        # Command-center behavior: every page refreshes its live data
        # when opened so health, tasks, and activity are never stale.
        try:
            hook = {
                0: getattr(self, "refresh_home", None),
                1: getattr(self, "_refresh_chat_context", None),
                2: getattr(self, "refresh_tasks", None),
                3: getattr(self, "refresh_projects", None),
                4: getattr(self, "refresh_memory", None),
                5: getattr(self, "refresh_tools", None),
                6: getattr(self, "refresh_artifacts", None),
                7: getattr(self, "refresh_agents", None),
                8: getattr(self, "refresh_models", None),
                9: getattr(self, "refresh_health", None),
                10: getattr(self, "refresh_activity", None),
            }.get(index)
            if callable(hook):
                hook()
        except Exception:
            pass

    def toggle_auto_read(self):
        try:
            enabled = bool(self.auto_read_button.isChecked())
            self.settings["auto_read"] = enabled
            write_json(SETTINGS_FILE, self.settings)
            if not enabled:
                stop_speaking()
            self.show_toast(f"Auto-read {'on' if enabled else 'off'}.")
        except Exception:
            pass

    def create_task_from_chat(self):
        """Task creation shortcut: turn composer text (or the last user
        message) into a tracked task without leaving Chat."""
        try:
            text = ""
            if hasattr(self, "input"):
                text = self.input.toPlainText().strip()
            if not text and self.active_conversation:
                for msg in reversed(self.active_conversation.get("messages", [])):
                    if msg.get("role") == "user" and str(msg.get("content", "")).strip():
                        text = str(msg["content"]).strip()
                        break
            if not text:
                self.show_toast("Type something first, then make it a task.")
                return
            from src.core.task_manager import TaskManager
            task = TaskManager().create_task(
                title=text[:120], description=text,
                conversation_id=(self.active_conversation or {}).get("id", ""))
            self.log_activity(f"Task created from chat: {task.title[:80]}")
            self.show_toast("Task created — see the Tasks page.")
            try:
                self.refresh_tasks()
            except Exception:
                pass
        except Exception as exc:
            self.show_toast(f"Could not create task: {exc}")

    def _refresh_chat_context(self):
        """Update the chat header: current model, project, mode, memory."""
        try:
            info = self._model_info()
            if hasattr(self, "chat_model_label"):
                name = info.get("name", "—")
                short = name.split("/")[-1].split(":")[0][:26] if name != "—" else "…"
                self.chat_model_label.setText(f"model: {short} ({info.get('status', '—')})")
            if hasattr(self, "chat_context"):
                mode = getattr(self.agent, "work_mode", "?") if self.agent else "starting…"
                tools = ""
                try:
                    stats = self._tool_stats()
                    tools = f"  •  {stats.get('available', 0)} tools"
                except Exception:
                    pass
                self.chat_context.setText(
                    f"{self.project_path.name}  •  {mode} mode  •  "
                    f"{len(self._memory_entries())} memories{tools}")
        except Exception:
            pass

    def install_shortcuts(self):
        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+N"))
        action.triggered.connect(self.new_chat)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+K"))
        action.triggered.connect(self.command_palette)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+,"))
        action.triggered.connect(self.open_settings)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+1"))
        action.triggered.connect(lambda: self.navigate(0))
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+["))
        action.triggered.connect(self.toggle_sidebar)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+]"))
        action.triggered.connect(self.toggle_inspector)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+Shift+C"))
        action.triggered.connect(self.copy_chat)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+End"))
        action.triggered.connect(self.scroll_chat_bottom)
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+2"))
        action.triggered.connect(lambda: self.navigate(1))
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+3"))
        action.triggered.connect(lambda: self.navigate(2))
        self.addAction(action)

        action = QAction(self)
        action.setShortcut(QKeySequence("Ctrl+4"))
        action.triggered.connect(lambda: self.navigate(3))
        self.addAction(action)

    # --------------------------------------------------------
    # Notification area, global quick prompt, and system notifications
    # --------------------------------------------------------

    def _setup_global_hotkey(self) -> None:
        """(Re)register the configurable system-wide quick-prompt key."""
        try:
            from src.gui.quick_popup import GlobalHotkey
        except Exception:
            return
        if self._hotkey is not None:
            try:
                self._hotkey.unregister()
            except Exception:
                pass
        sequence = str(self.settings.get("quick_prompt_shortcut", "Ctrl+Alt+Space")).strip()
        if not sequence:
            self._hotkey = None
            return
        try:
            self._hotkey = GlobalHotkey(self, sequence)
            self._hotkey.activated.connect(self.show_quick_prompt)
        except Exception:
            self._hotkey = None

    def show_main_window(self) -> None:
        """Return from the notification area without creating a second window."""
        try:
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
            self.show()
            self.raise_()
            self.activateWindow()
            self.input.setFocus()
        except Exception:
            pass

    def quit_from_tray(self) -> None:
        """Exit Talven fully even when close-to-tray is enabled."""
        try:
            if self._exit_wait_timer is not None:
                self._exit_wait_timer.stop()
        except Exception:
            pass
        self._waiting_for_exit = False
        self._quitting = True
        self._exit_decision = "stop"
        try:
            if self._hotkey is not None:
                self._hotkey.unregister()
        except Exception:
            pass
        try:
            if self.tray is not None and self.tray.icon is not None:
                self.tray.icon.hide()
        except Exception:
            pass
        try:
            self.close()
        except Exception:
            pass
        try:
            QApplication.quit()
        except Exception:
            pass

    def show_quick_prompt(self) -> None:
        """Open the one reusable quick-prompt window (never a second instance)."""
        try:
            if self.quick_popup is None:
                from src.gui.quick_popup import QuickPromptPopup

                self.quick_popup = QuickPromptPopup(self)
            self.quick_popup.open()
        except Exception as exc:
            self.show_toast(f"Could not open the quick prompt: {exc}", kind="error")

    def toggle_quick_prompt(self) -> None:
        try:
            if self.quick_popup is not None and self.quick_popup.isVisible():
                self.quick_popup.hide()
                return
        except RuntimeError:
            self.quick_popup = None
        self.show_quick_prompt()

    def _quick_conversation(self) -> dict:
        """One durable conversation for quick prompts; never a new session per use."""
        for conversation in self.conversations:
            if conversation.get("id") == "quick-prompts":
                return conversation
        conversation = {
            "id": "quick-prompts",
            "title": "Quick prompts",
            "created": time.time(),
            "updated": time.time(),
            "messages": [],
            "quick": True,
        }
        self.conversations.insert(0, conversation)
        try:
            write_json(CONVERSATIONS_FILE, self.conversations)
        except Exception:
            pass
        return conversation

    def quick_prompt(self, text: str, popup=None) -> dict:
        """Run one prompt from the popup, isolated in the quick-prompts chat.

        Approval-required modes are refused here rather than silently running
        without the Run Plan review the main window would show.
        """
        text = str(text or "").strip()
        if not text:
            return {"success": False, "error": "Type a prompt first."}
        mode = "Ask"
        try:
            mode = self.work_mode_selector.currentText()
        except Exception:
            mode = str(self.settings.get("work_mode", "Ask"))
        try:
            from src.core.interaction import requires_approval

            needs_approval = requires_approval(mode)
        except Exception:
            needs_approval = mode in {"Build", "Uncensored"}
        if needs_approval:
            return {
                "success": False,
                "error": (f"Quick prompt does not run {mode} without the Run Plan "
                          "approval. Open Talven and send it there."),
            }
        conversation = self._quick_conversation()
        conv_id = conversation["id"]
        if self.workers.get(conv_id) is not None:
            return {"success": False,
                    "error": "The quick prompt is already running. Wait for it or press Stop."}
        agent = self._conversation_agent(conv_id)
        if agent is None:
            return {"success": False,
                    "error": "Talven is still connecting to the local model."}
        try:
            agent.work_mode = mode
            agent.mode = "chatbot" if mode == "Ask" else "developer"
            agent.coding_workflow = self.settings.get("coding_workflow", "Auto")
            agent.model_profile = self.settings.get("model_profile", "balanced")
            agent.max_tokens = int(self.settings.get("response_max_tokens", 768))
        except Exception:
            pass

        conversation.setdefault("messages", []).append(
            {"role": "user", "content": text, "timestamp": time.time()})
        conversation["updated"] = time.time()
        try:
            write_json(CONVERSATIONS_FILE, self.conversations)
        except Exception:
            pass

        worker = AIWorker(
            agent,
            text,
            stream_enabled=bool(self.settings.get("stream", True)),
            conv_id=conv_id,
        )
        self.workers[conv_id] = worker
        buffer = {"text": ""}

        def _token(tok, target=popup, acc=buffer):
            acc["text"] += str(tok)
            if target is not None:
                try:
                    target.on_token(acc["text"])
                except RuntimeError:
                    pass

        worker.token.connect(_token)
        worker.finished.connect(
            lambda result, cid=conv_id, target=popup: self._quick_prompt_finished(
                cid, result, target)
        )
        worker.start()
        try:
            self.refresh_chat_list()
        except Exception:
            pass
        return {"success": True, "conv_id": conv_id}

    def _quick_prompt_finished(self, conv_id: str, result, popup=None) -> None:
        self.workers.pop(conv_id, None)
        ok = True
        if isinstance(result, dict):
            ok = bool(result.get("success", True))
            response = str(result.get("response") or result.get("error") or "")
        else:
            response = str(result or "")
        if not ok and not response:
            response = "The run did not finish."
        conversation = next(
            (item for item in self.conversations if item.get("id") == conv_id), None)
        if conversation is not None:
            quick_message = {"role": "assistant", "content": response, "timestamp": time.time()}
            if isinstance(result, dict) and isinstance(result.get("outputs"), list) and result.get("outputs"):
                quick_message["artifacts"] = [item for item in result["outputs"] if isinstance(item, dict)]
            conversation.setdefault("messages", []).append(quick_message)
            conversation["updated"] = time.time()
            try:
                write_json(CONVERSATIONS_FILE, self.conversations)
            except Exception:
                pass
            try:
                self.conversation_updated.emit(conv_id)
            except Exception:
                pass
        if popup is not None:
            try:
                popup.on_finished(response, ok)
            except RuntimeError:
                pass
        try:
            self.refresh_chat_list()
        except Exception:
            pass
        try:
            if self.tray is not None and (not self.isVisible() or popup is not None):
                self.tray.notify(
                    "Quick prompt finished." if ok else f"Quick prompt failed: {response[:160]}",
                    kind="normal" if ok else "error",
                    title="Talven quick prompt",
                )
        except Exception:
            pass
        if not ok:
            try:
                self.show_toast(f"Quick prompt failed: {response[:200]}", kind="error")
            except Exception:
                pass

    def stop_quick_prompt(self, conv_id: str = "") -> None:
        conv_id = str(conv_id or "quick-prompts")
        worker = self.workers.get(conv_id)
        if worker is not None:
            try:
                worker.request_stop()
            except Exception:
                pass

    def _notify_system(self, text: str, kind: str = "normal",
                       title: str = "Talven") -> bool:
        """Desktop notification; only when enabled and the tray exists."""
        try:
            if not bool(self.settings.get("notify_system", True)):
                return False
            if self.tray is None:
                return False
            return self.tray.notify(text, kind=kind, title=title)
        except Exception:
            return False

    # --------------------------------------------------------
    # AI startup
    # --------------------------------------------------------

    def start_ai(self):
        self.log_activity("Connecting to local AI server...")

        # A previous attempt already succeeded and the server is
        # still up — skip restarting anything.
        if self.agent is not None and api_healthy():
            return

        if api_healthy():
            self.on_server_ready(
                True,
                "Local AI server already running"
            )
            return

        self.server_worker = ServerWorker(self.settings)
        self.server_worker.ready.connect(
            self.on_server_ready
        )
        self.server_worker.start()

    def on_server_ready(self, ok, message):
        if ok:
            self.ai_status.setText("Ready")
            self.ai_status.setProperty("ready", True)
            self._server_retries = 0
            self._cloud_fallback = False

            _mshort = self.settings.get("model_repo", MODEL_REPO).split("/")[-1].split(":")[0]
            self.sidebar_model_status.setText(
                f"Ready  \u2014  {_mshort}"
            )

            self.inspector_ai.setText(
                f"{_mshort}  \u2014  Ready"
            )

            self.home_ai_card.value_label.setText(
                "READY"
            )

            self.status.showMessage(message)
            self.log_activity(message)

            try:
                self.provider = build_provider(self.settings)

                if self.provider is None:
                    raise RuntimeError(
                        "Could not construct local provider"
                    )

                _mode = "chatbot" if self.settings.get("chatbot_mode", False) else "developer"
                self.agent = build_agent(
                    self.provider,
                    self.project_path,
                    _mode, self.settings,
                )

                self.log_activity(
                    "Talven agent initialized"
                )
                # Seed the per-chat agent cache with the freshly built agent
                # for the visible conversation; other chats build lazily.
                try:
                    self._agents = {}
                    active_id = (self.active_conversation or {}).get("id", "")
                    if active_id:
                        self._agents[active_id] = self.agent
                except Exception:
                    pass
                # Dependency-aware startup: validate modules in load
                # order and log the report (Memory/Database/Model/Tools
                # must be OK before full activation).
                try:
                    self._log_startup_report()
                except Exception:
                    pass
                # Restart awareness: brief on what happened while away and
                # surface anything interrupted for resume.
                try:
                    self._startup_briefing()
                except Exception:
                    pass

            except Exception as exc:
                self.log_activity(
                    "Agent initialization failed: " + str(exc)
                )

        else:
            self.ai_status.setText("Offline")
            self.ai_status.setProperty("ready", False)
            self.inspector_ai.setText("Offline")
            self.sidebar_model_status.setText("Offline")
            self.home_ai_card.value_label.setText("OFFLINE")
            self.status.showMessage(message)
            self.log_activity(message)

            # Self-heal: the local server can die or be slow to
            # load its model. Retry a few times before giving up
            # so a restart is rarely needed.
            self._server_retries = getattr(self, "_server_retries", 0) + 1
            if self._server_retries <= 3:
                self.log_activity(
                    f"Retrying local AI server ({self._server_retries}/3)..."
                )
                QTimer.singleShot(10_000, self.start_ai)
            elif not self._try_cloud_fallback():
                self._server_retries = 0

        self.refresh_style(self.ai_status)

    # --------------------------------------------------------
    # Conversations
    # --------------------------------------------------------

    def _conversation_agent(self, conv_id):
        """One Agent per chat: concurrent runs never share history, working
        memory, attachments, mission state, or stop flags."""
        try:
            agent = self._agents.get(conv_id)
            if agent is None:
                if self.provider is None:
                    return None
                _mode = "chatbot" if self.settings.get("chatbot_mode", False) else "developer"
                agent = build_agent(self.provider, self.project_path, _mode, self.settings)
                if agent is None:
                    return None
                messages = []
                for conversation in self.conversations:
                    if conversation.get("id") == conv_id:
                        messages = conversation.get("messages", [])
                        break
                try:
                    agent.set_conversation(conv_id, messages)
                except Exception:
                    try:
                        agent.load_history(messages, conversation_id=conv_id)
                        agent._active_conversation_id = conv_id
                    except Exception:
                        pass
                self._agents[conv_id] = agent
            return agent
        except Exception:
            return None

    def _reasoning_agent(self, conv_id):
        """Build a per-chat Phi-4 agent only when Talven's managed role is ready."""
        key = f"{conv_id}:reasoning"
        if key in self._agents:
            return self._agents[key]
        try:
            from src.core.talven_engine import TalvenEngineClient
            state = TalvenEngineClient().refresh_model_health().get("state", {})
            record = next((item for item in state.get("models", []) if item.get("id") == "reasoning"), None)
            if not record or record.get("state") != "ready":
                self.show_toast("Reasoning model is not ready. Start Phi-4 from Models first.", kind="error")
                return None
            endpoint = str(record.get("endpoint") or "").removeprefix("http://").split(":")
            if len(endpoint) != 2:
                raise RuntimeError("Reasoning endpoint is invalid")
            settings = dict(self.settings)
            settings.update({"model_repo": record.get("model_ref") or record.get("label"),
                             "server_host": endpoint[0], "server_port": int(endpoint[1])})
            provider = build_provider(settings)
            agent = build_agent(provider, self.project_path, "developer", settings)
            messages = next((item.get("messages", []) for item in self.conversations if item.get("id") == conv_id), [])
            agent.set_conversation(conv_id, messages)
            self._agents[key] = agent
            return agent
        except Exception as exc:
            self.show_toast(f"Could not prepare the reasoning model: {exc}", kind="error")
            return None

    def new_chat(self):
        conversation = {
            "id": str(int(time.time() * 1000)),
            "title": "New conversation",
            "created": time.time(),
            "updated": time.time(),
            "messages": [],
        }

        self.conversations.insert(0, conversation)
        self.active_conversation = conversation

        write_json(
            CONVERSATIONS_FILE,
            self.conversations
        )

        # This chat gets its own agent (shared agents would interleave
        # history and working memory across concurrent runs).
        self.current_worker = None
        self.current_assistant_card = None
        self.current_run_card = None
        self.agent = self._conversation_agent(conversation["id"])

        self.render_conversation()
        self.refresh_all()
        self.navigate(1)

        self.input.setFocus()

    def select_conversation(self, item):
        cid = item.data(Qt.ItemDataRole.UserRole)

        for conversation in self.conversations:
            if conversation["id"] == cid:
                self.active_conversation = conversation
                break

        # Swap to this chat's agent and mirror its live run (if any).
        self.agent = self._conversation_agent(cid)
        self.current_worker = self.workers.get(cid)
        self.current_assistant_card = None
        self.current_run_card = None

        self.render_conversation()
        self._update_stop_visibility()
        # A run in this chat may have paused on a question while the user was
        # elsewhere.  Offer it again now that the chat is visible.
        QTimer.singleShot(0, lambda cid=cid: self._offer_pending_question(cid))

    def edit_message(self, index: int):
        """Load a user message back into the composer and drop its reactions.

        Editing is an explicit branch point: the edited prompt and everything
        the model said after it are removed so the next send cannot duplicate the
        old exchange. A run in this chat must finish or stop first.
        """
        conversation = self.active_conversation or {}
        conv_id = conversation.get("id", "")
        if conv_id and self.workers.get(conv_id) is not None:
            self.show_toast("Stop this chat's current run before editing a message.")
            return
        messages = conversation.get("messages", [])
        if not (0 <= int(index) < len(messages)):
            return
        message = messages[int(index)]
        if message.get("role") != "user":
            return
        text = str(message.get("content", ""))
        if not text.strip():
            return
        del messages[int(index):]
        conversation["updated"] = time.time()
        try:
            write_json(CONVERSATIONS_FILE, self.conversations)
        except Exception:
            pass
        self.input.setPlainText(text)
        self.input.setFocus()
        self.render_conversation()
        self.show_toast("Message loaded for editing — send to continue from here.")

    def render_conversation(self):
        # Preserve a reader's scroll position: only follow the bottom when the
        # view was already there (or the caller explicitly asked for it, e.g.
        # after sending a message or opening a chat).
        follow_bottom = self._is_near_bottom() or bool(
            getattr(self, "_scroll_bottom_on_render", False))
        self._scroll_bottom_on_render = False

        while self.chat_layout.count():
            item = self.chat_layout.takeAt(0)
            widget = item.widget()

            if widget:
                widget.deleteLater()

        if not self.active_conversation:
            self.chat_title.setText("New conversation")
            self.chat_layout.addStretch()
            return

        self.chat_title.setText(
            self.active_conversation.get(
                "title",
                "Conversation"
            )
        )

        messages = self.active_conversation.get(
            "messages",
            []
        )

        self._restore_draft_for_active()

        for i, message in enumerate(messages):
            show_time = bool(self.settings.get("show_timestamps", False))
            stamp = ""
            try:
                if show_time and message.get("timestamp"):
                    stamp = time.strftime(
                        "%H:%M", time.localtime(float(message["timestamp"])))
            except Exception:
                stamp = ""
            card = MessageCard(
                message.get("role", "assistant"),
                message.get("content", ""),
                msg_index=i,
                show_time=show_time,
                timestamp=stamp,
                artifacts=message.get("artifacts") or [],
                conversation_id=self.active_conversation.get("id", ""),
            )
            if message.get("role") == "assistant":
                cid = self.active_conversation.get("id", "")
                content_snapshot = message.get("content", "")
                card.regenerate_requested.connect(
                    lambda idx, uc=content_snapshot: self.regenerate_message(uc)
                )
                card.branch_requested.connect(self.fork_from_message)
                card.rating_submitted.connect(
                    lambda idx, r, cid2=cid: self.save_rating(cid2, idx, r)
                )
            else:
                card.edit_requested.connect(self.edit_message)
            self.chat_layout.addWidget(card)

        # A run is live in this chat: show a placeholder card so streamed
        # tokens have somewhere to land when this view is open.
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            if active_id and self.workers.get(active_id) is not None:
                placeholder = MessageCard(
                    "assistant", "_Still generating — live output appears here._")
                self.chat_layout.addWidget(placeholder)
                self.current_assistant_card = placeholder
            else:
                self.current_assistant_card = None
                self.current_run_card = None
        except Exception:
            pass

        self.chat_layout.addStretch()

        if follow_bottom:
            QTimer.singleShot(0, self.scroll_chat_bottom)

    def _is_near_bottom(self, threshold: int = 80) -> bool:
        """True when the chat view is (close to) the newest message."""
        try:
            bar = self.chat_scroll.verticalScrollBar()
            return (bar.maximum() - bar.value()) <= max(8, int(threshold))
        except Exception:
            return True

    def scroll_chat_bottom(self):
        bar = self.chat_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def add_message(self, role, content):
        if not self.active_conversation:
            self.new_chat()

        message = {
            "role": role,
            "content": content,
            "timestamp": time.time(),
        }

        self.active_conversation["messages"].append(message)
        self.active_conversation["updated"] = time.time()

        self._scroll_bottom_on_render = True
        self.render_conversation()

        write_json(
            CONVERSATIONS_FILE,
            self.conversations
        )

        try:
            self.conversation_updated.emit(self.active_conversation.get("id", ""))
        except Exception:
            pass

    def _refresh_attachment_label(self):
        """Rebuild the attachment chip row. Each chip carries its own ✕."""
        # Clear old chips
        while self.chips_row.count():
            item = self.chips_row.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()
        if not self.pending_attachments:
            self.chips_container.setVisible(False)
            return
        self.chips_container.setVisible(True)
        for path in self.pending_attachments:
            chip = QFrame()
            chip.setObjectName("AttachChip")
            row = QHBoxLayout(chip)
            row.setContentsMargins(8, 2, 4, 2)
            row.setSpacing(4)
            name = QLabel(Path(path).name or path)
            name.setObjectName("Muted")
            row.addWidget(name)
            remove = QToolButton()
            remove.setText("✕")
            remove.setObjectName("ChipX")
            remove.setToolTip(f"Remove {Path(path).name}")
            remove.setFixedSize(20, 20)
            remove.clicked.connect(
                lambda checked=False, p=path: self.remove_attachment(p))
            row.addWidget(remove)
            self.chips_row.addWidget(chip)
        self.chips_row.addStretch()

    def remove_attachment(self, path):
        self.pending_attachments = [
            item for item in self.pending_attachments if item != path]
        self._refresh_attachment_label()

    def attach_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Attach files to Talven", "", "All files (*.*)")
        if files:
            self.pending_attachments = list(dict.fromkeys(self.pending_attachments + files))
            self._refresh_attachment_label()

    def attach_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Attach folder to Talven")
        if folder:
            self.pending_attachments = list(dict.fromkeys(self.pending_attachments + [folder]))
            self._refresh_attachment_label()

    def clear_attachments(self):
        self.pending_attachments = []
        if self.agent and hasattr(self.agent, "clear_attachments"):
            self.agent.clear_attachments()
        self._refresh_attachment_label()

    def _approve_run_control(self, request: str, work_mode: str = "Build") -> bool:
        """Show the editable contract for a full-capability run and save it."""
        try:
            from src.core.run_control import draft_run_control
            control = draft_run_control(
                request, work_mode, self.coding_workflow_selector.currentText(),
                {"max_minutes": self.settings.get("task_max_minutes", 30),
                 "max_tool_calls": self.settings.get("task_max_tool_calls", 12),
                 "max_files": self.settings.get("task_max_files", 20)},
            )
        except Exception:
            control = {"purpose": request[:180], "steps": [], "definition_of_done": [],
                       "limits": {"max_minutes": 30, "max_tool_calls": 12, "max_files": 20}}

        # Offscreen Qt is the explicit automated-test platform. Modal dialogs
        # cannot be answered there, so approve the same bounded draft that a
        # user would review. Real desktop sessions always retain the dialog.
        if os.environ.get("QT_QPA_PLATFORM", "").casefold() == "offscreen":
            control["approved"] = True
            self.agent.set_run_control(control)
            return True

        if not self.settings.get("show_run_plan", True):
            control["approved"] = True
            self.agent.set_run_control(control)
            return True

        dialog = QDialog(self)
        dialog.setWindowTitle("Run Plan — review before Talven starts")
        dialog.setMinimumSize(610, 520)
        layout = QVBoxLayout(dialog)
        intro = QLabel("Talven will enforce these limits. Edit the purpose or steps if needed, then start the run.")
        intro.setWordWrap(True); intro.setObjectName("Muted")
        layout.addWidget(intro)
        form = QFormLayout()
        purpose = QLineEdit(str(control.get("purpose", "")))
        form.addRow("Goal", purpose)
        limits = control.get("limits", {})
        minutes = QSpinBox(); minutes.setRange(1, 240); minutes.setValue(int(limits.get("max_minutes", 30)))
        tools = QSpinBox(); tools.setRange(1, 100); tools.setValue(int(limits.get("max_tool_calls", 12)))
        files = QSpinBox(); files.setRange(1, 200); files.setValue(int(limits.get("max_files", 20)))
        form.addRow("Time limit (minutes)", minutes)
        form.addRow("Tool-call limit", tools)
        form.addRow("File-change limit", files)
        layout.addLayout(form)
        layout.addWidget(QLabel("Proposed steps"))
        steps = QTextEdit(); steps.setPlainText("\n".join(f"- {item}" for item in control.get("steps", []))); steps.setMaximumHeight(135)
        layout.addWidget(steps)
        layout.addWidget(QLabel("Definition of done"))
        done = QTextEdit(); done.setPlainText("\n".join(f"- {item}" for item in control.get("definition_of_done", []))); done.setMaximumHeight(115)
        layout.addWidget(done)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        start = buttons.addButton("Start run", QDialogButtonBox.ButtonRole.AcceptRole)
        start.setObjectName("PrimaryButton")
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        clean_lines = lambda value: [line.lstrip("-• ").strip() for line in value.splitlines() if line.strip()]
        control.update({
            "purpose": purpose.text().strip() or control.get("purpose", request[:180]),
            "steps": clean_lines(steps.toPlainText()),
            "definition_of_done": clean_lines(done.toPlainText()),
            "limits": {"max_minutes": minutes.value(), "max_tool_calls": tools.value(), "max_files": files.value()},
            "approved": True,
        })
        self.settings.update({"task_max_minutes": minutes.value(), "task_max_tool_calls": tools.value(), "task_max_files": files.value()})
        write_json(SETTINGS_FILE, self.settings)
        self.agent.set_run_control(control)
        return True

    def send_message(self):
        text = self.input.toPlainText().strip()

        if not text:
            return

        if not self.active_conversation:
            self.new_chat()

        conv_id = self.active_conversation["id"]

        # Per-chat runs: another chat may be generating, but THIS chat
        # takes only one run at a time.
        if self.workers.get(conv_id) is not None:
            self.show_toast("This chat is already generating — it will continue in the background.")
            return

        self.agent = self._conversation_agent(conv_id)
        if getattr(self, "model_role_selector", None) and self.model_role_selector.currentData() == "reasoning":
            self.agent = self._reasoning_agent(conv_id)
        if not self.agent:
            self.show_toast(
                "Talven is still connecting to the local model."
            )
            return
        self.agent.work_mode = self.work_mode_selector.currentText()
        self.agent.coding_workflow = self.coding_workflow_selector.currentText()
        self.agent.vision_provider = self.settings.get("vision_provider", "None")
        self.agent.vision_endpoint = self.settings.get("vision_endpoint", "")
        active_mode = self.work_mode_selector.currentText()
        if active_mode in {"Build", "Uncensored"} and not self._approve_run_control(text, active_mode):
            return
        profile_id = self.model_profile_selector.currentData() or "balanced"
        try:
            from src.core.operating_system import OperatingSystem
            profile = OperatingSystem.profile(profile_id)
            self.agent.model_profile = profile_id
            self.agent.max_tokens = int(profile["max_tokens"])
        except Exception:
            profile_id = "balanced"
        # Attachments belong to the message being sent: snapshot them into
        # this run *before* clearing the composer, and render the snapshot in
        # the transcript.  (Clearing first was why attachment names vanished.)
        attachments_for_run = list(self.pending_attachments)
        if hasattr(self.agent, "set_attachments"):
            self.agent.set_attachments(attachments_for_run)
        self.pending_attachments = []
        self._refresh_attachment_label()
        # The workbench modes are project workflows.  Do not leave Build/Plan/
        # Review in the old conversational-only route just because the legacy
        # Dev toggle was previously set to Chatbot.
        if self.agent.work_mode in {"Plan", "Build", "Review", "Uncensored"}:
            self.agent.mode = "developer"
        self.settings["work_mode"] = self.agent.work_mode
        self.settings["coding_workflow"] = self.agent.coding_workflow
        self.settings["model_profile"] = profile_id
        self.settings["chat_model_role"] = self.model_role_selector.currentData() if hasattr(self, "model_role_selector") else "coding"
        write_json(SETTINGS_FILE, self.settings)

        # TASK 5: Detect passphrase SILENTLY — no toast, no log entry visible to user.
        # Strip the passphrase from the display text before showing in chat.
        display_text = text
        if self.agent and hasattr(self.agent, "check_passphrase"):
            newly_activated = self.agent.check_passphrase(text)
            if newly_activated:
                self.update_elite_banner(True)
        if self.agent and hasattr(self.agent, "strip_passphrase"):
            display_text = self.agent.strip_passphrase(text)

        # If the message was ONLY the passphrase (nothing else), don't
        # send anything to the AI — the activation is the only action needed.
        # Show a silent system note in the chat instead.
        if not display_text:
            if self.agent and self.agent.developer_unlocked:
                # Activated — show subtle confirmation, update banner
                self.update_elite_banner(True)
                self.add_message(
                    "assistant",
                    "_Elite mode is now active in this conversation._"
                )
            else:
                # Deactivated
                self.update_elite_banner(False)
                self.add_message(
                    "assistant",
                    "_Elite mode deactivated._"
                )
            self.input.clear()
            return

        # Show the cleaned message in the conversation (without the passphrase).
        # Attached files remain local and read-only; show names rather than
        # dumping their contents into the transcript.
        if attachments_for_run:
            names = ", ".join(Path(path).name or path for path in attachments_for_run)
            display_text += f"\n\n[Attached for this task: {names}]"
        self.add_message("user", display_text)
        self.input.clear()

        if (
            self.settings.get("auto_title", True)
            and
            self.active_conversation.get("title") ==
            "New conversation"
        ):
            title = display_text.replace("\n", " ").strip()
            if len(title) > 42:
                title = title[:42].rstrip() + "..."
            self.active_conversation["title"] = title
            self.chat_title.setText(title)

        self.current_assistant_card = MessageCard(
            "assistant",
            ""
        )

        if self.work_mode_selector.currentText() in {"Build", "Uncensored"}:
            self.current_run_card = TaskRunCard(display_text)
            self.chat_layout.insertWidget(self.chat_layout.count() - 1, self.current_run_card)

        self.chat_layout.insertWidget(
            self.chat_layout.count() - 1,
            self.current_assistant_card
        )

        # NOTE: the send button stays enabled during runs on purpose — other
        # chats remain usable while one generates. The per-chat worker guard
        # above is what prevents double-sending into the same chat.
        self.stop_button.setEnabled(True)
        self._update_stop_visibility()
        self._stream_buffer = ""
        self._build_stream_notice_shown = False
        self._flush_timer = QTimer()
        self._flush_timer.setInterval(150)
        self._flush_timer.timeout.connect(self._flush_stream_buffer)
        self._flush_timer.start()

        self.activity_now.setText("Thinking")
        self.log_activity("Agent started: " + display_text[:80])

        # Send the original text (with passphrase) to the agent so it
        # can detect and activate elite mode internally; agent strips it
        # before passing to the LLM.
        worker = AIWorker(
            self.agent,
            text,
            stream_enabled=bool(self.settings.get("stream", True)),
            conv_id=conv_id,
        )
        self.workers[conv_id] = worker
        self.current_worker = worker
        try:
            if self.tray is not None:
                self.tray.set_running(True)
        except Exception:
            pass

        worker.token.connect(
            lambda tok, cid=conv_id: self.on_token(tok, cid)
        )

        worker.activity.connect(
            lambda msg, cid=conv_id: self.on_activity(msg, cid)
        )

        worker.finished.connect(
            lambda result, cid=conv_id: self.on_ai_finished(result, cid)
        )

        self._run_started = time.time()
        self._activity_base = "Thinking"
        try:
            stop_speaking()
        except Exception:
            pass
        try:
            self._elapsed_timer.start()
        except Exception:
            pass
        worker.start()
        self._update_stop_visibility()
        self.refresh_chat_list()

    def on_token(self, token, conv_id=None):
        # Tokens from background chats accumulate silently in their worker;
        # only the visible chat renders.
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            if conv_id is not None and conv_id != active_id:
                return
        except Exception:
            pass
        if not self.current_assistant_card:
            return
        self._stream_conv = conv_id
        # Stream in every work mode, including Build.  Source files are still
        # saved as artifacts by the agent; hiding the stream made a long Build
        # run look frozen behind one static notice.
        self._stream_buffer = getattr(self, "_stream_buffer", "") + str(token)
        should_flush = (
            "\n\n" in self._stream_buffer
            or (self._stream_buffer.count("```") % 2 == 0 and "```" in self._stream_buffer)
            or len(self._stream_buffer) > 200
        )
        if should_flush:
            self._flush_stream_buffer()

    def _flush_stream_buffer(self):
        buf = getattr(self, "_stream_buffer", "")
        if not buf or not self.current_assistant_card:
            return
        # Tokens buffered for another chat must never land in this view.
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            if getattr(self, "_stream_conv", None) not in (None, active_id):
                self._stream_buffer = ""
                return
        except Exception:
            pass
        try:
            follow = self._is_near_bottom()
            self.current_assistant_card._stream_text = (
                getattr(self.current_assistant_card, "_stream_text", "") + buf
            )
            self._stream_buffer = ""
            self.current_assistant_card.set_text(self.current_assistant_card._stream_text)
            # Persist the visible partial answer (throttled) so a crash or
            # force-close does not lose work the user already saw streaming.
            now = time.time()
            if now - getattr(self, "_last_partial_save", 0.0) >= 1.0:
                self._last_partial_save = now
                try:
                    active_id = (self.active_conversation or {}).get("id", "")
                    agent = self._agents.get(active_id)
                    if agent is not None and getattr(agent, "session_state", None) is not None:
                        agent.session_state.set_partial(
                            self.current_assistant_card._stream_text)
                except Exception:
                    pass
            if follow:
                QTimer.singleShot(0, self.scroll_chat_bottom)
        except RuntimeError:
            self.current_assistant_card = None
            self._stream_buffer = ""
            if hasattr(self, "_flush_timer"):
                self._flush_timer.stop()

    def _tick_elapsed(self):
        try:
            if self.current_worker is not None:
                elapsed = max(int(time.time() - (self._run_started or time.time())), 0)
                base = getattr(self, "_activity_base", "Working")
                self.activity_now.setText(f"{base} ({elapsed}s)")
        except Exception:
            pass
        try:
            self._refresh_inspector_runs()
        except Exception:
            pass

    def on_activity(self, text, conv_id=None):
        try:
            self._activity_base = str(text)
        except Exception:
            pass
        self.activity_now.setText(str(text))
        self.log_activity(str(text))
        self._refresh_agent_control_center()
        # Run-card events belong to the visible chat only.
        try:
            active_id = (self.active_conversation or {}).get("id", "")
            if (conv_id is None or conv_id == active_id) and self.current_run_card:
                try:
                    self.current_run_card.add_event(str(text))
                except RuntimeError:
                    pass
        except Exception:
            pass

    def on_ai_finished(self, result, conv_id=None):
        """Finish a run. The cleanup below must ALWAYS run —
        a raising post-response hook must never leave the
        composer locked or the conversation unwritten."""
        active_id = (self.active_conversation or {}).get("id", "")
        if conv_id is None:
            conv_id = active_id
        worker = self.workers.pop(conv_id, None)
        run_agent = getattr(worker, "agent", None) or self.agent
        try:
            self._refresh_agent_control_center()
        except Exception:
            pass
        try:
            self._handle_ai_finished(result, conv_id, run_agent)
            self._maybe_ask_user(result, conv_id)
        except Exception:
            try:
                self.log_activity(
                    "Response handling error:\n" + traceback.format_exc()
                )
            except Exception:
                pass
        finally:
            self.send_button.setEnabled(True)
            if conv_id == active_id:
                if hasattr(self, "_flush_timer"):
                    try:
                        self._flush_timer.stop()
                    except Exception:
                        pass
                try:
                    self._elapsed_timer.stop()
                    self._activity_base = "Idle"
                except Exception:
                    pass
                self.current_worker = None
                self.current_assistant_card = None
                self.current_run_card = None
            elif not self.workers:
                # No runs left anywhere: settle the global indicators.
                try:
                    self._elapsed_timer.stop()
                    self._activity_base = "Idle"
                except Exception:
                    pass
                self.activity_now.setText("Idle")
            self._update_stop_visibility()
            self.refresh_chat_list()
            try:
                if self.tray is not None:
                    self.tray.set_running(bool(self.workers))
            except Exception:
                pass

    def _maybe_ask_user(self, result, conv_id=None):
        """The agent paused mid-run with a question: present options and
        auto-send the answer so the run resumes without manual pasting."""
        try:
            if not isinstance(result, dict):
                return
            payload = result.get("ask_user")
            if not isinstance(payload, dict):
                return
            question = str(payload.get("question", "")).strip()
            if not question:
                return
            active_id = (self.active_conversation or {}).get("id", "")
            if conv_id is not None and conv_id != active_id:
                # The question belongs to a background chat: point there
                # instead of hijacking the visible composer.
                title = ""
                known = False
                for conversation in self.conversations:
                    if conversation.get("id") == conv_id:
                        title = conversation.get("title", "")
                        known = True
                        break
                if not known:
                    return  # chat deleted mid-run; drop the question
                self.show_toast(
                    f"Chat '{title[:40]}' needs your input — open it to answer.")
                self._notify_system(
                    f"Chat '{title[:40]}' needs your input: {question[:140]}",
                    kind="warning", title="Talven needs input")
                self.log_activity(
                    f"Agent asks in '{title[:60]}': {question[:120]}")
                return
            options = [str(o) for o in (payload.get("options", []) or []) if str(o).strip()]
            self.log_activity(f"Agent asks: {question[:120]}")
            self._notify_system(
                f"Talven needs your input: {question[:140]}",
                kind="warning", title="Talven needs input")
            self._ask_pending_question(
                conv_id or active_id,
                question,
                options,
                str(payload.get("original_request", "") or ""),
            )
        except Exception as exc:
            self.log_activity(f"Question dialog failed: {exc}")

    def _offer_pending_question(self, conv_id):
        """Re-offer an unanswered question when its chat is reopened."""
        try:
            from src.core.interaction import PendingQuestionStore

            if not conv_id or (self.active_conversation or {}).get("id") != conv_id:
                return
            worker = self.workers.get(conv_id)
            if worker is not None and worker.isRunning():
                return
            record = PendingQuestionStore().get(conv_id)
            if not isinstance(record, dict) or not str(record.get("question", "")).strip():
                return
            self._ask_pending_question(
                conv_id,
                str(record.get("question", "")).strip(),
                list(record.get("options") or []),
                str(record.get("original_request", "") or ""),
            )
        except Exception as exc:
            self.log_activity(f"Could not restore pending question: {exc}")

    def _ask_pending_question(self, conv_id, question, options, original_request=""):
        options = [str(o) for o in (options or []) if str(o).strip()]
        if options:
            answer, ok = QInputDialog.getItem(
                self, "Talven needs your input", question, options, 0, True)
        else:
            answer, ok = QInputDialog.getText(
                self, "Talven needs your input", question)
        if not ok or not str(answer).strip():
            # Keep the pending record so the question is offered again when
            # this chat is reopened, instead of silently dropping it.
            self.show_toast("Answer skipped — the question stays pending for this chat.")
            return
        self._resume_from_question(
            conv_id, question, str(answer).strip(), original_request)

    def _resume_from_question(self, conv_id, question, answer, original_request=""):
        """Resume a paused run with the user's answer.

        The answer is sent as a continuation that restates the original task,
        and the durable pending-question record is cleared only once the new
        run has been queued.
        """
        try:
            from src.core.interaction import PendingQuestionStore
            if self.active_conversation and self.active_conversation.get("id") == conv_id:
                self.agent = self._conversation_agent(conv_id) or self.agent
            if not self.agent or (self.workers.get(conv_id) is not None
                                  and self.workers[conv_id].isRunning()):
                self.show_toast(
                    "Talven is not ready to continue yet — the question stays pending.")
                return
            record = PendingQuestionStore().pop(conv_id)
            if not original_request and isinstance(record, dict):
                original_request = str(record.get("original_request", "") or "")
            try:
                if getattr(self.agent, "session_state", None) is not None:
                    self.agent.session_state.set_pending_question(None)
            except Exception:
                pass
            prompt = f"Answer to your question \"{question}\": {answer}"
            if original_request:
                prompt += f"\n\nContinue the original task: {original_request}"
            self.input.setPlainText(prompt)
            QTimer.singleShot(100, self.send_message)
        except Exception as exc:
            self.log_activity(f"Could not resume paused run: {exc}")

    def _handle_ai_finished(self, result, conv_id=None, run_agent=None):
        self.send_button.setEnabled(True)

        active_id = (self.active_conversation or {}).get("id", "")
        if conv_id is None:
            conv_id = active_id
        is_active = (conv_id == active_id) and conv_id != ""
        if run_agent is None:
            run_agent = self.agent

        # Mirror a mode switch the model actually applied, and ask the user
        # before honouring an escalation (Build) that the agent only queued.
        if isinstance(result, dict):
            applied_mode = str(result.get("mode_switch") or "").strip()
            if applied_mode and hasattr(self, "work_mode_selector"):
                try:
                    self.work_mode_selector.setCurrentText(applied_mode)
                    if run_agent is not None:
                        run_agent.work_mode = applied_mode
                    self.log_activity(f"Work mode changed to {applied_mode}")
                except Exception:
                    pass
            queued_mode = str(result.get("pending_mode_switch") or "").strip()
            from src.core.interaction import requires_approval
            if queued_mode and not requires_approval(queued_mode):
                if is_active and hasattr(self, "work_mode_selector"):
                    self.work_mode_selector.setCurrentText(queued_mode)
                    if run_agent is not None:
                        run_agent.work_mode = queued_mode
            elif queued_mode and requires_approval(queued_mode):
                if is_active:
                    try:
                        from PyQt6.QtWidgets import QMessageBox

                        choice = QMessageBox.question(
                            self, f"Switch to {queued_mode} mode?",
                            f"The agent asked to switch to {queued_mode} mode, which can "
                            "write files and run commands. Allow this switch?",
                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                            QMessageBox.StandardButton.No,
                        )
                        if choice == QMessageBox.StandardButton.Yes:
                            self.work_mode_selector.setCurrentText(queued_mode)
                            if run_agent is not None:
                                run_agent.work_mode = queued_mode
                            self.settings["work_mode"] = queued_mode
                            write_json(SETTINGS_FILE, self.settings)
                            self.log_activity(f"Work mode changed to {queued_mode} (approved)")
                        else:
                            self.log_activity(f"{queued_mode} mode switch declined by user")
                    except Exception as exc:
                        self.log_activity(f"Mode-switch prompt failed: {exc}")
                else:
                    self.show_toast(
                        f"A background chat requested {queued_mode} mode — open it to approve.")
                if run_agent is not None:
                    run_agent._pending_mode_switch = ""

        # Find the conversation this run belongs to (it may not be visible).
        target = None
        for conversation in self.conversations:
            if conversation.get("id") == conv_id:
                target = conversation
                break
        if target is None:
            # The chat was deleted mid-run: don't dump its reply into
            # whatever the user happens to be viewing now.
            self.log_activity("Run finished for a deleted chat — reply discarded.")
            self.refresh_chat_list()
            return

        self.activity_now.setText("Idle")

        response = ""

        if isinstance(result, dict):
            if result.get("success"):
                response = str(
                    result.get(
                        "response",
                        ""
                    )
                )
            else:
                response = (
                    "Talven could not complete the request.\n\n"
                    + str(
                        result.get(
                            "error",
                            "Unknown error"
                        )
                    )
                )
                # Debug setting: surface the recorded traceback in Activity.
                try:
                    if self.settings.get("debug") and result.get("traceback"):
                        self.log_activity(
                            "Debug traceback:\n" + str(result["traceback"])[:1500])
                except Exception:
                    pass
        else:
            response = str(result)

        # Fix an important historical issue:
        # some provider implementations returned a generator.
        # Never store the generator itself in conversation history.
        if not isinstance(response, str):
            try:
                response = "".join(
                    str(x) for x in response
                )
            except Exception:
                response = str(response)

        # Finalize the stream before assigning the definitive response. Token
        # signals are queued from the worker thread; flushing a stale buffer
        # *after* this assignment used to append an old prefix onto the final
        # card, making a complete answer appear truncated or duplicated.
        if is_active:
            if hasattr(self, "_flush_timer"):
                try:
                    self._flush_timer.stop()
                except Exception:
                    pass
            self._stream_buffer = ""
            self._stream_conv = None

        # If streaming already populated the visible card, replace it with the
        # final response and synchronize its backing stream text. Background
        # chats have no visible card; their transcript updates below.
        result_outputs = []
        if isinstance(result, dict):
            result_outputs = [item for item in (result.get("outputs") or []) if isinstance(item, dict)]
        if is_active and self.current_assistant_card:
            try:
                self.current_assistant_card._stream_text = response
                self.current_assistant_card.set_text(response)
                self.current_assistant_card.conversation_id = str(conv_id or "")
                self.current_assistant_card.set_artifacts(result_outputs)
            except RuntimeError:
                self.current_assistant_card = None
        if is_active and self.current_run_card and isinstance(result, dict):
            try:
                self.current_run_card.finish(result)
            except RuntimeError:
                self.current_run_card = None

        if target is not None:
            assistant_message = {
                "role": "assistant",
                "content": response,
                "timestamp": time.time(),
            }
            if result_outputs:
                assistant_message["artifacts"] = result_outputs
            target["messages"].append(assistant_message)

            target["updated"] = time.time()

            write_json(
                CONVERSATIONS_FILE,
                self.conversations
            )

            try:
                self.conversation_updated.emit(target.get("id", ""))
            except Exception:
                pass

        if is_active:
            self._stream_buffer = ""
            self._build_stream_notice_shown = False
        if is_active:
            self.log_activity("Response complete")
        else:
            title = (target or {}).get("title", "")
            self.log_activity(f"Background reply ready in '{title[:60]}'")
            try:
                if self.settings.get("notify_background", True):
                    self.show_toast(f"Reply ready in '{title[:50]}'.", kind="success")
                    try:
                        import ctypes as _ctypes
                        _ctypes.windll.user32.MessageBeep(0x00000040)
                    except Exception:
                        pass
            except Exception:
                pass

        # Update elite banner based on the run's agent state
        if run_agent is not None and hasattr(run_agent, "developer_unlocked"):
            try:
                self.update_elite_banner(run_agent.developer_unlocked)
            except Exception:
                pass

        # Refresh task panel with latest tasks
        self.refresh_tasks_panel()

        # Auto-read replies aloud when enabled.
        try:
            if (is_active and isinstance(result, dict) and result.get("success")
                    and self.settings.get("auto_read", False) and response.strip()):
                speak_text(response)
        except Exception:
            pass

        # Per-turn performance readout from the agent's stream timings.
        try:
            perf = getattr(run_agent, "_last_perf", {}) or {}
            if perf.get("total_s"):
                self.perf_label.setText(
                    f"{perf.get('total_s', 0)}s • {perf.get('tokens', 0)} tok • "
                    f"{perf.get('tok_s', 0)} tok/s")
        except Exception:
            pass

        # Targeted updates only — refresh_all() would call
        # render_conversation() which deletes the streaming card
        # while queued token signals may still be pending.
        self.refresh_chat_list()
        self.update_counts()

    def regenerate_message(self, user_content: str):
        """Re-send a user message to get a different AI response."""
        if not self.active_conversation:
            return
        conv_id = self.active_conversation["id"]
        if self.workers.get(conv_id) is not None:
            self.show_toast("This chat is already generating.")
            return
        self.agent = self._conversation_agent(conv_id)
        if not self.agent:
            return
        messages = self.active_conversation.get("messages", [])
        if messages and messages[-1].get("role") == "assistant":
            self.active_conversation["messages"] = messages[:-1]
            if self.agent._history and self.agent._history[-1].get("role") == "assistant":
                self.agent._history.pop()
        self.current_assistant_card = MessageCard("assistant", "")
        self.chat_layout.insertWidget(
            self.chat_layout.count() - 1, self.current_assistant_card
        )
        self.stop_button.setEnabled(True)
        self._update_stop_visibility()
        self._stream_buffer = ""
        self._flush_timer = QTimer()
        self._flush_timer.setInterval(150)
        self._flush_timer.timeout.connect(self._flush_stream_buffer)
        self._flush_timer.start()
        worker = AIWorker(self.agent, user_content,
                          stream_enabled=bool(self.settings.get("stream", True)),
                          conv_id=conv_id)
        self.workers[conv_id] = worker
        self.current_worker = worker
        worker.token.connect(lambda tok, cid=conv_id: self.on_token(tok, cid))
        worker.activity.connect(lambda msg, cid=conv_id: self.on_activity(msg, cid))
        worker.finished.connect(lambda result, cid=conv_id: self.on_ai_finished(result, cid))
        self._run_started = time.time()
        self._activity_base = "Thinking"
        try:
            self._elapsed_timer.start()
        except Exception:
            pass
        worker.start()
        self.refresh_chat_list()

    def stop_generation(self):
        # Stop only the visible chat's run — other chats keep generating.
        conv_id = (self.active_conversation or {}).get("id", "")
        worker = self.workers.get(conv_id)
        if worker is not None:
            try:
                worker.request_stop()
            except Exception:
                pass
            self.log_activity("Stop requested for this chat.")

        try:
            self._elapsed_timer.stop()
            self._activity_base = "Idle"
        except Exception:
            pass
        try:
            stop_speaking()
        except Exception:
            pass
        self.send_button.setEnabled(True)
        self._update_stop_visibility()
        self.activity_now.setText("Idle")

    def _update_stop_visibility(self):
        """The stop button only appears while the visible chat runs."""
        try:
            conv_id = (self.active_conversation or {}).get("id", "")
            running = self.workers.get(conv_id) is not None
            self.stop_button.setVisible(running)
            self.stop_button.setEnabled(running)
        except Exception:
            pass

    def toggle_sidebar(self):
        if hasattr(self, "sidebar"):
            visible = self.sidebar.isVisible()
            self.sidebar.setVisible(not visible)
            tip = "Show sidebar" if visible else "Hide sidebar"
            self.sidebar_toggle.setToolTip(tip)

    def toggle_inspector(self):
        if hasattr(self, "inspector"):
            visible = self.inspector.isVisible()
            self.inspector.setVisible(not visible)
            tip = "Show inspector" if visible else "Hide inspector"
            self.inspector_toggle.setToolTip(tip)

    def export_conversation(self):
        """Export conversation as a Markdown file."""
        if not self.active_conversation:
            self.show_toast("No active conversation.")
            return
        messages = self.active_conversation.get("messages", [])
        if not messages:
            self.show_toast("Conversation is empty.")
            return
        import datetime as _dt
        title = self.active_conversation.get("title", "Conversation")
        date_str = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        lines = [f"# {title}", f"*Exported from Talven — {date_str}*", "", "---", ""]
        for msg in messages:
            role = msg.get("role", "assistant")
            content = msg.get("content", "")
            lines.append("## You" if role == "user" else "## Talven")
            lines.append("")
            lines.append(content)
            lines.append("")
            lines.append("---")
            lines.append("")
        save_path, _ = QFileDialog.getSaveFileName(
            self, "Export Conversation", f"{title}.md", "Markdown (*.md)"
        )
        if not save_path:
            return
        try:
            Path(save_path).write_text("\n".join(lines), encoding="utf-8")
            self.show_toast(f"Exported to {Path(save_path).name}")
        except Exception as e:
            self.show_toast(f"Export failed: {e}")

    def copy_chat(self):
        if not self.active_conversation:
            self.show_toast("No active conversation to copy.")
            return
        messages = self.active_conversation.get("messages", [])
        if not messages:
            self.show_toast("Conversation is empty.")
            return
        lines = []
        title = self.active_conversation.get("title", "Conversation")
        lines.append(f"=== {title} ===")
        lines.append("")
        for msg in messages:
            role = msg.get("role", "assistant")
            content = msg.get("content", "")
            sender = "You" if role == "user" else "Talven"
            lines.append(f"[{sender}]")
            lines.append(content)
            lines.append("")
        text = "\n".join(lines)
        QApplication.clipboard().setText(text)
        self.show_toast("Chat copied to clipboard.")

    def pop_out_chat(self):
        """Open the active conversation in a detached window."""
        if not self.active_conversation:
            self.show_toast("No active conversation.")
            return
        conv_id = self.active_conversation["id"]
        try:
            popouts = getattr(self, "_popouts", None)
            if popouts is None:
                popouts = self._popouts = {}
            existing = popouts.get(conv_id)
            if existing is not None:
                try:
                    existing.refresh()
                    existing.show()
                    existing.raise_()
                    existing.activateWindow()
                    return
                except Exception:
                    pass
            window = ChatPopout(self, conv_id)
            popouts[conv_id] = window
            window.show()
            window.raise_()
        except Exception as exc:
            self.show_toast(f"Could not pop out chat: {exc}", kind="error")

    def toggle_mode(self):
        chatbot = self.mode_button.isChecked()
        self.settings["chatbot_mode"] = chatbot
        label = "Chat" if chatbot else "Dev"
        self.mode_button.setText(label)
        write_json(SETTINGS_FILE, self.settings)
        if self.agent and hasattr(self.agent, "set_mode"):
            self.agent.set_mode("chatbot" if chatbot else "developer")
        mode_name = "Chatbot" if chatbot else "Developer"
        self.log_activity(f"Mode: {mode_name}")
        self.show_toast(f"Switched to {mode_name} mode")

    def fork_from_message(self, message_index: int):
        """Create a new conversation branched at message_index."""
        if not self.active_conversation:
            return
        msgs = self.active_conversation.get("messages", [])[:message_index + 1]
        orig_title = self.active_conversation.get("title", "Conversation")
        branch = {
            "id": str(int(time.time() * 1000)),
            "title": f"Branch of {orig_title}"[:50],
            "created": time.time(),
            "updated": time.time(),
            "messages": list(msgs),
        }
        self.conversations.insert(0, branch)
        self.active_conversation = branch
        write_json(CONVERSATIONS_FILE, self.conversations)
        if self.agent:
            if hasattr(self.agent, "set_conversation"):
                self.agent.set_conversation(branch["id"], msgs)
            else:
                self.agent.load_history(msgs, conversation_id=branch["id"])
                self.agent._active_conversation_id = branch["id"]
        self.render_conversation()
        self.refresh_all()
        self.navigate(1)
        self.show_toast(f"Branched conversation created.")

    def rename_chat(self):
        if not self.active_conversation:
            return

        value, ok = QInputDialog.getText(
            self,
            "Rename conversation",
            "Name:",
            text=self.active_conversation.get(
                "title",
                "Conversation"
            )
        )

        if ok and value.strip():
            self.active_conversation["title"] = value.strip()
            self.active_conversation["updated"] = time.time()

            write_json(
                CONVERSATIONS_FILE,
                self.conversations
            )

            self.render_conversation()
            self.refresh_all()

    def delete_chat(self):
        if not self.active_conversation:
            return

        cid = self.active_conversation["id"]

        try:
            worker = self.workers.pop(cid, None)
            if worker is not None:
                try:
                    worker.request_stop()
                except Exception:
                    pass
            self._agents.pop(cid, None)
            popout = (self._popouts or {}).pop(cid, None)
            if popout is not None:
                try:
                    popout.close()
                except Exception:
                    pass
        except Exception:
            pass

        self.conversations = [
            c for c in self.conversations
            if c["id"] != cid
        ]
        self._purge_deleted_conversation_data([cid])

        # Fall back to the newest remaining chat instead of a void.
        self.active_conversation = self.conversations[0] if self.conversations else None
        if self.active_conversation is not None:
            try:
                self.agent = self._conversation_agent(self.active_conversation["id"])
            except Exception:
                pass
        self.current_worker = None
        self.current_assistant_card = None
        self.current_run_card = None

        write_json(
            CONVERSATIONS_FILE,
            self.conversations
        )

        self.render_conversation()
        self.refresh_all()

    def delete_all_chats(self):
        """Bulk cleanup for cluttered histories (53 stale chats, etc.)."""
        if not self.conversations:
            self.show_toast("No conversations to delete.")
            return
        if self.settings.get("confirm_bulk_delete", True):
            confirm = QMessageBox.question(
                self, "Delete all conversations?",
                f"Permanently delete all {len(self.conversations)} conversations? "
                "This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        try:
            for worker in list(self.workers.values()):
                try:
                    worker.request_stop()
                except Exception:
                    pass
            self.workers = {}
            self._agents = {}
        except Exception:
            pass
        deleted_ids = [str(item.get("id", "")) for item in self.conversations]
        self.conversations = []
        self._purge_deleted_conversation_data(deleted_ids)
        self.active_conversation = None
        self.current_worker = None
        self.current_assistant_card = None
        self.current_run_card = None
        write_json(CONVERSATIONS_FILE, self.conversations)
        try:
            if self.agent and hasattr(self.agent, "load_history"):
                self.agent.load_history([], conversation_id="")
        except Exception:
            pass
        self.render_conversation()
        self.refresh_all()
        self.log_activity("All conversations deleted by user.")
        self.show_toast("All conversations deleted.", kind="success")

    def _purge_deleted_conversation_data(self, conversation_ids):
        """Remove tasks/recovery state owned by chats that were deleted.

        Standalone mission-board tasks have no conversation ID and are never
        touched. This prevents an old chat's task chain from being injected
        into unrelated future conversations.
        """
        ids = [str(cid) for cid in conversation_ids if str(cid)]
        if not ids:
            return
        try:
            from src.core.task_manager import TaskManager
            summary = TaskManager().purge_conversation_data(ids)
            from src.core.task_checkpoint import TaskCheckpointStore
            checkpoints = TaskCheckpointStore().purge_conversations(ids)
            try:
                from src.core.session_state import SessionState
                state = SessionState.load()
                if state.conversation_id in ids:
                    state.clear()
            except Exception:
                pass
            self.log_activity(
                f"Deleted chat cleanup: {summary.get('tasks', 0)} task(s), "
                f"{summary.get('goals', 0)} goal(s), {checkpoints} checkpoint(s).")
        except Exception as exc:
            self.log_activity(f"Deleted chat cleanup warning: {exc}")

    # --------------------------------------------------------
    # Memory
    # --------------------------------------------------------

    def save_rating(self, conv_id: str, msg_index: int, rating: int):
        """Save a thumbs up (+1) or down (-1) rating."""
        import datetime as _dt
        ratings_file = DATA / "ratings.json"
        try:
            existing = read_json(ratings_file, [])
            if isinstance(existing, list):
                existing.append({
                    "conversation_id": conv_id,
                    "message_index": msg_index,
                    "rating": rating,
                    "timestamp": _dt.datetime.now().isoformat(),
                })
                write_json(ratings_file, existing)
        except Exception:
            pass

    def add_memory(self):
        value, ok = QInputDialog.getMultiLineText(
            self,
            "Add memory",
            "Memory:"
        )

        if ok and value.strip():
            self.memory.insert(
                0,
                {
                    "text": value.strip(),
                    "created": time.time(),
                }
            )

            write_json(
                MEMORY_FILE,
                self.memory
            )

            self.refresh_memory()
            self.refresh_all()

    # --------------------------------------------------------
    # Projects
    # --------------------------------------------------------

    def new_from_template(self):
        """Create a new project from a template."""
        templates = list(PROJECT_TEMPLATES.keys())
        template_name, ok = QInputDialog.getItem(
            self, "New Project from Template", "Choose template:", templates, 0, False
        )
        if not ok:
            return
        project_dir = QFileDialog.getExistingDirectory(
            self, "Choose parent directory for new project", str(ROOT)
        )
        if not project_dir:
            return
        proj_name, ok2 = QInputDialog.getText(
            self, "Project Name", "Name:", text="my-project"
        )
        if not ok2 or not proj_name.strip():
            return
        from pathlib import Path as _Path
        proj_path = _Path(project_dir) / proj_name.strip()
        try:
            proj_path.mkdir(parents=True, exist_ok=False)
            template = PROJECT_TEMPLATES[template_name]
            for d in template.get("dirs", []):
                (proj_path / d).mkdir(parents=True, exist_ok=True)
            for fname, content in template.get("files", {}).items():
                fpath = proj_path / fname
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_text(content, encoding="utf-8")
            self.project_path = proj_path
            self.settings["project_path"] = str(proj_path)
            write_json(SETTINGS_FILE, self.settings)
            if hasattr(self, "header_project"):
                self.header_project.setText(self.project_path.name)
            self.refresh_project_tree()
            self.log_activity(f"Created {template_name} project: {proj_path.name}")
            self.show_toast(f"Project created from {template_name} template.")
        except FileExistsError:
            self.show_toast(f"Directory already exists.")
        except Exception as e:
            self.show_toast(f"Failed: {e}")

    def choose_project(self):
        path = QFileDialog.getExistingDirectory(
            self,
            "Choose Talven project",
            str(self.project_path)
        )

        if not path:
            return

        self.project_path = Path(path)

        self.settings["project_path"] = str(
            self.project_path
        )

        write_json(
            SETTINGS_FILE,
            self.settings
        )

        self.header_project.setText(
            self.project_path.name
        )

        self.inspector_project.setText(
            self.project_path.name
        )

        self.inspector_path.setText(
            str(self.project_path)
        )

        self.project_label.setText(
            str(self.project_path)
        )

        self.home_project_card.value_label.setText(
            self.project_path.name
        )

        self.refresh_project_tree()

        # Project switch: stop live runs (they target the old tree) and drop
        # per-chat agents — they rebuild lazily against the new project.
        try:
            for worker in list(self.workers.values()):
                try:
                    worker.request_stop()
                except Exception:
                    pass
            self.workers = {}
            self._agents = {}
            self.agent = None
            self.current_worker = None
            self.current_assistant_card = None
            self.current_run_card = None
        except Exception:
            pass

        self.log_activity(
            "Project changed to " +
            str(self.project_path)
        )

        self._register_project(self.project_path)
        try:
            self.refresh_projects()
        except Exception:
            pass

    def refresh_project_tree(self):
        if not hasattr(self, "project_tree"):
            return

        self.project_tree.clear()

        root_item = QTreeWidgetItem([
            self.project_path.name
        ])

        root_item.setData(
            0,
            Qt.ItemDataRole.UserRole,
            str(self.project_path)
        )

        self.project_tree.addTopLevelItem(root_item)

        self.populate_tree(
            root_item,
            self.project_path,
            0
        )

        root_item.setExpanded(True)

    def populate_tree(self, parent_item, path, depth):
        try:
            max_depth = int(self.settings.get("max_tree_depth", 4))
        except Exception:
            max_depth = 4
        if depth >= max(1, max_depth):
            return

        try:
            entries = sorted(
                path.iterdir(),
                key=lambda x: (
                    not x.is_dir(),
                    x.name.lower()
                )
            )
        except Exception:
            return

        for entry in entries:
            # "Hide technical folders" is a live setting: when on, tooling
            # and cache folders stay out of the tree; when off, everything
            # but version-control internals is shown.
            try:
                hide_tech = bool(self.settings.get("hide_technical", True))
            except Exception:
                hide_tech = True
            if hide_tech:
                if entry.name in EXCLUDED:
                    continue
                if entry.name.startswith(".") and entry.name != ".env":
                    continue
            else:
                if entry.name in {".git", ".hg", ".svn"}:
                    continue

            item = QTreeWidgetItem([
                ("â–¾ " if entry.is_dir() else "â€¢ ") +
                entry.name
            ])

            item.setData(
                0,
                Qt.ItemDataRole.UserRole,
                str(entry)
            )

            parent_item.addChild(item)

            if entry.is_dir():
                self.populate_tree(
                    item,
                    entry,
                    depth + 1
                )

    def preview_project_file(self, item):
        value = item.data(
            0,
            Qt.ItemDataRole.UserRole
        )

        if not value:
            return

        path = Path(value)

        if not path.is_file():
            return

        try:
            if path.stat().st_size > 1_000_000:
                self.preview.setPlainText(
                    "File is too large for preview."
                )
                return

            text = path.read_text(
                encoding="utf-8",
                errors="replace"
            )

            self.preview_title.setText(
                path.name
            )

            self.preview.setPlainText(text)

        except Exception as exc:
            self.preview.setPlainText(
                "Unable to preview file:\n\n" +
                str(exc)
            )

    # --------------------------------------------------------
    # Settings
    # --------------------------------------------------------

    def open_settings(self):
        dialog = SettingsDialog(
            self.settings,
            self
        )

        dialog.changed.connect(
            self.on_settings_changed
        )

        dialog.exec()

    def on_settings_changed(self, settings):
        self.settings = settings
        self.apply_theme()
        try:
            if hasattr(self, "auto_read_button"):
                self.auto_read_button.setChecked(bool(settings.get("auto_read", False)))
        except Exception:
            pass
        # Autonomy tunables apply immediately — no restart needed.
        try:
            from src.core.agent import apply_settings_overrides
            apply_settings_overrides(settings)
        except Exception:
            pass
        # Keep the always-visible controls coherent with saved defaults.
        try:
            if hasattr(self, "model_profile_selector"):
                index = self.model_profile_selector.findData(settings.get("model_profile", "balanced"))
                if index >= 0:
                    self.model_profile_selector.setCurrentIndex(index)
            if hasattr(self, "coding_workflow_selector"):
                self.coding_workflow_selector.setCurrentText(settings.get("coding_workflow", "Auto"))
            agents = [self.agent] if self.agent is not None else []
            agents.extend(getattr(self, "_agents", {}).values())
            for agent in {id(item): item for item in agents if item is not None}.values():
                agent.coding_workflow = settings.get("coding_workflow", "Auto")
                agent.model_profile = settings.get("model_profile", "balanced")
                agent.max_tokens = int(settings.get("response_max_tokens", 768))
                agent.vision_provider = settings.get("vision_provider", "None")
                agent.vision_endpoint = settings.get("vision_endpoint", "")
        except Exception:
            pass
        try:
            self.refresh_models()
            self._refresh_agent_control_center()
        except Exception:
            pass
        try:
            self._setup_global_hotkey()
        except Exception:
            pass
        try:
            tray_wanted = bool(settings.get("close_to_tray", False)
                               or settings.get("tray_enabled", False))
            if tray_wanted and self.tray is None:
                from src.gui.tray import TrayController

                self.tray = TrayController(self)
                if not self.tray.setup(self.windowIcon()):
                    self.tray = None
            elif not tray_wanted and self.tray is not None:
                if self.tray.icon is not None:
                    self.tray.icon.hide()
                self.tray = None
        except Exception:
            pass

    def apply_theme(self):
        fs   = int(self.settings.get("font_size", 14))
        theme = self.settings.get("theme", "Obsidian")
        accent_name = self.settings.get("accent", "Electric Blue")

        # ── Palette ───────────────────────────────────────────────────
        if theme == "Light":
            bg      = "#f0f2f5"
            surface = "#ffffff"
            raised  = "#e8eaed"
            border  = "#d0d4da"
            text    = "#111520"
            sub     = "#515c6b"
            muted   = "#8a95a3"
        elif theme == "Midnight":
            bg      = "#07090f"
            surface = "#0e1118"
            raised  = "#141820"
            border  = "#1e2430"
            text    = "#e8edf5"
            sub     = "#7a8799"
            muted   = "#4a5568"
        elif theme == "Graphite":
            bg      = "#111316"
            surface = "#18191d"
            raised  = "#1f2023"
            border  = "#2a2b30"
            text    = "#e4e7ec"
            sub     = "#7e8795"
            muted   = "#4a4f5a"
        else:   # Obsidian — default
            bg      = "#0c0e13"
            surface = "#12151c"
            raised  = "#181c25"
            border  = "#222736"
            text    = "#e9edf5"
            sub     = "#7b8698"
            muted   = "#414d5e"

        accent_map = {
            "Electric Blue": "#4d8fff",
            "Violet":        "#8b6fff",
            "Cyan":          "#2ec8d8",
            "Emerald":       "#2ecc8a",
            "Amber":         "#e8a84e",
        }
        accent      = accent_map.get(accent_name, "#4d8fff")
        accent_dim  = accent + "22"   # 13% alpha overlay
        accent_soft = accent + "18"   # hover glow

        # ── Density ─────────────────────────────────────────────
        # Compact / Comfortable / Spacious changes chrome sizing, not fonts.
        density = self.settings.get("density", "Comfortable")
        if density == "Compact":
            side_width, side_spacing = 180, 2
        elif density == "Spacious":
            side_width, side_spacing = 244, 8
        else:
            side_width, side_spacing = 212, 4
        if hasattr(self, "sidebar"):
            self.sidebar.setFixedWidth(side_width)
            try:
                self.sidebar.layout().setSpacing(side_spacing)
            except Exception:
                pass

        # ── Master stylesheet ─────────────────────────────────────────
        ss = f"""
/* ── Reset ──────────────────────────────────────────────────── */
* {{
    font-family: "Segoe UI", "Segoe UI Emoji", "Apple Color Emoji", system-ui, sans-serif;
    font-size: {fs}px;
    outline: none;
}}

QMainWindow, QWidget#Root {{
    background: {bg};
    color: {text};
}}

QStatusBar {{
    background: {surface};
    color: {muted};
    border-top: 1px solid {border};
    font-size: {fs - 1}px;
    padding: 2px 8px;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {border};
    border-radius: 3px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{
    background: {muted};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}

QScrollBar:horizontal {{
    background: transparent;
    height: 6px;
    margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {border};
    border-radius: 3px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {muted};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

/* ── Header ──────────────────────────────────────────────────── */
QFrame#Header {{
    background: {surface};
    border-bottom: 1px solid {border};
    min-height: 52px;
    max-height: 52px;
}}

QLabel#Brand {{
    font-size: {fs + 6}px;
    font-weight: 700;
    letter-spacing: -0.5px;
    color: {text};
}}

QLabel#BrandSub {{
    font-size: 8px;
    font-weight: 600;
    letter-spacing: 1.8px;
    color: {muted};
    padding-left: 4px;
    padding-top: 3px;
}}

QLabel#BrandMark {{ background: transparent; }}

QLabel#AIStatus {{
    color: {muted};
    font-size: {fs - 1}px;
    font-weight: 600;
    padding: 5px 10px;
    border-radius: 6px;
}}

QLabel#AIStatus[ready="true"] {{
    color: {accent};
    background: {accent_dim};
}}

QToolButton#HeaderProject {{
    color: {sub};
    font-size: {fs - 1}px;
    padding: 5px 12px;
    background: {raised};
    border: 1px solid {border};
    border-radius: 6px;
}}
QToolButton#HeaderProject:hover {{ border-color: {accent}; color: {text}; }}

QToolButton#HeaderButton {{
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 6px 9px;
    color: {sub};
    font-size: {fs + 2}px;
}}
QToolButton#HeaderButton:hover {{
    background: {raised};
    color: {text};
}}

/* ── Sidebar ─────────────────────────────────────────────────── */
QFrame#Sidebar {{
    background: {surface};
    border-right: 1px solid {border};
}}

QPushButton#NewChatButton {{
    background: {accent};
    color: #ffffff;
    border: none;
    border-radius: 8px;
    padding: 10px 0;
    font-weight: 700;
    font-size: {fs}px;
    margin-bottom: 8px;
}}
QPushButton#NewChatButton:hover {{
    background: {accent};
    opacity: 0.9;
}}
QPushButton#NewChatButton:pressed {{
    background: {accent};
}}

QPushButton#NavButton {{
    background: transparent;
    border: none;
    border-radius: 7px;
    padding: 9px 12px;
    text-align: left;
    color: {sub};
    font-weight: 500;
    font-size: {fs}px;
}}
QPushButton#NavButton:hover {{
    background: {raised};
    color: {text};
}}
QPushButton#NavButton[active="true"] {{
    background: {accent_dim};
    color: {accent};
    font-weight: 600;
}}

QLabel#NavSection {{
    color: {muted};
    font-size: {fs - 4}px;
    font-weight: 700;
    letter-spacing: 1.6px;
    padding: 13px 10px 3px 10px;
}}

QFrame#SidebarCard {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 10px;
}}

QLabel#SidebarCardLabel {{
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 2px;
    color: {muted};
    text-transform: uppercase;
}}

QToolButton#ChatAction, QToolButton#DangerAction {{
    background: transparent;
    color: {sub};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 8px;
    font-size: {fs - 2}px;
}}
QToolButton#ChatAction:hover {{
    background: {raised};
    color: {text};
    border-color: {border};
}}
QToolButton#DangerAction:hover {{
    background: #d14b4b22;
    color: #ff8d8d;
    border-color: #d14b4b66;
}}

/* Compact icon-only composer buttons */
QToolButton#PrimaryButton {{
    background: {accent};
    color: #ffffff;
    border: none;
    border-radius: 8px;
    font-size: 15px;
}}
QToolButton#PrimaryButton:hover {{ background: {accent}; }}
QToolButton#PrimaryButton:pressed {{ background: {accent}; }}
QToolButton#PrimaryButton:disabled {{ background: {muted}; color: {surface}; }}
QToolButton#ComposerAction {{
    background: transparent;
    color: {sub};
    border: 1px solid transparent;
    border-radius: 7px;
    font-size: 15px;
}}
QToolButton#ComposerAction:hover {{
    background: {raised};
    color: {text};
    border-color: {border};
}}
QToolButton#ModeButton {{
    background: transparent;
    color: {sub};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QToolButton#ModeButton:checked {{
    background: #e8a84e22;
    border-color: #e8a84e;
    color: #e8a84e;
}}
QToolButton#ModeButton:hover {{
    border-color: {accent};
    color: {text};
}}

/* Attachment chips live inside the composer, each with its own ✕ */
QFrame#AttachChip {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 8px;
}}
QToolButton#ChipX {{
    background: transparent;
    color: {muted};
    border: none;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 700;
}}
QToolButton#ChipX:hover {{
    background: #e84e4e33;
    color: #e84e4e;
}}

/* ── Inspector (right panel) ─────────────────────────────────── */
QFrame#Inspector {{
    background: {surface};
    border-left: 1px solid {border};
}}

QFrame#InfoCard {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 10px;
}}

/* ── Generic widgets ─────────────────────────────────────────── */
QPushButton {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 8px 14px;
    font-weight: 500;
}}
QPushButton:hover {{
    background: {raised};
    border-color: {accent};
    color: {text};
}}
QPushButton:pressed {{
    background: {accent_dim};
    border-color: {accent};
}}
QPushButton:disabled {{
    color: {muted};
    border-color: {border};
    background: {raised};
}}

QPushButton#PrimaryButton {{
    background: {accent};
    color: #ffffff;
    border: none;
    font-weight: 700;
    padding: 10px 18px;
    border-radius: 8px;
}}
QPushButton#PrimaryButton:hover {{
    background: {accent};
}}
QPushButton#DangerButton {{
    background: #9f3636;
    color: #ffffff;
    border: 1px solid #d45b5b;
    font-weight: 700;
}}
QPushButton#DangerButton:hover {{ background: #bd4242; border-color: #f08080; }}
QPushButton#PrimaryButton:pressed {{
    background: {accent};
}}
QPushButton#PrimaryButton:disabled {{
    background: {muted};
    color: {surface};
}}

QLineEdit {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 8px 10px;
    selection-background-color: {accent};
}}
QLineEdit:focus {{
    border-color: {accent};
    background: {raised};
}}
QLineEdit::placeholder {{
    color: {muted};
}}

QTextEdit {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 8px 10px;
    selection-background-color: {accent};
}}
QTextEdit:focus {{
    border-color: {accent};
}}
QTextEdit#TerminalOutput {{
    background: #090d14;
    color: #d9e7f5;
    border: 1px solid {border};
    border-radius: 8px;
    padding: 12px;
    font-family: "Cascadia Code", "Consolas", monospace;
    font-size: {max(10, fs - 1)}pt;
    selection-background-color: {accent};
}}
QFrame#TaskRunCard {{
    background: {raised};
    border: 1px solid {border};
    border-left: 3px solid {accent};
    border-radius: 9px;
}}
QLabel#RunTitle {{ color: {text}; font-size: {fs + 1}pt; font-weight: 600; }}
QLabel#RunStatus {{ color: {accent}; font-weight: 600; padding: 3px 7px; }}

QTextBrowser {{
    background: transparent;
    color: {text};
    border: none;
    selection-background-color: {accent};
}}

QComboBox {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 7px 10px;
    min-width: 120px;
}}
QComboBox:hover {{ border-color: {accent}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{
    background: {surface};
    color: {text};
    border: 1px solid {border};
    selection-background-color: {accent_dim};
    selection-color: {text};
    padding: 4px;
}}

QSpinBox {{
    background: {raised};
    color: {text};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 7px 10px;
}}
QSpinBox:focus {{ border-color: {accent}; }}

QCheckBox {{
    color: {text};
    spacing: 8px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border: 1px solid {border};
    border-radius: 4px;
    background: {raised};
}}
QCheckBox::indicator:checked {{
    background: {accent};
    border-color: {accent};
}}

QTabWidget::pane {{
    border: 1px solid {border};
    border-radius: 8px;
    background: {surface};
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {sub};
    border: none;
    padding: 9px 18px;
    font-weight: 500;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{
    color: {text};
    border-bottom: 2px solid {accent};
    font-weight: 600;
}}
QTabBar::tab:hover {{
    color: {text};
}}

QListWidget {{
    background: transparent;
    border: none;
    color: {text};
    outline: none;
}}
QListWidget::item {{
    padding: 9px 12px;
    border-radius: 7px;
    color: {sub};
}}
QListWidget::item:hover {{
    background: {raised};
    color: {text};
}}
QListWidget::item:selected {{
    background: {accent_dim};
    color: {accent};
    font-weight: 600;
}}

QTreeWidget {{
    background: transparent;
    border: none;
    color: {text};
    outline: none;
}}
QTreeWidget::item {{
    padding: 5px 4px;
    border-radius: 5px;
    color: {sub};
}}
QTreeWidget::item:hover {{
    background: {raised};
    color: {text};
}}
QTreeWidget::item:selected {{
    background: {accent_dim};
    color: {accent};
}}
QTreeWidget::branch {{ background: transparent; }}

QScrollArea {{
    background: transparent;
    border: none;
}}

QGroupBox {{
    color: {sub};
    border: 1px solid {border};
    border-radius: 8px;
    margin-top: 14px;
    padding-top: 8px;
    font-weight: 600;
    font-size: {fs - 1}px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {muted};
}}

QDialog {{
    background: {bg};
}}

/* ── Labels ──────────────────────────────────────────────────── */
QLabel {{
    color: {text};
    background: transparent;
}}
QLabel#Muted     {{ color: {muted}; }}
QLabel#Sub       {{ color: {sub};   }}
QLabel#SmallLabel {{
    color: {muted};
    font-size: {fs - 3}px;
    font-weight: 700;
    letter-spacing: 1.8px;
    text-transform: uppercase;
}}
QLabel#PanelTitle, QLabel#SectionTitle {{
    font-size: {fs + 2}px;
    font-weight: 700;
    color: {text};
}}
QLabel#PageTitle {{
    font-size: {fs + 12}px;
    font-weight: 700;
    color: {text};
    letter-spacing: -0.5px;
}}
QLabel#ModelName {{
    font-size: {fs + 1}px;
    font-weight: 600;
    color: {text};
}}
QLabel#CardTitle {{
    font-size: {fs + 1}px;
    font-weight: 600;
    color: {text};
}}
QLabel#StatValue {{
    font-size: {fs + 14}px;
    font-weight: 700;
    color: {text};
    letter-spacing: -1px;
}}
QLabel#HeroTitle {{
    font-size: {fs + 16}px;
    font-weight: 800;
    color: {text};
    letter-spacing: -1px;
}}
QLabel#HeroSubtitle {{
    font-size: {fs + 1}px;
    color: {sub};
    line-height: 1.6;
}}
QLabel#ConversationTitle {{
    font-size: {fs + 5}px;
    font-weight: 700;
    color: {text};
    letter-spacing: -0.3px;
}}
QLabel#MessageName {{
    font-size: {fs - 1}px;
    font-weight: 700;
    color: {accent};
    letter-spacing: 0.5px;
    text-transform: uppercase;
    padding-bottom: 2px;
}}
QLabel#ToolName {{
    font-weight: 600;
    color: {text};
    font-size: {fs}px;
}}
QLabel#ToolStatus {{
    font-size: {fs - 2}px;
    font-weight: 600;
    color: {accent};
    letter-spacing: 0.5px;
}}
QLabel#AIStatusLabel {{
    color: {muted};
    font-size: {fs - 1}px;
}}

/* ── Home page ───────────────────────────────────────────────── */
QFrame#Hero {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 14px;
}}

QFrame#StatCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#StatCard:hover {{
    border-color: {accent};
}}

/* ── Chat ────────────────────────────────────────────────────── */
QFrame#ChatListPanel {{
    background: {surface};
    border: none;
    border-right: 1px solid {border};
}}

QFrame#ConversationPanel {{
    background: transparent;
}}

QScrollArea#ChatScroll {{
    background: transparent;
    border: none;
}}

QFrame#Composer {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
}}
QFrame#Composer:focus-within {{
    border-color: {accent};
}}

/* Message cards */
QFrame#UserMessage {{
    background: {raised};
    border: 1px solid {border};
    border-radius: 12px;
    margin-left: 48px;
}}
QFrame#AssistantMessage {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    margin-right: 48px;
}}

QTextBrowser#MessageText {{
    background: transparent;
    border: none;
    color: {text};
    padding: 0;
    font-size: {fs}px;
    line-height: 1.7;
}}

/* ── Projects ────────────────────────────────────────────────── */
QFrame#ExplorerPanel {{
    background: {surface};
    border: none;
    border-right: 1px solid {border};
}}
QFrame#PreviewPanel {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 10px;
}}
QTextBrowser#CodePreview {{
    font-family: "Cascadia Code", "Fira Code", "Consolas", monospace;
    font-size: {fs - 1}px;
    background: {raised};
    border: none;
    border-radius: 8px;
    padding: 14px;
    color: {text};
    line-height: 1.6;
}}

/* ── Tool cards ──────────────────────────────────────────────── */
QFrame#ToolCard {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 4px;
}}
QFrame#ToolCard:hover {{
    border-color: {accent};
    background: {raised};
}}

/* ── Toast ───────────────────────────────────────────────────── */
QPushButton#CardAction {{
    background: transparent;
    border: none;
    color: {muted};
    font-size: {fs - 3}px;
    padding: 2px 5px;
    border-radius: 4px;
}}
QPushButton#CardAction:hover {{
    background: {raised};
    color: {text};
}}
QPushButton#JumpButton {{
    background: {surface};
    border: 1px solid {border};
    border-radius: 12px;
    color: {sub};
    font-size: {fs - 2}px;
    font-weight: 600;
}}
QPushButton#JumpButton:hover {{
    border-color: {accent};
    color: {accent};
}}
QPushButton#ModeButton {{
    background: transparent;
    color: {sub};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 11px;
    font-weight: 600;
}}
QPushButton#ModeButton:checked {{
    background: #e8a84e22;
    border-color: #e8a84e;
    color: #e8a84e;
}}
QPushButton#ModeButton:hover {{
    border-color: {accent};
    color: {text};
}}

QLabel#EliteBanner {{
    color: #e8a84e;
    background: #e8a84e14;
    border: 1px solid #e8a84e44;
    border-radius: 6px;
    padding: 4px 12px;
    font-weight: 700;
    font-size: {fs - 1}px;
    letter-spacing: 2px;
}}

QFrame#Toast {{
    background: {surface};
    border: 1px solid {accent};
    border-radius: 10px;
}}

/* ── Progress ────────────────────────────────────────────────── */
QProgressBar {{
    border: none;
    background: {raised};
    border-radius: 3px;
    max-height: 4px;
}}
QProgressBar::chunk {{
    background: {accent};
    border-radius: 3px;
}}

/* ── Form rows ───────────────────────────────────────────────── */
QFormLayout QLabel {{
    color: {sub};
    font-size: {fs}px;
    padding-right: 8px;
}}
"""

        self.setStyleSheet(ss)

    def refresh_style(self, widget):
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    # --------------------------------------------------------
    # Refresh
    # --------------------------------------------------------

    def refresh_all(self):
        self.refresh_chat_list()
        self.refresh_memory()
        self.refresh_project_tree()
        self.update_counts()
        if hasattr(self, "workspace_profile"):
            self.refresh_workspace()
        # Command-center pages refresh lazily on navigate(); refresh the
        # visible one here so startup data is never stale.
        try:
            if hasattr(self, "stack"):
                self.navigate(self.stack.currentIndex())
        except Exception:
            pass

    def update_counts(self):
        if hasattr(self, "home_chats_card"):
            self.home_chats_card.value_label.setText(
                str(len(self.conversations))
            )

        if hasattr(self, "home_memory_card"):
            self.home_memory_card.value_label.setText(
                str(len(self.memory))
            )

    def refresh_chat_list(self):
        if not hasattr(self, "chat_list"):
            return

        query = ""
        if hasattr(self, "chat_search"):
            query = self.chat_search.text().lower().strip()

        self.chat_list.clear()

        shown = 0
        running = set(getattr(self, "workers", {}) or {})
        for conversation in self.conversations:
            title = conversation.get(
                "title",
                "Conversation"
            )
            # Loading indicator: a ● at the end of any generating chat.
            if conversation.get("id") in running:
                title = f"{title} ●"

            if query and query not in title.lower():
                continue

            item = QListWidgetItem(title)

            item.setData(
                Qt.ItemDataRole.UserRole,
                conversation["id"]
            )

            self.chat_list.addItem(item)
            shown += 1

        try:
            if hasattr(self, "chat_count"):
                total = len(self.conversations)
                self.chat_count.setText(
                    f"{shown}/{total}" if query else str(total))
        except Exception:
            pass

    def log_activity(self, text):
        timestamp = time.strftime("%H:%M:%S")
        try:
            self._activity_log.insert(0, {
                "ts": timestamp,
                "category": self._categorize_activity(text),
                "text": str(text),
            })
            while len(self._activity_log) > 300:
                self._activity_log.pop()
        except Exception:
            pass

        if not hasattr(self, "activity_list"):
            return

        self.activity_list.insertItem(
            0,
            f"{timestamp}   {text}"
        )

        while self.activity_list.count() > 100:
            self.activity_list.takeItem(
                self.activity_list.count() - 1
            )

        # Keep the Activity page live if it is open.
        try:
            if (hasattr(self, "stack") and hasattr(self, "activity_page")
                    and self.stack.currentWidget() is self.activity_page):
                self.refresh_activity()
        except Exception:
            pass

    # --------------------------------------------------------
    # Command palette
    # --------------------------------------------------------

    def command_palette(self):
        commands = [
            "New chat",
            "Home",
            "Chat",
            "Tasks",
            "Projects",
            "Memory",
            "Tools",
            "Artifacts",
            "Agents",
            "Models",
            "Health",
            "Activity",
            "Settings",
            "Open project",
            "Ask Talven to…",
            "Run system audit",
            "Capture window…",
            "Learn a web page…",
            "Reflect now",
        ]

        dlg = QDialog(self)
        dlg.setWindowTitle("Talven Command Palette")
        dlg.resize(440, 380)
        layout = QVBoxLayout(dlg)
        filter_box = QLineEdit()
        filter_box.setPlaceholderText("Type to filter, Enter to run…")
        layout.addWidget(filter_box)
        choices = QListWidget()
        choices.setObjectName("RecentList")
        layout.addWidget(choices, 1)

        def refill():
            query = filter_box.text().lower().strip()
            choices.clear()
            for command in commands:
                if not query or query in command.lower():
                    choices.addItem(command)
            if choices.count():
                choices.setCurrentRow(0)

        refill()
        filter_box.textChanged.connect(lambda _text: refill())
        picked = {"value": None}

        def accept_current():
            item = choices.currentItem()
            if item is not None:
                picked["value"] = item.text()
                dlg.accept()

        choices.itemDoubleClicked.connect(lambda _item: accept_current())
        filter_box.returnPressed.connect(accept_current)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok |
            QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(accept_current)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted or not picked["value"]:
            return
        value = picked["value"]

        if value == "Ask Talven to…":
            prompt, ok = QInputDialog.getText(
                self, "Ask Talven", "What should Talven do?")
            if ok and prompt.strip():
                self.new_chat()
                self.input.setPlainText(prompt.strip())
                self.send_message()
            return
        if value == "Run system audit":
            self._palette_audit()
            return
        if value == "Capture window…":
            self.capture_window_to_chat()
            return
        if value == "Learn a web page…":
            self.navigate(4)
            self.learn_url_dialog()
            return
        if value == "Reflect now":
            self.run_reflection(manual=True)
            return

        actions = {
            "New chat": self.new_chat,
            "Home": lambda: self.navigate(0),
            "Chat": lambda: self.navigate(1),
            "Tasks": lambda: self.navigate(2),
            "Projects": lambda: self.navigate(3),
            "Memory": lambda: self.navigate(4),
            "Tools": lambda: self.navigate(5),
            "Artifacts": lambda: self.navigate(6),
            "Agents": lambda: self.navigate(7),
            "Models": lambda: self.navigate(8),
            "Health": lambda: self.navigate(9),
            "Activity": lambda: self.navigate(10),
            "Settings": self.open_settings,
            "Open project": self.choose_project,
        }

        action = actions.get(value)

        if action:
            action()

    def _palette_audit(self):
        """One-shot audit straight into chat without a full turn."""
        self.navigate(1)
        if self.agent is None:
            self.show_toast("Agent is still starting.", kind="error")
            return
        try:
            result = self.agent.execute_tool(
                "developer", {"command": "system_audit"})
            report = result.get("report", "Audit produced no report.")
        except Exception as exc:
            report = f"Audit failed: {exc}"
        self.new_chat()
        self.active_conversation["title"] = "System audit"
        self.add_message("user", "Run a system audit.")
        self.add_message("assistant", report)
        self.render_conversation()
        self.refresh_chat_list()

    def show_toast(self, text, kind="normal"):
        try:
            animated = bool(self.settings.get("animations", True))
        except Exception:
            animated = True
        try:
            duration_ms = int(float(self.settings.get("toast_seconds", 4)) * 1000)
        except Exception:
            duration_ms = 4000
        if kind == "normal":
            # Auto-classify so every existing call site gets the right
            # severity without touching each one individually.
            lowered = str(text).lower()
            if any(word in lowered for word in
                   ("fail", "error", "could not", "unable", "missing",
                    "denied", "required", "no active", "no ")):
                kind = "error"
            elif any(word in lowered for word in
                     ("created", "saved", "copied", "exported", "prepared",
                      "complete", "added", "marked", "opened")):
                kind = "success"
        toast = Toast(self, text, kind=kind, animated=animated,
                      duration_ms=duration_ms)

        toast.adjustSize()

        x = self.width() - toast.width() - 25
        y = self.height() - toast.height() - 65

        toast.move(
            max(10, x),
            max(10, y)
        )

        toast.show()

        # A toast inside a hidden or minimised window is invisible.  Mirror the
        # important ones into a real desktop notification so completed work,
        # errors, and questions still reach the user.
        try:
            if kind in {"error", "success", "warning"}:
                if kind == "error" or not self.isActiveWindow() or self.isMinimized():
                    self._notify_system(text, kind=kind)
        except Exception:
            pass


_SPEAKER = None


def speak_text(text: str) -> bool:
    """Speak text aloud via Windows SAPI (built in, no downloads).
    Returns True when speech started."""
    clean = re.sub(r"```.*?```", " code block. ", str(text or ""), flags=re.DOTALL)
    clean = re.sub(r"[#>*_`|\[\]()]", " ", clean)
    clean = re.sub(r"https?://\S+", " link. ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()[:2000]
    if not clean:
        return False
    try:
        import win32com.client as _com
        global _SPEAKER
        if _SPEAKER is None:
            _SPEAKER = _com.Dispatch("SAPI.SpVoice")
        _SPEAKER.Speak(clean, 1)  # 1 = async, never blocks the UI
        return True
    except Exception:
        return False


def stop_speaking() -> None:
    try:
        global _SPEAKER
        if _SPEAKER is not None:
            _SPEAKER.Speak("", 2)  # 2 = purge queued speech
    except Exception:
        pass


def set_windows_app_id():
    if os.name != "nt":
        return

    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Talven.LocalAI"
        )
    except Exception:
        pass


def restore_existing_window() -> bool:
    """Restore an existing Talven window when its Desktop shortcut is clicked."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        window = ctypes.windll.user32.FindWindowW(None, "Talven")
        if not window:
            return False
        ctypes.windll.user32.ShowWindow(window, 9)  # SW_RESTORE
        ctypes.windll.user32.SetForegroundWindow(window)
        return True
    except Exception:
        return False


def acquire_single_instance() -> bool:
    """Keep a mutex alive for the life of the app and reject duplicate launches."""
    global _single_instance_mutex
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        _single_instance_mutex = kernel32.CreateMutexW(None, False, "Local\\Talven.LocalAI.Workspace")
        return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _install_crash_guard() -> None:
    """Keep the GUI alive when a slot raises.

    PyQt6 aborts the whole app on an unhandled exception inside a slot.
    Route those through a logger instead so one bad widget or a deleted
    QObject never takes the whole workspace down.
    """
    import traceback as _tb

    crash_log = DATA / "crash.log"

    def _hook(etype, value, tb):
        try:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with open(crash_log, "a", encoding="utf-8") as fh:
                fh.write(f"\n[{stamp}] {etype.__name__}: {value}\n")
                _tb.print_tb(tb, file=fh)
        except Exception:
            pass
        # Never re-raise: the app keeps running.

    sys.excepthook = _hook


TalvenWindow = TalvenWindow  # compatibility alias; user-facing identity is Talven


def run():
    set_windows_app_id()
    if not acquire_single_instance():
        restore_existing_window()
        return 0

    _install_crash_guard()

    # Recover only Talven-owned leftovers from a crashed previous session
    # (verified by executable path and creation time) before the UI starts.
    try:
        from src.core.lifecycle import LifecycleManager
        recover = LifecycleManager(DATA).recover_stale()
        if (recover.get("recovered") or recover.get("engine_orphans")
                or recover.get("stale_locks")):
            try:
                with open(DATA / "lifecycle.log", "a", encoding="utf-8") as fh:
                    fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] startup recovery: "
                             f"{json.dumps(recover)}\n")
            except Exception:
                pass
    except Exception:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("Talven")
    app.setApplicationDisplayName("Talven")
    app.setOrganizationName("Talven")

    if ICON.exists():
        app.setWindowIcon(
            QIcon(str(ICON))
        )

    app.setStyle("Fusion")

    window = TalvenWindow()
    window.show()
    window.raise_()
    window.activateWindow()

    # Ctrl+8 global shortcut to focus/raise window
    _ctrl8 = QAction(window)
    _ctrl8.setShortcut(QKeySequence("Ctrl+8"))
    _ctrl8.triggered.connect(lambda: (window.show(), window.raise_(), window.activateWindow()))
    window.addAction(_ctrl8)

    return app.exec()


if __name__ == "__main__":
    run()


