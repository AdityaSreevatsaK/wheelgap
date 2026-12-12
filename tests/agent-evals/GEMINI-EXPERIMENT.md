# Gemini feasibility experiment (fork only)

This experiment uses Gemini native function calling with the entire original MCP
tool catalogue, parameter schemas and server instructions. It measures first
tool selection only; no commands or real wheel checks are executed. It does not
test Claude Code's skill selection or meet the approved Claude-specific design
by itself. Every prompt is a fresh request.

A two-prompt smoke run is triggered only on the dedicated fork branch. Full
mode runs 40 baseline and 40 revised prompts and must be invoked intentionally,
subject to provider quota. The candidate appends a predeclared trigger and
negative guidance to check_package; all other descriptions and request settings
stay fixed. Results retain exact original and candidate descriptions and schemas,
model version returned by the API, UTC date, per-prompt response, errors and
per-group metrics. Failed responses are not counted as negative choices.
No improvements are assumed or claimed until measured.

The API key is read only from the agent-eval environment secret during execution;
never place it in the repository or logs. No billing settings are changed.
