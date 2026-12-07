"""Loading a STEP file: structure, names and the ID-order invariant.

Face, edge and solid IDs are 1-based positions; the mesh the browser draws, the model tree
and every tool rely on them being identical. These tests pin that down.
"""

from collections import Counter

import geometry as g
import ops
from conftest import Model, SAMPLES, answer_key


def test_single_parts_have_one_solid(hole_plate, floor_panel, housing):
    assert [len(m.solids) for m in (hole_plate, floor_panel, housing)] == [1, 1, 1]
    assert len(housing.faces) == 42


def test_assembly_keeps_step_part_names(stringer_panel):
    key = answer_key("stringer_frame_panel")
    assert len(stringer_panel.solids) == key["solids"]
    names = Counter(ops._base_name(s["name"]) for s in stringer_panel.solids)
    assert dict(names) == key["groups_by_part_number"]


def test_every_face_belongs_to_exactly_one_solid(stringer_panel):
    owners = Counter(fid for s in stringer_panel.solids for fid in s["faceIds"])
    assert set(owners) == set(range(1, len(stringer_panel.faces) + 1))
    assert max(owners.values()) == 1


def test_mesh_has_one_entry_per_face_keyed_by_face_id(housing):
    assert sorted(housing.mesh) == list(range(1, len(housing.faces) + 1))
    for face in housing.mesh.values():
        assert len(face["positions"]) % 3 == 0 and len(face["indices"]) % 3 == 0


def test_ids_are_stable_across_loads(housing):
    """A second, independent parse numbers faces identically (same type and area per ID)."""
    again = Model(str(SAMPLES / "sensor_housing.step"))

    def signature(m):
        return [(g.surface_type(f), round(g.area(f), 3)) for f in m.faces]

    assert signature(again) == signature(housing)
