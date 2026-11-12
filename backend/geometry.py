"""STEP loading and per-face tessellation using Open Cascade (OCP bindings)."""

import math

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS


def load_step(path: str):
    reader = STEPControl_Reader()
    if reader.ReadFile(path) != IFSelect_RetDone:
        raise ValueError("Could not read STEP file")
    reader.TransferRoots()
    return reader.OneShape()


def bounding_box(shape):
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    return {"min": [lo.X(), lo.Y(), lo.Z()], "max": [hi.X(), hi.Y(), hi.Z()]}


def _unique(shape, kind):
    """Unique sub-shapes of a kind, in stable explorer order."""
    seen, out = set(), []
    exp = TopExp_Explorer(shape, kind)
    while exp.More():
        s = exp.Current()
        if hash(s) not in seen:
            seen.add(hash(s))
            out.append(s)
        exp.Next()
    return out


def face_map(shape):
    """Stable face list: faces[i] has face ID i + 1. Used for both mesh and tools."""
    return [TopoDS.Face(f) for f in _unique(shape, TopAbs_FACE)]


def count_solids(shape):
    return len(_unique(shape, TopAbs_SOLID))


def tessellate(shape, faces, bbox):
    lo, hi = bbox["min"], bbox["max"]
    diag = math.dist(lo, hi) or 1.0
    BRepMesh_IncrementalMesh(shape, diag * 0.001, False, 0.3, True)

    out = []
    for i, face in enumerate(faces, start=1):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        positions = []
        for n in range(1, tri.NbNodes() + 1):
            p = tri.Node(n).Transformed(trsf)
            positions += [p.X(), p.Y(), p.Z()]
        reversed_ = face.Orientation() == TopAbs_REVERSED
        indices = []
        for t in range(1, tri.NbTriangles() + 1):
            tr = tri.Triangle(t)
            a, b, c = tr.Value(1) - 1, tr.Value(2) - 1, tr.Value(3) - 1
            indices += [a, c, b] if reversed_ else [a, b, c]
        out.append({"id": i, "positions": positions, "indices": indices})
    return out


# ---------------------------------------------------------------------------
# Analysis (used by the MCP tools). Lengths are mm: OCC converts STEP units to mm.

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.GeomAbs import GeomAbs_SurfaceType
from OCP.gp import gp_Pnt, gp_Vec

SURFACE_NAMES = {
    "GeomAbs_Plane": "plane", "GeomAbs_Cylinder": "cylinder", "GeomAbs_Cone": "cone",
    "GeomAbs_Sphere": "sphere", "GeomAbs_Torus": "torus", "GeomAbs_BezierSurface": "bezier",
    "GeomAbs_BSplineSurface": "bspline", "GeomAbs_SurfaceOfRevolution": "revolution",
    "GeomAbs_SurfaceOfExtrusion": "extrusion", "GeomAbs_OffsetSurface": "offset",
    "GeomAbs_OtherSurface": "other",
}


def _r(x, n=3):
    return round(float(x), n)


def _vec(p):
    return [_r(p.X()), _r(p.Y()), _r(p.Z())]


def surface_type(face):
    t = BRepAdaptor_Surface(face).GetType()
    return SURFACE_NAMES.get(t.name if hasattr(t, "name") else str(t).split(".")[-1], "other")


def volume_props(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass(), props.CentreOfMass()


def area(shape):
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return props.Mass()


def solids(shape):
    return _unique(shape, TopAbs_SOLID)


def face_info(face_id, face):
    surf = BRepAdaptor_Surface(face)
    info = {"face_id": face_id, "type": surface_type(face), "area": _r(area(face))}
    if info["type"] == "plane":
        n = surf.Plane().Axis().Direction()
        if face.Orientation() == TopAbs_REVERSED:
            n = n.Reversed()
        info["normal"] = _vec(n)
    elif info["type"] == "cylinder":
        info["diameter"] = _r(2 * surf.Cylinder().Radius())
        info["axis"] = _vec(surf.Cylinder().Axis().Direction())
    return info


def _cylinder_feature(face_id, face):
    """Describe a cylindrical face: axis, radius, extent along axis, concave (hole) or convex (boss)."""
    surf = BRepAdaptor_Surface(face)
    cyl = surf.Cylinder()
    ax = cyl.Axis()
    origin, d = ax.Location(), ax.Direction()
    dv = gp_Vec(d)

    u0, u1 = surf.FirstUParameter(), surf.LastUParameter()
    v0, v1 = surf.FirstVParameter(), surf.LastVParameter()
    p, du, dvv = gp_Pnt(), gp_Vec(), gp_Vec()
    surf.D1((u0 + u1) / 2, (v0 + v1) / 2, p, du, dvv)
    normal = du.Crossed(dvv)
    if face.Orientation() == TopAbs_REVERSED:
        normal.Reverse()
    radial = gp_Vec(origin, p)
    radial = radial - dv.Multiplied(radial.Dot(dv))
    concave = normal.Dot(radial) < 0  # normal points toward the axis -> material is outside -> hole

    along = [gp_Vec(origin, surf.Value(u, v)).Dot(dv) for u in (u0, u1) for v in (v0, v1)]
    return {
        "face_id": face_id, "radius": cyl.Radius(), "origin": origin, "dir": d,
        "t0": min(along), "t1": max(along), "concave": concave,
        "span": math.degrees(u1 - u0),
    }


def cylindrical_features(faces, tol=1e-3):
    """Group cylindrical faces sharing one axis and radius (a hole is often split in two halves)."""
    feats = [
        _cylinder_feature(i, f) for i, f in enumerate(faces, start=1) if surface_type(f) == "cylinder"
    ]
    groups = []
    for f in feats:
        for g in groups:
            h = g[0]
            if (abs(h["radius"] - f["radius"]) < tol and h["concave"] == f["concave"]
                    and h["dir"].IsParallel(f["dir"], 1e-4)):
                off = gp_Vec(h["origin"], f["origin"])
                hv = gp_Vec(h["dir"])
                if (off - hv.Multiplied(off.Dot(hv))).Magnitude() < tol:
                    # Re-express this face's extent in the group's axis frame.
                    shift = off.Dot(hv)
                    sign = 1 if h["dir"].Dot(f["dir"]) > 0 else -1
                    f = dict(f, t0=shift + min(sign * f["t0"], sign * f["t1"]),
                             t1=shift + max(sign * f["t0"], sign * f["t1"]))
                    g.append(f)
                    break
        else:
            groups.append([f])

    out = []
    for g in groups:
        h = g[0]
        t0, t1 = min(x["t0"] for x in g), max(x["t1"] for x in g)
        mid = h["origin"].Translated(gp_Vec(h["dir"]).Multiplied((t0 + t1) / 2))
        span = min(360.0, sum(x["span"] for x in g))
        if span >= 350:
            kind = "hole" if h["concave"] else "boss"
        else:  # partial cylinder: fillet, round or sheet-metal bend
            kind = "concave_arc" if h["concave"] else "convex_arc"
        out.append({
            "kind": kind,
            "arc_degrees": _r(span, 1),
            "diameter": _r(2 * h["radius"]),
            "length": _r(t1 - t0),
            "center": _vec(mid),
            "axis": _vec(h["dir"]),
            "face_ids": [x["face_id"] for x in g],
        })
    out.sort(key=lambda x: (x["kind"], -x["diameter"]))
    for i, x in enumerate(out, start=1):
        x["feature_id"] = i
    return out
