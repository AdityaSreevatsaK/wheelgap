"""Manual fork-only Gemini MCP first-tool experiment, not a Claude Code skill evaluation."""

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
            if status in {"INVALID_ARGUMENT", "RESOURCE_EXHAUSTED", "PERMISSION_DENIED", "NOT_FOUND",
                          "UNAUTHENTICATED", "FAILED_PRECONDITION", "UNAVAILABLE"}:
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
            time.sleep(15 * (2 ** number))
    raise RuntimeError("Retry limit reached")


def declarations(tools):
    return [
        {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["inputSchema"]}
        for t in tools
    ]


def select(response, allowed):
    candidates = response.get("candidates") or []
    if len(candidates) != 1:
        raise RuntimeError("Expected exactly one candidate")
    candidate = candidates[0]
    if candidate.get("finishReason") != "STOP":
        raise RuntimeError("Generation did not finish normally")
    calls = [part["functionCall"] for part in candidate.get("content", {}).get("parts", []) if "functionCall" in part]
    names = [call["name"] for call in calls]
    if any(name not in allowed for name in names):
        raise RuntimeError("Unexpected function name")
    return names


def run_arm(label, tools, prompts, output, key, interval):
    directory = output / label
    directory.mkdir()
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
    dump(directory / "metadata.json", meta)
    rows = []
    for row in prompts:
        payload = {**config, "contents": [{"role": "user", "parts": [{"text": row["prompt"]}]}]}
        # Store exact shared config once and each individual user request separately.
        dump(directory / (row["id"] + "-request.json"), payload["contents"])
        observed = {**row, "expected": row["expected_tools"], "calls": [], "errors": []}
        try:
            observed["attempts"] = []
            response = request_completion(payload, key, observed["attempts"])
            if key in json.dumps(response):
                raise RuntimeError("Sensitive response rejected")
            dump(directory / (row["id"] + "-response.json"), response)
            observed["model_version"] = response.get("modelVersion")
            observed["usage"] = response.get("usageMetadata", {})
            if not observed["model_version"]:
                raise RuntimeError("Model version not returned")
            observed["calls"] = select(response, {tool["name"] for tool in tools})
        except (RuntimeError, KeyError, TypeError, ValueError) as exc:
            observed["errors"].append(str(exc) if isinstance(exc, RuntimeError) else "Invalid response structure")
        rows.append(observed)
        report = {**meta, "rows": rows, "summary": summarize(rows)}
        dump(directory / "results.json", report)
        print(json.dumps({
            "arm": label, "id": row["id"], "positive": row["positive"], "calls": observed["calls"],
            "model_version": observed.get("model_version"), "errors": observed["errors"],
            "usage": observed.get("usage", {}),
        }), flush=True)
        if observed["errors"]:
            raise SystemExit("Experiment incomplete; stopping on first error rather than exceeding quotas")
        if len(rows) < len(prompts):
            time.sleep(interval)
    print(json.dumps({"arm": label, "summary": summarize(rows)}), flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--interval", type=int, default=12)
    args = parser.parse_args()
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise SystemExit("GEMINI_API_KEY environment secret unavailable")
    if args.interval < 0:
        raise SystemExit("Interval must be nonnegative")
    prompts = load_prompts(PROMPTS)
    # Smoke test contains both a positive and a negative; full run retains all 40 prompts.
    if not args.full:
        prompts = [row for row in prompts if row["id"] in {"1-p1", "1-n1"}]
    args.output.mkdir(parents=True, exist_ok=False)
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
