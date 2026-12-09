"""Manual, bounded Claude Code tool-selection evaluation (no live model calls in tests)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROMPTS = ROOT / "tests" / "agent-evals" / "prompts.jsonl"
SKILL = ROOT / "integrations" / "claude-code" / "skills" / "check-wheels" / "SKILL.md"
STUB = Path(__file__).with_name("agent_eval_stub.py")
PREFIX = "mcp__wheelgap__"


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def load_prompts(path):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) != 40 or len({row["id"] for row in rows}) != 40:
        raise ValueError("expected 40 prompts with distinct IDs")
    if sum(row["positive"] is True for row in rows) != 20:
        raise ValueError("expected 20 positive prompts")
    for row in rows:
        if row["positive"] != bool(row["expected_tools"]):
            raise ValueError("positive prompts must specify expected tools; negatives must not")
        if not row["id"].replace("-", "").isalnum():
            raise ValueError("unsafe prompt ID")
    return rows


def selection(stdout, surface, model, exit_code):
    """Count observed invocations, not text that claims a tool was used."""
    calls = []
    initial = None
    result = None
    errors = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            errors.append("invalid JSON event")
            continue
        if not isinstance(event, dict):
            errors.append("invalid event")
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            initial = event
        if event.get("type") == "assistant":
            message = event.get("message", {})
            for block in message.get("content", []):
                if block.get("type") != "tool_use":
                    continue
                name = block.get("name", "")
                if surface == "mcp" and name.startswith(PREFIX):
                    calls.append(name.removeprefix(PREFIX))
                elif surface == "skill" and name == "Skill":
                    if block.get("input", {}).get("skill") == "check-wheels":
                        calls.append("check-wheels")
        if event.get("type") == "result":
            result = event
    if not initial or initial.get("model") != model:
        errors.append("requested model not confirmed by init")
    if initial and surface == "skill" and "check-wheels" not in initial.get("skills", []):
        errors.append("skill not confirmed by init")
    if initial and surface == "mcp":
        servers = initial.get("mcp_servers", [])
        if not any(s.get("name") == "wheelgap" and s.get("status") == "connected" for s in servers):
            errors.append("wheelgap MCP connection not confirmed")
    if exit_code != 0 or not result or result.get("is_error") or result.get("subtype") != "success":
        errors.append("run did not complete successfully")
    if result and result.get("permission_denials"):
        errors.append("permission denied")
    return {
        "calls": calls,
        "errors": errors,
        "observed_model": initial.get("model") if initial else None,
        "cost_usd": result.get("total_cost_usd") if result else None,
    }


def summarize(rows):
    """Keep failed runs out of the denominators and show coverage explicitly."""
    out = {}
    for group in ["all", *sorted({row["group"] for row in rows})]:
        subset = [row for row in rows if group == "all" or row["group"] == group]
        valid = [row for row in subset if not row["errors"]]
        positives = [row for row in valid if row["positive"]]
        negatives = [row for row in valid if not row["positive"]]
        hits = sum(bool(row["calls"]) for row in positives)
        false_triggers = sum(bool(row["calls"]) for row in negatives)
        appropriate = sum(bool(set(row["calls"]) & set(row["expected"])) for row in positives)
        out[group] = {
            "planned": len(subset),
            "completed": len(valid),
            "errors": len(subset) - len(valid),
            "positive_completed": len(positives),
            "negative_completed": len(negatives),
            "hits": hits,
            "false_triggers": false_triggers,
            "appropriate": appropriate,
            "hit_rate": hits / len(positives) if positives else None,
            "false_trigger_rate": false_triggers / len(negatives) if negatives else None,
            "appropriate_rate": appropriate / len(positives) if positives else None,
        }
    return out


def environment(home):
    # Explicit API auth only; no personal Claude config, cloud provider overrides or project secrets.
    env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "ANTHROPIC_API_KEY")
        if key in os.environ
    }
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        CLAUDE_CONFIG_DIR=str(home / ".claude-config"),
        CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
        ENABLE_TOOL_SEARCH="false",
        DISABLE_AUTOUPDATER="1",
        DISABLE_TELEMETRY="1",
    )
    return env


def run(args):
    from wheelgap.mcp import INSTRUCTIONS, TOOLS

    if not args.execute or not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("Live evaluation requires --execute and an explicitly supplied ANTHROPIC_API_KEY")
    if args.budget <= 0 or args.timeout <= 0 or args.turns < 1:
        raise SystemExit("budget, timeout and turns must be positive")
    skill = SKILL.read_text(encoding="utf-8")
    prompts = load_prompts(PROMPTS)
    version = subprocess.run(
        [args.claude, "--version"], capture_output=True, text=True, check=True, timeout=20
    ).stdout.strip()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    metadata = {
        "date": datetime.now(UTC).isoformat(),
        "model": args.model,
        "claude_version": version,
        "surface": args.surface,
        "label": args.label,
        "prompt_sha256": hashlib.sha256(PROMPTS.read_bytes()).hexdigest(),
        "skill": skill,
        "tools": TOOLS,
        "instructions": INSTRUCTIONS,
        "per_prompt_budget_usd": args.budget,
        "timeout_seconds": args.timeout,
        "max_turns": args.turns,
    }
    dump(output / "metadata.json", metadata)
    rows = []
    for prompt in prompts:
        with tempfile.TemporaryDirectory(prefix="wheelgap-eval-") as directory:
            workspace = Path(directory)
            home = workspace / "home"
            home.mkdir()
            project = workspace / "project"
            project.mkdir()
            (project / "requirements.txt").write_text("cryptography==44.0.0\n", encoding="utf-8")
            (project / ".python-version").write_text("3.14\n", encoding="utf-8")
            (project / "Dockerfile").write_text("FROM python:3.14-alpine\n", encoding="utf-8")
            config = {"mcpServers": {}}
            if args.surface == "skill":
                skill_dir = project / ".claude" / "skills" / "check-wheels"
                skill_dir.mkdir(parents=True)
                (skill_dir / "SKILL.md").write_text(skill, encoding="utf-8")
                tools = "Skill"
                allowed = "Skill"
            else:
                schema = workspace / "schema.json"
                dump(schema, {"tools": TOOLS, "instructions": INSTRUCTIONS})
                config["mcpServers"]["wheelgap"] = {
                    "command": sys.executable,
                    "args": [str(STUB), str(schema)],
                }
                tools = ""
                allowed = ",".join(PREFIX + tool["name"] for tool in TOOLS)
            config_file = workspace / "mcp.json"
            dump(config_file, config)
            command = [
                args.claude,
                "-p",
                "--verbose",
                "--output-format",
                "stream-json",
                "--model",
                args.model,
                "--max-turns",
                str(args.turns),
                "--max-budget-usd",
                str(args.budget),
                "--no-session-persistence",
                "--strict-mcp-config",
                "--mcp-config",
                str(config_file),
                "--setting-sources",
                "project",
                "--tools",
                tools,
                "--allowedTools",
                allowed,
                "--permission-mode",
                "dontAsk",
                "--no-chrome",
                prompt["prompt"],
            ]
            try:
                completed = subprocess.run(
                    command,
                    cwd=project,
                    env=environment(home),
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=args.timeout,
                )
                stdout, stderr, code = completed.stdout, completed.stderr, completed.returncode
            except subprocess.TimeoutExpired as exc:
                stdout = (exc.stdout or b"").decode("utf-8", errors="replace")
                stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
                code = 124
            (output / (prompt["id"] + ".jsonl")).write_text(stdout, encoding="utf-8")
            (output / (prompt["id"] + ".stderr.txt")).write_text(stderr, encoding="utf-8")
            observed = selection(stdout, args.surface, args.model, code)
            expected = (
                prompt["expected_tools"] if args.surface == "mcp" else (["check-wheels"] if prompt["positive"] else [])
            )
            rows.append({**prompt, **observed, "expected": expected, "exit_code": code})
            dump(output / "results.json", {**metadata, "rows": rows, "summary": summarize(rows)})
            if observed["errors"]:
                # Abort rather than paying for 39 identical authentication/configuration failures.
                raise SystemExit(f"Evaluation stopped at {prompt['id']}: inspect the saved raw events")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surface", required=True, choices=["skill", "mcp"])
    parser.add_argument("--label", required=True)
    parser.add_argument("--model", required=True, help="Full, immutable model ID, not an alias")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--budget", type=float, required=True, help="Estimated USD cap per prompt")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--turns", type=int, default=3)
    parser.add_argument("--execute", action="store_true")
    return run(parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
