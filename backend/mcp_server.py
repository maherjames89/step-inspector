"""MCP server exposing STEP geometry tools to Claude.

The web server writes the uploaded file to .work/current.step plus .work/current.json.
These tools always operate on that "current model", so Claude never handles paths.
"""

import json
from pathlib import Path

from mcp.server.mcpserver import MCPServer

import geometry as g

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
        shape = g.load_step(meta["path"])
        _cache.clear()
        _cache.update(key=key, name=meta["name"], shape=shape, faces=g.face_map(shape))
    return _cache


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
        "solids": len(g.solids(shape)),
        "faces": len(faces),
        "bounding_box": {"min": [g._r(x) for x in bb["min"]], "max": [g._r(x) for x in bb["max"]],
                         "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]},
        "volume_mm3": g._r(vol),
        "surface_area_mm2": g._r(g.area(shape)),
        "center_of_mass": g._vec(com),
        "face_types": types,
    }


@mcp.tool()
def list_solids() -> list:
    """List every solid body in the model (parts in an assembly appear as separate solids)
    with its volume, centre of mass, bounding box size and face count. Lengths in mm."""
    out = []
    for i, s in enumerate(g.solids(_model()["shape"]), start=1):
        vol, com = g.volume_props(s)
        bb = g.bounding_box(s)
        out.append({
            "solid_id": i, "volume_mm3": g._r(vol), "center_of_mass": g._vec(com),
            "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])],
            "faces": len(g.face_map(s)),
        })
    return out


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
