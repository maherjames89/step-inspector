# STEP Inspector — notes for Claude

Hackathon project (deadline end of Nov 2026): a web app where you drop a STEP file, see it in a Three.js viewer, and ask Claude about its geometry. Plan and idea log: `PLAN.md` and the Claude Doc "STEP File Claude Agent - Hackathon Plan" (https://claude.ai/artifact/TKeu7JvZHiKUbRpnhNMtD1) — the doc is the newer source; read it for current direction.

## Run

```bash
uv run --project backend uvicorn server:app --app-dir backend --port 8000
```

Chat shells out to the `claude` CLI headless; if answers fail with an auth error, the user must run `claude auth login`.

## How it fits together

- `backend/server.py` — FastAPI. Upload saves to `backend/.work/current.step` + `current.json`; chat runs `claude -p --output-format stream-json` with only the `step` MCP server and relays events to the browser as SSE.
- `backend/ops.py` — **every operation lives here**, as a plain function `op(model, **params)` registered in `OPS`. Docstrings are the tool descriptions Claude sees. Keep ops generic (select / measure / relate / aggregate / show); domain workflows such as pitch or edge margin are *compositions* of ops, never new ops (user's decision). Saved workflows will replay op sequences directly with no model in the loop, which is why arithmetic and pass/fail go through the `compute` / `filter_items` ops.
  - Reference scheme for all primitives: `solid:N`, `face:N`, `edge:N`, `feature:S.N` (Nth cylindrical feature of solid S, measured by its axis), or `[x,y,z]`. Primitives accept lists.
- `backend/pipeline.py` — runner for our small JSON pipeline language (v1): steps `{id, op, args}`, references `$id.field` (maps over lists, numeric segments index), `${...}` string inserts, `for_each` loops with `$item` and `collect`. No conditionals or code by design. Claude sends known sequences in one `run_pipeline` call (edge-margin check: 14 round trips / 37 s → 1 call / 13 s); saved checks will store this same JSON and replay it with no model in the loop. Selectors must return refs (`solid:N`…) so outputs chain.
- `backend/model.py` — `Model` holds a loaded file (shape, faces, edges, solids, loose) plus lazy extras (`mesh`, `shape_descriptors`, `features`, adjacency `face_edges` / `edge_faces`). `model.current()` returns the model the user loaded in the app (from `.work/current.json`).
- `backend/mcp_server.py` — thin: auto-generates one MCP tool per op, filling in the model. Viewer-side ops return what the browser applies from the tool *result*: `highlight` (face_ids), `set_visibility` (solid_ids), `find_similar` (match_ids, near misses).
- `backend/geometry.py` — OCP (Open Cascade) loading, per-face tessellation, analysis. Always load through `load_model()` (XCAF: keeps STEP part names and assembly structure). **Face, edge and solid IDs** are 1-based positions in `face_map()` / `edge_map()` / `structure()` order over that compound; the mesh, tree, tools and selection all rely on the order staying identical.
- `backend/similarity.py` — "find parts like this one" (`find_similar` tool): same shape up to position, rotation and uniform scale, from geometry only (never names; holes deliberately ignored). Normalize by inertia axes and the RMS surface spread (not V^(1/3): volume made thicker sheet parts look uniformly smaller) → cheap descriptors filter → point-to-plane Chamfer over pose flips (ICP, or a turn-angle search for round/hex parts) → score, cutoff at the biggest gap, near misses below it. Exact copies (same volume/area/moments) are checked once per set. Tunables at the top of the file were calibrated on the generated panel (twins ≤ 0.01, planted near-duplicates 0.015–0.03, different parts ≥ 0.045). Chosen over a rules file: the user's selected part is the anchor, nothing is stored.
- Headless Claude runs with its cwd in the system temp dir (`step-inspector-agent`), **not** in the repo, so this file and the test answer keys never leak into the app's answers.
- Viewer camera: `focus` op returns a box (+ target face ids, + axis for holes); the browser picks a view with a clear line of sight (holes tilted ~35° off-axis, since looking straight in shows only the fastener) and ghosts other parts that still block it. Resizes keep the part framed (zoom stored relative to a full fit).
- Layout gotcha: grid tracks are `minmax(0, 1fr)` and chat children have `min-width: 0` on purpose. Without that, a wide markdown table in Claude's answer widened the grid, the canvas resized to ~3000 px, and the 3D view's centre went off-screen.
- `frontend/` — plain ES modules, no build step. `tree.js` is the model tree (lazy rows, eye toggles). Bump the `?v=N` on `app.js` in `index.html` and on the `tree.js` import in `app.js` after editing JS (browser module cache).

## Test files

- `samples/*.stp` — STEP Tools AP203 samples (block, as1_pe assembly, rear, angle1, bracket1-part, 4pinplug).
- `samples/nist-step/` — NIST PMI test parts, geometry only (single solids, many holes). Unrestricted use; NIST asks for acknowledgement.
- `samples/generated/stringer_frame_panel.step` — **generated by `tools/generate_panel.py`**, not downloaded. No free real stringer/frame/clip assembly could be found online, so we build one with CadQuery to get a multi-solid assembly with a *known* answer key. It exists to test:
  - similar-part grouping (464 solids: skin, stringers, frames, clips, shear ties, rivets, bolts, nuts, with STEP part names),
  - fastener checks (edge distance, pitch),
  - the solid/face tree view.

  It plants deliberate defects (near-duplicate shear ties, a 1.2D edge distance, a 2.5D pitch). The expected groups and defects are in `stringer_frame_panel.json`, written by the same script — treat that JSON as ground truth when checking results. Regenerate (≈4 s) after changing parameters:

  ```bash
  uv run --project backend python tools/generate_panel.py
  ```

  CadQuery is a dev dependency only (used by `tools/`); the app itself needs only `cadquery-ocp`.

## Library gotchas (versions in uv.lock)

- OCP 8 (`cadquery-ocp`): `TopTools_IndexedMapOfShape` is gone (dedupe sub-shapes with `hash()` on `TopExp_Explorer` results); `TopoDS.Face(...)` has no `_s` suffix, but most other statics do (`BRep_Tool.Triangulation_s`, `BRepGProp.VolumeProperties_s`); `Bnd_Box.Get()` fails, use `CornerMin()/CornerMax()`.
- MCP Python SDK v2: `from mcp.server.mcpserver import MCPServer` (FastMCP was renamed).
- OCC converts STEP units to millimetres on import.
