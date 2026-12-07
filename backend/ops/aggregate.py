"""Aggregate: group, compute, filter and rank lists of records (pass/fail lives here, not in the model)."""

import geometry as g

from .expressions import item_names, safe_eval
from .refs import plain
from .registry import ToolError, op

# --------------------------------------------------------------------------- aggregate

@op
def group_values(model, values: list[float], tolerance: float = 0.01) -> list:
    """Cluster numbers into distinct values: sorted values closer than `tolerance` to their
    neighbour join one group. Returns each group's mean, min, max, count and the indices of its
    members in the input list. Typical use: how many unique lengths or diameters a set has."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups, cur = [], []
    for i in order:
        if cur and values[i] - values[cur[-1]] > tolerance:
            groups.append(cur)
            cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    return [{"value": g._r(sum(values[i] for i in grp) / len(grp), 4),
             "min": values[grp[0]], "max": values[grp[-1]], "count": len(grp), "indices": grp}
            for grp in groups]


@op
def compute(model, expression: str, variables: dict) -> dict:
    """Evaluate an arithmetic expression over named values, deterministically. Values may be
    numbers or lists (lists combine element-wise), e.g. expression="spacing / diameter" with
    variables={"spacing": [20.1, 18.0], "diameter": [5, 5]}. Supports + - * / ** %, comparisons,
    and/or/not, and abs sqrt round min max sum mean len."""
    try:
        return {"expression": expression, "result": plain(safe_eval(expression, variables))}
    except (ValueError, SyntaxError, TypeError) as e:
        raise ToolError(str(e)) from e


@op
def filter_items(model, items: list, condition: str) -> dict:
    """Keep the items (objects with named numeric fields) for which `condition` is true, e.g.
    items=[{"ref": "feature:3.1", "diameter": 5, "edge": 6}], condition="edge / diameter < 2".
    Numeric fields can be used in the condition; 3-vectors such as axis or center are also
    available per component as axis_x, axis_y, axis_z (e.g. "abs(axis_z) > 0.99" keeps
    vertical holes). Other fields are carried along unchanged."""
    kept = []
    for it in items:
        names = item_names(it)
        try:
            if bool(safe_eval(condition, names)):
                kept.append(it)
        except (ValueError, SyntaxError, TypeError) as e:
            raise ToolError(f"{e} (item {it})") from e
    return {"condition": condition, "kept": kept, "count": len(kept), "of": len(items),
            "notes": [f"{len(kept)} of {len(items)} items meet {condition}"]}


@op
def rank(model, items: list, by: str, order: str = "asc", top: int = 0) -> dict:
    """Sort items (objects with named numeric fields) by a field or expression, e.g.
    by="volume_mm3" or by="margin / diameter", order="asc" (smallest first) or "desc". Use it
    for any "smallest / largest / closest / worst" question instead of comparing numbers
    yourself. Items with equal values share a rank, and ties_at_top says how many share first
    place (so "which is the smallest bolt" can honestly answer "20 are tied"). top=N keeps the
    first N; 0 keeps all. 3-vectors are available as name_x/_y/_z."""
    if order not in ("asc", "desc"):
        raise ToolError('order must be "asc" or "desc"')
    scored = []
    for it in items:
        try:
            value = float(safe_eval(by, item_names(it)))
        except (ValueError, SyntaxError, TypeError) as e:
            raise ToolError(f"{e} (item {it})") from e
        scored.append((value, it))
    scored.sort(key=lambda x: x[0], reverse=(order == "desc"))
    ranked, prev, r = [], None, 0
    for i, (value, it) in enumerate(scored, start=1):
        if prev is None or abs(value - prev) > 1e-9 * max(1.0, abs(value)):
            r = i                                      # standard competition ranking: 1, 1, 3
        prev = value
        ranked.append({"rank": r, "value": g._r(value, 4), **it})
    ties = sum(1 for x in ranked if x["rank"] == 1)
    if top:
        ranked = ranked[:top]
    note = f"{ties} items tied for first by {by}" if ties > 1 else f"first by {by}: {ranked[0]['value'] if ranked else None}"
    return {"by": by, "order": order, "count": len(scored), "ties_at_top": ties, "ranked": ranked,
            "notes": [note]}


