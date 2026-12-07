"""Overview: what is in the model (summary, part names, solids) and mass estimates."""

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Plane
from OCP.TopAbs import TopAbs_REVERSED

import geometry as g

from .refs import base_name, match_solids
from .registry import ToolError, op

MATERIALS_G_PER_CM3 = {
    "aluminum_6061": 2.70, "steel": 7.85, "stainless_304": 8.00, "titanium_ti6al4v": 4.43,
    "brass": 8.50, "copper": 8.96, "abs": 1.04, "pla": 1.24, "nylon": 1.14,
}


# --------------------------------------------------------------------------- overview

@op
def get_model_summary(model) -> dict:
    """Overview of the loaded STEP model: solid and face counts, overall bounding box
    dimensions, total volume and surface area, how many faces of each surface type, a mean
    wall estimate, and the main flat levels. All lengths are in millimetres. Call this first.
    structure states how the flat faces relate (plate thickness between the main faces, faces
    standing proud or recessed). The envelope is the overall extents, not a wall thickness.
    curved_faces says where each curved surface type sits. mean_wall_estimate_mm is
    2 x volume / area: close to the typical thickness of plate- and shell-like parts.
    flat_levels groups the larger planar faces by direction and offset along it (e.g. a
    plate's bottom, top, pocket floors and pad tops), largest area first. Surface types alone
    don't say what a face is (B-spline faces can be ramps, blends or fillets): check with
    get_features / adjacent / size before naming it, or say you have not checked."""
    bb = model.bbox
    vol, com = g.volume_props(model.shape)
    area = g.area(model.shape)
    types: dict = {}
    extent: dict = {}
    for f in model.faces:
        t = g.surface_type(f)
        types[t] = types.get(t, 0) + 1
        if t != "plane":
            b = g.bounding_box(f)
            lo, hi = extent.get(t, (np.full(3, np.inf), np.full(3, -np.inf)))
            extent[t] = (np.minimum(lo, b["min"]), np.maximum(hi, b["max"]))
    levels = _flat_levels(model)
    # Where the curved faces sit, e.g. "bspline: 32 faces, z 3.0..6.0" (between two levels).
    curved = {t: {"faces": types[t], "spans": {a: [g._r(lo[k]), g._r(hi[k])] for k, a in enumerate("xyz")}}
              for t, (lo, hi) in extent.items()}
    structure = [f"{lv['at']} ({lv.get('facing', '')}): {lv['note']}" for lv in levels if "at" in lv]
    return {
        "file": model.name,
        "units": "mm",
        "solids": len(model.solids),
        "faces": len(model.faces),
        # Plain statements first: what the flat faces say about the part's build-up.
        "structure": structure,
        "mean_wall_estimate_mm": g._r(2 * vol / area) if vol > 0 else None,
        "envelope": {"note": "overall extents including any raised features; NOT a wall thickness",
                     "min": [g._r(x) for x in bb["min"]], "max": [g._r(x) for x in bb["max"]],
                     "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]},
        "volume_mm3": g._r(vol),
        "surface_area_mm2": g._r(area),
        "center_of_mass": g._vec(com),
        "face_types": types,
        "curved_faces": curved,
        "flat_levels": levels,
    }


def _flat_levels(model, top=8):
    """Planar faces grouped by (normal, offset along it): the levels a part is built from."""
    total = g.area(model.shape) or 1.0
    groups: dict = {}
    for i, f in enumerate(model.faces, 1):
        s = BRepAdaptor_Surface(f)
        if s.GetType() != GeomAbs_Plane:
            continue
        pl = s.Plane()
        d, o = pl.Axis().Direction(), pl.Location()
        n = np.array([d.X(), d.Y(), d.Z()])
        if f.Orientation() == TopAbs_REVERSED:
            n = -n
        off = float(np.dot(n, [o.X(), o.Y(), o.Z()]))
        key = (tuple(np.round(n, 3)), round(off, 2))
        a = g.area(f)
        grp = groups.setdefault(key, {"normal": [float(x) + 0.0 for x in np.round(n, 3)],
                                      "offset": round(off, 3), "faces": 0, "area_mm2": 0.0})
        grp["faces"] += 1
        grp["area_mm2"] += a
        b = g.bounding_box(f)
        dims = sorted((np.array(b["max"]) - np.array(b["min"])).tolist(), reverse=True)[:2]
        grp.setdefault("_sizes", []).append(dims)
    out = sorted(groups.values(), key=lambda r: -r["area_mm2"])
    out = [r for r in out if r["area_mm2"] >= 0.01 * total][:top]
    for r in out:
        r["area_mm2"] = round(r["area_mm2"], 1)
        n = np.array(r["normal"])
        k = int(np.argmax(np.abs(n)))
        if abs(n[k]) > 0.999:           # axis-aligned: say where it is, and which way it faces
            r["at"] = f"{'xyz'[k]}={round(r['offset'] * n[k], 3) + 0.0}"
            r["facing"] = ("+" if n[k] > 0 else "-") + "xyz"[k]
    # Spell out how the levels relate, so nobody has to work it out: the largest face of each
    # direction is "main"; other levels facing the same way are raised or recessed from it.
    main = {}
    for r in out:
        main.setdefault(tuple(r["normal"]), r)
    for r in out:
        m = main[tuple(r["normal"])]
        if r is m:
            opp = main.get(tuple(-np.array(r["normal"]) + 0.0))
            if opp is not None:
                gap = round(r["offset"] + opp["offset"], 3)
                r["note"] = f"main face; {abs(gap)} mm from the main face on the opposite side"
            else:
                r["note"] = "main face in this direction"
        else:
            d = round(r["offset"] - m["offset"], 3)
            where = (f"standing {abs(d)} mm proud of" if d > 0 else f"recessed {abs(d)} mm into the part from")
            sz = np.median(np.array(r["_sizes"]), axis=0)
            each = f"each about {g._r(sz[0])} x {g._r(sz[1])} mm"
            count = f"{r['faces']} separate faces, {each}" if r["faces"] > 1 else f"1 face, about {g._r(sz[0])} x {g._r(sz[1])} mm"
            r["note"] = f"{where} the main {r.get('facing', 'parallel')} face ({count}, {r['area_mm2']} mm2 in total)"
    for r in out:
        r.pop("_sizes", None)
    return out


@op
def list_part_names(model) -> list:
    """Names of the parts in the model (from the STEP file) with how many solids carry each,
    ignoring instance suffixes like _001 or #2. Cheap overview of what an assembly contains."""
    counts: dict = {}
    for s in model.solids:
        b = base_name(s["name"])
        counts[b] = counts.get(b, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]


@op
def list_solids(model, name_contains: str = "", limit: int = 100) -> list:
    """List solid bodies (parts in an assembly appear as separate solids) with solid_id, name
    from the STEP file, parent assembly, volume, centre of mass, bounding box size and face
    count. Lengths in mm. Filter with name_contains (case-insensitive); large assemblies are cut
    at `limit` rows, so use list_part_names for an overview first."""
    solids = match_solids(model.solids, None, name_contains) if name_contains else model.solids
    out = []
    for s in solids[:limit]:
        vol, com = g.volume_props(s["shape"])
        bb = g.bounding_box(s["shape"])
        out.append({
            "solid_id": s["id"], "ref": f"solid:{s['id']}", "name": s["name"],
            "assembly": "/".join(s["path"]),
            "volume_mm3": g._r(vol), "center_of_mass": g._vec(com),
            "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])],
            "faces": len(s["faceIds"]),
        })
    if len(solids) > limit:
        out.append({"truncated": f"{len(solids) - limit} more solids not shown"})
    return out


@op
def estimate_mass(model, material: str = "", density_g_per_cm3: float = 0.0) -> dict:
    """Estimate mass from the model's volume. Give a known material name or an explicit
    density in g/cm3. Known materials: aluminum_6061, steel, stainless_304, titanium_ti6al4v,
    brass, copper, abs, pla, nylon."""
    if density_g_per_cm3 <= 0:
        key = material.lower().replace(" ", "_")
        if key not in MATERIALS_G_PER_CM3:
            raise ToolError(f"Unknown material '{material}'.", known=list(MATERIALS_G_PER_CM3))
        density_g_per_cm3 = MATERIALS_G_PER_CM3[key]
    vol, _ = g.volume_props(model.shape)
    grams = vol / 1000 * density_g_per_cm3
    return {"volume_cm3": g._r(vol / 1000), "density_g_per_cm3": density_g_per_cm3,
            "mass_g": g._r(grams, 1), "mass_kg": g._r(grams / 1000)}


