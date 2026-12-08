# Talven product plan

## Product direction

Talven is becoming a dependable local AI development workspace rather than a single-model chat shell. Its core promise is visible control: users can see which model is active, what resources it uses, what tools it ran, what changed, and how to stop or recover a run.

## Completed foundation

- Local PyQt workspace with chat, tasks, projects, artifacts, tools, health, activity, and settings.
- Rust engine with persistent role catalog and local model lifecycle controls.
- Dedicated coding and reasoning endpoints that do not collide with unrelated local services.
- Model cards with configuration, start/stop controls, and endpoint-derived state.
- Runtime telemetry and regression coverage for the engine/configuration boundary.

## Active priorities

1. Route selected reasoning tasks to the managed Phi-4 role and return control to coding afterward.
2. Add download progress, server logs, and actionable model-load diagnostics.
3. Implement a managed image-generation connector for a FLUX-compatible local backend.
4. Complete the user-facing interface reorganization around modes, model roles, task evidence, and real-time performance details.
5. Replace remaining legacy implementation seams with Talven-native names and remove obsolete compatibility code once coverage is updated.

## Quality bar

No feature is considered complete unless it has a visible user control, failure state, appropriate tests, and a documented operating path. A model should never appear ready before its endpoint is reachable, and a task should never appear complete without evidence.
