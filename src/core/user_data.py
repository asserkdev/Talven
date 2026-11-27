"""Controlled cleanup of ForgeAI's own local state."""
from __future__ import annotations

import os
import shutil
import stat
import time
from pathlib import Path


# These may contain user-created project templates or protected OneDrive links.
# They are intentionally not application state and must never be erased here.
PRESERVED_DIRECTORIES = {"projects"}

# Cloud-synced files (OneDrive) often report locked on first delete.
ERASE_ATTEMPTS = 3
ERASE_RETRY_SECONDS = 1.0


def erase_forgeai_state(data_root: Path) -> dict:
    """Remove ForgeAI state files while preserving project data and the folder.

    Keeping the directory itself avoids Windows/OneDrive reparse-point ACLs and
    avoids removing the directory the running app uses for its next startup.
    Locked files are retried so a transient OneDrive/sync lock is not fatal.
    """
    removed, skipped, errors = [], [], []
    if not data_root.exists():
        return {"removed": removed, "skipped": skipped, "errors": errors}
    for item in data_root.iterdir():
        if item.name in PRESERVED_DIRECTORIES:
            skipped.append(item.name)
            continue
        last_error: OSError | None = None
        for _ in range(ERASE_ATTEMPTS):
            try:
                if item.is_dir():
                    shutil.rmtree(item, onerror=_make_writable)
                else:
                    try:
                        item.chmod(item.stat().st_mode | stat.S_IWRITE)
                    except OSError:
                        pass
                    item.unlink()
                removed.append(item.name)
                last_error = None
                break
            except OSError as exc:
                last_error = exc
                time.sleep(ERASE_RETRY_SECONDS)
        if last_error is not None:
            errors.append(f"{item.name}: {last_error}")
    return {"removed": removed, "skipped": skipped, "errors": errors}


def _make_writable(function, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError:
        pass
