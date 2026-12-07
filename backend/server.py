"""Local web server: upload a STEP file, view its mesh, and chat with Claude about it.

Chat goes through the LLM layer (llm/): one interface, with Claude Code headless as the default
backend. The server only forwards the backend's events to the browser as SSE.
"""

import asyncio
import json
import re
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import llm
import workflows
from kernel import mesh as kmesh
from kernel import query
import ops
import pipeline
from model import Model
from toolbox import Remote, ToolContext, Toolbox, call_tool
from workspace import ModelRegistry, Workspace, WorkspaceRegistry

BACKEND = Path(__file__).resolve().parent
FRONTEND = BACKEND.parent / "frontend"
WORK = BACKEND / ".work"
WORK.mkdir(exist_ok=True)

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
part; to point at a thickness range, such as walls under a limit, pass highlight_min /
highlight_max; answer from its bands and thin_regions, or highlighted.regions with a range, describe where a region is from its centre and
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
Answers the user already gave count: if their message names the workflow and says which numbers
are inputs and their defaults, don't ask again; save. save_workflow replays the pipeline before
storing it, so don't run separate tests; at most one run_pipeline if you are unsure a step
works. Empty results are fine and need no test: filters may keep nothing, and highlight and
focus accept empty lists (a part with no problems just shows nothing).
A message may start with a [Last workflow run ...] note: the user just ran a saved workflow (a
separate summary was already shown to them). Use it to answer questions about that run. Change
the workflow only if the user asks; then follow the saving steps above for the new version (it
can replace the old one under the same name once the user approves)."""

app = FastAPI()


@app.middleware("http")
async def no_cache(request, call_next):
    # Local dev tool: always serve the latest frontend files.
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    return response

# What the server holds: each file parsed once, and one workspace (conversation, last run)
# per upload, so browser tabs never share a conversation.
models = ModelRegistry(WORK / "models")
workspaces = WorkspaceRegistry(models)
# Shared secret for the tool endpoint, handed only to the MCP tool servers this process starts.
TOOL_TOKEN = secrets.token_urlsafe(32)
MAX_UPLOAD_MB = 200


def get_workspace(ws_id: str) -> Workspace:
    try:
        return workspaces.get(ws_id)
    except KeyError:
        raise HTTPException(404, "This session has expired (the server restarted or it was "
                                 "idle too long). Drop the file in again.")


def get_model(ws: Workspace = Depends(get_workspace)) -> Model:
    return workspaces.model(ws)


def _not_busy(ws: Workspace) -> None:
    if ws.lock.locked():
        raise HTTPException(409, "Still working on the previous request in this tab.")


@app.post("/api/workspaces")
async def upload(file: UploadFile):
    """Load a STEP file into a new workspace; returns its ID plus the mesh and tree to draw."""
    if not file.filename.lower().endswith((".step", ".stp")):
        raise HTTPException(400, "Please upload a .step or .stp file")
    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {MAX_UPLOAD_MB} MB.")
    try:
        # Parsing and meshing take seconds on big assemblies: keep the server responsive.
        model_id = await asyncio.to_thread(models.load, data, file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    ws = workspaces.create(model_id, file.filename)
    model = models.get(model_id)
    return {
        "workspaceId": ws.id,
        "name": file.filename,
        "bbox": model.bbox,
        "solidCount": len(model.solids),
        "faceCount": len(model.faces),
        "solids": [{k: v for k, v in s.items() if k != "shape"} for s in model.solids],
        "loose": model.loose,
        "faceTypes": [query.surface_type(f) for f in model.faces],
        "faces": list(model.mesh.values()),
        "edges": kmesh.edge_polylines(model.edges, model.bbox),
    }


def _ids(text: str) -> list[int]:
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


def _face_infos(model: Model, ids: list[int]) -> list[dict]:
    faces = model.faces
    return [query.face_info(i, faces[i - 1]) for i in ids if 1 <= i <= len(faces)]


def _solid_infos(model: Model, ids: list[int]) -> list[dict]:
    solids = model.solids
    out = []
    for i in ids:
        if 1 <= i <= len(solids):
            s = solids[i - 1]
            bb = query.bounding_box(s["shape"])
            out.append({"solid_id": i, "name": s["name"], "assembly": "/".join(s["path"]),
                        "faces": len(s["faceIds"]),
                        "volume_mm3": round(query.volume_props(s["shape"])[0], 3),
                        "size_xyz": [round(h - l, 3) for l, h in zip(bb["min"], bb["max"])]})
    return out


@app.get("/api/workspaces/{ws_id}/faces")
def face_details(ids: str, model: Model = Depends(get_model)):
    """Details for faces the user selected in the viewer, e.g. .../faces?ids=3,27"""
    return _face_infos(model, _ids(ids))


@app.get("/api/workspaces/{ws_id}/edges")
def edge_details(ids: str, model: Model = Depends(get_model)):
    edges = model.edges
    return [query.edge_info(i, edges[i - 1]) for i in _ids(ids) if 1 <= i <= len(edges)]


class ChatIn(BaseModel):
    message: str
    selection: list[int] = []      # face IDs selected individually
    solids: list[int] = []         # solid IDs selected as whole parts


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


def _conversation(ws: Workspace) -> llm.Conversation:
    """The chat's memory, kept by whichever backend is serving the chat."""
    backend = llm.get_backend(llm.CHAT)
    if ws.conversation is None or ws.conversation.backend != backend.name:
        ws.conversation = backend.conversation()
    return ws.conversation


def _toolbox(ws: Workspace, request: Request) -> Toolbox:
    """The tools for one workspace: in-process, plus the HTTP door for out-of-process agents."""
    url = f"http://127.0.0.1:{request.url.port}/api/workspaces/{ws.id}/tools"
    return Toolbox(ToolContext(workspaces.model(ws), ws.id), Remote(url, TOOL_TOKEN))


async def _chat_turn(ws: Workspace, message: str, tools: Toolbox):
    """Stream one chat turn: the model, with the workspace's tools, continuing its conversation."""
    async with ws.lock:
        backend = llm.get_backend(llm.CHAT)
        async for ev in backend.run_turn(message, _conversation(ws), tools=tools,
                                         system_prompt=SYSTEM_PROMPT, max_tool_calls=MAX_TOOL_CALLS):
            yield _sse(ev)


@app.post("/api/workspaces/{ws_id}/chat")
async def chat(body: ChatIn, request: Request, ws: Workspace = Depends(get_workspace)):
    _not_busy(ws)
    model = workspaces.model(ws)
    message = body.message
    # The last workflow run rides along with the next message (once), so the main model can
    # explain or change it. The summary call itself ran separately and never saw this chat.
    last, ws.last_workflow = ws.last_workflow, None
    if last:
        message = (f"[Last workflow run, shown to the user just before this message: "
                   f"{json.dumps(last)}. If the user asks to change or fix the workflow, work from "
                   f"this definition and log, then save the new version only after they approve it.]"
                   f"\n\n{message}")
    # Tell Claude what "this" refers to: what is selected in the viewer.
    if body.solids:
        message = (f"[Solids selected in the viewer: {json.dumps(_solid_infos(model, body.solids))}. "
                   f"They are solid_ids in the same numbering the tools use.]\n\n{message}")
    if body.selection:
        message = (f"[Faces selected in the viewer: {json.dumps(_face_infos(model, body.selection))}. "
                   f"They are face_ids in the same numbering the tools use.]\n\n{message}")
    return StreamingResponse(_chat_turn(ws, message, _toolbox(ws, request)), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- saved workflows

@app.get("/api/workflows")
def list_workflows():
    return workflows.list_all()


class WorkflowRunIn(BaseModel):
    name: str
    inputs: dict = {}
    solids: list[int] = []


MAX_TOOL_CALLS = 10                  # per chat turn; each backend stops a turn past this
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


async def _run_workflow(ws: Workspace, wf, values, used):
    async with ws.lock:
        async for ev in _workflow_events(ws, wf, values, used):
            yield ev


async def _workflow_events(ws: Workspace, wf, values, used):
    yield _sse({"type": "workflow_start", "name": wf["name"], "title": wf.get("title", ""),
                "inputs": used})
    model = workspaces.model(ws)
    run = await asyncio.to_thread(pipeline.run, model, wf["steps"], ops.OPS, values)
    table = workflows.results_table(wf, run) if "error" not in run else None
    yield _sse({"type": "workflow_result", "log": run["log"], "viewer": run["viewer"],
                "table": table, "error": run.get("error"), "failedStep": run.get("failed_step")})
    # Remember the run: the user's next chat message carries it, so "change it" or "why?"
    # has full context without the summary call resuming the whole conversation.
    ws.last_workflow = {"workflow": wf, "inputs": used, "log": run["log"],
                                "error": run.get("error"), "table": (table or [])[:30]}
    # A fresh, tool-less call on the cheap summary model: it never sees or changes the chat.
    backend = llm.get_backend(llm.SUMMARY)
    async for ev in backend.complete(_summary_prompt(wf, used, run, table), system_prompt=SUMMARY_PROMPT):
        yield _sse(ev)


@app.post("/api/workspaces/{ws_id}/workflows/run")
async def run_workflow(body: WorkflowRunIn, ws: Workspace = Depends(get_workspace)):
    _not_busy(ws)
    try:
        wf = workflows.load(body.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    selection = [f"solid:{i}" for i in body.solids]
    values, missing, used = workflows.resolve_inputs(wf, body.inputs, selection)
    if missing:
        # Nothing is assumed: the browser shows a form for these and runs again.
        return JSONResponse({"missing": missing, "workflow": wf}, status_code=422)
    return StreamingResponse(_run_workflow(ws, wf, values, used), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


# --------------------------------------------------------------------------- tool endpoint

def local_tool_caller(request: Request) -> None:
    """Only the MCP tool servers this process started: loopback and the per-process token.
    Checked before the workspace is looked up, so outsiders learn nothing about workspaces."""
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Local callers only.")
    if not secrets.compare_digest(request.headers.get("X-Tool-Token", ""), TOOL_TOKEN):
        raise HTTPException(403, "Bad tool token.")


@app.post("/api/workspaces/{ws_id}/tools/{name}", dependencies=[Depends(local_tool_caller)])
async def run_tool(name: str, request: Request, model: Model = Depends(get_model)):
    """Run one tool on a workspace's model, for agents running outside this process (the MCP
    server Claude Code starts)."""
    args = await request.json()
    ctx = ToolContext(model, request.path_params["ws_id"])
    text = await asyncio.to_thread(call_tool, ctx, name, args)
    return JSONResponse(content=json.loads(text))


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
