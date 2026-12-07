"""The chat endpoint: one turn per request, streamed as server-sent events."""

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from services import chat
from toolbox import Remote, Toolbox, ToolContext
from workspace import Workspace

from .deps import event_stream, get_workspace, not_busy, registry

router = APIRouter()


class ChatIn(BaseModel):
    message: str
    selection: list[int] = []      # face IDs selected individually
    solids: list[int] = []         # solid IDs selected as whole parts


def _toolbox(ws: Workspace, request: Request) -> Toolbox:
    """The tools for one workspace: in-process, plus the HTTP door for out-of-process agents."""
    url = f"http://127.0.0.1:{request.url.port}/api/workspaces/{ws.id}/tools"
    model = registry(request).model(ws)
    return Toolbox(ToolContext(model, ws.id), Remote(url, request.app.state.tool_token))


@router.post("/api/workspaces/{ws_id}/chat")
async def chat_turn(body: ChatIn, request: Request, ws: Workspace = Depends(get_workspace)):
    not_busy(ws)
    model = registry(request).model(ws)
    message = chat.compose_message(ws, model, body.message, body.selection, body.solids)
    return event_stream(chat.run_turn(ws, message, _toolbox(ws, request)))
