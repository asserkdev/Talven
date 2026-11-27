# ForgeAI tool usage fix plan

## Issues
- Agent picks wrong tools or wrong params.
- Tools fail silently or with wrong params.

## Fixes
1. Add more examples to _SELECTOR_PROMPT for new tools.
2. Validate inputs before calling tool; if missing, ask user.
3. Add a retry with corrected params based on error message.
4. Log tool failures and show them to user.

## Implementation
- Update _SELECTOR_PROMPT in src/core/tool_selector.py.
- Add validation in ToolRegistry.execute.
- Add param correction logic in agent._execute_tool.