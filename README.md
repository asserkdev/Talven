# Talven

Talven is a local-first Windows AI workspace for building software with models you control. It combines a PyQt desktop application, an evidence-led coding agent, local tools, and a Rust model supervisor. Project files, chats, memory, and inference stay local by default.

> **Status:** active development; Talven is not release-ready yet. Read [SECURITY.md](SECURITY.md) for responsible disclosure and [LICENSE](LICENSE) before using or copying the project.

## Capabilities

- Runs local coding and reasoning models through separate loopback endpoints.
- Plans, writes, runs, and verifies code with project-aware tools.
- Shows tasks, artifacts, model state, RAM use, token speed, activity, health, diffs, logs, and recovery controls.
- Records tool evidence and completion validation rather than treating model confidence as proof.
- Uses **Coach**, a deterministic layer that records each real tool action and reviews the completed run from actual evidence.
- Includes **Simulation**, a dry-run workspace view that previews a plan without changing files, running commands, operating apps, or contacting a service.
- Supports explicit visible desktop interaction and user-triggered screenshots; it does not silently watch the desktop.

## Model roles

| Role | Default | Endpoint | State |
| --- | --- | --- | --- |
| Coding | Qwen2.5-Coder 7B GGUF | `http://127.0.0.1:8081` | Managed by Talven |
| Reasoning | Phi-4 GGUF (Q4) | `http://127.0.0.1:8082` | Configurable and managed |
| Vision | Moondream companion | `http://127.0.0.1:18420` | Optional external companion |
| Images | FLUX-compatible service | User configured | Optional external provider |

Talven stores the PID of every model process it starts and stops only those recorded PIDs. It deliberately does not manage port `8080`, avoiding collisions with other local tools.

## Requirements and setup

- Windows 10 or 11
- Python 3.10+
- Rust stable toolchain
- `runtime/llama/llama-server.exe`
- Internet only for a first model download, optional web research, or an optional cloud provider

```powershell
python -m pip install -r requirements.txt
cargo build --manifest-path talven-engine/Cargo.toml
```

Launch with `Talven.bat`, double-click `Talven.vbs`, or run:

```powershell
python launch_talven_gui.pyw
```

Open **Models**, confirm the Coding role configuration, and select **Start**. First load may take several minutes. The Models page reports `STOPPED`, `LOADING`, `READY`, or `FAILED`; it never calls a cold model ready. Use **View log** to inspect local model output.

## Architecture

```text
PyQt desktop UI
  ├─ Chat, projects, tasks, artifacts, tools, models, health, settings
  ├─ Agent: planning, tool routing, execution, validation, recovery
  ├─ Coach: action trail, evidence review, mismatch flags
  ├─ Simulation: non-executing plan preview
  └─ TalvenEngineClient (hidden local JSON Lines process)
       └─ talven-engine (Rust): model catalog, lifecycle, health, owned llama-server processes
```

The UI and Rust engine communicate through local standard input/output. Managed inference endpoints bind to loopback only.

## Modes, tools, Coach, and Simulation

| Mode | Behavior |
| --- | --- |
| Ask | Explain and inspect without unrequested changes. |
| Plan | Investigate and produce a verifiable plan. |
| Build | Implement, test, and repair within approved scope. |
| Review | Inspect and report evidence-led findings; edit only when asked. |

Tool principles: Talven validates tool input, uses the smallest suitable tool, stays inside the selected project unless scope is expanded, records outputs and validation, and does not report a plan as completed without real work. File changes have task-scoped diffs and rollback. Higher-impact actions require review or confirmation.

Every actual tool request is assessed by Coach as completed, failed, or blocked. At the end of a run it records the request, changed files, artifacts, tool outcomes, validation, stop state, and action trail. Coach is deterministic: it reviews observable evidence, not a second model's unsupported claims. Workspace **Evidence** and **Changes** show its decision.

Workspace **Simulation** provides dry runs. It labels steps `READY`, `APPROVAL REQUIRED`, or `BLOCKED` and does not execute them.

## Runtime actions

`talven-engine` persists its catalog in `data/talven_models.json` and accepts JSON Lines requests. It supports `status`, `health`, `models`, `replace_models`, `start_model`, `stop_model`, and `refresh_model_health`. A dead tracked PID is surfaced as `FAILED`, not left falsely in `LOADING`.

## Data and privacy

Talven stores local state under `data/`, including settings, memory, model catalog, conversations, tasks, and `coach_reviews.json`. Do not commit local model files, caches, chats, credentials, or private project data. The data folder is not a replacement for source control.

## Visual identity

`assets/talven-logo.png` is Talven's flat black-and-white 1024×1024 transparent PNG mark. Its black foundation represents a reliable local system; the white guided T-path ends in an evidence point, representing controlled work reaching a verified result. The desktop app uses it directly.

Rebuild it with:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_talven_logo.ps1
```

Do not replace it with a 3D, gradient, stock, or unrelated symbol. The Windows shortcut uses an ICO derived from this same mark. Recreate it if needed:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\create_talven_shortcut.ps1
```

## Development and testing

```powershell
python -m pytest tests -q
cargo fmt --manifest-path talven-engine/Cargo.toml --check
cargo test --manifest-path talven-engine/Cargo.toml
cargo build --manifest-path talven-engine/Cargo.toml
python -m compileall -q src launch_talven_gui.pyw talven.py
git diff --check
```

When adding a tool, define its inputs, output shape, side effects, capability policy, failure behavior, and tests before exposing it.

## Security

Do not report vulnerabilities through public GitHub issues. Read [SECURITY.md](SECURITY.md) for the private reporting process and scope.

## License

Talven is proprietary and source-available only under [LICENSE](LICENSE). You may not use it commercially, copy it, redistribute it, modify it, or create derivative works without prior written permission. This repository is **not open source**.
