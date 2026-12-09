"""Offline checks for the manual agent-selection benchmark."""

import importlib.util
import json
from pathlib import Path

from wheelgap.mcp import TOOLS

ROOT = Path(__file__).resolve().parents[1]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


evaluation = load_script("agent_eval")
stub = load_script("agent_eval_stub")


def test_balanced_prompts_and_real_tool_names():
    rows = evaluation.load_prompts(evaluation.PROMPTS)
    names = {tool["name"] for tool in TOOLS}
    assert all(set(row["expected_tools"]) <= names for row in rows)
    assert len({row["group"] for row in rows}) == 4
    assert all(sum(row["positive"] for row in rows if row["group"] == group) == 5 for group in {
        row["group"] for row in rows
    })


def transcript(surface, name):
    init = {
        "type": "system",
        "subtype": "init",
        "model": "model-version",
        "skills": ["check-wheels"],
        "mcp_servers": [{"name": "wheelgap", "status": "connected"}],
    }
    content = [{"type": "text", "text": "I called a tool"}]
    if name:
        content.append({"type": "tool_use", "name": name, "input": {"skill": "check-wheels"}})
    events = [
        init,
        {"type": "assistant", "message": {"content": content}},
        {"type": "result", "subtype": "success", "is_error": False},
    ]
    return evaluation.selection("\n".join(json.dumps(event) for event in events), surface, "model-version", 0)


def test_selection_counts_events_not_claims():
    assert transcript("mcp", None)["calls"] == []
    assert transcript("mcp", "mcp__wheelgap__check_package")["calls"] == ["check_package"]
    assert transcript("skill", "Skill")["calls"] == ["check-wheels"]
    assert transcript("mcp", "Skill")["calls"] == []
    assert evaluation.selection("", "mcp", "model-version", 1)["errors"]


def test_metrics_exclude_errors_and_show_denominators():
    rows = [
        {"group": "a", "positive": True, "expected": ["check_package"], "calls": ["check_package"], "errors": []},
        {"group": "a", "positive": True, "expected": ["check_package"], "calls": ["check_dist"], "errors": []},
        {"group": "a", "positive": False, "expected": [], "calls": ["check_package"], "errors": []},
        {"group": "a", "positive": False, "expected": [], "calls": [], "errors": ["timeout"]},
    ]
    score = evaluation.summarize(rows)["all"]
    assert score["planned"] == 4
    assert score["completed"] == 3
    assert score["errors"] == 1
    assert score["hit_rate"] == 1
    assert score["appropriate_rate"] == 0.5
    assert score["false_trigger_rate"] == 1
    assert evaluation.summarize(rows[:2])["all"]["false_trigger_rate"] is None


def test_stub_advertises_schema_without_execution():
    schema = {"tools": TOOLS, "instructions": "Test"}
    listed = stub.respond({"id": 1, "method": "tools/list"}, schema)
    assert listed["result"]["tools"] == TOOLS
    called = stub.respond(
        {"id": 2, "method": "tools/call", "params": {"name": "check_package", "arguments": {}}},
        schema,
    )
    assert "no compatibility checks" in called["result"]["content"][0]["text"]
    assert stub.respond({"method": "notifications/initialized"}, schema) is None
