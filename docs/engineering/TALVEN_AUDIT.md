# Talven reliability, model-management, and UI audit

Date: 2026-12-14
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

## Verification

* Python: `python -m compileall -q src tests` — exit 0.
* Python tests: `QT_QPA_PLATFORM=offscreen python -m pytest -q` — 863 passed.
* New regression tests: `tests/unit/test_overhaul.py` — 26 passed.
* Rust: `cargo fmt --check` clean; `cargo test` — 4 passed.

The full-suite result is recorded in the commit message / pull request for this
change so the numbers below always match that revision.

## Known limits

* Model downloads require internet access and a registry that publishes GGUF
  metadata. Offline use works with models already placed in `models/`.
* Hardware detection reports what the OS exposes; a GPU without a usable
  runtime is reported as present but not usable, never as accelerated.
* Context sizes are estimates when the runtime does not expose its tokenizer.
  The estimator deliberately over-counts so a request is not silently rejected.
