"""Validate and compact a completed evaluation artefact into reproducible evidence."""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path
from zipfile import ZipFile

ARTIFACT_ID = 16611432110
DIGEST = "c9bb6fa27db2503311e4a3a3818a64f9d84c6a18e75ecebf0041cfd57629f91a"
SOURCE = "09bb639fd79e3df5d44f8eb2fa8c24625d5b556d"
MODEL = "gemini-3.5-flash-lite"
EXTRA = (
    " Use before adding or upgrading a Python dependency, even when the request does not explicitly mention wheels; "
    "do not use for unrelated changes to code that merely imports an existing dependency."
)


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def main():
    archive, repo = map(Path, sys.argv[1:])
    if hashlib.sha256(archive.read_bytes()).hexdigest() != DIGEST:
        raise SystemExit("Artefact digest mismatch")
    sys.path.insert(0, str(repo / "scripts"))
    from agent_eval import load_prompts, summarize
    from wheelgap.mcp import INSTRUCTIONS, TOOLS

    prompts_path = repo / "tests/agent-evals/prompts.jsonl"
    prompts = load_prompts(prompts_path)
    expected_hash = hashlib.sha256(prompts_path.read_bytes()).hexdigest()
    destination = repo / "tests/agent-evals/results/2026-12-12"
    destination.mkdir(parents=True, exist_ok=False)
    allowed = {tool["name"] for tool in TOOLS}
    reports = {}
    with ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(set(names)) or sum(item.file_size for item in z.infolist()) > 40_000_000:
            raise SystemExit("Unexpected archive contents")
        def load(name):
            return json.loads(z.read(name))
        comparison = load("comparison.json")
        assert comparison["same_model_version"] and comparison["model_versions"] == [MODEL]
        for arm in ("baseline", "candidate"):
            report = load(arm + "/results.json")
            assert report["requested_model"] == MODEL
            assert report["prompt_sha256"] == expected_hash
            assert report["planned_prompts"] == 40
            assert report["skill_exposed"] is False
            assert report["skill"] == (repo / "integrations/claude-code/skills/check-wheels/SKILL.md").read_text()
            expected_tools = copy.deepcopy(TOOLS)
            if arm == "candidate":
                next(t for t in expected_tools if t["name"] == "check_package")["description"] += EXTRA
            assert report["mcp_tools"] == expected_tools
            settings = report["settings"]
            assert settings["systemInstruction"]["parts"][0]["text"] == INSTRUCTIONS
            assert settings["tools"][0]["functionDeclarations"] == [
                {"name": t["name"], "description": t["description"], "parametersJsonSchema": t["inputSchema"]}
                for t in expected_tools
            ]
            assert settings["generationConfig"]["maxOutputTokens"] == 512
            assert report["output_retry_policy"]["retry_max_output_tokens"] == 2048
            rows = report["rows"]
            assert len(rows) == len(prompts) == 40
            for row, prompt in zip(rows, prompts, strict=True):
                assert all(row[key] == value for key, value in prompt.items())
                assert row["expected"] == prompt["expected_tools"] and not row["errors"]
                assert row["model_version"] == MODEL
                raw = load(arm + "/" + row["id"] + "-response.json")
                assert raw["modelVersion"] == MODEL
                assert raw["candidates"][0]["finishReason"] == "STOP"
                calls = [
                    part["functionCall"]["name"]
                    for part in raw["candidates"][0]["content"].get("parts", [])
                    if "functionCall" in part
                ]
                assert calls == row["calls"] and set(calls) <= allowed
                assert load(arm + "/" + row["id"] + "-request.json") == [
                    {"role": "user", "parts": [{"text": prompt["prompt"]}]}
                ]
            assert summarize(rows) == report["summary"] == comparison[arm]
            target = destination / arm
            target.mkdir()
            write(target / "results.json", report)
            # Preserve every response including truncated attempts and prior responses.
            # Exact request settings are in results.json, with per-attempt token overrides
            # in the request log. Repeated large schemas are not duplicated.
            with (target / "responses.jsonl").open("w", encoding="utf-8") as out:
                for name in sorted(names):
                    if not name.startswith(arm + "/") or not name.endswith(".json"):
                        continue
                    filename = name.split("/")[-1]
                    if filename.endswith("-response.json") or "-previous-" in filename:
                        data = load(name)
                        out.write(json.dumps({"file": filename, "response": data}, ensure_ascii=True) + "\n")
            with (target / "requests.jsonl").open("w", encoding="utf-8") as out:
                for name in sorted(names):
                    if name.startswith(arm + "/") and name.endswith("-request.json"):
                        data = load(name)
                        if isinstance(data, dict):
                            actual = dict(data)
                            contents = actual.pop("contents")
                            config = copy.deepcopy(settings)
                            config["generationConfig"]["maxOutputTokens"] = actual["generationConfig"]["maxOutputTokens"]
                            assert config == actual
                            record = {"file": name.split("/")[-1], "contents": contents,
                                      "max_output_tokens": actual["generationConfig"]["maxOutputTokens"]}
                        else:
                            record = {"file": name.split("/")[-1], "contents": data, "shared_settings": True}
                        out.write(json.dumps(record, ensure_ascii=True) + "\n")
            reports[arm] = report
        baseline_config = reports["baseline"]["settings"]
        candidate_config = copy.deepcopy(reports["candidate"]["settings"])
        tool = next(t for t in candidate_config["tools"][0]["functionDeclarations"] if t["name"] == "check_package")
        assert tool["description"].endswith(EXTRA)
        tool["description"] = tool["description"][:-len(EXTRA)]
        assert baseline_config == candidate_config
        write(destination / "comparison.json", comparison)
        write(destination / "provenance.json", {
            "workflow_run": 48959295089,
            "artefact_id": ARTIFACT_ID,
            "artefact_sha256": DIGEST,
            "final_run_source_revision": SOURCE,
            "prompt_sha256": expected_hash,
            "retention": "Results and all raw responses retained as JSON/JSONL; repeated request configuration deduplicated.",
            "decision": "Reject candidate description; baseline retains higher appropriate-tool rate and lower false-trigger rate.",
        })
    print("Verified 80/80 raw observations and summaries; archived evidence.")


if __name__ == "__main__":
    main()
