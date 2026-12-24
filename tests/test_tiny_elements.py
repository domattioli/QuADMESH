"""Tiny elements far from the coordinate origin.

Coordinates in degrees are near 100 while an element can be 1e-6 wide. A
shoelace formula on absolute coordinates then subtracts products near 1e3 to
get an area near 1e-12, so the sign is noise. Areas must be measured from a
vertex of the polygon.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import tri2quad
from quadmesh._tri_removal import _signed_area
from quadmesh.cleanup_boundary_quads import _outline_change
from quadmesh.pipeline import interior_triangle_rows
from quadmesh.quad_layers import _polygon_area
from quadmesh.quality_report import count_concave_quads
from quadmesh.tri2quad import _match_tris_to_quads

sys.path.insert(0, str(Path(__file__).parent))
import _validity as val  # noqa: E402

FAR = np.array([-75.0, 35.0])
SIZE = 2e-7


def _tiny_squares(n=40):
    """``n`` counter-clockwise squares of side ``SIZE``, turned at random."""
    a = np.random.default_rng(0).uniform(0, 2 * np.pi, n)[:, None] + np.arange(4) * np.pi / 2
    return FAR + SIZE / np.sqrt(2) * np.stack([np.cos(a), np.sin(a)], axis=-1)


@pytest.mark.parametrize("kwargs", [{}, {"convex_quads": False}, {"fan_valence4": True}])
def test_no_interior_triangle_when_edges_are_a_millionth_of_a_degree(kwargs):
    """The conversion gives the elements it gives for the same mesh at normal size."""
    points, tris = val.random_mesh(3)
    edge = np.median(np.hypot(*(points[tris[:, 0]] - points[tris[:, 1]]).T))

    def convert(xy):
        return tri2quad(CHILmesh(tris.copy(), np.c_[xy, np.zeros(len(xy))]), **kwargs)

    tiny = convert(points * 1e-6 / edge + FAR)
    assert interior_triangle_rows(tiny) == []
    assert tiny.n_elems == convert(points).n_elems


@pytest.mark.parametrize("area", [_signed_area, _polygon_area])
def test_area_keeps_its_digits(area):
    for square in _tiny_squares():
        assert area(square) == pytest.approx(SIZE**2, rel=1e-6, abs=0)
        assert area(square[::-1]) == pytest.approx(-SIZE**2, rel=1e-6, abs=0)


def test_outline_change_keeps_its_digits():
    around = {0: [3, 1], 1: [0, 2]}
    for square in _tiny_squares():
        got = _outline_change(0, 0, (1,), around, square)
        assert got == pytest.approx(SIZE**2 / 2, rel=1e-6, abs=0)


def test_tiny_squares_are_not_counted_as_concave():
    """Clockwise input: the counter must see the orientation to turn it around."""
    squares = _tiny_squares()[:, ::-1]
    rows = np.arange(4 * len(squares)).reshape(-1, 4)
    assert count_concave_quads(squares.reshape(-1, 2), rows) == 0


def test_tiny_pairs_become_counter_clockwise_quads():
    for square in _tiny_squares():
        (quad,), left = _match_tris_to_quads(np.array([[0, 1, 2], [0, 2, 3]]), square)
        assert left == []
        xy = square[list(quad)] - square[0]
        assert _signed_area(xy) > 0
