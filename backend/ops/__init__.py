"""Operations on a loaded model: the single implementation behind every caller.

Each operation is a plain function `op(model, **params) -> JSON-serializable`, registered in
OPS by name. Callers:
  - toolbox.py turns each one into a tool for the LLM (the model argument is filled in),
  - pipeline.py runs them in sequence (run_pipeline, saved workflows), with no LLM in the loop.
Errors: an op raises ToolError (see registry.py); it never returns an {"error": ...} dict.

Modules, one per kind of op:
  overview   what is in the model          select     faces, edges, features, similar parts
  measure    centres, distances, gaps      relate     rows along a line, touching parts
  aggregate  group / compute / filter      show       viewer ops and the thickness map
  export     CSV / JSON files              meta       run_pipeline, saved workflows
  refs, expressions: shared helpers (reference resolution, the safe expression language).
Docstrings are written for Claude: they become the tool descriptions.
Keep operations generic (select, measure, relate, aggregate, show); domain workflows such as
"fastener pitch" are compositions of them, not operations of their own.
"""

from . import aggregate, export, measure, meta, overview, relate, select, show  # noqa: F401,E402
from .refs import base_name  # noqa: F401
from .registry import OPS, ToolError, op  # noqa: F401
