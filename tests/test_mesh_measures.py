"""Measures of scripts/mesh_measures.py on hand-made quads."""
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import compare_meshers as cm
from mesh_measures import (
    choose,
    faults,
    lost_points,
    measure,
    orient,
    overlaps,
    reference,
    sicn_stats,
    signed_areas,
)

SQUARE = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], float)
QUAD = np.array([[0, 1, 2, 3]])


def ref_of(points, area=None):
    """Reference of the unit square, or of a box ``area`` wide and 1 high."""
    w = area or 1.0
    box = np.array([(0, 0), (w, 0), (w, 1), (0, 1)], float)
    return reference(box, np.array([[0, 1, 2, -1], [0, 2, 3, -1]]), 1e-6, 1e-4)


def run(points, elements=QUAD, area=1.0):
    return measure(points, elements, ref_of(points, area))


def grid(n):
    g = np.linspace(0, 1, n + 1)
    points = np.array([(x, y) for y in g for x in g])
    row = n + 1
    quads = [[j * row + i, j * row + i + 1, (j + 1) * row + i + 1, (j + 1) * row + i]
             for j in range(n) for i in range(n)]
    return points, np.array(quads)


@pytest.mark.parametrize("elements", [QUAD, QUAD[:, ::-1]])
def test_square_in_either_orientation(elements):
    m = run(SQUARE, elements)
    assert (m["angle_min"], m["angle_max"]) == pytest.approx((90, 90))
    assert m["jac_min"] == pytest.approx(1)
    assert (m["not_convex"], m["folded"], m["lost_points"]) == (0, 0, 0)
    assert m["area_error"] == pytest.approx(0)


def test_reflex_quad():
    m = run(np.array([(0, 0), (2, 0), (0.5, 0.5), (0, 2)], float))
    assert m["angle_max"] > 180
    assert m["jac_min"] < 0
    assert (m["not_convex"], m["folded"]) == (1, 0)


def test_folded_quad_among_good_ones():
    points = np.array([(0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (2, 1), (3, 1)], float)
    elements = np.array([[0, 1, 5, 4], [1, 2, 6, 5], [2, 6, 7, 3]])  # last is clockwise
    m = run(points, elements, area=3.0)
    assert (m["folded"], m["not_convex"]) == (1, 1)


def test_lost_point_on_a_wall_without_thickness():
    wanted = np.vstack([SQUARE, SQUARE[1]])  # two input points at one place
    assert lost_points(wanted, SQUARE, QUAD, 1e-6) == 1
    assert lost_points(SQUARE, SQUARE, QUAD, 1e-6) == 0


def test_reversed_quad_in_a_grid_has_negative_sicn():
    points, elements = grid(4)
    elements[5] = elements[5, ::-1]
    elements, folded = orient(points, elements)
    stats = sicn_stats(np.ones(len(elements)), signed_areas(points, elements))
    assert (folded, stats["sicn_min"], stats["sicn_below_02"]) == (1, -1, 1 / 16)


def test_valence_share_and_area_error():
    points, elements = grid(4)
    m = run(points, elements)
    assert (m["valence4_pct"], m["area_error"], m["outline_distance"]) == (100, 0, 0)
    assert (m["corners_lost"], m["lost_points"]) == (0, 0)
    short = run(points, elements[:-1])
    assert short["area_error"] == pytest.approx(1 / 16)
    assert short["corners_lost"] == 1
    assert short["outline_distance"] == pytest.approx(0.25 / np.sqrt(2), rel=0.05)


def test_mixed_mesh_rates_the_quads_only():
    points = np.array([(0, 0), (1, 0), (1, 1), (0, 1), (2, 0)], float)
    elements = np.array([[0, 1, 2, 3], [1, 4, 2, -1]])
    ref = reference(points, np.array([[0, 1, 3, -1], [1, 4, 2, -1], [1, 2, 3, -1]]), 1e-6, 1e-4)
    m = measure(points, elements, ref)
    assert (m["elements"], m["triangles"]) == (2, 1)
    assert (m["jac_min"], m["angle_min"]) == pytest.approx((1, 90))


def test_size_choice_takes_valid_before_near():
    assert choose([(100, False), (80, True), (130, True)], 100) == 1
    assert choose([(100, False), (80, False)], 100) == 0


def test_search_reports_the_nearest_valid_size():
    cfg = {"factor_min": 0.25, "factor_max": 4.0, "factor_steps": 6, "scan_factor": 1.5,
           "scan_steps": 4, "count_tolerance": 0.1}
    ref = ref_of(SQUARE)

    def build(factor):
        points, elements = grid(max(round(4 / factor), 1))
        if len(elements) == 16:  # the size on target is folded
            elements[0] = elements[0, ::-1]
        return points, elements, {}

    _, count, valid = cm.search(build, ref, 16, cfg)[:3]
    assert valid and count != 16


def test_a_failing_row_or_measure_does_not_stop_the_run():
    cfg = {"meshes": {"admesh": [], "bundled": ["m"]},
           "run": {"repeats": 1, "point_tolerance": 1e-6, "corner_tolerance": 1e-4,
                   "count_tolerance": 0.1, "factor_min": 0.5, "factor_max": 2.0,
                   "factor_steps": 2, "scan_factor": 1.5, "scan_steps": 2}}
    points = SQUARE
    tris = np.array([[0, 1, 2, -1], [0, 2, 3, -1]])

    def stub(tool, *args, **kwargs):
        meta = {"seconds": 1.0, "note": {}}
        if tool == "bundled":
            return points, tris, meta
        if tool == "quadmesh":
            return points, QUAD, meta
        if tool == "sicn":
            raise RuntimeError("no measure here")
        raise ValueError(f"{tool} broke")

    result = cm.compare("m", stub, cfg)
    assert result["status"] == "ok"
    assert result["table1"]["QuADMESH default"]["status"] == "not measured"
    assert result["table1"]["HOHQMesh"]["status"] == "failed"
    assert len(result["table1"]) == len(cm.ROWS)
    assert "not measured" in "\n".join(cm.markdown_table(result["table1"]))


def test_timeout_kills_the_grandchild(tmp_path):
    mark = tmp_path / "late"
    child = f"import time, pathlib; time.sleep(1); pathlib.Path({str(mark)!r}).touch()"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    with pytest.raises(subprocess.TimeoutExpired):
        cm.run_group([sys.executable, "-c", parent], None, 0.5)
    time.sleep(1.5)
    assert not mark.exists()


def test_overlap_is_a_fault():
    points, elements = grid(4)
    ref = ref_of(SQUARE)
    assert not overlaps(points, elements)
    assert faults(points, elements, ref) == []
    hole = np.delete(elements, 5, axis=0)
    assert not overlaps(points, hole)
    assert overlaps(points, np.vstack([elements, elements[5]]))  # one quad twice
    # Limit of the rule: a second sheet on its own points is not seen.
    two = np.vstack([points, points[elements[5]]])
    extra = np.arange(len(points), len(two))
    sheet = np.vstack([elements, extra])
    assert not overlaps(two, sheet)
