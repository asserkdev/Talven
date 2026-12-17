"""Benchmark Python baseline implementations against the Rust engine.

Measures the same inputs on the same machine under two engine modes:

* ``serve``: one persistent ``talven-engine --serve`` process handling
  JSON Lines requests (amortised work, like a future long-lived runtime);
* ``spawn``: one engine process per request (how the desktop calls it today).

Run:  python scripts/benchmark_engine.py [--json out.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.core.model_catalog import normalize_model  # noqa: E402
from src.core.model_fit import estimate_fit, select_model_file  # noqa: E402
from src.core.talven_engine import TalvenEngineClient, discover_engine_binary  # noqa: E402


class ServeClient:
    def __init__(self, executable: Path) -> None:
        self.process = subprocess.Popen(
            [str(executable), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=str(ROOT),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert self.process.stdin is not None and self.process.stdout is not None

    def call(self, payload: dict) -> dict:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        return json.loads(line)

    def close(self) -> None:
        try:
            if self.process.stdin:
                self.process.stdin.close()
            self.process.wait(timeout=3)
        except Exception:
            self.process.kill()


HARDWARE = {
    "ram": {"total_mib": 16384, "available_mib": 12000},
    "storage": {"free_mib": 200000},
    "cpu": {"physical_cores": 8, "logical_cores": 16},
    "runtime": {"cpu": True, "cuda": True},
    "gpus": [{"vram_total_mib": 8192}],
}

FILES = [
    {"path": "Qwen2.5-Coder-7B-Q4_K_M.gguf", "size": 4_680_000_000},
    {"path": "Qwen2.5-Coder-7B-Q5_K_M.gguf", "size": 5_400_000_000},
    {"path": "Qwen2.5-Coder-7B-Q8_0-00001-of-00002.gguf", "size": 4_400_000_000},
    {"path": "Qwen2.5-Coder-7B-Q8_0-00002-of-00002.gguf", "size": 4_400_000_000},
]

PAYLOAD = {
    "id": "Qwen/Qwen2.5-Coder-7B-Instruct-GGUF",
    "tags": ["gguf", "code", "license:apache-2.0"],
    "downloads": 500000,
    "likes": 1200,
    "lastModified": "2026-01-02T03:04:05.000Z",
    "cardData": {"license": "apache-2.0", "description": "Qwen2.5 Coder 7B GGUF quantisations. 32768 tokens context."},
    "siblings": [
        {"rfilename": "README.md", "size": 1024},
        {"rfilename": "Qwen2.5-Coder-7B-Q4_K_M.gguf", "size": 4_680_000_000, "lfs": {"sha256": "ab" * 32}},
        {"rfilename": "Qwen2.5-Coder-7B-Q5_K_M.gguf", "size": 5_400_000_000},
        {"rfilename": "Qwen2.5-Coder-7B-Q8_0-00001-of-00002.gguf", "size": 4_400_000_000},
        {"rfilename": "Qwen2.5-Coder-7B-Q8_0-00002-of-00002.gguf", "size": 4_400_000_000},
    ],
}

PAYLOADS = []
for index in range(20):
    clone = json.loads(json.dumps(PAYLOAD))
    clone["id"] = f"org{index}/Model-{index + 1}B-GGUF"
    clone["siblings"][1]["rfilename"] = f"model-{index + 1}b-q4_k_m.gguf"
    PAYLOADS.append(clone)


def timed(fn, repeats: int) -> float:
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000.0)
    return statistics.median(samples)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default="")
    args = parser.parse_args()
    executable = discover_engine_binary()
    if executable is None:
        print("talven-engine binary not found; build it first.")
        return 2
    engine = TalvenEngineClient(executable)
    serve = ServeClient(executable)
    results = []

    def record(name: str, workload: str, python_ms: float, serve_ms: float, spawn_ms: float, note: str = "") -> None:
        entry = {
            "benchmark": name,
            "workload": workload,
            "python_ms": round(python_ms, 3),
            "rust_serve_ms": round(serve_ms, 3),
            "rust_spawn_ms": round(spawn_ms, 3),
            "speedup_serve": round(python_ms / serve_ms, 2) if serve_ms > 0 else None,
            "note": note,
        }
        results.append(entry)
        print(
            f"{name:<22} py={entry['python_ms']:>9.3f} ms  serve={entry['rust_serve_ms']:>9.3f} ms  "
            f"spawn={entry['rust_spawn_ms']:>9.3f} ms  serve×={entry['speedup_serve']}"
        )

    # 1. Fit estimation
    py = timed(lambda: estimate_fit(FILES, context_size=4096, hardware=HARDWARE), 200)
    sv = timed(lambda: serve.call({"id": "b", "action": "estimate_fit", "protocol_version": 2,
                                   "params": {"files": FILES, "hardware": HARDWARE, "context_size": 4096}}), 50)
    sp = timed(lambda: engine.estimate_fit(FILES, HARDWARE, 4096), 15)
    record("estimate_fit", "1 call, 4 candidate files", py, sv, sp)

    # 2. Selection
    py = timed(lambda: select_model_file(FILES, context_size=4096, hardware=HARDWARE), 200)
    sv = timed(lambda: serve.call({"id": "b", "action": "select_model_file", "protocol_version": 2,
                                   "params": {"files": FILES, "hardware": HARDWARE, "context_size": 4096}}), 50)
    sp = timed(lambda: engine.select_model_file(FILES, HARDWARE, 4096), 15)
    record("select_model_file", "1 call, 4 candidates / 3 groups", py, sv, sp)

    # 3. Catalogue normalisation
    py = timed(lambda: normalize_model(PAYLOAD).to_dict(), 200)
    sv = timed(lambda: serve.call({"id": "b", "action": "normalize_model", "protocol_version": 2,
                                   "params": {"payload": PAYLOAD}}), 50)
    sp = timed(lambda: engine.normalize_model(PAYLOAD), 15)
    record("normalize_model", "1 payload, 5 siblings", py, sv, sp)

    # 4. Batch normalisation (20 payloads)
    py = timed(lambda: [normalize_model(item).to_dict() for item in PAYLOADS], 5)
    sv = timed(lambda: [serve.call({"id": "b", "action": "normalize_model", "protocol_version": 2,
                                    "params": {"payload": item}}) for item in PAYLOADS], 3)
    sp = None
    record("normalize_model×20", "20 payloads, 5 siblings each", py, sv, 0.0,
           "serve = 20 JSON-Lines requests on one process; spawn mode omitted (20 process launches)")

    # 5. SHA-256 of a 64 MiB file
    with tempfile.TemporaryDirectory(prefix="talven-bench-") as temp:
        temp_path = Path(temp)
        big = temp_path / "weights.bin"
        block = os.urandom(1024 * 1024)
        with big.open("wb") as handle:
            for _ in range(64):
                handle.write(block)

        def python_hash() -> None:
            digest = hashlib.sha256()
            with big.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            digest.hexdigest()

        py = timed(python_hash, 5)
        sv = timed(lambda: serve.call({"id": "b", "action": "hash_file", "protocol_version": 2,
                                       "params": {"path": str(big)}}), 5)
        sp = timed(lambda: engine.hash_file(big), 3)
        record("hash_file", "64 MiB file, SHA-256", py, sv, sp, "spawn includes process start + full read")

        # 6. Workspace index (400 files) and literal search
        workspace = temp_path / "ws"
        for folder in range(20):
            directory = workspace / "src" / f"pkg{folder:02d}"
            directory.mkdir(parents=True)
            for item in range(20):
                (directory / f"mod{item:02d}.py").write_text(
                    f"# module {folder}-{item}\n" + "value = 1\n" * 40 + ("needle_token = True\n" if item == 7 else ""),
                    encoding="utf-8",
                )
        (workspace / "node_modules").mkdir()
        for item in range(200):
            (workspace / "node_modules" / f"dep{item}.js").write_text("needle_token", encoding="utf-8")

        skip = {"node_modules", "data", "target", ".git", "__pycache__", "models", "build", "dist"}

        def python_index() -> list[str]:
            found = []
            for base, dirs, names in os.walk(workspace):
                dirs[:] = [name for name in dirs if name not in skip]
                for name in names:
                    path = Path(base) / name
                    found.append(str(path.relative_to(workspace)).replace("\\", "/"))
            return sorted(found)

        py = timed(python_index, 5)
        sv = timed(lambda: serve.call({"id": "b", "action": "workspace_index", "protocol_version": 2,
                                       "params": {"root": str(workspace)}}), 5)
        sp = timed(lambda: engine.workspace_index(workspace), 3)
        record("workspace_index", "400 source files + 200 skipped dependency files", py, sv, sp)

        def python_search() -> list[tuple[str, int]]:
            hits = []
            for base, dirs, names in os.walk(workspace):
                dirs[:] = [name for name in dirs if name not in skip]
                for name in names:
                    path = Path(base) / name
                    try:
                        text = path.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    for number, line in enumerate(text.splitlines(), 1):
                        if "needle_token" in line.lower():
                            hits.append((str(path.relative_to(workspace)), number))
            return hits

        py = timed(python_search, 5)
        sv = timed(lambda: serve.call({"id": "b", "action": "workspace_search", "protocol_version": 2,
                                       "params": {"root": str(workspace), "query": "needle_token"}}), 5)
        sp = timed(lambda: engine.workspace_search(workspace, "needle_token"), 3)
        record("workspace_search", "literal search over 400 files", py, sv, sp)

        # 7. Checkpoint save + load round trip
        checks = temp_path / "checkpoints"
        payload = {"task_id": "t-1", "steps": [{"index": i, "state": "done"} for i in range(40)]}

        def python_checkpoint() -> None:
            checks.mkdir(parents=True, exist_ok=True)
            target = checks / "active_run.json"
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(temp, target)
            json.loads(target.read_text(encoding="utf-8"))

        py = timed(python_checkpoint, 50)
        sv = timed(lambda: (
            serve.call({"id": "b", "action": "checkpoint_save", "protocol_version": 2,
                        "params": {"dir": str(checks), "name": "active_run", "payload": payload}}),
            serve.call({"id": "b", "action": "checkpoint_load", "protocol_version": 2,
                        "params": {"dir": str(checks), "name": "active_run"}}),
        ), 20)
        record("checkpoint save+load", "one JSON checkpoint (~3 KB)", py, sv, 0.0,
               "spawn mode omitted (two process launches per round trip)")

    serve.close()
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
