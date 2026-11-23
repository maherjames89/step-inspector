"""Operations on a loaded model: the single implementation behind every caller.

Each operation is a plain function `op(model, **params) -> JSON-serializable`, registered in
OPS by name. Callers:
  - mcp_server.py exposes each one to Claude as a tool (the model argument is filled in),
  - the workflow runner (saved checks) calls them directly, with no model in the loop.
Docstrings are written for Claude: they become the tool descriptions.
Keep operations generic (select, measure, relate, aggregate, show); domain workflows such as
"fastener pitch" are compositions of them, not operations of their own.
"""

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
    dimensions, total volume and surface area, and how many faces of each surface type.
    All lengths are in millimetres. Call this first."""
    bb = model.bbox
    vol, com = g.volume_props(model.shape)
    types: dict = {}
    for f in model.faces:
        t = g.surface_type(f)
        types[t] = types.get(t, 0) + 1
    return {
        "file": model.name,
        "units": "mm",
        "solids": len(model.solids),
        "faces": len(model.faces),
        "bounding_box": {"min": [g._r(x) for x in bb["min"]], "max": [g._r(x) for x in bb["max"]],
                         "size_xyz": [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]},
        "volume_mm3": g._r(vol),
        "surface_area_mm2": g._r(g.area(model.shape)),
        "center_of_mass": g._vec(com),
        "face_types": types,
    }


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


def _refs(model, refs):
    if isinstance(refs, (str, dict)) or (isinstance(refs, (list, tuple)) and len(refs) == 3
                                          and all(isinstance(x, (int, float)) for x in refs)):
        refs = [refs]
    return [_resolve(model, r) for r in refs]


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
    such as the plate faces a hole goes through). For an edge: the faces on either side.
    Optionally keep only one surface_type (e.g. "plane")."""
    r = _resolve(model, ref)
    if r["kind"] == "edge":
        ids = model.edge_faces.get(int(r["ref"].split(":")[1]), [])
    elif r["kind"] in ("face", "feature"):
        own = set(r["face_ids"])
        ids = sorted({f for fid in own for e in model.face_edges[fid]
                      for f in model.edge_faces.get(e, []) if f not in own})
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
        out.append({"ref": x["ref"], "nearest": best["b"] if best else None,
                    "distance": best["distance"] if best else None, "mode": mode})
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
    return {"condition": condition, "kept": kept, "count": len(kept), "of": len(items)}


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
    return {"by": by, "order": order, "count": len(scored), "ties_at_top": ties, "ranked": ranked}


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
    out = {"center": _clean((lo + hi) / 2), "radius": _clean(np.linalg.norm(hi - lo) / 2),
           "padding": padding, "count": count}
    if refs != "model" and refs != ["model"]:
        # The viewer uses these to pick an unobstructed angle: look along a hole's axis, and
        # check the line of sight to the target faces.
        out["face_ids"] = face_ids
        if axes and len(axes) == count and all(abs(np.dot(axes[0], a)) > 0.99 for a in axes):
            out["axis"] = axes[0]
    return out


# --------------------------------------------------------------------------- pipelines

@op
def run_pipeline(model, steps: list, version: int = 1) -> dict:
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

    Returns every step's output under "results" (on failure: the outputs so far, the error and
    the failed step id, so you can fix and resend). Highlight / visibility / similarity steps
    update the viewer just as when called on their own."""
    import pipeline
    if version != pipeline.VERSION:
        return {"error": f"Unsupported pipeline version {version}; this runner speaks {pipeline.VERSION}."}
    return pipeline.run(model, steps, OPS)
