"""The pipeline language and saved-workflow rules, with stub ops and no CAD file.

These are pure unit tests: they need no Open Cascade and run in milliseconds.
"""

import json

import pytest

import pipeline
import workflows
from ops import ToolError
from conftest import ROOT

# Stub ops with the real signature op(model, **params).
OPS = {
    "holes": lambda model: [{"ref": "feature:1.1", "d": 6.0, "xy": [0, 0]},
                            {"ref": "feature:1.2", "d": 8.0, "xy": [5, 9]}],
    "double": lambda model, x: x * 2,
    "echo": lambda model, **kw: kw,
    "fails": lambda model: (_ for _ in ()).throw(ToolError("no such solid")),
    "raises": lambda model: 1 / 0,
    "highlight": lambda model, refs, label: {"face_ids": [1], "label": label},
    "run_pipeline": lambda model, steps: {},
}


def run(steps, inputs=None):
    return pipeline.run(None, steps, OPS, inputs)


def test_references_map_over_lists_and_index_with_numbers():
    r = run([{"id": "h", "op": "holes"},
             {"id": "e", "op": "echo", "args": {"refs": "$h.ref", "first": "$h.0.d", "ys": "$h.xy.1"}}])
    assert r["results"]["e"] == {"refs": ["feature:1.1", "feature:1.2"], "first": 6.0, "ys": [0, 9]}


def test_string_templates_and_inputs():
    r = run([{"id": "h", "op": "holes"},
             {"id": "e", "op": "echo", "args": {"label": "${inputs.n} of ${h.0.ref}"}}], {"n": 2})
    assert r["results"]["e"]["label"] == "2 of feature:1.1"


def test_for_each_collects_one_record_per_item():
    r = run([{"id": "h", "op": "holes"},
             {"id": "rows", "for_each": "$h", "steps": [{"id": "dd", "op": "double", "args": {"x": "$item.d"}}],
              "collect": {"ref": "$item.ref", "twice": "$dd"}}])
    assert r["results"]["rows"] == [{"ref": "feature:1.1", "twice": 12.0}, {"ref": "feature:1.2", "twice": 16.0}]
    assert r["calls"] == 3


def test_viewer_ops_are_collected_for_the_browser():
    r = run([{"id": "s", "op": "highlight", "args": {"refs": [], "label": "x"}}])
    assert r["viewer"] == [{"op": "highlight", "result": {"face_ids": [1], "label": "x"}}]


@pytest.mark.parametrize("steps, failed, message", [
    ([{"id": "a", "op": "nope"}], "a", "unknown op"),
    ([{"id": "a", "op": "run_pipeline", "args": {"steps": []}}], "a", "unknown op"),
    ([{"id": "a", "op": "echo", "args": {"x": "$missing"}}], "a", "unknown reference"),
    ([{"id": "a", "op": "holes"}, {"id": "b", "op": "echo", "args": {"x": "$a.depth"}}], "b", "no field 'depth'"),
    ([{"id": "a", "op": "fails"}], "a", "no such solid"),
    ([{"id": "a", "op": "raises"}], "a", "ZeroDivisionError"),
])
def test_failures_name_the_step_and_the_real_cause(steps, failed, message):
    r = run(steps)
    assert r["failed_step"] == failed
    assert message in r["error"]


def test_call_limit(monkeypatch):
    monkeypatch.setattr(pipeline, "MAX_CALLS", 3)
    r = run([{"id": "loop", "for_each": [1, 2, 3, 4], "steps": [{"id": "d", "op": "double", "args": {"x": "$item"}}]}])
    assert "more than 3 op calls" in r["error"]


# --------------------------------------------------------------------------- workflows

SAVED = sorted((ROOT / "workflows").glob("*.json"))


@pytest.mark.parametrize("path", SAVED, ids=[p.stem for p in SAVED])
def test_saved_workflows_are_valid(path):
    assert workflows.validate(json.loads(path.read_text())) == []


def _check(**over):
    check = {"name": "edge-margin", "description": "d", "steps": [
        {"id": "a", "op": "echo", "args": {"p": "$inputs.part", "r": "$inputs.ratio"}}],
        "inputs": [{"name": "part", "kind": "solid"}, {"name": "ratio", "kind": "number", "default": 2}]}
    check.update(over)
    return check


def test_validate_rejects_fixed_refs_and_unused_inputs():
    bad = _check(steps=[{"id": "a", "op": "echo", "args": {"p": "solid:3"}}])
    errs = " ".join(workflows.validate(bad))
    assert "fixed refs" in errs and "never used" in errs


def test_resolve_inputs_from_selection_entry_and_default():
    values, missing, used = workflows.resolve_inputs(_check(), {"ratio": "2.5"}, ["solid:4"])
    assert values == {"part": "solid:4", "ratio": 2.5} and missing == []
    values, _, used = workflows.resolve_inputs(_check(), {}, ["solid:4"])
    assert values["ratio"] == 2 and used[-1]["source"] == "default"


def test_resolve_inputs_reports_what_is_missing():
    _, missing, _ = workflows.resolve_inputs(_check(), {"ratio": "abc"}, [])
    assert [m["name"] for m in missing] == ["part", "ratio"]
    assert "not a number" in missing[1]["reason"]
