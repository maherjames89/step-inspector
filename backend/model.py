"""A loaded STEP model: geometry, stable IDs and lazily computed extras.

The server parses each file once (workspace.ModelRegistry) and every caller of the ops (chat
tools, the workflow runner, the viewer endpoints) uses that one instance, so face/edge/solid
IDs are identical everywhere.
"""

from functools import cached_property
from pathlib import Path

from kernel import features as kfeatures
from kernel import load, query, topology
from kernel import mesh as kmesh
import similarity


class Model:
    def __init__(self, path: str, name: str | None = None):
        self.path = str(path)
        self.name = name or Path(path).name
        loaded = load.load_step(self.path)
        self.leaves = loaded["leaves"]
        self.shape = loaded["shape"]
        self.faces = topology.faces(self.shape)
        self.edges = topology.edges(self.shape)
        self.solids, self.loose = topology.structure(loaded, self.faces, self.edges)
        self.face_solid = {fid: s["id"] for s in self.solids for fid in s["faceIds"]}

    @cached_property
    def bbox(self):
        return query.bounding_box(self.shape)

    @cached_property
    def fingerprint(self) -> str:
        """Hash of the face/edge/solid ID order (see kernel.topology.fingerprint)."""
        return topology.fingerprint(self.faces, self.edges, self.solids)

    @cached_property
    def analysis_mesh(self):
        """Per-face triangles {face ID: (points N x 3, triangles M x 3)}, unrounded numpy, wound
        outward. For thickness and similarity."""
        return kmesh.triangulate(self.shape, self.faces, self.bbox)

    @cached_property
    def mesh(self):
        """The viewer mesh: the analysis mesh rounded into flat lists, keyed by face ID."""
        return kmesh.viewer_mesh(self.analysis_mesh)

    @cached_property
    def shape_descriptors(self):
        """Per-solid similarity descriptors (see similarity.py); needs the mesh."""
        return {s["id"]: similarity.describe(s, self.analysis_mesh, self.faces) for s in self.solids}

    @cached_property
    def features(self):
        """Cylindrical features per solid, keyed 'feature:<solid>.<n>' (n is 1-based, stable)."""
        out = {}
        for s in self.solids:
            faces = [self.faces[i - 1] for i in s["faceIds"]]
            for n, feat in enumerate(kfeatures.cylindrical_features(faces), start=1):
                # cylindrical_features numbers faces within the list it was given; map back.
                feat["face_ids"] = [s["faceIds"][i - 1] for i in feat["face_ids"]]
                feat["solid_id"] = s["id"]
                feat["ref"] = f"feature:{s['id']}.{n}"
                feat.pop("feature_id", None)
                out[feat["ref"]] = feat
        return out

    @cached_property
    def face_edges(self):
        """Face ID -> edge IDs on its boundary."""
        return topology.face_edge_ids(self.faces, self.edges)

    @cached_property
    def edge_faces(self):
        """Edge ID -> face IDs that share it (adjacency)."""
        out: dict = {}
        for fid, eids in self.face_edges.items():
            for e in eids:
                out.setdefault(e, []).append(fid)
        return out

    def solid(self, solid_id: int) -> dict:
        if not 1 <= solid_id <= len(self.solids):
            raise ValueError(f"Unknown solid {solid_id}; valid ids are 1..{len(self.solids)}.")
        return self.solids[solid_id - 1]
