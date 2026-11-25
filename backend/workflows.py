"""Saved workflows (macros): a pipeline plus its inputs, stored as JSON, replayed with no model.

Any repeated multi-step task can be a workflow: a check (ends in pass/fail), an extraction
(a table, optionally exported), a report, a view setup (hide/isolate/highlight), a measurement.

File format (workflows/<name>.json):
  {"name": "edge-margin", "title": "Hole edge margin", "description": "...", "version": 1,
   "inputs": [
     {"name": "part", "kind": "solid", "description": "the part to check"},
     {"name": "min_ratio", "kind": "number", "description": "minimum edge distance / D",
      "default": 2.0}],                 # "default" present only if the user chose to keep one
   "steps": [... pipeline v1 steps, using "$inputs.part" etc ...],
   "table": "$low.kept",               # optional: what to show as the results table
   "created": "2026-11-22T..."}

Input kinds: "solid" (one solid ref, from the user's selection), "solids" (a list of refs, from
the selection), "number", "text". Selections never have defaults. No input is ever assumed:
a run with a missing required input is refused, listing what is missing.
"""

import json
import re
import time
from pathlib import Path

import pipeline

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "workflows"
KINDS = {"solid", "solids", "number", "text"}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def _path(name: str) -> Path:
    return WORKFLOWS_DIR / f"{name}.json"


def validate(check: dict) -> list:
    """Problems with a workflow definition (empty list = fine)."""
    errs = []
    if not NAME_RE.match(check.get("name", "")):
        errs.append("name must be lowercase letters, digits and dashes (e.g. edge-margin)")
    if not check.get("description"):
        errs.append("description is required")
    names = set()
    for inp in check.get("inputs", []):
        n = inp.get("name", "")
        if not re.match(r"^[a-z_][a-z0-9_]*$", n):
            errs.append(f"input name {n!r} must be lowercase identifier-style")
        if n in names:
            errs.append(f"input {n!r} is declared twice")
        names.add(n)
        if inp.get("kind") not in KINDS:
            errs.append(f"input {n!r}: kind must be one of {sorted(KINDS)}")
        if inp.get("kind") in ("solid", "solids") and "default" in inp:
            errs.append(f"input {n!r}: selections cannot have a default")
    used = set(re.findall(r"\$\{?inputs\.([a-z_][a-z0-9_]*)", json.dumps(check.get("steps", []))))
    for n in sorted(used - names):
        errs.append(f"steps use $inputs.{n} but no such input is declared")
    for n in sorted(names - used):
        errs.append(f"input {n!r} is declared but never used by the steps")
    if not check.get("steps"):
        errs.append("steps are required")
    if re.search(r'"(solid|face|edge|feature):\d', json.dumps(check.get("steps", []))):
        errs.append("steps contain fixed refs (solid:N, face:N...): make the part an input instead, "
                    "since numbering changes between files")
    return errs


def resolve_inputs(check: dict, given: dict, selection: list) -> tuple[dict, list, list]:
    """-> (values, missing, used): fill inputs from given values, the selection and defaults.
    `used` describes where each value came from, for the report."""
    values, missing, used = {}, [], []
    for inp in check["inputs"]:
        n, kind = inp["name"], inp["kind"]
        if kind in ("solid", "solids"):
            if kind == "solid" and len(selection) == 1:
                values[n] = selection[0]
            elif kind == "solids" and selection:
                values[n] = list(selection)
            else:
                missing.append({"name": n, "kind": kind, "description": inp.get("description", ""),
                                "reason": "select exactly one part" if kind == "solid" else "select parts"})
                continue
            used.append({"name": n, "value": values[n], "source": "selection"})
        elif n in given and given[n] not in ("", None):
            v = given[n]
            if kind == "number":
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    missing.append({"name": n, "kind": kind, "description": inp.get("description", ""),
                                    "reason": f"{given[n]!r} is not a number"})
                    continue
            values[n] = v
            used.append({"name": n, "value": v, "source": "entered"})
        elif "default" in inp:
            values[n] = inp["default"]
            used.append({"name": n, "value": inp["default"], "source": "default"})
        else:
            missing.append({"name": n, "kind": kind, "description": inp.get("description", ""),
                            "reason": "required"})
    return values, missing, used


def results_table(check: dict, run: dict):
    """Rows for the results table: the check's `table` ref, else the last list of records."""
    if check.get("table"):
        try:
            return pipeline._lookup(check["table"].lstrip("$"), [run["results"]], "table")
        except pipeline.PipelineError:
            return None
    for step in reversed(check["steps"]):
        out = run["results"].get(step["id"])
        if isinstance(out, list) and out and isinstance(out[0], dict):
            return out
        if isinstance(out, dict):
            for v in out.values():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    return v
    return None


def save(check: dict) -> None:
    WORKFLOWS_DIR.mkdir(exist_ok=True)
    check = {"version": pipeline.VERSION, **check,
             "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _path(check["name"]).write_text(json.dumps(check, indent=2))


def load(name: str) -> dict:
    p = _path(name)
    if not p.exists():
        raise KeyError(f"No saved workflow named {name!r}.")
    return json.loads(p.read_text())


def list_all() -> list:
    out = []
    for p in sorted(WORKFLOWS_DIR.glob("*.json")) if WORKFLOWS_DIR.exists() else []:
        c = json.loads(p.read_text())
        out.append({"name": c["name"], "title": c.get("title", c["name"]),
                    "description": c["description"], "inputs": c["inputs"]})
    return out
