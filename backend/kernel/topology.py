"""Sub-shapes and the ID order every layer relies on.

Face, edge and solid IDs are 1-based positions in faces() / edges() / solids() order over the
loaded compound. The viewer mesh, the model tree and every tool use these IDs, so this order
must never change between loads; fingerprint() lets tests and callers check that it did not.

Deduplication uses hash(): in OCP 8 a shape's hash covers its TShape and Location but not its
orientation, the same identity TopoDS_Shape.IsSame() tests (checked: identical results on the
generated parts), so a face met twice with opposite orientations counts once.
"""

import hashlib

from OCP.BRep import BRep_Tool
from OCP.BRepTools import BRepTools
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

from . import query

_KINDS = {"face": TopAbs_FACE, "edge": TopAbs_EDGE, "solid": TopAbs_SOLID}


def unique(shape, kind: str) -> list:
    """Unique sub-shapes of a kind ("face", "edge", "solid"), in stable explorer order."""
    seen, out = set(), []
    exp = TopExp_Explorer(shape, _KINDS[kind])
    while exp.More():
        s = exp.Current()
        if hash(s) not in seen:
            seen.add(hash(s))
            out.append(s)
        exp.Next()
    return out


def faces(shape) -> list:
    """faces[i] has face ID i + 1."""
    return [TopoDS.Face(f) for f in unique(shape, "face")]


def edges(shape) -> list:
    """edges[i] has edge ID i + 1 (degenerate edges, e.g. a cone's apex, are skipped)."""
    return [TopoDS.Edge(e) for e in unique(shape, "edge") if not BRep_Tool.Degenerated_s(TopoDS.Edge(e))]


def solids(shape) -> list:
    return unique(shape, "solid")


def id_index(shapes) -> dict:
    """Lookup from a sub-shape to its 1-based ID within `shapes`."""
    return {hash(s): i for i, s in enumerate(shapes, start=1)}


def ids_in(shape, kind: str, index: dict) -> list:
    """IDs (from id_index) of the `kind` sub-shapes of `shape` that the index knows."""
    return [index[hash(s)] for s in unique(shape, kind) if hash(s) in index]


def outer_wire_edge_ids(face, edge_index: dict) -> list:
    """Edge IDs on a face's outline, leaving out the edges of holes inside it."""
    return ids_in(BRepTools.OuterWire_s(face), "edge", edge_index)


def face_edge_ids(face_list, edge_list) -> dict:
    """Face ID -> edge IDs on its boundary."""
    index = id_index(edge_list)
    return {fid: ids_in(f, "edge", index) for fid, f in enumerate(face_list, start=1)}


def structure(loaded: dict, face_list, edge_list):
    """Solids with names and their face/edge IDs, plus loose faces/edges not in any solid."""
    face_index, edge_index = id_index(face_list), id_index(edge_list)
    out, used_faces, used_edges = [], set(), set()
    for leaf in loaded["leaves"]:
        leaf_solids = solids(leaf["shape"])
        for k, solid in enumerate(leaf_solids, start=1):
            f_ids = ids_in(solid, "face", face_index)
            e_ids = ids_in(solid, "edge", edge_index)
            used_faces.update(f_ids)
            used_edges.update(e_ids)
            name = leaf["name"] or "Solid"
            if len(leaf_solids) > 1:
                name = f"{name} #{k}"
            out.append({"id": len(out) + 1, "name": name, "path": leaf["path"], "pathKeys": leaf["pathKeys"],
                        "faceIds": f_ids, "edgeIds": e_ids, "shape": solid})
    # Edges bounding loose faces belong with those faces, not with free edges.
    loose_faces = [i for i in range(1, len(face_list) + 1) if i not in used_faces]
    for i in loose_faces:
        used_edges.update(ids_in(face_list[i - 1], "edge", edge_index))
    loose_edges = [i for i in range(1, len(edge_list) + 1) if i not in used_edges]
    return out, {"faceIds": loose_faces, "edgeIds": loose_edges}


def fingerprint(face_list, edge_list, solid_list) -> str:
    """A short hash of the ID order: counts, then each face's surface type and area in ID order.
    Two loads that number faces differently get different fingerprints."""
    h = hashlib.sha256(f"{len(solid_list)}/{len(face_list)}/{len(edge_list)}".encode())
    for f in face_list:
        h.update(f"|{query.surface_type(f)}:{query.area(f):.2f}".encode())
    return h.hexdigest()[:16]
