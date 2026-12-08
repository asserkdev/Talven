# Talven

Talven is a local-first Windows AI workspace for building software with a model you control. It combines a PyQt desktop application, a tool-using development agent, and a Rust model supervisor. Project files, chats, memory, and model inference stay local by default.

## What Talven does

- Works with a local llama.cpp-compatible coding model through an OpenAI-compatible endpoint.
- Plans, writes, runs, and verifies code with project-aware tools.
- Shows tasks, model state, runtime telemetry, activity, health, files, and project context in one desktop interface.
- Keeps coding, reasoning, vision, and image-generation roles separate.
- Starts and stops only model processes Talven itself owns.

## Current model roles

| Role | Default | Local endpoint | Status |
| --- | --- | --- | --- |
| Coding | Qwen2.5-Coder 7B GGUF | `http://127.0.0.1:8081` | Managed by Talven |
| Reasoning | Phi-4 GGUF (Q4) | `http://127.0.0.1:8082` | Configurable, managed by Talven |
| Vision | Moondream | `http://127.0.0.1:18420` | External attachment companion |
| Images | FLUX-compatible local service | User-configured | External, optional |

Talven deliberately does not reuse or stop a server on port `8080`. Its model supervisor stores the PID of every process it starts and can stop only those recorded processes.

## Requirements

- Windows 10 or 11
- Python 3.10 or newer
- Rust stable toolchain for building the local engine
- `runtime/llama/llama-server.exe` in the repository runtime folder
- Internet only for first model download, optional web tools, or an optional cloud provider

Install Python dependencies:

```powershell
python -m pip install -r requirements.txt
```

Build the Rust engine:

```powershell
cargo build --manifest-path talven-engine/Cargo.toml
```

## Launch

Use either launcher from the project root:

```powershell
./Talven.bat
```

or double-click `Talven.vbs`. For development, run:

```powershell
python launch_talven_gui.pyw
```

Open **Models** in Talven and select **Start** on the Coding role. The first start can download and load a model, which may take several minutes. The Models screen reports `LOADING`, `READY`, `FAILED`, or `STOPPED`; a cold model is never presented as ready.

## Architecture

```text
PyQt desktop UI
  ├─ Chat, tasks, projects, artifacts, health, activity, settings, models
  ├─ Agent: planning, tool selection, execution, validation, recovery
  └─ TalvenEngineClient (JSON Lines, hidden local process)
       └─ talven-engine (Rust)
            ├─ persistent model catalog: data/talven_models.json
            ├─ model lifecycle: start / stop / endpoint health
            └─ llama-server child processes owned by Talven
```

The UI communicates with the Rust engine through local standard input/output; it does not open another control port. Model inference endpoints remain local loopback services.

## Data and privacy

Talven stores runtime data under `data/`. Important files are:

| Path | Purpose |
| --- | --- |
| `data/talven_settings.json` | Desktop preferences |
| `data/talven_memory.json` | User-approved persistent memory |
| `data/talven_models.json` | Model-role catalog and Talven-owned PIDs |
| `data/conversations.json` | Local chat history |
| `data/tasks.json` | Task state |

The local data folder is not a replacement for source control. Do not commit model files, generated model caches, private conversations, or credentials.

## Developer workflow

Run the full Python test suite:

```powershell
python -m pytest tests -q
```

Run engine tests and formatting:

```powershell
cargo fmt --manifest-path talven-engine/Cargo.toml --check
cargo test --manifest-path talven-engine/Cargo.toml
```

Run a release-oriented local verification:

```powershell
python -m compileall -q src launch_talven_gui.pyw talven.py
git diff --check
```

See [TALVEN_RUNTIME.md](TALVEN_RUNTIME.md) for model lifecycle details, [TALVEN_TOOLING.md](TALVEN_TOOLING.md) for agent/tool behavior, and [TALVEN_PRODUCT_PLAN.md](TALVEN_PRODUCT_PLAN.md) for the active product direction.

## Project status

Talven is under active development. The coding-model supervisor is implemented and verified. Reasoning routing, managed image generation, model-download progress, and the final user-facing reorganization remain active product work.
