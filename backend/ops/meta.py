"""Meta: run a pipeline of ops in one call, and save / list reusable workflows."""

import pipeline
import workflows

from .registry import OPS, ToolError, op

# --------------------------------------------------------------------------- pipelines

@op
def run_pipeline(model, steps: list, outputs: list[str] | None = None, version: int = 1) -> dict:
    """Run a series of the other tools in ONE call, feeding each step's output into later
    steps. Use it once you know the steps (a measurement or check you can plan ahead); use the
    single tools while still exploring. Saves round trips, and the same format is what gets
    saved as a reusable check.

    Each step: {"id": "holes", "op": "get_features", "args": {"of": "solid:12", "kind": "hole"}}.
    In args, "$holes" is that step's output, "$holes.ref" maps a field over a list, and a
    number indexes ("$sz.dims_sorted.0" = each solid's longest dimension).
    Loop: {"id": "rows", "for_each": "$holes", "steps": [inner steps using "$item"],
           "collect": {"ref": "$item.ref", "diameter": "$item.diameter", "margin": "$d.min"}}
    gives one record per item (without collect: the item plus each inner step's output).
    Strings can embed values: "label": "${n.count} holes under 2D".
    No if/else: when a decision depends on intermediate results, run up to there, look, then
    continue with another call.

    Example (edge margin of every hole in solid 12, flag < 2D):
      [{"id": "holes", "op": "get_features", "args": {"of": "solid:12", "kind": "hole"}},
       {"id": "rows", "for_each": "$holes", "steps": [
          {"id": "planes", "op": "adjacent", "args": {"ref": "$item.ref", "surface_type": "plane"}},
          {"id": "outline", "op": "get_edges", "args": {"of": "$planes.ref", "boundary": "outer"}},
          {"id": "d", "op": "distance", "args": {"a": "$item.ref", "b": "$outline.ref"}}],
        "collect": {"ref": "$item.ref", "diameter": "$item.diameter", "margin": "$d.min"}},
       {"id": "low", "op": "filter_items", "args": {"items": "$rows", "condition": "margin / diameter < 2"}},
       {"id": "show", "op": "highlight", "args": {"refs": "$low.kept.ref", "label": "${low.count} holes under 2D"}}]

    Returns a compact "log" (one line per step: count, samples, min/max of numeric fields) and
    the full output of the LAST top-level step only, under "result". To see other steps in full,
    name them in outputs=["rows", "low"]; avoid asking for big intermediate lists you do not
    need: every byte returned is re-read on each later call. On failure: the error, the failed
    step id and the log so far. Highlight / visibility / similarity / focus steps update the
    viewer just as when called on their own."""
    if version != pipeline.VERSION:
        raise ToolError(f"Unsupported pipeline version {version}; this runner speaks {pipeline.VERSION}.")
    run = pipeline.run(model, steps, OPS)
    top_ids = [s.get("id") for s in steps if s.get("id")]
    if "error" in run:
        raise ToolError(run["error"], failed_step=run["failed_step"], log=run["log"],
                        viewer=run["viewer"])
    out = {"log": run["log"], "viewer": run["viewer"]}
    if top_ids:
        out["result"] = {"step": top_ids[-1], "output": run["results"].get(top_ids[-1])}
    wanted = [o for o in (outputs or []) if o in run["results"]]
    if wanted:
        out["outputs"] = {o: run["results"][o] for o in wanted}
    out["calls"] = run.get("calls")
    return out


# --------------------------------------------------------------------------- saved workflows

@op
def save_workflow(model, name: str, title: str, description: str, inputs: list, steps: list,
                  test_inputs: dict, table: str = "") -> dict:
    """Save a reusable workflow (a macro: a check, an extraction, a report, a view setup...),
    ONLY after the user explicitly said yes to saving it and has answered, for every number,
    whether to keep it as a default or make it required.

    name: lowercase-with-dashes (it becomes the /command). description: one plain sentence.
    inputs: [{"name", "kind": "solid" | "solids" | "number" | "text", "description",
              "default": value  <- include ONLY if the user chose to keep this value as default}].
    Selections (solid/solids) never get defaults. Anything the user did not answer is required.
    steps: a run_pipeline step list that uses "$inputs.<name>" wherever a value comes from the
    user: never fixed refs like solid:309 (numbering changes between files), never numbers the
    user did not agree to keep. table (optional): what to show as the results table, e.g.
    "$low.kept"; default is the last list of records.
    test_inputs: values for every input from the run the user approved (solid refs included);
    the workflow is replayed with them and only saved if it runs cleanly. Show the user the
    replay result and confirm it matches what they approved."""
    wf = {"name": name, "title": title, "description": description, "inputs": inputs,
          "steps": steps}
    if table:
        wf["table"] = table
    problems = workflows.validate(wf)
    if problems:
        raise ToolError("Workflow not saved: " + "; ".join(problems))
    missing = [i["name"] for i in inputs if i["name"] not in test_inputs]
    if missing:
        raise ToolError(f"Workflow not saved: test_inputs is missing {missing}.")
    replay = pipeline.run(model, steps, OPS, inputs=test_inputs)
    if "error" in replay:
        raise ToolError(f"Workflow not saved: replay failed at step {replay['failed_step']!r}: "
                        f"{replay['error']}", log=replay["log"])
    workflows.save(wf)
    return {"saved": name, "command": f"/{name}",
            "inputs": [{"name": i["name"], "required": "default" not in i,
                        **({"default": i["default"]} if "default" in i else {})} for i in inputs],
            "replay_log": replay["log"]}


@op
def list_workflows(model) -> list:
    """Saved workflows the user can run with /name: name, title, description and inputs (with
    defaults where the user chose to keep them)."""
    return workflows.list_all()


