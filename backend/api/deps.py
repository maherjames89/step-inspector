"""Shared request plumbing: workspace lookup, the busy check, SSE framing."""

import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from model import Model
from workspace import Workspace, WorkspaceRegistry


def registry(request: Request) -> WorkspaceRegistry:
    return request.app.state.workspaces


def get_workspace(ws_id: str, request: Request) -> Workspace:
    try:
        return registry(request).get(ws_id)
    except KeyError:
        raise HTTPException(404, "This session has expired (the server restarted or it was "
                                 "idle too long). Drop the file in again.")


def get_model(request: Request, ws: Workspace = Depends(get_workspace)) -> Model:
    return registry(request).model(ws)


def not_busy(ws: Workspace) -> None:
    if ws.lock.locked():
        raise HTTPException(409, "Still working on the previous request in this tab.")


def parse_ids(text: str) -> list[int]:
    """"3,27" -> [3, 27] (anything else is ignored)."""
    return [int(x) for x in text.split(",") if x.strip().isdigit()]


async def _sse(events):
    async for ev in events:
        yield f"data: {json.dumps(ev)}\n\n"


def event_stream(events) -> StreamingResponse:
    """Server-sent events, one `data:` line per event dict."""
    return StreamingResponse(_sse(events), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})
