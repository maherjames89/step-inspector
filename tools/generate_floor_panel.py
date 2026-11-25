"""Generate a simple floor-panel-like plate with pad-ups, for testing wall-thickness heat maps.

Run:  uv run --project backend python tools/generate_floor_panel.py

Writes samples/generated/floor_panel.step (+ .json answer key).

Panel 600 x 400 mm, 3 mm thick (z = 0..3), with:
  - 8 pad-ups at the attachment points: 4 corners + 2 along each long edge. Each pad has a
    flat 50 x 50 mm top at 6 mm total thickness and ramps down to the 3 mm base over 15 mm on
    every side (an 80 x 80 mm footprint), with a 6.35 mm fastener hole through its centre.
  - one machined pocket on the underside, 150 x 100 mm, leaving 2 mm in the panel centre.
Expected thickness: 3 mm base, 6 mm pad tops, 3 -> 6 mm linear on the ramps, 2 mm in the pocket.
"""

import json
from pathlib import Path

import cadquery as cq

OUT = Path(__file__).resolve().parent.parent / "samples" / "generated"
L, W, T = 600.0, 400.0, 3.0
PAD_TOP, PAD_FOOT, PAD_H = 50.0, 80.0, 3.0      # flat top, footprint (top + 2 x 15 mm ramp), extra height
HOLE_D = 6.35
POCKET = (150.0, 100.0, 1.0)                     # length, width, depth from the underside
PADS = [(40, 40), (560, 40), (40, 360), (560, 360),       # corners
        (200, 40), (400, 40), (200, 360), (400, 360)]     # along the long edges


def pad(x, y):
    """A frustum: 80 x 80 at the panel top face, 50 x 50 at 3 mm above it."""
    return (cq.Workplane("XY").workplane(offset=T).center(x, y)
            .rect(PAD_FOOT, PAD_FOOT).workplane(offset=PAD_H).rect(PAD_TOP, PAD_TOP).loft())


def build():
    panel = cq.Workplane("XY").box(L, W, T, centered=False)
    for x, y in PADS:
        panel = panel.union(pad(x, y))
    # fastener holes straight through each pad (and the panel)
    for x, y in PADS:
        panel = panel.cut(cq.Workplane("XY").center(x, y).circle(HOLE_D / 2).extrude(T + PAD_H))
    # thinned pocket on the underside, centred
    pl, pw, pd = POCKET
    panel = panel.cut(cq.Workplane("XY").box(pl, pw, pd, centered=False).translate(((L - pl) / 2, (W - pw) / 2, 0)))
    return panel.val()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    assy = cq.Assembly(name="FLOOR-PANEL-TEST")
    assy.add(build(), name="FLOOR-PANEL-600x400")
    assy.export(str(OUT / "floor_panel.step"))
    pl, pw, pd = POCKET
    key = {
        "file": "floor_panel.step", "units": "mm",
        "panel": {"length": L, "width": W, "base_thickness": T},
        "pads": [{"center": [x, y], "top_thickness": T + PAD_H, "flat_top": PAD_TOP,
                  "footprint": PAD_FOOT, "ramp_width": (PAD_FOOT - PAD_TOP) / 2,
                  "hole_diameter": HOLE_D} for x, y in PADS],
        "pocket": {"min": [(L - pl) / 2, (W - pw) / 2], "max": [(L + pl) / 2, (W + pw) / 2],
                   "thickness": T - pd},
        "expected_thickness": {"min": T - pd, "base": T, "max": T + PAD_H,
                               "ramps": f"{T} -> {T + PAD_H} linear over {(PAD_FOOT - PAD_TOP) / 2} mm"},
    }
    (OUT / "floor_panel.json").write_text(json.dumps(key, indent=2))
    print(json.dumps(key["expected_thickness"], indent=1))


if __name__ == "__main__":
    main()
