"""Opening a file and asking about the faces / edges the user picked."""

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile

import config
from model import Model
from services import scene

from .deps import get_model, parse_ids

router = APIRouter(prefix="/api/workspaces")


@router.post("")
async def upload(file: UploadFile, request: Request):
    """Load a STEP file into a new workspace; returns its ID plus the mesh and tree to draw."""
    if not file.filename.lower().endswith((".step", ".stp")):
        raise HTTPException(400, "Please upload a .step or .stp file")
    data = await file.read()
    if len(data) > config.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"The file is larger than {config.MAX_UPLOAD_MB} MB.")
    workspaces = request.app.state.workspaces
    try:
        ws, model = await scene.open_file(workspaces.models, workspaces, data, file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return scene.scene(ws, model)


@router.get("/{ws_id}/faces")
def face_details(ids: str, model: Model = Depends(get_model)):
    """Details for faces the user selected in the viewer, e.g. .../faces?ids=3,27"""
    return scene.face_details(model, parse_ids(ids))


@router.get("/{ws_id}/edges")
def edge_details(ids: str, model: Model = Depends(get_model)):
    return scene.edge_details(model, parse_ids(ids))
