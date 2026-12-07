"""MCP server for the Claude Code backend: exposes the ops in the ops package as tools.

Thin and stateless. Claude Code starts this as its own child process, so it shares no memory
with the app; it loads no model. Each tool call is forwarded over HTTP to the app's tool
endpoint for one workspace (TOOLS_URL, authenticated with TOOLS_TOKEN, both set in this
process's environment by llm/claude_code.py), which runs the op on that workspace's model.
Tool names, descriptions and parameters still come from the op signatures here.
"""

import functools
import inspect
import json
import os
import urllib.error
import urllib.request

from mcp.server.mcpserver import MCPServer

import ops

TOOLS_URL = os.environ.get("TOOLS_URL", "")
TOOLS_TOKEN = os.environ.get("TOOLS_TOKEN", "")
TIMEOUT_S = 600                       # a thickness map of a large part can take minutes

mcp = MCPServer("step")


def forward(name: str, args: dict):
    """Run a tool in the app process; always answer with the real cause on failure."""
    if not TOOLS_URL:
        return {"error": "This tool server was started without TOOLS_URL; it cannot reach the app."}
    req = urllib.request.Request(
        f"{TOOLS_URL}/{name}", data=json.dumps(args).encode(), method="POST",
        headers={"Content-Type": "application/json", "X-Tool-Token": TOOLS_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        return {"error": f"{name} failed: the app answered {e.code}: {e.read()[:300].decode(errors='replace')}"}
    except OSError as e:
        return {"error": f"{name} failed: cannot reach the app ({type(e).__name__}: {e})"}


def _as_tool(fn):
    """Wrap op(model, **params) as tool(**params) with the same name, docs and parameters."""
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())[1:]           # drop `model`

    @functools.wraps(fn)
    def tool(**kwargs):
        return forward(fn.__name__, kwargs)

    tool.__signature__ = sig.replace(parameters=params)
    tool.__annotations__ = {k: v for k, v in fn.__annotations__.items() if k != "model"}
    return tool


for _name, _fn in ops.OPS.items():
    mcp.tool()(_as_tool(_fn))


if __name__ == "__main__":
    mcp.run()
