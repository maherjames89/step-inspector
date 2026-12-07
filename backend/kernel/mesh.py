"""Triangulation. One Open Cascade meshing pass gives two views of the same triangles:

  - the analysis mesh: per face, unrounded numpy arrays (points N x 3, triangles M x 3, wound
    so normals point out of the material), for thickness sampling and similarity;
  - the viewer mesh: the same, rounded to 0.1 µm and flattened into lists for the browser.

Plus edge polylines for drawing real B-rep edges, and the surface evaluation the thickness
remesher needs to lay a curved face out flat in its (u, v) coordinates.
"""

import math

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.gp import gp_Pnt, gp_Vec
from OCP.TopAbs import TopAbs_REVERSED
from OCP.TopLoc import TopLoc_Location


def triangulate(shape, faces, bbox) -> dict:
    """Mesh the shape (deflection 0.1% of the bounding-box diagonal) -> {face ID: (P, T)}.
    Faces the mesher could not handle are left out."""
    diag = math.dist(bbox["min"], bbox["max"]) or 1.0
    BRepMesh_IncrementalMesh(shape, diag * 0.001, False, 0.3, True)
    out = {}
    for i, face in enumerate(faces, start=1):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        P = np.empty((tri.NbNodes(), 3))
        for n in range(1, tri.NbNodes() + 1):
            p = tri.Node(n).Transformed(trsf)
            P[n - 1] = (p.X(), p.Y(), p.Z())
        T = np.empty((tri.NbTriangles(), 3), dtype=np.int64)
        for t in range(1, tri.NbTriangles() + 1):
            tr = tri.Triangle(t)
            T[t - 1] = (tr.Value(1) - 1, tr.Value(2) - 1, tr.Value(3) - 1)
        if face.Orientation() == TopAbs_REVERSED:
            T = T[:, [0, 2, 1]]
        out[i] = (P, T)
    return out


def viewer_mesh(analysis: dict) -> dict:
    """{face ID: {"id", "positions", "indices"}} with flat, rounded lists (what the browser draws)."""
    return {fid: {"id": fid, "positions": np.round(P, 4).ravel().tolist(), "indices": T.ravel().tolist()}
            for fid, (P, T) in analysis.items()}


def edge_polylines(edges, bbox) -> list:
    """Polylines for drawing real B-rep edges in the viewer: [{"id", "points": flat xyz}]."""
    diag = math.dist(bbox["min"], bbox["max"]) or 1.0
    out = []
    for i, e in enumerate(edges, start=1):
        curve = BRepAdaptor_Curve(e)
        try:
            pts = GCPnts_TangentialDeflection(curve, 0.2, diag * 0.0005)
            coords = []
            for k in range(1, pts.NbPoints() + 1):
                p = pts.Value(k)
                coords += [round(p.X(), 4), round(p.Y(), 4), round(p.Z(), 4)]
        except Exception:
            continue
        out.append({"id": i, "points": coords})
    return out


# --------------------------------------------------------------------------- (u, v) surface access

def face_uv(face, n_nodes: int):
    """The (u, v) surface coordinates of the face's mesh nodes (N x 2), or None if the mesh has
    none or does not have `n_nodes` nodes (it no longer matches the analysis mesh)."""
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    if tri is None or not tri.HasUVNodes() or tri.NbNodes() != n_nodes:
        return None
    return np.array([[tri.UVNode(i).X(), tri.UVNode(i).Y()] for i in range(1, tri.NbNodes() + 1)])


def uv_scale(face, uv):
    """Average millimetres per unit of u and of v at the given (u, v) samples."""
    surf = BRepAdaptor_Surface(face)
    su = sv = 0.0
    for u, v in uv:
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        surf.D1(float(u), float(v), p, du, dv)
        su += du.Magnitude()
        sv += dv.Magnitude()
    return su / len(uv), sv / len(uv)


def surface_points(face, uv) -> np.ndarray:
    """Points on the exact surface at the given (u, v) coordinates (N x 3)."""
    surf = BRepAdaptor_Surface(face)
    out = np.empty((len(uv), 3))
    for i, (u, v) in enumerate(uv):
        q = surf.Value(float(u), float(v))
        out[i] = (q.X(), q.Y(), q.Z())
    return out
