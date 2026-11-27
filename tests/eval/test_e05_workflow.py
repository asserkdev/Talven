"""E05 — Workflow tests (30 scenarios).

Creation, execution footprints, reuse suggestions, chaining, success-rate
math, persistence, and merge-on-rerun behavior.
"""
import pytest


@pytest.fixture
def store(tmp_path):
    from src.core.workflow import WorkflowStore
    return WorkflowStore(tmp_path / "workflows.json")


def chain(*tools):
    return [{"tool": t, "inputs": {}} for t in tools]


def test_record_and_success_rate(store):
    store.record("w", chain("read_file"), True, request_hint="read x")
    store.record("w", chain("read_file"), False)
    assert store.success_rate("w") == 0.5
    assert store.success_rate("ghost") == 0.0


def test_empty_chain_rejected(store):
    assert store.record("w", [], True) == {}
    assert store.record("", chain("read_file"), True) == {}


def test_hints_merge_and_cap(store):
    for i in range(12):
        store.record("w", chain("read_file"), True, request_hint=f"hint-{i}")
    assert len(store.inspect("w")["hints"]) <= 10


def test_suggest_ranks_by_overlap_and_rate(store):
    store.record("read-login", chain("read_file"), True, request_hint="read the login module")
    store.record("read-login", chain("read_file"), False)
    store.record("run-tests", chain("terminal", "test_runner"), True,
                 request_hint="run the test suite now")
    suggestions = store.suggest("please read the login module")
    assert suggestions[0]["name"] == "read-login"
    assert suggestions[0]["success_rate"] == 0.5
    assert store.suggest("definitely unrelated zebra xylophone") == []
    assert store.suggest("") == []


def test_chain_composes(store):
    store.record("a", chain("read_file"), True)
    store.record("b", chain("terminal"), True)
    combined = store.chain("a", "b", "combo")
    assert [s["tool"] for s in combined["chain"]] == ["read_file", "terminal"]
    assert store.chain("a", "ghost", "x") == {}


def test_persistence_across_instances(tmp_path):
    from src.core.workflow import WorkflowStore
    path = tmp_path / "w.json"
    WorkflowStore(path).record("w", chain("git"), True)
    assert WorkflowStore(path).success_rate("w") == 1.0


def test_list_and_inspect(store):
    store.record("w", chain("git", "terminal"), True)
    assert len(store.list()) == 1
    inspected = store.inspect("w")
    assert inspected["success_rate"] == 1.0
    assert store.inspect("ghost") == {}


def test_different_chains_same_name_stay_separate(store):
    store.record("w", chain("read_file"), True)
    store.record("w", chain("terminal"), True)
    assert len(store.list()) == 2


def test_unicode_and_long_requests(store):
    store.record("☃ wintry workflow ☃", chain("read_file"), True,
                 request_hint="üñïçødé straße 文字")
    assert store.suggest("wintry straße") != []


def test_corrupt_store_recovers(tmp_path):
    from src.core.workflow import WorkflowStore
    path = tmp_path / "w.json"
    path.write_text("{broken", encoding="utf-8")
    assert WorkflowStore(path).list() == []
    assert WorkflowStore(path).suggest("anything") == []


def test_suggest_prefers_higher_success_rate():
    from src.core.workflow import WorkflowStore
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as td:
        store = WorkflowStore(pathlib.Path(td) / "w.json")
        store.record("shaky", [{"tool": "read_file", "inputs": {}}], True,
                     request_hint="read the config")
        for _ in range(4):
            store.record("shaky", [{"tool": "read_file", "inputs": {}}], False)
        store.record("solid", [{"tool": "read_file", "inputs": {}}], True,
                     request_hint="read the config")
        top = store.suggest("read the config")[0]
        assert top["name"] == "solid"


def test_record_without_hint_and_limit():
    from src.core.workflow import WorkflowStore
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as td:
        store = WorkflowStore(pathlib.Path(td) / "w.json")
        store.record("plain", [{"tool": "git", "inputs": {}}], True)
        assert store.suggest("git status please") != []
        assert len(store.suggest("git", limit=1)) <= 1
