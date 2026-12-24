"""Islands of one triangle stay islands, and the depth column does not steer the result.

Smallest case of a fault seen on a real bay with 11 islands: the boundary cleanup moved
both neighbours of a wide coast corner onto it, and an island was filled in or cut open.
The corner angles were measured with the depth in them, so the island was lost unless the
depth differences were large against the edge lengths.
"""
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh.pipeline import run_pipeline

ISLANDS = ({7, 8, 13}, {11, 12, 17})


def _bay(slope: float) -> CHILmesh:
    """4 x 4 unit cells, each cut from its lower left corner, without two triangles."""
    points = np.array([[i, j, 0.0] for j in range(5) for i in range(5)])
    points[:, 2] = _depth(points, slope)
    rows = []
    for j in range(4):
        for i in range(4):
            a = 5 * j + i
            rows += [[a, a + 1, a + 6], [a, a + 6, a + 5]]
    rows = [r for r in rows if set(r) not in ISLANDS]
    assert len(rows) == 30
    return CHILmesh(np.array(rows), points)


def _depth(points: np.ndarray, slope: float) -> np.ndarray:
    return slope * (2.0 + points[:, 0] - 0.5 * points[:, 1])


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
@pytest.mark.parametrize("slope", [0.0, 0.01, 1.0])
def test_one_triangle_islands_stay(slope, preserve):
    mesh = _bay(slope)
    assert (_islands(mesh), _area(mesh)) == (2, pytest.approx(15.0))

    out = run_pipeline(mesh, preserve_boundary=preserve)

    assert _islands(out) == 2
    assert _area(out) == pytest.approx(15.0, abs=1e-9)
    used = np.unique(out.connectivity_list)
    points = np.asarray(out.points)[used]
    np.testing.assert_allclose(points[:, 2], _depth(points, slope), atol=1e-9)


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("slope", [0.01, 1.0])
def test_depth_does_not_steer_the_mesh(slope, preserve):
    flat, steep = (run_pipeline(_bay(s), preserve_boundary=preserve) for s in (0.0, slope))
    np.testing.assert_array_equal(flat.connectivity_list, steep.connectivity_list)
    np.testing.assert_array_equal(flat.points[:, :2], steep.points[:, :2])
