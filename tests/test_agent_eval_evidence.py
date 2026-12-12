"""Check the committed live evidence offline; no provider calls."""

import json
from pathlib import Path

from test_agent_eval import evaluation

RESULTS = Path(__file__).resolve().parent / "agent-evals" / "results" / "2026-12-12"


def test_recorded_comparison_matches_raw_selections():
    comparison = json.loads((RESULTS / "comparison.json").read_text(encoding="utf-8"))
    prompts = evaluation.load_prompts(evaluation.PROMPTS)
    assert comparison["same_model_version"]
    for arm in ("baseline", "candidate"):
        directory = RESULTS / arm
        report = json.loads((directory / "results.json").read_text(encoding="utf-8"))
        raw = {
            item["file"]: item["response"]
            for line in (directory / "responses.jsonl").read_text(encoding="utf-8").splitlines()
            if (item := json.loads(line))
        }
        assert len(report["rows"]) == len(prompts) == 40
        for row, prompt in zip(report["rows"], prompts, strict=True):
            assert all(row[key] == value for key, value in prompt.items())
            assert not row["errors"]
            response = raw[row["id"] + "-response.json"]
            assert response["modelVersion"] == row["model_version"]
            assert response["candidates"][0]["finishReason"] == "STOP"
            calls = [
                part["functionCall"]["name"]
                for part in response["candidates"][0]["content"].get("parts", [])
                if "functionCall" in part
            ]
            assert calls == row["calls"]
        assert evaluation.summarize(report["rows"]) == report["summary"] == comparison[arm]
    assert comparison["baseline"]["all"]["false_trigger_rate"] == 0
    assert comparison["candidate"]["all"]["false_trigger_rate"] == 0.05
    assert comparison["baseline"]["all"]["appropriate_rate"] == 0.85
    assert comparison["candidate"]["all"]["appropriate_rate"] == 0.8
