"""Generate a flat stringer/frame/clip panel assembly as STEP, with known ground truth.

Run:  uv run --project backend python tools/generate_panel.py

Writes samples/generated/stringer_frame_panel.step (+ .json with expected groups and defects).

Layout (mm): X runs along the stringers, Y across them, Z up. Skin top is at z = T.
  - skin 1500 x 800 x 1.6
  - 5 Z-stringers on the skin, 3 floating Z-frames with mouseholes for the stringers
  - CLIP-101: L-clip joining stringer web to frame web at every crossing (15)
  - TIE-201: L shear tie joining frame web to skin between stringers (12)
  - rivets (skin-stringer, clip, tie-to-skin), hex bolts + nuts (tie-to-frame)
Planted defects:
  - near-duplicate: two shear ties are 2.0 mm thick instead of 1.6 (same part number!)
    -> their skin rivets need a longer grip (RIVET-4-3.6 instead of RIVET-4-3.2)
  - edge distance: one clip has a leg rivet 4.8 mm (1.2D) from the leg end
  - pitch: one extra skin rivet 10 mm (2.5D) from its neighbour on stringer 3
"""

import json
from pathlib import Path

import cadquery as cq
from cadquery import Solid, Vector

OUT = Path(__file__).resolve().parent.parent / "samples" / "generated"
T = 1.6                       # sheet thickness
LX, LY = 1500.0, 800.0        # skin size
STRINGER_Y = [100, 250, 400, 550, 700]
FRAME_X = [250, 750, 1250]
STR_H, STR_BF, STR_TF = 25.0, 18.0, 12.0     # stringer height, bottom/top flange
FRAME_GAP, FRAME_H, FRAME_F = 3.0, 90.0, 22.0
ZB = T + FRAME_GAP            # frame bottom
D_RIVET, D_BOLT = 4.0, 4.8


def box(x0, x1, y0, y1, z0, z1):
    return Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, Vector(x0, y0, z0))


def fuse(*solids):
    s = solids[0]
    for o in solids[1:]:
        s = s.fuse(o)
    return s.clean()


# ---------------------------------------------------------------- structure
def make_skin():
    return box(0, LX, 0, LY, 0, T)


def make_stringer(ys):
    z0 = T
    return fuse(
        box(0, LX, ys, ys + T, z0, z0 + STR_H),                         # web
        box(0, LX, ys, ys + STR_BF, z0, z0 + T),                        # bottom flange (+y)
        box(0, LX, ys - STR_TF, ys + T, z0 + STR_H - T, z0 + STR_H),    # top flange (-y)
    )


def make_frame(xf):
    frame = fuse(
        box(xf, xf + T, 0, LY, ZB, ZB + FRAME_H),                               # web
        box(xf, xf + FRAME_F, 0, LY, ZB, ZB + T),                               # lower flange (+x)
        box(xf - FRAME_F, xf + T, 0, LY, ZB + FRAME_H - T, ZB + FRAME_H),       # upper flange (-x)
    )
    for ys in STRINGER_Y:                                                       # mouseholes
        frame = frame.cut(box(xf - 30, xf + 30, ys - 14, ys + 20, 0, ZB + 30))
    return frame.clean()


def make_clip(xf, ys):
    """L-clip on the -x side of the frame web, beside the stringer web (+y side)."""
    z0, z1 = 6.0, 40.0
    leg_a = box(xf - T, xf, ys + T, ys + T + 36, z0, z1)       # against frame web
    leg_b = box(xf - 36, xf, ys + T, ys + 2 * T, z0, z1)       # against stringer web
    return fuse(leg_a, leg_b)


def make_tie(xf, ym, t):
    """L shear tie: vertical leg on the frame web (-x side), horizontal leg on the skin."""
    vert = box(xf - t, xf, ym - 20, ym + 20, T, T + 45)
    horiz = box(xf - 35, xf, ym - 20, ym + 20, T, T + t)
    return fuse(vert, horiz)


# ---------------------------------------------------------------- fasteners
def rivet(p, d, grip):
    """Protruding-head rivet. p = point on the head-side surface, d = unit direction into the stack."""
    p, d = Vector(*p), Vector(*d)
    head = Solid.makeCylinder(3.5, 1.6, p - d * 1.6, d)
    shank = Solid.makeCylinder(D_RIVET / 2, grip + 2.0, p, d)
    return head.fuse(shank).clean()


def _along_x(shape, p):
    # Shapes are built along +Z at the origin; rotate +Z onto +X, then move to p.
    return shape.rotate(Vector(0, 0, 0), Vector(0, 1, 0), 90).translate(Vector(*p))


def bolt(p, grip):
    head = cq.Workplane("XY").polygon(6, 8.0 / 0.866).extrude(3.0).translate((0, 0, -3.0)).val()
    shank = Solid.makeCylinder(D_BOLT / 2, grip + 5.0, Vector(0, 0, 0), Vector(0, 0, 1))
    return _along_x(head.fuse(shank).clean(), p)


def nut(p):
    n = cq.Workplane("XY").polygon(6, 8.0 / 0.866).extrude(3.5).faces(">Z").workplane().hole(D_BOLT).val()
    return _along_x(n, p)


def hole_tool(p, d, dia, length):
    p, d = Vector(*p), Vector(*d)
    return Solid.makeCylinder(dia / 2, length + 2, p - d * 1.0, d)


def _overlap(a, b):
    return (a.xmin <= b.xmax and b.xmin <= a.xmax and a.ymin <= b.ymax and b.ymin <= a.ymax
            and a.zmin <= b.zmax and b.zmin <= a.zmax)


# ---------------------------------------------------------------- build
def build():
    parts = []        # (part_number, solid)
    holes = []        # hole cutting tools
    defects = []

    def add_rivet(p, d, grip, pn=None):
        parts.append((pn or f"RIVET-4-{grip:.1f}", rivet(p, d, grip)))
        holes.append(hole_tool(p, d, D_RIVET, grip))

    parts.append(("SKIN-001", make_skin()))
    for i, ys in enumerate(STRINGER_Y, start=1):
        parts.append(("STRINGER-301", make_stringer(ys)))
        # skin-stringer rivets: head under the skin, through skin + bottom flange
        xs = [20 + 25 * k for k in range(59)]
        if i == 3:
            xs.append(505.0)
            defects.append({"type": "pitch", "where": f"skin rivets on stringer {i} near x=495..520",
                            "detail": "extra rivet at x=505, 10 mm (2.5D) from its neighbour at x=495"})
        for x in sorted(xs):
            add_rivet((x, ys + 10, 0), (0, 0, 1), 2 * T)

    for fi, xf in enumerate(FRAME_X, start=1):
        parts.append(("FRAME-401", make_frame(xf)))
        for si, ys in enumerate(STRINGER_Y, start=1):
            parts.append(("CLIP-101", make_clip(xf, ys)))
            # leg A -> frame web (head on clip side, pointing +x)
            for z in (14, 30):
                add_rivet((xf - T, ys + 28, z), (1, 0, 0), 2 * T)
            # leg B -> stringer web (head on clip side, pointing -y)
            far_x = xf - 26
            if fi == 1 and si == 2:
                far_x = xf - 31.2
                defects.append({"type": "edge_distance", "where": f"CLIP-101 at frame {fi} / stringer {si}",
                                "detail": "leg rivet 4.8 mm (1.2D) from the leg end; others are 10 mm (2.5D)"})
            for x in (xf - 10, far_x):
                add_rivet((x, ys + 2 * T, 14), (0, -1, 0), 2 * T)

        mids = [(a + b) / 2 for a, b in zip(STRINGER_Y, STRINGER_Y[1:])]
        for mi, ym in enumerate(mids):
            t = T
            if fi == 2 and mi in (0, 3):
                t = 2.0
                defects.append({"type": "near_duplicate", "where": f"TIE-201 at frame {fi}, y={ym:g}",
                                "detail": "2.0 mm thick instead of 1.6 mm, same part number"})
            parts.append(("TIE-201", make_tie(xf, ym, t)))
            for z in (16, 36):                                   # bolts through tie + frame web
                p = (xf - t, ym, z)
                parts.append(("BOLT-4.8", bolt(p, t + T)))
                parts.append(("NUT-4.8", nut((xf + T, ym, z))))
                holes.append(hole_tool(p, (1, 0, 0), D_BOLT, t + T))
            for y in (ym - 10, ym + 10):                         # rivets through skin + tie leg
                add_rivet((xf - 20, y, 0), (0, 0, 1), T + t)

    # Drill: cut every sheet part with the hole tools that touch it.
    sheet_prefixes = ("SKIN", "STRINGER", "FRAME", "CLIP", "TIE")
    drilled = []
    for pn, s in parts:
        if pn.startswith(sheet_prefixes):
            bb = s.BoundingBox()
            near = [h for h in holes if _overlap(h.BoundingBox(), bb)]
            if near:
                s = s.cut(*near).clean()
        drilled.append((pn, s))
    return drilled, defects


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    parts, defects = build()
    assy = cq.Assembly(name="STRINGER-FRAME-PANEL")
    counts: dict = {}
    for pn, s in parts:
        counts[pn] = counts.get(pn, 0) + 1
        assy.add(s, name=f"{pn}_{counts[pn]:03d}")
    step = OUT / "stringer_frame_panel.step"
    assy.export(str(step))
    truth = {
        "file": step.name,
        "units": "mm",
        "solids": len(parts),
        "groups_by_part_number": dict(sorted(counts.items())),
        "expected_shape_groups_note": (
            "Shape grouping should split TIE-201 into 10 x 1.6 mm and 2 x 2.0 mm (near-duplicates), "
            "and rivets into RIVET-4-3.2 and RIVET-4-3.6. Knock-on near-duplicates: the 4 BOLT-4.8 at "
            "the thick ties are 0.4 mm longer (same part number), and stringer 3 has one extra rivet "
            "hole (the pitch defect), so it differs slightly from the other 4 STRINGER-301. "
            "FRAME-401 and CLIP-101 instances are identical in shape (one clip has a misplaced hole)."),
        "defects": defects,
    }
    (OUT / "stringer_frame_panel.json").write_text(json.dumps(truth, indent=2))
    print(json.dumps({"solids": truth["solids"], "groups": truth["groups_by_part_number"]}, indent=1))


if __name__ == "__main__":
    main()
