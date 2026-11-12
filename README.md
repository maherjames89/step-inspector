# STEP Inspector

Drop a STEP file into a web app, see it in 3D, and ask Claude plain-English questions about its geometry. Claude answers using Open Cascade-backed tools (via MCP) and can highlight faces in the viewer. Click faces to select them and ask about "this".

See [PLAN.md](PLAN.md) for the hackathon plan.

## Run

Requires [uv](https://docs.astral.sh/uv/) and the `claude` CLI (signed in: `claude auth login`).

```bash
uv run --project backend uvicorn server:app --app-dir backend --port 8000
```

Open http://localhost:8000 and drag in a `.step` / `.stp` file (samples in `samples/`, from the STEP Tools AP203 sample set).

## Layout

- `backend/geometry.py` — STEP loading, per-face tessellation, and geometry analysis (OCP / Open Cascade)
- `backend/mcp_server.py` — MCP tools Claude can call (summary, solids, holes/cylinders, faces, mass, highlight)
- `backend/server.py` — FastAPI app: upload, face details, and chat that streams Claude Code headless output over SSE
- `frontend/` — chat panel and Three.js viewer (no build step)
