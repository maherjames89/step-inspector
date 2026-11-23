"""Pipeline runner: execute a series of ops in one go, feeding outputs into later steps.

This is the small JSON language Claude uses to send a whole sequence in one tool call
(run_pipeline), and the format saved checks will be stored and replayed in. Version 1:

  steps: list of
    {"id": "holes", "op": "get_features", "args": {"of": "solid:12", "kind": "hole"}}
    {"id": "rows", "for_each": "$holes", "as": "item",            # loop over a list
     "steps": [...inner steps, which can use $item...],
     "collect": {"ref": "$item.ref", "margin": "$d.min"}}         # optional record per item

  References inside args / collect / for_each:
    "$name"             the output of step `name` (or a loop variable)
    "$name.a.b"         a field path; on a list it maps over the elements
                        ("$holes.ref" -> list of every hole's ref)
    "$name.a.0"         a numeric segment indexes a list (mapped over a list of lists)
    "text ${name.a}"    a value inserted into a string (e.g. a highlight label)
  No conditionals or code: decisions stay with Claude (or the user, at a decision point).
"""

import re
import time

VERSION = 1
MAX_CALLS = 5000
VIEWER_OPS = {"highlight", "set_visibility", "find_similar", "focus"}   # results the browser applies

_TEMPLATE = re.compile(r"\$\{([A-Za-z_][\w.]*)\}")


class PipelineError(Exception):
    def __init__(self, step_id, message):
        super().__init__(f"step {step_id!r}: {message}")
        self.step_id = step_id


def _lookup(path: str, scope: list, step_id):
    name, *fields = path.split(".")
    for frame in reversed(scope):                  # innermost loop first
        if name in frame:
            value = frame[name]
            break
    else:
        known = sorted({k for f in scope for k in f})
        raise PipelineError(step_id, f"unknown reference ${name} (known: {', '.join(known)})")
    for f in fields:
        value = _field(value, f, path, step_id)
    return value


def _field(value, f, path, step_id):
    if f.isdigit():                                  # index: "$sz.dims_sorted.0"
        if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
            return [_field(v, f, path, step_id) for v in value]
        if isinstance(value, list) and int(f) < len(value):
            return value[int(f)]
        raise PipelineError(step_id, f"${path}: index {f} out of range")
    if isinstance(value, dict):
        if f not in value:
            raise PipelineError(step_id, f"${path}: no field {f!r} (has {', '.join(value)})")
        return value[f]
    if isinstance(value, list):
        return [_field(v, f, path, step_id) for v in value]
    raise PipelineError(step_id, f"${path}: cannot take field {f!r} of {type(value).__name__}")


def _resolve(value, scope, step_id):
    if isinstance(value, str):
        if value.startswith("$") and not value.startswith("${"):
            return _lookup(value[1:], scope, step_id)
        if "${" in value:
            return _TEMPLATE.sub(lambda m: str(_lookup(m.group(1), scope, step_id)), value)
        return value
    if isinstance(value, list):
        return [_resolve(v, scope, step_id) for v in value]
    if isinstance(value, dict):
        return {k: _resolve(v, scope, step_id) for k, v in value.items()}
    return value


def run(model, steps: list, ops: dict) -> dict:
    """Run steps against a model. Returns {"results": {id: output}, "viewer": [...],
    "trace": [...]} or, on failure, the same plus "error" and "failed_step"."""
    state = {"calls": 0, "trace": [], "viewer": []}
    results: dict = {}

    def run_steps(step_list, scope, out):
        for step in step_list:
            sid = step.get("id")
            if not sid:
                raise PipelineError("?", "every step needs an id")
            if "for_each" in step:
                items = _resolve(step["for_each"], scope, sid)
                if not isinstance(items, list):
                    raise PipelineError(sid, "for_each must resolve to a list")
                var = step.get("as", "item")
                records = []
                t0 = time.time()
                for item in items:
                    frame = {var: item}
                    run_steps(step.get("steps", []), scope + [frame], frame)
                    if "collect" in step:
                        records.append(_resolve(step["collect"], scope + [frame], sid))
                    else:
                        records.append({k: v for k, v in frame.items()})
                out[sid] = records
                state["trace"].append({"id": sid, "for_each": len(items),
                                       "ms": round((time.time() - t0) * 1000)})
            else:
                name = step.get("op")
                if name not in ops or name == "run_pipeline":
                    raise PipelineError(sid, f"unknown op {name!r}")
                state["calls"] += 1
                if state["calls"] > MAX_CALLS:
                    raise PipelineError(sid, f"more than {MAX_CALLS} op calls")
                args = _resolve(step.get("args", {}), scope, sid)
                t0 = time.time()
                try:
                    value = ops[name](model, **args)
                except (ValueError, TypeError, KeyError) as e:
                    raise PipelineError(sid, f"{name} failed: {e}")
                if isinstance(value, dict) and "error" in value:
                    raise PipelineError(sid, f"{name}: {value['error']}")
                out[sid] = value
                if len(scope) == 1:                # top level only: loop steps would flood it
                    state["trace"].append({"id": sid, "op": name,
                                           "ms": round((time.time() - t0) * 1000)})
                if name in VIEWER_OPS:
                    state["viewer"].append({"op": name, "result": value})

    try:
        run_steps(steps, [results], results)
    except PipelineError as e:
        return {"error": str(e), "failed_step": e.step_id, "results": results,
                "viewer": state["viewer"], "trace": state["trace"]}
    return {"results": results, "viewer": state["viewer"], "trace": state["trace"],
            "calls": state["calls"]}
