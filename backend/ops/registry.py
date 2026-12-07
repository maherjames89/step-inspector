"""The op registry and the error convention every op follows.

An op is a plain function `op(model, **params) -> JSON-serializable`, registered by name with
@op. Its docstring is the tool description Claude sees, and its signature is the tool schema.

Errors: an op raises ToolError for anything the caller can fix (a bad reference, an unknown
option); it never returns an {"error": ...} dict. Every caller (the tool box, the pipeline
runner) turns ToolError into the same {"error": message, ...extra} result, and reports any
other exception as a failure with its type, since that is a bug, not a bad request.
"""

OPS: dict = {}


class ToolError(ValueError):
    """A request an op cannot carry out, with a message for the model or user. Extra keyword
    arguments (e.g. hint=..., known=[...]) are returned alongside the message."""

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.extra = extra

    def as_result(self) -> dict:
        return {"error": str(self), **self.extra}


def op(fn):
    OPS[fn.__name__] = fn
    return fn
