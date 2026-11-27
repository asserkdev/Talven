# ForgeAI local server setup

ForgeAI needs a locally running llama.cpp (or compatible) server.

## Option A: llama.cpp
1. Download the latest llama.cpp release for Windows.
2. Place `llama-server.exe` on PATH.
3. Download a GGUF model (e.g., Qwen3-4B-Instruct Q4_K_M).
4. Run:
   ```bat
   llama-server -m model.gguf --port 8080 -c 4096
   ```
5. In ForgeAI settings, set endpoint to http://localhost:8080.

## Option B: LM Studio
1. Install LM Studio.
2. Load a model and start the local server (port 1234).
3. Set ForgeAI endpoint to http://localhost:1234.

## Verify
Run:
```bat
python -m pytest scripts/test_agent_full.py
```
The agent test requires the server to be running.