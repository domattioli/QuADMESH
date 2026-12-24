"""Measures of scripts/mesh_measures.py on hand-made quads."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from mesh_measures import lost_points, measure

SQUARE = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], float)
QUAD = np.array([[0, 1, 2, 3]])


def run(points, elements=QUAD, area=1.0):
    return measure(points, elements, points, area, 1e-6)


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
