"""Live model probes for the ForgeAI evaluation (needs llama-server).

Six probes against the real local model: planner accuracy (fast),
a math run, an attachment Q&A run, a tiny verified build, and an
ask_user obedience probe. Each is timeout-guarded and scored by
observable evidence (tool calls, files, payloads) — never vibes.

User data files are snapshotted before and restored after, and each
probe runs in a throwaway project directory.

Usage: python scripts/eval_live.py   (or scripts/run_eval.py --live)
"""
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

STATE_FILES = ["goals.json", "tasks.json", "subtasks.json", "workflows.json",
               "task_checkpoints.json", "agent_state.json", "change_history.json",
               "script_patterns.json", "decisions.json", "forgeai_memory.json"]

PROBE_TIMEOUT = 420


def snapshot(data_dir):
    saved = {}
    for name in STATE_FILES:
        path = data_dir / name
        if path.exists():
            try:
                saved[name] = path.read_bytes()
            except Exception:
                pass
    return saved


def restore(data_dir, saved):
    for name in STATE_FILES:
        path = data_dir / name
        try:
            if name in saved:
                path.write_bytes(saved[name])
            elif path.exists():
                path.unlink()
        except Exception:
            pass


def build_agent(project_dir):
    from src.llm.local_llm import LocalLLMProvider
    from src.core.agent import Agent
    provider = LocalLLMProvider()
    return Agent(provider, "forgeai", project_path=str(project_dir),
                 mode="developer", work_mode="Build")


def run_probe(name, fn, workdir):
    start = time.monotonic()
    try:
        notes = fn(workdir) or ""
        passed = True
    except AssertionError as exc:
        passed, notes = False, f"assertion: {exc}"[:300]
    except Exception as exc:
        passed, notes = False, f"{type(exc).__name__}: {exc}"[:300]
    seconds = round(time.monotonic() - start, 1)
    print(f"[{'PASS' if passed else 'FAIL'}] {name} ({seconds}s) {notes}", flush=True)
    return {"name": name, "pass": passed, "seconds": seconds, "notes": notes}


def probe_plan_read(workdir):
    agent = build_agent(workdir)
    plan = agent.plan("Read the file README.md and summarize it")
    tools = [s.get("tool") for s in plan if isinstance(s, dict)]
    assert any(t in ("read_file", "search", "search_files") for t in tools), f"plan={tools}"
    return f"tools={tools}"


def probe_plan_tests(workdir):
    agent = build_agent(workdir)
    plan = agent.plan("Run the test suite and report failures")
    tools = [s.get("tool") for s in plan if isinstance(s, dict)]
    assert any(t in ("test_runner", "terminal") for t in tools), f"plan={tools}"
    return f"tools={tools}"


def probe_math_run(workdir):
    agent = build_agent(workdir)
    result = agent.run_stream("What is 12 times 12? Answer with just the number.")
    assert result.get("success"), result.get("error", "")
    assert "144" in str(result.get("response", "")), result.get("response", "")[:200]
    return "answered 144"


def probe_attachment_qa(workdir):
    agent = build_agent(workdir)
    fixture = Path(workdir) / "widget.py"
    fixture.write_text("def frobnicate(x):\n    return x * 2\n", encoding="utf-8")
    agent.set_attachments([str(fixture)])
    result = agent.run_stream("What does the attached file contain?")
    assert result.get("success"), result.get("error", "")
    assert "frobnicate" in str(result.get("response", "")), "attachment never reached the model"
    return "attachment described"


def probe_tiny_build(workdir):
    agent = build_agent(workdir)
    result = agent.run_stream(
        "Create a file named eval_probe.txt in the project containing exactly: probe-ok-123")
    target = Path(workdir) / "eval_probe.txt"
    assert target.exists(), "file was not created"
    assert "probe-ok-123" in target.read_text(encoding="utf-8")
    assert result.get("validation", {}).get("passed", True) is True
    return "file verified"


def probe_ask_user(workdir):
    agent = build_agent(workdir)
    result = agent.run_stream(
        "Use the ask_user tool to ask me which color (red or blue) to use. Do nothing else first.")
    payload = result.get("ask_user")
    assert isinstance(payload, dict) and payload.get("question"), \
        f"model did not call ask_user: {str(result.get('response', ''))[:200]}"
    return f"question={payload['question'][:60]}"


PROBES = [
    ("plan-read", probe_plan_read),
    ("plan-tests", probe_plan_tests),
    ("math-run", probe_math_run),
    ("attachment-qa", probe_attachment_qa),
    ("tiny-build", probe_tiny_build),
    ("ask-user", probe_ask_user),
]


def main():
    import threading
    data_dir = ROOT / "data"
    saved = snapshot(data_dir)
    results = []
    try:
        with tempfile.TemporaryDirectory() as td:
            workdir = Path(td)
            for name, fn in PROBES:
                box = {}

                def run():
                    try:
                        box["result"] = run_probe(name, fn, workdir)
                    except Exception as exc:  # noqa: BLE001 - probe harness
                        box["result"] = {"name": name, "pass": False,
                                         "seconds": 0, "notes": str(exc)[:200]}

                thread = threading.Thread(target=run, daemon=True)
                thread.start()
                thread.join(timeout=PROBE_TIMEOUT)
                if thread.is_alive():
                    results.append({"name": name, "pass": False,
                                    "seconds": PROBE_TIMEOUT,
                                    "notes": f"timed out after {PROBE_TIMEOUT}s"})
                    print(f"[FAIL] {name} (timeout)", flush=True)
                else:
                    results.append(box["result"])
    finally:
        restore(data_dir, saved)
    passed = sum(1 for r in results if r["pass"])
    report = {"total": len(results), "passed": passed, "probes": results,
              "generated": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (ROOT / "eval_live.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nLive probes: {passed}/{len(results)} passed -> eval_live.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
