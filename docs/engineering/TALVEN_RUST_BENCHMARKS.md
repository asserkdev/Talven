# Talven Rust engine benchmarks

Date: 2026-12-17
Machine: Windows 11 (10.0.26300), AMD64, Python 3.12.10, release build
(`cargo build --release --manifest-path talven-engine/Cargo.toml`).
Script: `python scripts/benchmark_engine.py` (median wall-clock milliseconds;
inputs are identical for both sides; fixtures live in the script).

Two engine modes are measured next to the Python baseline:

* **serve** — one persistent `talven-engine --serve` process handling JSON
  Lines requests (amortised work).
* **spawn** — one engine process per request (what the desktop client does
  today; includes OS process creation and JSON-Lines startup).

| Benchmark | Workload | Python (ms) | Rust `--serve` (ms) | Rust per-request spawn (ms) | Serve vs Python |
| --- | --- | ---: | ---: | ---: | ---: |
| `estimate_fit` | 1 call, 4 candidate files | 0.027 | 0.480 | 42.209 | 0.06× |
| `select_model_file` | 1 call, 4 candidates / 3 groups | 0.170 | 0.694 | 41.993 | 0.25× |
| `normalize_model` | 1 payload, 5 siblings | 0.157 | 0.805 | 43.528 | 0.19× |
| `normalize_model` ×20 | 20 payloads, 5 siblings each | 2.655 | 14.980 | – | 0.18× |
| `hash_file` | 64 MiB file, SHA-256 | 121.744 | 94.314 | 139.839 | 1.29× |
| `workspace_index` | 400 source files + 200 skipped dependency files | 61.024 | 8.042 | 50.310 | 7.59× |
| `workspace_search` | literal search over 400 files | 154.982 | 164.054 | 210.024 | 0.94× |
| checkpoint save + load | one JSON checkpoint (~3 KB) | 4.259 | 5.890 | – | 0.72× |

## Interpretation

* **Hashing wins once CNG is used.** The first measured build used only the
  portable Rust SHA-256: 64 MiB took ~10.9 s in the debug build versus 0.11 s
  for OpenSSL-backed `hashlib`. Switching Windows builds to CNG (`bcrypt.dll`)
  brought the release engine to 94 ms — faster than the Python baseline even
  with JSON Lines overhead. This is why download finalisation in
  `model_download._finalize_download` calls the engine.
* **Workspace indexing is the clear structural win** (7.6× in `serve` mode):
  skipping dependency/build/model trees and avoiding Python path objects pays
  off, though per-request spawn erases most of the gain today.
* **Small metadata functions are not service-worthy at interactive sizes.**
  Python's `estimate_fit`/`normalize_model` run in 0.03–0.2 ms in-process;
  the same call over stdio costs 0.5–0.8 ms in `serve` mode and ~42 ms with
  per-request spawn. They remain in Rust for parity/future embedding but the
  GUI hot path stays Python, and contract tests keep outputs identical.
* **Literal search** is roughly at parity with a simple Python walk: Rust wins
  nothing without an index; the engine's value here is traversal bounds and
  symlink safety.
* **Checkpoints** are a wash at 3 KB; atomic writes and fsync semantics are the
  reason the engine owns them, not throughput.

## Reproducing

```
cargo build --release --manifest-path talven-engine/Cargo.toml
set TALVEN_ENGINE_BINARY=%CD%\talven-engine\target\release\talven-engine.exe
python scripts/benchmark_engine.py --json bench.json
```

Numbers vary with CPU load, antivirus scanning, and disk cache state; re-run
on the target machine before making decisions from small deltas. No user data
or model files are read: fixtures and the 64 MiB hash file are generated in a
temporary directory and removed.
