# Agent tool-selection evaluation (#893)

This is separate from the end-to-end repair benchmark in `scripts/agent-bench/`.
The 40 fixed requests in `prompts.jsonl` are balanced across four categories.
An observation in the Claude Code runner is a fresh session, not a repair or a correct wheel answer.
Skill and MCP selection are separate experiments; run only one surface at a time.
The MCP server advertises the checkout's actual tool schemas and instructions but
never looks up packages or performs checks. All fixtures are synthetic.

## Offline tests

```sh
uv run --group dev pytest tests/test_agent_eval.py tests/test_agent_eval_evidence.py
```

## Manual live run

Use an isolated, disposable environment with Claude Code installed and a dedicated
API key supplied through ANTHROPIC_API_KEY, not a personal configuration directory.
Do not run on a machine with managed plugins or injected configuration: CLI options
are not an operating-system sandbox. Restrict egress to the model provider and
keep the output outside the checkout. No real package installs are needed.
The runner refuses to run without explicit --execute and API authentication.

Use an immutable model ID, and authorise the cost before running. Replace MODEL_ID
and CAP with your actual approved values. CAP is the estimated USD cap per prompt,
not a guaranteed billing ceiling; each arm runs 40 prompts.

```sh
uv run python scripts/agent_eval.py --surface mcp --label baseline \
  --model MODEL_ID --budget CAP --output /tmp/wheelgap-baseline --execute
```

For the skill surface use `--surface skill`. For the after arm, change only the
description under test and use a different label and new output directory.
Keep all other settings and model versions fixed. Run the same prompt set in
the same order. No automatic live runs are part of CI.

Each output directory contains metadata.json, raw per-prompt JSONL and stderr,
and results.json with the complete skill content, tool schemas, server instructions,
model ID, client version, date, budget and per-group counts. Verify the observed
model and tool availability in each init event. Errors are reported separately;
failed runs are excluded from rate denominators, and incomplete runs must not be
presented as a full comparison. The runner stops at the first failed session to
avoid repeated spending on an invalid setup.

Hit rate is positives with any wheelgap invocation / completed positives.
False-trigger rate is negatives with any invocation / completed negatives.
Appropriate-tool rate is positives with at least one expected invocation /
completed positives. These are selections, not proof of a successful check.
The skill arm scores the check-wheels Skill invocation only.

Review raw logs before publishing (never include credentials). Record the
tested repository revision along with both result directories when submitting.

## Recorded MCP selection experiment (12 December 2026)

See [results/2026-12-12/comparison.json](results/2026-12-12/comparison.json)
for the complete comparison and the adjacent baseline and candidate
directories for exact model, descriptions, settings, prompts, scores and
raw responses. Requests use the shared settings recorded in results.json;
per-attempt output token overrides are preserved in requests.jsonl.

| Metric | Baseline | Candidate |
| --- | ---: | ---: |
| Completed | 40/40 | 40/40 |
| Hit rate | 100% | 100% |
| False-trigger rate | 0% | 5% |
| Appropriate-tool rate | 85% | 80% |

The candidate appended a trigger/boundary clarification to check_package.
It performed worse, so the production description is unchanged. The exact
tested wording remains in the archived experiment and evidence. This measures direct
API function selection using the full MCP catalogue; it does not measure
Claude Code skill loading, tool execution or wheel-check correctness.
The model version is provider-reported, not an immutable deployment ID.
A single run per arm is descriptive evidence, not statistical significance.
Service errors were retried with bounded backoff; truncated responses were
retried once with a higher output limit, under the same policy in both arms.

The recorded experiment used the separate, pinned [evaluation runner](https://github.com/AdityaSreevatsaK/wheelgap/blob/09bb639fd79e3df5d44f8eb2fa8c24625d5b556d/scripts/agent_eval_gemini.py) in the contributor's fork, rather than the Claude Code runner above. The provider and model version are recorded in the results, and the exact requests and raw responses permit offline verification. The provider-specific experimental runner and workflows are not part of this PR's maintained code.

Review the source and recorded configuration, use an isolated environment with authorised credentials and quota, and reproduce with the same prompts, settings and description variants. No live calls are made in CI.
