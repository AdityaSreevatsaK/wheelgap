"""Manual Gemini MCP first-tool experiment, not a Claude Code skill evaluation."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from agent_eval import PROMPTS, SKILL, dump, load_prompts, summarize

from wheelgap.mcp import INSTRUCTIONS, TOOLS

MODEL = "gemini-3.5-flash-lite"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
EXTRA = (
    " Use before adding or upgrading a Python dependency, even when the request does not explicitly mention wheels; "
    "do not use for unrelated changes to code that merely imports an existing dependency."
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_once(payload, key):
    request = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"x-goog-api-key": key, "Content-Type": "application/json", "User-Agent": "wheelgap-agent-eval/0.1"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=90) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        category = "unclassified"
        try:
            error = json.loads(exc.read(32768)).get("error", {})
            status = error.get("status")
            if status in {
                "INVALID_ARGUMENT",
                "RESOURCE_EXHAUSTED",
                "PERMISSION_DENIED",
                "NOT_FOUND",
                "UNAUTHENTICATED",
                "FAILED_PRECONDITION",
                "UNAVAILABLE",
            }:
                category = status
        except (ValueError, AttributeError):
            pass
        raise RuntimeError(f"Gemini HTTP {exc.code}: {category}") from None
    except (OSError, ValueError):
        raise RuntimeError("Gemini connection or response error") from None


def request_completion(payload, key, attempts):
    # Retry only transient server unavailability, not quota or authentication errors.
    for number in range(3):
        try:
            response = request_once(payload, key)
            attempts.append({"attempt": number + 1, "status": "success"})
            return response
        except RuntimeError as exc:
            attempts.append({"attempt": number + 1, "status": str(exc)})
            if number == 2 or not str(exc).startswith("Gemini HTTP 503:"):
                raise
            time.sleep(15 * (2**number))
    raise RuntimeError("Retry limit reached")


def declarations(tools):
    return [
        {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["inputSchema"]} for t in tools
    ]


def select(response, allowed):
    candidates = response.get("candidates") or []
    if len(candidates) != 1:
        raise RuntimeError("Expected exactly one candidate")
    candidate = candidates[0]
    if candidate.get("finishReason") != "STOP":
        raise RuntimeError(f"Generation did not finish normally: {candidate.get('finishReason', 'UNKNOWN')}")
    calls = [part["functionCall"] for part in candidate.get("content", {}).get("parts", []) if "functionCall" in part]
    names = [call["name"] for call in calls]
    if any(name not in allowed for name in names):
        raise RuntimeError("Unexpected function name")
    return names


def run_arm(label, tools, prompts, output, key, interval):
    directory = output / label
    directory.mkdir(exist_ok=True)
    config = {
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS}]},
        "tools": [{"functionDeclarations": declarations(tools)}],
        "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}},
        "generationConfig": {
            "temperature": 0,
            "candidateCount": 1,
            "maxOutputTokens": 512,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
    }
    meta = {
        "date": datetime.now(UTC).isoformat(),
        "provider": "Google Gemini API",
        "requested_model": MODEL,
        "surface": "MCP function selection only (not Claude Code or skill loading)",
        "source_revision": os.environ.get("GITHUB_SHA"),
        "prompt_sha256": hashlib.sha256(PROMPTS.read_bytes()).hexdigest(),
        "skill": SKILL.read_text(encoding="utf-8"),
        "skill_exposed": False,
        "mcp_tools": tools,
        "settings": config,
        "planned_prompts": len(prompts),
        "arm": label,
    }
    previous = directory / "results.json"
    rows = {}
    if previous.exists():
        old = json.loads(previous.read_text(encoding="utf-8"))
        # Do not reuse observations from a different experimental condition.
        for field in ("requested_model", "prompt_sha256", "settings", "mcp_tools", "skill", "planned_prompts", "arm"):
            if old.get(field) != meta[field]:
                raise SystemExit(f"Cannot resume: {field} differs")
        meta["date"] = old["date"]
        meta["source_revision"] = old["source_revision"]
        by_id = {row["id"]: row for row in prompts}
        allowed = {tool["name"] for tool in tools}
        for row in old["rows"]:
            prompt = by_id.get(row["id"])
            if prompt is None or any(row.get(k) != v for k, v in prompt.items()):
                raise SystemExit("Cannot resume: saved prompt differs")
            if row["errors"]:
                rows[row["id"]] = row
                continue
            request = json.loads((directory / (row["id"] + "-request.json")).read_text(encoding="utf-8"))
            raw = json.loads((directory / (row["id"] + "-response.json")).read_text(encoding="utf-8"))
            expected_request = [{"role": "user", "parts": [{"text": prompt["prompt"]}]}]
            if request != expected_request or raw.get("modelVersion") != row["model_version"]:
                raise SystemExit("Cannot resume: saved request or model version differs")
            if select(raw, allowed) != row["calls"] or key in json.dumps(raw):
                raise SystemExit("Cannot resume: saved response does not match the observation")
            rows[row["id"]] = row
    meta["output_retry_policy"] = {
        "initial_max_output_tokens": 512,
        "retry_on": "MAX_TOKENS",
        "retry_max_output_tokens": 2048,
        "max_retries": 1,
    }
    meta["last_resumed_at"] = datetime.now(UTC).isoformat()
    meta["last_run_id"] = os.environ.get("GITHUB_RUN_ID")
    dump(directory / "metadata.json", meta)

    def ordered():
        return [rows[row["id"]] for row in prompts if row["id"] in rows]

    def save():
        current = ordered()
        dump(directory / "results.json", {**meta, "rows": current, "summary": summarize(current)})

    print(json.dumps({"arm": label, "resumed_successes": sum(not r["errors"] for r in rows.values())}), flush=True)
    consecutive_unavailable = 0
    for pass_number in range(2):
        pending = [row for row in prompts if row["id"] not in rows or rows[row["id"]]["errors"]]
        if not pending:
            break
        if pass_number:
            time.sleep(60)
        for row in pending:
            payload = {**config, "contents": [{"role": "user", "parts": [{"text": row["prompt"]}]}]}
            dump(directory / (row["id"] + "-request.json"), payload["contents"])
            prior = rows.get(row["id"], {})
            observed = {
                **row,
                "expected": row["expected_tools"],
                "calls": [],
                "errors": [],
                "attempt_history": [
                    *prior.get("attempt_history", []),
                    *([{"attempts": prior.get("attempts", []), "errors": prior["errors"]}] if prior else []),
                ],
                "observed_at": datetime.now(UTC).isoformat(),
                "run_id": os.environ.get("GITHUB_RUN_ID"),
            }
            try:
                observed["attempts"] = []
                run_id = os.environ.get("GITHUB_RUN_ID", "local")
                response_path = directory / (row["id"] + "-response.json")
                # Retain failed raw responses, including the prior truncated response.
                if response_path.exists():
                    backup = directory / f"{row['id']}-previous-{run_id}-{pass_number}.json"
                    backup.write_bytes(response_path.read_bytes())
                for limit in (512, 2048):
                    actual = copy.deepcopy(payload)
                    actual["generationConfig"]["maxOutputTokens"] = limit
                    prefix = directory / f"{row['id']}-{run_id}-{pass_number}-{limit}"
                    dump(Path(str(prefix) + "-request.json"), actual)
                    response = request_completion(actual, key, observed["attempts"])
                    if key in json.dumps(response):
                        raise RuntimeError("Sensitive response rejected")
                    dump(Path(str(prefix) + "-response.json"), response)
                    dump(response_path, response)
                    observed["model_version"] = response.get("modelVersion")
                    observed["usage"] = response.get("usageMetadata", {})
                    observed["max_output_tokens"] = limit
                    if not observed["model_version"]:
                        raise RuntimeError("Model version not returned")
                    candidates = response.get("candidates") or []
                    if len(candidates) == 1 and candidates[0].get("finishReason") == "MAX_TOKENS" and limit == 512:
                        observed["attempts"].append({"status": "MAX_TOKENS", "max_output_tokens": limit})
                        time.sleep(interval)
                        continue
                    observed["calls"] = select(response, {tool["name"] for tool in tools})
                    break
            except (RuntimeError, KeyError, TypeError, ValueError) as exc:
                observed["errors"].append(str(exc) if isinstance(exc, RuntimeError) else "Invalid response structure")
            rows[row["id"]] = observed
            save()
            print(
                json.dumps(
                    {
                        "arm": label,
                        "id": row["id"],
                        "positive": row["positive"],
                        "calls": observed["calls"],
                        "model_version": observed.get("model_version"),
                        "errors": observed["errors"],
                        "usage": observed.get("usage", {}),
                    }
                ),
                flush=True,
            )
            if observed["errors"]:
                if not all(error.startswith("Gemini HTTP 503:") for error in observed["errors"]):
                    raise SystemExit("Experiment incomplete; non-transient error, stopping")
                consecutive_unavailable += 1
                if consecutive_unavailable >= 3:
                    raise SystemExit("Experiment incomplete; provider remains unavailable")
                # Leave the failed observation in the checkpoint; retry only missing or failed prompts.
                time.sleep(30)
            else:
                consecutive_unavailable = 0
            time.sleep(interval)
    current = ordered()
    save()
    print(json.dumps({"arm": label, "summary": summarize(current)}), flush=True)
    if len(current) != len(prompts) or any(row["errors"] for row in current):
        raise SystemExit("Experiment incomplete; resume from retained checkpoint")
    return current


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--execute", action="store_true", help="Authorise live model requests")
    parser.add_argument("--resume", action="store_true", help="Validate and reuse prior checkpoint")
    parser.add_argument("--interval", type=int, default=12)
    args = parser.parse_args()
    if not args.execute:
        raise SystemExit("Live requests require --execute")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("GEMINI_API_KEY environment secret unavailable")
    if args.interval < 0:
        raise SystemExit("Interval must be nonnegative")
    prompts = load_prompts(PROMPTS)
    # Smoke test contains both a positive and a negative; full run retains all 40 prompts.
    if not args.full:
        prompts = [row for row in prompts if row["id"] in {"1-p1", "1-n1"}]
    args.output.mkdir(parents=True, exist_ok=args.resume)
    baseline = run_arm("baseline", TOOLS, prompts, args.output, key, args.interval)
    if not args.full:
        return
    revised = copy.deepcopy(TOOLS)
    next(tool for tool in revised if tool["name"] == "check_package")["description"] += EXTRA
    time.sleep(args.interval)
    candidate = run_arm("candidate", revised, prompts, args.output, key, args.interval)
    versions = {row["model_version"] for row in baseline + candidate}
    comparison = {
        "model_versions": sorted(versions),
        "same_model_version": len(versions) == 1,
        "change": {"tool": "check_package", "appended": EXTRA},
        "baseline": summarize(baseline),
        "candidate": summarize(candidate),
        "scope": "Gemini MCP routing only; does not measure Claude Code skill loading",
    }
    dump(args.output / "comparison.json", comparison)
    print(json.dumps(comparison), flush=True)
    if len(versions) != 1:
        raise SystemExit("Model version changed during experiment; comparison not valid")


if __name__ == "__main__":
    main()
