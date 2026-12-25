"""The global matcher must leave no interior triangle.

``tri2quad`` uses it instead of the layer sweep for a mesh that was read with
``compute_layers=False``. It could only end a path on a free triangle. An odd
number of triangles always leaves one without a partner, and when that one was
an interior triangle, it stayed.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import tri2quad
from quadmesh.pipeline import interior_triangle_rows
from quadmesh.tri2quad import _boundary_edge_set, _match_tris_to_quads, _tri_edges

sys.path.insert(0, str(Path(__file__).parent))
import _validity as val  # noqa: E402

# Nine triangles, so one must stay free. The greedy pass leaves an interior one.
NINE = np.array([[4, 6, 5], [0, 2, 6], [3, 0, 6], [4, 0, 3], [2, 0, 5],
                 [0, 4, 5], [1, 3, 6], [4, 1, 6], [1, 4, 3]])
NINE_XY = np.array([[0.44, 0.34], [0.7, 0.74], [0.36, 0.0], [0.52, 0.49],
                    [0.33, 0.55], [0.02, 0.38], [0.84, 0.83]])


def test_free_triangle_of_an_odd_number_is_at_the_boundary():
    quads, free = _match_tris_to_quads(NINE, NINE_XY)
    assert (len(quads), len(free)) == (4, 1)
    assert _boundary_edge_set(NINE) & set(_tri_edges(NINE[free[0]]))


@pytest.mark.parametrize("seed", [35, 8, 16, 32])
def test_mesh_without_layers_keeps_no_interior_triangle(seed):
    points, tris = val.random_mesh(seed)
    mesh = CHILmesh(tris, np.c_[points, np.zeros(len(points))], compute_layers=False)
    out = tri2quad(mesh)
    assert interior_triangle_rows(out) == []
    assert out.signed_area().sum() == pytest.approx(mesh.signed_area().sum(), rel=1e-9)


# The outline is concave at vertex 0, beside the triangle without a partner. The
# point inserted for it lay outside, so two quads overlapped and an edge was used
# twice in one direction. Registry meshes read without layers showed the same.
CONCAVE = np.array([[0, 5, 3], [5, 6, 3], [4, 5, 0], [2, 4, 1], [4, 0, 1]])
CONCAVE_XY = np.array([[4.2, 0.0], [6.5, 1.8], [0.6, 1.7], [4.7, -1.4],
                       [2.6, 1.3], [2.2, -0.3], [0.9, -0.9]])


@pytest.mark.parametrize("compute_layers", [True, False])
@pytest.mark.parametrize("source", [(CONCAVE_XY, CONCAVE), val.random_mesh(251)], ids=["five", "random"])
def test_no_quads_overlap_beside_a_concave_outline(source, compute_layers):
    points, tris = source
    assert val.defects(points, tris) == {}
    mesh = CHILmesh(tris, np.c_[points, np.zeros(len(points))], compute_layers=compute_layers)
    out = tri2quad(mesh)
    assert val.defects(out.points, out.connectivity_list, source) == {}
    assert np.abs(out.signed_area()).sum() == pytest.approx(mesh.signed_area().sum(), rel=1e-9)
