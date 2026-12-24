"""Interior triangles that the layer sweep cannot close are walked out of the mesh.

In a very uneven mesh every vertex split at a leftover triangle can fold an element.
The triangle stayed, and ``run_pipeline`` refused the mesh. ``close_interior_tris`` moves
such a triangle from quad to quad to another triangle or to the boundary.
"""
from __future__ import annotations

import importlib
import warnings

import numpy as np
import pytest
from _validity import boundary_edges, defects, elements, signed_area
from chilmesh import CHILmesh
from quadmesh._walk_tris import close_interior_tris

from quadmesh import interior_triangle_rows, run_pipeline, tri2quad

# Two made-up meshes, cut down from random needle meshes. The sweep alone leaves one
# interior triangle in each.
FAN = (
    [[-0.671, -0.555], [0.759, 1.842], [0.729, 1.617], [0.326, 1.308], [-0.441, -0.132],
     [0.254, 0.692], [0.734, 2.194], [0.19, 0.892], [0.103, 0.621], [0.609, 1.911],
     [0.497, 1.589], [0.073, 0.873], [0.505, 1.388], [0.415, 0.925], [-0.063, 0.27],
     [0.572, 1.116]],
    [[11, 6, 0], [4, 11, 0], [4, 14, 11], [9, 11, 3], [11, 9, 6], [14, 8, 11], [8, 5, 11],
     [11, 7, 3], [5, 7, 11], [10, 9, 3], [9, 10, 2], [9, 1, 6], [12, 10, 3], [7, 13, 3],
     [13, 15, 3], [15, 12, 3]],
)
JUMP = (
    [[1.16211, 0.04978], [1.71413, 0.13193], [1.20709, 0.03174], [1.46828, 0.25336],
     [1.04108, -0.18601], [1.20045, 0.45381], [1.43395, 0.17761], [1.43699, 0.21383],
     [1.46397, 0.42522], [1.41719, -0.06163], [0.86447, 0.35562], [0.96557, -0.15569],
     [1.50924, 0.2209], [1.73621, 0.00192]],
    [[0, 5, 10], [11, 0, 10], [4, 2, 0], [13, 1, 9], [7, 8, 5], [7, 5, 0], [2, 6, 0], [6, 7, 0],
     [6, 2, 9], [1, 6, 9], [7, 3, 8], [12, 6, 1], [6, 12, 7], [12, 3, 7]],
)
# A refused triangle lies beside the one that the point insertion clears. Its edge was
# taken for the coast and split, which left a hanging vertex.
REFUSED = (
    [[0.98, 0.21], [0.21, 0.98], [-0.56, 0.83], [-0.23, -0.97], [-0.22, -0.11], [-0.49, 0.16],
     [-0.41, 0.19], [-0.48, 0.51], [-0.36, 0.21], [-0.3, 0.21], [0.78, 0.78], [-0.18, 0.96],
     [0.99, -0.29], [-0.91, 0.48], [-0.7, -0.57]],
    [[4, 8, 3], [0, 1, 2], [4, 3, 0], [14, 5, 2], [0, 2, 9], [5, 14, 3], [6, 7, 5], [6, 5, 3],
     [2, 7, 4], [7, 2, 5], [6, 8, 7], [8, 6, 3], [8, 4, 7], [2, 4, 9], [4, 0, 9], [0, 10, 1],
     [1, 11, 2], [3, 12, 0], [2, 13, 14]],
)
# Three vertices of a step lie on one line up to rounding: an element without area.
IN_LINE = (
    [[0.0, 0.0], [1.0, 0.1], [0.4, 0.9], [-0.5839603576017622, 0.8117821756786866], [-1.0, -0.1],
     [-0.12407514168735334, -0.012448593095026581], [-0.6, -0.1],
     [-0.5115528852984208, 0.6820096487604657], [-0.511, 0.682], [0.9, 0.1], [-0.504, 0.668],
     [-0.1, -0.7], [-0.0277, 0.037], [-0.7, 0.4], [-0.3, -0.5], [-0.5112, 0.6814], [0.6, 0.4],
     [0.24, 0.5], [-0.522, 0.665]],
    [[0, 1, 9], [0, 2, 3], [3, 7, 8], [5, 6, 0], [0, 11, 1], [0, 6, 11], [5, 7, 10], [5, 4, 6],
     [15, 0, 8], [8, 7, 15], [0, 3, 12], [2, 0, 17], [7, 4, 10], [4, 5, 10], [8, 0, 12],
     [6, 4, 14], [7, 5, 15], [15, 5, 0], [0, 9, 16], [0, 16, 17], [16, 2, 17], [7, 13, 18]],
)
CALLER = importlib.import_module("quadmesh.tri2quad")
MESHES = pytest.mark.parametrize("mesh", [FAN, JUMP], ids=["fan", "jump"])


def _read(mesh) -> CHILmesh:
    points, tris = mesh
    return CHILmesh(np.array(tris), np.column_stack([points, np.zeros(len(points))]))


def _area(points, conn) -> float:
    return sum(signed_area(points[list(e)]) for e in elements(conn))


def _check(out, mesh) -> int:
    """Valid, same area, every input vertex in place; returns the number of triangles."""
    points = np.array(mesh[0])
    xy, conn = np.asarray(out.points)[:, :2], np.asarray(out.connectivity_list)
    assert defects(xy, conn) == {}
    assert len(interior_triangle_rows(out)) == 0
    assert _area(xy, conn) == pytest.approx(_area(points, mesh[1]), rel=1e-9)
    assert {tuple(p) for p in points.tolist()} <= {tuple(p) for p in xy.tolist()}
    return sum(len(e) == 3 for e in elements(conn))


@MESHES
@pytest.mark.parametrize("convex", [True, False])
def test_uneven_mesh_becomes_all_quads(mesh, convex, monkeypatch):
    walks = []
    monkeypatch.setattr(CALLER, "close_interior_tris",
                        lambda *a, **k: walks.append(1) or close_interior_tris(*a, **k))
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)  # tri2quad warns of interior triangles
        assert _check(tri2quad(_read(mesh), convex_quads=convex), mesh) == 0
    assert walks, "the sweep alone closed every triangle; the test needs another mesh"


@pytest.mark.parametrize("mesh, options", [
    (REFUSED, {"refuse_boundary_merge": True}),
    (IN_LINE, {"convex_quads": False}), (IN_LINE, {"remove_boundary_tris": False}),
], ids=["refused triangle beside", "in line", "in line, triangles stay"])
def test_no_hanging_vertex_and_no_element_without_area(mesh, options):
    assert defects(np.array(mesh[0]), mesh[1]) == {}
    _check(tri2quad(_read(mesh), **options), mesh)


@MESHES
@pytest.mark.parametrize("option", ["remove_boundary_tris", "refuse_boundary_merge"])
def test_triangle_may_stay_at_the_boundary_when_asked(mesh, option):
    out = tri2quad(_read(mesh), convex_quads=False, **{option: option == "refuse_boundary_merge"})
    assert _check(out, mesh) >= 1


@MESHES
@pytest.mark.parametrize("keep", [False, True])
def test_pipeline_converts_the_uneven_mesh(mesh, keep):
    out = run_pipeline(_read(mesh), preserve_boundary=keep)
    assert out.type == "Quadrilateral"
    assert defects(np.asarray(out.points)[:, :2], np.asarray(out.connectivity_list)) == {}


# -- the step alone, on a grid with a row of slanted quads ----------------------------------

def _grid(start: int, end: int, nx: int = 6, ny: int = 5):
    """Unit cells; in the middle row, slanted quads from cell ``start`` to ``end`` with a
    triangle at each end: ``(points, quads, tris)``."""
    points = np.array([[x, y, x + 10.0 * y] for y in range(ny + 1) for x in range(nx + 1)], float)

    def at(x, y):
        return y * (nx + 1) + x

    quads, tris, row = [], [], ny // 2
    for y in range(ny):
        for x in range(nx):
            if y == row and start <= x <= end:
                continue
            quads.append((at(x, y), at(x + 1, y), at(x + 1, y + 1), at(x, y + 1)))
    tris.append((at(start, row), at(start + 1, row + 1), at(start, row + 1)))
    for x in range(start, end):
        quads.append((at(x, row), at(x + 1, row), at(x + 2, row + 1), at(x + 1, row + 1)))
    tris.append((at(end, row), at(end + 1, row), at(end + 1, row + 1)))
    return points, quads, np.array(tris)


def _rows(quads, tris) -> np.ndarray:
    return np.array([list(q) for q in quads] + [[*t, t[2]] for t in np.asarray(tris).tolist()])


def test_two_triangles_meet_without_a_new_vertex():
    points, quads, tris = _grid(1, 4)
    out, left, xyz = close_interior_tris(quads, tris, points)
    assert len(left) == 0 and xyz is points
    assert len(out) == 30 == 6 * 5
    assert defects(xyz[:, :2], _rows(out, left)) == {}


def test_neighbours_make_one_quad():
    points, quads, tris = _grid(2, 2)
    out, left, _ = close_interior_tris(quads, tris, points)
    assert len(left) == 0
    assert sorted(map(sorted, out[:-1])) == sorted(map(sorted, quads))


@pytest.mark.parametrize("split", [True, False])
def test_lone_triangle_leaves_through_the_boundary(split):
    points, quads, tris = _grid(0, 3)
    quads_before, points_before = list(quads), points.copy()
    # Without its left triangle the mesh has a notch, and one triangle inside.
    out, left, xyz = close_interior_tris(quads, tris[1:], points, split_boundary=split)
    assert quads == quads_before and np.array_equal(points, points_before)
    conn = _rows(out, left)
    assert defects(xyz[:, :2], conn) == {}
    assert _area(xyz[:, :2], conn) == pytest.approx(29.5)
    if split:
        assert len(left) == 0 and len(xyz) == len(points) + 1
        a, b = [e for e in boundary_edges(elements(conn)) if len(points) in e]
        ends = [v for v in (*a, *b) if v != len(points)]
        assert xyz[-1] == pytest.approx(points[ends].mean(axis=0))  # the depth as well
    else:
        edge = {frozenset(e) for e in boundary_edges(elements(conn))}
        t = left[0].tolist()
        assert len(left) == 1 and any(frozenset(e) in edge for e in zip(t, t[1:] + t[:1], strict=True))


def test_very_thin_elements_do_not_block_the_way():
    points, quads, tris = _grid(0, 3)
    points[:, 1] *= 1e-7
    out, left, xyz = close_interior_tris(quads, tris[1:], points)
    assert len(left) == 0
    assert defects(xyz[:, :2] * [1, 1e7], _rows(out, left)) == {}


def test_mesh_without_interior_triangles_is_returned_as_it_came():
    points, quads, tris = _grid(0, 5)
    out, left, xyz = close_interior_tris(quads, tris, points)
    assert out == quads and left is tris and xyz is points


def test_kept_triangles_stay():
    points, quads, tris = _grid(0, 3)
    out, left, xyz = close_interior_tris(quads, tris[1:], points, kept=tris[:1])
    assert len(left) == 0
    conn = _rows(out, tris[:1])
    assert defects(xyz[:, :2], conn) == {}
    assert _area(xyz[:, :2], conn) == pytest.approx(30.0)
