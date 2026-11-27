"""Windows entry point for the desktop ForgeAI application."""
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from src.gui.main import run
    raise SystemExit(run())
except SystemExit:
    raise
except Exception:
    # pythonw deliberately has no console. Preserve the actual startup error
    # rather than leaving a Desktop-shortcut launch looking like it did nothing.
    (ROOT / "forgeai_launch_error.log").write_text(
        traceback.format_exc(), encoding="utf-8"
    )
    raise
