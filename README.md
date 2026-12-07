# STEP Inspector

**An exploration: what happens when an LLM can call a CAD kernel?** Drop a STEP file into the web app, see it in 3D, and ask in plain English. Claude chooses which geometry tools to run, Open Cascade does every measurement, and the 3D viewer shows what the answer is about.

> The LLM composes. The kernel measures. Workflows replay without the LLM.

By Maher James. Built with [Claude Code](https://claude.com/claude-code).

---


https://github.com/user-attachments/assets/34c8761d-4f9b-46e9-a1e2-244feffee194


## The question

LLMs can't measure geometry: asked how thick a wall is, a model will guess. CAD kernels measure exactly, but only answer the question you already know how to ask. This project explores what happens when you put the two together, under four rules:

- **The LLM never produces a number.** Every value comes from a deterministic tool call on the exact B-rep geometry, and the answer shows which tools ran.
- **The LLM composes; the tools stay generic.** 29 small operations (select, measure, relate, aggregate, show) cover questions nobody wrote code for. A design check is a composition, not a new feature.
- **Reasoning is captured once, then replayed without the LLM.** A multi-step answer can be saved as a workflow that reruns on any part, deterministically, for a fraction of a cent.
- **It verifies; it doesn't decide.** Results are measured facts, and pass/fail against the user's own limits. Conclusions and design changes stay with the engineer.

Everything runs on open tools: Open Cascade as the kernel, STEP (ISO 10303) as the input.

## What the experiment shows

A design review played through on generated parts whose correct answers are known (see [Test parts](#test-parts-synthetic-with-answer-keys)):

| Step | Asked | Result |
|---|---|---|
| Get facts | "What are the overall size, volume and mass in aluminium 6061?" | 120 × 80 × 40 mm, 138.4 cm³, 374 g. One tool call, 5 s. |
| Verify a rule | "Show the wall thickness and highlight anything under 1 mm." | About 63,000 exact rays. Rib 2 lights up red at 0.8 mm. |
| Capture it | "Save that as a workflow called wall-check: the part is an input, keep 1 mm as the default limit." | `/wall-check` is saved, after a replay confirms it reproduces the result. |
| Replay without the LLM | `/wall-check` on the supplier's revision B | Thinnest wall 1.2 mm, nothing flagged. 5 s, $0.002 (only the two-line summary uses a model). |
| Pull a table | "List every hole with its diameter, depth and depth-to-diameter ratio, and export the table as a CSV." | 7 holes; the Ø2.5 side port is 30 mm deep (12D). CSV download. |
| Scale up | On a 1,169-part fuselage panel, select a clip: "Find all parts like this one", then "Do all the CLIP-101 parts have the same volume? … compare their wall thickness with this clip." | 45 parts share the shape, one numbered CLIP-102. Two CLIP-101s have 24% more volume than the other 42: 2.0 mm sheet instead of 1.6 mm. |

Every one of those findings is planted in a generated part, and the test suite checks that the tools find it.

## What I learned

- **Narrow questions get exact answers.** "Size, volume and mass" is one tool call and always right. "Tell me about this part" makes the model interpret the part's flat levels, and on a pocketed housing it miscounted the pockets. The tools were right; the open-ended reading of them was not.
- **One tool's blind spot is another tool's job.** Shape similarity compares outlines after scaling, by design, so a 2.0 mm clip matches a 1.6 mm one. The mismatch is caught by measured checks: volume per part number, then wall thickness against a normal clip (2.0 mm vs 1.6 mm). Composition covers what a single tool misses.
- **Round trips cost more than geometry.** The tools run in milliseconds; the time goes to the model's sequential calls. Sending a known sequence as one pipeline cut an edge-margin check from 14 round trips (37 s) to 1 (13 s). Letting the model plan whole chains ahead was inconclusive: without a typed schema per step, it guesses argument names.
- **Big data has to skip the model.** A wall-thickness map is about 2 MB; Claude gets a 1 KB summary with located thin regions, and the map goes straight to the viewer.
- **Engineers notice 0.02 mm.** Once a part is meshed, Open Cascade's default bounding box pads by the mesh tolerance, so a 120 mm part read 120.02 mm. The kernel now uses the exact box.

## Capabilities

| Feature | Example | How |
|---|---|---|
| **Ask about a part** | "What are the overall size, volume and mass in aluminium 6061?" | Claude combines generic tools and answers with measured numbers. |
| **Highlight and zoom** | "Highlight the flange bolt holes" | Tool results carry viewer actions: the browser highlights faces and moves the camera to a clear line of sight. |
| **Wall-thickness heat map** | "Show the wall thickness and highlight anything under 1 mm." | One exact ray per surface point (about 60,000 rays, around 1 s), drawn as a banded heat map with a legend and a hover readout. |
| **Similar parts** | Select a part, then "find all parts like this one" | Shape matching that ignores position, rotation and size and never uses names. 464 parts searched in 0.05 s. |
| **Design checks** | `/thin-walls`, `/edge-distance`, `/hole-spacing` on a machined housing | Saved workflows built from generic tools: no check-specific code. Each finds the one planted defect in the test part. |
| **Reusable workflows** | "Save that as a workflow called wall-check" → `/wall-check` | Claude saves the steps it ran; anyone replays them on any part with no model in the loop, for about $0.003. |
| **Export** | "Export the table as a CSV" | CSV/JSON download links appear in the chat. |
| **Model tree** | Hide, show and isolate parts | Also available to Claude as a tool ("hide all bolts like this one"). |

---

## Architecture

```mermaid
flowchart TB
    UI["<b>Browser</b><br/>chat · Three.js viewer · model tree"]

    subgraph APP["FastAPI app (one process)"]
        direction TB
        API["<b>api/</b> routers<br/>HTTP + server-sent events only"]
        SVC["<b>services/</b><br/>scene · chat · workflow_runner"]
        REG["<b>workspace.py</b><br/>ModelRegistry: parse each file once<br/>WorkspaceRegistry: one per tab"]
        LLM["<b>llm/</b> LLMBackend interface<br/>run_turn · complete"]
        TB["<b>toolbox.py</b> ToolHost<br/>tool specs · call · ToolError → error result"]
        TE["<b>tool endpoint</b><br/>loopback + per-process token"]
        PIPE["<b>pipeline.py · workflows.py</b><br/>saved workflows replay with no model"]
        OPS["<b>ops/</b> 29 generic tools<br/>select · measure · relate · aggregate · show"]
        ANA["<b>thickness.py · similarity.py</b><br/>heat maps · similar parts"]
        MODEL["<b>model.py</b> Model<br/>stable IDs · meshes · features · fingerprint"]
        K["<b>kernel/</b> the only code importing OCP<br/>load · topology · mesh · query · features"]
    end

    CC["Claude Code CLI<br/>(headless)"]
    MCP["<b>mcp_server.py</b><br/>stateless MCP adapter"]
    CAPI["Claude API<br/>(direct or OpenRouter)"]
    OCC[("Open Cascade<br/>exact B-rep geometry")]

    UI -- "upload · chat · /workflow" --> API
    API -. "streamed events: text, tool calls, viewer actions" .-> UI
    API --> SVC
    SVC --> REG
    SVC --> LLM
    SVC --> PIPE
    LLM -- "claude_code" --> CC
    CC --> MCP
    MCP -- "HTTP" --> TE
    TE --> TB
    LLM -- "claude_api" --> CAPI
    LLM -- "claude_api: tools in-process" --> TB
    TB --> OPS
    PIPE --> OPS
    OPS --> ANA
    OPS --> MODEL
    ANA --> MODEL
    REG --> MODEL
    MODEL --> K
    K --> OCC

    classDef claude stroke:#d97757,stroke-width:2px
    classDef kernel stroke:#5b8dbf,stroke-width:2px
    class CC,CAPI,LLM claude
    class K,OCC kernel
```

Each layer only calls the one below it:

| Layer | Folder | Job |
|---|---|---|
| HTTP | `api/` | Routers that check input and stream server-sent events. No logic. |
| Application | `services/` | Open a file, run a chat turn, run a saved workflow. No HTTP, so it is testable on its own. |
| LLM | `llm/` | One interface (`run_turn`, `complete`) with two backends. Never imports the tools: it is handed a `ToolHost`. |
| Tools | `toolbox.py`, `ops/`, `pipeline.py` | 29 generic geometry tools, and the runner that chains them. |
| Analysis | `thickness.py`, `similarity.py`, `model.py` | Heat maps, shape matching, the loaded model with its stable IDs. |
| Kernel | `kernel/` | The only code that touches Open Cascade. Everything above it gets plain lists and numpy arrays. |

**The model sits behind an interface.** The app asks for two things: an agent turn with the geometry tools (`run_turn`), and a one-shot call with no tools for workflow summaries (`complete`). Every backend streams the same events, so the browser doesn't know which one answered.
- **`claude_code`** (default) runs Claude Code headless, using your `claude` login.
- **`claude_api`** calls the Claude API through the Anthropic SDK, directly or via OpenRouter, with prompt caching and per-turn cost.

Another provider is one new class in `backend/llm/`.

**Face, edge and solid IDs are shared by the viewer and the tools.** This is what lets an answer light up exactly the faces it talks about, and lets a click in the viewer become "this" in a question.

### Design decisions

1. **Generic tools, not bespoke ones.** There are 29 building blocks in five groups: select, measure, relate, aggregate and show. A pitch or edge-distance check is a *composition* of them, never a new tool.
2. **Numbers come from tools, never from the model.** Arithmetic, ranking and pass/fail run in tools (`compute`, `rank`, `filter_items`), so every figure is traceable. The system prompt enforces it.
3. **Geometry, not names.** Parts are recognized by their shape, because STEP part names are often missing or wrong.
4. **The user's selection is the anchor.** "Parts like this one": there is no rules file to maintain and nothing stored.
5. **Big data skips the model.** The heat map (about 2 MB) goes straight to the viewer; Claude gets a 1 KB summary with located thin regions.
6. **Do it once, then replay.** A good multi-step answer becomes a deterministic workflow.

### The tools (`backend/ops/`)

| Group | Tools |
|---|---|
| Overview | `get_model_summary` (states the part's build-up in words: plate thickness, raised and recessed levels), `list_part_names`, `list_solids`, `estimate_mass` |
| Select | `get_faces`, `get_edges`, `get_features` (holes and bosses), `adjacent`, `find_similar` |
| Measure | `center`, `distance` (gap or centre-to-centre), `nearest`, `size`, `angle`, `gaps`, `wall_thickness` |
| Relate | `group_by_line` (rows in any orientation), `touching` |
| Aggregate | `group_values`, `compute` (safe arithmetic), `filter_items`, `rank` |
| Show | `highlight`, `focus`, `set_visibility`, `export` |
| Workflows | `run_pipeline`, `save_workflow`, `list_workflows` |

Every tool takes references in one scheme: `solid:N`, `face:N`, `edge:N`, `feature:S.N` (a hole or boss, measured along its axis) or `[x,y,z]`, singly or as lists. The docstrings are the tool descriptions Claude sees.

### Pipelines and workflows

Claude can send a known sequence of steps in **one** `run_pipeline` call instead of many round trips. A step is `{id, op, args}`; `$id.field` refers to an earlier step's output (mapping over lists); `for_each` loops. The language deliberately has no conditionals and no code. An edge-margin check went from 14 round trips (37 s) to 1 call (13 s).

A **workflow** is a pipeline plus named inputs, saved in `workflows/*.json`:
- Claude offers to save after a multi-step answer. For each number it asks whether it should be required or have a default; selections are always inputs.
- `save_workflow` checks that no part reference is fixed and that every input is used, and replays the workflow before storing it.
- Typing `/name` in the chat runs it directly (`POST /api/workspaces/{id}/workflows/run`), with no model in the loop. Missing inputs bring up a form.
- A fresh, tool-less Haiku call writes a two-line summary from the step log, at about $0.002–0.004.
- The run is attached to your next chat message, so "why?" or "adapt it" goes to Claude with full context.

Because the same input always gives the same output, a workflow can be reviewed and approved once, then shared across teams.

### How the harder features work

**Wall thickness** (`backend/thickness.py`):
1. Flat faces are remeshed to an even grid of about 60,000 triangles; curved faces get their long edges split.
2. From each triangle's centre, one exact Open Cascade ray is cast straight inward to the far side. An odd/even count of the ray's hits handles points on curved faces that sit just outside the material.
3. Rays that run *along* a wall (side faces, hole walls, the end of a web) would read far too long. A per-point inscribed-ball test catches them, and those points take the value of the nearest real wall.

Checked against a generated panel with known thickness: 2, 3 and 6 mm exactly.

**Similar parts** (`backend/similarity.py`):
1. Normalize each solid: 3,000 surface points, centred, turned onto the principal axes of inertia, and scaled to unit RMS size.
2. Exact copies (same volume, area and moments) are compared once.
3. Cheap shape fingerprints (moment ratios, compactness, surface-type mix, a distance histogram) filter out clearly different parts.
4. The survivors are aligned point cloud to point cloud, trying the axis flips (and turns for round parts), refined with ICP, and scored by surface-to-surface distance.
5. The list is ranked and cut at the biggest drop in score.

On the 464-part test panel, one selected shear tie finds 12 matches: 10 identical, and 2 near misses that are made from 2.0 mm sheet instead of 1.6 mm despite sharing a part number.

### Engineering choices

- **Tested against known answers.** The test parts are generated in code, so their correct answers are known exactly. 59 pytest tests check the tools, the saved workflows and the HTTP API against those answer keys, in about 10 seconds and with no model calls (a scripted LLM backend stands in).
- **One way to report errors.** A tool raises `ToolError` with a message the model can act on. The tool box and the pipeline runner turn it into an error result in one place each; anything else is reported as a bug, with its type.
- **Each file parsed once, one conversation per tab.** Models are cached by the SHA-256 of their bytes; every upload gets its own workspace ID, conversation and lock.
- **The tool endpoint is locked down.** Claude Code's MCP server calls back into the app over HTTP. Only loopback callers with a per-process random token get in, and the token is passed in a private temp file, never on a command line.
- **Stable IDs, checked.** Face, edge and solid IDs follow Open Cascade's explorer order. A fingerprint of that order lets tests prove two loads number the faces the same way.

---

## Run it

**Requirements:**
- [uv](https://docs.astral.sh/uv/), which installs Python 3.12 and the dependencies;
- a way to reach Claude, either of these:
  - the [Claude Code](https://claude.com/claude-code) CLI, signed in with `claude auth login` (the default), or
  - a Claude API key, or an OpenRouter key.

**1. Choose how the app talks to Claude.** Copy the settings template:

```bash
cp backend/.env.example backend/.env
```

- To use **Claude Code**, leave `LLM_BACKEND=claude_code`. There is nothing else to set.
- To use the **Claude API**, set `LLM_BACKEND=claude_api` and add `ANTHROPIC_API_KEY=…`, or `OPENROUTER_API_KEY=…` to go through OpenRouter.

`backend/.env` is gitignored, so never commit keys. Changes apply from the next chat message, with no restart. The template also shows how to pick a different backend or model per role, for example Claude Code for chat and the API's Haiku for workflow summaries.

**2. Start the app:**

```bash
uv run --project backend uvicorn server:app --app-dir backend --port 8000
```

**3.** Open http://localhost:8000 and drag a `.step` or `.stp` file onto the window, or click *browse*.

Things to try on `samples/generated/sensor_housing.step` (select the part in the model tree first):
- `What are the overall size, volume and mass in aluminium 6061?`
- `Show the wall thickness and highlight anything under 1 mm.`
- `/edge-distance` and `/hole-spacing`, then load `sensor_housing_rev_b.step` and run `/thin-walls` again

On `samples/generated/stringer_frame_panel.step`, select a shear tie (`TIE-201_001`) in the model tree and ask `Find all parts like this one and show only those`.

Every answer shows its time, cost and token use under it. A chat turn is cut off after 10 tool calls to keep cost in check.

**Run the tests:**

```bash
uv run --project backend pytest tests
```

## Test parts (synthetic, with answer keys)

No suitable free assembly could be found, and we wanted parts with known answers. So the main test parts are **generated in code with CadQuery**, and each generator also writes an answer key (`.json`) so results can be checked.

| File | What it is | Planted / known |
|---|---|---|
| `samples/generated/stringer_frame_panel.step` | 464-part fuselage-style panel: skin, stringers, frames, clips, shear ties, rivets, bolts, nuts | Near-duplicate ties (2.0 vs 1.6 mm), a 1.2D edge distance, a 2.5D rivet pitch |
| `samples/generated/hole_plate.step` | 300 × 150 × 5 mm plate, 50 Ø6 holes | 14 holes under 2D edge distance, 32 under 4D pitch |
| `samples/generated/floor_panel.step` | 600 × 400 mm panel, 3 mm plate, 8 pads, underside pocket | Thickness 2 / 3 / 6 mm, ramps 3→6 mm over 15 mm |
| `samples/generated/sensor_housing.step` | Machined aluminium housing, 120 × 80 × 40 mm, three pockets, bolt-down flanges | One defect per check: a 0.8 mm rib, a hole at 1.09D edge distance, two holes 1.45D apart, a 12D-deep port, sharp pocket corners |
| `samples/generated/sensor_housing_rev_b.step` | The supplier's revision B of the housing | Rib 2 thickened to 1.2 mm, so it passes the wall check; the other four problems remain |
| `samples/generated/fuselage_panel.step` (built locally, 66 MB) | Curved crown panel: skin, 9 stringers, 5 frames, 45 clips, 1,109 rivets | Close rivet pitch, a short edge distance, a thin frame under the same part number, mislabelled clips |

To regenerate them (CadQuery is a dev-only dependency):

```bash
uv run --project backend python tools/generate_panel.py
```

The same goes for `tools/generate_plate.py`, `generate_floor_panel.py`, `generate_housing.py` and `generate_fuselage_panel.py`.

## Project layout

```
backend/
  server.py        entry point: app = create_app()
  api/             FastAPI routers (workspaces, chat, workflows, tools, files): HTTP and SSE only
  services/        what the app does, no HTTP: open a file, run a chat turn, run a workflow
  prompts/         system prompt and workflow-summary prompt (Markdown)
  llm/             LLM layer: base.py (interface + events), claude_code.py, claude_api.py
  .env.example     settings template: which backend, keys, models
  mcp_server.py    one MCP tool per op, forwarded to the app over HTTP
  workspace.py     model and workspace registries (each file parsed once, one workspace per upload)
  toolbox.py       tool specs and calls for one workspace (the LLM layer's ToolHost)
  ops/             all 29 tools, one module per kind (select, measure, relate, aggregate,
                   show, export, meta) + registry and ToolError; docstrings = tool descriptions
  config.py        every path and limit in one place
  pipeline.py      the pipeline language runner and standard step logs
  workflows.py     save, validate, load and replay workflows
  model.py         the loaded model: shape, faces, edges, solids, lazy meshes, fingerprint and features
  kernel/          the only code importing Open Cascade: STEP loading (XCAF), topology and ID
                   order, meshing (viewer + analysis meshes), measurements, cylindrical features
  thickness.py     wall-thickness sampling for the heat map
  similarity.py    shape similarity
frontend/          chat, Three.js viewer, model tree (plain ES modules, no build step)
workflows/         saved workflows (JSON)
tools/             generators for the synthetic test parts
samples/generated/ synthetic test parts and their answer keys
tests/             pytest suite (answer keys as the oracle)
demo/              script that records the demo video; logo
```

`CLAUDE.md` has deeper implementation notes and gotchas.

## Limitations

- **Claude's wording varies between runs.** The numbers come from tools, but the interpretation around them can differ, so check answers against the answer keys when it matters.
- **A local app.** Each browser tab gets its own workspace, but there are no user accounts, and the server keeps workspaces in memory (a restart asks you to drop the file in again).
- **The chat needs Claude:** either a signed-in `claude` CLI or an API key. Saved workflows run without a model; only their two-line summary uses Haiku.

## What's next

- **Section cuts:** cut the part at any location and measure the profile.
- **Flange and bracket checks:** for L, Z and U brackets.
- **A shared, signed-off workflow library.**
- **Smart fallback:** hand a replay to Claude when it meets something new.
- **More LLM backends:** other providers behind the same interface.
- **A command-line runner for workflows,** so checks run headless inside PLM, CI and batch pipelines.

## License

MIT: see [LICENSE](LICENSE). Built on [Open Cascade](https://dev.opencascade.org/) through [OCP](https://github.com/CadQuery/OCP), [three.js](https://threejs.org/) and [FastAPI](https://fastapi.tiangolo.com/); the test parts are generated with [CadQuery](https://github.com/CadQuery/cadquery).
