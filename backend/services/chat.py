"""One chat turn: what the model is told, and the events it streams back."""

import json

import config
import llm
from model import Model
from toolbox import Toolbox
from workspace import Workspace

from . import scene

SYSTEM_PROMPT = config.prompt("system")


def compose_message(ws: Workspace, model: Model, message: str, faces: list[int],
                    solids: list[int]) -> str:
    """The user's message plus the context it refers to: the last workflow run (used once) and
    what is selected in the viewer, so "this" and "why?" make sense to the model."""
    # The last workflow run rides along with the next message (once), so the main model can
    # explain or change it. The summary call itself ran separately and never saw this chat.
    last, ws.last_workflow = ws.last_workflow, None
    if last:
        message = (f"[Last workflow run, shown to the user just before this message: "
                   f"{json.dumps(last)}. If the user asks to change or fix the workflow, work from "
                   f"this definition and log, then save the new version only after they approve it.]"
                   f"\n\n{message}")
    if solids:
        message = (f"[Solids selected in the viewer: {json.dumps(scene.solid_details(model, solids))}. "
                   f"They are solid_ids in the same numbering the tools use.]\n\n{message}")
    if faces:
        message = (f"[Faces selected in the viewer: {json.dumps(scene.face_details(model, faces))}. "
                   f"They are face_ids in the same numbering the tools use.]\n\n{message}")
    return message


def _conversation(ws: Workspace, backend: llm.LLMBackend) -> llm.Conversation:
    """The chat's memory, kept by whichever backend is serving the chat (a new one if the
    backend changed)."""
    if ws.conversation is None or ws.conversation.backend != backend.name:
        ws.conversation = backend.conversation()
    return ws.conversation


async def run_turn(ws: Workspace, message: str, tools: Toolbox):
    """Stream one chat turn: the model, with the workspace's tools, continuing its conversation.
    Holds the workspace lock, so a tab runs one turn or workflow at a time."""
    async with ws.lock:
        backend = llm.get_backend(llm.CHAT)
        async for ev in backend.run_turn(message, _conversation(ws, backend), tools=tools,
                                         system_prompt=SYSTEM_PROMPT,
                                         max_tool_calls=config.MAX_TOOL_CALLS):
            yield ev
