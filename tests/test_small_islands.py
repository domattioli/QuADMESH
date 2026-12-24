"""Islands of one triangle stay islands, and the depth column does not steer the result.

Smallest case of a fault seen on a real bay with 11 islands: the boundary cleanup moved
both neighbours of a wide coast corner onto it, and an island was filled in or cut open.
It put a node with depth 0 beside the island and measured the corner angles with the depth
in them, so the island was lost where the water was shallow against the element length.
"""
from __future__ import annotations

from collections import Counter

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh.pipeline import run_pipeline

ISLANDS = ({7, 8, 13}, {11, 12, 17})

# (depth, slope) of a plane bed under elements of length 1. Version 0.2.6 lost an island on
# the first four and kept it on the others, with wrong depths.
BEDS = [(0.0, 0.0), (0.1, 0.0), (0.2, 0.0), (0.02, 0.01), (0.3, 0.0), (5.0, 0.0), (2.0, 1.0)]


def _bay(bed: tuple[float, float]) -> CHILmesh:
    """4 x 4 unit cells, each cut from its lower left corner, without two triangles."""
    points = np.array([[i, j, 0.0] for j in range(5) for i in range(5)])
    points[:, 2] = _depth(points, bed)
    rows = []
    for j in range(4):
        for i in range(4):
            a = 5 * j + i
            rows += [[a, a + 1, a + 6], [a, a + 6, a + 5]]
    rows = [r for r in rows if set(r) not in ISLANDS]
    assert len(rows) == 30
    return CHILmesh(np.array(rows), points)


def _depth(points: np.ndarray, bed: tuple[float, float]) -> np.ndarray:
    depth, slope = bed
    return depth + slope * (points[:, 0] - 0.5 * points[:, 1])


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
@pytest.mark.parametrize("bed", BEDS)
def test_one_triangle_islands_stay(bed, preserve):
    mesh = _bay(bed)
    assert (_islands(mesh), _area(mesh)) == (2, pytest.approx(15.0))

    out = run_pipeline(mesh, preserve_boundary=preserve)

    assert _islands(out) == 2
    assert _area(out) == pytest.approx(15.0, abs=1e-9)
    used = np.unique(out.connectivity_list)
    points = np.asarray(out.points)[used]
    np.testing.assert_allclose(points[:, 2], _depth(points, bed), atol=1e-9)


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("bed", BEDS[1:])
def test_depth_does_not_steer_the_mesh(bed, preserve):
    dry, wet = (run_pipeline(_bay(b), preserve_boundary=preserve) for b in (BEDS[0], bed))
    np.testing.assert_array_equal(dry.connectivity_list, wet.connectivity_list)
    np.testing.assert_array_equal(dry.points[:, :2], wet.points[:, :2])
