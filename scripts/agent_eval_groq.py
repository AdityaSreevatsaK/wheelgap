"""Fork-only exploratory Groq MCP first-tool selection; not Claude skill evaluation."""

from __future__ import annotations

import argparse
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

URL = "https://api.groq.com/openai/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_completion(payload, key):
    opener = urllib.request.build_opener(NoRedirect)
    for attempt in range(3):
        request = urllib.request.Request(
            URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + key,
                "Content-Type": "application/json",
                "User-Agent": "wheelgap-agent-eval/0.1",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with opener.open(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            # No response body or request headers in logs, since credentials must never be published.
            if exc.code == 429 and attempt < 2:
                delay = exc.headers.get("Retry-After", "30")
                try:
                    delay = min(90, max(5, float(delay)))
                except ValueError:
                    delay = 30
                print("Rate limited; bounded retry.", flush=True)
                time.sleep(delay)
                continue
            # Classify known errors without recording arbitrary provider text.
            body = exc.read(16384).decode("utf-8", errors="replace")
            category = "unclassified"
            if "1010" in body and "error code" in body.lower():
                category = "edge client rejection"
            else:
                try:
                    detail = json.loads(body).get("error", {})
                    for field in ("code", "type"):
                        value = detail.get(field)
                        if value in {
                            "permissions_error", "model_permission_blocked_org", "model_permission_blocked_project",
                            "model_terms_required", "invalid_api_key", "rate_limit_exceeded",
                            "model_not_found", "invalid_request_error", "tool_use_failed",
                        }:
                            category = value
                            break
                except (ValueError, AttributeError):
                    pass
            raise RuntimeError(f"Groq HTTP {exc.code}: {category}") from None
        except (OSError, ValueError):
            raise RuntimeError("Groq connection or response error") from None
    raise RuntimeError("Retry limit reached")


def compact_schema(value):
    """Remove parameter prose only; keep all names, types, required fields and constraints."""
    if isinstance(value, dict):
        return {key: compact_schema(item) for key, item in value.items() if key != "description"}
    if isinstance(value, list):
        return [compact_schema(item) for item in value]
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--full", action="store_true", help="40 prompts; explicitly authorised only")
    args = parser.parse_args()
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise SystemExit("GROQ_API_KEY environment secret unavailable")
    rows = load_prompts(PROMPTS)
    if not args.full:
        rows = [row for row in rows if row["id"] in {"1-p1", "1-n1"}]
    # Exact top-level descriptions; compact parameter schemas to fit the account token limit.
    tools = [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": compact_schema(tool["inputSchema"]),
            },
        }
        for tool in TOOLS
    ]
    config = {
        "model": MODEL,
        "temperature": 0,
        "reasoning_effort": "low",
        "max_completion_tokens": 512,
        "tool_choice": "auto",
        "tools": tools,
    }
    output = args.output
    output.mkdir(parents=True, exist_ok=False)
    meta = {
        "date": datetime.now(UTC).isoformat(),
        "provider": "Groq",
        "model_requested": MODEL,
        "model_revision": "Provider model ID only; immutable deployment revision not exposed",
        "surface": "MCP first-choice function calling, not Claude Code or skill loading",
        "schema_variant": "compact: parameter descriptions omitted, exact top-level tool descriptions retained",
        "source_revision": os.environ.get("GITHUB_SHA"),
        "prompt_sha256": hashlib.sha256(PROMPTS.read_bytes()).hexdigest(),
        "skill": SKILL.read_text(encoding="utf-8"),
        "skill_exposed": False,
        "mcp_tools": TOOLS,
        "instructions": INSTRUCTIONS,
        "settings": config,
        "planned_prompts": len(rows),
    }
    dump(output / "metadata.json", meta)
    results = []
    for row in rows:
        payload = {
            **config,
            "messages": [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": row["prompt"]},
            ],
        }
        dump(output / (row["id"] + "-request.json"), payload)
        observed = {**row, "expected": row["expected_tools"], "calls": [], "errors": []}
        try:
            response = request_completion(payload, key)
            # Raw model responses contain only synthetic prompts / model output; never save credentials.
            if key in json.dumps(response):
                raise RuntimeError("Sensitive response rejected")
            dump(output / (row["id"] + "-response.json"), response)
            choice = response["choices"][0]
            observed["observed_model"] = response.get("model")
            observed["system_fingerprint"] = response.get("system_fingerprint")
            observed["usage"] = response.get("usage", {})
            observed["finish_reason"] = choice.get("finish_reason")
            if observed["observed_model"] != MODEL:
                observed["errors"].append("Unexpected model")
            if choice.get("finish_reason") not in {"stop", "tool_calls"}:
                observed["errors"].append("Incomplete response")
            calls = choice["message"].get("tool_calls") or []
            observed["calls"] = [call["function"]["name"] for call in calls]
            if any(name not in {tool["name"] for tool in TOOLS} for name in observed["calls"]):
                observed["errors"].append("Unknown tool")
            if choice.get("finish_reason") == "tool_calls" and not calls:
                observed["errors"].append("Missing tool call")
        except (RuntimeError, KeyError, IndexError, TypeError, ValueError) as exc:
            observed["errors"].append(str(exc) if isinstance(exc, RuntimeError) else "Invalid response structure")
        results.append(observed)
        report = {**meta, "rows": results, "summary": summarize(results)}
        dump(output / "results.json", report)
        print(json.dumps({
            "id": row["id"],
            "positive": row["positive"],
            "calls": observed["calls"],
            "errors": observed["errors"],
            "usage": observed.get("usage", {}),
        }), flush=True)
        if observed["errors"]:
            raise SystemExit("Incomplete experiment; inspect saved result")
        if args.full:
            time.sleep(65)  # avoid request bursts; full run still subject to account token/day quota
    print(json.dumps(summarize(results), indent=2), flush=True)


if __name__ == "__main__":
    main()
