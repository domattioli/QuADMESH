"""``protected_points`` keeps every vertex it names, interior ones included.

The routine used to hand the points to the boundary cleanup only: the smoother
moved them, and the doublet collapse and the vertex merge deleted them.
"""
from __future__ import annotations

import warnings

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh
from test_post_process_folds import _annulus, _n_not_convex, _outline, _square, _worst_sines
from test_rebuild_cost import _quad_grid, _with_doublet, _with_mergeable_quad

from quadmesh import run_pipeline, tri2quad
from quadmesh.cleanup_boundary_quads import boundary_points, cleanup_boundary_quads
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.post_process import post_process_routine, truss_smoother
from quadmesh.quad_vertex_merge import quad_vertex_merge
from quadmesh.validation import validate_mesh_elements

UTM = np.array([5e5, 4e6])


def _keeps(mesh, points) -> bool:
    """Every point is a used vertex of ``mesh``, to the last bit."""
    used = np.asarray(mesh.points)[np.unique(mesh.connectivity_list), :2]
    have = {tuple(p) for p in used.tolist()}
    return all(tuple(p) in have for p in np.asarray(points)[:, :2].tolist())


def _grid_with_moved_centre():
    mesh = _quad_grid(2)
    mesh.points[4, :2] = (1.3, 1.2)
    return mesh


@pytest.mark.parametrize("options", [{}, {"truss_smooth": True}, {"max_outer_iter": 0}],
                         ids=["fem", "truss", "smooth-only"])
def test_interior_point_does_not_move(options):
    mesh = _grid_with_moved_centre()
    centre = mesh.points[4:5, :2].copy()
    out = post_process_routine(mesh, preserve_boundary=True, protected_points=centre, **options)
    assert _keeps(out, centre)
    free = post_process_routine(mesh, preserve_boundary=True, **options)
    assert not _keeps(free, centre), "the mesh does not test anything"


@pytest.mark.parametrize("make", [_with_doublet, _with_mergeable_quad])
def test_no_protected_vertex_is_deleted(make):
    mesh = make()
    points = mesh.points[:, :2].copy()
    assert post_process_routine(mesh).n_verts < mesh.n_verts, "the mesh does not test anything"
    out = post_process_routine(mesh, preserve_boundary=True, protected_points=points)
    assert _keeps(out, points)
    # The 180-degree corner of a kept doublet is cut again with new vertices.
    assert out.n_verts >= mesh.n_verts
    assert _n_not_convex(out) == 0


def test_doublet_collapse_skips_the_protected_vertex():
    mesh = _with_doublet()
    vertex = mesh.points[-1:, :2]
    assert doublet_collapse(mesh, protected_points=vertex) is mesh
    others = mesh.points[:-1, :2]
    assert doublet_collapse(mesh, protected_points=others).n_elems == mesh.n_elems - 1


def test_vertex_merge_with_one_or_two_protected_ends():
    """One protected end takes the other in and stays; two are never joined."""
    mesh = _with_mergeable_quad()
    ends = mesh.points[[12, mesh.n_verts - 1], :2].copy()
    assert quad_vertex_merge(mesh).n_elems == mesh.n_elems - 1
    assert quad_vertex_merge(mesh, protected_points=ends) is mesh
    for end in (ends[:1], ends[1:]):
        out = quad_vertex_merge(mesh, protected_points=end)
        assert out.n_elems == mesh.n_elems - 1
        assert _keeps(out, end)
        assert _n_not_convex(out) == 0


def test_truss_smoother_holds_the_protected_vertex():
    mesh = _grid_with_moved_centre()
    centre = mesh.points[4:5, :2].copy()
    assert _keeps(truss_smoother(mesh, protected_points=centre), centre)
    assert not _keeps(truss_smoother(mesh), centre)


@pytest.mark.parametrize("make", [
    lambda: _square(1), lambda: _square(4, n=13), lambda: _annulus(0), lambda: _annulus(4),
], ids=["square", "fine-square", "ring", "ring-2"])
@pytest.mark.parametrize("share", [0.1, 0.5, 1.0])
@pytest.mark.parametrize("truss", [False, True], ids=["fem", "truss"])
def test_random_protected_vertices_on_random_meshes(make, share, truss):
    """The boundary and a random part of the interior are protected. The elements
    around them cannot always get better, but they stay valid."""
    raw = tri2quad(make())
    raw.points[:, 2] = 0.0
    rng = np.random.default_rng(7)
    chosen = rng.random(raw.n_verts) < share
    chosen[np.unique(_outline(raw))] = True
    points = raw.points[chosen, :2].copy()
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # no step may lose a point on the way
        out = post_process_routine(
            raw, preserve_boundary=True, protected_points=points, truss_smooth=truss)
    assert _keeps(out, points)
    assert _n_not_convex(out) == 0
    assert _worst_sines(out).min() >= _worst_sines(raw).min() - 1e-9
    report = validate_mesh_elements(out)
    assert report.ok, report.violations


@pytest.mark.parametrize("offset", [np.zeros(2), UTM], ids=["origin", "utm"])
def test_same_answer_in_map_coordinates(offset):
    """The match uses a tolerance relative to the mesh: a unit square at a UTM
    offset, whose coordinates are rounded to 5e-10 there, still matches when the
    points come from a sum that rounds differently."""
    raw = tri2quad(_square(1))
    inner = np.setdiff1d(np.arange(raw.n_verts), np.unique(_outline(raw)))[::2]
    there = CHILmesh(raw.connectivity_list.copy(), raw.points[:, :2] + offset)
    asked = (raw.points[inner, :2] + 0.5 * offset) + 0.5 * offset
    asked = np.nextafter(asked, np.inf)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = post_process_routine(there, preserve_boundary=True, protected_points=asked)
        here = post_process_routine(
            raw, preserve_boundary=True, protected_points=raw.points[inner, :2])
    assert _keeps(out, there.points[inner])
    assert np.array_equal(out.connectivity_list, here.connectivity_list)


@pytest.mark.parametrize("step", [
    lambda m, p: post_process_routine(m, preserve_boundary=True, protected_points=p),
    lambda m, p: doublet_collapse(m, protected_points=p),
    lambda m, p: quad_vertex_merge(m, protected_points=p),
    lambda m, p: truss_smoother(m, n_iter=1, protected_points=p),
    lambda m, p: cleanup_boundary_quads(tri2quad(_square(0), convex_quads=False), protected_points=p),
], ids=["routine", "doublet", "merge", "truss", "cleanup"])
def test_point_without_a_vertex_is_reported(step):
    with pytest.warns(RuntimeWarning, match=r"1 of 1 protected points match no mesh vertex"):
        step(_with_doublet(), np.array([[0.123, 0.456]]))


def test_points_without_preserve_boundary_are_reported():
    mesh = _grid_with_moved_centre()
    with pytest.warns(RuntimeWarning, match="no effect without preserve_boundary"):
        post_process_routine(mesh, protected_points=mesh.points[4:5, :2])


def test_polygon_run_keeps_the_input_boundary_without_a_warning():
    """Only part of the input boundary lies inside the polygon. The rest is not
    a mistake of the caller."""
    source = _square(2)
    polygon = np.array([[-0.1, -0.1], [0.55, -0.1], [0.55, 1.1], [-0.1, 1.1]])
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = run_pipeline(source, polygon=polygon, preserve_boundary=True)
    rim = source.points[np.unique(_outline(source)), :2]
    assert _keeps(out, rim[rim[:, 0] < 0.4])


@pytest.mark.parametrize("name", ["donut_domain.fort.14", "structuredMesh1.14"])
def test_mesh_read_without_layers_keeps_its_boundary(name):
    """Such a mesh has no adjacency tables. The pipeline ended in a KeyError."""
    path = str(chilmesh.examples.fixture_path(name))
    bare = CHILmesh.read_from_fort14(path, compute_layers=False)
    full = CHILmesh.read_from_fort14(path)
    boundary = boundary_points(full)
    assert "Edge2Vert" not in (getattr(bare, "adjacencies", None) or {})
    np.testing.assert_array_equal(boundary_points(bare), boundary)
    out = run_pipeline(bare, preserve_boundary=True)
    assert _keeps(out, boundary)
    assert not _n_not_convex(out)


def test_boundary_of_a_mixed_mesh_without_tables():
    points = np.array([(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0), (1, 2, 0)], float)
    rows = np.array([[0, 1, 4, 3], [1, 2, 5, 4], [3, 4, 6, 6], [4, 5, 6, 6]])
    bare = CHILmesh(rows, points, compute_layers=False)
    # Vertex 4 is the only one that no edge of a single element touches.
    np.testing.assert_array_equal(boundary_points(bare), points[[0, 1, 2, 3, 5, 6], :2])
