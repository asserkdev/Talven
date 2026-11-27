"""Local, refreshable architecture memory for a project."""
from __future__ import annotations
import json
import hashlib
from pathlib import Path
from src.core.project_profile import ProjectProfiler

class ProjectBrain:
    def inspect(self, project_path: str) -> dict:
        root = Path(project_path).resolve(); profile = ProjectProfiler().profile(root).to_dict()
        ignored = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "runtime", "models"}
        folders, files, todos, manifest = [], [], [], []
        try:
            for item in root.iterdir():
                if item.name in ignored: continue
                (folders if item.is_dir() else files).append(item.name)
            scanned = 0
            for base, dirs, names in __import__("os").walk(root):
                dirs[:] = [name for name in dirs if name not in ignored]
                for name in names:
                    path = Path(base) / name
                    scanned += 1
                    if scanned > 20_000: break
                    try:
                        if path.stat().st_size > 500_000: continue
                        relative = str(path.relative_to(root)).replace("\\", "/")
                        manifest.append(relative)
                        text = path.read_text(encoding="utf-8", errors="ignore")
                        if "TODO" in text or "FIXME" in text: todos.append(relative)
                    except OSError: continue
                if scanned > 20_000 or len(todos) >= 100: break
        except OSError: pass
        return {"success": True, "project": profile, "top_level_folders": sorted(folders), "top_level_files": sorted(files), "attention_files": todos, "file_manifest": sorted(manifest)[:20_000], "file_count": len(manifest)}

    def save(self, project_path: str) -> Path:
        root = Path(project_path).resolve(); data = self.inspect(str(root))
        key = hashlib.sha256(str(root).lower().encode("utf-8")).hexdigest()[:20]
        path = Path(__file__).resolve().parents[2] / "data" / "project_brains" / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return path
