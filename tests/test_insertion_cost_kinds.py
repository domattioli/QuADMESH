"""The valence cost must get every element with its real number of sides.

``_insertion_plans`` read a loop variable after its loop had ended, so a quad
that only moved could enter the cost as a triangle, and the other side could win.
"""
from __future__ import annotations

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import tri2quad
from quadmesh._tri_removal import SweepContext

# A random mesh of the unit square; the numbers are 256 times the coordinates.
POINTS = np.array([
    [0, 0], [0, 31], [0, 95], [0, 139], [0, 177], [0, 225], [0, 256], [35, 0], [52, 36], [41, 118],
    [45, 256], [82, 0], [77, 42], [85, 85], [85, 143], [85, 171], [93, 227], [87, 256], [119, 0],
    [127, 85], [137, 171], [125, 218], [132, 256], [173, 0], [170, 49], [171, 85], [171, 122],
    [171, 171], [167, 223], [175, 256], [201, 0], [221, 52], [208, 142], [204, 159], [209, 256],
    [256, 0], [256, 42], [256, 87], [256, 129], [256, 163], [256, 225], [256, 256]]) / 256
TRIANGLES = np.array([
    [31, 30, 35], [34, 40, 41], [1, 8, 2], [36, 31, 35], [5, 10, 6], [9, 13, 14], [2, 9, 3],
    [8, 9, 2], [9, 8, 13], [9, 4, 3], [34, 28, 40], [20, 28, 21], [28, 20, 27], [28, 22, 21],
    [7, 1, 0], [7, 8, 1], [7, 11, 8], [26, 33, 27], [33, 39, 40], [28, 33, 40], [33, 28, 27],
    [36, 37, 31], [37, 25, 31], [17, 16, 22], [22, 16, 21], [16, 17, 10], [28, 29, 22],
    [29, 28, 34], [12, 11, 18], [12, 18, 19], [13, 12, 19], [8, 12, 13], [11, 12, 8],
    [24, 25, 19], [23, 24, 18], [18, 24, 19], [25, 24, 31], [24, 23, 30], [31, 24, 30],
    [32, 37, 38], [32, 33, 26], [25, 32, 26], [37, 32, 25], [39, 32, 38], [33, 32, 39],
    [15, 20, 21], [16, 15, 21], [9, 15, 4], [15, 9, 14], [15, 5, 4], [5, 15, 10], [15, 16, 10]])


def test_cost_gets_quads_as_quads(monkeypatch):
    seen = []
    cost = SweepContext._valence_cost

    def spy(self, removed, added, *args, **kwargs):
        seen.extend((kind, len(vs)) for kind, vs in [*removed, *added])
        return cost(self, removed, added, *args, **kwargs)

    monkeypatch.setattr(SweepContext, "_valence_cost", spy)
    mesh = CHILmesh(TRIANGLES.copy(), np.c_[POINTS, np.zeros(len(POINTS))])
    out = tri2quad(mesh, convex_quads=False)
    assert set(seen) == {("q", 4), ("t", 3)}
    assert out.signed_area().sum() == pytest.approx(mesh.signed_area().sum())
