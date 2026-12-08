# Talven runtime

## Purpose

Talven uses a small Rust runtime, `talven-engine`, as the owner of local language-model lifecycle. It persists the model catalog in `data/talven_models.json` and accepts one JSON Lines request per invocation over standard input/output.

This boundary keeps the PyQt application responsive, avoids terminal flashes, and separates the product UI from model-process ownership.

## Supported actions

| Action | Meaning |
| --- | --- |
| `status` / `health` / `models` | Return the full Talven engine state |
| `replace_models` | Replace the complete role catalog after explicit configuration |
| `start_model` | Start a coding or reasoning role through llama-server |
| `stop_model` | Stop only the PID recorded by Talven for that role |
| `refresh_model_health` | Poll configured local endpoints and update role state |

The engine never adopts an arbitrary PID. A manually started or unrelated local server is not stopped by Talven.

## Default endpoints

- Coding: `http://127.0.0.1:8081`
- Reasoning: `http://127.0.0.1:8082`
- Vision companion: `http://127.0.0.1:18420`

Port `8080` is intentionally not part of Talven's managed runtime. This prevents collisions with other local tools.

## First start

1. Build the engine: `cargo build --manifest-path talven-engine/Cargo.toml`.
2. Launch Talven.
3. Open **Models**.
4. Confirm the model reference and endpoint for the Coding role.
5. Select **Start**.

The model may need to download on first start. The engine reports `loading` until the local endpoint accepts connections. It does not block the UI while waiting.

## Failure states

- **Stopped**: no Talven-owned process is recorded for that role.
- **Loading**: Talven started a process; the endpoint has not become available yet.
- **Ready**: the endpoint is accepting local connections.
- **Failed**: the runtime could not launch the server process.

If a model remains in `Loading`, use Models to stop it, verify its repository/path, and try again. A detailed engine message is shown with the role.

## Safety and scope

- The engine launches `runtime/llama/llama-server.exe` without a visible console window.
- No remote control listener is opened by the engine.
- The model server binds to loopback (`127.0.0.1`).
- Image and vision roles are external until dedicated supervisors are implemented.
