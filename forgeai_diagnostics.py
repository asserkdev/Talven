from pathlib import Path
import importlib
import json
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

print("=" * 68)
print("ForgeAI Diagnostics")
print("=" * 68)
print("Python:", sys.version)
print("Root:", ROOT)
print()

checks = [
    ("src/core/agent.py", ROOT / "src/core/agent.py"),
    ("src/llm/local_llm.py", ROOT / "src/llm/local_llm.py"),
    ("src/llm/server_manager.py", ROOT / "src/llm/server_manager.py"),
    ("src/gui/main.py", ROOT / "src/gui/main.py"),
    ("src/tools/registry.py", ROOT / "src/tools/registry.py"),
    (".forgeai/config.json", ROOT / ".forgeai/config.json"),
    (".forgeai/chat_history.json", ROOT / ".forgeai/chat_history.json"),
]

failed = False

for name, path in checks:
    if path.exists():
        print("[OK]    ", name)
    else:
        print("[MISSING]", name)
        failed = True

print()

for module_name in [
    "requests",
    "PyQt6",
]:
    try:
        importlib.import_module(module_name)
        print("[OK]    ", module_name)
    except Exception as exc:
        print("[FAIL]  ", module_name, exc)
        failed = True

print()

try:
    from src.core.agent import Agent
    print("[OK]     Agent import")
except Exception as exc:
    print("[FAIL]   Agent import:", exc)
    failed = True

try:
    from src.llm.local_llm import LocalLLMProvider
    provider = LocalLLMProvider()
    print("[OK]     Streaming provider import")
    print(
        "[INFO]   stream_chat:",
        hasattr(provider, "stream_chat"),
    )
except Exception as exc:
    print("[FAIL]   Streaming provider:", exc)
    failed = True

try:
    from src.gui.main import ForgeAIWindow
    print("[OK]     GUI import")
except Exception as exc:
    print("[FAIL]   GUI import:", exc)
    failed = True

try:
    config = json.loads(
        (ROOT / ".forgeai" / "config.json").read_text(
            encoding="utf-8"
        )
    )

    print(
        "[OK]     User:",
        config["user"]["name"],
    )

    print(
        "[OK]     Streaming:",
        config["assistant"]["streaming"],
    )

    print(
        "[OK]     Warm-up:",
        config["assistant"]["warmup_before_ready"],
    )

except Exception as exc:
    print("[FAIL]   Configuration:", exc)
    failed = True

print()
print("=" * 68)

if failed:
    print("DIAGNOSTICS: FAILED")
    raise SystemExit(1)

print("DIAGNOSTICS: PASSED")
