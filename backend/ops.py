"""Operations on a loaded model: the single implementation behind every caller.

Each operation is a plain function `op(model, **params) -> JSON-serializable`, registered in
OPS by name. Callers:
  - mcp_server.py exposes each one to Claude as a tool (the model argument is filled in),
  - the workflow runner (saved workflows) calls them directly, with no model in the loop.
Docstrings are written for Claude: they become the tool descriptions.
Keep operations generic (select, measure, relate, aggregate, show); domain workflows such as
"fastener pitch" are compositions of them, not operations of their own.
"""

import json
import re

import geometry as g
import similarity

OPS: dict = {}

MATERIALS_G_PER_CM3 = {
    "aluminum_6061": 2.70, "steel": 7.85, "stainless_304": 8.00, "titanium_ti6al4v": 4.43,
    "brass": 8.50, "copper": 8.96, "abs": 1.04, "pla": 1.24, "nylon": 1.14,
}


def op(fn):
    OPS[fn.__name__] = fn
    return fn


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
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Plane
    from OCP.TopAbs import TopAbs_REVERSED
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
        b = _base_name(s["name"])
        counts[b] = counts.get(b, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]


@op
def list_solids(model, name_contains: str = "", limit: int = 100) -> list:
    """List solid bodies (parts in an assembly appear as separate solids) with solid_id, name
    from the STEP file, parent assembly, volume, centre of mass, bounding box size and face
    count. Lengths in mm. Filter with name_contains (case-insensitive); large assemblies are cut
    at `limit` rows, so use list_part_names for an overview first."""
    solids = _match(model.solids, None, name_contains) if name_contains else model.solids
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
            return {"error": f"Unknown material '{material}'.", "known": list(MATERIALS_G_PER_CM3)}
        density_g_per_cm3 = MATERIALS_G_PER_CM3[key]
    vol, _ = g.volume_props(model.shape)
    grams = vol / 1000 * density_g_per_cm3
    return {"volume_cm3": g._r(vol / 1000), "density_g_per_cm3": density_g_per_cm3,
            "mass_g": g._r(grams, 1), "mass_kg": g._r(grams / 1000)}


# --------------------------------------------------------------------------- similarity

@op
def find_similar(model, solid_id: int, min_score: float | None = None) -> dict:
    """Find solids that look like the anchor solid: same shape regardless of position,
    rotation or uniform size (holes and small details barely count). Use it whenever the
    user points at a part and says "like this", "similar", "all of these", or names a
    kind of part they have selected. Works from geometry only, never from names.

    Returns match_ids (and match_refs, "solid:N", for other tools) ranked by score (1 = identical shape), the default cutoff (placed at the
    biggest drop in score), and near_misses just below it. Mirror images are listed separately.
    Pass min_score to widen or narrow the group when the user says "include those too" or
    "only exact copies" (0.9+ means near-identical). The viewer already highlights the matches
    and, in a lighter shade, the near misses, so don't offer to highlight them again.
    Names in the result are only for describing the group to the user."""
    try:
        res = similarity.find_similar(solid_id, model.shape_descriptors)
    except ValueError as e:
        return {"error": str(e)}
    if min_score is not None:
        pool = res["ranked"]
        matches = [r for r in pool if r["score"] >= min_score]
        near = [r for r in pool if min_score > r["score"] >= 0.2][:6]
    else:
        matches, near = res["matches"], res["near_misses"]
    by_id = {s["id"]: s for s in model.solids}
    counts: dict = {}
    for r in matches:
        b = _base_name(by_id[r["solid_id"]]["name"])
        counts[b] = counts.get(b, 0) + 1
    scores = [r["score"] for r in matches]
    return {
        "anchor": {"solid_id": solid_id, "name": by_id[solid_id]["name"]},
        "count": len(matches),
        "match_ids": [r["solid_id"] for r in matches],
        "match_refs": [f"solid:{r['solid_id']}" for r in matches],
        "score_range": [min(scores), max(scores)] if scores else None,
        "mirrored_ids": [r["solid_id"] for r in matches if r["mirrored"]],
        "names_in_group": counts,
        "near_misses": [{"solid_id": r["solid_id"], "ref": f"solid:{r['solid_id']}",
                         "name": by_id[r["solid_id"]]["name"], "score": r["score"]} for r in near],
        "cutoff_used": min_score if min_score is not None else res["cutoff"],
    }


# --------------------------------------------------------------------------- viewer

@op
def set_visibility(model, action: str, solid_ids: list[int] | None = None, name_contains: str = "") -> dict:
    """Hide or show solids in the user's 3D viewer and model tree.
    action: "hide", "show", "isolate" (show only these, hide everything else) or "show_all".
    Choose solids by solid_ids, or by name_contains (case-insensitive match on the solid name or
    its parent assembly name, e.g. "rivet" or "CLIP-101"). show_all needs no selection."""
    action = action.lower().strip()
    if action not in ("hide", "show", "isolate", "show_all"):
        return {"error": "action must be hide, show, isolate or show_all"}
    if action == "show_all":
        return {"action": action, "solid_ids": [], "count": len(model.solids)}
    matched = _match(model.solids, solid_ids, name_contains)
    if not matched:
        return {"error": "No solids matched.", "hint": "Call list_part_names to see the names."}
    names = sorted({_base_name(s["name"]) for s in matched})
    return {"action": action, "solid_ids": [s["id"] for s in matched], "count": len(matched),
            "names": names[:20]}


# =========================================================================== generic primitives
#
# References (accepted by every primitive, returned by the selectors):
#   "solid:12"       a solid body          "face:340"   a face
#   "edge:55"        an edge               "feature:12.3"  3rd cylindrical feature of solid 12
#   [x, y, z]        a point (mm)          (a hole or boss; measured by its axis)
# Lists are accepted wherever one reference is, so one call can cover many items.

import ast
import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.BRepTools import BRepTools
from OCP.GProp import GProp_GProps
from OCP.gp import gp_Pnt

MAX_PAIRS = 5000


def _vertex(p):
    return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()


def _resolve(model, ref):
    """Reference -> dict(kind, ref, shape, face_ids, [point], [axis], [feature])."""
    if isinstance(ref, (list, tuple)) and len(ref) == 3:
        p = [float(x) for x in ref]
        return {"kind": "point", "ref": p, "shape": _vertex(p), "face_ids": [], "point": p}
    kind, _, rest = str(ref).strip().partition(":")
    kind = kind.lower()
    try:
        if kind == "solid":
            s = model.solid(int(rest))
            return {"kind": "solid", "ref": f"solid:{s['id']}", "shape": s["shape"], "face_ids": s["faceIds"]}
        if kind == "face":
            i = int(rest)
            if not 1 <= i <= len(model.faces):
                raise ValueError
            return {"kind": "face", "ref": f"face:{i}", "shape": model.faces[i - 1], "face_ids": [i]}
        if kind == "edge":
            i = int(rest)
            if not 1 <= i <= len(model.edges):
                raise ValueError
            return {"kind": "edge", "ref": f"edge:{i}", "shape": model.edges[i - 1], "face_ids": []}
        if kind == "feature":
            f = model.features[f"feature:{rest.strip()}"]
            c, d, half = np.array(f["center"]), np.array(f["axis"]), f["length"] / 2
            p0, p1 = c - d * half, c + d * half
            shape = (BRepBuilderAPI_MakeEdge(gp_Pnt(*p0), gp_Pnt(*p1)).Edge() if half > 1e-9
                     else _vertex(c))
            return {"kind": "feature", "ref": f["ref"], "shape": shape, "face_ids": f["face_ids"],
                    "point": f["center"], "axis": f["axis"], "feature": f}
    except (ValueError, KeyError):
        pass
    raise ValueError(f"Unknown reference {ref!r}. Use solid:N, face:N, edge:N, feature:S.N or [x,y,z].")


def _is_point(x):
    return (isinstance(x, (list, tuple)) and len(x) == 3
            and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in x))


def _flatten(refs):
    """Nested lists of refs (e.g. the members of several rows) become one flat list."""
    for r in refs:
        if isinstance(r, (list, tuple)) and not _is_point(r):
            yield from _flatten(r)
        else:
            yield r


def _refs(model, refs):
    if isinstance(refs, (str, dict)) or _is_point(refs):
        refs = [refs]
    return [_resolve(model, r) for r in _flatten(refs)]


def _props(shape, kind):
    p = GProp_GProps()
    {"solid": BRepGProp.VolumeProperties_s, "face": BRepGProp.SurfaceProperties_s,
     "edge": BRepGProp.LinearProperties_s}[kind](shape, p)
    return p


def _dist(a, b):
    ext = BRepExtrema_DistShapeShape(a["shape"], b["shape"])
    if not ext.IsDone() or ext.NbSolution() == 0:
        return None
    return {"a": a["ref"], "b": b["ref"], "distance": g._r(ext.Value()),
            "point_a": g._vec(ext.PointOnShape1(1)), "point_b": g._vec(ext.PointOnShape2(1))}


def _direction(model, r):
    if r["kind"] == "feature":
        return np.array(r["axis"])
    if r["kind"] == "face":
        info = g.face_info(0, r["shape"])
        if "normal" in info:
            return np.array(info["normal"])
        if "axis" in info:
            return np.array(info["axis"])
    if r["kind"] == "edge":
        c = BRepAdaptor_Curve(r["shape"])
        t = c.GetType()
        if (t.name if hasattr(t, "name") else str(t)).endswith("Line"):
            d = c.Line().Direction()
            return np.array([d.X(), d.Y(), d.Z()])
        if (t.name if hasattr(t, "name") else str(t)).endswith("Circle"):
            d = c.Circle().Axis().Direction()
            return np.array([d.X(), d.Y(), d.Z()])
    raise ValueError(f"{r['ref']} has no single direction (use a planar face, cylinder, straight "
                     f"edge, circle or feature).")


def _clean(x):
    """numpy -> plain JSON values, rounded."""
    if isinstance(x, np.ndarray):
        return [_clean(v) for v in x.tolist()]
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer, int)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return g._r(float(x), 4)
    return x


# --------------------------------------------------------------------------- select

@op
def get_faces(model, of: str = "model", surface_type: str = "", limit: int = 200) -> list:
    """Faces of a solid (of="solid:12") or of the whole model (of="model"), each with its ref,
    surface type, area (mm2), and the normal (planes) or diameter and axis (cylinders).
    Optionally filter by surface_type (plane, cylinder, cone, sphere, torus, bspline...)."""
    ids = range(1, len(model.faces) + 1) if of == "model" else _resolve(model, of)["face_ids"]
    out = []
    for i in ids:
        info = g.face_info(i, model.faces[i - 1])
        if surface_type and info["type"] != surface_type.lower():
            continue
        info["ref"] = f"face:{i}"
        del info["face_id"]
        out.append(info)
    return out[:limit]


@op
def get_edges(model, of: list, boundary: str = "all", limit: int = 500) -> list:
    """Edges of one or more faces or solids (their union, no duplicates), each with its ref,
    curve type (line, circle, bspline...), length (mm) and, for circles, diameter. For faces,
    boundary="outer" returns only their outlines, leaving out the edges of holes inside them
    (useful for edge-margin measurements)."""
    edge_id = None
    ids: list = []
    for r in _refs(model, of):
        if boundary == "outer":
            if r["kind"] != "face":
                return {"error": f'boundary="outer" needs face references, got {r["ref"]}.'}
            if edge_id is None:
                edge_id = {hash(e): i for i, e in enumerate(model.edges, start=1)}
            wire = BRepTools.OuterWire_s(r["shape"])
            new = [edge_id[hash(e)] for e in g._unique(wire, g.TopAbs_EDGE) if hash(e) in edge_id]
        elif r["kind"] == "face":
            new = model.face_edges[int(r["ref"].split(":")[1])]
        elif r["kind"] == "solid":
            new = model.solid(int(r["ref"].split(":")[1]))["edgeIds"]
        else:
            return {"error": f"get_edges needs face or solid references, got {r['ref']}."}
        ids.extend(i for i in new if i not in ids)
    out = []
    for i in ids[:limit]:
        info = g.edge_info(i, model.edges[i - 1])
        info["ref"] = f"edge:{i}"
        del info["edge_id"]
        out.append(info)
    return out


@op
def get_features(model, of: str, kind: str = "") -> list:
    """Cylindrical features of a solid (of="solid:12"): holes (concave, 360 deg), bosses or pins
    (convex, 360 deg), and partial arcs (concave_arc / convex_arc: fillets, bends, or holes
    breaking out through a wall). Each has a ref ("feature:12.3"), kind, diameter, length along
    its axis, center, axis, arc_degrees and face refs. Filter with kind="hole" etc.
    A feature passed to distance/nearest/center is measured by its axis."""
    r = _resolve(model, of)
    if r["kind"] != "solid":
        return {"error": "get_features needs a solid reference."}
    sid = int(r["ref"].split(":")[1])
    out = []
    for f in model.features.values():
        if f["solid_id"] == sid and (not kind or f["kind"] == kind):
            out.append({"ref": f["ref"], "kind": f["kind"], "diameter": f["diameter"],
                        "length": f["length"], "center": f["center"], "axis": f["axis"],
                        "arc_degrees": f["arc_degrees"],
                        "face_refs": [f"face:{i}" for i in f["face_ids"]]})
    return out


@op
def adjacent(model, ref: str, surface_type: str = "") -> list:
    """Faces that share an edge with a face or feature (for a feature: the faces around it,
    such as the plate faces a hole goes through, not a blind hole's own bottom). For an edge:
    the faces on either side.
    Optionally keep only one surface_type (e.g. "plane")."""
    r = _resolve(model, ref)
    if r["kind"] == "edge":
        ids = model.edge_faces.get(int(r["ref"].split(":")[1]), [])
    elif r["kind"] in ("face", "feature"):
        own = set(r["face_ids"])
        ids = sorted({f for fid in own for e in model.face_edges[fid]
                      for f in model.edge_faces.get(e, []) if f not in own})
        if r["kind"] == "feature":
            # A blind hole's flat bottom is bounded entirely by the hole: it is part of the
            # hole, not a face it goes through (measuring edge distance to it measured the hole
            # against itself).
            own_edges = {e for fid in own for e in model.face_edges[fid]}
            ids = [f for f in ids if not set(model.face_edges[f]) <= own_edges]
    else:
        return {"error": "adjacent needs a face, feature or edge reference."}
    rows = [{"ref": f"face:{i}", "type": g.surface_type(model.faces[i - 1])} for i in ids]
    return [x for x in rows if not surface_type or x["type"] == surface_type.lower()]


# --------------------------------------------------------------------------- measure

def _center_point(r):
    if r["kind"] in ("point", "feature"):
        return np.array(r["point"], dtype=float)
    c = _props(r["shape"], r["kind"]).CentreOfMass()
    return np.array([c.X(), c.Y(), c.Z()])


def _measure(a, b, mode):
    """One distance between two resolved items, in the given mode."""
    if mode == "center":
        pa, pb = _center_point(a), _center_point(b)
        return {"a": a["ref"], "b": b["ref"], "distance": g._r(float(np.linalg.norm(pa - pb))),
                "point_a": _clean(pa), "point_b": _clean(pb)}
    return _dist(a, b)


_MODE_DOC = """mode="gap" (default for distance): the shortest distance between the closest surfaces
    (clearance; 0 when touching). mode="center": centre to centre (centre of mass for solids,
    centroid for faces/edges, axis midpoint for features). Spacing or pitch between parts or
    holes means centre to centre; clearance means gap. Features are measured by their axis in
    gap mode, so for parallel holes both modes give the centre-to-centre spacing."""


@op
def center(model, refs: list) -> list:
    """Centre point of each item: centre of mass for a solid, area centroid for a face, length
    centroid for an edge, axis midpoint for a feature (with its axis direction). mm."""
    out = []
    for r in _refs(model, refs):
        row = {"ref": r["ref"], "center": _clean(_center_point(r))}
        if "axis" in r:
            row["axis"] = r["axis"]
        out.append(row)
    return out


@op
def distance(model, a: list, b: list, pairwise: bool = False, mode: str = "gap") -> dict:
    """Exact distance (mm) between items, with the points it was measured between. a and b are
    refs or lists of refs. pairwise=False measures every item of a against every item of b;
    pairwise=True measures a[i] against b[i].
    """
    if mode not in ("gap", "center"):
        return {"error": 'mode must be "gap" or "center"'}
    ra, rb = _refs(model, a), _refs(model, b)
    pairs = list(zip(ra, rb)) if pairwise else [(x, y) for x in ra for y in rb]
    if len(pairs) > MAX_PAIRS:
        return {"error": f"{len(pairs)} pairs is too many (max {MAX_PAIRS}); use nearest instead."}
    rows = [d for d in (_measure(x, y, mode) for x, y in pairs) if d]
    vals = [d["distance"] for d in rows]
    return {"mode": mode, "pairs": rows, "min": min(vals) if vals else None,
            "max": max(vals) if vals else None}


@op
def nearest(model, refs: list, among: list, mode: str = "center") -> list:
    """For each item in refs, the nearest other item in `among` and the distance (mm) to it.
    Items present in both lists are never paired with themselves. Typical use: spacing from
    each hole or part to its nearest neighbour (refs = among). Defaults to centre-to-centre.
    For holes and bosses (feature refs) each row also has `diameter` and `nearest_diameter`,
    so a spacing rule like "distance >= 4 x the larger diameter" needs no further lookups.
    """
    if mode not in ("gap", "center"):
        return {"error": 'mode must be "gap" or "center"'}
    ra, rb = _refs(model, refs), _refs(model, among)
    out = []
    for x in ra:
        best = None
        for y in rb:
            if y["ref"] == x["ref"]:
                continue
            d = _measure(x, y, mode)
            if d and (best is None or d["distance"] < best["distance"]):
                best = d
        row = {"ref": x["ref"], "nearest": best["b"] if best else None,
               "distance": best["distance"] if best else None, "mode": mode}
        if "feature" in x:
            row["diameter"] = x["feature"].get("diameter")
            partner = next((y for y in rb if best and y["ref"] == best["b"]), None)
            row["nearest_diameter"] = partner["feature"].get("diameter") if partner and "feature" in partner else None
        out.append(row)
    return out


distance.__doc__ += "    " + _MODE_DOC
nearest.__doc__ += "    " + _MODE_DOC


@op
def size(model, refs: list) -> list:
    """The measurements that apply to each item (mm, mm2, mm3): a solid's volume, surface area,
    bounding box (world axes) and its sorted dimensions; a face's type and area (+ diameter
    for cylinders); an edge's type and length (+ diameter for circles); a feature's kind,
    diameter and length."""
    out = []
    for r in _refs(model, refs):
        k = r["kind"]
        if k == "solid":
            bb = g.bounding_box(r["shape"])
            dims = [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]
            row = {"volume": g._r(_props(r["shape"], "solid").Mass()), "area": g._r(g.area(r["shape"])),
                   "size_xyz": dims, "dims_sorted": sorted(dims, reverse=True)}
        elif k == "face":
            info = g.face_info(0, r["shape"])
            row = {key: info[key] for key in ("type", "area", "diameter") if key in info}
        elif k == "edge":
            info = g.edge_info(0, r["shape"])
            row = {key: info[key] for key in ("type", "length", "diameter") if key in info}
        elif k == "feature":
            f = r["feature"]
            row = {"kind": f["kind"], "diameter": f["diameter"], "length": f["length"]}
        else:
            row = {}
        out.append({"ref": r["ref"], **row})
    return out


@op
def angle(model, a: str, b: str) -> dict:
    """Angle in degrees between two directions: a planar face (its normal), a cylindrical face
    or feature (its axis), a straight edge (its direction) or a circular edge (its axis).
    Returns the angle (0-180) and the acute angle between the lines (0-90)."""
    da, db = _direction(model, _resolve(model, a)), _direction(model, _resolve(model, b))
    cos = float(np.clip(np.dot(da, db) / (np.linalg.norm(da) * np.linalg.norm(db)), -1, 1))
    deg = math.degrees(math.acos(cos))
    return {"a": a, "b": b, "angle": g._r(deg, 2), "acute": g._r(min(deg, 180 - deg), 2)}


def _axis_vector(model, direction):
    """A unit direction from "x"/"y"/"z", a 3-vector, or a ref with a direction."""
    if direction is None or direction == "":
        return None
    if isinstance(direction, str) and direction.lower() in ("x", "y", "z"):
        v = np.zeros(3)
        v["xyz".index(direction.lower())] = 1.0
        return v
    if _is_point(direction):
        v = np.asarray(direction, dtype=float)
    else:
        v = _direction(model, _resolve(model, direction))
    return v / np.linalg.norm(v)


def _principal(points):
    """Unit direction of best fit through points (first principal axis)."""
    c = points - points.mean(axis=0)
    _, _, vt = np.linalg.svd(c, full_matrices=False)
    return vt[0]


@op
def group_by_line(model, refs: list, tolerance: float = 1.0, direction: str | list | None = None,
                  min_count: int = 2) -> dict:
    """Group items (usually holes, by their centres) into straight rows, in any orientation.
    Longest rows are found first, so on a grid the full rows win over columns and diagonals;
    pass direction ("x", "y", "z", a vector, or a straight edge / face / feature ref) to only
    accept rows parallel to it (e.g. along a plate's long edge). tolerance: how far (mm) a
    centre may sit off the row's line. Each row lists its members ordered along it, its
    direction and length; items in no row of at least min_count go to "unassigned"."""
    items = _refs(model, refs)
    pts = np.array([_center_point(r) for r in items]) if items else np.zeros((0, 3))
    want = _axis_vector(model, direction)
    cos_ok = math.cos(math.radians(5))
    remaining = list(range(len(items)))
    rows = []
    while len(remaining) >= max(min_count, 2):
        P = pts[remaining]
        best = None                                          # (count, -residual, i, j)
        for a in range(len(P)):
            D = P - P[a]
            n = np.linalg.norm(D, axis=1)
            valid = n > 1e-9
            dirs = np.zeros_like(D)
            dirs[valid] = D[valid] / n[valid, None]
            if want is not None:
                valid &= np.abs(dirs @ want) >= cos_ok
            if not valid.any():
                continue
            # distance of every remaining point from the line through P[a] along each dirs[b]
            perp = np.linalg.norm(np.cross(D[None, :, :], dirs[:, None, :]), axis=2)
            inl = perp <= tolerance
            counts = np.where(valid, inl.sum(axis=1), 0)
            b = int(np.argmax(counts))
            cand = (int(counts[b]), -float(np.where(inl[b], perp[b], 0).sum()), a, b)
            if best is None or cand[:2] > best[:2]:
                best = cand
        if best is None or best[0] < min_count:
            break
        _, _, a, b = best
        D = P - P[a]
        d = D[b] / np.linalg.norm(D[b])
        members = [remaining[k] for k in np.where(np.linalg.norm(np.cross(D, d), axis=1) <= tolerance)[0]]
        mp = pts[members]
        d = _principal(mp) if len(members) > 2 else d
        if want is not None and np.dot(d, want) < 0:
            d = -d
        elif want is None and d[np.argmax(np.abs(d))] < 0:     # consistent sign: largest comp +
            d = -d
        order = sorted(members, key=lambda k: float(np.dot(pts[k], d)))
        proj = [float(np.dot(pts[k], d)) for k in order]
        rows.append({"row": len(rows) + 1, "count": len(order), "direction": _clean(d),
                     "members": [items[k]["ref"] for k in order],
                     "length": g._r(proj[-1] - proj[0]),
                     "center": _clean(pts[order].mean(axis=0))})
        remaining = [k for k in remaining if k not in set(members)]
    sizes = sorted({r["count"] for r in rows}, reverse=True)
    return {"rows": rows, "count": len(rows), "unassigned": [items[k]["ref"] for k in remaining],
            "notes": [f"{len(rows)} rows ({', '.join(str(x) for x in sizes)} items), "
                      f"{len(remaining)} unassigned"]}


@op
def gaps(model, refs: list) -> dict:
    """Spacing between neighbours along a row: orders the items along their best-fit line and
    returns the true centre-to-centre distance of each neighbouring pair (with both diameters
    for holes, so "distance / max(diameter_a, diameter_b)" gives pitch in D), plus min, max
    and mean. Typical use: pitch of each row from group_by_line (refs = a row's members)."""
    items = _refs(model, refs)
    if len(items) < 2:
        return {"count": len(items), "pairs": [], "min": None, "max": None, "mean": None,
                "notes": ["fewer than 2 items: no gaps"]}
    pts = np.array([_center_point(r) for r in items])
    d = _principal(pts)
    order = sorted(range(len(items)), key=lambda k: float(np.dot(pts[k], d)))
    pairs = []
    for k1, k2 in zip(order, order[1:]):
        row = {"a": items[k1]["ref"], "b": items[k2]["ref"],
               "distance": g._r(float(np.linalg.norm(pts[k2] - pts[k1])))}
        for key, k in (("diameter_a", k1), ("diameter_b", k2)):
            if "feature" in items[k]:
                row[key] = items[k]["feature"]["diameter"]
        pairs.append(row)
    vals = [p["distance"] for p in pairs]
    return {"count": len(items), "pairs": pairs, "min": min(vals), "max": max(vals),
            "mean": g._r(sum(vals) / len(vals)), "direction": _clean(d)}


# --------------------------------------------------------------------------- relate

@op
def touching(model, ref: str, tolerance: float = 0.05) -> list:
    """Solids that touch or pass through the given solid (closest gap <= tolerance mm), with
    the gap. Typical use: which parts a fastener goes through, or what a bracket attaches to."""
    r = _resolve(model, ref)
    if r["kind"] != "solid":
        return {"error": "touching needs a solid reference."}
    bb = g.bounding_box(r["shape"])
    lo, hi = np.array(bb["min"]) - tolerance, np.array(bb["max"]) + tolerance
    out = []
    for s in model.solids:
        if f"solid:{s['id']}" == r["ref"]:
            continue
        sb = g.bounding_box(s["shape"])
        if np.any(np.array(sb["min"]) > hi) or np.any(np.array(sb["max"]) < lo):
            continue
        d = _dist(r, {"ref": f"solid:{s['id']}", "shape": s["shape"]})
        if d and d["distance"] <= tolerance:
            out.append({"ref": f"solid:{s['id']}", "name": s["name"], "gap": d["distance"]})
    return out


# --------------------------------------------------------------------------- aggregate

@op
def group_values(model, values: list[float], tolerance: float = 0.01) -> list:
    """Cluster numbers into distinct values: sorted values closer than `tolerance` to their
    neighbour join one group. Returns each group's mean, min, max, count and the indices of its
    members in the input list. Typical use: how many unique lengths or diameters a set has."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups, cur = [], []
    for i in order:
        if cur and values[i] - values[cur[-1]] > tolerance:
            groups.append(cur)
            cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    return [{"value": g._r(sum(values[i] for i in grp) / len(grp), 4),
             "min": values[grp[0]], "max": values[grp[-1]], "count": len(grp), "indices": grp}
            for grp in groups]


_FUNCS = {
    "abs": np.abs, "sqrt": np.sqrt, "round": np.round, "sum": np.sum, "mean": np.mean,
    "len": len, "count": len,
    "min": lambda *x: np.min(x[0]) if len(x) == 1 else np.minimum(*x),
    "max": lambda *x: np.max(x[0]) if len(x) == 1 else np.maximum(*x),
}
_BIN = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide,
        ast.Pow: np.power, ast.Mod: np.mod}
_CMP = {ast.Lt: np.less, ast.LtE: np.less_equal, ast.Gt: np.greater, ast.GtE: np.greater_equal,
        ast.Eq: np.equal, ast.NotEq: np.not_equal}


def _safe_eval(expr: str, names: dict):
    """Arithmetic, comparisons, and/or/not and a few functions; lists act element-wise.
    No attribute access, indexing or arbitrary calls."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, bool)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in names:
                raise ValueError(f"Unknown name {n.id!r}; available: {sorted(names)}")
            v = names[n.id]
            return np.asarray(v, dtype=float) if isinstance(v, list) else v
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return np.negative(ev(n.operand))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return np.logical_not(ev(n.operand))
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            fn = np.logical_and if isinstance(n.op, ast.And) else np.logical_or
            out = vals[0]
            for v in vals[1:]:
                out = fn(out, v)
            return out
        if isinstance(n, ast.Compare):
            left, out = ev(n.left), True
            for op_, right in zip(n.ops, n.comparators):
                r = ev(right)
                out = np.logical_and(out, _CMP[type(op_)](left, r))
                left = r
            return out
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(f"Not allowed in an expression: {ast.dump(n)[:60]}")
    return ev(ast.parse(expr, mode="eval"))


@op
def compute(model, expression: str, variables: dict) -> dict:
    """Evaluate an arithmetic expression over named values, deterministically. Values may be
    numbers or lists (lists combine element-wise), e.g. expression="spacing / diameter" with
    variables={"spacing": [20.1, 18.0], "diameter": [5, 5]}. Supports + - * / ** %, comparisons,
    and/or/not, and abs sqrt round min max sum mean len."""
    try:
        return {"expression": expression, "result": _clean(_safe_eval(expression, variables))}
    except (ValueError, SyntaxError, TypeError) as e:
        return {"error": str(e)}


def _item_names(it: dict) -> dict:
    """Names an expression can use for one item: numeric fields, plus 3-vectors as _x/_y/_z."""
    names = {k: v for k, v in it.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    for k, v in it.items():
        if isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(c, (int, float)) for c in v):
            names.update({f"{k}_x": v[0], f"{k}_y": v[1], f"{k}_z": v[2]})
    return names


@op
def filter_items(model, items: list, condition: str) -> dict:
    """Keep the items (objects with named numeric fields) for which `condition` is true, e.g.
    items=[{"ref": "feature:3.1", "diameter": 5, "edge": 6}], condition="edge / diameter < 2".
    Numeric fields can be used in the condition; 3-vectors such as axis or center are also
    available per component as axis_x, axis_y, axis_z (e.g. "abs(axis_z) > 0.99" keeps
    vertical holes). Other fields are carried along unchanged."""
    kept = []
    for it in items:
        names = _item_names(it)
        try:
            if bool(_safe_eval(condition, names)):
                kept.append(it)
        except (ValueError, SyntaxError, TypeError) as e:
            return {"error": f"{e} (item {it})"}
    return {"condition": condition, "kept": kept, "count": len(kept), "of": len(items),
            "notes": [f"{len(kept)} of {len(items)} items meet {condition}"]}


@op
def rank(model, items: list, by: str, order: str = "asc", top: int = 0) -> dict:
    """Sort items (objects with named numeric fields) by a field or expression, e.g.
    by="volume_mm3" or by="margin / diameter", order="asc" (smallest first) or "desc". Use it
    for any "smallest / largest / closest / worst" question instead of comparing numbers
    yourself. Items with equal values share a rank, and ties_at_top says how many share first
    place (so "which is the smallest bolt" can honestly answer "20 are tied"). top=N keeps the
    first N; 0 keeps all. 3-vectors are available as name_x/_y/_z."""
    if order not in ("asc", "desc"):
        return {"error": 'order must be "asc" or "desc"'}
    scored = []
    for it in items:
        try:
            value = float(_safe_eval(by, _item_names(it)))
        except (ValueError, SyntaxError, TypeError) as e:
            return {"error": f"{e} (item {it})"}
        scored.append((value, it))
    scored.sort(key=lambda x: x[0], reverse=(order == "desc"))
    ranked, prev, r = [], None, 0
    for i, (value, it) in enumerate(scored, start=1):
        if prev is None or abs(value - prev) > 1e-9 * max(1.0, abs(value)):
            r = i                                      # standard competition ranking: 1, 1, 3
        prev = value
        ranked.append({"rank": r, "value": g._r(value, 4), **it})
    ties = sum(1 for x in ranked if x["rank"] == 1)
    if top:
        ranked = ranked[:top]
    note = f"{ties} items tied for first by {by}" if ties > 1 else f"first by {by}: {ranked[0]['value'] if ranked else None}"
    return {"by": by, "order": order, "count": len(scored), "ties_at_top": ties, "ranked": ranked,
            "notes": [note]}


# --------------------------------------------------------------------------- show

@op
def highlight(model, refs: list, label: str) -> dict:
    """Highlight items in the user's 3D viewer with a short legend label (e.g. "Ø5 holes under
    2D edge margin"). Accepts any refs: solids, faces and features light up their faces. Call
    once per group; each call gets its own color. Use it whenever your answer points at specific
    geometry. Highlights stay until the first highlight of a later answer replaces them."""
    face_ids = []
    for r in _refs(model, refs):
        face_ids.extend(r["face_ids"])
    return {"label": label, "face_ids": sorted(set(face_ids)), "count": len(_refs(model, refs))}


@op
def focus(model, refs: list | str = "model", padding: float = 1.5) -> dict:
    """Zoom the user's 3D viewer onto items: frames their combined bounding box, keeping the
    current viewing angle. refs can be any refs (solid, face, edge, feature, point) or "model"
    to show everything again. padding > 1 leaves room around them (1.5 default; larger shows
    more surroundings). Holes and bosses are viewed along their axis; for anything else the
    viewer keeps the current angle unless other parts block the view. Use it after
    highlighting something small so the user can see it, or when the user asks to zoom to /
    show / go to something."""
    if refs == "model" or refs == ["model"]:
        bb = model.bbox
        count = len(model.solids)
    else:
        lo = np.full(3, np.inf)
        hi = np.full(3, -np.inf)
        resolved = _refs(model, refs)
        if not resolved:
            # Nothing to show (e.g. a check that found no problems): leave the view as it is,
            # so a saved workflow still runs on a part that passes.
            return {"count": 0, "skipped": True, "notes": ["nothing to focus on; view unchanged"]}
        for r in resolved:
            shapes = ([model.faces[i - 1] for i in r["face_ids"]] if r["kind"] == "feature"
                      else [r["shape"]])
            for sh in shapes:
                b = g.bounding_box(sh)
                lo, hi = np.minimum(lo, b["min"]), np.maximum(hi, b["max"])
        bb = {"min": lo.tolist(), "max": hi.tolist()}
        count = len(resolved)
        face_ids = sorted({i for r in resolved for i in r["face_ids"]})
        axes = [r["axis"] for r in resolved if "axis" in r]
    lo, hi = np.array(bb["min"]), np.array(bb["max"])
    # Never zoom in so far that the surroundings vanish (a single hole would fill the screen):
    # frame at least 8% of the whole model's size.
    mlo, mhi = np.array(model.bbox["min"]), np.array(model.bbox["max"])
    radius = max(np.linalg.norm(hi - lo) / 2, 0.08 * np.linalg.norm(mhi - mlo) / 2)
    out = {"center": _clean((lo + hi) / 2), "radius": _clean(radius),
           "padding": padding, "count": count}
    if refs != "model" and refs != ["model"]:
        # The viewer uses these to pick an unobstructed angle: look along a hole's axis, and
        # check the line of sight to the target faces.
        out["face_ids"] = face_ids
        if axes and len(axes) == count and all(abs(np.dot(axes[0], a)) > 0.99 for a in axes):
            out["axis"] = axes[0]
    return out


@op
def wall_thickness(model, of: str, highlight_min: float | None = None,
                   highlight_max: float | None = None, bands: int = 8) -> dict:
    """Wall thickness of one solid: measures it all over the surface (a ray straight in from
    each point to the far side) and shows a heat map in the viewer. Returns stats only:
    min/max/typical, the share of surface area in each band and the thinnest faces.
    Highlight a thickness range with highlight_min and/or highlight_max (mm; the lower bound
    included, the upper excluded, either may be left open): thin walls under 1.0 mm is
    highlight_max=1.0, a 2-3 mm band is both, too thick over 10 mm is highlight_min=10. The
    viewer then shows that range in red and the rest grey (thickness still on hover), and the
    result gains `highlighted`: the range, its area and share of the surface, the faces it
    touches, and its regions (located patches with centre, size, box and min/mean, largest
    first). With no range the viewer shows thickness bands, and the result has thin_regions:
    patches below 95% of the typical wall. To show a region, focus on its box corners; don't
    highlight whole faces (the heat map already shows where).
    Side faces and hole walls take the thickness of the wall they belong to. On sloped faces
    the value is along the face normal (a ramp at 11 deg reads ~2% high)."""
    import time as _time
    from pathlib import Path
    import thickness as th
    r = _resolve(model, of)
    if r["kind"] != "solid":
        return {"error": "wall_thickness works on one solid: pass solid:N"}
    lo_r = None if highlight_min is None else float(highlight_min)
    hi_r = None if highlight_max is None else float(highlight_max)
    if lo_r is not None and hi_r is not None and lo_r >= hi_r:
        return {"error": f"highlight_min ({lo_r}) must be below highlight_max ({hi_r})"}
    ranged = lo_r is not None or hi_r is not None
    sid = int(r["ref"].split(":")[1])
    t = th.compute(model, model.solid(sid))
    v, a = t["values"], t["areas"]
    total = float(a.sum())
    lo, hi = float(v.min()), float(v.max())
    n = max(1, min(int(bands), 12))
    edges = np.linspace(lo, hi, n + 1) if hi - lo > 1e-6 else np.array([lo, lo + 1e-6])
    idx = np.clip(np.searchsorted(edges, v, side="right") - 1, 0, len(edges) - 2)
    band_rows = [{"from": round(float(edges[i]), 3), "to": round(float(edges[i + 1]), 3),
                  "area_pct": round(float(a[idx == i].sum()) / total * 100, 2)}
                 for i in range(len(edges) - 1)]
    faces = sorted(t["faces"], key=lambda f: f["min"])
    thinnest = [{"ref": f"face:{f['face_id']}", "min": round(f["min"], 3), "mean": round(f["mean"], 3)}
                for f in faces[:5]]
    mask = th.in_range(v, lo_r, hi_r) if ranged else None
    pct = round(float(a[mask].sum()) / total * 100, 2) if ranged else None
    name = f"thickness-solid{sid}-{_time.strftime('%Y%m%d-%H%M%S')}.json"
    out_dir = Path(__file__).resolve().parent / ".work" / "thickness"
    out_dir.mkdir(parents=True, exist_ok=True)
    # With a range the viewer highlights it in red and draws the rest grey.
    (out_dir / name).write_text(json.dumps({"solid_id": sid, "min": lo, "max": hi, "edges": edges.tolist(),
                                            "range": [lo_r, hi_r] if ranged else None, "pct": pct,
                                            "faces": t["faces"]}))
    for old in sorted(out_dir.glob(f"thickness-solid{sid}-*.json"))[:-3]:
        old.unlink()
    area_avg = float(np.average(v, weights=a))
    out = {"solid": r["ref"], "url": f"/api/thickness/{name}", "min": round(lo, 3),
           "max": round(hi, 3), "typical": round(t["typical"], 3), "mean": round(area_avg, 3),
           "min_at": t["min_at"], "min_face": f"face:{t['min_face']}", "bands": band_rows,
           "thinnest_faces": thinnest, "samples": t["samples"], "spacing_mm": round(t["spacing"], 2),
           "notes": [f"thickness {lo:.2f}-{hi:.2f} mm over {t['samples']} samples"]}
    if ranged:
        out["highlighted"] = {
            "range": [lo_r, hi_r], "area_mm2": round(float(a[mask].sum()), 1), "area_pct": pct,
            "faces": [f"face:{int(f)}" for f in np.unique(t["face_of"][mask])][:50],
            "regions": th.regions(t, lo_r, hi_r)}
        out["notes"].append(f"{pct}% of the surface is in the highlighted range")
    else:
        # Where the thin spots are: patches below 95% of the typical wall.
        limit = 0.95 * t["typical"]
        out["thin_regions"] = {"below": round(limit, 3), "regions": th.regions(t, None, limit)}
    return out


@op
def export(model, items: list, format: str = "csv", filename: str = "results") -> dict:
    """Export a table (a list of records, e.g. holes with positions and diameters) to a CSV or
    JSON file the user can download from the chat. Use it when the user wants data out of the
    app, and as the last step of extraction workflows. List fields (e.g. center) are written as
    their JSON text. Returns the file name, row count and columns, not the contents."""
    import csv
    import io
    import re as _re
    import time as _time
    from pathlib import Path
    fmt = format.lower()
    if fmt not in ("csv", "json"):
        return {"error": 'format must be "csv" or "json"'}
    rows = [r if isinstance(r, dict) else {"value": r} for r in items]
    cols = list(dict.fromkeys(k for r in rows for k in r))
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in r.items()})
        text = buf.getvalue()
    else:
        text = json.dumps(rows, indent=2)
    stem = _re.sub(r"[^A-Za-z0-9_-]+", "-", filename).strip("-") or "results"
    name = f"{stem}-{_time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
    out_dir = Path(__file__).resolve().parent / ".work" / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / name).write_text(text)
    return {"filename": name, "url": f"/api/exports/{name}", "format": fmt, "rows": len(rows),
            "columns": cols, "notes": [f"exported {len(rows)} rows to {name}"]}


# --------------------------------------------------------------------------- pipelines

@op
def run_pipeline(model, steps: list, outputs: list[str] | None = None, version: int = 1) -> dict:
    """Run a series of the other tools in ONE call, feeding each step's output into later
    steps. Use it once you know the steps (a measurement or check you can plan ahead); use the
    single tools while still exploring. Saves round trips, and the same format is what gets
    saved as a reusable check.

    Each step: {"id": "holes", "op": "get_features", "args": {"of": "solid:12", "kind": "hole"}}.
    In args, "$holes" is that step's output, "$holes.ref" maps a field over a list, and a
    number indexes ("$sz.dims_sorted.0" = each solid's longest dimension).
    Loop: {"id": "rows", "for_each": "$holes", "steps": [inner steps using "$item"],
           "collect": {"ref": "$item.ref", "diameter": "$item.diameter", "margin": "$d.min"}}
    gives one record per item (without collect: the item plus each inner step's output).
    Strings can embed values: "label": "${n.count} holes under 2D".
    No if/else: when a decision depends on intermediate results, run up to there, look, then
    continue with another call.

    Example (edge margin of every hole in solid 12, flag < 2D):
      [{"id": "holes", "op": "get_features", "args": {"of": "solid:12", "kind": "hole"}},
       {"id": "rows", "for_each": "$holes", "steps": [
          {"id": "planes", "op": "adjacent", "args": {"ref": "$item.ref", "surface_type": "plane"}},
          {"id": "outline", "op": "get_edges", "args": {"of": "$planes.ref", "boundary": "outer"}},
          {"id": "d", "op": "distance", "args": {"a": "$item.ref", "b": "$outline.ref"}}],
        "collect": {"ref": "$item.ref", "diameter": "$item.diameter", "margin": "$d.min"}},
       {"id": "low", "op": "filter_items", "args": {"items": "$rows", "condition": "margin / diameter < 2"}},
       {"id": "show", "op": "highlight", "args": {"refs": "$low.kept.ref", "label": "${low.count} holes under 2D"}}]

    Returns a compact "log" (one line per step: count, samples, min/max of numeric fields) and
    the full output of the LAST top-level step only, under "result". To see other steps in full,
    name them in outputs=["rows", "low"]; avoid asking for big intermediate lists you do not
    need: every byte returned is re-read on each later call. On failure: the error, the failed
    step id and the log so far. Highlight / visibility / similarity / focus steps update the
    viewer just as when called on their own."""
    import pipeline
    if version != pipeline.VERSION:
        return {"error": f"Unsupported pipeline version {version}; this runner speaks {pipeline.VERSION}."}
    run = pipeline.run(model, steps, OPS)
    top_ids = [s.get("id") for s in steps if s.get("id")]
    out = {"log": run["log"], "viewer": run["viewer"]}
    if "error" in run:
        out.update(error=run["error"], failed_step=run["failed_step"])
    elif top_ids:
        out["result"] = {"step": top_ids[-1], "output": run["results"].get(top_ids[-1])}
    wanted = [o for o in (outputs or []) if o in run["results"]]
    if wanted:
        out["outputs"] = {o: run["results"][o] for o in wanted}
    out["calls"] = run.get("calls")
    return out


# --------------------------------------------------------------------------- saved workflows

@op
def save_workflow(model, name: str, title: str, description: str, inputs: list, steps: list,
                  test_inputs: dict, table: str = "") -> dict:
    """Save a reusable workflow (a macro: a check, an extraction, a report, a view setup...),
    ONLY after the user explicitly said yes to saving it and has answered, for every number,
    whether to keep it as a default or make it required.

    name: lowercase-with-dashes (it becomes the /command). description: one plain sentence.
    inputs: [{"name", "kind": "solid" | "solids" | "number" | "text", "description",
              "default": value  <- include ONLY if the user chose to keep this value as default}].
    Selections (solid/solids) never get defaults. Anything the user did not answer is required.
    steps: a run_pipeline step list that uses "$inputs.<name>" wherever a value comes from the
    user: never fixed refs like solid:309 (numbering changes between files), never numbers the
    user did not agree to keep. table (optional): what to show as the results table, e.g.
    "$low.kept"; default is the last list of records.
    test_inputs: values for every input from the run the user approved (solid refs included);
    the workflow is replayed with them and only saved if it runs cleanly. Show the user the
    replay result and confirm it matches what they approved."""
    import pipeline
    import workflows
    wf = {"name": name, "title": title, "description": description, "inputs": inputs,
          "steps": steps}
    if table:
        wf["table"] = table
    problems = workflows.validate(wf)
    if problems:
        return {"error": "Workflow not saved: " + "; ".join(problems)}
    missing = [i["name"] for i in inputs if i["name"] not in test_inputs]
    if missing:
        return {"error": f"Workflow not saved: test_inputs is missing {missing}."}
    replay = pipeline.run(model, steps, OPS, inputs=test_inputs)
    if "error" in replay:
        return {"error": f"Workflow not saved: replay failed at step {replay['failed_step']!r}: "
                         f"{replay['error']}", "log": replay["log"]}
    workflows.save(wf)
    return {"saved": name, "command": f"/{name}",
            "inputs": [{"name": i["name"], "required": "default" not in i,
                        **({"default": i["default"]} if "default" in i else {})} for i in inputs],
            "replay_log": replay["log"]}


@op
def list_workflows(model) -> list:
    """Saved workflows the user can run with /name: name, title, description and inputs (with
    defaults where the user chose to keep them)."""
    import workflows
    return workflows.list_all()


