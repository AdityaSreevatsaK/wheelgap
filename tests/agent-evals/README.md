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

You need Claude Code installed. Nothing runs without `--execute`, and no live
runs are part of CI. No real package installs are needed. Choose how Claude Code
authenticates with `--auth`:

- `login` uses the login Claude Code already has. The `claude` process finds it
  itself: the runner never reads, copies or passes on credentials.
- `api-key` uses ANTHROPIC_API_KEY, with an empty home and configuration directory.

Both pass an allowlist of environment variables. With `login`, the session can
see your home directory, so its isolation rests on Claude Code's own options:
`--setting-sources project`, `--strict-mcp-config`, `--tools` and
`--permission-mode dontAsk`. They are not an operating-system sandbox.
Don't use `login` where managed settings or plugins are installed, or where a `CLAUDE.md` or `.claude` folder sits above the system temp
directory, which holds the synthetic projects. Check the init event of a pilot
for skills, plugins and MCP servers that are not Claude Code's own.

Both surfaces offer Claude Code's `Read`, `Glob` and `Grep`, so a wheelgap call is not
the model's only way to act; the skill surface adds `Skill`. They reach only the
synthetic project: `dontAsk` denies reads outside the working directory, because no
rule allows the file tools by name. A denied read is listed under
`permission_denials` and is not an error.

`Bash`, `Edit` and `Write` are not offered. The check-wheels skill needs a shell to
do its work, so a session can select it but not carry it out, and a model that would
normally run a command first can't. Only the selection is measured.

Use a full model ID, and authorise the cost before running. Replace MODEL_ID
and CAP with your approved values. CAP is the estimated USD cap per prompt,
not a guaranteed billing ceiling; each arm runs 40 prompts. Try a few prompts first:

```sh
uv run python scripts/agent_eval.py --surface mcp --label pilot --auth login \
  --model MODEL_ID --budget CAP --prompts 1-p1,1-n1 --output /tmp/wheelgap-pilot --execute
```

A run with `--prompts` is recorded as `"partial": true` and `"complete": false`.
Leave the option out to run all 40. For the skill surface use `--surface skill`.
Keep the output outside the checkout.

For the after arm, put only the description under test in a JSON file and pass it
with `--override`, a different label and a new output directory. Production files
stay as they are, and the results record the text before and after under `changes`:

```json
{"tools": {"check_package": "The candidate description"}}
```

The MCP surface takes `tools` (descriptions by tool name) and `instructions`; the
skill surface takes `skill_description`. Keep all other settings and versions the
same in both arms.

Sessions have up to 6 turns (`--turns`), so that looking at files first doesn't hide a
later selection. They run four at a time (`--concurrency`), and rows are saved in
prompt order.
Each output directory contains metadata.json, per-prompt JSONL events and stderr,
and results.json with the complete skill content, tool schemas, server instructions,
available built-in tools, model ID, client version, date, authentication, budget and
per-group counts. `prompt_sha256` is taken with LF line endings, so it is the same on
every platform.

A session that stops at the turn limit (`"stop": "error_max_turns"`) counts, since
its selections were already made. Failures (authentication, another model, a skill
or server that didn't load, a timeout, a usage or budget limit) are recorded as
errors and excluded from rate denominators. After the first one no more sessions
start, though those already running finish. Runs without `"complete": true` must not
be presented as a full comparison.

Saved events and stderr are redacted, not byte-for-byte raw: home, temp, checkout
and workspace paths, the user and host names, email addresses, session, request and
message IDs, thinking signatures, and account and rate-limit details are replaced
with placeholders, in tool results too. The host name is matched in its own case only,
so that one which is also a word doesn't garble the text. The init and result events keep only
listed fields. Tool calls, answers, versions, usage and cost are kept. Scores come from the original events.

Hit rate is positives with any wheelgap invocation / completed positives.
False-trigger rate is negatives with any invocation / completed negatives.
Appropriate-tool rate is positives with at least one expected invocation /
completed positives. These are selections, not proof of a successful check.
The skill arm scores the check-wheels Skill invocation only.

Redaction can miss something, so review the logs before publishing them. Record the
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
