"""Generate a rectangular plate with a 10 x 5 grid of holes, mostly even, a few planted to fail.

Run:  uv run --project backend python tools/generate_plate.py

Writes samples/generated/hole_plate.step (+ .json answer key).

Plate 300 x 150 x 5 mm, 50 through holes of D = 6 mm: 10 columns along the length (X),
5 rows along the width (Y). Most spacing is even (28 mm columns, 25 mm rows); planted issues:
  - column 4 moved to x = 96   -> 20 mm (3.3D) from column 3        (pitch under 4D)
  - column 9 moved to x = 236  -> 20 mm (3.3D) from column 8        (pitch under 4D)
  - column 10 moved to x = 290 -> 10 mm (1.7D) from the right edge  (edge distance under 2D)
  - row 1 moved to y = 9       ->  9 mm (1.5D) from the bottom edge (edge distance under 2D)
  - row 4 moved to y = 92      -> 17 mm (2.8D) from row 3           (pitch under 4D)
Edge distance and pitch are measured centre-to-edge and centre-to-centre, as in fastener
standards (and as the app's tools measure them).
"""

import json
import math
from pathlib import Path

import cadquery as cq

OUT = Path(__file__).resolve().parent.parent / "samples" / "generated"
L, W, T, D = 300.0, 150.0, 5.0, 6.0
EVEN_X = [20 + 28 * i for i in range(10)]          # 20, 48, ..., 272
EVEN_Y = [25 + 25 * j for j in range(5)]           # 25, 50, 75, 100, 125
XS = list(EVEN_X)
YS = list(EVEN_Y)
XS[3] = 96.0     # column 4
XS[8] = 236.0    # column 9
XS[9] = 290.0    # column 10
YS[0] = 9.0      # row 1
YS[3] = 92.0     # row 4


def build():
    pts = [(x - L / 2, y - W / 2) for y in YS for x in XS]   # workplane is centred on the box
    plate = cq.Workplane("XY").box(L, W, T).faces(">Z").workplane().pushPoints(pts).hole(D)
    return plate.translate((L / 2, W / 2, T / 2)).val()     # plate from (0,0,0) to (L,W,T)


def answer_key():
    holes = [(x, y) for y in YS for x in XS]
    rows = []
    for i, (x, y) in enumerate(holes):
        edge = min(x, L - x, y, W - y)
        pitch = min(math.dist((x, y), h) for j, h in enumerate(holes) if j != i)
        rows.append({"x": x, "y": y, "edge": round(edge, 3), "pitch": round(pitch, 3),
                     "edge_ratio": round(edge / D, 3), "pitch_ratio": round(pitch / D, 3)})
    under = lambda key, lim: [r for r in rows if r[key] < lim]
    return {
        "file": "hole_plate.step", "units": "mm",
        "plate": {"length": L, "width": W, "thickness": T}, "hole_diameter": D, "holes": len(rows),
        "columns_x": XS, "rows_y": YS,
        "expected": {
            "edge_under_2D": len(under("edge_ratio", 2.0)),
            "pitch_under_4D": len(under("pitch_ratio", 4.0)),
            "min_edge": min(r["edge"] for r in rows), "min_pitch": min(r["pitch"] for r in rows),
        },
        "holes_detail": rows,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    assy = cq.Assembly(name="HOLE-PLATE-TEST")
    assy.add(build(), name="PLATE-300x150")
    assy.export(str(OUT / "hole_plate.step"))
    key = answer_key()
    (OUT / "hole_plate.json").write_text(json.dumps(key, indent=2))
    print(json.dumps(key["expected"], indent=1))


if __name__ == "__main__":
    main()
