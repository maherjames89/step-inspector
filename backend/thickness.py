"""Wall thickness of a solid, sampled over its surface, for heat maps and thin-wall queries.

Method (see CLAUDE.md for why):
  1. Remesh the solid's faces evenly (about TARGET_TRIANGLES): flat faces in their plane, curved
     faces in their surface coordinates (u, v), mapped back onto the exact surface.
  2. At each triangle centre (never on a face boundary, so no grazing rays), cast an exact ray
     straight inward with Open Cascade; the first exit is the local wall thickness. Exact on
     walls, pads, pockets and ramps.
  3. Edge strips (plate side faces, hole walls, the end of a web, a sample right at a convex
     edge) have rays that run along the material. Per sample, the shrinking-ball thickness (the
     largest ball touching there) is compared with the ray: ray > EDGE_FACTOR x ball marks an
     edge strip, which takes the value of the nearest sample on a real wall. (Using the ball
     value itself fails: near any convex edge it shrinks to the distance from the edge.)
  4. Vertex values = average of the adjacent triangles in the same face (smooth colouring).
"""

import math

import numpy as np
from scipy.spatial import cKDTree
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

TARGET_TRIANGLES = 60000
EDGE_FACTOR = 1.5


def _edges_len(P, T):
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    return np.max(np.stack([np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1),
                            np.linalg.norm(a - c, axis=1)]), axis=0)


def _subdivide(P, T, h):
    """Split every edge longer than h at its midpoint, until none is (red-green refinement:
    a triangle with 1/2/3 long edges becomes 2/3/4). Only long edges split, so a 600 x 3 mm
    side face becomes strips, not millions of tiny triangles; shared midpoints keep it conforming."""
    for _ in range(40):
        E = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
        uniq, inv = np.unique(E, axis=0, return_inverse=True)
        inv = inv.ravel()
        long_e = np.linalg.norm(P[uniq[:, 0]] - P[uniq[:, 1]], axis=1) > h
        if not long_e.any():
            break
        mid_idx = np.full(len(uniq), -1)
        mid_idx[long_e] = len(P) + np.arange(long_e.sum())
        P = np.vstack([P, (P[uniq[long_e, 0]] + P[uniq[long_e, 1]]) / 2])
        k = len(T)
        m = np.c_[mid_idx[inv[:k]], mid_idx[inv[k:2 * k]], mid_idx[inv[2 * k:]]]   # mids of ab, bc, ca
        out = [T[(m < 0).all(1)]]
        for r in range(3):           # rotate so the cases below see a canonical order
            Tr = np.roll(T, -r, axis=1)
            mr = np.roll(m, -r, axis=1)
            a, b, c = Tr[:, 0], Tr[:, 1], Tr[:, 2]
            ab, bc, ca = mr[:, 0], mr[:, 1], mr[:, 2]
            one = (ab >= 0) & (bc < 0) & (ca < 0)                       # only ab long
            out += [np.c_[a, ab, c][one], np.c_[ab, b, c][one]]
            two = (ab >= 0) & (bc >= 0) & (ca < 0)                      # ab and bc long
            out += [np.c_[ab, b, bc][two], np.c_[a, ab, bc][two], np.c_[a, bc, c][two]]
        allm = (m >= 0).all(1)
        a, b, c = T[allm, 0], T[allm, 1], T[allm, 2]
        ab, bc, ca = m[allm, 0], m[allm, 1], m[allm, 2]
        out += [np.c_[a, ab, ca], np.c_[ab, b, bc], np.c_[ca, bc, c], np.c_[ab, bc, ca]]
        T = np.vstack(out)
    return P, T


def _inside(Q, A, B, C, eps=1e-9):
    """Boolean mask: which 2D points Q lie in any of the triangles (A[i], B[i], C[i])."""
    hit = np.zeros(len(Q), bool)
    if not len(Q):
        return hit
    # Index the points once; each triangle only looks at the points within its circle
    # (scanning every point per triangle took 40 s on a skin with 1,000 rivet holes).
    tree = cKDTree(Q)
    ctr = (A + B + C) / 3
    rad = np.max(np.stack([np.linalg.norm(A - ctr, axis=1), np.linalg.norm(B - ctr, axis=1),
                           np.linalg.norm(C - ctr, axis=1)]), axis=0) + eps
    near = tree.query_ball_point(ctr, rad)
    for a, b, c, idx in zip(A, B, C, near):
        if not idx:
            continue
        cand = np.asarray(idx)
        cand = cand[~hit[cand]]
        if not len(cand):
            continue
        v0, v1, v2 = c - a, b - a, Q[cand] - a
        d00, d01, d11 = v0 @ v0, v0 @ v1, v1 @ v1
        den = d00 * d11 - d01 * d01
        if abs(den) < 1e-18:
            continue
        d02, d12 = v2 @ v0, v2 @ v1
        u = (d11 * d02 - d01 * d12) / den
        v = (d00 * d12 - d01 * d02) / den
        hit[cand[(u >= -eps) & (v >= -eps) & (u + v <= 1 + eps)]] = True
    return hit


def _remesh_2d(Q, T, h, sign=1.0):
    """Even triangles over a face laid out flat in 2D (Q = its mesh vertices, T = its mesh):
    original vertices + boundary points every h + a hex grid of spacing h inside, Delaunay, keep
    triangles whose centre is on the face (drops holes), wound so their 2D area has `sign`."""
    from scipy.spatial import Delaunay
    A, B, C = Q[T[:, 0]], Q[T[:, 1]], Q[T[:, 2]]
    # boundary edges = edges used by one triangle
    E = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    uniq, cnt = np.unique(E, axis=0, return_counts=True)
    pts = [Q]
    for i, j in uniq[cnt == 1]:
        k = int(np.linalg.norm(Q[j] - Q[i]) // h)
        if k:
            t = np.arange(1, k + 1)[:, None] / (k + 1)
            pts.append(Q[i] + t * (Q[j] - Q[i]))
    bnd = np.vstack(pts)
    lo, hi = Q.min(0), Q.max(0)
    xs = np.arange(lo[0], hi[0] + h, h)
    ys = np.arange(lo[1], hi[1] + h, h * 0.866)
    G = np.array([(x + (h / 2 if r % 2 else 0), y) for r, y in enumerate(ys) for x in xs])
    G = G[_inside(G, A, B, C)]
    if len(G):
        d, _ = cKDTree(bnd).query(G)
        G = G[d > 0.4 * h]
    Q2 = np.vstack([bnd, G])
    tri = Delaunay(Q2).simplices
    tri = tri[_inside(Q2[tri].mean(1), A, B, C)]
    a, b, c = Q2[tri[:, 0]], Q2[tri[:, 1]], Q2[tri[:, 2]]
    flip = ((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]) * sign < 0
    tri[flip] = tri[flip][:, [0, 2, 1]]
    return Q2, tri


def _remesh_planar(P, T, h):
    """A flat face, laid out in its own plane and remeshed evenly."""
    o = P[0]
    nn = np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])
    n = nn[np.argmax(np.linalg.norm(nn, axis=1))]
    n = n / np.linalg.norm(n)
    u = np.cross(n, [1, 0, 0] if abs(n[0]) < 0.9 else [0, 1, 0])
    u /= np.linalg.norm(u)
    v = np.cross(n, u)
    Q2, tri = _remesh_2d(np.c_[(P - o) @ u, (P - o) @ v], T, h)   # u x v = n: outward
    return o + Q2[:, :1] * u + Q2[:, 1:] * v, tri


def _remesh_curved(face, P, T, h):
    """A curved face, laid out in its surface coordinates (u, v), scaled so a step in each is
    about a millimetre, remeshed evenly there, and mapped back onto the exact surface. (Splitting
    the mesher's long, thin strips instead turned one cylinder into 85,000 slivers.)
    None if the mesh carries no surface coordinates."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopLoc import TopLoc_Location
    from OCP.gp import gp_Vec
    tri = BRep_Tool.Triangulation_s(face, TopLoc_Location())
    if tri is None or not tri.HasUVNodes() or tri.NbNodes() != len(P):
        return None
    UV = np.array([[tri.UVNode(i).X(), tri.UVNode(i).Y()] for i in range(1, tri.NbNodes() + 1)])
    surf = BRepAdaptor_Surface(face)
    # Millimetres per unit of u and of v, averaged over the mesh nodes.
    pick = np.linspace(0, len(UV) - 1, min(len(UV), 60)).astype(int)
    su = sv = 0.0
    for u, v in UV[pick]:
        p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
        surf.D1(float(u), float(v), p, du, dv)
        su += du.Magnitude()
        sv += dv.Magnitude()
    su, sv = su / len(pick), sv / len(pick)
    if su < 1e-9 or sv < 1e-9:
        return None
    Q = UV * [su, sv]
    a, b, c = Q[T[:, 0]], Q[T[:, 1]], Q[T[:, 2]]
    sign = np.sign(((b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]).sum()) or 1.0
    Q2, tri2 = _remesh_2d(Q, T, h, sign)          # keep the original (outward) winding
    UV2 = Q2 / [su, sv]
    P2 = np.empty((len(UV2), 3))
    for i, (u, v) in enumerate(UV2):
        q = surf.Value(float(u), float(v))
        P2[i] = (q.X(), q.Y(), q.Z())
    return P2, tri2


def _is_planar(P, T):
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    n = np.cross(b - a, c - a)
    k = int(np.argmax(np.linalg.norm(n, axis=1)))
    n0 = n[k] / np.linalg.norm(n[k])
    return np.abs((P - P[T[k, 0]]) @ n0).max() < 1e-6 * max(1.0, np.ptp(P, axis=0).max())


def _face_meshes(model, solid, h):
    out = []
    for fid in solid["faceIds"]:
        f = model.mesh.get(fid)
        if not f or not f["indices"]:
            continue
        P = np.asarray(f["positions"], float).reshape(-1, 3)
        T = np.asarray(f["indices"], int).reshape(-1, 3)
        if _edges_len(P, T).max() > h:
            if _is_planar(P, T):
                P, T = _remesh_planar(P, T, h)
            else:
                P, T = _remesh_curved(model.faces[fid - 1], P, T, h) or _subdivide(P, T, h)
        # Drop zero-area triangles (a mesher's slivers): no surface, no normal to cast a ray along.
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        T = T[np.linalg.norm(np.cross(b - a, c - a), axis=1) > 1e-12]
        if len(T):
            out.append((fid, P, T))
    return out


def _spacing_for(model, solid):
    """Edge length giving roughly TARGET_TRIANGLES over the solid's surface."""
    area = 0.0
    for fid in solid["faceIds"]:
        f = model.mesh.get(fid)
        if f and f["indices"]:
            P = np.asarray(f["positions"], float).reshape(-1, 3)
            T = np.asarray(f["indices"], int).reshape(-1, 3)
            area += 0.5 * np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1).sum()
    # an equilateral triangle of edge h has area 0.433 h^2
    return max(math.sqrt(area / (0.433 * TARGET_TRIANGLES)), 1e-3)


def _ball_thickness(pts, normals, ray, iters=40):
    """Shrinking-ball thickness (Ma et al. 2012) over the sample cloud: the diameter of the
    largest ball that touches the surface at each sample and holds no other sample. Starts from
    the ray (an upper bound) and shrinks to the ball through the first sample found inside."""
    tree = cKDTree(pts)
    n_in = -normals
    diag = float(np.linalg.norm(pts.max(0) - pts.min(0)))
    r = np.minimum(ray / 2, diag)
    active = np.arange(len(pts))
    for _ in range(iters):
        if not len(active):
            break
        c = pts[active] + n_in[active] * r[active, None]
        d, j = tree.query(c)
        inside = d < r[active] * (1 - 1e-4) - 1e-9
        if not inside.any():
            break
        a, j = active[inside], j[inside]
        dq = pts[j] - pts[a]
        den = 2 * np.einsum("ij,ij->i", dq, n_in[a])
        ok = den > 1e-12
        r_new = np.where(ok, np.einsum("ij,ij->i", dq, dq) / np.where(ok, den, 1), r[a])
        shrink = ok & (r_new < r[a] * (1 - 1e-6))
        r[a[shrink]] = r_new[shrink]
        active = a[shrink]
    return 2 * r


def compute(model, solid):
    """-> dict with per-face meshes and values, plus per-face stats. Lengths in mm."""
    h = _spacing_for(model, solid)
    meshes = _face_meshes(model, solid, h)
    isect = IntCurvesFace_ShapeIntersector()
    isect.Load(solid["shape"], 1e-6)

    tri_val, tri_ctr, tri_area, tri_face, tri_n = [], [], [], [], []
    for fid, P, T in meshes:
        a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
        cr = np.cross(b - a, c - a)
        area = 0.5 * np.linalg.norm(cr, axis=1)
        n = cr / np.maximum(np.linalg.norm(cr, axis=1, keepdims=True), 1e-12)   # outward (winding)
        ctr = (a + b + c) / 3
        vals = np.full(len(T), np.nan)
        for i in range(len(T)):
            d = -n[i]
            q = ctr[i] + d * 1e-5
            isect.Perform(gp_Lin(gp_Pnt(*q), gp_Dir(*d)), 0.0, 1e12)
            ws = sorted(w for w in (isect.WParameter(k) for k in range(1, isect.NbPnt() + 1)) if w > 1e-6)
            # A ray through an edge is reported once per face: merge coincident hits.
            ws = [w for k, w in enumerate(ws) if k == 0 or w - ws[k - 1] > 1e-6]
            # On curved faces the triangle centre sits a chord-sag off the true surface, maybe
            # just outside the material. Odd hit count to infinity = started inside.
            if len(ws) % 2 == 1:
                vals[i] = ws[0] + 1e-5
            elif len(ws) >= 2:
                vals[i] = ws[1] - ws[0]
        tri_val.append(vals)
        tri_ctr.append(ctr)
        tri_area.append(area)
        tri_face.append(np.full(len(T), fid))
        tri_n.append(n)

    vals = np.concatenate(tri_val)
    ctrs = np.vstack(tri_ctr)
    areas = np.concatenate(tri_area)
    faces = np.concatenate(tri_face)
    normals = np.vstack(tri_n)

    # Typical wall: area-weighted median of the ray thickness.
    ok = ~np.isnan(vals)
    order = np.argsort(vals[ok])
    cum = np.cumsum(areas[ok][order])
    typical = float(vals[ok][order][np.searchsorted(cum, cum[-1] / 2)])

    # Edge strips, judged per sample: where the ray is far longer than the largest ball that fits
    # at that point (a ray running along a web, a plate's side face, a hole wall, a sample right
    # at a convex edge), take the value of the nearest sample that measured a real wall.
    ball = _ball_thickness(ctrs, normals, np.where(np.isnan(vals), np.inf, vals))
    is_edge = np.isnan(vals) | (vals > EDGE_FACTOR * ball)
    wall = ~is_edge
    if wall.any() and is_edge.any():
        _, j = cKDTree(ctrs[wall]).query(ctrs[is_edge])
        vals[is_edge] = vals[wall][j]
    vals[np.isnan(vals)] = typical
    edge_faces = [int(f) for f in np.unique(faces) if is_edge[faces == f].mean() > 0.5]

    # Per-vertex values (average of adjacent triangles within the face) for smooth colouring.
    out_faces, k0 = [], 0
    for fid, P, T in meshes:
        tv = vals[k0:k0 + len(T)]
        k0 += len(T)
        acc = np.zeros(len(P))
        cnt = np.zeros(len(P))
        np.add.at(acc, T.ravel(), np.repeat(tv, 3))
        np.add.at(cnt, T.ravel(), 1)
        vv = acc / np.maximum(cnt, 1)
        out_faces.append({"face_id": int(fid), "positions": np.round(P, 4).ravel().tolist(),
                          "indices": T.ravel().tolist(), "values": np.round(vv, 4).tolist(),
                          "edge_face": fid in edge_faces,
                          "min": float(tv.min()), "max": float(tv.max()),
                          "mean": float(np.average(tv, weights=areas[faces == fid]))})
    imin = int(np.argmin(vals))
    return {"spacing": h, "typical": typical, "faces": out_faces, "edge_faces": edge_faces,
            "min": float(vals.min()), "max": float(vals.max()),
            "min_at": np.round(ctrs[imin], 3).tolist(), "min_face": int(faces[imin]),
            "values": vals, "areas": areas, "centers": ctrs, "face_of": faces, "samples": len(vals)}


def in_range(values, lo=None, hi=None):
    """Mask of values in [lo, hi): lower bound included, upper excluded; None = open. Values are
    compared at 0.01 mm, so a nominal 3.0 mm wall measured as 2.9996 sits on the 3.0 boundary."""
    values = np.round(values, 2)
    mask = np.ones(len(values), bool)
    if lo is not None:
        mask &= values >= lo
    if hi is not None:
        mask &= values < hi
    return mask


def regions(t, lo=None, hi=None, top=5):
    """Connected patches of samples whose thickness is in [lo, hi) (both skins of a thin web
    merge into one patch). -> largest first: value range, surface area, bounding box, faces."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    sel = np.where(in_range(t["values"], lo, hi))[0]
    if not len(sel):
        return []
    pts = t["centers"][sel]
    pairs = cKDTree(pts).query_pairs(1.6 * t["spacing"], output_type="ndarray")
    g = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(len(sel), len(sel)))
    _, lab = connected_components(g, directed=False)
    out = []
    for k in np.unique(lab):
        idx = sel[lab == k]
        v, a, c = t["values"][idx], t["areas"][idx], t["centers"][idx]
        lo, hi = c.min(0), c.max(0)
        out.append({"min": round(float(v.min()), 3), "mean": round(float(np.average(v, weights=a)), 3),
                    "surface_area_mm2": round(float(a.sum()), 1),
                    "center": np.round((lo + hi) / 2, 2).tolist(), "size": np.round(hi - lo, 2).tolist(),
                    "box": [np.round(lo, 2).tolist(), np.round(hi, 2).tolist()],
                    "faces": [f"face:{int(f)}" for f in np.unique(t["face_of"][idx])][:8]})
    out.sort(key=lambda r: -r["surface_area_mm2"])
    return out[:top]

