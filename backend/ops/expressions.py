"""The small, safe expression language used by compute / filter_items / rank.

Parsed with ast and evaluated against a whitelist of operators and functions; no names
other than an item's fields, no attribute access, no calls outside _FUNCS.
"""

import ast

import numpy as np

from .registry import ToolError

_FUNCS = {
    "abs": np.abs, "sqrt": np.sqrt, "round": np.round, "sum": np.sum, "mean": np.mean,
    "len": len, "count": len,
    "min": lambda *x: np.min(x[0]) if len(x) == 1 else np.minimum(*x),
    "max": lambda *x: np.max(x[0]) if len(x) == 1 else np.maximum(*x),
}
_BIN = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide,
        ast.Pow: np.power, ast.Mod: np.mod}
_CMP = {ast.Lt: np.less, ast.LtE: np.less_equal, ast.Gt: np.greater, ast.GtE: np.greater_equal,
        ast.Eq: np.equal, ast.NotEq: np.not_equal}


def safe_eval(expr: str, names: dict):
    """Arithmetic, comparisons, and/or/not and a few functions; lists act element-wise.
    No attribute access, indexing or arbitrary calls."""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, bool)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in names:
                raise ToolError(f"Unknown name {n.id!r}; available: {sorted(names)}")
            v = names[n.id]
            return np.asarray(v, dtype=float) if isinstance(v, list) else v
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return np.negative(ev(n.operand))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return np.logical_not(ev(n.operand))
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            fn = np.logical_and if isinstance(n.op, ast.And) else np.logical_or
            out = vals[0]
            for v in vals[1:]:
                out = fn(out, v)
            return out
        if isinstance(n, ast.Compare):
            left, out = ev(n.left), True
            for op_, right in zip(n.ops, n.comparators):
                r = ev(right)
                out = np.logical_and(out, _CMP[type(op_)](left, r))
                left = r
            return out
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[ev(a) for a in n.args])
        raise ToolError(f"Not allowed in an expression: {ast.dump(n)[:60]}")
    return ev(ast.parse(expr, mode="eval"))


def item_names(it: dict) -> dict:
    """Names an expression can use for one item: numeric fields, plus 3-vectors as _x/_y/_z."""
    names = {k: v for k, v in it.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    for k, v in it.items():
        if isinstance(v, (list, tuple)) and len(v) == 3 and all(isinstance(c, (int, float)) for c in v):
            names.update({f"{k}_x": v[0], f"{k}_y": v[1], f"{k}_z": v[2]})
    return names


