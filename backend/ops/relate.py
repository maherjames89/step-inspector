"""Relate: how primitives sit relative to each other (rows along a line, touching parts)."""

import math

import numpy as np

from kernel import query

from .measure import axis_vector, center_point, principal_axis
from .refs import distance_between, plain, resolve, resolve_many, rnd
from .registry import ToolError, op


@op
def group_by_line(model, refs: list, tolerance: float = 1.0, direction: str | list | None = None,
                  min_count: int = 2) -> dict:
    """Group items (usually holes, by their centres) into straight rows, in any orientation.
    Longest rows are found first, so on a grid the full rows win over columns and diagonals;
    pass direction ("x", "y", "z", a vector, or a straight edge / face / feature ref) to only
    accept rows parallel to it (e.g. along a plate's long edge). tolerance: how far (mm) a
    centre may sit off the row's line. Each row lists its members ordered along it, its
    direction and length; items in no row of at least min_count go to "unassigned"."""
    items = resolve_many(model, refs)
    pts = np.array([center_point(r) for r in items]) if items else np.zeros((0, 3))
    want = axis_vector(model, direction)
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
        d = principal_axis(mp) if len(members) > 2 else d
        if want is not None and np.dot(d, want) < 0:
            d = -d
        elif want is None and d[np.argmax(np.abs(d))] < 0:     # consistent sign: largest comp +
            d = -d
        order = sorted(members, key=lambda k: float(np.dot(pts[k], d)))
        proj = [float(np.dot(pts[k], d)) for k in order]
        rows.append({"row": len(rows) + 1, "count": len(order), "direction": plain(d),
                     "members": [items[k]["ref"] for k in order],
                     "length": rnd(proj[-1] - proj[0]),
                     "center": plain(pts[order].mean(axis=0))})
        remaining = [k for k in remaining if k not in set(members)]
    sizes = sorted({r["count"] for r in rows}, reverse=True)
    return {"rows": rows, "count": len(rows), "unassigned": [items[k]["ref"] for k in remaining],
            "notes": [f"{len(rows)} rows ({', '.join(str(x) for x in sizes)} items), "
                      f"{len(remaining)} unassigned"]}


# --------------------------------------------------------------------------- relate

@op
def touching(model, ref: str, tolerance: float = 0.05) -> list:
    """Solids that touch or pass through the given solid (closest gap <= tolerance mm), with
    the gap. Typical use: which parts a fastener goes through, or what a bracket attaches to."""
    r = resolve(model, ref)
    if r["kind"] != "solid":
        raise ToolError("touching needs a solid reference.")
    bb = query.bounding_box(r["shape"])
    lo, hi = np.array(bb["min"]) - tolerance, np.array(bb["max"]) + tolerance
    out = []
    for s in model.solids:
        if f"solid:{s['id']}" == r["ref"]:
            continue
        sb = query.bounding_box(s["shape"])
        if np.any(np.array(sb["min"]) > hi) or np.any(np.array(sb["max"]) < lo):
            continue
        d = distance_between(r, {"ref": f"solid:{s['id']}", "shape": s["shape"]})
        if d and d["distance"] <= tolerance:
            out.append({"ref": f"solid:{s['id']}", "name": s["name"], "gap": d["distance"]})
    return out


