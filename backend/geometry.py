"""STEP loading and per-face tessellation using Open Cascade (OCP bindings)."""

import math

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool


def load_step(path: str):
    return load_model(path)["shape"]


def _label_name(label):
    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return attr.Get().ToExtString().strip()
    return ""


def load_model(path: str) -> dict:
    """Read a STEP file with its assembly structure and part names (XCAF).

    Returns {"shape": compound of all leaf parts in tree order,
             "leaves": [{"shape", "name", "path"}]}  (path = names of parent assemblies).
    The compound's sub-shape order defines face and edge IDs, so every consumer
    (mesh, tools, tree) must load through this function.
    """
    doc = TDocStd_Document(TCollection_ExtendedString("step"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.Transfer(doc):
        raise ValueError("Could not read STEP file")
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    leaves = []

    def walk(label, loc, parents, keys, key):
        name = _label_name(label)
        if XCAFDoc_ShapeTool.IsAssembly_s(label):
            comps = TDF_LabelSequence()
            XCAFDoc_ShapeTool.GetComponents_s(label, comps)
            for i in range(1, comps.Length() + 1):
                comp = comps.Value(i)
                ref = TDF_Label()
                XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref)
                walk(ref, loc.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(comp)),
                     parents + [name or "Assembly"], keys + [key], f"{key}.{i}")
        else:
            shape = XCAFDoc_ShapeTool.GetShape_s(label)
            if not shape.IsNull():
                # pathKeys[k] uniquely identifies the assembly instance named path[k]
                # (two copies of the same sub-assembly get different keys)
                leaves.append({"shape": shape.Moved(loc), "name": name, "path": parents, "pathKeys": keys})

    free = TDF_LabelSequence()
    tool.GetFreeShapes(free)
    for i in range(1, free.Length() + 1):
        walk(free.Value(i), TopLoc_Location(), [], [], f"r{i}")

    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    for leaf in leaves:
        builder.Add(compound, leaf["shape"])
    if not leaves:
        raise ValueError("STEP file contains no geometry")
    return {"shape": compound, "leaves": leaves}


def edge_map(shape):
    """Stable edge list: edges[i] has edge ID i + 1 (degenerate edges skipped)."""
    return [TopoDS.Edge(e) for e in _unique(shape, TopAbs_EDGE) if not BRep_Tool.Degenerated_s(TopoDS.Edge(e))]


def structure(model, faces, edges):
    """Solids with names and their face/edge IDs, plus loose faces/edges not in any solid."""
    face_id = {hash(f): i for i, f in enumerate(faces, start=1)}
    edge_id = {hash(e): i for i, e in enumerate(edges, start=1)}
    solids, used_faces, used_edges = [], set(), set()
    for leaf in model["leaves"]:
        leaf_solids = _unique(leaf["shape"], TopAbs_SOLID)
        for k, solid in enumerate(leaf_solids, start=1):
            f_ids = [face_id[hash(f)] for f in _unique(solid, TopAbs_FACE) if hash(f) in face_id]
            e_ids = [edge_id[hash(e)] for e in _unique(solid, TopAbs_EDGE) if hash(e) in edge_id]
            used_faces.update(f_ids)
            used_edges.update(e_ids)
            name = leaf["name"] or "Solid"
            if len(leaf_solids) > 1:
                name = f"{name} #{k}"
            solids.append({"id": len(solids) + 1, "name": name, "path": leaf["path"], "pathKeys": leaf["pathKeys"],
                           "faceIds": f_ids, "edgeIds": e_ids, "shape": solid})
    # Edges bounding loose faces belong with those faces, not with free edges.
    loose_faces = [i for i in range(1, len(faces) + 1) if i not in used_faces]
    for i in loose_faces:
        used_edges.update(edge_id[hash(e)] for e in _unique(faces[i - 1], TopAbs_EDGE) if hash(e) in edge_id)
    loose_edges = [i for i in range(1, len(edges) + 1) if i not in used_edges]
    return solids, {"faceIds": loose_faces, "edgeIds": loose_edges}


def discretize_edges(edges, bbox):
    """Polylines for drawing real B-rep edges in the viewer."""
    diag = math.dist(bbox["min"], bbox["max"]) or 1.0
    out = []
    for i, e in enumerate(edges, start=1):
        curve = BRepAdaptor_Curve(e)
        try:
            pts = GCPnts_TangentialDeflection(curve, 0.2, diag * 0.0005)
            n = pts.NbPoints()
            coords = []
            for k in range(1, n + 1):
                p = pts.Value(k)
                coords += [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]
        except Exception:
            continue
        out.append({"id": i, "points": coords})
    return out


def edge_info(edge_id, edge):
    curve = BRepAdaptor_Curve(edge)
    t = curve.GetType()
    kind = (t.name if hasattr(t, "name") else str(t).split(".")[-1]).removeprefix("GeomAbs_").lower()
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    info = {"edge_id": edge_id, "type": kind, "length": round(props.Mass(), 3)}
    if kind == "circle":
        info["diameter"] = round(2 * curve.Circle().Radius(), 3)
    return info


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
            positions += [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]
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
