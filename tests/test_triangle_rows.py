"""Triangles in a four-column mesh stay triangles, whatever their padding (#138).

CHILmesh turns a ``[a, b, c, c]`` row into ``[a, b, c, a]`` when it computes
layers or adjacencies, so every mesh that reaches the post-process stage holds
the second form.
"""

from __future__ import annotations

import numpy as np
import pytest

from chilmesh import CHILmesh

from quadmesh._rows import is_quad_row, quad_row_mask, row_vertices
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.post_process import _quad_rows
from quadmesh.quad_vertex_merge import quad_vertex_merge

FLAGS = [(False, False), (False, True), (True, False), (True, True)]


def _elements(mesh) -> list[frozenset]:
    return sorted(
        (frozenset(row_vertices(r)) for r in mesh.connectivity_list), key=sorted
    )


@pytest.mark.parametrize("layers, adjacencies", FLAGS)
@pytest.mark.parametrize("pad", [[1, 4, 2, 2], [1, 4, 2, 1], [1, 2, 4, 4]])
def test_constructor_padding_is_read_as_a_triangle(layers, adjacencies, pad):
    """No constructor flag produces a triangle row that the helpers misread."""
    points = np.array([[0, 0], [1, 0], [1, 1], [0, 1], [2, 0.5]], dtype=float)
    mesh = CHILmesh(
        np.array([[0, 1, 2, 3], pad]), points,
        compute_layers=layers, compute_adjacencies=adjacencies,
    )
    quad, tri = mesh.connectivity_list
    assert is_quad_row(quad) and not is_quad_row(tri)
    assert row_vertices(tri) == (1, 4, 2)
    assert quad_row_mask(mesh.connectivity_list).tolist() == [True, False]


@pytest.mark.parametrize(
    "row", [[7, 8, 9, 9], [7, 8, 9, 7], [7, 7, 8, 9], [7, 8, 8, 9], [7, 8, 9, 8], [7, 8, 9, -1]]
)
def test_every_padding_position_gives_the_same_triangle(row):
    """The repeated vertex may sit in any slot; -1 also marks padding."""
    assert row_vertices(row) == (7, 8, 9)
    assert not is_quad_row(row)
    assert not quad_row_mask([row, [0, 1, 2, 3]])[0]


def test_mask_agrees_with_the_row_test():
    """The array version and the row version answer the same for every row."""
    rows = np.array(np.meshgrid(*[range(-1, 4)] * 4)).reshape(4, -1).T
    assert quad_row_mask(rows).tolist() == [is_quad_row(r) for r in rows]
    assert quad_row_mask(rows).sum() == 24  # orderings of 0, 1, 2, 3
    assert not quad_row_mask(np.array([[0, 1, 2], [1, 2, 3]])).any()


@pytest.mark.parametrize("quad_first", [True, False])
@pytest.mark.parametrize("pad", ["last", "first"])
def test_doublet_collapse_leaves_a_triangle_next_to_a_valence_2_vertex(quad_first, pad):
    """Vertex 3 lies between one quad and one triangle: nothing to collapse.

    A triangle read as a quad has no vertex outside the neighbouring quad, and
    the collapse then failed with StopIteration.
    """
    points = np.array([[0, 0], [4, 0], [2, 4], [2, 1]], dtype=float)
    rows = [[1, 2, 0, 3], [0, 1, 3, 3 if pad == "last" else 0]]
    mesh = CHILmesh(np.array(rows if quad_first else rows[::-1]), points)
    out = doublet_collapse(mesh)
    assert _elements(out) == [frozenset({0, 1, 2, 3}), frozenset({0, 1, 3})]


def _mesh_with_inner_triangle():
    """Triangle (0, 1, 2) inside three quads; 0 and 1 are interior, valence 3."""
    points = np.array(
        [[-1, -1], [1, -1], [0, 1], [-2, -2], [2, -2], [2, 1], [-2, 1]], dtype=float
    )
    conn = np.array([[0, 1, 2, 2], [3, 4, 1, 0], [1, 4, 5, 2], [0, 2, 6, 3]])
    return CHILmesh(conn, points)


def test_vertex_merge_does_not_delete_a_triangle():
    """The edge (0, 1) of a triangle is not a quad diagonal.

    A triangle read as a quad was removed, and the quad below it became a new
    triangle.
    """
    mesh = _mesh_with_inner_triangle()
    before = _elements(mesh)
    assert _elements(quad_vertex_merge(mesh)) == before


def test_truss_smoother_quads_exclude_triangles_of_a_built_mesh():
    """The quad filter of truss_smoother sees the constructor padding, too."""
    quads = _quad_rows(_mesh_with_inner_triangle().connectivity_list)
    assert len(quads) == 3
    assert not any(frozenset(q.tolist()) == {0, 1, 2} for q in quads)
