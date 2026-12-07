"""The saved design-for-manufacture workflows, replayed with no model in the loop.

Each check must find exactly the problem planted in the sensor housing (answer key
sensor_housing.json) and must pass a part that has no such problem.
"""

import pytest

from conftest import answer_key, run_workflow


def highlighted_faces(run) -> list:
    return [f for v in run["viewer"] if v["op"] == "highlight" for f in v["result"]["face_ids"]]


# --------------------------------------------------------------------- hole plate oracle

def test_hole_plate_has_fifty_six_mm_holes(hole_plate):
    from ops import OPS
    holes = OPS["get_features"](hole_plate, of="solid:1", kind="hole")
    key = answer_key("hole_plate")
    assert len(holes) == key["holes"]
    assert {h["diameter"] for h in holes} == {key["hole_diameter"]}


def test_hole_plate_edge_distance(hole_plate):
    expected = answer_key("hole_plate")["expected"]
    run = run_workflow(hole_plate, "edge-distance")
    assert run["results"]["checked"]["count"] == expected["edge_under_2D"]
    assert min(r["margin"] for r in run["results"]["rows"]) == pytest.approx(expected["min_edge"], abs=0.01)


def test_hole_plate_hole_spacing(hole_plate):
    expected = answer_key("hole_plate")["expected"]
    run = run_workflow(hole_plate, "hole-spacing")
    assert run["results"]["low"]["count"] == expected["pitch_under_4D"]
    assert min(r["distance"] for r in run["results"]["near"]) == pytest.approx(expected["min_pitch"], abs=0.01)


# --------------------------------------------------------------------- sensor housing

def test_thin_walls_finds_only_rib_2(housing):
    key = answer_key("sensor_housing")
    rib_x0, rib_x1 = key["compartments_x"]["2"][1], key["compartments_x"]["3"][0]
    run = run_workflow(housing, "thin-walls")
    regions = run["table"]
    assert len(regions) == 1
    (region,) = regions
    assert region["min"] == pytest.approx(0.8, abs=0.02)
    assert rib_x0 - 0.1 <= region["center"][0] <= rib_x1 + 0.1


def test_edge_distance_finds_only_the_hole_near_the_flange_end(housing):
    hole = answer_key("sensor_housing")["holes"]["right_edge"]
    run = run_workflow(housing, "edge-distance")
    kept = run["results"]["checked"]["kept"]
    assert len(kept) == 1
    assert kept[0]["center"][:2] == pytest.approx(hole["center"], abs=0.01)
    assert kept[0]["margin"] / kept[0]["diameter"] == pytest.approx(hole["edge_distance_D"], abs=0.01)
    assert highlighted_faces(run), "the failing hole must be highlighted"


def test_hole_spacing_finds_only_the_planted_pair(housing):
    holes = answer_key("sensor_housing")["holes"]
    run = run_workflow(housing, "hole-spacing")
    centre_of = {h["ref"]: h["center"] for h in run["results"]["holes"]}
    centres = sorted(tuple(round(c, 1) for c in centre_of[r["ref"]][:2]) for r in run["results"]["low"]["kept"])
    assert centres == sorted([tuple(holes["left_a"]["center"]), tuple(holes["left_extra"]["center"])])
    assert run["results"]["low"]["kept"][0]["distance"] == pytest.approx(8.0, abs=0.01)


# --------------------------------------------------------------------- a part that passes

@pytest.mark.parametrize("name, failures", [
    ("thin-walls", lambda r: r["table"]),
    ("edge-distance", lambda r: r["results"]["checked"]["kept"]),
    ("hole-spacing", lambda r: r["results"]["low"]["kept"]),
])
def test_floor_panel_passes_every_check(floor_panel, name, failures):
    assert failures(run_workflow(floor_panel, name)) == []


# --------------------------------------------------------------------- sensor housing, revision B

def test_rev_b_passes_the_wall_check(housing_rev_b):
    assert answer_key("sensor_housing_rev_b")["nominal"]["rib_2"] == 1.2
    run = run_workflow(housing_rev_b, "thin-walls")
    assert not run.get("error") and not run["table"]


def test_rev_b_keeps_the_other_planted_problems(housing_rev_b):
    hole = answer_key("sensor_housing_rev_b")["holes"]["right_edge"]
    kept = run_workflow(housing_rev_b, "edge-distance")["results"]["checked"]["kept"]
    assert [k["center"][:2] for k in kept] == [pytest.approx(hole["center"], abs=0.01)]
