# Talven Rust engine: architecture, contracts, and migration record

Date: 2026-12-17
Scope: `talven-engine/` (Rust), its Python client (`src/core/talven_engine.py`),
and the migrated call sites in `src/core/model_download.py`.

## Why a Rust engine at all

Talven's desktop app is Python + PyQt, and its agent/tool ecosystem stays
Python. The Rust binary (`talven-engine`) owns a small, local, auditable set of
runtime services where independent ownership, bounded resource use, and
crash-safe file/process handling matter more than Python ergonomics:

| Responsibility | Owner | Reason |
| --- | --- | --- |
| GUI, pages, settings, motion, chat rendering | Python / PyQt (`src/gui/`) | Qt and the UI ecosystem are Python-first; rewriting would add risk without reliability benefit. |
| Agent loop, tools, prompts, work modes, memory, projects | Python (`src/core/`, `src/tools/`) | Deeply integrated ecosystem; no measured bottleneck that justifies a port. |
| Local model process supervision (start/stop/health, ownership verification, graceful-then-force stop) | Rust (`talven-engine/src/lib.rs`) | Must outlive a single GUI request and never kill processes by image name; already owned by the engine since Milestone D. |
| Model catalogue persistence with cross-process locking and atomic replace | Rust (`EngineState::save`, `main.rs` lock) | Multiple short-lived engine processes can overlap; last-writer-wins was a real bug. |
| SHA-256 hashing, download verification, and atomic file placement | Rust (`src/hash.rs`) | Single implementation for size+digest checks and crash-safe placement; Windows CNG acceleration. |
| Hardware/model-fit estimation (`estimate_fit`, `select_model_file`) | Rust (`src/fit.rs`), parity with `src/core/model_fit.py` | Pure numeric logic with subtle tie-breaking; ideal for differential testing and future native reuse. |
| Registry payload normalisation (`normalize_model`, canonical keys, provenance) | Rust (`src/catalog.rs`), parity with `src/core/model_catalog.py` | Pure metadata transformation; canonical keys drive cross-registry de-duplication. |
| Workspace indexing and literal search | Rust (`src/workspace.rs`) | Bounded traversal and search without following symlinks; measured 7.6× faster indexing than the Python baseline. |
| Durable event journal, checkpoints, recovery reports | Rust (`src/journal.rs`) | Append+fsync, partial-tail trimming, atomic checkpoint writes; exposed for runtimes that need crash recovery. |
| Model HTTP I/O, streaming downloads, UI progress dialogs | Python (`src/core/model_download.py`, GUI) | `requests` streaming and Qt signals are already reliable and cancellable; Rust performs the final verification/placement step. |

The migration rule used throughout: a service is only claimed as migrated
when the desktop actually calls the Rust implementation on the real path **and**
a contract test runs the real binary against the Python baseline. Services
whose Rust implementation wins on paper but loses to the in-process Python
function at interactive sizes (fit/normalisation at sub-millisecond scale) stay
callable from Python but are not forced onto the GUI hot path; the benchmarks
below state this openly.

## Transport and protocol

* Transport: JSON Lines over stdio (`talven-engine --serve`), one response per
  request line, no TCP listener, no console window (`CREATE_NO_WINDOW`).
  One-shot mode (one request per process) is how the Python client currently
  calls it; `--serve` supports a persistent process for amortised use and is
  used by the benchmark harness.
* Protocol versions: `1` (implicit when `protocol_version` is omitted: four
  fields `id`, `action`, `models`, `model_id`) and `2` (current). Version 2
  adds optional `protocol_version`, `params` (typed object), and `timeout_ms`
  (advisory deadline). Requests with an unknown version return
  `ok: false`, `error_code: "unsupported_protocol"`. Version 1 requests remain
  fully supported and are exercised by tests.
* Responses always include `id`, `ok`, `event`, `state`, `error`, and
  `protocol_version`; `error_code` and `result` are omitted when absent.
  Errors use `event: "engine_error"` plus a stable `error_code`
  (`invalid_params`, `not_found`, `io_error`, `timeout`, `unsupported_protocol`,
  `malformed_response`, `size_mismatch`, `checksum_mismatch`, ...).
  `result` carries the success payload, or structured error details (for
  example the computed digest/size on a checksum mismatch).
* Cancellation/timeouts: every engine process is short-lived; the Python
  client enforces a wall-clock deadline in a helper thread and terminates only
  that child on expiry. Long-lived actions (`hash_file`) also accept
  `timeout_ms` and abort between bounded 512 KiB read blocks.
* Structured logs: `TALVEN_ENGINE_TRACE=1` (or any core action > 250 ms)
  emits one `talven-engine: action=... event=... ok=... elapsed_ms=...` line on
  stderr. `engine_error` / process lifecycle lines are written to
  `data/logs/<role>.log`.

## Actions

Core state/lifecycle actions (unchanged names): `status`, `health`, `models`,
`replace_models`, `start_model`, `stop_model`, `stop_all`,
`refresh_model_health`, `shutdown`.

Version 2 tool actions (pure functions, except journal/checkpoint writes;
they never touch the model catalogue or take its lock):

| Action | Parameters | Result / notes |
| --- | --- | --- |
| `ping` | – | engine name/version/protocol. |
| `capabilities` | – | protocol versions, full action list, feature flags. |
| `hash_file` | `path`, optional `timeout_ms` | `{path, sha256, size}`; error codes `not_found`, `io_error`, `timeout`. |
| `verify_and_place` | `source`, `target`, `expected_size?`, `expected_sha256?`, `place?`, `move_source?`, `remove_on_mismatch?`, `timeout_ms?` | Verifies then atomically places; mismatch leaves/removes the partial per flag and never creates the final file. |
| `atomic_write` | `path`, `data` (UTF-8 string) | Temp file in the same folder, flush, atomic retry rename. |
| `estimate_fit` | `files`, `hardware`, `context_size?` | Full fit report, field-for-field parity with `src.core.model_fit.estimate_fit`. |
| `select_model_file` | `files`, `hardware`, `context_size?`, `preferred_quant?`, `allow_low_memory?` | One quantisation group (all shards), parity with Python tie-breaking; `null` when no GGUF candidate. |
| `normalize_model` | `payload`, `with_files?`, `with_fit?`, `hardware?` | Summary dict parity with `ModelSummary.to_dict()`; optional fit attachment; `malformed_response` when `id` is missing. |
| `workspace_index` | `root`, `max_files?`, `max_depth?`, `extensions?`, `max_file_bytes?` | Bounded, deterministic file list; skips VCS/dependency/build/model/data folders and symlinks. |
| `workspace_search` | `root`, `query`, `case_sensitive?`, `extensions?`, `max_results?`, ... | Literal substring matches with 1-based line/column and preview; binary/oversized files skipped; `truncated` flag. |
| `journal_append` | `path`, `events` or `event` | Append JSON lines, `sync_data` before returning. |
| `journal_read` | `path`, `offset?`, `limit?`, `missing_ok?` | Valid events, `corrupt_lines`, `truncated`; never fails on a partial trailing line. |
| `journal_recover` | `path` | Drops unparseable/partial lines via atomic rewrite; reports kept/removed. |
| `checkpoint_save` / `checkpoint_load` | `dir`, `name`, `payload?` | Simple identifier names only; atomic write; `not_found` / `corrupt_checkpoint`. |
| `recovery_report` | `dir`, `journal?` | Lists checkpoints (valid/corrupt/temp leftovers), counts corrupt ones, and flags journal recovery need. |

Only `replace_models`, `start_model`, `stop_model`, `stop_all`, and
`refresh_model_health` take the catalogue lock and persist state
(`STATE_ACTIONS` in `main.rs`); tool actions must not contend on or rewrite
model state.

## Bounds and safety properties

* Workspace traversal: default 5,000 files (hard 50,000), depth 8 (hard 32),
  file read cap 2 MiB (hard 16 MiB), results cap 200 (hard 2,000), query cap
  256 characters; symlinks are never followed; skipped directories include
  `.git`, `node_modules`, `.venv`, `target`, `dist`, `build`, `data`, `models`.
* File placement: temp file in destination folder, flush, rename with retry for
  Windows holding locks; cross-volume placement copies to a sibling temp then
  renames; verification happens before any destination is touched.
* Hashing: portable SHA-256 fallback plus Windows CNG (`bcrypt.dll`) streamed
  in 512 KiB blocks with a per-block deadline; tests compare both hashers.
* Journal: append-only JSONL, `sync_data` per call; recovery only removes
  unparseable lines and never reorders valid events. Concurrency assumption is
  a single writer (the desktop runtime); multi-writer coordination is not
  claimed.

## Python client surface (`src/core/talven_engine.py`)

`TalvenEngineClient` keeps existing methods (`status`, `replace_models`,
`start_model`, `stop_model`, `refresh_model_health`, `stop_all`) and adds typed
helpers mirroring the actions above. All failures return a structured dict
(`ok: False`, `event`, `error`, optional `error_code`) and never raise into the
GUI.

End-to-end integration landed in this stage:

* `src/core/model_download.py::_finalize_download` calls
  `verify_and_place` (size + SHA-256 + atomic placement) for every completed
  download when the engine binary is present. If the binary is missing or
  `TALVEN_DISABLE_RUST_ENGINE=1`, the original Python path runs unchanged.
  Checksum/size mismatches map to the same `DownloadError` codes as before
  (`checksum_mismatch`, `incomplete`) and remove the partial.
* Agent/tool loop, prompts, memory, projects, and GUI remain Python by design
  (see responsibility map).

## Storage compatibility

* `data/talven_models.json` schema is unchanged; new fields are additive with
  serde defaults.
* Checkpoints and the event journal are new files under caller-chosen folders;
  existing `src/core/task_checkpoint.py` data is untouched.
* No user conversations, model files, settings, or credentials are migrated or
  modified by the Rust engine.

## Known limits

* Interactive metadata calls (`estimate_fit`, `normalize_model`) are faster
  in-process in Python than as one-process-per-request engine calls; the GUI
  keeps using the Python implementations (held to parity by contract tests).
  A persistent engine process or PyO3 binding would be the next step if these
  ever become hot paths.
* `workspace_search` is a literal substring search without an index; its
  performance is at parity with a simple Python walk in the benchmark and its
  value today is bounded safety, not raw speed.
* Rust `hash_file` relies on Windows CNG for speed; the portable fallback is
  correct but slower than OpenSSL-backed `hashlib` (measured 10.9 s vs 0.11 s
  for 64 MiB in the debug build), which is why Windows is the supported target.
* The engine does not implement HTTP downloads or streaming progress; Python
  owns network I/O and passes the verified `.part` file to the engine.
