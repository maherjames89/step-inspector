"""Measure: centres, distances, sizes, angles and gaps between referenced primitives."""

import math

import numpy as np

import geometry as g

from .refs import (
    direction_of,
    distance_between,
    is_point,
    mass_props,
    plain,
    resolve,
    resolve_many,
)
from .registry import ToolError, op

MAX_PAIRS = 5000


# --------------------------------------------------------------------------- measure

def center_point(r):
    if r["kind"] in ("point", "feature"):
        return np.array(r["point"], dtype=float)
    c = mass_props(r["shape"], r["kind"]).CentreOfMass()
    return np.array([c.X(), c.Y(), c.Z()])


def _measure(a, b, mode):
    """One distance between two resolved items, in the given mode."""
    if mode == "center":
        pa, pb = center_point(a), center_point(b)
        return {"a": a["ref"], "b": b["ref"], "distance": g._r(float(np.linalg.norm(pa - pb))),
                "point_a": plain(pa), "point_b": plain(pb)}
    return distance_between(a, b)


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
    for r in resolve_many(model, refs):
        row = {"ref": r["ref"], "center": plain(center_point(r))}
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
        raise ToolError('mode must be "gap" or "center"')
    ra, rb = resolve_many(model, a), resolve_many(model, b)
    pairs = list(zip(ra, rb)) if pairwise else [(x, y) for x in ra for y in rb]
    if len(pairs) > MAX_PAIRS:
        raise ToolError(f"{len(pairs)} pairs is too many (max {MAX_PAIRS}); use nearest instead.")
    rows = [d for d in (_measure(x, y, mode) for x, y in pairs) if d]
    vals = [d["distance"] for d in rows]
    return {"mode": mode, "pairs": rows, "min": min(vals) if vals else None,
            "max": max(vals) if vals else None}


@op
def nearest(model, refs: list, among: list, mode: str = "center") -> list:
    """For each item in refs, the nearest other item in `among` and the distance (mm) to it.
    Items present in both lists are never paired with themselves. Typical use: spacing from
    each hole or part to its nearest neighbour (refs = among). Defaults to centre-to-centre.
    For holes and bosses (feature refs) each row also has `diameter` and `nearest_diameter`,
    so a spacing rule like "distance >= 4 x the larger diameter" needs no further lookups.
    """
    if mode not in ("gap", "center"):
        raise ToolError('mode must be "gap" or "center"')
    ra, rb = resolve_many(model, refs), resolve_many(model, among)
    out = []
    for x in ra:
        best = None
        for y in rb:
            if y["ref"] == x["ref"]:
                continue
            d = _measure(x, y, mode)
            if d and (best is None or d["distance"] < best["distance"]):
                best = d
        row = {"ref": x["ref"], "nearest": best["b"] if best else None,
               "distance": best["distance"] if best else None, "mode": mode}
        if "feature" in x:
            row["diameter"] = x["feature"].get("diameter")
            partner = next((y for y in rb if best and y["ref"] == best["b"]), None)
            row["nearest_diameter"] = partner["feature"].get("diameter") if partner and "feature" in partner else None
        out.append(row)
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
    for r in resolve_many(model, refs):
        k = r["kind"]
        if k == "solid":
            bb = g.bounding_box(r["shape"])
            dims = [g._r(h - l) for l, h in zip(bb["min"], bb["max"])]
            row = {"volume": g._r(mass_props(r["shape"], "solid").Mass()), "area": g._r(g.area(r["shape"])),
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
    da, db = direction_of(model, resolve(model, a)), direction_of(model, resolve(model, b))
    cos = float(np.clip(np.dot(da, db) / (np.linalg.norm(da) * np.linalg.norm(db)), -1, 1))
    deg = math.degrees(math.acos(cos))
    return {"a": a, "b": b, "angle": g._r(deg, 2), "acute": g._r(min(deg, 180 - deg), 2)}


def axis_vector(model, direction):
    """A unit direction from "x"/"y"/"z", a 3-vector, or a ref with a direction."""
    if direction is None or direction == "":
        return None
    if isinstance(direction, str) and direction.lower() in ("x", "y", "z"):
        v = np.zeros(3)
        v["xyz".index(direction.lower())] = 1.0
        return v
    if is_point(direction):
        v = np.asarray(direction, dtype=float)
    else:
        v = direction_of(model, resolve(model, direction))
    return v / np.linalg.norm(v)


def principal_axis(points):
    """Unit direction of best fit through points (first principal axis)."""
    c = points - points.mean(axis=0)
    _, _, vt = np.linalg.svd(c, full_matrices=False)
    return vt[0]


@op
def gaps(model, refs: list) -> dict:
    """Spacing between neighbours along a row: orders the items along their best-fit line and
    returns the true centre-to-centre distance of each neighbouring pair (with both diameters
    for holes, so "distance / max(diameter_a, diameter_b)" gives pitch in D), plus min, max
    and mean. Typical use: pitch of each row from group_by_line (refs = a row's members)."""
    items = resolve_many(model, refs)
    if len(items) < 2:
        return {"count": len(items), "pairs": [], "min": None, "max": None, "mean": None,
                "notes": ["fewer than 2 items: no gaps"]}
    pts = np.array([center_point(r) for r in items])
    d = principal_axis(pts)
    order = sorted(range(len(items)), key=lambda k: float(np.dot(pts[k], d)))
    pairs = []
    for k1, k2 in zip(order, order[1:]):
        row = {"a": items[k1]["ref"], "b": items[k2]["ref"],
               "distance": g._r(float(np.linalg.norm(pts[k2] - pts[k1])))}
        for key, k in (("diameter_a", k1), ("diameter_b", k2)):
            if "feature" in items[k]:
                row[key] = items[k]["feature"]["diameter"]
        pairs.append(row)
    vals = [p["distance"] for p in pairs]
    return {"count": len(items), "pairs": pairs, "min": min(vals), "max": max(vals),
            "mean": g._r(sum(vals) / len(vals)), "direction": plain(d)}


