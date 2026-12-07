"""Cylindrical features: holes, bosses and partial arcs (fillets, bends) found from the
cylinder faces of a solid. A hole split into two half-cylinders is grouped back into one."""

import math

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.gp import gp_Pnt, gp_Vec
from OCP.TopAbs import TopAbs_REVERSED

from .query import surface_type, xyz


def _r(x, n=3):
    return round(float(x), n)


def _vec(p):
    return [_r(v) for v in xyz(p)]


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
