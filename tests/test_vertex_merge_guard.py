"""Quad-vertex merge must not damage the mesh (#144), and neither may the
doublet collapse. All meshes are small, built here, and fold or block a merge
in a known way.
"""

from __future__ import annotations

import importlib.resources as resources
from collections import Counter

import numpy as np
import pytest

from chilmesh import CHILmesh

from quadmesh import tri2quad
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.quad_vertex_merge import quad_vertex_merge


def _corner_sines(xy: np.ndarray) -> np.ndarray:
    after, before = np.roll(xy, -1, axis=0) - xy, np.roll(xy, 1, axis=0) - xy
    cross = after[:, 0] * before[:, 1] - after[:, 1] * before[:, 0]
    return cross / (np.hypot(*after.T) * np.hypot(*before.T))


def _worst(mesh) -> list[float]:
    """Worst corner sine of each quad (<= 0: inverted, folded or not convex)."""
    return [float(_corner_sines(mesh.points[r, :2]).min()) for r in mesh.connectivity_list]


def _n_bad(mesh) -> int:
    return sum(s <= 1e-9 for s in _worst(mesh))


def _boundary(mesh) -> set:
    """Boundary edges as pairs of coordinates, so that renumbering is harmless."""
    pairs = mesh.edge2vert(mesh.boundary_edges())
    return {frozenset(map(tuple, mesh.points[p].tolist())) for p in pairs}


def _shapes(mesh) -> set:
    """Elements as sets of coordinates."""
    return {frozenset(map(tuple, mesh.points[r].tolist())) for r in mesh.connectivity_list}


def _assert_no_damage(before, after):
    """The rules that every topology step has to keep."""
    assert all(len(set(r)) == 4 for r in after.connectivity_list.tolist())
    directed = Counter(
        (r[i], r[(i + 1) % 4]) for r in after.connectivity_list.tolist() for i in range(4)
    )
    assert max(directed.values()) == 1, "two elements on the same side of an edge"
    assert len(_shapes(after)) == after.n_elems, "duplicate element"
    assert _boundary(after) == _boundary(before)
    assert after.signed_area().sum() == pytest.approx(before.signed_area().sum(), rel=1e-12)
    assert _n_bad(after) <= _n_bad(before)


def _grid(nx: int, ny: int) -> tuple[np.ndarray, list[list[int]]]:
    """Unit-square grid of nx by ny cells; vertex (i, j) has id j * (nx + 1) + i."""
    x, y = np.meshgrid(np.arange(nx + 1.0), np.arange(ny + 1.0))
    points = np.column_stack([x.ravel(), y.ravel(), np.zeros(x.size)])
    w = nx + 1
    quads = [[j * w + i, j * w + i + 1, (j + 1) * w + i + 1, (j + 1) * w + i]
             for j in range(ny) for i in range(nx)]
    return points, quads


def _open_diamond(points, quads, m: int, left, right):
    """Reverse of a merge: split the grid vertex m into two corners of a new quad.

    The cells left of m keep m, now at ``left``; the cells right of m get a new
    vertex at ``right``. The diamond goes to the front of the element list.
    """
    new = len(points)
    above = next(q[2] for q in quads if q[1] == m)
    below = next(q[1] for q in quads if q[2] == m)
    quads = [[new if v == m and i in (0, 3) else v for i, v in enumerate(q)] for q in quads]
    points = np.vstack([points, [*right, 0.0]])
    points[m, :2] = left
    return points, [[m, below, new, above]] + quads


def test_merge_moves_the_vertex_instead_of_folding_a_neighbour():
    """All elements are good. Joining at the place of the first corner folds the
    upper right cell (scaled Jacobian -0.50); a place between the corners is fine.
    """
    points, quads = _open_diamond(*_grid(2, 2), 4, (0.3, 0.9), (1.4, 1.1))
    points[7, :2] = (1.2, 1.3)
    points[8, :2] = (2.0, 2.4)
    mesh = CHILmesh(np.array(quads), points)
    assert min(_worst(mesh)) > 0.5
    out = quad_vertex_merge(mesh)
    assert out.n_elems == mesh.n_elems - 1
    _assert_no_damage(mesh, out)
    assert min(_worst(out)) > 0.5


def test_merge_is_skipped_when_no_place_gives_convex_elements():
    """The outer corner of the upper left cell is reflex wherever the vertex goes."""
    points, quads = _open_diamond(*_grid(2, 2), 4, (0.8, 1.0), (1.2, 1.0))
    points[6, :2] = (0.7, 1.3)
    mesh = CHILmesh(np.array(quads), points)
    assert quad_vertex_merge(mesh) is mesh


def test_merge_is_skipped_when_the_best_place_is_convex_but_poor():
    """The upper vertex sits in a narrow notch of the boundary. Three elements
    share its 351 degrees well; two would get a corner of about 175 degrees each.
    """
    points, quads = _open_diamond(*_grid(2, 2), 4, (0.5, 0.9), (1.5, 0.9))
    points[6:9, :2] = [(0.9, 2.6), (1.0, 1.2), (1.1, 2.6)]
    mesh = CHILmesh(np.array(quads), points)
    assert min(_worst(mesh)) > 0.4
    assert quad_vertex_merge(mesh) is mesh


def test_skipped_merge_does_not_block_its_neighbour():
    """Two diamonds share two cells. The first in element order cannot be
    merged, so the second one must be, in the same pass."""
    points, quads = _grid(3, 2)
    points, quads = _open_diamond(points, quads, 6, (1.8, 1.0), (2.2, 1.0))
    points, quads = _open_diamond(points, quads, 5, (0.8, 1.0), (1.2, 1.0))
    points[8, :2] = (0.7, 1.3)
    mesh = CHILmesh(np.array(quads), points)
    out = quad_vertex_merge(mesh)
    _assert_no_damage(mesh, out)
    kept = {tuple(p) for p in out.points.tolist()}
    assert out.n_elems == mesh.n_elems - 1
    assert {(0.8, 1.0, 0.0), (1.2, 1.0, 0.0)} <= kept
    assert not {(1.8, 1.0, 0.0), (2.2, 1.0, 0.0)} <= kept


@pytest.mark.parametrize("seed", range(5))
def test_better_of_two_competing_merges_wins_in_any_element_order(seed):
    """Two mergeable diamonds share two cells: only one can go in this pass."""
    points, quads = _grid(3, 2)
    points, quads = _open_diamond(points, quads, 6, (1.8, 1.0), (2.2, 1.0))
    points, quads = _open_diamond(points, quads, 5, (0.8, 1.0), (1.2, 1.0))
    points[8, :2] = (0.4, 1.7)  # mergeable, but worse than the other one
    order = np.random.default_rng(seed).permutation(len(quads))
    mesh = CHILmesh(np.array(quads)[order], points)
    out = quad_vertex_merge(mesh)
    kept = {tuple(p) for p in out.points.tolist()}
    assert out.n_elems == mesh.n_elems - 1
    assert {(0.8, 1.0, 0.0), (1.2, 1.0, 0.0)} <= kept


@pytest.mark.parametrize("seed", range(40))
def test_random_diamonds_are_never_damaged(seed):
    """Distorted grids with four diamonds, some of them inverted already."""
    rng = np.random.default_rng(seed)
    points, quads = _grid(6, 4)
    inner = [j * 7 + i for j in range(1, 4) for i in range(1, 6)]
    points[inner, :2] += rng.uniform(-0.35, 0.35, (len(inner), 2))
    for m in rng.choice(inner, 4, replace=False).tolist():
        half = rng.uniform(-0.6, 0.6, 2)
        points, quads = _open_diamond(points, quads, m, points[m, :2] - half, points[m, :2] + half)
    mesh = CHILmesh(np.array(quads), points)
    before = _shapes(mesh)
    out = quad_vertex_merge(mesh)
    assert _boundary(out) == _boundary(mesh)
    assert _n_bad(out) <= _n_bad(mesh)
    changed = [
        s for s, r in zip(_worst(out), out.connectivity_list, strict=True)
        if frozenset(map(tuple, out.points[r].tolist())) not in before
    ]
    assert all(s > 1e-9 for s in changed)


def _nested_squares() -> CHILmesh:
    """A square with a smaller square inside; the four inner corners have valence 3."""
    outer = [[-3, -3], [3, -3], [3, 3], [-3, 3]]
    points = np.array(outer + [[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=float)
    rim = [[i, (i + 1) % 4, 4 + (i + 1) % 4, 4 + i] for i in range(4)]
    return CHILmesh(np.array([[4, 5, 6, 7]] + rim), points)


def test_merge_that_leaves_doublets_collapses_them_too():
    """Both side corners would keep two elements, so the patch becomes one quad.

    A pass that stops at four quads leaves corners of 180 degrees or more.
    """
    mesh = _nested_squares()
    out = quad_vertex_merge(mesh)
    _assert_no_damage(mesh, out)
    assert _n_bad(out) == 0
    assert out.n_elems == 1 and out.n_verts == 4


def test_corners_that_share_a_second_element_are_not_joined():
    """Element 1 holds both corners of the diamond (a doublet sits between them).

    The merge would put the joined vertex into that element twice.
    """
    points = np.array(
        [[-1, 0], [0, -1], [1, 0], [0, 0.5], [0, 2], [-3, 0], [3, 0]], dtype=float
    )
    quads = [[0, 1, 2, 3], [0, 3, 2, 4], [1, 0, 4, 5], [4, 2, 1, 6]]
    mesh = CHILmesh(np.array(quads), points)
    assert quad_vertex_merge(mesh) is mesh


def test_diamond_next_to_a_triangle_is_left_alone():
    """One of the four neighbours is a triangle, stored as [a, b, c, a]."""
    points, quads = _open_diamond(*_grid(2, 2), 4, (0.8, 1.0), (1.2, 1.0))
    cell = next(q for q in quads if q[1] == 4)  # upper left: [3, 4, 7, 6]
    quads.remove(cell)
    quads += [[cell[0], cell[1], cell[2], cell[2]], [cell[0], cell[2], cell[3], cell[3]]]
    mesh = CHILmesh(np.array(quads), points)
    assert quad_vertex_merge(mesh) is mesh


def test_corner_on_the_boundary_is_not_joined():
    """Vertex 0 has valence 3 but lies on the boundary; it must stay as it is."""
    points = np.array(
        [[0, 0], [2, 0], [1.2, 3], [1, 1.5], [0, 2.2], [-1, 1.5], [0, 4], [-1.2, 3],
         [-2, 0], [2, 1.5], [2.2, 3]],
        dtype=float,
    )
    quads = [[0, 3, 4, 5], [0, 1, 9, 3], [3, 9, 10, 2], [0, 5, 7, 8], [3, 2, 6, 4], [5, 4, 6, 7]]
    mesh = CHILmesh(np.array(quads), points)
    assert 0 in mesh.boundary_node_indices() and 4 not in mesh.boundary_node_indices()
    assert quad_vertex_merge(mesh) is mesh


def test_merge_keeps_numbering_depth_and_the_input():
    """An unused vertex in front, distinct depths, and a merge at the midpoint."""
    points, quads = _open_diamond(*_grid(2, 2), 4, (0.8, 1.0), (1.2, 1.0))
    points[:, 2] = np.arange(len(points)) ** 2
    points = np.vstack([[50.0, 50.0, -7.0], points])  # used by no element
    mesh = CHILmesh(np.array(quads) + 1, points)
    conn_in, points_in = mesh.connectivity_list.copy(), mesh.points.copy()

    out = quad_vertex_merge(mesh)

    expected = points[1:10].copy()  # the nine grid vertices in their old order
    expected[4] = [1.0, 1.0, 0.5 * (4**2 + 9**2)]
    np.testing.assert_allclose(out.points, expected, atol=1e-9)
    assert sorted(map(sorted, out.connectivity_list.tolist())) == sorted(
        map(sorted, _grid(2, 2)[1])
    )
    np.testing.assert_array_equal(mesh.connectivity_list, conn_in)
    np.testing.assert_array_equal(mesh.points, points_in)


def test_tri2quad_output_gets_no_new_bad_element():
    """Real input: the merge pass and the collapse pass both keep every rule."""
    path = resources.files("chilmesh").joinpath("data", "annulus_200pts.fort.14")
    mesh = tri2quad(CHILmesh.read_from_fort14(str(path)))
    merged = quad_vertex_merge(mesh)
    assert merged.n_elems < mesh.n_elems, "the mesh has no diamond: useless input"
    _assert_no_damage(mesh, merged)
    _assert_no_damage(merged, doublet_collapse(merged))


@pytest.mark.parametrize("seed", range(30))
def test_doublet_collapse_never_adds_a_bad_element(seed):
    """Two quads around one inner vertex, which may lie anywhere, even outside.

    The outline can be concave, and then the joined quad is concave. That is
    accepted: one of the two quads was not convex before.
    """
    rng = np.random.default_rng(seed)
    turn = np.sort(rng.uniform(0.2, 1.3, 4)) + np.arange(4) * np.pi / 2
    outline = rng.uniform(0.3, 3.0, 4)[:, None] * np.column_stack([np.cos(turn), np.sin(turn)])
    points = np.vstack([outline, rng.uniform(-1.5, 1.5, 2)])
    mesh = CHILmesh(np.array([[0, 1, 2, 4], [2, 3, 0, 4]]), points)
    out = doublet_collapse(mesh)
    assert out.n_elems == 1 and out.n_verts == 4
    assert _boundary(out) == _boundary(mesh)
    assert _n_bad(out) <= _n_bad(mesh)
    x, y = outline.T
    area = 0.5 * abs(x @ np.roll(y, -1) - np.roll(x, -1) @ y)
    assert out.signed_area()[0] == pytest.approx(area, rel=1e-12)
