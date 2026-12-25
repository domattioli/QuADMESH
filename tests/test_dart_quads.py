"""Meshes with darts: quads that have one corner of more than 180 degrees.

A dart is a valid element. It reaches the post-processing with
``convex_quads=False``, with a quad mesh of the user, and after a doublet
collapse. Its worst corner is below 0, so a test of the worst corner alone let
convex neighbours turn over, and let the dart cross itself.
"""
from __future__ import annotations

import _validity as val
import numpy as np
import pytest
from chilmesh import CHILmesh
from test_post_process_folds import _annulus, _square

from quadmesh import tri2quad
from quadmesh._low_quads import improve_low_quads
from quadmesh.cleanup_boundary_quads import bad_corners, corner_sines
from quadmesh.post_process import fem_smoother, post_process_routine, truss_smoother
from quadmesh.validation import validate_mesh_elements

#: Five quads in a triangle, the smallest mesh that the vertex moves broke: the
#: area went from 0.45 to 185.
SMALL_XY = [(0, 0), (.5, .9), (1, 0), (.75, .45), (.379, .19), (.604, .362),
            (.661, .443), (.465, .259)]
SMALL_ROWS = [[4, 5, 6, 7], [2, 3, 5, 4], [3, 1, 6, 5], [1, 0, 7, 6], [0, 2, 4, 7]]

#: Sixteen quads in the corner of a square. Row 12 is the dart.
CORNER_XY = [
    [0.0, 0.0], [0.125, 0.0], [0.25, 0.0], [0.375, 0.0], [0.5, 0.0], [0.0, 0.5],
    [0.0, 0.375], [0.0, 0.25], [0.0, 0.125], [0.226, 0.4937], [0.5313, 0.3983],
    [0.1607, 0.2086], [0.4983, 0.5991], [0.3097, 0.1661], [0.3824, 0.3999],
    [0.3437, 0.5407], [0.2451, 0.3121], [0.4221, 0.2625], [0.4363, 0.1328],
    [0.3288, 0.4762], [0.2401, 0.1249], [0.4866, 0.16], [0.5704, 0.2052],
    [0.0, 0.1875], [0.1875, 0.0], [0.4375, 0.0],
]
CORNER_ROWS = [
    [12, 14, 17, 10], [15, 19, 14, 12], [19, 9, 16, 14], [14, 16, 13, 17],
    [10, 17, 21, 22], [11, 20, 13, 16], [18, 21, 17, 13], [0, 1, 11, 8],
    [7, 11, 16, 6], [5, 6, 16, 9], [3, 25, 21, 18], [2, 3, 18, 13],
    [11, 2, 13, 20], [7, 23, 8, 11], [1, 24, 2, 11], [4, 22, 21, 25],
]

#: Steps that keep the outline of the mesh, so its area as well.
KEEP_AREA = {
    "moves": lambda m: improve_low_quads(m, recut=False),
    "moves and re-cuts": improve_low_quads,
    "fem": fem_smoother,
    "truss": truss_smoother,
    "routine, boundary kept": lambda m: post_process_routine(m, preserve_boundary=True),
}
ALL_STEPS = {
    **KEEP_AREA,
    "routine": post_process_routine,
    "routine, truss": lambda m: post_process_routine(m, truss_smooth=True),
}


def _mesh(rows, xy) -> CHILmesh:
    xy = np.asarray(xy, dtype=float)
    return CHILmesh(np.array(rows), np.c_[xy, np.zeros(len(xy))], compute_layers=False,
                    compute_adjacencies=True)


def _with_darts(raw: CHILmesh, seed: int, size: float) -> CHILmesh:
    """``raw`` with its interior vertices thrown around. A throw that makes an
    element cross itself or turn over is taken back, one that makes a dart is not."""
    rng = np.random.default_rng(seed)
    rows, xy = raw.connectivity_list, raw.points[:, :2].copy()
    interior = np.setdiff1d(np.arange(len(xy)), raw.edge2vert(raw.boundary_edges()))
    for v in np.tile(interior, 3):
        around = rows[(rows == v).any(axis=1)]
        old = xy[v].copy()
        xy[v] += rng.normal(size=2) * size * np.ptp(xy[around.ravel()], axis=0).max()
        if bad_corners(corner_sines(xy, around)).max() > 1:
            xy[v] = old
    return _mesh(rows, xy)


def _area(mesh: CHILmesh) -> float:
    return sum(val.signed_area(mesh.points[list(el), :2])
               for el in val.elements(mesh.connectivity_list))


def _faults(mesh: CHILmesh) -> dict[str, int]:
    """All that the validator finds, except the darts themselves."""
    found = validate_mesh_elements(mesh).categories()
    found.pop("NONCONVEX_QUAD", None)
    return found


def _meshes():
    yield "small", _mesh(SMALL_ROWS, SMALL_XY)
    yield "corner", _mesh(CORNER_ROWS, CORNER_XY)
    for seed in range(5):
        for make in (_square, _annulus):
            for convex in (True, False):
                raw = tri2quad(make(seed), convex_quads=convex)
                name = f"{make.__name__[1:]}-{seed}-{'convex' if convex else 'raw'}"
                yield name, _with_darts(raw, seed, 0.2)


MESHES = dict(_meshes())


@pytest.mark.parametrize("name", MESHES)
@pytest.mark.parametrize("step", ALL_STEPS)
def test_valid_mesh_with_darts_stays_valid(name, step):
    mesh = _mesh(MESHES[name].connectivity_list, MESHES[name].points[:, :2])
    sines = corner_sines(mesh.points, mesh.connectivity_list)
    assert sines.min() < 0, "the mesh has no dart"
    assert _faults(mesh) == {}, "the input is broken"
    rows, points = mesh.connectivity_list.copy(), mesh.points.copy()

    out = ALL_STEPS[step](mesh)

    after = corner_sines(out.points, out.connectivity_list)
    assert _faults(out) == {}
    assert after.min() >= sines.min() - 1e-9
    assert np.count_nonzero(bad_corners(after)) <= np.count_nonzero(bad_corners(sines))
    if step in KEEP_AREA:
        assert _area(out) == pytest.approx(_area(mesh), rel=1e-9)
    assert np.array_equal(mesh.connectivity_list, rows), "the input was changed"
    assert np.array_equal(mesh.points, points), "the input was changed"


@pytest.mark.parametrize("recut", [False, True])
def test_result_does_not_share_memory_with_the_input(recut):
    """CHILmesh turns clockwise rows around in the array it is given. With a
    shared array that reached the mesh of the caller."""
    mesh = _mesh(SMALL_ROWS, SMALL_XY)
    out = improve_low_quads(mesh, recut=recut)
    assert out is not mesh
    assert not np.shares_memory(out.connectivity_list, mesh.connectivity_list)
    assert not np.shares_memory(out.points, mesh.points)


def test_number_of_bad_corners_tells_the_shape():
    square, dart = [(0, 0), (1, 0), (1, 1), (0, 1)], [(0, 0), (1, 0), (.2, .2), (0, 1)]
    straight = [(0, 0), (1, 0), (.5, .5), (0, 1)]
    crossed = [(0, 0), (1, 1), (1, 0), (0, 1)]
    for xy, count in ((square, 0), (dart, 1), (straight, 1), (crossed, 2),
                      (dart[::-1], 3), (square[::-1], 4)):
        assert bad_corners(corner_sines(np.array(xy, float), np.arange(4)[None]))[0] == count
