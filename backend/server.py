"""Local web server: upload a STEP file, view its mesh, and chat with Claude about it.

Chat runs Claude Code headless (`claude -p --output-format stream-json`) with only the
geometry MCP server (mcp_server.py) available, and relays its events to the browser as SSE.
"""

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import geometry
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
find_similar), measure (center, distance, nearest, size, angle), relate (touching), aggregate
(group_values, compute, filter_items, rank) and show (highlight, set_visibility, focus). Geometry is named by
refs: solid:N, face:N, edge:N, feature:S.N (a hole or boss, measured by its axis) or [x,y,z].
Combine them for engineering questions and pass lists to cover many items in one call. Examples:
hole pitch = get_features(kind="hole") -> keep holes with the same axis (filter_items on
axis_x/y/z) -> nearest(holes, among=holes), divided by diameter; edge margin of a hole =
adjacent(feature) planar faces -> get_edges(face, boundary="outer") -> distance(feature, outline);
unique sizes = size(...) -> group_values(...). Once you know the steps, send them together with
run_pipeline (one call instead of many round trips; loops over holes go in a for_each); use the
single tools only while exploring or when the next step depends on looking at a result.
NUMBERS COME FROM TOOLS, NEVER FROM YOU. Every number in your answer must be copied from a tool
result, or produced by a tool from tool results: compute for arithmetic (averages, ratios,
differences, totals), rank for smallest / largest / closest / worst (it also reports ties),
group_values for distinct values, filter_items for pass/fail. Do not do mental arithmetic and do
not pick a minimum or maximum by reading a list, even when it looks obvious.
DISTANCE MEANING: say which distance you measured. Spacing or pitch between parts or holes is
centre to centre (nearest/distance with mode="center"); clearance or gap is between the closest
surfaces (mode="gap"). If the user's wording is ambiguous, use the engineering meaning (spacing
= centre to centre) and name it in the answer.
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
they explicitly refer to names or part numbers."""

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


def _translate(ev: dict):
    """Turn one Claude Code stream-json event into zero or more UI events."""
    t = ev.get("type")
    if t == "system" and ev.get("subtype") == "init":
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
        session["claude_session"] = ev.get("session_id", session.get("claude_session"))
        yield {"type": "done", "isError": bool(ev.get("is_error")),
               "durationMs": ev.get("duration_ms"), "costUsd": ev.get("total_cost_usd")}


async def _run_claude(message: str):
    if "name" not in session:
        yield _sse({"type": "text", "text": "Drop a STEP file in first, then ask away."})
        yield _sse({"type": "done"})
        return

    cmd = [
        "claude", "-p", message,
        "--output-format", "stream-json", "--verbose",
        "--tools", "",
        "--strict-mcp-config", "--mcp-config", MCP_CONFIG,
        "--allowedTools", "mcp__step",
        "--system-prompt", SYSTEM_PROMPT,
    ]
    if session.get("claude_session"):
        cmd += ["--resume", session["claude_session"]]

    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=CLAUDE_CWD, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024,
    )
    got_done = False
    try:
        async for line in proc.stdout:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            for out in _translate(ev):
                got_done |= out["type"] == "done"
                yield _sse(out)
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
    # Tell Claude what "this" refers to: what is selected in the viewer.
    if body.solids and "model" in session:
        message = (f"[Solids selected in the viewer: {json.dumps(_solid_infos(body.solids))}. "
                   f"They are solid_ids in the same numbering the tools use.]\n\n{message}")
    if body.selection and "model" in session:
        message = (f"[Faces selected in the viewer: {json.dumps(_face_infos(body.selection))}. "
                   f"They are face_ids in the same numbering the tools use.]\n\n{message}")
    return StreamingResponse(_run_claude(message), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
app.mount("/samples", StaticFiles(directory=BACKEND.parent / "samples"), name="samples")
