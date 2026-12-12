# Fork-only Groq feasibility experiment

This branch is deliberately separate from PR #1041 and is not an implementation
of the approved Claude Code experiment. It measures the first model tool choice
using Groq's OpenAI-compatible function calling and the actual wheelgap MCP tool
descriptions and schemas. It does not execute model-generated commands, call
PyPI, load Claude skills, or make changes to production files.

The workflow reads GROQ_API_KEY from the fork's agent-eval environment, only in
the two-prompt smoke step. It uses a fixed provider endpoint, bounded retries,
synthetic prompts, and read-only repository permissions. Results and raw
requests/responses are retained as a short-lived artifact. Never paste API keys
into prompts, source files or logs. The model's deployed immutable revision
is not exposed; model ID and any returned fingerprint are recorded.

The normal run is two prompts, not a benchmark. Full mode is opt-in locally and
subject to account quotas; do not launch until the request size and daily token
allowance are verified. No automatic full benchmark, description changes, or
upstream changes are included here. A different agent/provider is not equivalent
to measuring Claude Code, and any alternative results must be identified honestly.

## Compact-schema smoke variant

The full-schema request was rejected by Groq (HTTP 413, rate_limit_exceeded).
The compact variant removes only parameter descriptions, preserving top-level
MCP tool descriptions and structural parameter schemas. The original schemas
and the exact transmitted declarations are both retained in metadata.
This is a separate experimental condition, not a full-schema baseline.
