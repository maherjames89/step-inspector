"""Select: find faces, edges, cylindrical features, adjacent faces and similar parts.
Selectors return refs so their outputs chain into other ops.
"""

from OCP.BRepTools import BRepTools

import geometry as g
import similarity

from .refs import base_name, resolve, resolve_many
from .registry import ToolError, op

# --------------------------------------------------------------------------- similarity

@op
def find_similar(model, solid_id: int, min_score: float | None = None) -> dict:
    """Find solids that look like the anchor solid: same shape regardless of position,
    rotation or uniform size (holes and small details barely count). Use it whenever the
    user points at a part and says "like this", "similar", "all of these", or names a
    kind of part they have selected. Works from geometry only, never from names.

    Returns match_ids (and match_refs, "solid:N", for other tools) ranked by score (1 = identical shape), the default cutoff (placed at the
    biggest drop in score), and near_misses just below it. Mirror images are listed separately.
    Pass min_score to widen or narrow the group when the user says "include those too" or
    "only exact copies" (0.9+ means near-identical). The viewer already highlights the matches
    and, in a lighter shade, the near misses, so don't offer to highlight them again.
    Names in the result are only for describing the group to the user."""
    try:
        res = similarity.find_similar(solid_id, model.shape_descriptors)
    except ValueError as e:
        raise ToolError(str(e)) from e
    if min_score is not None:
        pool = res["ranked"]
        matches = [r for r in pool if r["score"] >= min_score]
        near = [r for r in pool if min_score > r["score"] >= 0.2][:6]
    else:
        matches, near = res["matches"], res["near_misses"]
    by_id = {s["id"]: s for s in model.solids}
    counts: dict = {}
    for r in matches:
        b = base_name(by_id[r["solid_id"]]["name"])
        counts[b] = counts.get(b, 0) + 1
    scores = [r["score"] for r in matches]
    return {
        "anchor": {"solid_id": solid_id, "name": by_id[solid_id]["name"]},
        "count": len(matches),
        "match_ids": [r["solid_id"] for r in matches],
        "match_refs": [f"solid:{r['solid_id']}" for r in matches],
        "score_range": [min(scores), max(scores)] if scores else None,
        "mirrored_ids": [r["solid_id"] for r in matches if r["mirrored"]],
        "names_in_group": counts,
        "near_misses": [{"solid_id": r["solid_id"], "ref": f"solid:{r['solid_id']}",
                         "name": by_id[r["solid_id"]]["name"], "score": r["score"]} for r in near],
        "cutoff_used": min_score if min_score is not None else res["cutoff"],
    }


# --------------------------------------------------------------------------- select

@op
def get_faces(model, of: str = "model", surface_type: str = "", limit: int = 200) -> list:
    """Faces of a solid (of="solid:12") or of the whole model (of="model"), each with its ref,
    surface type, area (mm2), and the normal (planes) or diameter and axis (cylinders).
    Optionally filter by surface_type (plane, cylinder, cone, sphere, torus, bspline...)."""
    ids = range(1, len(model.faces) + 1) if of == "model" else resolve(model, of)["face_ids"]
    out = []
    for i in ids:
        info = g.face_info(i, model.faces[i - 1])
        if surface_type and info["type"] != surface_type.lower():
            continue
        info["ref"] = f"face:{i}"
        del info["face_id"]
        out.append(info)
    return out[:limit]


@op
def get_edges(model, of: list, boundary: str = "all", limit: int = 500) -> list:
    """Edges of one or more faces or solids (their union, no duplicates), each with its ref,
    curve type (line, circle, bspline...), length (mm) and, for circles, diameter. For faces,
    boundary="outer" returns only their outlines, leaving out the edges of holes inside them
    (useful for edge-margin measurements)."""
    edge_id = None
    ids: list = []
    for r in resolve_many(model, of):
        if boundary == "outer":
            if r["kind"] != "face":
                raise ToolError(f'boundary="outer" needs face references, got {r["ref"]}.')
            if edge_id is None:
                edge_id = {hash(e): i for i, e in enumerate(model.edges, start=1)}
            wire = BRepTools.OuterWire_s(r["shape"])
            new = [edge_id[hash(e)] for e in g._unique(wire, g.TopAbs_EDGE) if hash(e) in edge_id]
        elif r["kind"] == "face":
            new = model.face_edges[int(r["ref"].split(":")[1])]
        elif r["kind"] == "solid":
            new = model.solid(int(r["ref"].split(":")[1]))["edgeIds"]
        else:
            raise ToolError(f"get_edges needs face or solid references, got {r['ref']}.")
        ids.extend(i for i in new if i not in ids)
    out = []
    for i in ids[:limit]:
        info = g.edge_info(i, model.edges[i - 1])
        info["ref"] = f"edge:{i}"
        del info["edge_id"]
        out.append(info)
    return out


@op
def get_features(model, of: str, kind: str = "") -> list:
    """Cylindrical features of a solid (of="solid:12"): holes (concave, 360 deg), bosses or pins
    (convex, 360 deg), and partial arcs (concave_arc / convex_arc: fillets, bends, or holes
    breaking out through a wall). Each has a ref ("feature:12.3"), kind, diameter, length along
    its axis, center, axis, arc_degrees and face refs. Filter with kind="hole" etc.
    A feature passed to distance/nearest/center is measured by its axis."""
    r = resolve(model, of)
    if r["kind"] != "solid":
        raise ToolError("get_features needs a solid reference.")
    sid = int(r["ref"].split(":")[1])
    out = []
    for f in model.features.values():
        if f["solid_id"] == sid and (not kind or f["kind"] == kind):
            out.append({"ref": f["ref"], "kind": f["kind"], "diameter": f["diameter"],
                        "length": f["length"], "center": f["center"], "axis": f["axis"],
                        "arc_degrees": f["arc_degrees"],
                        "face_refs": [f"face:{i}" for i in f["face_ids"]]})
    return out


@op
def adjacent(model, ref: str, surface_type: str = "") -> list:
    """Faces that share an edge with a face or feature (for a feature: the faces around it,
    such as the plate faces a hole goes through, not a blind hole's own bottom). For an edge:
    the faces on either side.
    Optionally keep only one surface_type (e.g. "plane")."""
    r = resolve(model, ref)
    if r["kind"] == "edge":
        ids = model.edge_faces.get(int(r["ref"].split(":")[1]), [])
    elif r["kind"] in ("face", "feature"):
        own = set(r["face_ids"])
        ids = sorted({f for fid in own for e in model.face_edges[fid]
                      for f in model.edge_faces.get(e, []) if f not in own})
        if r["kind"] == "feature":
            # A blind hole's flat bottom is bounded entirely by the hole: it is part of the
            # hole, not a face it goes through (measuring edge distance to it measured the hole
            # against itself).
            own_edges = {e for fid in own for e in model.face_edges[fid]}
            ids = [f for f in ids if not set(model.face_edges[f]) <= own_edges]
    else:
        raise ToolError("adjacent needs a face, feature or edge reference.")
    rows = [{"ref": f"face:{i}", "type": g.surface_type(model.faces[i - 1])} for i in ids]
    return [x for x in rows if not surface_type or x["type"] == surface_type.lower()]


