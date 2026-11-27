# ForgeAI enhancement plan

## Goals
- Reduce chatter, increase action.
- Allow thinking channel (up to 5 sentences) in build mode.
- Allow mode-switch requests and user input requests.

## 1. Agent autonomy
- Add action-first loop: if a tool can solve it, call it.
- Cap prose to 2 sentences unless in build mode (5 sentences thinking).
- Require a tool call or concrete next step.

## 2. Thinking channel
- In build mode, emit up to 5 sentences of reasoning via on_activity.
- Use a dedicated callback `on_thinking`.

## 3. Mode-switch requests
- Add `request_mode_switch(mode)` tool.
- Agent can call it to switch from Ask/Plan/Build/Review.
- UI handles the switch.

## 4. User input requests
- Add `request_user_input(question)` tool.
- Agent can ask for clarification.
- UI shows a prompt.

## 5. Tool usage fixes
- Validate tool params before calling.
- Retry with corrected params.
- Log failures.

## 6. Memory fixes
- Only store explicit user statements.
- Add "forget" command.
- Never invent memories.

## Implementation order
1. Thinking channel + mode-switch requests.
2. User input requests.
3. Tool usage fixes.
4. Memory fixes.
5. Chatter reduction.