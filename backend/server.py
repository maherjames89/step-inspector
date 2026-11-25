"""Local web server: upload a STEP file, view its mesh, and chat with Claude about it.

Chat runs Claude Code headless (`claude -p --output-format stream-json`) with only the
geometry MCP server (mcp_server.py) available, and relays its events to the browser as SSE.
"""

import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import workflows
import geometry
import ops
import pipeline
from model import Model

BACKEND = Path(__file__).resolve().parent
FRONTEND = BACKEND.parent / "frontend"
WORK = BACKEND / ".work"
WORK.mkdir(exist_ok=True)
# Headless Claude runs from a folder outside the repo, so it does not load the developers'
# CLAUDE.md (project notes, test answer keys) into the app's conversations.
CLAUDE_CWD = Path(tempfile.gettempdir()) / "step-inspector-agent"
CLAUDE_CWD.mkdir(exist_ok=True)

SYSTEM_PROMPT = """You are STEP Inspector, an assistant for mechanical engineers. A STEP CAD
model is loaded in the user's app and shown in a 3D viewer beside this chat. Answer questions
about its geometry using the step tools; never guess numbers you can measure. All lengths are
millimetres. Keep answers short and concrete: lead with the answer, then the key numbers.
Use markdown sparingly (short lists or a small table are fine). If a tool's result is
ambiguous (for example a partial cylinder could be a fillet or a bend), say what it could be.
The tools are generic building blocks: select (get_faces, get_edges, get_features, adjacent,
find_similar), measure (center, distance, nearest, size, angle, gaps), relate (touching,
group_by_line), aggregate (group_values, compute, filter_items, rank) and show (highlight,
set_visibility, focus). wall_thickness(solid) measures thickness over a whole solid and shows a
heat map in the viewer (use it for thickness / thin wall / "how thick" questions about a
part; answer from its bands and thin_regions, describe where a region is from its centre and
size, and don't highlight faces on top of the heat map). Geometry is named by
refs: solid:N, face:N, edge:N, feature:S.N (a hole or boss, measured by its axis) or [x,y,z].
Combine them for engineering questions and pass lists to cover many items in one call. Examples:
pitch along rows = get_features(kind="hole") -> group_by_line(holes) -> gaps(row members) per
row (true centre-to-centre spacing with both diameters, works in any orientation); edge margin of a hole =
adjacent(feature) planar faces -> get_edges(face, boundary="outer") -> distance(feature, outline);
unique sizes = size(...) -> group_values(...). Once you know the steps, send them together with
run_pipeline (one call instead of many round trips; loops over holes go in a for_each); use the
single tools only while exploring or when the next step depends on looking at a result.
When describing a part, say only what the tools showed; if you interpret something (what a face is for, what a feature is), say it is your reading and keep it short. NUMBERS COME FROM TOOLS, NEVER FROM YOU. Every number in your answer must be copied from a tool
result, or produced by a tool from tool results: compute for arithmetic (averages, ratios,
differences, totals), rank for smallest / largest / closest / worst (it also reports ties),
group_values for distinct values, filter_items for pass/fail. Do not do mental arithmetic and do
not pick a minimum or maximum by reading a list, even when it looks obvious.
DISTANCE MEANING: say which distance you measured. Spacing or pitch between parts or holes is
centre to centre (nearest/distance with mode="center"); clearance or gap is between the closest
surfaces (mode="gap"). If the user's wording is ambiguous, use the engineering meaning (spacing
= centre to centre) and name it in the answer.
WORKING STYLE. Before a series of tool calls, say in one line what you are about to do. If two
attempts at the same step fail, stop and tell the user what is blocking instead of trying more
variations. Keep tool results small: in run_pipeline, only ask for the outputs you need.
Briefly say how you measured (for example "edge = hole axis to the nearest outer edge of the
leg face").
When your answer refers to specific geometry, call highlight with its refs (one call per group,
with a short label) so the user sees it in the viewer. If what you point at is small compared
with the whole model (a hole, a clip, one fastener), also call focus on it so the view zooms
in; use focus("model") when the user wants to see everything again. Inside a pipeline these are
just more steps. Highlight colors are assigned in call
order: 1st orange, 2nd blue, 3rd green, 4th purple, 5th yellow.
The user can click faces in the viewer to select them, or select whole solids in the model tree;
a message may start with a [Faces selected ...] or [Solids selected ...] note. Then "this",
"these" or "here" means that selection. Selected items are already shown to the user, so don't
re-highlight them unless asked.
Identify kinds of parts by geometry, not by name: STEP names are often missing or meaningless.
When a solid is selected and the user says "like this", "similar", "all of these", or names a kind
of part ("hide all bolts like this one"), call find_similar with that solid as the anchor, tell
the user how many matched and mention any near misses. The viewer highlights the group on its
own; only hide, show or isolate it (set_visibility with match_ids) when the user asked for
that. If the user corrects the group ("include those too", "only exact
copies"), call find_similar again with min_score. If they ask for a kind of part with nothing
selected, ask them to select one example; only fall back to set_visibility name_contains when
they explicitly refer to names or part numbers.

SAVED WORKFLOWS (macros). Any multi-step task the user does repeatedly can be saved and run
later with /name, without you (one short summary at the end). It can be a check (ends in
pass/fail), an extraction (a table, optionally exported to CSV/JSON with the export tool), a
report, a view setup (hide / isolate / highlight), or a measurement routine.
Offering to save:
- Offer when BOTH hold: (1) you just completed two or more tool calls that together did one
  coherent job, and (2) the user signals acceptance ("looks good", "that works") or moves on
  without correcting you. Offer especially when the user asks for the same kind of thing a
  second time (a strong sign it is worth a macro), even with different parts or numbers.
- Make one short offer: one plain sentence on what the workflow does, the steps you ran, which
  inputs would change next time, then ask "Want me to save this as a reusable workflow?"
- Stay quiet while the user is still exploring. Never offer twice for the same sequence. If they
  say no or ignore it, drop it. Never offer if a step failed or the user corrected you.
Saving, only after an explicit yes:
0. Save the steps the user just approved, with their inputs made into parameters. Do not
   redesign or generalize them on your own. If you think a more general version would serve
   better, say so in one sentence and ask before building it. Only for check-like workflows
   that just report numbers, offer pass/fail limits (e.g. "edge >= 2D").
1. List every number the workflow uses (thresholds, tolerances, counts) and ask, for each,
   whether to keep its value as a default or make it required every run. Anything the user does
   not answer stays required. Never invent a default. Selected parts are always required inputs.
2. Propose a short lowercase-dashed name (it becomes the /command) and let the user change it.
3. Call save_workflow with the steps as one pipeline using "$inputs.<name>" for every input
   (never fixed refs like solid:309), test_inputs from the approved run, and a one-sentence
   description.
4. Tell the user it was saved, its /command, and which inputs are required vs defaulted.
A message may start with a [Last workflow run ...] note: the user just ran a saved workflow (a
separate summary was already shown to them). Use it to answer questions about that run. Change
the workflow only if the user asks; then follow the saving steps above for the new version (it
can replace the old one under the same name once the user approves)."""

MCP_CONFIG = json.dumps({
    "mcpServers": {"step": {"command": sys.executable, "args": [str(BACKEND / "mcp_server.py")]}}
})

app = FastAPI()


@app.middleware("http")
async def no_cache(request, call_next):
    # Local dev tool: always serve the latest frontend files.
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    return response

# Single local user: one loaded model and one Claude conversation at a time.
session: dict = {}


@app.post("/api/upload")
async def upload(file: UploadFile):
    if not file.filename.lower().endswith((".step", ".stp")):
        raise HTTPException(400, "Please upload a .step or .stp file")
    path = WORK / "current.step"
    path.write_bytes(await file.read())
    try:
        model = Model(str(path), file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))

    (WORK / "current.json").write_text(json.dumps(
        {"name": file.filename, "path": str(path), "loaded_at": time.time()}))
    session.clear()
    session.update(name=file.filename, model=model)  # new file -> new Claude conversation
    return {
        "name": file.filename,
        "bbox": model.bbox,
        "solidCount": len(model.solids),
        "faceCount": len(model.faces),
        "solids": [{k: v for k, v in s.items() if k != "shape"} for s in model.solids],
        "loose": model.loose,
        "faceTypes": [geometry.surface_type(f) for f in model.faces],
        "faces": list(model.mesh.values()),
        "edges": geometry.discretize_edges(model.edges, model.bbox),
    }


def _ids(text: str) -> list[int]:
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


def _face_infos(ids: list[int]) -> list[dict]:
    faces = session["model"].faces if "model" in session else []
    return [geometry.face_info(i, faces[i - 1]) for i in ids if 1 <= i <= len(faces)]


def _solid_infos(ids: list[int]) -> list[dict]:
    solids = session["model"].solids if "model" in session else []
    out = []
    for i in ids:
        if 1 <= i <= len(solids):
            s = solids[i - 1]
            bb = geometry.bounding_box(s["shape"])
            out.append({"solid_id": i, "name": s["name"], "assembly": "/".join(s["path"]),
                        "faces": len(s["faceIds"]),
                        "volume_mm3": round(geometry.volume_props(s["shape"])[0], 3),
                        "size_xyz": [round(h - l, 3) for l, h in zip(bb["min"], bb["max"])]})
    return out


@app.get("/api/faces")
def face_details(ids: str):
    """Details for faces the user selected in the viewer, e.g. /api/faces?ids=3,27"""
    return _face_infos(_ids(ids))


@app.get("/api/edges")
def edge_details(ids: str):
    edges = session["model"].edges if "model" in session else []
    return [geometry.edge_info(i, edges[i - 1]) for i in _ids(ids) if 1 <= i <= len(edges)]


class ChatIn(BaseModel):
    message: str
    selection: list[int] = []      # face IDs selected individually
    solids: list[int] = []         # solid IDs selected as whole parts


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _tool_result_text(content) -> str:
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    text = str(content)
    # Viewer-side tools (find_similar, set_visibility) need the whole JSON to apply it.
    return text if len(text) < 200_000 else text[:200_000] + "\n…(truncated)"


def _usage(ev: dict) -> dict:
    """Token usage of a finished turn, including prompt-cache reads and writes."""
    u = ev.get("usage") or {}
    cc = u.get("cache_creation") or {}
    return {"input": u.get("input_tokens", 0), "cacheRead": u.get("cache_read_input_tokens", 0),
            "cacheWrite": u.get("cache_creation_input_tokens", 0),
            "cacheWrite1h": cc.get("ephemeral_1h_input_tokens", 0),
            "output": u.get("output_tokens", 0),
            "model": ",".join((ev.get("modelUsage") or {}).keys())}


def _translate(ev: dict, track_session: bool = True):
    """Turn one Claude Code stream-json event into zero or more UI events. track_session=False
    for side calls (the workflow summary) so they don't replace the main conversation."""
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
        if track_session:
            session["claude_session"] = ev.get("session_id")
    elif t == "assistant":
        for block in ev["message"].get("content", []):
            if block.get("type") == "text" and block["text"].strip():
                yield {"type": "text", "text": block["text"]}
            elif block.get("type") == "tool_use":
                yield {"type": "tool", "id": block["id"],
                       "name": block["name"].removeprefix("mcp__step__"), "input": block.get("input", {})}
    elif t == "user":
        content = ev.get("message", {}).get("content", [])
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_result":
                yield {"type": "tool_result", "id": block["tool_use_id"],
                       "isError": bool(block.get("is_error")), "text": _tool_result_text(block.get("content"))}
    elif t == "result":
        if track_session:
            session["claude_session"] = ev.get("session_id", session.get("claude_session"))
        usage = _usage(ev)
        print(f"[claude] {'main' if track_session else 'side'} turn {usage['model']}: "
              f"${ev.get('total_cost_usd', 0):.4f} in={usage['input']} cache_read={usage['cacheRead']} "
              f"cache_write={usage['cacheWrite']} (1h {usage['cacheWrite1h']}) out={usage['output']}",
              flush=True)
        yield {"type": "done", "isError": bool(ev.get("is_error")),
               "durationMs": ev.get("duration_ms"), "costUsd": ev.get("total_cost_usd"), "usage": usage}


async def _run_claude(message: str, tools: bool = True, fresh: bool = False,
                      model: str | None = None, system_prompt: str = SYSTEM_PROMPT):
    """Stream one Claude turn. By default it continues the main conversation with the geometry
    tools. fresh=True runs a standalone side call that neither reads nor replaces the main
    conversation (used for workflow summaries); tools=False gives it no tools at all."""
    if "name" not in session:
        yield _sse({"type": "text", "text": "Drop a STEP file in first, then ask away."})
        yield _sse({"type": "done"})
        return

    cmd = [
        "claude", "-p", message,
        "--output-format", "stream-json", "--verbose",
        "--tools", "",
        "--strict-mcp-config",
        "--mcp-config", MCP_CONFIG if tools else json.dumps({"mcpServers": {}}),
        "--system-prompt", system_prompt,
    ]
    if tools:
        cmd += ["--allowedTools", "mcp__step"]
    if model:
        cmd += ["--model", model]
    if session.get("claude_session") and not fresh:
        cmd += ["--resume", session["claude_session"]]

    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=CLAUDE_CWD, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024,
    )
    got_done = False
    tool_calls = 0
    try:
        async for line in proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            for out in _translate(ev, track_session=not fresh):
                got_done |= out["type"] == "done"
                yield _sse(out)
                if out["type"] == "tool":
                    tool_calls += 1
            # Safety net: a turn that keeps calling tools is stopped before it runs up the bill.
            if tool_calls > MAX_TOOL_CALLS and not got_done:
                proc.kill()
                print(f"[claude] stopped a turn after {tool_calls} tool calls", flush=True)
                yield _sse({"type": "error", "text": f"Stopped this answer after {MAX_TOOL_CALLS} tool "
                            f"calls to keep cost in check. Ask again more narrowly, or say \"continue\"."})
                yield _sse({"type": "done", "isError": True})
                return
        await proc.wait()
        if not got_done:
            err = (await proc.stderr.read()).decode(errors="replace").strip()
            yield _sse({"type": "error", "text": err or f"claude exited with code {proc.returncode}"})
            yield _sse({"type": "done", "isError": True})
    finally:
        if proc.returncode is None:
            proc.kill()


@app.post("/api/chat")
async def chat(body: ChatIn):
    message = body.message
    # The last workflow run rides along with the next message (once), so the main model can
    # explain or change it. The summary call itself ran separately and never saw this chat.
    last = session.pop("last_workflow", None)
    if last:
        message = (f"[Last workflow run, shown to the user just before this message: "
                   f"{json.dumps(last)}. If the user asks to change or fix the workflow, work from "
                   f"this definition and log, then save the new version only after they approve it.]"
                   f"\n\n{message}")
    # Tell Claude what "this" refers to: what is selected in the viewer.
    if body.solids and "model" in session:
        message = (f"[Solids selected in the viewer: {json.dumps(_solid_infos(body.solids))}. "
                   f"They are solid_ids in the same numbering the tools use.]\n\n{message}")
    if body.selection and "model" in session:
        message = (f"[Faces selected in the viewer: {json.dumps(_face_infos(body.selection))}. "
                   f"They are face_ids in the same numbering the tools use.]\n\n{message}")
    return StreamingResponse(_run_claude(message), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- saved workflows

@app.get("/api/workflows")
def list_workflows():
    return workflows.list_all()


class WorkflowRunIn(BaseModel):
    name: str
    inputs: dict = {}
    solids: list[int] = []


MAX_TOOL_CALLS = 10                  # per chat turn; see _run_claude
SUMMARY_MODEL = "claude-haiku-5-5"   # cheap and fast; summarizing a step log is an easy job
SUMMARY_PROMPT = """You summarize what a saved workflow just did in a CAD inspection app. A
workflow is a saved series of geometry steps: it may be a check (pass/fail against limits), an
extraction (a table of values, maybe exported to a file), a report, a view setup (parts hidden,
isolated or highlighted) or a measurement. You get its definition, the inputs used, a
step-by-step log and the results table.
Write 2-3 short sentences on what was produced or done and the key numbers. Only speak of
passing or failing if the workflow applies limits; then name the items that failed (by ref).
Mention an exported file by name if there is one. Copy every number from the log or table; never
compute or estimate. Say which inputs came from a default. If a step failed, or a warning
suggests the workflow did not fit this part (for example an empty result where items were
expected), say so plainly and end with: "Want me to adapt the workflow?" Do not guess causes you
cannot see in the log. Lengths are millimetres."""


def _summary_prompt(wf, used, run, table) -> str:
    return (
        f"Workflow: /{wf['name']} - {wf.get('title', '')}: {wf['description']}\n"
        f"Inputs used (source = selection / entered / default): {json.dumps(used)}\n"
        f"Step log: {json.dumps(run['log'])}\n"
        f"Results table ({len(table) if table else 0} rows, first 30): "
        f"{json.dumps((table or [])[:30])}\n"
        + (f"The run FAILED: {run['error']}\n" if "error" in run else "")
    )


async def _run_workflow(wf, values, used):
    yield _sse({"type": "workflow_start", "name": wf["name"], "title": wf.get("title", ""),
                "inputs": used})
    model = session["model"]
    run = await asyncio.to_thread(pipeline.run, model, wf["steps"], ops.OPS, values)
    table = workflows.results_table(wf, run) if "error" not in run else None
    yield _sse({"type": "workflow_result", "log": run["log"], "viewer": run["viewer"],
                "table": table, "error": run.get("error"), "failedStep": run.get("failed_step")})
    # Remember the run: the user's next chat message carries it, so "change it" or "why?"
    # has full context without the summary call resuming the whole conversation.
    session["last_workflow"] = {"workflow": wf, "inputs": used, "log": run["log"],
                                "error": run.get("error"), "table": (table or [])[:30]}
    async for chunk in _run_claude(_summary_prompt(wf, used, run, table), tools=False,
                                   fresh=True, model=SUMMARY_MODEL, system_prompt=SUMMARY_PROMPT):
        yield chunk


@app.post("/api/workflows/run")
async def run_workflow(body: WorkflowRunIn):
    if "model" not in session:
        raise HTTPException(400, "Load a STEP file first.")
    try:
        wf = workflows.load(body.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    selection = [f"solid:{i}" for i in body.solids]
    values, missing, used = workflows.resolve_inputs(wf, body.inputs, selection)
    if missing:
        # Nothing is assumed: the browser shows a form for these and runs again.
        return JSONResponse({"missing": missing, "workflow": wf}, status_code=422)
    return StreamingResponse(_run_workflow(wf, values, used), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/api/exports/{name}")
def download_export(name: str):
    """Files written by the export tool (backend/.work/exports), served as downloads."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+-\d{8}-\d{6}\.(csv|json)", name):
        raise HTTPException(404, "No such export")
    path = WORK / "exports" / name
    if not path.exists():
        raise HTTPException(404, "No such export")
    return FileResponse(path, filename=name,
                        media_type="text/csv" if name.endswith(".csv") else "application/json")


@app.get("/api/thickness/{name}")
def thickness_map(name: str):
    """Per-vertex thickness maps written by the wall_thickness tool, for the viewer's heat map."""
    if not re.fullmatch(r"thickness-solid\d+-\d{8}-\d{6}\.json", name):
        raise HTTPException(404, "No such map")
    path = WORK / "thickness" / name
    if not path.exists():
        raise HTTPException(404, "No such map")
    return FileResponse(path, media_type="application/json")


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
app.mount("/samples", StaticFiles(directory=BACKEND.parent / "samples"), name="samples")
