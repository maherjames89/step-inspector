"""MCP server exposing the operations in ops.py to Claude as tools.

Thin layer only: every tool is generated from an op, with the model argument filled in from
the model the user has loaded in the app (model.current()). Add or change behaviour in ops.py.
"""

import functools
import inspect

from mcp.server.mcpserver import MCPServer

import model as model_mod
import ops

mcp = MCPServer("step")


def _as_tool(fn):
    """Wrap op(model, **params) as tool(**params) with the same name, docs and parameters."""
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())[1:]           # drop `model`

    @functools.wraps(fn)
    def tool(**kwargs):
        # Always answer with the real cause; a bare "Error executing tool" sends Claude probing.
        try:
            return fn(model_mod.current(), **kwargs)
        except Exception as e:
            return {"error": f"{fn.__name__} failed: {type(e).__name__}: {e}"}

    tool.__signature__ = sig.replace(parameters=params)
    tool.__annotations__ = {k: v for k, v in fn.__annotations__.items() if k != "model"}
    return tool


for _name, _fn in ops.OPS.items():
    mcp.tool()(_as_tool(_fn))


if __name__ == "__main__":
    mcp.run()
