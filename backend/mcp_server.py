"""MCP server exposing STEP geometry tools to Claude.

The web server writes the uploaded file to .work/current.step plus .work/current.json.
These tools always operate on that "current model", so Claude never handles paths.
"""

import json
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import geometry as g
import similarity

WORK = Path(__file__).resolve().parent / ".work"
mcp = MCPServer("step")

MATERIALS_G_PER_CM3 = {
    "aluminum_6061": 2.70, "steel": 7.85, "stainless_304": 8.00, "titanium_ti6al4v": 4.43,
    "brass": 8.50, "copper": 8.96, "abs": 1.04, "pla": 1.24, "nylon": 1.14,
}

_cache: dict = {}


def _model():
    meta_path = WORK / "current.json"
    if not meta_path.exists():
        raise RuntimeError("No STEP file is loaded. Ask the user to drop one into the app.")
    meta = json.loads(meta_path.read_text())
    key = (meta["path"], meta["loaded_at"])
    if _cache.get("key") != key:
        model = g.load_model(meta["path"])
        shape = model["shape"]
        faces, edges = g.face_map(shape), g.edge_map(shape)
        solids, _ = g.structure(model, faces, edges)  # same IDs as the viewer's tree
        _cache.clear()
        _cache.update(key=key, name=meta["name"], shape=shape, faces=faces, solids=solids)
    return _cache


def _shape_descriptors():
    """Per-solid similarity descriptors, computed once per loaded model (needs the mesh)."""
    m = _model()
    if "descs" not in m:
        mesh = {f["id"]: f for f in g.tessellate(m["shape"], m["faces"], g.bounding_box(m["shape"]))}
        m["descs"] = {s["id"]: similarity.describe(s, mesh, m["faces"]) for s in m["solids"]}
    return m["descs"]


def _base_name(name: str) -> str:
    """'RIVET-4-3.2_017' -> 'RIVET-4-3.2', 'BRACKET #2' -> 'BRACKET' (instance suffixes)."""
    return re.sub(r"(\s*#\d+|_\d+)$", "", name)


def _match(solids, solid_ids, name_contains):
    if solid_ids:
        wanted = set(solid_ids)
        return [s for s in solids if s["id"] in wanted]
    if name_contains:
        needle = name_contains.lower()
        return [s for s in solids if needle in s["name"].lower()
                or any(needle in p.lower() for p in s["path"])]
    return []


@mcp.tool()
def get_model_summary() -> dict:
    """Overview of the loaded STEP model: solid and face counts, overall bounding box
    dimensions, total volume and surface area, and how many faces of each surface type.
    All lengths are in millimetres. Call this first."""
    m = _model()
    shape, faces = m["shape"], m["faces"]
    bb = g.bounding_box(shape)
    vol, com = g.volume_props(shape)
    types: dict = {}
    for f in faces:
        t = g.surface_type(f)
        types[t] = types.get(t, 0) + 1
    return {
        "file": m["name"],
        "units": "mm",
        "solids": len(m["solids"]),
        "faces": len(faces),
        "bounding_box": {"min": [g._r(x) for x in bb["min"]], "max": [g._r(x) for x in bb["max"]],
                         "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]},
        "volume_mm3": g._r(vol),
        "surface_area_mm2": g._r(g.area(shape)),
        "center_of_mass": g._vec(com),
        "face_types": types,
    }


@mcp.tool()
def list_part_names() -> list:
    """Names of the parts in the model (from the STEP file) with how many solids carry each,
    ignoring instance suffixes like _001 or #2. Cheap overview of what an assembly contains."""
    counts: dict = {}
    for s in _model()["solids"]:
        b = _base_name(s["name"])
        counts[b] = counts.get(b, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]


@mcp.tool()
def list_solids(name_contains: str = "", limit: int = 100) -> list:
    """List solid bodies (parts in an assembly appear as separate solids) with solid_id, name
    from the STEP file, parent assembly, volume, centre of mass, bounding box size and face
    count. Lengths in mm. Filter with name_contains (case-insensitive); large assemblies are cut
    at `limit` rows, so use list_part_names for an overview first."""
    solids = _model()["solids"]
    if name_contains:
        solids = _match(solids, None, name_contains)
    out = []
    for s in solids[:limit]:
        vol, com = g.volume_props(s["shape"])
        bb = g.bounding_box(s["shape"])
        out.append({
            "solid_id": s["id"], "name": s["name"], "assembly": "/".join(s["path"]),
            "volume_mm3": g._r(vol), "center_of_mass": g._vec(com),
            "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])],
            "faces": len(s["faceIds"]),
        })
    if len(solids) > limit:
        out.append({"truncated": f"{len(solids) - limit} more solids not shown"})
    return out


@mcp.tool()
def set_visibility(action: str, solid_ids: list[int] | None = None, name_contains: str = "") -> dict:
    """Hide or show solids in the user's 3D viewer and model tree.
    action: "hide", "show", "isolate" (show only these, hide everything else) or "show_all".
    Choose solids by solid_ids, or by name_contains (case-insensitive match on the solid name or
    its parent assembly name, e.g. "rivet" or "CLIP-101"). show_all needs no selection."""
    action = action.lower().strip()
    if action not in ("hide", "show", "isolate", "show_all"):
        return {"error": "action must be hide, show, isolate or show_all"}
    solids = _model()["solids"]
    if action == "show_all":
        return {"action": action, "solid_ids": [], "count": len(solids)}
    matched = _match(solids, solid_ids, name_contains)
    if not matched:
        return {"error": "No solids matched.", "hint": "Call list_part_names to see the names."}
    names = sorted({_base_name(s["name"]) for s in matched})
    return {"action": action, "solid_ids": [s["id"] for s in matched], "count": len(matched),
            "names": names[:20]}


@mcp.tool()
def find_similar(solid_id: int, min_score: float | None = None) -> dict:
    """Find solids that look like the anchor solid: same shape regardless of position,
    rotation or uniform size (holes and small details barely count). Use it whenever the
    user points at a part and says "like this", "similar", "all of these", or names a
    kind of part they have selected. Works from geometry only, never from names.

    Returns match_ids ranked by score (1 = identical shape), the default cutoff (placed at the
    biggest drop in score), and near_misses just below it. Mirror images are listed separately.
    Pass min_score to widen or narrow the group when the user says "include those too" or
    "only exact copies" (0.9+ means near-identical). The viewer already highlights the matches
    and, in a lighter shade, the near misses, so don't offer to highlight them again.
    Names in the result are only for describing the group to the user."""
    m = _model()
    descs = _shape_descriptors()
    try:
        res = similarity.find_similar(solid_id, descs)
    except ValueError as e:
        return {"error": str(e)}
    if min_score is not None:
        pool = res["ranked"]
        matches = [r for r in pool if r["score"] >= min_score]
        near = [r for r in pool if min_score > r["score"] >= 0.2][:6]
    else:
        matches, near = res["matches"], res["near_misses"]
    by_id = {s["id"]: s for s in m["solids"]}
    counts: dict = {}
    for r in matches:
        b = _base_name(by_id[r["solid_id"]]["name"])
        counts[b] = counts.get(b, 0) + 1
    scores = [r["score"] for r in matches]
    return {
        "anchor": {"solid_id": solid_id, "name": by_id[solid_id]["name"]},
        "count": len(matches),
        "match_ids": [r["solid_id"] for r in matches],
        "score_range": [min(scores), max(scores)] if scores else None,
        "mirrored_ids": [r["solid_id"] for r in matches if r["mirrored"]],
        "names_in_group": counts,
        "near_misses": [{"solid_id": r["solid_id"], "name": by_id[r["solid_id"]]["name"],
                         "score": r["score"]} for r in near],
        "cutoff_used": min_score if min_score is not None else res["cutoff"],
    }


@mcp.tool()
def find_cylindrical_features(min_diameter: float = 0.0) -> list:
    """Find cylindrical features: holes (concave, full 360 deg), bosses/pins (convex, 360 deg),
    and partial arcs (fillets, rounds, sheet-metal bends, or holes breaking out through a wall).
    Each has diameter, length along its axis, center point, axis direction, arc_degrees and the
    face_ids it is made of. Lengths in mm."""
    feats = g.cylindrical_features(_model()["faces"])
    return [f for f in feats if f["diameter"] >= min_diameter]


@mcp.tool()
def list_faces(surface_type: str = "", limit: int = 100) -> list:
    """List faces with id, surface type, area (mm2), and for planes the outward normal, for
    cylinders the diameter and axis. Optionally filter by surface_type (plane, cylinder, cone,
    sphere, torus, bspline...). Results are sorted by area, largest first."""
    infos = [g.face_info(i, f) for i, f in enumerate(_model()["faces"], start=1)]
    if surface_type:
        infos = [x for x in infos if x["type"] == surface_type.lower()]
    infos.sort(key=lambda x: -x["area"])
    return infos[:limit]


@mcp.tool()
def estimate_mass(material: str = "", density_g_per_cm3: float = 0.0) -> dict:
    """Estimate mass from the model's volume. Give a known material name or an explicit
    density in g/cm3. Known materials: aluminum_6061, steel, stainless_304, titanium_ti6al4v,
    brass, copper, abs, pla, nylon."""
    if density_g_per_cm3 <= 0:
        key = material.lower().replace(" ", "_")
        if key not in MATERIALS_G_PER_CM3:
            return {"error": f"Unknown material '{material}'.", "known": list(MATERIALS_G_PER_CM3)}
        density_g_per_cm3 = MATERIALS_G_PER_CM3[key]
    vol, _ = g.volume_props(_model()["shape"])
    grams = vol / 1000 * density_g_per_cm3
    return {"volume_cm3": g._r(vol / 1000), "density_g_per_cm3": density_g_per_cm3,
            "mass_g": g._r(grams, 1), "mass_kg": g._r(grams / 1000)}


@mcp.tool()
def highlight_faces(face_ids: list[int], label: str) -> dict:
    """Highlight faces in the user's 3D viewer, with a short legend label (e.g. "Ø5 through
    holes"). Call once per group you want to show; each call gets its own color. Use it whenever
    your answer points at specific features, so the user can see them. Highlights stay visible
    until the first highlight_faces call of a later answer replaces them."""
    n = len(_model()["faces"])
    bad = [i for i in face_ids if not 1 <= i <= n]
    if bad:
        return {"error": f"Unknown face ids {bad}; valid ids are 1..{n}."}
    return {"highlighted": len(face_ids), "label": label}


if __name__ == "__main__":
    mcp.run()
