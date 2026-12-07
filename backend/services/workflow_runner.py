"""Running a saved workflow: the pipeline with no model in the loop, then a short summary from a
separate, tool-less call that never sees or changes the chat."""

import asyncio
import json

import config
import llm
import ops
import pipeline
import workflows
from model import Model
from workspace import Workspace

SUMMARY_PROMPT = config.prompt("summary")


def prepare(name: str, inputs: dict, solids: list[int]):
    """Load a workflow and fill its inputs from what the user entered and selected.
    Returns (workflow, values, used, missing); raises KeyError for an unknown workflow.
    Nothing is assumed: `missing` lists every input still needed."""
    wf = workflows.load(name)
    values, missing, used = workflows.resolve_inputs(wf, inputs, [f"solid:{i}" for i in solids])
    return wf, values, used, missing


def _summary_prompt(wf, used, run, table) -> str:
    return (
        f"Workflow: /{wf['name']} - {wf.get('title', '')}: {wf['description']}\n"
        f"Inputs used (source = selection / entered / default): {json.dumps(used)}\n"
        f"Step log: {json.dumps(run['log'])}\n"
        f"Results table ({len(table) if table else 0} rows, first 30): "
        f"{json.dumps((table or [])[:30])}\n"
        + (f"The run FAILED: {run['error']}\n" if "error" in run else "")
    )


async def run(ws: Workspace, model: Model, wf: dict, values: dict, used: list):
    """Stream a workflow run: start, result (log, viewer actions, table), then the summary.
    Holds the workspace lock."""
    async with ws.lock:
        yield {"type": "workflow_start", "name": wf["name"], "title": wf.get("title", ""), "inputs": used}
        result = await asyncio.to_thread(pipeline.run, model, wf["steps"], ops.OPS, values)
        table = workflows.results_table(wf, result) if "error" not in result else None
        yield {"type": "workflow_result", "log": result["log"], "viewer": result["viewer"],
               "table": table, "error": result.get("error"), "failedStep": result.get("failed_step")}
        # Remember the run: the user's next chat message carries it, so "change it" or "why?"
        # has full context without the summary call resuming the whole conversation.
        ws.last_workflow = {"workflow": wf, "inputs": used, "log": result["log"],
                            "error": result.get("error"), "table": (table or [])[:30]}
        backend = llm.get_backend(llm.SUMMARY)
        async for ev in backend.complete(_summary_prompt(wf, used, result, table),
                                         system_prompt=SUMMARY_PROMPT):
            yield ev
