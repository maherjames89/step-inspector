"""Wall thickness and shape similarity against the answer keys."""

import pytest

from conftest import answer_key
from ops import OPS, ToolError


def test_floor_panel_thickness_range(floor_panel):
    expected = answer_key("floor_panel")["expected_thickness"]
    wt = OPS["wall_thickness"](floor_panel, of="solid:1")
    assert wt["min"] == pytest.approx(expected["min"], abs=0.05)
    assert wt["typical"] == pytest.approx(expected["base"], abs=0.05)
    # The pads' 15 mm ramps are sloped faces, read along the normal: up to ~2% high.
    assert wt["max"] == pytest.approx(expected["max"], rel=0.025)


def test_thickness_highlight_range_is_half_open(housing):
    """[min, max): the 0.8 mm rib is under 1, and the 3.0 mm walls fall in [3.0, 3.1), not
    in [2.9, 3.0) (they once measured 2.999 and leaked into the band below)."""
    def area(lo, hi):
        return OPS["wall_thickness"](housing, of="solid:1", highlight_min=lo, highlight_max=hi)["highlighted"]["area_mm2"]

    under_1 = OPS["wall_thickness"](housing, of="solid:1", highlight_max=1.0)["highlighted"]
    assert under_1["range"] == [None, 1.0] and len(under_1["regions"]) == 1
    assert area(3.0, 3.1) > 100 * area(2.9, 3.0)


def test_thickness_rejects_an_empty_range(housing):
    with pytest.raises(ToolError):
        OPS["wall_thickness"](housing, of="solid:1", highlight_min=3, highlight_max=1)


def _tie_ids(panel):
    return {s["name"]: s["id"] for s in panel.solids if s["name"].startswith("TIE-201")}


def test_similar_finds_all_shear_ties_and_nothing_else(stringer_panel):
    ties = _tie_ids(stringer_panel)
    res = OPS["find_similar"](stringer_panel, solid_id=ties["TIE-201_001"])
    assert set(res["match_ids"]) == set(ties.values())
    assert res["names_in_group"] == {"TIE-201": 12}


def test_similar_separates_the_planted_thick_ties(stringer_panel):
    """The two 2.0 mm ties (same part number as the 1.6 mm ones) score clearly lower and
    fall out of the group, as near misses, when only near-identical shapes are asked for."""
    ties = _tie_ids(stringer_panel)
    thick = {ties["TIE-201_005"], ties["TIE-201_008"]}
    res = OPS["find_similar"](stringer_panel, solid_id=ties["TIE-201_001"], min_score=0.95)
    assert res["count"] == 10
    assert thick.isdisjoint(res["match_ids"])
    assert thick <= {r["solid_id"] for r in res["near_misses"]}


def test_sizes_are_exact_even_after_meshing(housing):
    from kernel import query
    housing.mesh                                  # meshing used to pad the box by 0.02 mm
    box = query.bounding_box(housing.shape)
    assert [round(h - lo, 6) for lo, h in zip(box["min"], box["max"])] == [120.0, 80.0, 40.0]
