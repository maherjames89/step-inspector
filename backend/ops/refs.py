"""References: turning "solid:N", "face:N", "edge:N", "feature:S.N" or [x,y,z] into shapes,
plus the shared measuring helpers built on them.
"""

import re

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.gp import gp_Pnt
from OCP.GProp import GProp_GProps

import geometry as g

from .registry import ToolError


def base_name(name: str) -> str:
    """'RIVET-4-3.2_017' -> 'RIVET-4-3.2', 'BRACKET #2' -> 'BRACKET' (instance suffixes)."""
    return re.sub(r"(\s*#\d+|_\d+)$", "", name)


def match_solids(solids, solid_ids, name_contains):
    if solid_ids:
        wanted = set(solid_ids)
        return [s for s in solids if s["id"] in wanted]
    if name_contains:
        needle = name_contains.lower()
        return [s for s in solids if needle in s["name"].lower()
                or any(needle in p.lower() for p in s["path"])]
    return []


# =========================================================================== generic primitives
#
# References (accepted by every primitive, returned by the selectors):
#   "solid:12"       a solid body          "face:340"   a face
#   "edge:55"        an edge               "feature:12.3"  3rd cylindrical feature of solid 12
#   [x, y, z]        a point (mm)          (a hole or boss; measured by its axis)
# Lists are accepted wherever one reference is, so one call can cover many items.

def make_vertex(p):
    return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()


def resolve(model, ref):
    """Reference -> dict(kind, ref, shape, face_ids, [point], [axis], [feature])."""
    if isinstance(ref, (list, tuple)) and len(ref) == 3:
        p = [float(x) for x in ref]
        return {"kind": "point", "ref": p, "shape": make_vertex(p), "face_ids": [], "point": p}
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
                     else make_vertex(c))
            return {"kind": "feature", "ref": f["ref"], "shape": shape, "face_ids": f["face_ids"],
                    "point": f["center"], "axis": f["axis"], "feature": f}
    except (ValueError, KeyError):
        pass
    raise ToolError(f"Unknown reference {ref!r}. Use solid:N, face:N, edge:N, feature:S.N or [x,y,z].")


def is_point(x):
    return (isinstance(x, (list, tuple)) and len(x) == 3
            and all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in x))


def flatten_refs(refs):
    """Nested lists of refs (e.g. the members of several rows) become one flat list."""
    for r in refs:
        if isinstance(r, (list, tuple)) and not is_point(r):
            yield from flatten_refs(r)
        else:
            yield r


def resolve_many(model, refs):
    if isinstance(refs, (str, dict)) or is_point(refs):
        refs = [refs]
    return [resolve(model, r) for r in flatten_refs(refs)]


def mass_props(shape, kind):
    p = GProp_GProps()
    {"solid": BRepGProp.VolumeProperties_s, "face": BRepGProp.SurfaceProperties_s,
     "edge": BRepGProp.LinearProperties_s}[kind](shape, p)
    return p


def distance_between(a, b):
    ext = BRepExtrema_DistShapeShape(a["shape"], b["shape"])
    if not ext.IsDone() or ext.NbSolution() == 0:
        return None
    return {"a": a["ref"], "b": b["ref"], "distance": g._r(ext.Value()),
            "point_a": g._vec(ext.PointOnShape1(1)), "point_b": g._vec(ext.PointOnShape2(1))}


def direction_of(model, r):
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
    raise ToolError(f"{r['ref']} has no single direction (use a planar face, cylinder, straight "
                     f"edge, circle or feature).")


def plain(x):
    """numpy -> plain JSON values, rounded."""
    if isinstance(x, np.ndarray):
        return [plain(v) for v in x.tolist()]
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer, int)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return g._r(float(x), 4)
    return x


