"""The tool endpoint, for agents running outside this process (the MCP server Claude Code
starts). Loopback callers with this process's token only."""

import asyncio
import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from model import Model
from toolbox import ToolContext, call_tool

from .deps import get_model

router = APIRouter()


def local_tool_caller(request: Request) -> None:
    """Only the MCP tool servers this process started: loopback and the per-process token.
    Checked before the workspace is looked up, so outsiders learn nothing about workspaces."""
    if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(403, "Local callers only.")
    if not secrets.compare_digest(request.headers.get("X-Tool-Token", ""), request.app.state.tool_token):
        raise HTTPException(403, "Bad tool token.")


@router.post("/api/workspaces/{ws_id}/tools/{name}", dependencies=[Depends(local_tool_caller)])
async def run_tool(ws_id: str, name: str, request: Request, model: Model = Depends(get_model)):
    args = await request.json()
    text = await asyncio.to_thread(call_tool, ToolContext(model, ws_id), name, args)
    return JSONResponse(content=json.loads(text))
