"""Measurements on exact B-rep shapes. Every function returns plain values (floats, lists,
numpy arrays), never OCP objects."""

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopAbs import TopAbs_REVERSED

SURFACE_NAMES = {
    "GeomAbs_Plane": "plane", "GeomAbs_Cylinder": "cylinder", "GeomAbs_Cone": "cone",
    "GeomAbs_Sphere": "sphere", "GeomAbs_Torus": "torus", "GeomAbs_BezierSurface": "bezier",
    "GeomAbs_BSplineSurface": "bspline", "GeomAbs_SurfaceOfRevolution": "revolution",
    "GeomAbs_SurfaceOfExtrusion": "extrusion", "GeomAbs_OffsetSurface": "offset",
    "GeomAbs_OtherSurface": "other",
}


def _enum_name(t) -> str:
    return t.name if hasattr(t, "name") else str(t).split(".")[-1]


def xyz(p) -> list:
    """An OCP point or direction as [x, y, z] (for kernel modules only)."""
    return [p.X(), p.Y(), p.Z()]


def _r(x, n=3):
    return round(float(x), n)


# --------------------------------------------------------------------------- building shapes

def make_vertex(p):
    return BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()


def make_segment(p0, p1):
    return BRepBuilderAPI_MakeEdge(gp_Pnt(*map(float, p0)), gp_Pnt(*map(float, p1))).Edge()


# --------------------------------------------------------------------------- mass properties

_PROPS = {"solid": BRepGProp.VolumeProperties_s, "face": BRepGProp.SurfaceProperties_s,
          "edge": BRepGProp.LinearProperties_s}


def mass_props(shape, kind: str) -> dict:
    """Volume (solid), area (face) or length (edge) as "mass", and its centre [x, y, z]."""
    p = GProp_GProps()
    _PROPS[kind](shape, p)
    return {"mass": p.Mass(), "center": xyz(p.CentreOfMass())}


def volume_props(shape):
    """(volume mm3, centre of mass [x, y, z])."""
    m = mass_props(shape, "solid")
    return m["mass"], m["center"]


def area(shape) -> float:
    return mass_props(shape, "face")["mass"]


def inertia(shape):
    """(volume, centre of mass as an array, 3 x 3 matrix of inertia about it)."""
    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p)
    m = p.MatrixOfInertia()
    return (p.Mass(), np.array(xyz(p.CentreOfMass())),
            np.array([[m.Value(r, c) for c in (1, 2, 3)] for r in (1, 2, 3)]))


def bounding_box(shape) -> dict:
    """Exact axis-aligned box. (The plain Add pads by the mesh deflection once a shape is meshed:
    a 120 mm part read 120.02.)"""
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)   # no triangulation, no tolerance padding
    return {"min": xyz(box.CornerMin()), "max": xyz(box.CornerMax())}


# --------------------------------------------------------------------------- relations

def distance(a, b):
    """Minimum distance between two shapes: (distance, point on a, point on b), or None."""
    ext = BRepExtrema_DistShapeShape(a, b)
    if not ext.IsDone() or ext.NbSolution() == 0:
        return None
    return ext.Value(), xyz(ext.PointOnShape1(1)), xyz(ext.PointOnShape2(1))


class RayCaster:
    """Exact ray hits against one shape (loaded once, cast many times)."""

    def __init__(self, shape, tol: float = 1e-6):
        self._isect = IntCurvesFace_ShapeIntersector()
        self._isect.Load(shape, tol)

    def hits(self, origin, direction) -> list:
        """Parameters (distances for a unit direction) of every hit ahead of the origin."""
        isect = self._isect
        isect.Perform(gp_Lin(gp_Pnt(*origin), gp_Dir(*direction)), 0.0, 1e12)
        return [isect.WParameter(k) for k in range(1, isect.NbPnt() + 1)]


# --------------------------------------------------------------------------- faces and edges

def surface_type(face) -> str:
    return SURFACE_NAMES.get(_enum_name(BRepAdaptor_Surface(face).GetType()), "other")


def curve_type(edge) -> str:
    return _enum_name(BRepAdaptor_Curve(edge).GetType()).removeprefix("GeomAbs_").lower()


def plane(face):
    """(outward normal, a point on the plane) of a planar face, or None."""
    surf = BRepAdaptor_Surface(face)
    if surface_type(face) != "plane":
        return None
    pl = surf.Plane()
    n = np.array(xyz(pl.Axis().Direction()))
    if face.Orientation() == TopAbs_REVERSED:
        n = -n
    return n, np.array(xyz(pl.Location()))


def face_info(face_id, face) -> dict:
    surf = BRepAdaptor_Surface(face)
    info = {"face_id": face_id, "type": surface_type(face), "area": _r(area(face))}
    if info["type"] == "plane":
        info["normal"] = [_r(x) for x in plane(face)[0]]
    elif info["type"] == "cylinder":
        cyl = surf.Cylinder()
        info["diameter"] = _r(2 * cyl.Radius())
        info["axis"] = [_r(x) for x in xyz(cyl.Axis().Direction())]
    return info


def edge_info(edge_id, edge) -> dict:
    kind = curve_type(edge)
    info = {"edge_id": edge_id, "type": kind, "length": _r(mass_props(edge, "edge")["mass"])}
    if kind == "circle":
        info["diameter"] = _r(2 * BRepAdaptor_Curve(edge).Circle().Radius())
    return info


def edge_direction(edge):
    """Direction of a straight edge, or the axis of a circular one; None otherwise."""
    c = BRepAdaptor_Curve(edge)
    kind = curve_type(edge)
    if kind == "line":
        return np.array(xyz(c.Line().Direction()))
    if kind == "circle":
        return np.array(xyz(c.Circle().Axis().Direction()))
    return None
