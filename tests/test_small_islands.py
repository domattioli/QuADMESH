"""Islands of one triangle stay islands, and the depth column does not steer the result.

Smallest case of a fault seen on a real bay with 11 islands: the boundary cleanup moved
both neighbours of a wide coast corner onto it, and an island was filled in or cut open.
The corner angles were measured with the depth in them, so the same mesh kept or lost the
island depending on its depth.
"""
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh.pipeline import run_pipeline

ISLANDS = ({7, 8, 13}, {11, 12, 17})


def _bay(depth: str) -> CHILmesh:
    """4 x 4 unit cells, each cut from its lower left corner, without two triangles."""
    points = np.array([[i, j, 0.0] for j in range(5) for i in range(5)])
    if depth == "slope":
        points[:, 2] = _slope(points)
    rows = []
    for j in range(4):
        for i in range(4):
            a = 5 * j + i
            rows += [[a, a + 1, a + 6], [a, a + 6, a + 5]]
    rows = [r for r in rows if set(r) not in ISLANDS]
    assert len(rows) == 30
    return CHILmesh(np.array(rows), points)


def _slope(points: np.ndarray) -> np.ndarray:
    return 2.0 + 0.75 * points[:, 0] - 0.5 * points[:, 1]


def _rings(mesh: CHILmesh) -> list[list[int]]:
    return [[int(v) for k, v in enumerate(row) if v != row[k - 1]]
            for row in np.asarray(mesh.connectivity_list)]


def _islands(mesh: CHILmesh) -> int:
    """Holes of a connected mesh, from vertices - edges + elements = 1 - holes."""
    rings = _rings(mesh)
    edges = Counter(frozenset(e) for r in rings for e in zip(r, r[1:] + r[:1]))
    return 1 - len({v for r in rings for v in r}) + len(edges) - len(rings)


def _area(mesh: CHILmesh) -> float:
    total = 0.0
    for ring in _rings(mesh):
        x, y = np.asarray(mesh.points)[ring, :2].T
        total += 0.5 * float(x @ np.roll(y, -1) - y @ np.roll(x, -1))
    return total


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("depth", ["zero", "slope"])
def test_one_triangle_islands_stay(depth, preserve):
    mesh = _bay(depth)
    assert (_islands(mesh), _area(mesh)) == (2, pytest.approx(15.0))

    out = run_pipeline(mesh, preserve_boundary=preserve)

    assert _islands(out) == 2
    assert _area(out) == pytest.approx(15.0, abs=1e-9)
    used = np.unique(out.connectivity_list)
    points = np.asarray(out.points)[used]
    wanted = _slope(points) if depth == "slope" else np.zeros(len(points))
    np.testing.assert_allclose(points[:, 2], wanted, atol=1e-9)


@pytest.mark.parametrize("preserve", [False, True])
def test_depth_does_not_steer_the_mesh(preserve):
    flat, slope = (run_pipeline(_bay(d), preserve_boundary=preserve) for d in ("zero", "slope"))
    np.testing.assert_array_equal(flat.connectivity_list, slope.connectivity_list)
    np.testing.assert_array_equal(flat.points[:, :2], slope.points[:, :2])
