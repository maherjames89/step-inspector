"""Generate a machined aluminium sensor housing with planted manufacturability problems.

Run:  uv run --project backend python tools/generate_housing.py            # revision A
      uv run --project backend python tools/generate_housing.py --rev B    # revision B

Writes samples/generated/sensor_housing.step (+ .json answer key), or for --rev B
sensor_housing_rev_b.step (+ .json): the supplier's revision with rib 2 thickened to 1.2 mm,
so it passes the wall check; the other four planted problems are unchanged.

The part (Al 6061-T6, machined from billet), mm, X along the length, Z up:
  - body 68 x 80 x 40 (X 26..94), 3 mm walls, 14 mm floor, open on top, divided into three
    pocket compartments by two ribs that run across it at full height
  - mounting flanges 26 x 80 x 8 at both ends (X 0..26 and 94..120), M5 clearance holes (5.5)
  - two side ports drilled along Y into the floor from the Y = 0 face, centred in the floor
    (7 mm from its bottom edge: 2.3 D and 2.8 D, so they pass the edge-distance check)

Each check the showcase builds has exactly one planted problem; everything else passes with a
margin, so a check that flags anything else is wrong:
  1. minimum wall >= 1.0 mm         rib 2 is 0.8 mm thick (rib 1 is 3.0 mm)
  2. hole edge distance >= 2 D      one right-flange hole sits 6 mm from the end: 1.09 D
  3. hole spacing >= 4 D            an extra left-flange hole 8 mm from its neighbour: 1.45 D
  4. drilled depth <= 6 D           a 2.5 mm port drilled 30 mm deep: 12 D (the other is 4 D)
  5. internal corner radius >= 3 mm the middle compartment has sharp vertical corners (R 0);
                                    the other two have R 4 (a 6 mm cutter reaches them)
"""

import argparse
import json
from pathlib import Path

import cadquery as cq

OUT = Path(__file__).resolve().parent.parent / "samples" / "generated"

L, W, H = 120.0, 80.0, 40.0          # overall envelope
FLANGE_L, FLANGE_T = 26.0, 8.0       # each end flange: length along X, thickness
BODY_X0, BODY_X1 = FLANGE_L, L - FLANGE_L
WALL, FLOOR = 3.0, 14.0             # a thick floor keeps the side ports 7 mm from its edges
RIB1 = 3.0
RIB2 = {"A": 0.8, "B": 1.2}          # rib 2: the planted thin wall in A, fixed in revision B
CORNER_R = 4.0                       # pocket corner radius (compartments 1 and 3)
BOLT_D = 5.5                         # M5 clearance

IN_X0, IN_X1 = BODY_X0 + WALL, BODY_X1 - WALL
IN_Y0, IN_Y1 = WALL, W - WALL


def compartments(rib2):
    """Compartments along X inside the body, separated by rib 1 and rib 2 (equal widths)."""
    comp_w = (IN_X1 - IN_X0 - RIB1 - rib2) / 3
    c1 = (IN_X0, IN_X0 + comp_w)
    c2 = (c1[1] + RIB1, c1[1] + RIB1 + comp_w)
    return c1, c2, (c2[1] + rib2, IN_X1)

# Flange holes (vertical, through the 8 mm flange). Normal ones sit 13 mm from both the flange
# end and the body wall, and 15 mm from the long edges.
HOLES = {
    "left_a":   (13.0, 15.0),
    "left_b":   (13.0, 65.0),
    "left_extra": (13.0, 23.0),      # planted: 8 mm from left_a
    "right_edge": (114.0, 15.0),     # planted: 6 mm from the X = 120 end
    "right_b":  (107.0, 65.0),
}
# Side ports drilled along +Y from the Y = 0 face into the floor, centred at z = 3.
PORTS = {
    "port_ok":   {"x": 40.0, "d": 3.0, "depth": 12.0},    # 4 D
    "port_deep": {"x": 62.0, "d": 2.5, "depth": 30.0},    # planted: 12 D
}


def pocket(x0, x1, radius):
    """One compartment, cut from the top down to the floor; radius on its vertical corners."""
    tool = cq.Workplane("XY").box(x1 - x0, IN_Y1 - IN_Y0, H - FLOOR, centered=False) \
        .translate((x0, IN_Y0, FLOOR))
    if radius > 0:
        tool = tool.edges("|Z").fillet(radius)
    return tool


def build(rib2):
    body = cq.Workplane("XY").box(BODY_X1 - BODY_X0, W, H, centered=False).translate((BODY_X0, 0, 0))
    left = cq.Workplane("XY").box(FLANGE_L, W, FLANGE_T, centered=False)
    right = cq.Workplane("XY").box(FLANGE_L, W, FLANGE_T, centered=False).translate((BODY_X1, 0, 0))
    part = body.union(left).union(right)
    c1, c2, c3 = compartments(rib2)
    part = part.cut(pocket(*c1, CORNER_R)).cut(pocket(*c2, 0.0)).cut(pocket(*c3, CORNER_R))
    for x, y in HOLES.values():
        part = part.cut(cq.Workplane("XY").center(x, y).circle(BOLT_D / 2).extrude(FLANGE_T))
    for p in PORTS.values():
        drill = cq.Workplane("XZ").center(p["x"], FLOOR / 2).circle(p["d"] / 2).extrude(-p["depth"])
        part = part.cut(drill)
    return part.val()


def main(rev="A"):
    OUT.mkdir(parents=True, exist_ok=True)
    rib2 = RIB2[rev]
    C1, C2, C3 = compartments(rib2)
    stem = "sensor_housing" if rev == "A" else f"sensor_housing_rev_{rev.lower()}"
    solid = build(rib2)
    assy = cq.Assembly(name="SENSOR-HOUSING")
    assy.add(solid, name="SENSOR-HOUSING-120x80")
    assy.export(str(OUT / f"{stem}.step"))

    def edge_dist(x, y):            # to the flange's free end and long edges (the body wall
        flange_end = 0.0 if x < L / 2 else L     # is as far as the end for normal holes)
        body_wall = BODY_X0 if x < L / 2 else BODY_X1
        return min(abs(x - flange_end), abs(x - body_wall), y, W - y)

    a, extra = HOLES["left_a"], HOLES["left_extra"]
    key = {
        "file": f"{stem}.step", "revision": rev, "units": "mm", "material": "Al 6061-T6, machined",
        "envelope": [L, W, H],
        "nominal": {"wall": WALL, "floor": FLOOR, "flange": FLANGE_T, "rib_1": RIB1, "rib_2": rib2,
                    "pocket_corner_radius": CORNER_R, "bolt_hole": BOLT_D},
        "rules": {"min_wall_mm": 1.0, "min_edge_distance_D": 2.0, "min_hole_spacing_D": 4.0,
                  "max_drill_depth_D": 6.0, "min_internal_corner_radius_mm": 3.0},
        "compartments_x": {"1": list(C1), "2": list(C2), "3": list(C3)},
        "holes": {k: {"center": [x, y], "diameter": BOLT_D,
                      "edge_distance": round(edge_dist(x, y), 3),
                      "edge_distance_D": round(edge_dist(x, y) / BOLT_D, 3)} for k, (x, y) in HOLES.items()},
        "ports": {k: {"x": p["x"], "z": FLOOR / 2, "diameter": p["d"], "depth": p["depth"],
                      "depth_D": round(p["depth"] / p["d"], 2),
                      "edge_distance": FLOOR / 2, "edge_distance_D": round(FLOOR / 2 / p["d"], 2)}
                  for k, p in PORTS.items()},
        "defects": [
            {"id": 1, "check": "minimum wall thickness", "where": f"rib 2 between compartments 2 and 3, x = {C2[1]:.2f}..{C3[0]:.2f}",
             "value_mm": rib2, "limit_mm": 1.0},
            {"id": 2, "check": "hole edge distance", "where": "right flange hole at (114, 15), 6 mm from the X = 120 end",
             "value_mm": 6.0, "value_D": round(6.0 / BOLT_D, 2), "limit_D": 2.0},
            {"id": 3, "check": "hole spacing", "where": "left flange holes at (13, 15) and (13, 23)",
             "value_mm": round(abs(extra[1] - a[1]), 3), "value_D": round(abs(extra[1] - a[1]) / BOLT_D, 2), "limit_D": 4.0},
            {"id": 4, "check": "drilled hole depth", "where": "side port at x = 62, drilled 30 mm along Y from the Y = 0 face",
             "diameter": 2.5, "depth": 30.0, "value_D": 12.0, "limit_D": 6.0},
            {"id": 5, "check": "internal corner radius", "where": f"compartment 2 (x = {C2[0]:.2f}..{C2[1]:.2f}), its 4 vertical corners",
             "value_mm": 0.0, "limit_mm": 3.0, "others_mm": CORNER_R},
        ],
    }
    if rib2 >= key["rules"]["min_wall_mm"]:                 # revision B: the thin rib is fixed
        key["defects"] = [d for d in key["defects"] if d["check"] != "minimum wall thickness"]
    (OUT / f"{stem}.json").write_text(json.dumps(key, indent=2))
    print(json.dumps({"compartments_x": key["compartments_x"],
                      "edge_D": {k: v["edge_distance_D"] for k, v in key["holes"].items()}}, indent=1))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rev", choices=sorted(RIB2), default="A")
    main(ap.parse_args().rev)
