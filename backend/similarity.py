"""Shape similarity between solids: same shape up to position, rotation and uniform scale.

Pipeline (see the plan doc, "similar-part grouping"):
  1. Normalize: sample surface points, move to centre of mass, rotate onto principal axes of
     inertia, scale so the RMS distance of the surface from the centre is 1.
  2. Descriptors (cheap, cached per solid): principal-moment ratios, compactness, surface-type
     area shares, D2 distance histogram. Used as a loose filter.
  3. Precise check: aligned Chamfer distance between point clouds, trying the axis sign flips
     (proper rotations and mirrors) and, for rotationally symmetric parts, turns about the axis.
  4. Rank by score in [0, 1]; default cutoff at the biggest score gap.
Holes and other details are deliberately ignored; users filter for those separately.
Everything is deterministic: fixed random seed per solid.
"""

import math

import numpy as np
from scipy.spatial import cKDTree

from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps

import geometry as g

N_DENSE = 3000          # surface samples per solid for the lookup tree
N_QUERY = 400           # subset used as query points (coarse pose search uses the first N_COARSE)
N_COARSE = 80
REFINE_POSES = 3        # best coarse poses re-checked with all query points
D2_PAIRS = 6000
D2_BINS = 32
D2_RANGE = 3.0          # D2 distances are divided by their mean, then binned over [0, D2_RANGE]
SEED = 7
SYMMETRY_TOL = 0.02     # two principal moments within 2% -> rotationally symmetric about the third axis
SYMMETRY_STEPS = 12     # turns tried about a symmetry axis (30 degrees); ICP refines the rest
TANGENT_WEIGHT = 0.2     # share of in-plane offset counted in the surface distance
ICP_ITERS = 6
ANGLE_REFINE_DEG = (10, 5, 2.5, 1)  # local turn-angle search steps for symmetric parts           # alignment refinement rounds for the best coarse poses
FILTER_MAX = 1.5        # descriptor distance above which the precise check is skipped
SCORE_SCALE = 0.03      # relative surface distance d scores exp(-(d/SCORE_SCALE)^2): twins ~0.95, different parts ~0.1
GAP_FLOOR = 0.5         # only look for the cutoff gap among scores above this
MIN_GAP = 0.08          # a drop smaller than this is not a group boundary
MIRROR_MARGIN = 0.8     # mirrored fit must be 20% better than the best proper fit to count as mirrored
TYPES = ["plane", "cylinder", "cone", "sphere", "torus"]


def _triangles(mesh_by_face, face_ids):
    tris = []
    for fid in face_ids:
        m = mesh_by_face.get(fid)
        if m and m["indices"]:
            p = np.asarray(m["positions"], dtype=float).reshape(-1, 3)
            i = np.asarray(m["indices"], dtype=int).reshape(-1, 3)
            tris.append(p[i])
    return np.concatenate(tris) if tris else np.zeros((0, 3, 3))


def _sample(tris, rng, n):
    """Area-weighted random surface points, with the unit normal of the triangle each came from."""
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    cross = np.cross(b - a, c - a)
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    keep = areas > 0
    a, b, c, cross, areas = a[keep], b[keep], c[keep], cross[keep], areas[keep]
    idx = rng.choice(len(a), size=n, p=areas / areas.sum())
    r1, r2 = np.sqrt(rng.random(n)), rng.random(n)
    pts = ((1 - r1)[:, None] * a[idx] + (r1 * (1 - r2))[:, None] * b[idx]
           + (r1 * r2)[:, None] * c[idx])
    normals = cross[idx] / (2 * areas[idx])[:, None]
    return pts, normals


def describe(solid, mesh_by_face, faces):
    """Descriptors and normalized point cloud for one solid (dict from geometry.structure)."""
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid["shape"], props)
    vol = abs(props.Mass())
    tris = _triangles(mesh_by_face, solid["faceIds"])
    if vol <= 0 or len(tris) == 0:
        return None
    com = props.CentreOfMass()
    m = props.MatrixOfInertia()
    inertia = np.array([[m.Value(r, c) for c in (1, 2, 3)] for r in (1, 2, 3)])
    moments, axes = np.linalg.eigh(inertia)          # ascending moments, axes as columns
    if np.linalg.det(axes) < 0:
        axes[:, 2] *= -1

    rng = np.random.default_rng(SEED)
    centre = np.array([com.X(), com.Y(), com.Z()])
    pts, normals = _sample(tris, rng, N_DENSE)
    pts = (pts - centre) @ axes
    # Size = RMS distance of the surface from the centre. Volume-based scale (V^(1/3)) made a
    # slightly thicker sheet part look uniformly smaller everywhere; the surface spread barely
    # changes with wall thickness, so thin-walled parts compare by outline.
    pts /= float(np.sqrt((pts ** 2).sum(axis=1).mean()))
    normals = normals @ axes

    # Rotational symmetry: two (nearly) equal moments -> free rotation about the remaining axis.
    sym_axis = None
    if moments[1] - moments[0] <= SYMMETRY_TOL * moments[1]:
        sym_axis = 2
    elif moments[2] - moments[1] <= SYMMETRY_TOL * moments[2]:
        sym_axis = 0

    area_by_type = dict.fromkeys(TYPES + ["other"], 0.0)
    for fid in solid["faceIds"]:
        f = faces[fid - 1]
        t = g.surface_type(f)
        area_by_type[t if t in TYPES else "other"] += g.area(f)
    total_area = sum(area_by_type.values()) or 1.0

    i, j = rng.integers(0, N_DENSE, D2_PAIRS), rng.integers(0, N_DENSE, D2_PAIRS)
    d = np.linalg.norm(pts[i] - pts[j], axis=1)
    hist, _ = np.histogram(d / d.mean(), bins=D2_BINS, range=(0, D2_RANGE))

    return {
        "id": solid["id"],
        "ratios": np.log(np.maximum(moments[:2] / moments[2], 1e-9)),
        "compactness": math.log(total_area / vol ** (2 / 3)),
        "shares": np.array([v / total_area for v in area_by_type.values()]),
        "d2": hist / hist.sum(),
        "query": pts[:N_QUERY],                     # samples are random, so a prefix is a fair subset
        "tree": cKDTree(pts),
        "normals": normals,
        "rms": float(np.sqrt((pts ** 2).sum(axis=1).mean())),
        "sym_axis": sym_axis,
        "shape": solid["shape"],
        # Exact invariants: congruent copies (same part placed elsewhere) share this key,
        # so the expensive aligned check runs once per set of copies. Mirror images also
        # share it, so the mirrored flag is decided per set, not per copy.
        "twin_key": tuple(float(f"{x:.6g}") for x in (vol, total_area, *moments)),
    }


def descriptor_distance(a, b):
    return (np.abs(a["ratios"] - b["ratios"]).sum()
            + abs(a["compactness"] - b["compactness"])
            + 0.5 * np.abs(a["shares"] - b["shares"]).sum()
            + 0.5 * np.abs(a["d2"] - b["d2"]).sum())


def _turn(axis, t):
    r = np.eye(3)
    if axis is not None:
        c, s_ = math.cos(t), math.sin(t)
        p, q = [x for x in range(3) if x != axis]
        r[p, p], r[p, q], r[q, p], r[q, q] = c, -s_, s_, c
    return r


FLIPS = [np.diag([sx, sy, sx * sy * sz]) for sx in (1, -1) for sy in (1, -1) for sz in (1, -1)]


def _surface_dist(target, pts):
    """Distance from points to target's surface, per point.

    Point-to-plane against the nearest sample (so the spacing between samples does not
    count as error), plus a small share of the in-plane offset so points running past an
    edge still count.
    """
    _, idx = target["tree"].query(pts)
    off = pts - target["tree"].data[idx]
    normal = np.abs((off * target["normals"][idx]).sum(axis=-1))
    tangential = np.sqrt(np.maximum((off ** 2).sum(axis=-1) - normal ** 2, 0))
    return np.sqrt(normal ** 2 + (TANGENT_WEIGHT * tangential) ** 2)


def _chamfer(a, b, rot, n):
    """Symmetric mean distance: b's query points (rotated) to a's surface and back."""
    bp = b["query"][:n] @ rot.T
    ap = a["query"][:n] @ rot                         # inverse of an orthogonal matrix
    return 0.5 * (_surface_dist(a, bp).mean() + _surface_dist(b, ap).mean())


def _icp(a, b, rot, iters=ICP_ITERS):
    """Refine an alignment of b onto a (rotation only: both clouds are centred).

    Keeps the handedness of `rot`, so a mirrored pose stays mirrored.
    """
    det = np.sign(np.linalg.det(rot))
    for _ in range(iters):
        bp = b["query"] @ rot.T
        _, idx = a["tree"].query(bp)
        target = a["tree"].data[idx]
        # Kabsch on (b_query -> target), solving within the same handedness as rot.
        h = b["query"].T @ target
        u, _, vt = np.linalg.svd(h)
        d = np.ones(3)
        d[2] = det * np.sign(np.linalg.det(vt.T @ u.T))
        rot = (vt.T * d) @ u.T
    return rot


def aligned_distance(a, b):
    """Best relative Chamfer distance over pose ambiguities -> (proper, mirrored).

    Poses: the 8 axis sign flips (4 proper rotations, 4 mirrors); for parts that are
    rotationally symmetric by inertia (round or hex), also turns about that axis.
    Coarse-to-fine: every pose scored with a few points in one batched lookup, then the
    best few refined with ICP and scored with all points.
    """
    axis = a["sym_axis"] if a["sym_axis"] == b["sym_axis"] else None
    steps = SYMMETRY_STEPS if axis is not None else 1
    if axis is None:
        flips = FLIPS
    else:
        # Turns about the symmetry axis already cover flipping the two other axes together,
        # so only the axial flip and the mirror remain.
        flips = []
        for ax_sign in (1, -1):
            for mirror in (1, -1):
                d = np.ones(3)
                d[axis] = ax_sign
                d[(axis + 1) % 3] = mirror * ax_sign
                flips.append(np.diag(d))
    rots, dets, meta = [], [], []
    for flip in flips:
        for k in range(steps):
            t = 2 * math.pi * k / steps
            rots.append(flip @ _turn(axis, t))
            dets.append(int(round(np.linalg.det(flip))))
            meta.append((flip, t))
    rots = np.array(rots)
    bq, aq = b["query"][:N_COARSE], a["query"][:N_COARSE]
    bp = np.einsum("pij,nj->pni", rots, bq).reshape(-1, 3)          # every pose at once
    ap = np.einsum("pji,nj->pni", rots, aq).reshape(-1, 3)
    da = _surface_dist(a, bp).reshape(len(rots), -1).mean(axis=1)
    db = _surface_dist(b, ap).reshape(len(rots), -1).mean(axis=1)
    coarse = 0.5 * (da + db)

    best = {1: math.inf, -1: math.inf}
    dets = np.array(dets)
    for det in (1, -1):
        idx = np.where(dets == det)[0]
        for i in idx[np.argsort(coarse[idx])[:REFINE_POSES]]:
            if axis is None:
                # General shape: the principal axes fix the pose; ICP removes small errors.
                value = _chamfer(a, b, _icp(a, b, rots[i]), N_QUERY)
            else:
                # Nearly round shapes (pins, hex heads) give ICP little to grip on, so search
                # the turn angle directly, narrowing the step each round.
                flip, t = meta[i]
                value = _chamfer(a, b, rots[i], N_QUERY)
                for step in ANGLE_REFINE_DEG:
                    for cand in (t - math.radians(step), t + math.radians(step)):
                        v = _chamfer(a, b, flip @ _turn(axis, cand), N_QUERY)
                        if v < value:
                            value, t = v, cand
            best[det] = min(best[det], value)
    return best[1] / a["rms"], best[-1] / a["rms"]


def score(rel_dist):
    return math.exp(-((rel_dist / SCORE_SCALE) ** 2))


def find_similar(anchor_id, descs):
    """Rank every solid by similarity to the anchor. descs: {solid_id: describe(...)}."""
    a = descs.get(anchor_id)
    if a is None:
        raise ValueError(f"Solid {anchor_id} has no volume or mesh to compare.")
    results = []
    checked: dict = {}                      # twin_key -> (score, mirrored) of the first copy checked
    for sid, b in descs.items():
        if b is None:
            continue
        if sid == anchor_id or b["shape"].IsPartner(a["shape"]) or b["twin_key"] == a["twin_key"]:
            results.append({"solid_id": sid, "score": 1.0, "mirrored": False})
            continue
        if b["twin_key"] not in checked:
            if descriptor_distance(a, b) > FILTER_MAX:
                checked[b["twin_key"]] = None
            else:
                proper, mirror = aligned_distance(a, b)
                mirrored = mirror < proper * MIRROR_MARGIN
                checked[b["twin_key"]] = (round(score(mirror if mirrored else proper), 4), bool(mirrored))
        hit = checked[b["twin_key"]]
        if hit is not None:
            results.append({"solid_id": sid, "score": hit[0], "mirrored": hit[1]})
    results.sort(key=lambda r: -r["score"])

    # Default cutoff: the biggest drop between consecutive scores above the floor.
    cut = len(results)
    best_gap = MIN_GAP
    for k in range(len(results) - 1):
        hi, lo = results[k]["score"], results[k + 1]["score"]
        if hi < GAP_FLOOR:
            break
        if hi - lo > best_gap:
            best_gap, cut = hi - lo, k + 1
    matches = results[:cut]
    if matches and matches[-1]["score"] < GAP_FLOOR:
        matches = [r for r in matches if r["score"] >= GAP_FLOOR]
    near = [r for r in results[len(matches):] if r["score"] >= 0.2][:6]
    return {"matches": matches, "near_misses": near, "ranked": results,
            "cutoff": round(matches[-1]["score"], 4) if matches else None}
