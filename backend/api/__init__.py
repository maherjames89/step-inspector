"""The HTTP layer: thin routers that check input, call services/, and turn results into JSON or
server-sent events. create_app wires one app around the registries it is given, so tests build
their own with temporary storage and no global state to patch."""

import secrets

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import config
from workspace import ModelRegistry, WorkspaceRegistry

from . import chat, files, tools, workflows, workspaces


def create_app(models: ModelRegistry | None = None, workspace_registry: WorkspaceRegistry | None = None,
               tool_token: str | None = None) -> FastAPI:
    app = FastAPI(title="Geometry Copilot")
    # What the server holds: each file parsed once, and one workspace (conversation, last run)
    # per upload, so browser tabs never share a conversation.
    models = models or ModelRegistry(config.MODELS_DIR)
    app.state.workspaces = workspace_registry or WorkspaceRegistry(models, config.MAX_WORKSPACES)
    # Shared secret for the tool endpoint, handed only to the MCP tool servers this process starts.
    app.state.tool_token = tool_token or secrets.token_urlsafe(32)

    @app.middleware("http")
    async def no_cache(request, call_next):
        # Local dev tool: always serve the latest frontend files.
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        return response

    for module in (workspaces, chat, workflows, tools, files):
        app.include_router(module.router)
    app.mount("/static", StaticFiles(directory=config.FRONTEND_DIR), name="static")
    app.mount("/samples", StaticFiles(directory=config.SAMPLES_DIR), name="samples")
    return app
