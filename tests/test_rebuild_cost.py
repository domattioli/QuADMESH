"""The pipeline must not redo whole-mesh work per layer or per rebuild (#137).

These tests count work (layer peels, vertices handed to the CHILmesh
constructor, KD-tree builds) instead of measuring time, so they do not depend
on the machine. They also pin what must not change: which meshes come back
with layers, and that those layers are the ones a fresh peel gives.
"""
from __future__ import annotations

import copy
import inspect

import numpy as np
import pytest
from chilmesh import CHILmesh
from chilmesh.layer_paths import paths_on_outer_vertices

from quadmesh import _match_quadmesh_plus, _tri_removal, fem_smoother, repair_chilmesh
from quadmesh.cleanup_boundary_quads import cleanup_boundary_quads
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.pipeline import run_pipeline
from quadmesh.post_process import post_process_routine
from quadmesh.quad_vertex_merge import quad_vertex_merge
from quadmesh.tri2quad import _boundary_edge_set, tri2quad_routine

LAYER_KEYS = ("OE", "IE", "OV", "IV", "bEdgeIDs")


class _Work:
    """What the CHILmesh class was asked to do while the spy was active."""

    def __init__(self):
        self.peels = 0  # constructor calls with layers, plus peel_layers calls
        self.vertices = 0  # vertices passed to the constructor, summed
        self.tree_builds = 0  # constructor calls that build KD-trees
        self.adjacency_rows = 0  # rows handed to the adjacency builder, summed


@pytest.fixture
def work(monkeypatch):
    seen = _Work()
    init, peel = CHILmesh.__init__, CHILmesh.peel_layers
    build = CHILmesh._build_adjacencies
    sig = inspect.signature(init)

    def spy_init(self, *args, **kwargs):
        call = sig.bind(self, *args, **kwargs)
        call.apply_defaults()
        seen.peels += bool(call.arguments["compute_layers"])
        seen.tree_builds += bool(call.arguments["build_spatial_indices"])
        seen.vertices += len(call.arguments["points"])
        init(self, *args, **kwargs)

    def spy_peel(self, *args, **kwargs):
        seen.peels += 1
        return peel(self, *args, **kwargs)

    def spy_build(self, *args, **kwargs):
        seen.adjacency_rows += len(self.connectivity_list)
        return build(self, *args, **kwargs)

    monkeypatch.setattr(CHILmesh, "_build_adjacencies", spy_build)
    monkeypatch.setattr(CHILmesh, "__init__", spy_init)
    monkeypatch.setattr(CHILmesh, "peel_layers", spy_peel)
    return seen


def _tri_grid(nx, ny, seed=0):
    """Jittered nx-by-ny grid with random diagonals: ceil(min(nx, ny) / 2) layers."""
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.arange(nx + 1.0), np.arange(ny + 1.0))
    pts = np.c_[x.ravel(), y.ravel(), np.zeros(x.size)]
    inner = (pts[:, 0] > 0) & (pts[:, 0] < nx) & (pts[:, 1] > 0) & (pts[:, 1] < ny)
    pts[inner, :2] += rng.uniform(-0.25, 0.25, (int(inner.sum()), 2))
    i, j = np.meshgrid(np.arange(nx), np.arange(ny))
    a = (j * (nx + 1) + i).ravel()
    b, c, d = a + 1, a + nx + 2, a + nx + 1
    up = rng.random(a.size) < 0.5
    tris = np.r_[np.c_[a, b, c][up], np.c_[a, c, d][up],
                 np.c_[a, b, d][~up], np.c_[b, c, d][~up]]
    return CHILmesh(tris, pts, grid_name="grid")


def _notched_grid(nx, ny, seed=0):
    """``_tri_grid`` without every fifth triangle at the lower side: the sweep finds
    leftover triangles, so its vertex splits and the cleanup have work to do."""
    grid = _tri_grid(nx, ny, seed)
    tris = grid.connectivity_list[:, :3]
    middle = grid.points[tris][:, :, :2].mean(axis=1)
    low = np.flatnonzero((np.sort(grid.points[tris][:, :, 1], axis=1)[:, :2] == 0).all(axis=1))
    low = low[np.argsort(middle[low, 0])]
    return CHILmesh(np.delete(tris, low[2::5], axis=0), grid.points.copy(), grid_name="grid")


def _quad_grid(n, **flags):
    x, y = np.meshgrid(np.arange(n + 1.0), np.arange(n + 1.0))
    pts = np.c_[x.ravel(), y.ravel(), np.zeros(x.size)]
    i, j = np.meshgrid(np.arange(n), np.arange(n))
    a = (j * (n + 1) + i).ravel()
    return CHILmesh(np.c_[a, a + 1, a + n + 2, a + n + 1], pts, grid_name="q", **flags)


def _with_doublet():
    """3-by-3 quad grid whose centre quad holds a vertex of valence 2."""
    g = _quad_grid(3)
    rows = g.connectivity_list.copy()
    a, b, c, d = rows[4]
    v = g.n_verts
    pts = np.r_[g.points, g.points[[a, b, c, d]].mean(axis=0, keepdims=True)]
    rows[4] = [a, b, c, v]
    return CHILmesh(np.r_[rows, [[a, v, c, d]]], pts, grid_name="q")


def _with_mergeable_quad():
    """4-by-4 quad grid whose centre vertex is opened into a quad with two
    opposite valence-3 vertices."""
    g = _quad_grid(4)
    rows, pts = g.connectivity_list.copy(), g.points.copy()
    v, w = 12, g.n_verts  # centre vertex (2, 2) and its new twin
    pts = np.r_[pts, [[2.0, 2.2, 0.0]]]
    pts[v, 1] = 1.8
    for r in (9, 10):  # the two quads above the centre take the twin
        rows[r][rows[r] == v] = w
    return CHILmesh(np.r_[rows, [[11, v, 13, w]]], pts, grid_name="q")


def _with_flat_boundary_quad():
    """Three quads; the first has a 180-degree corner on the boundary."""
    pts = np.array([[0, 0, 0], [1, 0, 0], [2, 0, 0], [1, 1, 0],
                    [2, 2, 0], [1, 2, 0], [0, 2, 0]], dtype=float)
    return CHILmesh(np.array([[0, 1, 2, 3], [2, 4, 5, 3], [3, 5, 6, 0]]), pts,
                    grid_name="q")


def _with_unused_vertex():
    g = _quad_grid(3)
    return CHILmesh(g.connectivity_list, np.r_[g.points, [[9.0, 9.0, 0.0]]])


def _assert_fresh_layers(mesh):
    """``mesh.layers`` is what the constructor computes for the same mesh."""
    want = CHILmesh(mesh.connectivity_list.copy(), mesh.points.copy())
    assert mesh.n_layers == want.n_layers > 0
    for key in LAYER_KEYS:
        assert len(mesh.layers[key]) == mesh.n_layers
        for got, exp in zip(mesh.layers[key], want.layers[key], strict=True):
            np.testing.assert_array_equal(got, exp)


@pytest.mark.parametrize("nx, ny, n_layers", [(60, 4, 2), (24, 12, 6), (24, 24, 12)])
def test_peels_do_not_grow_with_rebuilds_or_layers(work, nx, ny, n_layers):
    """One peel for the tri2quad result and one for the post-process result."""
    domain = _notched_grid(nx, ny)
    assert domain.n_layers == n_layers

    work.peels = 0
    quad = tri2quad_routine(domain)
    assert work.peels == 1

    work.peels = 0
    out = post_process_routine(quad)
    assert out is not quad, "the mesh must exercise the rebuild steps"
    assert work.peels == 1
    _assert_fresh_layers(out)


@pytest.mark.parametrize("nx, ny", [(100, 4), (20, 20), (32, 32)])
def test_layer_sweep_builds_sub_meshes_at_layer_size(work, nx, ny):
    """The sub-meshes of all layers together stay proportional to the mesh.

    A vertex is shared by at most two layers, so 2 V covers the sub-meshes and
    the rest covers the result mesh with its inserted vertices. Passing the
    parent's points to every layer costs layers * V instead.
    """
    domain = _notched_grid(nx, ny)
    n = domain.n_verts
    work.vertices = work.tree_builds = 0
    out = tri2quad_routine(domain)
    assert work.tree_builds == 1  # the result only
    # Vertices inserted by the sweep can also show up in two layers.
    assert work.vertices <= 2 * out.n_verts + out.n_verts
    assert out.n_verts < 2 * n


@pytest.mark.parametrize("nx, ny", [(100, 4), (20, 20), (48, 48)])
def test_layer_sweep_builds_adjacency_at_layer_size(work, nx, ny):
    """Rows in all adjacency builds of one sweep, whatever the layer count.

    Each layer needs a table of its own elements for its sub-mesh, one of the
    elements around it for its paths (at most itself and its two neighbours),
    and the result mesh is built once. Rebuilding the parent's tables for each
    layer costs layers * elements instead.
    """
    domain = _notched_grid(nx, ny)
    work.adjacency_rows = 0
    out = tri2quad_routine(domain)
    assert out.n_elems < domain.n_elems
    assert work.adjacency_rows <= 5 * domain.n_elems


@pytest.mark.parametrize("kwargs", [{}, {"fan_valence4": True}])
def test_layer_adjacency_gives_the_paths_of_the_whole_mesh(monkeypatch, kwargs):
    """The tables around one layer give the same outer paths, in the same order,
    as tables of the whole working mesh, for every layer of a sweep."""
    sync = _tri_removal.SweepContext.sync
    layers = []

    def checked_sync(ctx):
        sync(ctx)
        d, li = ctx.domain, ctx.layer_idx
        whole = copy.copy(d)
        whole.connectivity_list = d.connectivity_list.copy()
        whole._build_adjacencies(validate=False)
        got, want = (paths_on_outer_vertices(m, li) for m in (d, whole))
        assert [p.tolist() for p in got] == [p.tolist() for p in want]
        layers.append(li)

    monkeypatch.setattr(_tri_removal.SweepContext, "sync", checked_sync)
    domain = _notched_grid(24, 17, seed=5)
    tri2quad_routine(domain, **kwargs)
    assert set(layers) == set(range(domain.n_layers))


def _sweep_context(domain):
    work = _tri_removal.WorkingMesh(points=domain.points.copy(), quads=[])
    edges = _boundary_edge_set(domain.connectivity_list)
    return _tri_removal.SweepContext(domain, work, set(), set(), edges)


def test_appended_rows_do_not_copy_the_table_each_time():
    """Doubling the row table by single rows moves it to a new array a few times."""
    domain = _tri_grid(12, 12)
    ctx = _sweep_context(domain)
    before = domain.connectivity_list.copy()
    n, tables = len(before), []
    for i in range(n):
        assert ctx._append_tri([i % 7, 8, 9]) == n + i
        rows = domain.connectivity_list
        table = rows if rows.base is None else rows.base
        if not tables or table is not tables[-1]:
            tables.append(table)
    assert len(tables) <= 3
    assert domain.connectivity_list.shape == (2 * n, 3)
    np.testing.assert_array_equal(domain.connectivity_list[:n], before)
    np.testing.assert_array_equal(
        domain.connectivity_list[n:], [[i % 7, 8, 9] for i in range(n)])


def test_vertex_splits_do_not_read_the_whole_ring_each_time(monkeypatch):
    """The outer ring of a layer is turned into a set once, not once per split,
    and that set follows the vertices the sweep adds to the ring."""
    reads = []

    class Ring(np.ndarray):
        def tolist(self):
            reads.append(self.size)
            return super().tolist()

    init, contexts = _tri_removal.SweepContext.__init__, []

    def spy_init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.layers["OV"] = [ring.view(Ring) for ring in self.layers["OV"]]
        contexts.append(self)

    monkeypatch.setattr(_tri_removal.SweepContext, "__init__", spy_init)
    domain = _notched_grid(60, 10)
    rings = sum(len(ring) for ring in domain.layers["OV"])
    tri2quad_routine(domain)
    assert sum(reads) <= 3 * rings
    (ctx,) = contexts
    assert ctx._ring_sets
    for li, ring in ctx._ring_sets.items():
        assert ring == set(np.asarray(ctx.layers["OV"][li]).tolist())
    for kind in ("OE", "IE"):
        for li, rows in enumerate(ctx.layers[kind]):
            assert all(ctx.elem_layer[r] == (li, kind) for r in rows.tolist())


def _match_whole_grid(domain, **kwargs):
    ids = np.arange(domain.n_elems)
    return _match_quadmesh_plus.match_layer_heuristic(
        domain.connectivity_list, ids, ids[::2], ids[1::2], domain.points, **kwargs)[0]


def test_matcher_does_not_copy_its_state_for_each_pair(monkeypatch):
    """The ladder walk reads the set of matched triangles; it gets no copy of it."""
    ladder, seen = _match_quadmesh_plus._t2_ladder, []

    def spy(start, adj, consumed, flagged_pairs):
        seen.append(consumed)
        return ladder(start, adj, consumed, flagged_pairs)

    monkeypatch.setattr(_match_quadmesh_plus, "_t2_ladder", spy)
    assert len(_match_whole_grid(_tri_grid(20, 20))) > 300
    assert len(seen) > 10
    assert all(s is seen[0] for s in seen)


@pytest.mark.parametrize("n", [10, 30])
def test_fan_rules_look_only_at_the_neighbours_of_a_pair(monkeypatch, n):
    """With every triangle under the fan rules, the partner lists built per
    triangle do not grow with the size of the layer."""
    partners, calls = _match_quadmesh_plus._eligible_neighbours, []

    def spy(*args):
        calls.append(args[0])
        return partners(*args)

    monkeypatch.setattr(_match_quadmesh_plus, "_eligible_neighbours", spy)
    domain = _tri_grid(n, n)
    assert _match_whole_grid(domain, fan_rows=set(range(domain.n_elems)))
    assert len(calls) <= 12 * domain.n_elems


@pytest.mark.parametrize("keep", [False, True])
def test_run_pipeline_returns_mesh_with_fresh_layers(keep):
    _assert_fresh_layers(run_pipeline(_notched_grid(12, 9, seed=3), preserve_boundary=keep))


@pytest.mark.parametrize("with_layers", [True, False])
def test_untouched_input_is_returned_as_it_came(work, with_layers):
    """No rebuild happens on a clean quad grid, so the result has the same
    elements and must not gain layers the input did not have. The smoother works
    on a copy, so the caller's own mesh is not changed either."""
    mesh = _quad_grid(4, compute_layers=with_layers, compute_adjacencies=True)
    n_layers, layers = mesh.n_layers, mesh.layers
    rows, points = mesh.connectivity_list.copy(), mesh.points.copy()
    work.peels = 0
    out = post_process_routine(mesh)
    np.testing.assert_array_equal(out.connectivity_list, rows)
    np.testing.assert_array_equal(mesh.connectivity_list, rows)
    np.testing.assert_array_equal(mesh.points, points)
    assert mesh.layers is layers
    assert work.peels == 0
    assert out.n_layers == n_layers == (2 if with_layers else 0)
    assert out.layers is layers


REBUILDS = {
    "doublet_collapse": (_with_doublet, doublet_collapse, {}),
    "quad_vertex_merge": (_with_mergeable_quad, quad_vertex_merge, {}),
    "cleanup collapse": (_with_flat_boundary_quad, cleanup_boundary_quads, {}),
    "cleanup shift": (_with_flat_boundary_quad, cleanup_boundary_quads,
                      {"can_remove_edges": False}),
}


@pytest.mark.parametrize("name", REBUILDS)
def test_rebuild_step_called_directly_returns_complete_mesh(work, name):
    """Called on its own, a rebuild step still returns layers, adjacency and
    KD-trees, and it peels once; the post-process loop can opt out of layers."""
    make, step, kwargs = REBUILDS[name]
    mesh = make()
    work.peels = 0
    out = step(mesh, **kwargs)
    assert out is not mesh, "the mesh must trigger the rebuild"
    assert work.peels == 1
    _assert_fresh_layers(out)
    assert out.grid_name == "q"
    assert out.find_element(out.centroids[0, :2]) == 0

    bare = step(mesh, compute_layers=False, **kwargs)
    assert bare.n_layers == 0
    np.testing.assert_array_equal(bare.connectivity_list, out.connectivity_list)
    np.testing.assert_array_equal(bare.points, out.points)
    assert bare.boundary_node_indices().size > 0


@pytest.mark.parametrize("step", [fem_smoother, repair_chilmesh])
def test_public_rebuilders_return_layers(step):
    mesh = _with_unused_vertex()
    out = step(mesh)
    assert out is not mesh
    _assert_fresh_layers(out)


def test_refused_collapse_does_not_rebuild(work):
    """Every candidate collapse is pinned, so the pass has nothing to do: it
    returns the mesh it got instead of an equal one that was built again."""
    mesh = _with_flat_boundary_quad()
    work.peels = work.vertices = 0
    assert cleanup_boundary_quads(mesh, protected_points=mesh.points[:, :2]) is mesh
    assert work.peels == work.vertices == 0


def test_repair_after_post_process_returns_fresh_layers(work):
    """The repair pass peels once, for its result."""
    quad = tri2quad_routine(_tri_grid(12, 9, seed=3))
    work.peels = 0
    out = post_process_routine(quad, repair=True)
    # Was 2. The mesh that repair builds for its validator now asks for no
    # layers, so its peel is gone and only the one for the result is left.
    assert work.peels == 1
    _assert_fresh_layers(out)
