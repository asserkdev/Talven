"""Fast, dependency-free project onboarding and command discovery."""
from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path


@dataclass
class ProjectProfile:
    path: str
    name: str
    languages: list[str] = field(default_factory=list)
    framework: str = "Unknown"
    package_manager: str = "Unknown"
    test_command: str = ""
    lint_command: str = ""
    build_command: str = ""
    git_repository: bool = False
    branch: str = ""
    remote: str = ""
    key_directories: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class ProjectProfiler:
    """Infer the stack and safe common commands from conventional project files."""

    EXTENSIONS = {
        ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript",
        ".ts": "TypeScript", ".tsx": "TypeScript", ".go": "Go",
        ".rs": "Rust", ".cs": "C#", ".java": "Java", ".cpp": "C++",
        ".c": "C", ".php": "PHP", ".rb": "Ruby",
    }

    def profile(self, project_path: str | Path) -> ProjectProfile:
        root = Path(project_path).resolve()
        profile = ProjectProfile(path=str(root), name=root.name or str(root))
        files = {path.name for path in root.iterdir()} if root.exists() else set()
        profile.languages = self._languages(root)
        profile.key_directories = [name for name in ("src", "app", "lib", "tests", "test", "components", "pages", "server") if (root / name).is_dir()]
        if "package.json" in files:
            self._node_profile(root, profile)
        elif "pyproject.toml" in files or "requirements.txt" in files or "setup.py" in files:
            profile.framework = "Python"
            profile.package_manager = "pip"
            profile.test_command = "python -m pytest"
            profile.lint_command = "ruff check ." if (root / "ruff.toml").exists() else "python -m compileall ."
        elif "Cargo.toml" in files:
            profile.framework, profile.package_manager = "Rust", "Cargo"
            profile.test_command, profile.lint_command, profile.build_command = "cargo test", "cargo clippy", "cargo build"
        elif "go.mod" in files:
            profile.framework, profile.package_manager = "Go", "go"
            profile.test_command, profile.build_command = "go test ./...", "go build ./..."
        elif any(root.glob("*.sln")) or any(root.glob("*.csproj")):
            profile.framework, profile.package_manager = "C# / .NET", "dotnet"
            profile.test_command, profile.build_command = "dotnet test", "dotnet build"
        self._git_profile(root, profile)
        return profile

    def _languages(self, root: Path) -> list[str]:
        found: set[str] = set()
        try:
            excluded = {".git", "node_modules", ".venv", "venv", "__pycache__", "runtime", "models", "dist", "build"}
            scanned = 0
            for base, dirs, names in __import__("os").walk(root):
                dirs[:] = [name for name in dirs if name not in excluded]
                for name in names:
                    scanned += 1
                    suffix = Path(name).suffix.lower()
                    if suffix in self.EXTENSIONS:
                        found.add(self.EXTENSIONS[suffix])
                    if len(found) >= 6 or scanned >= 5_000:
                        break
                if len(found) >= 6 or scanned >= 5_000:
                    break
        except OSError:
            pass
        return sorted(found)

    @staticmethod
    def _node_profile(root: Path, profile: ProjectProfile) -> None:
        profile.package_manager = "npm"
        if (root / "pnpm-lock.yaml").exists(): profile.package_manager = "pnpm"
        elif (root / "yarn.lock").exists(): profile.package_manager = "yarn"
        try:
            package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            package = {}
        deps = {**package.get("dependencies", {}), **package.get("devDependencies", {})}
        if "next" in deps: profile.framework = "Next.js"
        elif "react" in deps: profile.framework = "React"
        elif "vue" in deps: profile.framework = "Vue"
        elif "svelte" in deps: profile.framework = "Svelte"
        elif "express" in deps: profile.framework = "Express"
        else: profile.framework = "Node.js"
        scripts = package.get("scripts", {})
        runner = profile.package_manager
        profile.test_command = f"{runner} test" if "test" in scripts else ""
        profile.lint_command = f"{runner} run lint" if "lint" in scripts else ""
        profile.build_command = f"{runner} run build" if "build" in scripts else ""

    @staticmethod
    def _git_profile(root: Path, profile: ProjectProfile) -> None:
        try:
            check = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root, capture_output=True, text=True, timeout=3)
            profile.git_repository = check.returncode == 0 and check.stdout.strip() == "true"
            if not profile.git_repository: return
            profile.branch = subprocess.run(["git", "branch", "--show-current"], cwd=root, capture_output=True, text=True, timeout=3).stdout.strip()
            profile.remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=root, capture_output=True, text=True, timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return
