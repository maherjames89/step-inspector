"""Opening a file into a workspace, and describing what the user selected in the viewer."""

import asyncio

from kernel import mesh as kmesh
from kernel import query
from model import Model
from workspace import ModelRegistry, Workspace, WorkspaceRegistry


async def open_file(models: ModelRegistry, workspaces: WorkspaceRegistry, data: bytes,
                    name: str) -> tuple[Workspace, Model]:
    """Parse (once per distinct file) and start a new workspace on it. Raises ValueError for a
    file Open Cascade cannot read."""
    # Parsing and meshing take seconds on big assemblies: keep the server responsive.
    model_id = await asyncio.to_thread(models.load, data, name)
    return workspaces.create(model_id, name), models.get(model_id)


def scene(ws: Workspace, model: Model) -> dict:
    """Everything the browser draws for a new workspace: mesh, edges and the model tree."""
    return {
        "workspaceId": ws.id,
        "name": ws.name,
        "bbox": model.bbox,
        "solidCount": len(model.solids),
        "faceCount": len(model.faces),
        "solids": [{k: v for k, v in s.items() if k != "shape"} for s in model.solids],
        "loose": model.loose,
        "faceTypes": [query.surface_type(f) for f in model.faces],
        "faces": list(model.mesh.values()),
        "edges": kmesh.edge_polylines(model.edges, model.bbox),
    }


def face_details(model: Model, ids: list[int]) -> list[dict]:
    return [query.face_info(i, model.faces[i - 1]) for i in ids if 1 <= i <= len(model.faces)]


def edge_details(model: Model, ids: list[int]) -> list[dict]:
    return [query.edge_info(i, model.edges[i - 1]) for i in ids if 1 <= i <= len(model.edges)]


def solid_details(model: Model, ids: list[int]) -> list[dict]:
    out = []
    for i in ids:
        if 1 <= i <= len(model.solids):
            s = model.solids[i - 1]
            bb = query.bounding_box(s["shape"])
            out.append({"solid_id": i, "name": s["name"], "assembly": "/".join(s["path"]),
                        "faces": len(s["faceIds"]),
                        "volume_mm3": round(query.volume_props(s["shape"])[0], 3),
                        "size_xyz": [round(h - l, 3) for l, h in zip(bb["min"], bb["max"])]})
    return out
