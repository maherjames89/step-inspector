"""Shared fixtures.

The generated parts in samples/generated/ come with JSON answer keys written by the same
script that built them (tools/generate_*.py), so they are the oracle: a test loads a part,
runs a tool or a saved workflow on it, and compares with the key.

Run:  uv run --project backend pytest tests
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from model import Model  # noqa: E402
import ops  # noqa: E402
import pipeline  # noqa: E402
import workflows  # noqa: E402

SAMPLES = ROOT / "samples" / "generated"

_models: dict[str, Model] = {}


def load_part(name: str) -> Model:
    """Each part is parsed once per test session; parsing and meshing are the slow part."""
    if name not in _models:
        _models[name] = Model(str(SAMPLES / f"{name}.step"))
    return _models[name]


@pytest.fixture(scope="session")
def hole_plate():
    return load_part("hole_plate")


@pytest.fixture(scope="session")
def floor_panel():
    return load_part("floor_panel")


@pytest.fixture(scope="session")
def housing():
    return load_part("sensor_housing")


@pytest.fixture(scope="session")
def housing_rev_b():
    return load_part("sensor_housing_rev_b")


@pytest.fixture(scope="session")
def stringer_panel():
    return load_part("stringer_frame_panel")


def answer_key(name: str) -> dict:
    return json.loads((SAMPLES / f"{name}.json").read_text())


def run_workflow(model, name: str, part: str = "solid:1", **given) -> dict:
    """Replay a saved workflow the way the app does (no model in the loop): the part comes
    from the selection, numbers from `given` or the workflow's defaults."""
    wf = workflows.load(name)
    values, missing, _ = workflows.resolve_inputs(wf, given, [part])
    assert not missing, missing
    run = pipeline.run(model, wf["steps"], ops.OPS, values)
    assert "error" not in run, run["error"]
    run["table"] = workflows.results_table(wf, run)
    return run
