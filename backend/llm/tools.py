"""The geometry tools for API backends: one tool per op in ops.OPS, run in-process.

Claude Code reaches the same ops through mcp_server.py; this module gives API backends the same
names, descriptions (the op docstrings) and parameters, plus a way to run a call. Specs are
built once and sorted by name, so the tool list is byte-identical on every request (it is the
start of the prompt, so any change would break prompt caching).
"""

import inspect
import json
from functools import cache

from pydantic import create_model

import model as model_mod
import ops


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
    specs = []
    for name in sorted(ops.OPS):
        fn = ops.OPS[name]
        specs.append({"name": name, "description": inspect.cleandoc(fn.__doc__ or name),
                      "input_schema": _input_schema(fn)})
    return tuple(specs)


def call_tool(name: str, args: dict) -> str:
    """Run one tool on the model loaded in the app; the JSON result as text. Errors come back
    as {"error": ...} with the real cause, like the MCP server does, so the model can react."""
    fn = ops.OPS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool {name!r}."})
    try:
        result = fn(model_mod.current(), **(args or {}))
    except Exception as e:
        result = {"error": f"{name} failed: {type(e).__name__}: {e}"}
    return json.dumps(result, default=str)
