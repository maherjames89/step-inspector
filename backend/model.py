"""A loaded STEP model: geometry, stable IDs and lazily computed extras.

Everything that calls operations (the MCP server for Claude, the workflow runner, the web
server) goes through this class, so face/edge/solid IDs are identical everywhere.
"""

import json
from functools import cached_property
from pathlib import Path

import geometry as g

WORK = Path(__file__).resolve().parent / ".work"


class Model:
    def __init__(self, path: str, name: str | None = None):
        self.path = str(path)
        self.name = name or Path(path).name
        loaded = g.load_model(self.path)
        self.leaves = loaded["leaves"]
        self.shape = loaded["shape"]
        self.faces = g.face_map(self.shape)
        self.edges = g.edge_map(self.shape)
        self.solids, self.loose = g.structure(loaded, self.faces, self.edges)
        self.face_solid = {fid: s["id"] for s in self.solids for fid in s["faceIds"]}

    @cached_property
    def bbox(self):
        return g.bounding_box(self.shape)

    @cached_property
    def mesh(self):
        """Per-face tessellation, keyed by face ID (also what the viewer draws)."""
        return {f["id"]: f for f in g.tessellate(self.shape, self.faces, self.bbox)}

    @cached_property
    def shape_descriptors(self):
        """Per-solid similarity descriptors (see similarity.py); needs the mesh."""
        import similarity
        return {s["id"]: similarity.describe(s, self.mesh, self.faces) for s in self.solids}

    @cached_property
    def features(self):
        """Cylindrical features per solid, keyed 'feature:<solid>.<n>' (n is 1-based, stable)."""
        out = {}
        for s in self.solids:
            faces = [self.faces[i - 1] for i in s["faceIds"]]
            for n, feat in enumerate(g.cylindrical_features(faces), start=1):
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
        edge_id = {hash(e): i for i, e in enumerate(self.edges, start=1)}
        return {fid: [edge_id[hash(e)] for e in g._unique(f, g.TopAbs_EDGE) if hash(e) in edge_id]
                for fid, f in enumerate(self.faces, start=1)}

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


_current: dict = {}


def current() -> Model:
    """The model the user has loaded in the app (written by the web server to .work/)."""
    meta_path = WORK / "current.json"
    if not meta_path.exists():
        raise RuntimeError("No STEP file is loaded. Ask the user to drop one into the app.")
    meta = json.loads(meta_path.read_text())
    key = (meta["path"], meta["loaded_at"])
    if _current.get("key") != key:
        _current.clear()
        _current.update(key=key, model=Model(meta["path"], meta["name"]))
    return _current["model"]
