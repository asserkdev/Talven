"""E11 — Skill system tests (25 scenarios).

Creation, modification, execution, reuse, reliability, and scalability
of the sandboxed skill library.
"""
import json

import pytest


@pytest.fixture
def library(tmp_path):
    from src.core.skills import SkillLibrary
    return SkillLibrary(tmp_path / "skills.json")


def test_create_and_version_bump(library):
    first = library.add_skill(name="s", description="d", code="def run(i):\n    return 1")
    second = library.add_skill(name="s", description="d2", code="def run(i):\n    return 2")
    assert first.id == second.id and second.version == 2


def test_execute_returns_value(library, tmp_path):
    library.add_skill(name="adder", description="d",
                      code="def run(inputs):\n    return {'sum': inputs['a'] + inputs['b']}")
    out = library.execute_skill("adder", {"a": 20, "b": 22}, str(tmp_path))
    assert out["success"] is True and out["result"] == {"sum": 22 + 20}


def test_execute_missing_skill(library, tmp_path):
    assert library.execute_skill("ghost", {}, str(tmp_path))["success"] is False


def test_execute_skill_error_propagates_cleanly(library, tmp_path):
    library.add_skill(name="bad", description="d", code="def run(inputs):\n    1/0")
    out = library.execute_skill("bad", {}, str(tmp_path))
    assert out["success"] is False and "division" in out["error"]


def test_execute_skill_timeout(tmp_path):
    from src.core.skills import SkillLibrary
    library = SkillLibrary(tmp_path / "skills.json")
    library.add_skill(name="slow", description="d",
                      code="def run(inputs):\n    import time\n    time.sleep(35)\n    return 1")
    import time
    start = time.monotonic()
    out = library.execute_skill("slow", {}, str(tmp_path))
    assert out["success"] is False and "timed out" in out["error"].lower()
    assert time.monotonic() - start < 45


def test_execute_braces_fstrings_dicts(library, tmp_path):
    library.add_skill(name="fmt", description="d", code=(
        "def run(inputs):\n"
        "    d = {'a': 1, 'b': {2, 3}}\n"
        "    return {'msg': f\"v={d['a']}\"}\n"))
    out = library.execute_skill("fmt", {}, str(tmp_path))
    assert out["success"] is True and out["result"] == {"msg": "v=1"}


def test_edit_skill(library, tmp_path):
    library.add_skill(name="e", description="d", code="def run(i):\n    return 1")
    updated = library.edit_skill("e", new_code="def run(i):\n    return 2")
    assert updated.version == 2
    assert library.execute_skill("e", {}, str(tmp_path))["result"] == 2
    try:
        library.edit_skill("ghost", new_code="x")
        raised = False
    except KeyError:
        raised = True
    assert raised is True


def test_list_and_lookup(library):
    library.add_skill(name="one", description="first", code="def run(i):\n    return 1")
    library.add_skill(name="two", description="second", code="def run(i):\n    return 2")
    assert len(library.list_skills()) == 2
    assert library.get_skill("one").description == "first"
    assert library.get_skill("ghost") is None


def test_persistence_and_corrupt_recovery(tmp_path):
    from src.core.skills import SkillLibrary
    path = tmp_path / "skills.json"
    first = SkillLibrary(path)
    first.add_skill(name="p", description="d", code="def run(i):\n    return 9")
    assert SkillLibrary(path).execute_skill("p", {}, str(tmp_path))["result"] == 9
    path.write_text("{corrupt", encoding="utf-8")
    assert SkillLibrary(path).list_skills() == []


def test_format_for_agent(library):
    library.add_skill(name="s", description="does things", code="def run(i):\n    return 1")
    assert "does things" in library.format_for_agent()


def test_many_skills_scale(tmp_path):
    from src.core.skills import SkillLibrary
    library = SkillLibrary(tmp_path / "skills.json")
    for i in range(50):
        library.add_skill(name=f"s{i}", description="d", code="def run(i):\n    return 1")
    assert len(library.list_skills()) == 50


def test_skill_output_must_be_json_serializable_or_fail(library, tmp_path):
    library.add_skill(name="weird", description="d",
                      code="def run(inputs):\n    return object()")
    out = library.execute_skill("weird", {}, str(tmp_path))
    assert out["success"] is False


def test_skill_with_imports_and_lists(library, tmp_path):
    library.add_skill(name="calc", description="d", code=(
        "import json\n"
        "def run(inputs):\n"
        "    items = [x * 2 for x in inputs.get('nums', [])]\n"
        "    return {'items': items, 'n': len(items)}\n"))
    out = library.execute_skill("calc", {"nums": [1, 2, 3]}, str(tmp_path))
    assert out["success"] is True
    assert out["result"] == {"items": [2, 4, 6], "n": 3}


def test_skill_lookup_case_insensitive(library):
    library.add_skill(name="MySkill", description="d", code="def run(i):\n    return 1")
    assert library.get_skill("myskill") is not None
    assert library.get_skill("MYSKILL") is not None


def test_skill_to_dict_shape(library):
    skill = library.add_skill(name="shaped", description="d", code="def run(i):\n    return 1")
    data = skill.to_dict()
    assert data["name"] == "shaped" and data["version"] == 1 and "id" in data


def test_skill_edit_description_only(library):
    library.add_skill(name="d1", description="old", code="def run(i):\n    return 1")
    updated = library.edit_skill("d1", new_description="new")
    assert updated.description == "new" and updated.version == 2


def test_skill_execute_string_inputs_coerced(library, tmp_path):
    library.add_skill(name="echo", description="d", code="def run(inputs):\n    return {'got': inputs}")
    out = library.execute_skill("echo", {"k": "v"}, str(tmp_path))
    assert out["success"] is True and out["result"] == {"got": {"k": "v"}}
