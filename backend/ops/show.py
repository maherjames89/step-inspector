"""Show: viewer-side ops (visibility, highlight, camera focus) and the wall-thickness map.
The browser applies what these return.
"""

import json
import time

import numpy as np

import thickness as th
from config import WORK_DIR
from kernel import query

from .refs import base_name, match_solids, plain, resolve, resolve_many
from .registry import ToolError, op

# --------------------------------------------------------------------------- viewer

@op
def set_visibility(model, action: str, solid_ids: list[int] | None = None, name_contains: str = "") -> dict:
    """Hide or show solids in the user's 3D viewer and model tree.
    action: "hide", "show", "isolate" (show only these, hide everything else) or "show_all".
    Choose solids by solid_ids, or by name_contains (case-insensitive match on the solid name or
    its parent assembly name, e.g. "rivet" or "CLIP-101"). show_all needs no selection."""
    action = action.lower().strip()
    if action not in ("hide", "show", "isolate", "show_all"):
        raise ToolError("action must be hide, show, isolate or show_all")
    if action == "show_all":
        return {"action": action, "solid_ids": [], "count": len(model.solids)}
    matched = match_solids(model.solids, solid_ids, name_contains)
    if not matched:
        raise ToolError("No solids matched.", hint="Call list_part_names to see the names.")
    names = sorted({base_name(s["name"]) for s in matched})
    return {"action": action, "solid_ids": [s["id"] for s in matched], "count": len(matched),
            "names": names[:20]}


# --------------------------------------------------------------------------- show

@op
def highlight(model, refs: list, label: str) -> dict:
    """Highlight items in the user's 3D viewer with a short legend label (e.g. "Ø5 holes under
    2D edge margin"). Accepts any refs: solids, faces and features light up their faces. Call
    once per group; each call gets its own color. Use it whenever your answer points at specific
    geometry. Highlights stay until the first highlight of a later answer replaces them."""
    face_ids = []
    for r in resolve_many(model, refs):
        face_ids.extend(r["face_ids"])
    return {"label": label, "face_ids": sorted(set(face_ids)), "count": len(resolve_many(model, refs))}


@op
def focus(model, refs: list | str = "model", padding: float = 1.5) -> dict:
    """Zoom the user's 3D viewer onto items: frames their combined bounding box, keeping the
    current viewing angle. refs can be any refs (solid, face, edge, feature, point) or "model"
    to show everything again. padding > 1 leaves room around them (1.5 default; larger shows
    more surroundings). Holes and bosses are viewed along their axis; for anything else the
    viewer keeps the current angle unless other parts block the view. Use it after
    highlighting something small so the user can see it, or when the user asks to zoom to /
    show / go to something."""
    if refs == "model" or refs == ["model"]:
        bb = model.bbox
        count = len(model.solids)
    else:
        lo = np.full(3, np.inf)
        hi = np.full(3, -np.inf)
        resolved = resolve_many(model, refs)
        if not resolved:
            # Nothing to show (e.g. a check that found no problems): leave the view as it is,
            # so a saved workflow still runs on a part that passes.
            return {"count": 0, "skipped": True, "notes": ["nothing to focus on; view unchanged"]}
        for r in resolved:
            shapes = ([model.faces[i - 1] for i in r["face_ids"]] if r["kind"] == "feature"
                      else [r["shape"]])
            for sh in shapes:
                b = query.bounding_box(sh)
                lo, hi = np.minimum(lo, b["min"]), np.maximum(hi, b["max"])
        bb = {"min": lo.tolist(), "max": hi.tolist()}
        count = len(resolved)
        face_ids = sorted({i for r in resolved for i in r["face_ids"]})
        axes = [r["axis"] for r in resolved if "axis" in r]
    lo, hi = np.array(bb["min"]), np.array(bb["max"])
    # Never zoom in so far that the surroundings vanish (a single hole would fill the screen):
    # frame at least 8% of the whole model's size.
    mlo, mhi = np.array(model.bbox["min"]), np.array(model.bbox["max"])
    radius = max(np.linalg.norm(hi - lo) / 2, 0.08 * np.linalg.norm(mhi - mlo) / 2)
    out = {"center": plain((lo + hi) / 2), "radius": plain(radius),
           "padding": padding, "count": count}
    if refs != "model" and refs != ["model"]:
        # The viewer uses these to pick an unobstructed angle: look along a hole's axis, and
        # check the line of sight to the target faces.
        out["face_ids"] = face_ids
        if axes and len(axes) == count and all(abs(np.dot(axes[0], a)) > 0.99 for a in axes):
            out["axis"] = axes[0]
    return out


@op
def wall_thickness(model, of: str, highlight_min: float | None = None,
                   highlight_max: float | None = None, bands: int = 8) -> dict:
    """Wall thickness of one solid: measures it all over the surface (a ray straight in from
    each point to the far side) and shows a heat map in the viewer. Returns stats only:
    min/max/typical, the share of surface area in each band and the thinnest faces.
    Highlight a thickness range with highlight_min and/or highlight_max (mm; the lower bound
    included, the upper excluded, either may be left open): thin walls under 1.0 mm is
    highlight_max=1.0, a 2-3 mm band is both, too thick over 10 mm is highlight_min=10. The
    viewer then shows that range in red and the rest grey (thickness still on hover), and the
    result gains `highlighted`: the range, its area and share of the surface, the faces it
    touches, and its regions (located patches with centre, size, box and min/mean, largest
    first). With no range the viewer shows thickness bands, and the result has thin_regions:
    patches below 95% of the typical wall. To show a region, focus on its box corners; don't
    highlight whole faces (the heat map already shows where).
    Side faces and hole walls take the thickness of the wall they belong to. On sloped faces
    the value is along the face normal (a ramp at 11 deg reads ~2% high)."""
    r = resolve(model, of)
    if r["kind"] != "solid":
        raise ToolError("wall_thickness works on one solid: pass solid:N")
    lo_r = None if highlight_min is None else float(highlight_min)
    hi_r = None if highlight_max is None else float(highlight_max)
    if lo_r is not None and hi_r is not None and lo_r >= hi_r:
        raise ToolError(f"highlight_min ({lo_r}) must be below highlight_max ({hi_r})")
    ranged = lo_r is not None or hi_r is not None
    sid = int(r["ref"].split(":")[1])
    t = th.compute(model, model.solid(sid))
    v, a = t["values"], t["areas"]
    total = float(a.sum())
    lo, hi = float(v.min()), float(v.max())
    n = max(1, min(int(bands), 12))
    edges = np.linspace(lo, hi, n + 1) if hi - lo > 1e-6 else np.array([lo, lo + 1e-6])
    idx = np.clip(np.searchsorted(edges, v, side="right") - 1, 0, len(edges) - 2)
    band_rows = [{"from": round(float(edges[i]), 3), "to": round(float(edges[i + 1]), 3),
                  "area_pct": round(float(a[idx == i].sum()) / total * 100, 2)}
                 for i in range(len(edges) - 1)]
    faces = sorted(t["faces"], key=lambda f: f["min"])
    thinnest = [{"ref": f"face:{f['face_id']}", "min": round(f["min"], 3), "mean": round(f["mean"], 3)}
                for f in faces[:5]]
    mask = th.in_range(v, lo_r, hi_r) if ranged else None
    pct = round(float(a[mask].sum()) / total * 100, 2) if ranged else None
    name = f"thickness-solid{sid}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out_dir = WORK_DIR / "thickness"
    out_dir.mkdir(parents=True, exist_ok=True)
    # With a range the viewer highlights it in red and draws the rest grey.
    (out_dir / name).write_text(json.dumps({"solid_id": sid, "min": lo, "max": hi, "edges": edges.tolist(),
                                            "range": [lo_r, hi_r] if ranged else None, "pct": pct,
                                            "faces": t["faces"]}))
    for old in sorted(out_dir.glob(f"thickness-solid{sid}-*.json"))[:-3]:
        old.unlink()
    area_avg = float(np.average(v, weights=a))
    out = {"solid": r["ref"], "url": f"/api/thickness/{name}", "min": round(lo, 3),
           "max": round(hi, 3), "typical": round(t["typical"], 3), "mean": round(area_avg, 3),
           "min_at": t["min_at"], "min_face": f"face:{t['min_face']}", "bands": band_rows,
           "thinnest_faces": thinnest, "samples": t["samples"], "spacing_mm": round(t["spacing"], 2),
           "notes": [f"thickness {lo:.2f}-{hi:.2f} mm over {t['samples']} samples"]}
    if ranged:
        out["highlighted"] = {
            "range": [lo_r, hi_r], "area_mm2": round(float(a[mask].sum()), 1), "area_pct": pct,
            "faces": [f"face:{int(f)}" for f in np.unique(t["face_of"][mask])][:50],
            "regions": th.regions(t, lo_r, hi_r)}
        out["notes"].append(f"{pct}% of the surface is in the highlighted range")
    else:
        # Where the thin spots are: patches below 95% of the typical wall.
        limit = 0.95 * t["typical"]
        out["thin_regions"] = {"below": round(limit, 3), "regions": th.regions(t, None, limit)}
    return out


