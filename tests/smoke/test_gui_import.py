"""
Smoke test: verify the main GUI module imports cleanly
and that the ForgeAIWindow class exists.
"""
import sys
import os
import pathlib
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _has_pyqt6():
    try:
        import PyQt6
        return True
    except ImportError:
        return False


@pytest.mark.skipif(not _has_pyqt6(), reason="PyQt6 not installed")
def test_gui_import():
    """ForgeAIWindow and run() must be importable."""
    from src.gui.main import ForgeAIWindow, run

    assert ForgeAIWindow is not None
    assert callable(run)


def test_gui_no_syntax_errors():
    """The main GUI module must have no syntax errors."""
    path = pathlib.Path(ROOT) / "src" / "gui" / "main.py"

    # Use utf-8-sig to handle BOM characters correctly.
    with open(path, encoding="utf-8-sig") as f:
        source = f.read()

    # compile() raises SyntaxError if the file is broken.
    compile(source, str(path), "exec")
