"""
ForgeAI filesystem safety: backups, versioning, write verification, rollback.

Rule: never modify an existing file without a backup. The backup manager
keeps the last N versions of every touched file under data/backups/ and
can restore the latest version on demand.
"""
from __future__ import annotations

import datetime
import hashlib
import shutil
from pathlib import Path
from typing import Any, List, Optional

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
BACKUP_ROOT = DATA_DIR / "backups"
KEEP_VERSIONS = 5
_DEFAULT_KEEP = KEEP_VERSIONS


def set_default_keep(n: int) -> None:
    """Change backup retention at runtime (Settings → Advanced)."""
    global _DEFAULT_KEEP
    try:
        _DEFAULT_KEEP = max(int(n), 1)
    except Exception:
        pass


def _fingerprint(path: Path) -> str:
    try:
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]
    except Exception:
        return "unknown"


class BackupManager:
    """Per-file versioned backups with restore."""

    def __init__(self, root: Optional[Path] = None, keep: Optional[int] = None) -> None:
        self.root = Path(root) if root else BACKUP_ROOT
        self.keep = max(int(keep if keep is not None else _DEFAULT_KEEP), 1)

    def _slot(self, path: Path) -> Path:
        slot = self.root / _fingerprint(path)
        slot.mkdir(parents=True, exist_ok=True)
        return slot

    def backup(self, path: Any) -> Optional[Path]:
        """Snapshot an existing file. Returns the backup path, or None
        when there is nothing to back up (file does not exist)."""
        try:
            src = Path(path)
            if not src.is_file():
                return None
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            dest = self._slot(src) / f"{stamp}{src.suffix}"
            shutil.copy2(str(src), str(dest))
            self._prune(src)
            return dest
        except Exception:
            return None

    def versions(self, path: Any) -> List[Path]:
        try:
            slot = self._slot(Path(path))
            if not slot.exists():
                return []
            return sorted(slot.iterdir())
        except Exception:
            return []

    def rollback(self, path: Any) -> bool:
        """Restore the newest backup over the live file."""
        try:
            versions = self.versions(path)
            if not versions:
                return False
            shutil.copy2(str(versions[-1]), str(Path(path)))
            return True
        except Exception:
            return False

    def verify_write(self, path: Any, min_size: int = 1) -> bool:
        """Confirm a write landed: file exists and is not suspiciously small."""
        try:
            p = Path(path)
            return p.is_file() and p.stat().st_size >= max(int(min_size), 0)
        except Exception:
            return False

    def detect_loss(self, path: Any, previous_size: Optional[int] = None) -> bool:
        """True when a file shrank unexpectedly (possible accidental loss)."""
        try:
            size = Path(path).stat().st_size
        except Exception:
            return previous_size not in (None, 0)
        if previous_size is None:
            return False
        return size == 0 and previous_size > 0

    def _prune(self, path: Path) -> None:
        try:
            versions = self.versions(path)
            for old in versions[:-self.keep]:
                try:
                    old.unlink()
                except Exception:
                    pass
        except Exception:
            pass
