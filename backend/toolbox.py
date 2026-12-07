"""The geometry tools as the LLM layer sees them: specs plus a way to call one.

A Toolbox is bound to one workspace's model through a ToolContext. It implements the LLM
layer's ToolHost interface (llm/base.py), so backends never import ops or know where the model
lives:
  - in-process backends (the Anthropic API) call `toolbox.call(name, args)`;
  - out-of-process ones (Claude Code's MCP subprocess) get `toolbox.remote`, the URL and token
    of the server's tool endpoint, which runs the same `call` in the server process.

Specs are built once and sorted by name, so the tool list is byte-identical on every request
(it is the start of the prompt; any change would break prompt caching).
"""

import inspect
import json
from dataclasses import dataclass
from functools import cache

from pydantic import create_model

import ops
from model import Model


@dataclass(frozen=True)
class ToolContext:
    """What a tool runs against. Step 3 of the rearchitecture passes this to ops directly."""
    model: Model
    workspace_id: str


@dataclass(frozen=True)
class Remote:
    url: str        # POST {url}/{tool name} with the arguments as JSON
    token: str      # sent as the X-Tool-Token header


def _input_schema(fn) -> dict:
    """JSON schema of fn's parameters, without the leading `model` argument."""
    fields = {}
    for p in list(inspect.signature(fn).parameters.values())[1:]:
        ann = p.annotation if p.annotation is not inspect.Parameter.empty else object
        default = ... if p.default is inspect.Parameter.empty else p.default
        fields[p.name] = (ann, default)
    schema = create_model(f"{fn.__name__}_input", **fields).model_json_schema()
    schema.pop("title", None)
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    return schema


@cache
def tool_specs() -> tuple[dict, ...]:
    """Tool definitions in the Messages API shape: name, description, input_schema."""
    return tuple({"name": name, "description": inspect.cleandoc(ops.OPS[name].__doc__ or name),
                  "input_schema": _input_schema(ops.OPS[name])} for name in sorted(ops.OPS))


def call_tool(ctx: ToolContext, name: str, args: dict) -> str:
    """Run one tool; the JSON result as text. Errors come back as {"error": ...} with the real
    cause, so the model can react instead of probing. Blocking: call it in a thread."""
    fn = ops.OPS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool {name!r}."})
    try:
        result = fn(ctx.model, **(args or {}))
    except ops.ToolError as e:
        result = e.as_result()
    except Exception as e:                      # a bug: report it with its type
        result = {"error": f"{name} failed: {type(e).__name__}: {e}"}
    return json.dumps(result, default=str)


class Toolbox:
    """The tools of one workspace (llm.ToolHost)."""

    def __init__(self, ctx: ToolContext, remote: Remote | None = None):
        self.ctx = ctx
        self.remote = remote

    def specs(self) -> tuple[dict, ...]:
        return tool_specs()

    def call(self, name: str, args: dict) -> str:
        return call_tool(self.ctx, name, args)
