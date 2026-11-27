"""
ForgeAI Agent Skills Library.

Allows the agent to create, store, and reuse reusable code patterns
(skills). Skills are Python functions executed in a sandbox subprocess.
Persists to data/skills.json.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
import datetime
import subprocess
import tempfile
import textwrap
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Dict, List, Optional, Any

DATA_DIR    = Path(__file__).resolve().parents[2] / "data"
SKILLS_FILE = DATA_DIR / "skills.json"


def _now() -> str:
    return datetime.datetime.now().isoformat()


def _atomic_write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _load_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, type(default)):
                return data
    except Exception:
        pass
    return default


@dataclass
class Skill:
    id: str
    name: str
    description: str
    code: str        # Python source; must define a function named `run(inputs: dict) -> dict`
    created: str
    version: int

    @classmethod
    def from_dict(cls, d: Dict) -> "Skill":
        return cls(
            id=d.get("id", ""),
            name=d.get("name", ""),
            description=d.get("description", ""),
            code=d.get("code", ""),
            created=d.get("created", _now()),
            version=int(d.get("version", 1)),
        )

    def to_dict(self) -> Dict:
        return asdict(self)


# Sandbox wrapper template.
# The user's code must define `run(inputs)` returning a dict.
_SANDBOX_TEMPLATE = """\
import sys, json

# ── User skill code ───────────────────────────────────────────────────
{code}

# ── Runner ────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import json as _json
    inputs = _json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    try:
        result = run(inputs)
        print(_json.dumps({"success": True, "result": result}))
    except Exception as exc:
        print(_json.dumps({"success": False, "error": str(exc)}))
"""


class SkillLibrary:
    """Manages reusable agent skills."""

    def __init__(self, skills_file: Optional[Path] = None):
        self._skills_file = skills_file or SKILLS_FILE
        self._skills: Dict[str, Skill] = {}   # id -> Skill
        self._name_index: Dict[str, str] = {}  # name -> id
        self._load()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        raw = _load_json(self._skills_file, [])
        for item in raw:
            try:
                skill = Skill.from_dict(item)
                self._skills[skill.id] = skill
                self._name_index[skill.name.lower()] = skill.id
            except Exception:
                pass

    def _save(self) -> None:
        _atomic_write(self._skills_file, [s.to_dict() for s in self._skills.values()])

    # ── CRUD ─────────────────────────────────────────────────────────────────

    def add_skill(self, name: str, description: str, code: str) -> Skill:
        """Create a new skill. If a skill with the same name exists, bump version."""
        name = name.strip()
        existing_id = self._name_index.get(name.lower())

        if existing_id and existing_id in self._skills:
            existing = self._skills[existing_id]
            updated = Skill(
                id=existing.id,
                name=name,
                description=description or existing.description,
                code=code,
                created=existing.created,
                version=existing.version + 1,
            )
            self._skills[existing.id] = updated
            self._save()
            return updated

        skill = Skill(
            id=str(uuid.uuid4()),
            name=name,
            description=description,
            code=code,
            created=_now(),
            version=1,
        )
        self._skills[skill.id] = skill
        self._name_index[name.lower()] = skill.id
        self._save()
        return skill

    def edit_skill(
        self,
        id_or_name: str,
        new_code: Optional[str] = None,
        new_description: Optional[str] = None,
    ) -> Skill:
        skill = self._resolve(id_or_name)
        if skill is None:
            raise KeyError(f"Skill {id_or_name!r} not found")

        updated = Skill(
            id=skill.id,
            name=skill.name,
            description=new_description if new_description is not None else skill.description,
            code=new_code if new_code is not None else skill.code,
            created=skill.created,
            version=skill.version + 1,
        )
        self._skills[skill.id] = updated
        self._save()
        return updated

    def get_skill(self, name: str) -> Optional[Skill]:
        sid = self._name_index.get(name.lower())
        if sid:
            return self._skills.get(sid)
        # Fallback: try direct id lookup
        return self._skills.get(name)

    def list_skills(self) -> List[Skill]:
        return list(self._skills.values())

    def _resolve(self, id_or_name: str) -> Optional[Skill]:
        # Try as id first
        if id_or_name in self._skills:
            return self._skills[id_or_name]
        # Try as name
        sid = self._name_index.get(id_or_name.lower())
        if sid:
            return self._skills.get(sid)
        return None

    # ── Execution ─────────────────────────────────────────────────────────────

    def execute_skill(
        self,
        name: str,
        inputs: Dict,
        project_path: str = ".",
    ) -> Dict:
        """
        Execute a skill in a sandbox subprocess.

        The skill's code must define a top-level function:
            def run(inputs: dict) -> dict: ...

        Returns a dict: {"success": bool, "result": ..., "error": str}
        """
        skill = self.get_skill(name)
        if skill is None:
            return {"success": False, "error": f"Skill {name!r} not found"}

        code = textwrap.dedent(skill.code)
        # Plain token substitution (NOT str.format): the runner template
        # above uses literal braces, and skill code routinely contains
        # braces of its own (dicts, f-strings, sets).
        wrapper = _SANDBOX_TEMPLATE.replace("{code}", code)

        inputs_json = json.dumps(inputs, ensure_ascii=False)

        tmp_file = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".py", delete=False, encoding="utf-8"
            ) as f:
                f.write(wrapper)
                tmp_file = f.name

            result = subprocess.run(
                [sys.executable, tmp_file, inputs_json],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=str(project_path),
            )

            stdout = result.stdout.strip()
            if not stdout:
                return {
                    "success": False,
                    "error": result.stderr[:500] or "No output from skill",
                }

            # Parse last JSON line (skills may print debug before result)
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        return json.loads(line)
                    except json.JSONDecodeError:
                        pass

            return {"success": False, "error": f"Could not parse skill output: {stdout[:200]}"}

        except subprocess.TimeoutExpired:
            return {"success": False, "error": "Skill execution timed out (30s)"}
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        finally:
            if tmp_file:
                try:
                    os.unlink(tmp_file)
                except Exception:
                    pass

    # ── Agent formatting ──────────────────────────────────────────────────────

    def format_for_agent(self) -> str:
        """Format skill list for injection into system prompt."""
        skills = self.list_skills()
        if not skills:
            return "(no skills defined yet)"

        lines = []
        for s in skills[:30]:
            lines.append(f"- **{s.name}** (v{s.version}): {s.description}")
        return "\n".join(lines)
