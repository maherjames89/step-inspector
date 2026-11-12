# STEP File Claude Agent - Hackathon Plan

Solo build for the internal Anthropic-sponsored hackathon. Deadline: end of November 2026. Judging criteria unknown, so ask the organizers.

Source: Claude Docs — https://claude.ai/artifact/TKeu7JvZHiKUbRpnhNMtD1

## Goal

A Claude agent that reads a STEP file and answers plain-English questions about its geometry, using an MCP server of Open Cascade tools. Claude does the reasoning and explanation; the tools do the geometry.

## Architecture

- MCP server in Python wrapping Open Cascade (pythonocc or CadQuery's OCP bindings).
- Keep tools coarse and meaningful, not dozens of low-level calls, so the agent chains a few good ones instead of looping.
- Later: export mesh to glTF and show it in a Three.js viewer, scaffolded with Claude Code.
- Stretch: tools return face or feature IDs that map to the mesh so the viewer can highlight results.

## Milestone 1: General assistant

Load a STEP file and answer general questions. First tools:

- Assembly tree and part count
- Bounding box and overall dimensions
- Volume and estimated mass for a chosen material
- List holes with diameters and positions

Target a day or two, but budget extra in case the Open Cascade install is fiddly. Build a face adjacency graph early, since milestones 2 and 3 both need it.

## Milestone 2: Part-level fastener checks

- Scope is a single part only, no assembly-level checks.
- Check hole pitch is at least 2 times hole diameter, and hole edge distance.
- Rules are made up for the demo, so make them configurable and label them as such.
- Output a pass or fail list naming the offending holes.

## Milestone 3 (ambitious): Flange detection and section cut suggestions

- Scoped to sheet-metal-style brackets such as L, Z and U shapes.
- Approach: build the face adjacency graph, find large roughly parallel planar face pairs separated by a small gap, and treat each pair as one flange. Thickness is the gap. Bends show up as cylindrical faces linking flanges.
- A tool returns the bounding edges already grouped per flange, with lengths and directions. Claude finds where edges step, taper or meet a bend and proposes section cut planes perpendicular to the flange there.
- Caveat: no data yet on how well this generalizes. Machined or cast parts with pockets and ribs are out of scope.

## Test files

- Generate L, Z and U brackets with CadQuery, plus variants with a tapered flange or a flange that steps in width, so ground truth is known. Claude Code can write the generator scripts.
- Starter samples from STEP Tools: block.stp (simple), as1_pe.stp (small assembly), rear.stp (complex).
- NIST test cases for AP242 and AP203, some with PMI, a few that fit together in an assembly.

## Existing tools and build-vs-reuse decision

Decision: build our own MCP server, but install an existing one first as a reference and compare outputs on the same sample files. Disagreements point to bugs in ours or theirs, and "validated against an existing tool" is a good demo line.

- cad-mcp-server (GitHub: ottonic/cad-mcp-server, also mattmohandiss/cad-mcp-server) opens STEP files with Open CASCADE and answers size, volume, hole and boss diameters, wall thickness, clearance, draft, cross-sections and revision comparison. Runs locally, read-only, MIT licensed.
- It overlaps heavily with Milestone 1, so our differentiators are the part-level fastener checks, the flange and section cut logic, and the Three.js viewer with a live activity feed.
- Claude Code skills for CadQuery exist (for example gAmUssA/cadquery-skills and Ericonaldo/Claude-CAD-skill, which also produces a Three.js preview). Useful for generating the L, Z and U test brackets.
- Not verified: how well any of these work in practice.

## Runtime decisions

- Runs locally on one machine, no hosting.
- Use Claude Code in headless mode instead of the Anthropic API, so no custom agent loop. Check early how well it streams intermediate tool calls, and which event types the current version emits.
- Confirm with the organizers that Claude Code counts as an eligible Anthropic product.
- Chat panel shows a live activity feed: tool calls, short reasoning summaries and results as they happen, with detail collapsible, then the final answer.
- Backend reads the headless JSON event stream and pushes it to the browser over websockets or server-sent events.

## Geometry layer design principle

The choice between CadQuery, build123d and raw Open Cascade is an evolving decision, not a fixed one. Keep it cheap to change with an adapter pattern.

- Define one geometry backend interface (for example get bounding box, list holes, build face graph) that the MCP tools call. Only the implementations touch the geometry library.
- Start with whichever implementation is fastest, such as CadQuery, and move parts to raw Open Cascade as the need appears. CadQuery shapes expose the underlying OCC objects when needed.
- The MCP tools and Claude's behavior stay unchanged when an implementation is swapped.
- Possible extra implementation or comparison target: the existing cad-mcp-server, for validation.
- Don't over-engineer: write the interface only after two or three working functions exist, so it reflects real needs.
- Trade-off: raw Open Cascade teaches the kernel more deeply, but is more verbose and slower to build with.

## Step zero: explore before defining tools

The tool list should come from what real STEP files contain, so the first desktop session is exploration, not building. Exact CadQuery and Open Cascade calls are unverified here, so confirm them against the docs with Claude Code.

Mental model:

- Importing a STEP file gives back a shape, typically a solid or a compound of solids.
- The hierarchy is solid, then shells, then faces, then edges, then vertices. Most inspection questions mean walking this hierarchy and measuring something.
- Solids give volume and bounding box. Faces give surface type (plane, cylinder, cone and so on), area and normal. Cylindrical faces give radius and axis, which is how holes are found. Edges give length and curve type.

First exploration task:

1. Have Claude Code write a small script that loads block.stp and prints the hierarchy with the properties above.
2. Repeat on as1_pe.stp to see assembly structure.
3. Only then draft the tool list. Likely candidates: list solids, bounding box, volume, faces by type, find cylindrical faces (holes), measure distance between features.

## Viewer mapping: STEP faces to mesh

The browser cannot draw exact STEP geometry, so Open Cascade tessellates it into triangles, exported as glTF and shown in Three.js. Exact geometry stays on the Python side for measuring; the mesh is only for looking.

- Mapping is one face to many triangles. Tessellate face by face and make each face its own mesh or triangle group, named with a stable face ID.
- Tools return the same face IDs, so the viewer can find the mesh with that ID and highlight it.
- Import the STEP file once per session and keep the shape in memory. Build the face list once, and use that same list for both the glTF export and every tool call, so the order cannot drift.
- If a new file is loaded or the server restarts, rebuild the face list and reload the viewer together.
- Highlighting remains a stretch goal after a plain viewer works.

## Rough timeline

- Week 1: learn the STEP format, load samples in Open Cascade, print assembly tree and bounding box.
- Week 2: MCP server with the first tools, connect to Claude, ask plain-English questions, add hole checks.
- Week 3: glTF export and Three.js viewer, then flange and section cut work if time allows, then rehearse the demo.

## Open questions

- What are the judges scoring on, and how long is the demo?
- Highlighting in the viewer: stretch goal only after a plain viewer works.
