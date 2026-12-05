"""Generate a curved upper-fuselage panel assembly as STEP, with known ground truth.

Run:  uv run --project backend python tools/generate_fuselage_panel.py

Writes samples/generated/fuselage_panel.step (+ fuselage_panel.json, the answer key).

A crown panel of a single-aisle (A320-class) fuselage. The sizes are representative values from
public sources, not any aircraft's drawings.

Layout (mm): X is the fuselage axis, which passes through y = z = 0; +Z is up. An angle theta is
measured from the crown (+Z) towards +Y, so a point at radius r is (x, r sin theta, r cos theta).
The skin is outermost; everything else sits inside it, towards the axis.
  - SKIN-001: one curved 1.6 mm sheet, outer radius 1975, theta = -24..+24 deg,
    x = 0..2336 (4 frame bays of 534 plus 100 overhang at each end).
  - STRINGER-301 x 9: Z-section, 30 tall, 18 mm flange on the skin (+theta side), 12 mm top
    flange (-theta side), 1.6 sheet, the full skin length, 170 mm apart on the skin (4.93 deg),
    symmetric about the crown (stringer 5 is on it). Numbered 1..9 from -theta to +theta.
  - FRAME-401 x 5: Z-section, 90 deep web, 22 mm flanges, 1.8 sheet, web at x = 100 + 534 k.
    Floating: the outer flange is 3 mm inside the skin. Mouse holes (R6 corners) where the
    stringers pass, 3 mm clear of the stringer's flange tips and top (1.76 mm at the R6 corners).
  - CLIP-101: L shear clip at every frame/stringer crossing (45), 1.6 sheet, 40 x 40 legs,
    40 tall: one leg on the -x face of the frame web, one on the +theta face of the stringer web.
  - Rivets: solid, D = 4 mm, domed (universal) head, shank through the stack plus 2 mm (a
    stand-in for the formed tail). Part number by grip, like the flat panel: RIVET-4-<grip>.
      skin to stringer: one row in each stringer flange, pitch 20 (5D), 10 mm (2.5D) from the
      flange edge and the stringer ends, kept 10 mm clear of each clip's footprint;
      clip legs: 2 rivets per leg, 10 mm (2.5D) from the leg edges, 20 mm apart.
  Every rivet hole is drilled (Ø4.0, the shank fills it) in the parts it passes through.

Planted problems (each is in the JSON with solid names and positions):
  1. pitch: stringer 3, bay 2: six rivets at 12 mm (3D) instead of 20.
  2. edge distance: the clip at frame 3 / stringer 6 has a stringer-leg rivet 4.8 mm (1.2D)
     from the leg end.
  3. thin frame: FRAME-401_004 is 1.0 mm sheet instead of 1.8 (same part number).
  4. sharp mouse holes: FRAME-401_002's mouse holes have no corner radius.
  5. near-duplicates: 2 clips are 2.0 mm sheet, still named CLIP-101; their rivets need a longer
     grip (RIVET-4-3.6 / RIVET-4-3.8 instead of 3.2 / 3.4).
  6. BOM duplicate: CLIP-102_001 is the same shape as a standard CLIP-101.
"""

import json
import math
from pathlib import Path

import cadquery as cq
from cadquery import Solid, Vector

OUT = Path(__file__).resolve().parent.parent / "samples" / "generated"

# ---------------------------------------------------------------- dimensions (mm, degrees)
R = 1975.0                    # outer skin radius
T_SKIN = 1.6
RI = R - T_SKIN               # inner skin surface
HALF_SPAN = 24.0              # panel spans -24..+24 deg about the crown
BAY, N_FRAMES, OVERHANG = 534.0, 5, 100.0
LENGTH = (N_FRAMES - 1) * BAY + 2 * OVERHANG        # 2336
FRAME_X = [OVERHANG + BAY * k for k in range(N_FRAMES)]

N_STRINGERS, STR_SPACING = 9, 170.0                 # spacing is arc length on the outer skin
STR_DTHETA = math.degrees(STR_SPACING / R)          # 4.93 deg
STR_THETA = [(i - (N_STRINGERS - 1) / 2) * STR_DTHETA for i in range(N_STRINGERS)]
T_STR, STR_H, STR_BF, STR_TF = 1.6, 30.0, 18.0, 12.0

T_FRAME, FRAME_GAP, FRAME_H, FRAME_F = 1.8, 3.0, 90.0, 22.0
MOUSE_CLEAR, MOUSE_R = 3.0, 6.0

T_CLIP, CLIP_LEG = 1.6, 40.0
CLIP_H0, CLIP_H1 = 6.0, 46.0  # radial extent, measured inward from the inner skin surface

D = 4.0                       # rivet diameter
PITCH, EDGE = 5 * D, 2.5 * D  # 20, 10
HEAD_D, HEAD_H, TAIL = 2 * D, 1.7, 2.0

# Planted problems: frames and stringers are numbered from 1.
PITCH_STRINGER, PITCH_BAY, PITCH_TIGHT, PITCH_COUNT = 3, 2, 3 * D, 6
EDGE_CLIP, EDGE_SHORT = (3, 6), 1.2 * D            # (frame, stringer)
THIN_FRAME, T_THIN = 4, 1.0
SHARP_FRAME = 2
THICK_CLIPS, T_THICK = [(2, 8), (4, 2)], 2.0
RENAMED_CLIP, RENAMED_PN = (1, 4), "CLIP-102"

# Stringer section in "canonical" crown coordinates (theta = 0, web centred on y = 0).
W = T_STR / 2
STR_Y_BOTTOM = -W + STR_BF    # free edge of the flange on the skin (+theta side): 17.2
STR_Y_TOP = W - STR_TF        # free edge of the top flange (-theta side): -11.2
RIVET_Y = STR_Y_BOTTOM - EDGE  # skin rivet row, 10 mm from the flange edge: 7.2


def box(x0, x1, y0, y1, z0, z1):
    return Solid.makeBox(x1 - x0, y1 - y0, z1 - z0, Vector(x0, y0, z0))


def fuse(*solids):
    s = solids[0]
    for o in solids[1:]:
        s = s.fuse(o)
    return s.clean()


def to_global(v, theta):
    """Canonical crown coordinates -> global: turn about X so the crown moves to angle theta."""
    t = math.radians(theta)
    x, y, z = v
    return (x, y * math.cos(t) + z * math.sin(t), -y * math.sin(t) + z * math.cos(t))


def place(shape, theta):
    """The same turn as to_global, applied to a shape built at the crown."""
    return shape.rotate(Vector(0, 0, 0), Vector(1, 0, 0), -theta)


def polar(r, theta):
    t = math.radians(theta)
    return (r * math.sin(t), r * math.cos(t))


def sector(r_in, r_out, th0, th1, x0, x1):
    """Curved sheet: radii r_in..r_out, angles th0..th1, along X from x0 to x1."""
    thm = (th0 + th1) / 2
    return (cq.Workplane("YZ", origin=(x0, 0, 0))
            .moveTo(*polar(r_out, th0)).threePointArc(polar(r_out, thm), polar(r_out, th1))
            .lineTo(*polar(r_in, th1)).threePointArc(polar(r_in, thm), polar(r_in, th0))
            .close().extrude(x1 - x0).val())


# ---------------------------------------------------------------- structure
def make_skin():
    return sector(RI, R, -HALF_SPAN, HALF_SPAN, 0, LENGTH)


def make_stringer(theta):
    """Z-section; the flange on the skin follows the skin's curvature so it sits on it exactly."""
    def zo(y):
        return math.sqrt(RI ** 2 - y ** 2)

    def zi(y):
        return math.sqrt((RI - T_STR) ** 2 - y ** 2)

    yb, yt, zt = STR_Y_BOTTOM, STR_Y_TOP, RI - STR_H
    ym_o, ym_i = (yb - W) / 2, (yb + W) / 2
    s = (cq.Workplane("YZ")
         .moveTo(-W, zo(-W)).threePointArc((ym_o, zo(ym_o)), (yb, zo(yb)))       # on the skin
         .lineTo(yb, zi(yb)).threePointArc((ym_i, zi(ym_i)), (W, zi(W)))         # flange top
         .lineTo(W, zt).lineTo(yt, zt).lineTo(yt, zt + T_STR).lineTo(-W, zt + T_STR)
         .close().extrude(LENGTH).val())
    return place(s, theta)


def mouse_hole_tool(xf, theta, sharp):
    """Cut-out around the stringer section, MOUSE_CLEAR all round, open at the frame's outer edge."""
    y0, y1 = STR_Y_TOP - MOUSE_CLEAR, STR_Y_BOTTOM + MOUSE_CLEAR
    tool = box(xf - 30, xf + 30, y0, y1, RI - STR_H - MOUSE_CLEAR, RI + 5)
    if not sharp:
        tool = cq.Workplane().add(tool).edges("|X").fillet(MOUSE_R).val()
    return place(tool, theta)


def make_frame(xf, t, sharp):
    """Z-section frame: outer flange towards +x (3 mm inside the skin), inner flange towards -x."""
    r_out = RI - FRAME_GAP
    r_in = r_out - FRAME_H
    a = HALF_SPAN
    frame = fuse(
        sector(r_in, r_out, -a, a, xf, xf + t),                       # web
        sector(r_out - t, r_out, -a, a, xf, xf + FRAME_F),            # outer flange
        sector(r_in, r_in + t, -a, a, xf + t - FRAME_F, xf + t),      # inner flange
    )
    return frame.cut(*[mouse_hole_tool(xf, th, sharp) for th in STR_THETA]).clean()


def make_clip(xf, theta, t):
    """L-clip on the -x side of the frame web and the +theta side of the stringer web."""
    z0, z1 = RI - CLIP_H1, RI - CLIP_H0
    on_frame = box(xf - t, xf, W, W + CLIP_LEG, z0, z1)
    on_stringer = box(xf - CLIP_LEG, xf, W, W + t, z0, z1)
    return place(fuse(on_frame, on_stringer), theta)


# ---------------------------------------------------------------- fasteners
def rivet(p, d, grip):
    """Solid rivet with a domed head. p = centre of the head's bearing face (on the stack's
    surface), d = unit direction into the stack. Built by revolving the half-section."""
    p, d = Vector(*p), Vector(*d).normalized()
    u = d.cross(Vector(0, 0, 1)) if abs(d.z) < 0.9 else d.cross(Vector(1, 0, 0))
    u = u.normalized()
    plane = cq.Plane(origin=p, xDir=u, normal=u.cross(d))     # local x = radial, local y = d
    a, h = HEAD_D / 2, HEAD_H
    rs = (a * a + h * h) / (2 * h)                             # sphere radius of the dome
    rm = 0.55 * a
    sm = -h + rs - math.sqrt(rs * rs - rm * rm)
    length = grip + TAIL
    return (cq.Workplane(plane)
            .moveTo(0, -h).threePointArc((rm, sm), (a, 0))
            .lineTo(D / 2, 0).lineTo(D / 2, length).lineTo(0, length).close()
            .revolve(360, (0, 0, 0), (0, 1, 0)).val())


def hole_tool(p, d, grip):
    p, d = Vector(*p), Vector(*d).normalized()
    return Solid.makeCylinder(D / 2, grip + 2, p - d * 1.0, d)


def skin_rivet_rows():
    """Rivet x positions along a stringer, as segments: [front, bay 1..4, aft].
    Kept EDGE clear of each clip footprint and frame web; bays are centred, ends start at EDGE."""
    keep_out = [(xf - CLIP_LEG - EDGE, xf + T_FRAME + EDGE) for xf in FRAME_X]
    front, x = [], EDGE
    while x <= keep_out[0][0] + 1e-9:
        front.append(x)
        x += PITCH
    bays = []
    for (_, lo), (hi, _) in zip(keep_out, keep_out[1:]):
        n = int((hi - lo) // PITCH) + 1
        start = lo + ((hi - lo) - (n - 1) * PITCH) / 2
        bays.append([round(start + PITCH * i, 3) for i in range(n)])
    aft, x = [], LENGTH - EDGE
    while x >= keep_out[-1][1] - 1e-9:
        aft.append(x)
        x -= PITCH
    return [front, *bays, aft[::-1]]


def r3(v):
    return [round(float(c), 3) for c in v]


# ---------------------------------------------------------------- build
def build():
    parts = []                # dicts: name, pn, solid, key
    holes: dict = {}          # part key -> hole tools to drill into it
    counts: dict = {}
    info = {"stringers": [], "frames": [], "clips": [], "rivets_by_role": {}}
    defects = []

    def add(pn, solid, key=None):
        counts[pn] = counts.get(pn, 0) + 1
        name = f"{pn}_{counts[pn]:03d}"
        parts.append({"name": name, "pn": pn, "solid": solid, "key": key})
        return name

    def add_rivet(p, d, grip, through, role):
        name = add(f"RIVET-4-{grip:.1f}", rivet(p, d, grip))
        for k in through:
            holes.setdefault(k, []).append(hole_tool(p, d, grip))
        info["rivets_by_role"][role] = info["rivets_by_role"].get(role, 0) + 1
        return name

    add("SKIN-001", make_skin(), key="skin")

    # Stringers and the skin-to-stringer rivet rows.
    rows = skin_rivet_rows()
    for si, th in enumerate(STR_THETA, start=1):
        sname = add("STRINGER-301", make_stringer(th), key=f"str{si}")
        segs = [list(s) for s in rows]
        tight = []
        if si == PITCH_STRINGER:
            bay = segs[PITCH_BAY]
            i0 = len(bay) // 2 - 2
            x0 = bay[i0]
            span = (PITCH_COUNT - 1) * PITCH_TIGHT                   # 60 mm = 3 normal gaps
            n_replaced = round(span / PITCH) + 1                     # 4 rivets
            tight = [round(x0 + PITCH_TIGHT * i, 3) for i in range(PITCH_COUNT)]
            bay[i0:i0 + n_replaced] = tight
        phi = th + math.degrees(math.atan2(RIVET_Y, RI))               # angle of the rivet row
        d = (0, -math.sin(math.radians(phi)), -math.cos(math.radians(phi)))
        tight_names = []
        for x in [x for s in segs for x in s]:
            p = (x, *polar(R, phi))                                    # head on the outer skin
            n = add_rivet(p, d, T_SKIN + T_STR, ["skin", f"str{si}"], "skin_to_stringer")
            if x in tight:
                tight_names.append({"name": n, "x": round(x, 3), "head_point": r3(p)})
        info["stringers"].append({"name": sname, "index": si, "theta_deg": round(th, 4),
                                  "rivet_row_theta_deg": round(phi, 4),
                                  "skin_rivets": sum(len(s) for s in segs)})
        if tight:
            defects.append({
                "id": 1, "type": "rivet_pitch", "check": "skin-to-stringer rivet pitch",
                "where": f"{sname} (stringer {si}), bay {PITCH_BAY} between frames {PITCH_BAY} and "
                         f"{PITCH_BAY + 1}, x = {tight[0]:.1f}..{tight[-1]:.1f}",
                "solids": [sname, "SKIN-001_001"] + [t["name"] for t in tight_names],
                "rivets": tight_names,
                "value_mm": PITCH_TIGHT, "value_d": PITCH_TIGHT / D,
                "nominal_mm": PITCH, "nominal_d": PITCH / D,
                "detail": f"{PITCH_COUNT} rivets at {PITCH_TIGHT:g} mm (3D) pitch, 5 gaps; the "
                          f"neighbouring rivets are {PITCH:g} mm away on either side."})

    # Frames, clips and clip rivets.
    for fi, xf in enumerate(FRAME_X, start=1):
        tf = T_THIN if fi == THIN_FRAME else T_FRAME
        sharp = fi == SHARP_FRAME
        fname = add("FRAME-401", make_frame(xf, tf, sharp), key=f"frame{fi}")
        info["frames"].append({"name": fname, "index": fi, "x_web": [xf, round(xf + tf, 3)],
                               "thickness": tf, "mouse_hole_corner_radius": 0.0 if sharp else MOUSE_R})
        if fi == THIN_FRAME:
            defects.append({
                "id": 3, "type": "thin_wall", "check": "minimum wall thickness",
                "where": f"{fname} (frame {fi}) at x = {xf:g}",
                "solids": [fname], "value_mm": T_THIN, "nominal_mm": T_FRAME,
                "detail": f"made from {T_THIN} mm sheet instead of {T_FRAME} mm, same part number. "
                          "Its clip rivets stay RIVET-4-3.4 (sized for 1.8 mm), so their shanks stand "
                          "0.8 mm further proud: a knock-on, not a separate defect."})
        if sharp:
            mh = []
            for si, th in enumerate(STR_THETA, start=1):
                y0, y1 = STR_Y_TOP - MOUSE_CLEAR, STR_Y_BOTTOM + MOUSE_CLEAR
                zc = RI - STR_H - MOUSE_CLEAR
                mh.append({"stringer": si, "inner_corners": [r3(to_global((xf, y0, zc), th)),
                                                             r3(to_global((xf, y1, zc), th))]})
            defects.append({
                "id": 4, "type": "sharp_corner", "check": "internal corner radius",
                "where": f"{fname} (frame {fi}) at x = {xf:g}, all {N_STRINGERS} mouse holes",
                "solids": [fname], "value_mm": 0.0, "nominal_mm": MOUSE_R,
                "mouse_holes": mh,
                "detail": f"mouse-hole inner corners are sharp (no radius) instead of R{MOUSE_R:g}; "
                          "2 corners per hole, 18 in all. Corner points are at the web's -x face."})

        for si, th in enumerate(STR_THETA, start=1):
            pos = (fi, si)
            tc = T_THICK if pos in THICK_CLIPS else T_CLIP
            pn = RENAMED_PN if pos == RENAMED_CLIP else "CLIP-101"
            ckey = f"clip{fi}.{si}"
            cname = add(pn, make_clip(xf, th, tc), key=ckey)
            info["clips"].append({"name": cname, "frame": fi, "stringer": si, "thickness": tc,
                                  "x_frame_web": xf, "theta_deg": round(th, 4)})
            rivets = []
            # leg on the frame web: head on the clip, pointing +x
            for h in (CLIP_H0 + EDGE, CLIP_H1 - EDGE):
                p = to_global((xf - tc, W + CLIP_LEG - EDGE, RI - h), th)
                rivets.append(add_rivet(p, to_global((1, 0, 0), th), tc + T_FRAME,
                                        [ckey, f"frame{fi}"], "clip_to_frame"))
            # leg on the stringer web: head on the clip, pointing -theta
            far = xf - CLIP_LEG + (EDGE_SHORT if pos == EDGE_CLIP else EDGE)
            for x in (xf - EDGE, far):
                p = to_global((x, W + tc, RI - CLIP_H0 - EDGE), th)
                n = add_rivet(p, to_global((0, -1, 0), th), tc + T_STR,
                              [ckey, f"str{si}"], "clip_to_stringer")
                rivets.append(n)
                if pos == EDGE_CLIP and x == far:
                    leg_end = to_global((xf - CLIP_LEG, W + tc, RI - CLIP_H0 - EDGE), th)
                    defects.append({
                        "id": 2, "type": "edge_distance", "check": "rivet edge distance",
                        "where": f"{cname} at frame {fi} / stringer {si}, the leg on the stringer web",
                        "solids": [cname, n, info["stringers"][si - 1]["name"]],
                        "rivet": n, "head_point": r3(p), "leg_end_point": r3(leg_end),
                        "value_mm": EDGE_SHORT, "value_d": EDGE_SHORT / D,
                        "nominal_mm": EDGE, "nominal_d": EDGE / D,
                        "detail": f"hole centre {EDGE_SHORT:g} mm (1.2D) from the leg end; every other "
                                  f"clip and stringer-flange rivet is {EDGE:g} mm (2.5D). The hole also "
                                  f"moves {EDGE - EDGE_SHORT:g} mm in the stringer web."})
            info["clips"][-1]["rivets"] = rivets
            if pos in THICK_CLIPS:
                defects.append({
                    "id": 5, "type": "near_duplicate", "check": "similar parts / BOM",
                    "where": f"{cname} at frame {fi} / stringer {si}",
                    "solids": [cname] + rivets, "value_mm": T_THICK, "nominal_mm": T_CLIP,
                    "detail": f"{T_THICK} mm sheet instead of {T_CLIP} mm, same part number CLIP-101. "
                              "Its rivets have a longer grip: RIVET-4-3.6 in the stringer leg and "
                              "RIVET-4-3.8 in the frame leg (3.2 / 3.4 on standard clips)."})
            if pos == RENAMED_CLIP:
                defects.append({
                    "id": 6, "type": "bom_duplicate", "check": "same shape, different part number",
                    "where": f"{cname} at frame {fi} / stringer {si}",
                    "solids": [cname], "value": RENAMED_PN, "nominal": "CLIP-101",
                    "detail": "geometrically identical to a standard CLIP-101 (1.6 mm, same holes) "
                              "but carries its own part number."})

    # Drill: every part takes the hole tools of the rivets that pass through it.
    for part in parts:
        tools = holes.get(part["key"]) if part["key"] else None
        s = part["solid"]
        if tools:
            s = s.cut(*tools).clean()
        solids = s.Solids()
        if len(solids) != 1 or not solids[0].isValid():
            raise RuntimeError(f"{part['name']}: not one valid solid after drilling "
                               f"({len(solids)} solids)")
        part["solid"] = solids[0]
        part["holes"] = len(tools) if tools else 0
    for st in info["stringers"]:
        st["holes"] = next(p["holes"] for p in parts if p["name"] == st["name"])
    defects.sort(key=lambda d: d["id"])
    return parts, counts, info, defects


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    parts, counts, info, defects = build()
    assy = cq.Assembly(name="FUSELAGE-CROWN-PANEL")
    for p in parts:
        assy.add(p["solid"], name=p["name"])
    step = OUT / "fuselage_panel.step"
    assy.export(str(step))

    clips = info["clips"]
    std = [c["name"] for c in clips if c["thickness"] == T_CLIP and c["name"].startswith("CLIP-101")]
    renamed = [c["name"] for c in clips if c["name"].startswith(RENAMED_PN)]
    thick = [c["name"] for c in clips if c["thickness"] == T_THICK]
    frames = info["frames"]
    stringers = info["stringers"]
    edge_clip = next(c["name"] for c in clips if (c["frame"], c["stringer"]) == EDGE_CLIP)
    truth = {
        "file": step.name,
        "units": "mm",
        "solids": len(parts),
        "groups_by_part_number": dict(sorted(counts.items())),
        "layout": {
            "axis": "X; fuselage axis through y = z = 0, +Z up; theta from +Z towards +Y",
            "skin": {"name": "SKIN-001_001", "outer_radius": R, "thickness": T_SKIN,
                     "theta_deg": [-HALF_SPAN, HALF_SPAN], "x": [0.0, LENGTH],
                     "holes": next(p["holes"] for p in parts if p["name"] == "SKIN-001_001")},
            "frames": frames,
            "frame_section": {"web_depth": FRAME_H, "flange": FRAME_F, "gap_to_skin": FRAME_GAP,
                              "mouse_hole_corner_radius": MOUSE_R,
                              "mouse_hole_clearance": {
                                  "sides_and_depth": MOUSE_CLEAR,
                                  "at_R6_corners": round(MOUSE_R - math.hypot(MOUSE_R - MOUSE_CLEAR,
                                                                              MOUSE_R - MOUSE_CLEAR), 3),
                                  "note": "the corner fillets come closer to the stringer's flange "
                                          "tips; frame 2 (sharp corners) keeps the full clearance"}},
            "stringers": stringers,
            "stringer_section": {"height": STR_H, "skin_flange": STR_BF, "top_flange": STR_TF,
                                 "thickness": T_STR, "spacing_arc_on_skin": STR_SPACING,
                                 "spacing_deg": round(STR_DTHETA, 4)},
            "clip_section": {"leg": CLIP_LEG, "height": CLIP_H1 - CLIP_H0,
                             "radial_range_from_inner_skin": [CLIP_H0, CLIP_H1]},
            "clips": clips,
            "rivets": {"diameter": D, "head": f"domed, {HEAD_D:g} x {HEAD_H:g}",
                       "pitch_nominal": PITCH, "edge_distance_nominal": EDGE,
                       "by_role": info["rivets_by_role"],
                       "skin_row_x_positions": [[round(x, 3) for x in s] for s in skin_rivet_rows()],
                       "note": "Skin rows stop 10 mm short of each clip footprint and frame web, so the "
                               "gap across a frame (68-86 mm) is a keep-out, not a pitch defect."},
        },
        "expected_shape_groups": [
            {"group": "standard clips", "count": len(std) + len(renamed), "members": std + renamed,
             "note": f"{len(std)} CLIP-101 plus the renamed copy {renamed[0]}, identical shapes "
                     f"(rotated copies). {edge_clip} has one hole moved 5.2 mm; similarity ignores holes."},
            {"group": "thick clips", "count": len(thick), "members": thick,
             "note": "2.0 mm instead of 1.6 mm, same part number: near-duplicates of the standard clips."},
            {"group": "frames", "count": len(frames), "members": [f["name"] for f in frames],
             "note": f"{frames[THIN_FRAME - 1]['name']} is 1.0 mm sheet instead of 1.8 "
                     f"(a thickness difference); {frames[SHARP_FRAME - 1]['name']} differs only in its "
                     "mouse-hole corners (a cut-out detail)."},
            {"group": "stringers", "count": len(stringers), "members": [s["name"] for s in stringers],
             "note": "Rotated copies of one section. Stringer 3 has 2 extra flange holes (the pitch "
                     "defect); stringer 6 has one web hole moved 5.2 mm (the edge-distance defect)."},
            {"group": "rivets", "note": "One shape per grip: RIVET-4-3.2 (skin to stringer, standard "
                     "clip to stringer), RIVET-4-3.4 (standard clip to frame), RIVET-4-3.6 and "
                     "RIVET-4-3.8 (the thick clips). Shanks differ by 0.2-0.6 mm in length, so a "
                     "similarity search may group them together."},
        ],
        "defects": defects,
    }
    (OUT / "fuselage_panel.json").write_text(json.dumps(truth, indent=2))
    print(json.dumps({"solids": truth["solids"], "groups": truth["groups_by_part_number"]}, indent=1))


if __name__ == "__main__":
    main()
