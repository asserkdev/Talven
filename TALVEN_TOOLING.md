# Talven tooling

Talven treats tools as evidence-producing actions, not decorative prompts. A build-oriented response must either perform a valid scoped action or clearly say what prevented it.

## Tool execution principles

1. Choose the smallest tool that can verify or change the requested thing.
2. Validate parameters before executing a tool.
3. Keep operations inside the selected project unless the user explicitly expands scope.
4. Capture command output, created files, and validation results in the task record.
5. Do not report completion merely because a plan was written.

## Modes

| Mode | Behavior |
| --- | --- |
| Ask | Explain and inspect; no unrequested changes |
| Plan | Investigate and produce a verifiable plan |
| Build | Implement, test, and repair within the approved project scope |
| Review | Inspect and report evidence-led findings; edit only when asked |

## Reliability rules

- File writes are project-jail checked and tracked for review/rollback.
- Commands with destructive or publishing effects need an appropriate permission path.
- Invalid tool calls should return a useful error the model can correct, not silently succeed.
- A model that creates a plan but no required artifact remains incomplete.
- Tool health and recent errors are visible in the Talven interface.

## Extending tools

Add a new tool through `src/tools/`, register it in `src/tools/registry.py`, and add targeted tests. A tool must document its inputs, output shape, side effects, and failure behavior before being exposed to the agent.
