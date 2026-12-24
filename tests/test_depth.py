"""Depth transfer from the input triangles to the output nodes."""
from __future__ import annotations

import numpy as np

from quadmesh.depth import interpolate_depth

SQUARE = np.array([[0, 0, 1], [2, 0, 5], [2, 2, -3], [0, 2, 4]], dtype=float)
TRIS = np.array([[0, 1, 2], [0, 2, 3]])


def test_input_node_keeps_its_exact_depth_in_any_order():
    order = [2, 0, 3, 1]
    assert interpolate_depth(SQUARE, TRIS, SQUARE[order]).tolist() == SQUARE[order, 2].tolist()


def test_depth_comes_from_the_triangle_that_holds_the_node():
    xy = np.array([[1.5, 0.5], [0.5, 1.5], [1.0, 1.0]])
    # First triangle: z = 1 + 2x - 4y. Second triangle: z = 1 - 3.5x + 1.5y.
    assert np.allclose(interpolate_depth(SQUARE, TRIS, xy), [2.0, 1.5, -1.0])


def test_node_just_outside_takes_the_depth_on_the_boundary():
    gap = 1e-6
    z = interpolate_depth(SQUARE, TRIS, np.array([[1.0, -gap], [2.5, 2.5]]))
    # The slope along that edge is 2, so a shift by the gap moves z by 2 gap.
    assert abs(z[0] - 3.0) <= 2 * gap
    assert z[1] == -3.0


def test_holder_beyond_the_nearest_centroids_and_far_from_the_origin():
    """A long triangle next to many small ones, at UTM-size coordinates."""
    n = 40
    x = np.linspace(0, 1, n + 1)
    pts = np.array([[v, 0.0, 0.0] for v in x] + [[0.5, 50.0, 0.0]] + [[v, -0.01, 0.0] for v in x])
    pts[:, 2] = 2 * pts[:, 0] - pts[:, 1] + 7
    fan = [[i, i + 1, n + 1] for i in range(n)]
    strip = [[n + 2 + i, n + 3 + i, i + 1] for i in range(n)]
    strip += [[n + 2 + i, i + 1, i] for i in range(n)]
    xy = np.array([[0.5125, 0.02], [0.03, 0.001]])
    want = 2 * xy[:, 0] - xy[:, 1] + 7
    shift = np.array([5e5, 4e6])
    pts[:, :2] += shift
    got = interpolate_depth(pts, np.array(fan + strip), xy + shift)
    assert np.allclose(got, want, atol=1e-6)


def test_triangle_without_area_is_never_used():
    pts = np.vstack([SQUARE, [[1, 1, 99.0]]])  # node 4 lies on the diagonal
    tris = np.vstack([TRIS, [[0, 4, 2]]])
    assert np.allclose(interpolate_depth(pts, tris, np.array([[0.5, 0.5]])), [0.0])
