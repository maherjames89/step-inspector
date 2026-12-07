# Rearchitecture plan

Working notes for the modular rearchitecture. Written 6 Dec 2026 from four layer reviews (frontend, server/API, tools/MCP/LLM, geometry core) plus an independent SOLID / design-pattern review of the viewer design. Status: steps 1 (tests), 2 (registries, ToolContext, MCP over HTTP), 3 (ops split, ToolError), 4 (kernel boundary) and 5 (api / services / config / prompts) are done. Delete or fold into `ARCHITECTURE.md` when done.

## Decisions (agreed with the owner)

1. **Registry, not a file handoff.** Loaded objects live in registries inside the server process. Everything else refers to them by an ID (text), never a memory address. `model.current()` and `.work/current.json` go away.
2. **The viewer is driven by backend "viewer verbs", not tool names.** The browser must not know which tool ran.
3. **Tests first.** The generated parts have JSON answer keys; use them as the oracle before moving any code.
4. **Tools stay atomic and generic** (existing rule in CLAUDE.md).

## 1. Registries

```python
class ModelRegistry:
    """Parse each STEP file once. Key = hash of the file's bytes."""
    def load(self, path) -> ModelId: ...        # parse if unseen, else reuse
    def get(self, model_id) -> Model: ...

class Workspace:
    id: WorkspaceId
    model_id: ModelId
    conversation: Conversation
    view: ViewState
    last_workflow: dict | None
    lock: asyncio.Lock                          # one turn at a time

class WorkspaceRegistry:
    def create(self, model_id) -> Workspace: ...
    def get(self, ws_id) -> Workspace: ...      # KeyError -> 404
    def drop(self, ws_id) -> None: ...
```

- Two keys on purpose: the parsed model is keyed by **file hash** (same file in two tabs = one parse, one mesh); the workspace is keyed by its **own ID** (two tabs get separate conversations and views).
- Lifetime: upload creates a workspace, the browser keeps its ID in `sessionStorage`; drop after N minutes idle or when there are too many; drop a model when no workspace references it.

### Why a process boundary matters

A process is one running program with its own private memory. We have three: the FastAPI server, the `claude` CLI (started per chat turn), and its child MCP tool server. They share no memory, so today the MCP process re-parses the STEP file every turn, and the API backend keeps two copies in the server process (`session["model"]` and `current()`).

| Caller | How it gets a `ToolContext` |
|---|---|
| API backend, workflow runs, tests | `registry.context(ws_id)`, direct in-process call |
| Claude CLI backend (MCP subprocess) | `STEP_WORKSPACE=<id>` in the env; the MCP adapter forwards each call to `POST /api/workspaces/{id}/tools/{name}`, which runs the tool in the server process |

## 2. Tool context (replaces `model.current()`)

```python
@dataclass
class ToolContext:
    model: Model
    workspace: Workspace          # tools update ctx.workspace.view directly
    artifacts: ArtifactStore      # exports and thickness maps; owns paths and URLs

def highlight(ctx, refs, label=None):
    faces = resolve(ctx.model, refs)
    ctx.workspace.view.apply(Highlight(faces, label))   # viewer verb, no tool names
    return {"count": len(faces)}                         # all the LLM sees
```

Viewer updates go through the context (side channel), **not** inside the tool result. That keeps the LLM layer ignorant of the viewer, so any future backend gets viewer updates for free, and the LLM does not pay tokens for face-ID lists.

## 3. View state (reviewed design, "B-prime")

The backend owns a typed `ViewState` per workspace; the browser renders it. Source: independent SOLID review. Current design violates Open/Closed (a new viewer tool means editing `ops.py`, `VIEWER_OPS` in `pipeline.py:26`, the name if-chain in `applyViewer` `app.js:790`, and the workflow zoom fallback `app.js:1121`), Single Responsibility (`applyViewer` also builds export links) and Dependency Inversion (the browser depends on tool names and result shapes).

Viewer verbs, the only vocabulary the browser knows:

```json
{"type": "view", "actions": [
  {"do": "highlight", "faces": [12, 13], "label": "Like CLIP-101"},
  {"do": "highlight", "faces": [88], "label": "Near misses", "shade": "light"},
  {"do": "hide", "solids": [4]},
  {"do": "heat_map", "url": "...", "range": [0, 1], "legend": []},
  {"do": "focus", "box": [], "faces": [12], "seq": 7}
]}
```

Corrections from the review that must be kept:

- **Focus is a one-shot command with a sequence number**, not state, or every snapshot would yank the camera back after the user orbits away. The client applies a focus only when `seq` is new.
- **Camera, hover and picking stay client-side.** The backend says where to focus; the browser works out the angle.
- **Selection stays client-owned** (already sent with each chat message, `server.py:241-246`).
- **Tree eye toggles are intents**: the browser sends `POST /api/workspaces/{id}/view` so a snapshot does not overwrite them.
- **Turn boundaries are events** (`turn_start`, `workflow_start`) so "a new answer replaces the highlights" is one reducer rule, not a `turnHasHighlighted` flag in the browser.
- **Exports get their own `artifact` event**; download links are not view state.
- Store face IDs (or solid IDs expanded client-side) and the heat-map URL, never mesh data. Full snapshot each time; it is small.
- Reset the view state on upload.
- `find_similar` and similar tools just emit two `highlight` verbs; the browser no longer knows it exists.

## 4. API shape

```
POST /api/workspaces                      upload -> {workspace_id, mesh, tree}
POST /api/workspaces/{id}/chat            SSE: text | tool | view | artifact | done
POST /api/workspaces/{id}/workflows/run
GET  /api/workspaces/{id}/view            snapshot on reload
POST /api/workspaces/{id}/view            browser intents
```

Typed SSE events (one schema, shared with the frontend). Errors: one `ToolError` exception mapped once per adapter, `isError` set correctly (today a returned `{"error": ...}` goes out as `isError: false`). `done` carries usage on every path.

## 5. Target layout

```
backend/geometry_copilot/
  config.py              paths, limits, model names (one place; `.work` is hard-coded in 4 files today)
  kernel/                the ONLY package importing OCP: io, topology (IsSame + fingerprint), mesh, query
  domain/                Document, Ref, Feature dataclasses; Model = Document + AnalysisCache
  analysis/              features, thickness, similarity, levels (pure numpy, paths injected)
  tools/                 registry.py (@tool(...) -> ToolSpec, one schema source), context.py,
                         select / measure / relate / aggregate / viewer / export, meta.py
  pipeline/              runner.py, workflows.py (WorkflowStore)
  adapters/              mcp.py, anthropic_tools.py (both consume registry.specs())
  llm/                   base.py (typed events), claude_code.py, claude_api.py, fake.py
  api/                   main.py (create_app), routers: models, chat, workflows, artifacts, events.py
  services/              workspace.py, chat.py, workflow_runner.py, artifacts.py
  prompts/               system.md, summary.md
frontend/                main.js, store.js, api.js, protocol.js, viewer/*, chat.js, workflows.js, upload.js, tree.js
tests/
```

## 6. Order of work

1. **Tests first**: pytest oracle tests on `hole_plate`, `floor_panel`, `sensor_housing`, `stringer_frame_panel` (answer keys in `samples/generated/*.json`); pipeline and workflow unit tests; replay saved workflows; `FakeBackend` API tests; `node --test` for pure JS helpers. Estimated runtime under 15 s.
2. **Registries + `ToolContext`**: remove `model.current()` and `current.json`; MCP adapter forwards to the server over HTTP.
3. **Split `ops.py`** into `tools/` (with a registry and typed viewer verbs); one error convention; no mid-file or in-function imports (a dependency-direction problem: `ops` imports `pipeline`/`workflows`, which are built on top of it).
   *Done as `backend/ops/` (`tools/` already holds the part generators). Typed viewer verbs moved to step 6, where the browser side changes with them. Imports are all top-level now, but `ops/meta.py` still imports `pipeline`/`workflows`; resolving that direction belongs with step 5 (services).*
4. **Kernel boundary and domain types**: OCP only in `kernel/`; deduplicate with `IsSame`; add a model fingerprint; separate the viewer mesh from the analysis mesh.
   *Done as `backend/kernel/` (load, topology, mesh, query, features); `geometry.py` is gone and nothing else imports OCP. `IsSame` was not needed: OCP 8's `hash()` already ignores orientation, and the two give identical results on the generated parts. The viewer mesh is now derived from the numpy analysis mesh (one meshing pass); output checked byte-identical to the old code on the housing and the stringer panel. Domain dataclasses (`Ref`, `Feature`) deferred: this step only moved code.*
5. **Server into routers/services/config**; prompts into files.
   *Done: `api/` (routers + `create_app`), `services/` (`scene`, `chat`, `workflow_runner`), `config.py` (all paths and limits; `.work` and `workflows/` now named once), `prompts/*.md`. Kept the flat module layout (no `geometry_copilot/` package) so the run command is unchanged. The `ops` → `pipeline` direction from step 3 needed no move: `pipeline.py` imports only `ops.registry` and gets the op table passed in, and `workflows.py` only `pipeline`, so `ops/meta.py` sits on top of both with no cycle.*
6. **Frontend split**: `protocol.js` + `store.js` first; remove the tool-name switch.
7. `ARCHITECTURE.md` with decision records, GitHub Actions CI, README diagram.

## 7. Quick wins that can land at any time

- Run upload parsing and meshing in `asyncio.to_thread`; cap the upload size; write to a temp file and rename only after a successful parse (a bad upload currently destroys the good file).
- Add an Origin check on POSTs (multipart upload is CSRF-able from any website via localhost).
- Return 409 for "no model loaded"; make `pipeline._lookup` public.
- Frontend: check `res.ok`, wrap SSE `JSON.parse`, dispose materials and textures on model load, remove the redundant `?v=N`, add `aria-live` and input labels, one product name ("Geometry Copilot", not "STEP Inspector").
- `logging` instead of `print`; merge the copied `hasattr(t, "name")` enum helper.

## 8. Open details for the implementer

1. Thread safety: tools run under `to_thread` and `cached_property` is not thread-safe; the model's lazy mesh and feature builds need a lock.
2. The HTTP door for the MCP adapter must accept localhost connections only.
3. Model load: parse in a thread, size cap, temp file, keep the old model on failure.
4. Parameter names are inconsistent across tools (`of` / `ref` / `refs` / `solid_ids`); standardising on refs changes saved workflows, so bump the pipeline version or add a migration.
5. `costUsd` means cumulative-per-session for the CLI backend and per-turn for the API backend; make it consistent in the typed events.
