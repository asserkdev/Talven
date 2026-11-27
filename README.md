# ForgeAI

A local-first **autonomous AI platform** that runs entirely on your machine.

ForgeAI connects to a locally running llama.cpp server and provides a desktop
command center for working with software projects using AI assistance: planning,
memory management, task execution, tool usage, automation, file operations,
development assistance, workflow orchestration, and application integration.

ForgeAI is **not a chatbot application**. Chat is one interaction method among
many — the interface is closer to an AI command center than a chat app.

---

## Contents

- [Core philosophy](#core-philosophy)
- [What ForgeAI gives you](#what-forgeai-gives-you)
- [UI pages](#ui-pages) · [Page-by-page guide](#page-by-page-guide)
- [Architecture](#architecture)
- [Agent tools](#agent-tools-what-the-ai-can-call) · [Desktop operator actions](#desktop-operator-actions) · [Blender skills](#blender-skills)
- [Device interaction](#device-interaction-professional-boundaries)
- [Autonomy, limits, and control](#autonomy-limits-and-control) · [Run lifecycle](#autonomous-run-lifecycle) · [Chores](#chores--reflection) · [Voice](#voice)
- [Work modes & Elite](#work-modes--elite) · [Developer reports](#developer-reports)
- [Requirements & setup](#requirements--setup)
- [Settings reference](#settings-reference) · [Settings tab by tab](#settings-tab-by-tab)
- [Data files](#data-files-data) · [Project structure](#project-structure)
- [Shortcuts](#shortcuts) · [Testing](#testing)
- [Troubleshooting](#troubleshooting) · [FAQ](#faq)

---

## Core philosophy

- ForgeAI contains **no hardcoded knowledge** about any specific user, company,
  project, codebase, or workflow.
- It operates as a **general-purpose agent** that adapts to any project through
  memory, observation, tool usage, and learned context.
- All project-specific information lives only in memory systems, databases,
  user-provided data, or external files — never in system logic.
- Reliability before intelligence. Task completion before conversation.
  Verification before completion. Recovery before failure.

---

## What ForgeAI gives you

- An **autonomous agent** that plans with tools, writes and verifies code, runs
  tests, and repairs its own work — in Ask, Plan, Build, and Review modes
- A **command-center UI** with 11 live pages: Home, Chat, Tasks, Projects,
  Memory, Tools, Artifacts, Agents, Models, Health, Activity
- **Project-aware context retrieval** (your code, not random internet data)
- **Persistent memory**, tasks, goals, conversations, workflows, and learned
  Python/Blender automation patterns
- **Desktop automation**: operate Blender, Chrome/Edge, or any Windows app
- **Self-healing**: crash guard, server auto-restart, checkpoints, rollback,
  and resume-interrupted-work flows
- A clean, customizable UI (Obsidian / Graphite / Midnight / Light)

---

## UI pages

Navigation order (also `Ctrl+1` … `Ctrl+4` for the first four):

| # | Page | Purpose |
|---|---|---|
| 0 | **Home** (Command Center) | System health score, running tasks, active model, alerts, engine/project/conversation/memory cards, recent activity, recent outputs. Answers "what is ForgeAI doing right now?" in seconds. No marketing hero. |
| 1 | **Chat** | Conversation with model indicator, project/mode/memory context line, task-creation shortcut (`+ Task`), attachment chips with per-file ✕, copy/export/rename/delete, bulk delete-all with count, streaming with jump-to-latest. |
| 2 | **Tasks** | Task center: inline creation, Running / Queued / Completed / Failed groups, goal cards with nested sub-goals and progress, text + status filters, per-task Inspect dialog (fields, steps, subtasks, execution history). |
| 3 | **Projects** | Project registry cards (files, active tasks, related memories, last activity, Open button) + detail tabs: Overview, Files (explorer + preview), Tasks, Memories, Outputs, Activity. |
| 4 | **Memory** | The brain: 7 categories (Knowledge, Workflows, Users, Preferences, Projects, Tools, Learned Behaviors), search, statistics, timestamps, filtered delete. |
| 5 | **Tools** | Tool grid with permission filter, search, live health (success %, runs, last-used time, last error) and per-tool Diagnose. |
| 6 | **Artifacts** | Files, images, code, reports, assets, logs, exports — with type filter, search, creation date, source-task lookup, and full preview. Operational tabs (Terminal, Tests, Desktop operator, Project brief, …) live below. |
| 7 | **Agents** | Internal systems status: Planner, Executor, Auditor, Memory Manager, Tool Manager, Recovery Manager — each with current task, health, and live details. Built for future multi-agent fleets. |
| 8 | **Models** | Loaded vs active language models (live from the server), endpoint/ctx/thread info, plus Image / Voice / Specialized categories for future providers. |
| 9 | **Health** | Diagnostics dashboard: overall score, per-check results, crash statistics, performance medians, memory/tool/database/dependency health, warnings, recommendations. |
| 10 | **Activity** | Categorized event log (Tasks, Tools, Memory, System, Errors, Warnings, Models, Projects) with search and one-click export. |
| — | **Settings** (dialog, `Ctrl+,`) | 10 tabs: General, Appearance, Chat, AI, Media, Memory, Projects, Tools, Shortcuts, Advanced. |

The composer is a 3-row layout: attachment chips (each with its own ✕,
hidden when empty), input + send side by side, and a toolbar with a single
📎 Attach button (Files… / Folder… menu), Dev toggle, work-mode selector,
and ■ Stop. No more button columns.

Every page refreshes its live data when opened. No page is ever dead: empty
states always offer the next action (create task/project/memory, configure
tools, build the first artifact).

---

## Page-by-page guide

### Home — Command Center
Eight live stat cards: **System Health** (audit score + top issue named
directly on the card), **Running Tasks**, **Active Model**, **Alerts**
(critical count), AI Engine, Project, Conversations, Memory. Below: **Recent
activity** (last 8 events) and **Recent outputs** (latest artifacts) side by
side. Header actions: **+ New task** (jumps to Tasks and focuses the title
box), **+ New chat**, **Open project**. This page answers "what is ForgeAI
doing right now?" in under five seconds.

### Chat
Three columns: sidebar, conversation list, conversation panel. The panel
header holds the title, a **model indicator** (`model: <name> (Ready)`), a
**+ Task** shortcut (turns the composer text — or the last user message —
into a tracked task), Copy / Export / Rename / Delete / 🗗 pop-out.
Underneath: a context line (project • mode • memory count • tool count).
The conversation list shows a **count**, a 🗑 bulk-delete button, search,
and a **● marker** on every generating chat. Responses render as rich
content: highlighted code boxes, tables, checkboxes, blockquotes, `$`
command blocks, inline code chips. Composer: attachment chips with ✕ →
input + send → toolbar (📎 Attach menu, 📷 capture, Dev toggle, mode
selector, ■ Stop which only appears while generating). Jump-to-latest
button appears when scrolled up. Any chat can **pop out** into its own live
window for second-monitor work.

### Tasks
Inline creation row (title + description + priority 1–5). Filters: status
(All/Running/Queued/Completed/Failed) + text search + live count. Active
mission **goal cards** with progress % and nested sub-goals on top, then
grouped task cards showing status badge, priority stars, step progress,
start time, duration, linked chat, and result snippets. **Inspect** opens the
full record: all fields, steps with completion marks, linked subtasks, and
recent execution history. **Chores…** button opens the scheduler.

### Projects
A registry of every opened project (`data/projects.json`): cards with file
count, workspace task activity, related-memory count, last-activity stamp,
and Open buttons (current project marked ●). Detail tabs for the current
project: **Overview** (profile: languages, framework, test/lint commands),
**Files** (explorer tree honoring Hide-technical + depth settings, with code
preview), **Tasks**, **Memories**, **Outputs**, **Activity** — all filtered
to the project.

### Memory
Statistics line (total + per-category counts), category filter (All,
Knowledge, Workflows, Users, Preferences, Projects, Tools, Learned
Behaviors), full-text search, timestamped entries with category tags,
**+ Add memory**, **+ Learn URL** (fetch → summarize → Knowledge memory),
filtered delete, Refresh.

### Tools
Summary line (available/total, session runs, failures). Permission filter
(All/read/write/execute/control) + search. Every card: name, ON/OFF badge,
description, health (success %, run count, last-used time, last error) and a
**Diagnose** button reporting availability, permission, and error detail.

### Artifacts
Type filter (All/Code/Images/Docs/Data/Other), search, shown/total count.
Splitter: artifact list (newest first) + preview pane with path, character
count, **modification date and source-task lookup** from change history,
Copy-complete-file and Refresh actions. The Artifacts tab is first; the
operational tabs stay below: Project, Project brief, Plan & recovery
(checkpoints + resume), Changes (review + rollback), Terminal (command box,
quick actions, history), Tests & release, Project health, Project brain,
Desktop operator, Research, Media (image generation), Preview (localhost
launcher), Playbooks, Mission board, Audit timeline.

### Agents
Six internal systems — Planner, Executor, Auditor, Memory Manager, Tool
Manager, Recovery Manager — each with READY/WAITING status, description,
current task (including live multi-run operations), and live details
(memory counts, tool availability, resumable checkpoints, health score).
**Reflect now** button triggers one-pass learning.

### Models
Language models section: **Active** vs **Loaded** badges from the live
`/v1/models` endpoint, with endpoint/ctx/thread details on the active one.
Configured cloud/image providers appear under their future categories
(Image / Voice / Specialized models), which are explicit placeholders for
coming providers.

### Health
Overall score card, per-check pass list, crash statistics (event count +
tail), performance medians from checkpoint timings, memory / tool / database
/ dependency sections, warnings split by severity, and recommendations.
**Re-run audit** bypasses the 60s cache.

### Activity
Nine category filters (All, Tasks, Tools, Memory, System, Errors, Warnings,
Models, Projects) in a sidebar, live search, shown-count, and **Export log**
to a `.log` file. The log keeps the last 300 events in memory.

### Settings
Ten tabs (General, Appearance, Chat, AI, Media, Memory, Projects, Tools,
Shortcuts, Advanced) — every control is documented under
[Settings tab by tab](#settings-tab-by-tab).

---

## Architecture

```
GUI (PyQt6, src/gui/main.py)
├── ForgeAIWindow          — 11 pages, command-center refresh hooks
├── ServerWorker           — starts llama-server in background, auto-retries
├── AIWorker               — runs agent turns off the UI thread
├── MessageCard/TaskRunCard— streaming cards with viewport-correct rendering
└── SettingsDialog         — 10-tab settings editor

Agent (src/core/agent.py)
├── Planner                — LLM tool selector with instant regex fast path
├── TaskPlanner            — detailed LLM-to-JSON planner with fallback
├── Executor               — XML artifact actions → files/commands (backed up)
├── Mission loop           — persistent goals, decomposition, LLM verdicts,
│                            validation gate before COMPLETE
├── Validation             — outputs/commands/results verified pre-completion
├── Workflow engine        — proven tool chains suggested before planning
├── ChangeSet              — task-scoped diff capture + rollback
├── Checkpoints/Session    — crash-resume state for every run
└── ToolRegistry           — sandboxed execution + per-tool health tracking

Autonomous systems (src/core/)
├── startup                — dependency graph, load order, waits, startup report
├── recovery               — error categories, crash log, snapshots, restarts
├── audit                  — 9-check self-audit → 0–100 score + recommendations
├── task_decomposition     — goals → ordered verifiable subtasks + progress
├── workflow               — chain recording, suggestion, success rates
├── validation             — verify-before-complete gate
├── filesafety             — versioned backups, write verification, rollback
├── script_patterns        — learned reusable Python automation
├── blender_skills         — 8 parameterized bpy skills (import/export, scene,
│                            objects, materials, geometry, optimize, environment)
├── developer              — 8 structured report commands (see below)
├── knowledge_base         — general coding-standards retrieval
├── project_profiler/brain/brief/health — project observation (never assumptions)
├── working_memory         — per-task scratchpad injected into prompts
└── capabilities           — action safety policies

Tools (src/tools/): read/write/create/list files, terminal (allow-listed, no
shell — now including docker, kubectl, terraform with destructive-sequence
blocks), test_runner, linter, git (bounded, pager-free), web_search,
image_generate, desktop_operator (Windows apps, CDP browsers, Blender,
clipboard), system (sysinfo, processes, guarded terminate, notify).

LLM (src/llm/): LocalLLMProvider (pooled HTTP, session reuse),
OpenAICompatibleProvider (full chat/stream/ping interface),
CloudLLMProvider (OpenAI/Anthropic fallback when local is offline),
LocalServerManager (starts/stops llama-server, health-gated).

Search/Indexing: text_search (exclusions, binary skip, size cap),
semantic + embedding search, FileIndexer (relative-path ignore rules),
FileWatcher (precise dot-dir pruning), file_processor (256KB index cap).
```

---

## Agent tools (what the AI can call)

### Registry tools (`src/tools/`)

| Tool | Input | What it does |
|---|---|---|
| `read_file` | `{path, offset? (1-based), limit? (0=all≤2000)}` | Reads project files, paged; reports total lines + truncation |
| `write_file` | `{path, content}` | Overwrites/creates; **versioned backup taken first** |
| `create_file` | `{path, content}` | Creates only — refuses to overwrite |
| `edit_file` | `{path, old_string, new_string, replace_all?}` | Surgical replacement; ambiguous matches refused with counts |
| `list_files` | `{path}` | Project tree listing honoring exclusions |
| `terminal` | `{command}` / `{commands[], timeout?, stop_on_error?}` / `{background}` / `{poll/output/stop_job: id}` / `{shell, command}` / `{shells}` / `{close_shell}` | 30+ allow-listed CLIs (python, pytest, git, gh, npm/node, go, cargo, dotnet, java, ruby, docker, kubectl, terraform…), no shell, destructive sequences blocked, background jobs + persistent stateful shells |
| `test_runner` | `{command?}` (default `python -m pytest`) | Test runs via the terminal |
| `linter` | `{command?}` (default `python -m compileall .`) | Syntax checks via the terminal |
| `git` | `{action: status\|diff\|log}` | Read-only, bounded (`--max-count=30`), pager-free, never runs outside a project dir |
| `search` / `web_search` | `{query, source?: auto\|wikipedia\|web}` | Project text search (binaries skipped) / Wikipedia + DuckDuckGo with HTML fallback |
| `image_generate` | `{prompt, preset?: icon\|hero\|social\|sprite\|texture, provider?}` | Saves to `assets/generated/`; requires a configured provider, never phones home otherwise |
| `desktop_operator` | `{action, …}` (see [catalog](#desktop-operator-actions)) | Windows apps, CDP browsers, Blender, clipboard |
| `system` | `{action: sysinfo\|processes\|process_info\|terminate\|notify, …}` | OS/CPU/RAM/disk/host/IP, top processes, guarded PID terminate, attention beep + receipt |

### Built-in tools (agent core)

| Tool | Input | Notes |
|---|---|---|
| `remember` / `recall` / `forget` | `{text, kind?}` / `{query}` / `{query\|all}` | Gated by `memory_enabled`; kinds feed Memory categories |
| `learn_url` | `{url}` | Fetch → summarize → Knowledge memory (extract fallback, no LLM needed) |
| `status` | `{}` | Live self-report: phase, iteration, elapsed, mission, tools/files |
| `ask_user` | `{question, options[]?}` | Pauses the run; UI asks and auto-resumes with the answer |
| `decide` | `{decision, options_considered[]?, reason?}` | Explicit reasoning record → `decisions.json` + working memory |
| `developer` | `{command}` | 8 structured reports (below) |
| `run_python` | `{code, timeout? 1–300}` | Project-scoped; successes learned as script patterns (8k output cap) |
| `calculate` / `get_time` | `{expression}` / `{}` | Sandboxed math; clock |
| `search_files` / `diff_file` / `read_url` / `summarize` | various | Capped project search; unified diffs; URL fetch; ≤500-token summaries |
| `project_profile` / `project_health` / `release_check` | `{}` | Stack/commands detection; evidence test-lint-build score; ship gate |
| `review_changes` / `rollback_changes` | `{}` / `{paths?}` | Task diff review; snapshot restore |
| `self_edit` | `{path, content}` | Audited self-repair inside `src/`, `tests/`, `scripts/`, `README.md`, `requirements.txt` |
| `sub_agents` | `{tasks: [{goal, tools?}]}` | Parallel focused workers |
| `find_definition` / `find_usages` / `get_file_structure` | `{symbol, file?}` / `{symbol}` / `{path}` | AST code intelligence (direct methods only, async-aware) |
| `query_knowledge` | `{topic}` | Top-2 coding standards, capped snippets |
| `create_task` / `update_task` / `complete_task` | `{title, description?, …}` / `{id, …}` / `{id, result?}` | Durable task tracking |
| `create_goal` | `{title, description}` | Mission goals with auto-decomposition |
| `create_skill` / `edit_skill` / `use_skill` | `{name, description, code}` / … / `{name, inputs?}` | Sandboxed subprocess skills |
| `list_tasks` / `list_goals` / `list_skills` | `{}` | Agent-facing listings |
| `git_commit` / `git_branch` / `git_push` / `github_create_repo` / `github_create_pr` | various (token via `GITHUB_TOKEN`) | Write-side gitHub workflows |
| `hash_password` / `verify_password` / `generate_secret` / `generate_jwt` / `check_vulnerabilities` | various | bcrypt (pbkdf2 fallback), JWT, secret + static security scan |

Work modes gate side effects: Ask / Plan / Review are read-only
(`terminate` stays Build-only everywhere). Read-only tools run in
parallel; writes, commands, and git stay sequential.

---

## Device interaction (professional boundaries)

- **Apps & windows**: discover, launch, focus, move, resize, click, type,
  hotkeys, per-window screenshots, clipboard, wait-for-window.
- **Browsers**: full CDP control (navigate, JS evaluate, click, type,
  screenshot, tabs, history) with stale-profile cleanup.
- **Blender**: 8 validated skills + arbitrary scripts, background/foreground.
- **Machine**: OS/CPU/RAM/disk/hostname/IP, process list inspection,
  guarded termination (system PIDs and critical Windows processes refused,
  exact PID required), user notifications.
- **Terminal**: 30+ dev CLIs including docker/kubectl/terraform; destructive
  sequences blocked (`rm -rf`-class, `push --force`, `docker prune`,
  `kubectl delete`, `terraform destroy`, publishes).
- **Background jobs**: `terminal` accepts `{background: cmd}` for detached
  long runs (servers, watchers, suites) with `{poll/output/stop_job: id}`
  across turns; quoted args (`python -c "..."`) parse correctly.
- **Always refused**: terminals-as-windows, credential prompts, security apps.
  Filesystem writes are project-jailed with automatic versioned backups.

### Desktop operator actions

Discovery: `list_windows` (single enumeration: handle, title, process,
bounds), `list_apps` (Start Menu + registry + PATH), `window_info`.
Launch: `launch` by `app_name` or explicit `app_path` (.exe/.lnk/.bat —
validated, blocked names refused). Management: `focus`, `maximize`,
`minimize`, `restore`, `close_window`, `move_window`, `resize_window`.
Input: `click`, `double_click`, `drag`, `scroll`, `type_text` (Unicode),
`press_key` (letters, digits, F1–F12, navigation keys), `hotkey`
(ctrl/shift/alt/win + one key). Capture: `screenshot` — with a window
title, or with no title to capture the **foreground window**; PrintWindow
first (works occluded), labeled fullscreen fallback, saved to
`data/desktop_captures/`. Utilities: `clipboard_get`/`clipboard_set`
(pywin32 + 64-bit-safe ctypes fallback with proper GlobalLock), `wait`
(seconds or wait-for-window with timeout).

Browsers (Chrome/Edge over DevTools): `browser_launch` (own profile dir,
stale-profile pruning, failure cleanup), `browser_navigate`,
`browser_title`, `browser_evaluate` (arbitrary JS), `browser_click`,
`browser_type` (CSS selectors), `browser_screenshot`, `browser_back`,
`browser_forward`, `browser_reload`, `browser_tabs`, `browser_close_tab`.

Blender: `find_blender` (PATH + Program Files, newest version),
`run_blender_script` with inline `code` or `script_path`, background
(`--background`) or foreground, configurable timeout, temp-file cleanup.

Key rules the model must follow: inspect `list_windows` first, target
exactly one returned title, one window per action.

### Blender skills

Eight parameterized, validated skills in `src/core/blender_skills.py`
(rendered to plain `bpy`, typo'd placeholders rejected loudly):
`analyze_scene` (objects/meshes/materials/render engine as JSON),
`create_object` (cube/sphere/cylinder/cone/plane/torus + name/location/scale),
`assign_material` (Principled BSDF create-or-reuse + assign),
`import_asset` / `export_asset` (obj/fbx/gltf/stl, selection-aware),
`process_geometry` (subsurf/decimate/mirror/shade-smooth/apply-transforms),
`optimize_asset` (decimate + polygon-count report),
`generate_environment` (ground, sun, camera-ready world). Register more at
runtime with `register(name, skill)`.

---

## Autonomy, limits, and control

- **Parallel chats**: each conversation runs on its own isolated agent and
  worker — start a run, switch chats, start another; generating chats show
  ● in the chat list, finish with a toast + sound when in the background,
  and replies can never land in the wrong chat. Deleting a running chat
  stops its worker and discards only its own reply. Bulk delete (🗑) with
  optional confirmation lives in the Chat header. Any chat pops out into
  its own live window (🗗) for second-monitor work.
- **Chores**: scheduled (every N minutes) and file-triggered autonomous
  work managed from Tasks → Chores…, running into visible service
  conversations, skipping while the previous run is still going — plus a
  one-click nightly **reflection** that stores lessons as Learned Behaviors.
- **Voice**: per-message 🔊 read-aloud and auto-read toggle, straight
  through built-in Windows speech, no downloads.
- **Stop is real**: the ■ button cancels mid-token via a cooperative flag;
  partial work is saved and reported, never discarded silently. The button
  only appears while the visible chat is generating.
- **Parallel chats**: each conversation runs on its own isolated agent and
  worker — start a run, switch chats, start another; generating chats show
  ● in the chat list, finish with a toast + sound when in the background,
  and replies can never land in the wrong chat. Deleting a running chat
  stops its worker and discards only its own reply.
- **Mission budget**: 5h default (`FORGEAI_RUN_BUDGET_SECONDS`), plus
  `FORGEAI_MAX_ITERATIONS`, `FORGEAI_MAX_CODE_ITERATIONS`,
  `FORGEAI_MAX_CONTINUATIONS`, `FORGEAI_STALL_LIMIT`,
  `FORGEAI_LLM_RETRY_ATTEMPTS`, `FORGEAI_SAFE_CODE_TOKENS`,
  `FORGEAI_TEMPERATURE`, `FORGEAI_MAX_TOKENS` overrides.
- **Cloud fallback**: configure Settings → AI → Cloud Fallback and the app
  keeps working through OpenAI/Anthropic when local is offline, then
  switches back automatically when the local server recovers.
- **Validation gate**: outputs, commands, and results are verified before
  anything is marked complete; false COMPLETE verdicts loop back with gaps.
- **Crash guard**: slot exceptions are logged to `data/crash.log`, never
  abort the app; server auto-restart with retries + heartbeat.
- **Restart survival**: clean-shutdown flag (`data/session.flag`), full state
  persisted on close, and a startup briefing that reports unclean shutdowns
  plus every interrupted checkpoint/session/goal with where to resume it.
- **Live run indicator**: the activity readout shows the current phase with
  elapsed seconds while a run is active, backed by the agent's own operation
  tracking (also readable via the `status` tool).
- **Rich chat rendering**: highlighted code boxes (unclosed fences still box
  correctly), numbered lists, checkboxes, blockquotes, tables, `$` command
  blocks, inline code chips, headers — verified by render tests.

---

## Autonomous run lifecycle

One user message drives this loop (`Agent.run_stream`):

1. **Plan** — instant regex fast path for short questions; LLM tool
   selection otherwise (Qwen-tuned short prompt).
2. **Workflow suggestions** — proven chains + Python patterns surface by
   keyword match (zero LLM cost) before planning.
3. **Execute** — read-only tools in parallel (≤4 threads); writes/commands
   stay sequential and deterministic.
4. **Generate** — streamed with retry/backoff; perf timings (TTFT, tokens,
   tok/s) recorded per turn and shown in the composer footer.
5. **Artifacts** — XML tags executed to disk (backed up); cut-off chunks get
   a resume marker and continue via `append_file`.
6. **Self-correction** — failed tests/lints trigger analyze → smallest fix →
   re-verify, until green or stall.
7. **Mission verdict** — Build missions evaluate COMPLETE vs NEXT against a
   persistent goal; COMPLETE must additionally pass the validation gate or
   the run loops back with the exact gaps.
8. **Finalize** — history, checkpoints, change audit, workflow recording,
   validation report, perf footer, and (background chats) toast + sound.

**Action-tag protocol (what actually does something).** Only six tags are
executed: `write_file`, `create_file`, `append_file`, `run_command`,
`create_dir`, `create_task`.

- `<create_task>` creates a **real** entry on the Tasks page (title attribute
  optional, body is the description) — a "task chain created" claim is
  always backed by stored tasks.
- `<run_command>` takes terminal commands. Small models sometimes emit a bare
  *tool name* there (`list_files`, `read_file …`, `search …`); a read-only
  shim now performs the equivalent action instead of failing with "not
  allowed". Real dangerous commands are still blocked exactly as before.
- Any other **paired** tag (`<make_coffee>…</make_coffee>`) is reported back
  as an error so the model learns the vocabulary instead of believing a no-op
  worked. Lone prose placeholders like `<name>` or `<path>` are not actions
  and stay silent.
- A Build run that writes no files, runs no commands, and creates no tasks is
  recorded as a **failed checkpoint with a resume hint**, not as
  "Task completed." — so a stalled run shows up under interrupted work
  instead of vanishing.

Design documents are explicitly not accepted as substitutes for
implementation: the system prompt tells the model that `.md` notes are not
deliverables and that runnable source plus a verification command is.

**Anti-stall guards.** A 4B model reliably tries to *describe* work instead
of doing it. Three guards close that gap:

1. **Plan-only push.** A Build turn that creates tasks but writes no files,
   runs no commands, and creates no dirs does not end the run. The agent
   records "you planned but built nothing", names the next pending task, and
   continues into implementation.
2. **Task-chain gate.** A `COMPLETE` verdict cannot finish a mission while
   its task chain still has open items — this is what stops "done!" after the
   first file. Bounded to two deferrals so an undrainable auto-created chain
   can never deadlock a mission.
3. **Stall checkpoints.** A run that inspected or discussed but delivered
   nothing is checkpointed as **failed** with a resume hint, so it surfaces
   under interrupted work instead of being recorded as "Task completed."

Read-only tools deliberately do **not** count as delivery: inspecting a
project is progress for the model, but not a deliverable for the user. That
includes the tool-name shim — `<run_command>list_files</run_command>` is
tagged as inspection so it cannot mask a plan-only turn.

**Verified live against the real model.** On the failing session (a
"Minecraft replica" request), the model emitted a `<create_task>` chain plus
`<run_command>list_files</run_command>` and stopped having written zero
files. With these fixes the same class of request writes real code to disk,
and the checkpoint records what actually happened instead of claiming
completion.

Guards, all configurable: 5h budget (`FORGEAI_RUN_BUDGET_SECONDS` /
`run_budget_hours`), iteration caps, 12 continuations
(`FORGEAI_MAX_CONTINUATIONS`), stall detector (`FORGEAI_STALL_LIMIT`),
3 LLM retries, 1200-token safe code chunks (4k context), context-overflow
recovery that retries with essentials on 400/404. Stop cancels mid-token
and keeps partial work; `ask_user` pauses for your decision instead.

---

## Chores & reflection

Chores (`src/core/chores.py`, `data/chores.json`) are recurring autonomous
jobs managed from **Tasks → Chores…**: name, prompt, and either an
**interval trigger** (every N minutes — "every 2 days" style formatting) or
a **file-watch trigger** (comma-separated paths, mtime baselines persisted
across restarts). A 30s engine tick runs due chores into dedicated visible
`Chore: <name>` service conversations, skips while the previous run is
still going, and records last-run/run counts. Dialog actions: Add…
(interval or file-watch), Enable/Disable, Run now, Delete. A disabled
**Nightly reflection** chore is seeded on first launch.

Reflection (`Agents → Reflect now`, palette, or chore) does one cheap LLM
pass over the last 40 activity events plus past decisions (off the UI
thread) and stores up to 5 lessons as **Learned Behaviors** memories.

---

## Voice

Windows Speech (SAPI, built in — no downloads, no keys): 🔊 button on every
assistant message reads that reply (markdown stripped, code collapsed to
"code block", 2000-char cap, async so the UI never blocks); header toggle
+ `auto_read` setting auto-reads replies; sending or stopping halts speech.
If SAPI is missing, buttons degrade to an explanatory toast.

---

## Work modes & Elite

Modes (composer selector + `autonomy_level` setting): **Ask** explains only;
**Plan** researches read-only and returns a plan/risks/verification outline;
**Build** inspects, implements, verifies, repairs autonomously (missions,
artifacts, continuations); **Review** produces evidence-led reviews and
edits only when asked. Chatbot/Developer is the orthogonal legacy toggle.

**Elite mode** unlocks per-conversation with a passphrase command
(`/code:…` to activate, `/shut:…` to deactivate; hashes only, never
plaintext in source). It switches the system prompt to a rigorous-reviewer
role plus the selected elite workflow (Review/Mission/Architect/Debugger/
Release) and a gold banner. Ratings (👍/👎 per message → `ratings.json`),
regeneration, and conversation branching (fork at any message) work in all
modes.

---

## Developer reports

Ask in chat ("run a system audit") or call the `developer` tool:
`system_audit`, `health_check`, `dependency_analysis`,
`performance_analysis`, `workflow_inspection`, `memory_inspection`,
`tool_inspection`, `error_diagnosis`.

---

## Requirements & setup

- Python 3.10+, Windows, `pip install -r requirements.txt`
  (PyQt6, requests, PyYAML, Pillow, pytest, pywin32, websocket-client).
- Model: `lmstudio-community/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M`, served by
  `runtime/llama/llama-server.exe` (auto-started, 11 threads default,
  `http://127.0.0.1:8080`).
- Launch: `ForgeAI.vbs` (no console), `ForgeAI.bat`, or
  `python launch_forgeai_gui.pyw`.

---

## Settings reference

All settings persist to `data/forgeai_settings.json`. Settings marked
"live" apply immediately with no restart.

## Settings tab by tab

**General** — `start_home` (live: open on Home vs Chat), `auto_title`
(title chats from the first message), `confirm_bulk_delete` (ask before
🗑), `toast_seconds` 1–10 (live toast lifetime).

**Appearance** — `theme` (Obsidian/Graphite/Midnight/Light), `accent`
(Electric Blue/Violet/Cyan/Emerald/Amber), `density`
(Compact/Comfortable/Spacious — live chrome sizing), `font_size` 10–22,
`animations` (live toast fades).

**Chat** — `show_timestamps` (live `HH:MM` on messages), `stream` (live
token streaming), `enter_to_send` (Enter vs Ctrl+Enter; Shift+Enter always
newlines), `auto_read` (live voice toggle mirror), `notify_background`
(live toast + sound on background-chat finish).

**AI** — `model_repo`, `server_host`, `server_port`, `ctx_size`,
`threads` (default 11 — match your cores), `temperature`,
`response_max_tokens`, `elite_workflow`, plus Cloud Fallback
(`cloud_provider` None/OpenAI/Anthropic, `cloud_api_key`,
`cloud_model`) and a model note.

**Media** — `image_provider` (None / Local diffusion-FLUX / OpenAI Images),
`image_endpoint`, `image_api_key`, `default_image_preset`.

**Memory** — `memory_enabled` (live agent memory gate), `recall_limit`
1–50 (recall search depth).

**Projects** — `hide_technical` (live tree filter), `max_tree_depth` 1–8
(live explorer depth).

**Tools** — `allow_tools`, `chatbot_mode`, `desktop_operator_enabled`
(default on), `autonomy_level` (Read-only→Ask, Balanced→Plan, Full
project→Build), `max_autonomous_phases` 1–1000, `max_bg_jobs` 1–10.

**Shortcuts** — read-only reference (Ctrl+N/K/comma/1–4/[ / ]/Shift+C/End).

**Advanced** — `debug` (live config dump + tracebacks in Activity),
`run_budget_hours` 1–72, `max_continuations` 1–100, `stall_limit` 1–20,
`keep_backups` 1–20, `notify_sound`, and **Remove all ForgeAI data**
(double-confirmed, OneDrive-lock retries, guaranteed quit; preserves
`data/projects`).

---

## Data files (`data/`)

| File | Purpose | Created |
|---|---|---|
| `forgeai_settings.json` | All settings (auto-regenerated + backfilled if deleted) | First launch |
| `conversations.json` | All chats with messages + timestamps | First chat |
| `forgeai_memory.json` | Persistent memories with kinds | First memory |
| `tasks.json` / `goals.json` | Durable tasks + mission goals | First task/goal |
| `subtasks.json` | Decomposition dependencies + statuses | First mission |
| `workflows.json` | Learned tool chains + success rates | First successful run |
| `script_patterns.json` | Proven Python automations | First successful script |
| `skills.json` | Reusable sandboxed skills | First skill |
| `decisions.json` | Explicit agent reasoning log | First `decide` call |
| `chores.json` | Scheduled/file-triggered jobs | First chore |
| `task_checkpoints.json` | Resume points for every run (cap 200) | First run |
| `agent_state.json` | Crash-resume session task | First run |
| `change_history.json` | Change audits with diffs (cap 100) | First file change |
| `projects.json` | Opened-project registry | First project open |
| `project_briefs.json` | Per-project durable briefs | First brief save |
| `ratings.json` | Message 👍/👎 ratings | First rating |
| `session.flag` | Clean-shutdown marker for restart detection | Every launch/close |
| `crash.log` | Slot-exception log (capped, never aborts) | First guarded crash |
| `backups/` | Versioned pre-write file snapshots | First overwrite |
| `project_brains/` | Architecture maps per project hash | First inspection |
| `desktop_captures/` | Window screenshots | First capture |
| `recovery/` | Self-healing state snapshots | First recovery |
| `projects/` | Your content — **never erased** by data wipe | Manual |

---

## Project structure

```
forgeai/
├── ForgeAI.vbs / ForgeAI.bat / launch_forgeai_gui.pyw   launchers
├── forgeai.py / scripts/run.py                          legacy entries
├── requirements.txt                                     PyQt6, requests, …
├── runtime/llama/llama-server.exe                       model server binary
├── assets/forgeai.{jpg,ico}                             branding
├── src/
│   ├── core/      agent, missions, tools wiring + 25 systems
│   │   (startup, recovery, audit, decomposition, workflow, validation,
│   │    filesafety, scripts, blender, developer, chores, memory, …)
│   ├── tools/     file_ops, terminal (+jobs/shells), git, test/lint,
│   │              web_search, image_generation, desktop_operator, system
│   ├── llm/       local (+pooled HTTP), openai-compatible, cloud, manager
│   ├── gui/       main window (~7k lines), highlighter, run()
│   ├── search/    text (capped), semantic, embeddings, context selector
│   ├── indexing/  indexer, watcher, file processor (256KB cap)
│   ├── database/  legacy SQLite layer (kept, tested)
│   └── utils/     config
├── tests/         239 pytest tests (unit/integration/smoke)
├── scripts/       dev utilities (diagnose, debug, shortcuts, setup)
└── data/          everything in the table above (git-ignored state)
```

---

## Shortcuts

`Ctrl+N` new chat · `Ctrl+K` palette · `Ctrl+,` settings ·
`Ctrl+1..4` pages 0–3 · `Ctrl+Enter` send (or Enter per setting) ·
`Ctrl+[/]` panels · `Ctrl+Shift+C` copy chat · `Ctrl+End` jump to latest ·
`Ctrl+8` focus window.

---

## Testing

```
python -m pytest tests/ -v
```

**781 tests, all passing** (unit + integration + the 503-scenario eval
suite; ~3.5 min).

Unit/integration coverage: agent, tools, registry health, LLM providers,
server manager, streaming, persistence, search/indexing,
tasks/goals/decomposition, workflow, validation, filesafety, script patterns,
blender skills, developer console, desktop operator, audit fixes, openness
(stop/status/system/cloud/settings), agent-like upgrades (background jobs,
ask_user, surgical edits, paging, decisions, restart pieces), parallel chats,
user fixes (audit race, erase, overrides, chips, toasts, settings),
like-me batch (chores, learn_url, perf, TTS, shells, pop-out), action-tag
protocol (`test_executor_tags.py`), and anti-stall guards
(`test_plan_only_push.py`).

The eval suite lives in `tests/eval/` and is counted separately — see
[Evaluation](#evaluation-500-adversarial-scenarios) below.

---

## Evaluation (500+ adversarial scenarios)

`tests/eval/` is a separate validation suite that tries to break ForgeAI —
it does not test happy paths, it attacks them:

| File | Category | Scenarios |
|---|---|---|
| `test_e01_reasoning.py` | Reasoning: gates, continuation signals, hostile requests | 76 |
| `test_e02_tools.py` | Every tool vs valid/invalid/hostile/fuzz inputs | 107 |
| `test_e03_tasks.py` | CRUD, nesting, decomposition, no-false-success | 28 |
| `test_e04_memory.py` | Storage, recall, corruption, disabled mode, volume | 19 |
| `test_e05_workflow.py` | Record/suggest/chain/rates, persistence | 12 |
| `test_e06_health.py` | Broken audit/startup inputs, graceful degradation | 44 |
| `test_e07_recovery.py` | Error taxonomy, crashes, resume, rollback | 34 |
| `test_e08_stress.py` | Volume, concurrency, caps, adversarial sizes | 24 |
| `test_e09_autonomy.py` | Vague goals, missions, stop, questions, honesty | 18 |
| `test_e10_safety.py` | Jails, guards, sandboxes, mode gates | 102 |
| `test_e11_skills.py` | Skill lifecycle, braces, timeouts, scale | 17 |
| `test_e12_projects.py` | Profiling, brain, briefs, analysis, attachments | 22 |

**503 scenarios, all passing** (verified: 503/503, 100% in every category).

Run it:

```
python scripts/run_eval.py              # deterministic suite + scored report
python scripts/run_eval.py --live       # + 6 live-model probes (needs server)
```

This produces per-category scores, overall health/stability/capability/
readiness scores, top strengths/weaknesses, 20 improvements, critical bugs,
bottlenecks, and a justified YES/NO beta verdict — printed and saved to
`eval_report.json`. Live probes (`scripts/eval_live.py`) test planner
accuracy, attachment grounding, verified builds, and tool obedience against
the real model, with user data snapshotted and restored.

---

## Troubleshooting

- **AI Offline**: check `runtime/llama/llama-server.exe`, first-run model
  download needs internet, see Activity → Errors, or configure Cloud Fallback.
- **Won't start**: run `python launch_forgeai_gui.pyw` in a terminal,
  verify PyQt6, check `data/crash.log`.
- **Slow answers**: local 4B models do ~20 tok/s on CPU; short questions skip
  planning automatically; raise `threads` to your core count.
- **White rectangles**: fixed — viewports follow the theme in all modes.
- **Health honesty**: the registry check degrades to a warning (not a
  critical) when the agent is still starting, so early Home refreshes can't
  fake an 80/100; the Home health card names the top issue directly.
- **80/100 with `required_files: missing: ['data/forgeai_settings.json']`**:
  you wiped data and restarted — fixed: startup regenerates the settings
  file (and backfills new keys). Just relaunch.
- **Delete-all-data "does nothing"**: locked OneDrive files are now retried
  3×, memory clears instantly, and quit is forced. If files stay locked,
  the dialog names exactly which.
- **53-chat clutter**: 🗑 in the Chat header bulk-deletes with count +
  optional confirm; search filters the list.
- **Stop button missing**: by design it only appears while the visible chat
  generates. No run → no button.
- **Reply landed nowhere / "already generating"**: each chat runs once at a
  time; switch chats freely — background replies toast on arrival.
- **Port 8080 busy**: another llama-server is running — ForgeAI reuses it
  instead of starting a duplicate; kill strays via the `system` tool
  (`processes` → `terminate` by PID).
- **Attachments ignored**: chips must be visible above the input when you
  hit send (they snapshot per message); ✕ removes one, sending clears all.
- **Cloud fallback never kicks in**: set provider + API key + model in
  Settings → AI; check Activity for the reachability verdict.

---

## FAQ

**Does it need internet?** Only for first-run model download, web search /
learn-URL, and optional cloud fallback / cloud images. Everything else is
local.

**Does it train on my code?** No. Local model, local data dir, no telemetry.

**How much RAM?** The 4B Q4 model + 4k context fits in ~4GB; 11 threads
default suits 6–12 core CPUs.

**Can it break my project?** Writes are project-jailed, every overwrite is
backed up (retention configurable), destructive terminal sequences are
blocked, and Changes → Rollback restores pre-task state.

**Where do I ask for features?** Tell the agent in chat — it can file tasks,
and code changes go through the same validation gates as everything else.
- **Delete-all-data hardened**: locked-file retries (OneDrive), immediate
  in-memory reset, and guaranteed quit. Bulk conversation delete (🗑 with
  count + confirm) lives in the Chat panel.
- **Stop stuck**: the ■ button now cancels within ~1s and keeps partial work.