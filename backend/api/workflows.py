"""Saved workflows: list them, and run one (no model in the loop) on a workspace."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import workflows
from services import workflow_runner
from workspace import Workspace

from .deps import event_stream, get_workspace, not_busy, registry

router = APIRouter()


class WorkflowRunIn(BaseModel):
    name: str
    inputs: dict = {}
    solids: list[int] = []


@router.get("/api/workflows")
def list_workflows():
    return workflows.list_all()


@router.post("/api/workspaces/{ws_id}/workflows/run")
async def run_workflow(body: WorkflowRunIn, request: Request, ws: Workspace = Depends(get_workspace)):
    not_busy(ws)
    try:
        wf, values, used, missing = workflow_runner.prepare(body.name, body.inputs, body.solids)
    except KeyError as e:
        raise HTTPException(404, str(e))
    if missing:
        # Nothing is assumed: the browser shows a form for these and runs again.
        return JSONResponse({"missing": missing, "workflow": wf}, status_code=422)
    return event_stream(workflow_runner.run(ws, registry(request).model(ws), wf, values, used))
