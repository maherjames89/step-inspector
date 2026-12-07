"""Registries for what the server holds in memory: parsed models and user workspaces.

Two keys on purpose:
  - a parsed Model is keyed by the SHA-256 of the file's bytes, so the same file opened in two
    tabs is parsed and meshed once;
  - a Workspace is keyed by its own random ID, so two tabs get separate conversations even on
    the same file.

Everything outside the server process (the Claude CLI's MCP tool server) refers to a workspace
by its ID, never by a file on disk or a memory address.
"""

import asyncio
import hashlib
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import llm
from model import Model


class ModelRegistry:
    """Parse each STEP file once. Files are kept under `store_dir` by content hash."""

    def __init__(self, store_dir: Path):
        self.store_dir = store_dir
        self._models: dict[str, Model] = {}

    def load(self, data: bytes, name: str) -> str:
        """Parse `data` unless the same bytes are already loaded; returns the model ID.
        Raises ValueError for a file Open Cascade cannot read. Blocking: call it in a thread."""
        model_id = hashlib.sha256(data).hexdigest()[:16]
        if model_id in self._models:
            return model_id
        self.store_dir.mkdir(parents=True, exist_ok=True)
        path = self.store_dir / f"{model_id}.step"
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        try:
            model = Model(str(tmp), name)
            model.mesh                                  # the viewer needs it right away
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        tmp.replace(path)
        model.path = str(path)
        self._models[model_id] = model
        return model_id

    def get(self, model_id: str) -> Model:
        return self._models[model_id]

    def drop_unused(self, in_use: set[str]) -> None:
        for model_id in set(self._models) - in_use:
            del self._models[model_id]
            (self.store_dir / f"{model_id}.step").unlink(missing_ok=True)


@dataclass
class Workspace:
    """One browser tab's session: which model it looks at and its chat state."""
    id: str
    model_id: str
    name: str
    conversation: llm.Conversation | None = None
    last_workflow: dict | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)   # one chat turn or run at a time
    last_used: float = field(default_factory=time.time)


class WorkspaceRegistry:
    """Workspaces by ID. Keeps at most `max_workspaces`, dropping the least recently used
    (and any model no workspace still refers to)."""

    def __init__(self, models: ModelRegistry, max_workspaces: int = 20):
        self.models = models
        self.max_workspaces = max_workspaces
        self._workspaces: OrderedDict[str, Workspace] = OrderedDict()

    def create(self, model_id: str, name: str) -> Workspace:
        ws = Workspace(id=secrets.token_urlsafe(12), model_id=model_id, name=name)
        self._workspaces[ws.id] = ws
        while len(self._workspaces) > self.max_workspaces:
            self._workspaces.popitem(last=False)
        self.models.drop_unused({w.model_id for w in self._workspaces.values()})
        return ws

    def get(self, ws_id: str) -> Workspace:
        """Raises KeyError for an unknown or expired workspace."""
        ws = self._workspaces[ws_id]
        self._workspaces.move_to_end(ws_id)
        ws.last_used = time.time()
        return ws

    def model(self, ws: Workspace) -> Model:
        return self.models.get(ws.model_id)
