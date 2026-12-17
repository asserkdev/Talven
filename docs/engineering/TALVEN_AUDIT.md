# Talven reliability, model-management, and UI audit

Date: 2026-12-14 (first audit); extended 2026-12-17 for the Section 19 overhaul
Branch: `overhaul/reliability-models-ui` (off `main` / `ccf7511`)
Scope: the desktop app in this repository (`src/`), the local Rust engine
(`talven-engine/`), and the tests under `tests/`.

This document records what was inspected, what was demonstrably broken, what
was changed, and how the changes were verified. It deliberately separates
observed evidence from intentions: a behaviour is only listed as working when
a test or an executed path exercised it.

## Method

* Confirmed the repository root and remote before editing; all work is on
  `main` on top of `ccf7511` (verified equal to `origin/main` at the start).
* Ran the existing suite headlessly
  (`QT_QPA_PLATFORM=offscreen python -m pytest -q`) and the Rust checks
  (`cargo fmt --check`, `cargo test`) to establish a baseline.
* Traced the UI → handler → service → runtime → persisted-state path for every
  repaired feature instead of testing helpers in isolation.
* Added regression tests for each repaired behaviour in
  `tests/unit/test_overhaul.py`.
* No user conversations, memories, settings, credentials, model files, or
  recovery state were deleted or migrated. New persistence is additive.

## Findings and repairs

### Agent tool execution

| Finding | Evidence | Repair |
| --- | --- | --- |
| `ask_user` returned a string and the run continued; the UI then started a fresh message instead of resuming the paused task. | `_t_ask_user` never interrupted the loop; GUI only prefilled the composer. | `src/core/interaction.py` defines one `AskUserNeeded` control-flow exception. The tool raises it, the agent persists the pending question (per conversation), the GUI shows the question and resumes with the answer plus the original request. |
| One optional tool failing to import prevented every later tool from registering. | `ToolRegistry` built tools in one loop with no per-tool isolation. | Registration is isolated per tool; failures are exposed via `registration_errors` and no longer hide healthy tools. |
| Transient-error retry applied to side-effecting tools (`write_file`, `terminal`, …), so one failure could be executed twice. | Registry retried any exception. | Retry is limited to read-only/idempotent tools and transient errors; side-effecting failures return `outcome: "unknown"` and are not retried. |
| Mode switching was advised in prose and “succeeded” without validation. | `request_mode_switch` did not validate modes. | Four real modes (Ask/Plan/Build/Review) are validated. Ask/Plan/Review apply immediately; Build is queued and requires explicit user approval in the GUI. |

### Memory and context

| Finding | Evidence | Repair |
| --- | --- | --- |
| Remembered facts were appended without deduplication and could include secrets or refusals. | Old helpers wrote raw text. | `src/core/memory_store.py` deduplicates normalised text, rejects credentials and explicit “do not remember” requests, and keeps the existing JSON list format (`text`, `kind`, `created`, `ts`) so installed data still loads. |
| Recall matched only exact case and returned inconsistent shapes. | Old recall path. | Recall is case-insensitive substring matching with the same result shape; forgetting supports query-based and explicit all-item removal. |
| Context fitting truncated by characters, often dropping the newest user request or the end of the system prompt. | `_fit_local_context` sliced text blindly. | `src/core/context_budget.py` fits by estimated tokens and preserves priority order: newest user request (always last), pinned facts, condensed system prompt (head + tail), then recent history. Omissions and shortening are reported in-band with a `CONTEXT NOTICE`. |

### Web search and autonomy

| Finding | Evidence | Repair |
| --- | --- | --- |
| DuckDuckGo search returned no real results; failures looked like empty result lists. | No HTML parsing; provider errors were swallowed. | `src/tools/web_search.py` parses the real HTML endpoint (title, URL, snippet), supports Brave/Tavily/Exa when keys are configured, paginates, caches, and returns an explicit error taxonomy (offline, timeout, blocked, quota, malformed, empty). |
| Unknown `source` values were silently accepted. | No validation. | `validate()` rejects unknown providers. |
| Sub-agent “tool calls” were matched by substring, executed tools that were merely mentioned, and the loop could `continue` forever. | Dead `continue` logic. | Structured JSON parsing (`{"tool": ..., "inputs": ...}` and `tool_calls` arrays), bounded execution, and no execution for prose mentions. |

### Local engine

| Finding | Evidence | Repair |
| --- | --- | --- |
| The runtime always launched with `--ctx-size 4096 --threads 8`, ignoring the selected model. | Hard-coded args in `lib.rs`. | `ModelRecord` now carries `context_size` and `threads`; the start path passes them (with safe floors) to the local runtime. |
| A model was reported ready as soon as TCP connected, even while weights were still loading. | TCP-only probe. | Readiness performs an HTTP `/health` request and accepts only a 2xx status. |
| Stopping a model ignored `taskkill` failures and claimed success. | Exit status discarded. | A failed stop keeps the prior state, records the error in `detail`, and returns an error response. |
| Catalogue writes were non-atomic and concurrent engine processes could overwrite each other. | Direct `fs::write`; one process per request. | Writes use a temp file plus rename with retry; mutating requests take a short-lived lock file with stale-lock recovery. |
| The Python client could hang on a long-lived child process. | Single `communicate` read. | Every read is bounded by a timeout in a helper thread; the child is terminated on timeout. Engine discovery checks `TALVEN_ENGINE_BINARY`, release, debug, and packaged paths. |

### Models: catalogue, download, activation

* `src/core/model_catalog.py` searches the Hugging Face Hub, reads GGUF file
  names, sizes, quantisations, shards, licence, and “uncensored” labels. A
  less-restrictive label is only shown when the publisher states it.
* `src/core/hardware.py` measures RAM, CPU, GPU and runtime backends; unknown
  values stay unknown instead of being guessed.
* `src/core/model_download.py` builds a disk-checked plan, downloads each GGUF
  (including shards) to `models/<publisher>/<repo>/`, resumes from a `.part`
  file, verifies SHA-256 when the registry publishes one, supports cancellation,
  and returns a specific failure code for every outcome.
* The Models page in `src/gui/main.py` now offers registry search, per-file
  size/quantisation metadata, download with a cancellable progress dialog, and
  “Use for coding”, which assigns the file to the engine's coding role and
  starts it.

### Chat and workspace UI

| Finding | Evidence | Repair |
| --- | --- | --- |
| Attachment names disappeared from the sent message because the composer was cleared before the snapshot. | `send_message` cleared first. | The attachment list is snapshotted before clearing and rendered in the transcript. |
| The chat scrolled to the bottom on every repaint, making it impossible to read history during a run. | `render_conversation` always scheduled a scroll. | Scrolling follows the bottom only when the view was already there (or after sending/opening a chat); streamed text also preserves the reader's position. |
| Build mode hid all streamed tokens, so long builds looked frozen. | `AIWorker` discarded tokens in Build mode. | Tokens stream in every mode; Build artefacts are still saved separately. |
| Mode switches applied by the agent were not reflected in the selector; Build escalation could happen without approval. | Result fields ignored. | Applied modes update the selector and agent; Build prompts for confirmation; a background chat's request is surfaced instead of applied silently. |
| Session state was global, so two chats could overwrite each other's task/partial response. | One state file. | `SessionState.for_conversation()` stores state per chat under `data/sessions/`, with atomic writes and error reporting. |
| Coach reviews were read-only; there was no way for the owner to accept, reject, or request changes. | No decision API. | `CoachReviewStore.annotate()` and `Coach.decide()` record a human decision and note without altering the deterministic verdict. The Workspace → Changes tab has Accept / Reject / Request changes actions. |

## Overhaul milestones (Section 19)

Work proceeded in committed, tested milestones on
`overhaul/reliability-models-ui`, each pushed with its remote SHA verified:

| Milestone | Commit | Scope |
| --- | --- | --- |
| B | `14ff43d` | Multi-source model catalogue (Hugging Face, Ollama library, ModelScope), host-aware GGUF fit selection, resumable downloads with SHA-256 verification, smoke-test activation, reconnect validation. |
| C | `e8c47fd` | Versioned five-mode prompt architecture (Ask/Plan/Build/Review/Uncensored) and verified downloadable output artifacts. |
| D | `b3d63a7` | Full-exit lifecycle: graceful-then-bounded stop of Talven-owned processes only, stale-lock/orphan recovery, exit choices for active work, opt-in tray/background behaviour defaulting off, tray menu, Windows exit smoke test. |
| E | (this change) | Complete UI replacement on the new shell/design system, motion and iconography, Settings rebuild, artifact preview actions, bounded activity indicator, Rust engine expansion (hashing/placement/fit/catalogue/workspace/journal/checkpoints), benchmarks and architecture docs. |

### Full-exit lifecycle (19.10)

* Default close saves the conversation, composer draft, and run state, then
  stops Talven-owned children, worker threads, owned browser sessions, and
  registered hotkeys, flushes logs, and exits; it never leaves hidden Python,
  Rust, engine, model server, tray, or orphan processes unless the user has
  explicitly enabled the opt-in settings.
* Ownership is verified before termination (recorded PID plus executable name);
  graceful stop is followed by a bounded wait and force-stop only for the exact
  verified PID. Nothing is killed by image name or broad pattern.
* `close_to_tray`, `tray_enabled`, and `keep_engine_running` all default to
  `False` and are presented in Settings with plain-language notes. The tray
  menu offers "Open Talven" and "Exit Talven".
* Startup runs stale-lock and orphan recovery against recorded state and
  reports what it found. Tests: `tests/unit/test_lifecycle_exit.py`,
  `tests/unit/test_quick_popup.py`, `scripts/windows_exit_smoke.py`.

### UI replacement (19.1–19.7, 19.12)

The old monolithic widget tree and styles were superseded by modules under
`src/gui/ui/`, built alongside the old UI, tested, and then cut over in
`src/gui/main.py` (which keeps the legacy attribute surface used by workers and
tests):

* `tokens.py` — design tokens (spacing, radii, type sizes, colours, focus
  rings) and generated stylesheets for both themes; no scattered hard-coded
  style strings in page code.
* `icons.py` + `assets/icons/` — 88 bundled Lucide SVG icons (ISC licence in
  `assets/icons/LICENSE-lucide.txt`) rendered offline as vector icons; no emoji
  UI icons; every control pairs an icon with an accessible name and tooltip.
* `motion.py` — shared motion durations/easings and guarded `QVariantAnimation`
  helper (`_run`), hover/press feedback, `LogoButton` click spin, `Spinner`,
  `LoadingIndicator`, toasts, panel fade/slide, sidebar width animation, with
  reduce-motion support and weak-reference/`sip.isdeleted` guards so animations
  cannot fire into deleted Qt objects. Python 6.11 aborts the process on
  unhandled exceptions in C++ virtual overrides, so animation callbacks swallow
  Qt `RuntimeError` during teardown.
* `shell.py` — single integrated collapsible sidebar (New Chat, primary nav,
  Work/AI/System/More groups, searchable recent conversations), simple top bar
  (logo/identity, section/project context, model status, contextual global
  controls), and a hidden-by-default resizable Inspector overlay parented to
  the window so opening it never squeezes the chat column. Sidebar collapse
  state persists in settings and never discards a draft or active chat.
* `composer.py` — compact floating auto-growing composer with attachment
  chips, Send/Stop, and compact mode/model/profile selectors; hosts the
  `LoadingIndicator` fed by real worker activity (`on_activity`/status updates)
  with truthful labels ("Thinking", "Searching", "Reading files", "Writing",
  "Testing", "Waiting for your input", "Finishing"), and stop visibility tied
  to actual running work.
* `pages.py` — eleven root pages with shared tokens but distinct layouts:
  Home, Chat, Tasks, Projects, Memory, Tools, Artifacts, Agents, Models,
  Health, Activity. Chat has a clean landing with greeting derived from the
  configured `display_name` plus the actual local time and actionable
  suggestion chips, shown only for a genuinely empty new chat. The Artifacts
  page has a searchable/filterable list with icons, readable names, size/date
  metadata and full-name tooltips; responsive navigation; Preview, Open, Copy,
  Save As, Download, Refresh; Save As writes only to the chosen destination
  (tested to not touch the project). The Models page is searchable/filterable
  with provider/fit/licence/quantisation/storage/status metadata and
  Download & Use; saved models show verify/remove states.
* `settings_dialog.py` — dedicated searchable, grouped, scrollable Settings
  screen (10 groups / 66 rows) with save state, Restore defaults, reset-to-
  defaults review, and all legacy fields retained. New controls:
  `display_name`, `reduce_motion`, `keep_engine_running`, `close_to_tray`,
  notify and hotkey controls; opt-ins default off. Search matches labels,
  notes, and hidden keywords and shows an empty state when nothing matches.
* Reduce Motion: `reduce_motion` setting disables non-essential movement
  (navigation/hero/hover/panel animations) and is also consulted when the
  Windows accessibility animation preference can be read; status is never
  conveyed by animation alone (text + icon accompany it).

Acceptance coverage lives in `tests/unit/test_new_ui_acceptance.py` (11 tests):
integrated sidebar/hidden inspector, collapse persistence with preserved
draft/active chat, overlay no-squeeze, greeting rules, all 11 page titles and
responsive widths (1366×768, 1600×900, 1920×1080) without horizontal overflow,
logo click spin + navigate Home under motion/reduced motion, bundled SVG/icon
checks with no emoji in nav controls, motion tokens/`Spinner`/reduce motion,
real generation-activity loading indicator statuses, artifact list
icons/metadata/tooltips/filter/responsive tabs/Save As isolation, and
Settings search/save/reset/defaults/new controls.

`scripts/windows_ui_smoke.py` builds the real `TalvenWindow` against an
isolated temp data folder, walks all 11 pages with `grab()` renders, exercises
sidebar collapse, inspector overlay, logo navigation, composer draft,
responsive resizes, and Settings search/reset, then exits cleanly.

### Rust engine expansion (19.9)

The Rust engine (`talven-engine/`) was expanded behind a versioned JSON-Lines
protocol (`protocol_version` 1 and 2, typed `params`, `timeout_ms`, explicit
`error_code`, `result` payload, `ping`/`capabilities`). New modules:

* `src/hash.rs` — streaming SHA-256 (Windows CNG/BCrypt with portable fallback),
  `hash_file`, `verify_and_place` (size + digest verification, atomic placement,
  explicit mismatch codes that never leave a final file), `atomic_write`.
* `src/fit.rs` — `estimate_fit` and `select_model_file` with exact numeric and
  tie-break parity to `src/core/model_fit.py`.
* `src/catalog.rs` — `normalize_model`, canonical keys, parameter inference,
  shard detection, provenance metadata, optional fit attachment; parity with
  `src/core/model_catalog.py`.
* `src/workspace.rs` — bounded, symlink-safe workspace indexing and literal
  text search with skip lists, extension filters, file/result/size ceilings.
* `src/journal.rs` — durable append+fsync JSONL event journal, partial-tail
  recovery via atomic rewrite, named atomic checkpoints, and a recovery report
  that lists valid/corrupt checkpoints and journal state without deleting user
  data.
* `lib.rs` / `main.rs` — tool actions never take the catalogue lock or rewrite
  model state; only the five state actions persist. Ownership-verified process
  supervision and stale-lock recovery from Milestone D remain intact.

End-to-end integration: `src/core/model_download.py::_finalize_download` verifies
and atomically places each completed `.part` through the Rust engine when the
binary is available, with the identical Python path as fallback
(`TALVEN_DISABLE_RUST_ENGINE=1` or unbuilt checkout). Contract tests in
`tests/unit/test_talven_engine_runtime.py` (14 tests) run the real binary and
compare outputs against the Python implementations, fault cases, workspace
bounds, journal/checkpoint recovery, protocol negotiation, state persistence,
and the download finalisation path.

Architecture, responsibility map, and protocol reference:
`docs/engineering/TALVEN_RUST_ARCHITECTURE.md`.
Benchmarks (same machine, Python baseline vs Rust `--serve` vs per-request
spawn): `docs/engineering/TALVEN_RUST_BENCHMARKS.md`. Headline results:
workspace indexing 7.6× faster in serve mode; 64 MiB SHA-256 94 ms vs 122 ms
(1.29×) using Windows CNG; sub-millisecond Python metadata functions remain
faster in-process than cross-process Rust, so they stay on the Python hot path
while parity is enforced by contract tests.

## Verification

### First audit (2026-12-14)

* Python: `python -m compileall -q src tests` — exit 0.
* Python tests: `QT_QPA_PLATFORM=offscreen python -m pytest -q` — 863 passed.
* New regression tests: `tests/unit/test_overhaul.py` — 26 passed.
* Rust: `cargo fmt --check` clean; `cargo test` — 4 passed.

### Section 19 overhaul (2026-12-17)

* `python -m compileall -q src tests scripts` — exit 0.
* `cargo fmt --manifest-path talven-engine/Cargo.toml --check` — exit 0.
* `cargo test --manifest-path talven-engine/Cargo.toml` — 27 passed
  (process supervision, catalogue round-trip/lock behaviour, endpoint
  readiness, CNG vs portable hashing, fit parity fixtures, catalogue
  normalisation, workspace bounds/search, journal recovery, checkpoints).
* `cargo build --release --manifest-path talven-engine/Cargo.toml` — success
  (release binary used by the contract tests and benchmark).
* `QT_QPA_PLATFORM=offscreen TALVEN_ENGINE_BINARY=<release binary> python -m pytest -q`
  — 958 passed (includes `test_new_ui_acceptance.py` 11 passed and
  `test_talven_engine_runtime.py` 14 passed; full-exit/lifecycle, quick popup,
  uncensored GUI, parallel chats, model GUI integration and user-fix suites
  all included).
* `python scripts/windows_exit_smoke.py` — passed (graceful exit, active work
  handling, owned-child shutdown, no leftover Talven processes).
* `python scripts/windows_ui_smoke.py` — passed (11 pages rendered, sidebar
  collapse, inspector overlay no-squeeze, logo home navigation, composer draft,
  1366×768/1600×900/1920×1080 renders, Settings search/reset/defaults).
* `python scripts/benchmark_engine.py` — results recorded in
  `docs/engineering/TALVEN_RUST_BENCHMARKS.md`.
* Leftover UI crash root cause documented: PyQt 6.11 aborts on unhandled
  Python exceptions in C++ virtual overrides; guarded animation callbacks and
  direct-method tests eliminated the crash (previously reproduced at
  `test_loading_indicator_tracks_real_generation_activity`).

## Known limits

* Model downloads require internet access and a registry that publishes GGUF
  metadata. Offline use works with models already placed in `models/`.
* Hardware detection reports what the OS exposes; a GPU without a usable
  runtime is reported as present but not usable, never as accelerated.
* Context sizes are estimates when the runtime does not expose its tokenizer.
  The estimator deliberately over-counts so a request is not silently rejected.
