"""Pipeline runner: execute a series of ops in one go, feeding outputs into later steps.

This is the small JSON language Claude uses to send a whole sequence in one tool call
(run_pipeline), and the format saved workflows are stored and replayed in. Version 1:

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

from ops.registry import ToolError

VERSION = 1
MAX_CALLS = 5000
VIEWER_OPS = {"highlight", "set_visibility", "find_similar", "focus", "export", "wall_thickness"}   # results the browser applies
NOT_IN_PIPELINES = {"run_pipeline", "save_workflow", "list_workflows"}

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


# --------------------------------------------------------------------------- step logs
#
# One standard record per step, written by the runner so every op is logged the same way:
#   {"step", "op", "status": "ok" | "error", "args", "output", "notes", "warnings", "ms"}
# Outputs are compacted (count, a few samples, min/max/mean per numeric field) so a summary
# call can read the log of a 400-item run cheaply. Loops log once, with per-inner-step totals.

SAMPLE = 3


def _short(v, depth=0):
    """A small, readable stand-in for any value."""
    if isinstance(v, str):
        return v if len(v) <= 80 else v[:77] + "..."
    if isinstance(v, list):
        if len(v) <= SAMPLE and depth < 2:
            return [_short(x, depth + 1) for x in v]
        return f"{len(v)} items"
    if isinstance(v, dict):
        if depth >= 2:
            return f"{{{len(v)} fields}}"
        return {k: _short(x, depth + 1) for k, x in list(v.items())[:12]}
    return v


def _field_stats(rows: list) -> dict:
    stats = {}
    for key in rows[0].keys() if rows and isinstance(rows[0], dict) else []:
        vals = [r.get(key) for r in rows if isinstance(r, dict)]
        nums = [x for x in vals if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if nums and len(nums) == len(vals):
            stats[key] = {"min": min(nums), "max": max(nums), "mean": round(sum(nums) / len(nums), 4)}
    return stats


def compact(value) -> dict:
    """Compact description of an op's output for the log."""
    if isinstance(value, list):
        out = {"type": "list", "count": len(value), "sample": [_short(x, 1) for x in value[:SAMPLE]]}
        stats = _field_stats(value)
        if stats:
            out["fields"] = stats
        elif value and all(isinstance(x, (int, float)) for x in value):
            out["fields"] = {"value": {"min": min(value), "max": max(value),
                                       "mean": round(sum(value) / len(value), 4)}}
        return out
    if isinstance(value, dict):
        out = {"type": "object", "fields": {}}
        for k, v in value.items():
            if k == "notes":
                continue
            if isinstance(v, list) and len(v) > SAMPLE:
                entry = {"count": len(v), "sample": [_short(x, 1) for x in v[:SAMPLE]]}
                stats = _field_stats(v)
                if stats:
                    entry["fields"] = stats
                out["fields"][k] = entry
            else:
                out["fields"][k] = _short(v, 0)
        return out
    return {"type": type(value).__name__, "value": _short(value)}


def _warnings(value) -> list:
    w = []
    if isinstance(value, list) and not value:
        w.append("empty result")
    if isinstance(value, dict):
        # A filter that keeps nothing is a normal outcome (e.g. "no holes fail"), not a warning;
        # empty results from finding or measuring things are.
        for k in ("matches", "match_ids", "pairs", "ranked"):
            if k in value and isinstance(value[k], list) and not value[k]:
                w.append(f"empty {k}")
    return w


def _notes(value) -> list:
    return list(value.get("notes", [])) if isinstance(value, dict) else []


def _loop_record(sid, items, inner_logs, records, ms):
    """Aggregate a loop's inner step records into one entry."""
    per_step: dict = {}
    for rec in inner_logs:
        agg = per_step.setdefault(rec["step"], {"op": rec.get("op"), "calls": 0, "errors": 0,
                                                "empty": 0, "ms": 0})
        agg["calls"] += 1
        agg["ms"] += rec.get("ms", 0)
        agg["errors"] += rec["status"] == "error"
        agg["empty"] += "empty result" in rec.get("warnings", [])
    warnings = [f"{k}: {v['empty']} of {v['calls']} calls returned nothing"
                for k, v in per_step.items() if v["empty"]]
    if not items:
        warnings.append("loop over an empty list")
    return {"step": sid, "op": "for_each", "status": "ok", "iterations": len(items),
            "inner": per_step, "output": compact(records), "warnings": warnings, "ms": ms}


def run(model, steps: list, ops: dict, inputs: dict | None = None) -> dict:
    """Run steps against a model. `inputs` (a saved check's input values) are available to
    steps as "$inputs.name". Returns {"results": {id: output}, "viewer": [...], "log": [...]}
    or, on failure, the same plus "error" and "failed_step"."""
    state = {"calls": 0, "viewer": []}
    results: dict = {"inputs": inputs} if inputs is not None else {}
    log: list = []

    def run_steps(step_list, scope, out, log_into):
        for step in step_list:
            sid = step.get("id")
            if not sid:
                raise PipelineError("?", "every step needs an id")
            if "for_each" in step:
                items = _resolve(step["for_each"], scope, sid)
                if not isinstance(items, list):
                    raise PipelineError(sid, "for_each must resolve to a list")
                var = step.get("as", "item")
                records, inner_logs = [], []
                t0 = time.time()
                try:
                    for item in items:
                        frame = {var: item}
                        run_steps(step.get("steps", []), scope + [frame], frame, inner_logs)
                        if "collect" in step:
                            records.append(_resolve(step["collect"], scope + [frame], sid))
                        else:
                            records.append({k: v for k, v in frame.items()})
                finally:
                    log_into.append(_loop_record(sid, items, inner_logs, records,
                                                 round((time.time() - t0) * 1000)))
                out[sid] = records
            else:
                name = step.get("op")
                rec = {"step": sid, "op": name, "status": "ok"}
                log_into.append(rec)
                if name not in ops or name in NOT_IN_PIPELINES:
                    rec.update(status="error", error=f"unknown op {name!r}")
                    raise PipelineError(sid, f"unknown op {name!r}")
                state["calls"] += 1
                if state["calls"] > MAX_CALLS:
                    rec.update(status="error", error="too many op calls")
                    raise PipelineError(sid, f"more than {MAX_CALLS} op calls")
                args = _resolve(step.get("args", {}), scope, sid)
                rec["args"] = _short(args)
                t0 = time.time()
                try:
                    value = ops[name](model, **args)
                except ToolError as e:                      # the op refused, with its reason
                    rec.update(status="error", error=str(e), ms=round((time.time() - t0) * 1000))
                    raise PipelineError(sid, f"{name}: {e}")
                except Exception as e:                      # a bug, with its real cause
                    msg = f"{type(e).__name__}: {e}"
                    rec.update(status="error", error=msg, ms=round((time.time() - t0) * 1000))
                    raise PipelineError(sid, f"{name} failed: {msg} (args: {_short(args)})")
                rec["ms"] = round((time.time() - t0) * 1000)
                rec.update(output=compact(value), notes=_notes(value), warnings=_warnings(value))
                out[sid] = value
                if name in VIEWER_OPS:
                    state["viewer"].append({"op": name, "result": value})

    try:
        run_steps(steps, [results], results, log)
    except PipelineError as e:
        return {"error": str(e), "failed_step": e.step_id, "results": results,
                "viewer": state["viewer"], "log": log}
    except Exception as e:                                  # a bug in a step definition
        failed = log[-1]["step"] if log else "?"
        return {"error": f"step {failed!r}: {type(e).__name__}: {e}", "failed_step": failed,
                "results": results, "viewer": state["viewer"], "log": log}
    return {"results": results, "viewer": state["viewer"], "log": log, "calls": state["calls"]}
