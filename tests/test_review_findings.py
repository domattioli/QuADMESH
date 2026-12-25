"""Defects found in review, each with the smallest mesh that shows it."""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from chilmesh import CHILmesh

from quadmesh.post_process import post_process_routine, truss_smoother
from quadmesh.repair import repair_mesh

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _validity as val  # noqa: E402

#: Sixteen quads in the corner of a square. Row 12 is a dart: valid area, one
#: corner of more than 180 degrees.
DART_XY = [
    [0.0, 0.0], [0.125, 0.0], [0.25, 0.0], [0.375, 0.0], [0.5, 0.0], [0.0, 0.5],
    [0.0, 0.375], [0.0, 0.25], [0.0, 0.125], [0.226, 0.4937], [0.5313, 0.3983],
    [0.1607, 0.2086], [0.4983, 0.5991], [0.3097, 0.1661], [0.3824, 0.3999],
    [0.3437, 0.5407], [0.2451, 0.3121], [0.4221, 0.2625], [0.4363, 0.1328],
    [0.3288, 0.4762], [0.2401, 0.1249], [0.4866, 0.16], [0.5704, 0.2052],
    [0.0, 0.1875], [0.1875, 0.0], [0.4375, 0.0],
]
DART_ROWS = [
    [12, 14, 17, 10], [15, 19, 14, 12], [19, 9, 16, 14], [14, 16, 13, 17],
    [10, 17, 21, 22], [11, 20, 13, 16], [18, 21, 17, 13], [0, 1, 11, 8],
    [7, 11, 16, 6], [5, 6, 16, 9], [3, 25, 21, 18], [2, 3, 18, 13],
    [11, 2, 13, 20], [7, 23, 8, 11], [1, 24, 2, 11], [4, 22, 21, 25],
]


def test_spring_smoothing_does_not_make_a_dart_cross_itself():
    """The step limit compares the smallest corner sine only. A dart can end
    with a better smallest corner and still turn into a crossed quad."""
    xy = np.c_[np.array(DART_XY), np.zeros(len(DART_XY))]
    mesh = CHILmesh(np.array(DART_ROWS), xy)
    assert val.defects(mesh.points, mesh.connectivity_list) == {}
    out = truss_smoother(mesh)
    assert val.defects(out.points, out.connectivity_list) == {}


def test_post_process_keeps_a_protected_interior_vertex():
    """A 2-by-2 quad grid whose centre is protected and not at the mean of its
    neighbours, so that smoothing would move it."""
    x, y = np.meshgrid(np.arange(3.0), np.arange(3.0))
    xy = np.c_[x.ravel(), y.ravel(), np.zeros(9)]
    xy[4, :2] = 1.3, 1.2
    rows = np.array([[a, a + 1, a + 4, a + 3] for a in (0, 1, 3, 4)])
    out = post_process_routine(
        CHILmesh(rows, xy), preserve_boundary=True, protected_points=xy[[4], :2])
    assert np.hypot(*(out.points[:, :2] - [1.3, 1.2]).T).min() < 1e-12


def test_repair_keeps_the_dart_that_fits_its_neighbours():
    """Four points in a dart position have three simple orders. When a wrong one
    stands before the right one, repair must not keep the wrong one: that loses
    vertex 2, a corner of the domain, and three quarters of the area."""
    pts = np.array([[0, 0, 0], [4, 0, 0], [2, 4, 0], [2, 1, 0]], dtype=float)
    conn = np.array([[0, 1, 2, 3], [0, 1, 3, 2], [1, 2, 3, 1]])
    out, _ = repair_mesh(conn, pts)
    assert set(range(4)) <= set(out.ravel().tolist())


def test_repair_does_not_cut_away_a_quad_that_holds_an_extra_triangle():
    """A square and one of its halves overlap. Two sides are then used twice, so
    the outline of the pair is only the other half. Repair must not remesh that:
    it loses half the square and the corner at vertex 1 without a report."""
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    conn = np.array([[0, 1, 2, 3], [0, 1, 2, 0]])
    out, _ = repair_mesh(conn, pts)
    assert set(range(4)) <= set(out.ravel().tolist())
