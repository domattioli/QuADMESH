"""Tests for identify_edges_in_layer."""

from __future__ import annotations

import numpy as np
import pytest

from chilmesh import CHILmesh

from quadmesh import identify_edges, tri2quad
from quadmesh.identify_edges import (
    _find_boundary_edge,
    _index_boundary_edges,
    identify_edges_in_layer,
)


def test_layer0_selection_nonempty(test_case_1):
    """Outermost layer of Test_Case_1: at least some edges should be selected."""
    sel = identify_edges_in_layer(test_case_1, 0)
    assert sel.sub_mesh is not None
    assert sel.elem_ids_global.size > 0
    assert sel.boundary_edge_ids.size > 0
    # Removed edges should be non-zero count for a typical layer.
    assert sel.removed_edge_ids.size > 0


def test_selected_edges_yield_disjoint_pairs(test_case_1):
    """Each selected edge maps to an elem pair; pairs are mutually exclusive."""
    sel = identify_edges_in_layer(test_case_1, 0)
    edge2elem = sel.sub_mesh.adjacencies["Edge2Elem"]
    used_elems = set()
    for eid in sel.removed_edge_ids:
        a, b = edge2elem[int(eid)]
        assert int(a) not in used_elems
        assert int(b) not in used_elems
        used_elems.add(int(a))
        used_elems.add(int(b))


def test_sweep_all_layers_no_crash(test_case_1):
    """Every layer's selection runs without raising."""
    for k in range(test_case_1.n_layers):
        sel = identify_edges_in_layer(test_case_1, k)
        assert sel.sub_mesh is not None or sel.elem_ids_global.size == 0


def test_all_layers_disjoint_pairs(test_case_1):
    """Removed-edge elem pairs are mutually exclusive within EVERY layer, not just layer 0."""
    for k in range(test_case_1.n_layers):
        sel = identify_edges_in_layer(test_case_1, k)
        if sel.removed_edge_ids.size == 0:
            continue
        edge2elem = sel.sub_mesh.adjacencies["Edge2Elem"]
        used_elems = set()
        for eid in sel.removed_edge_ids:
            a, b = edge2elem[int(eid)]
            assert int(a) not in used_elems
            assert int(b) not in used_elems
            used_elems.add(int(a))
            used_elems.add(int(b))


@pytest.mark.parametrize("fixture_name", ["test_case_1", "test_case_2"])
def test_boundary_edges_wellformed_every_layer(fixture_name, request):
    """Every non-empty layer selection exposes a well-formed boundary-edge set."""
    mesh = request.getfixturevalue(fixture_name)
    for k in range(mesh.n_layers):
        sel = identify_edges_in_layer(mesh, k)
        if sel.elem_ids_global.size == 0:
            continue
        assert sel.sub_mesh is not None
        bids = sel.boundary_edge_ids
        assert bids.size == 0 or int(bids.min()) >= 0
        assert len(set(bids.tolist())) == bids.size  # no duplicate boundary edges


# --- Token-free offline coverage (issue #109) -------------------------------
# The tests above use `.14` fixtures that need a Valence token, so they SKIP in
# CI. These provision a small mesh from chilmesh.data so identify_edges_in_layer
# is actually exercised offline. Mirrors tests/test_no_interior_tris.py.
_OFFLINE_FIXTURES = ["structuredMesh1.14", "Block_O.14"]


def _offline_mesh():
    """Load a small tri mesh provisionable offline from chilmesh.data, or skip."""
    import sys as _sys
    from pathlib import Path as _Path

    _here = _Path(__file__).resolve().parent
    if str(_here) not in _sys.path:
        _sys.path.insert(0, str(_here))
    from _mesh_provision import provision, FIXTURE_DIR

    provision(_OFFLINE_FIXTURES)
    for name in _OFFLINE_FIXTURES:
        p = FIXTURE_DIR / name
        if p.exists():
            from chilmesh import CHILmesh

            return CHILmesh.read_from_fort14(p)
    pytest.skip("no offline fixture provisioned (chilmesh.data unavailable)")


def test_identify_edges_offline_all_layers_disjoint():
    """Token-free (#109): removed-edge elem pairs are disjoint in every layer."""
    mesh = _offline_mesh()
    saw_removed = False
    for k in range(mesh.n_layers):
        sel = identify_edges_in_layer(mesh, k)
        if sel.elem_ids_global.size == 0:
            continue
        assert sel.sub_mesh is not None
        if sel.removed_edge_ids.size == 0:
            continue
        saw_removed = True
        edge2elem = sel.sub_mesh.adjacencies["Edge2Elem"]
        used = set()
        for eid in sel.removed_edge_ids:
            a, b = edge2elem[int(eid)]
            assert int(a) not in used and int(b) not in used
            used.add(int(a))
            used.add(int(b))
    assert saw_removed, "offline mesh exercised no edge removal in any layer"


def test_identify_edges_offline_boundary_wellformed():
    """Every non-empty layer exposes a well-formed, duplicate-free boundary set."""
    mesh = _offline_mesh()
    for k in range(mesh.n_layers):
        sel = identify_edges_in_layer(mesh, k)
        if sel.elem_ids_global.size == 0:
            continue
        bids = sel.boundary_edge_ids
        assert bids.size == 0 or int(bids.min()) >= 0
        assert len(set(bids.tolist())) == bids.size


# --- Layer-sized cost, same result (issue #137) -----------------------------


def _random_tri_mesh(seed):
    """Delaunay mesh with random holes, so it has pinch vertices, inner
    boundary loops and folded layers. Vertex numbering is random."""
    from scipy.spatial import Delaunay

    rng = np.random.default_rng(seed)
    pts = rng.random((int(rng.integers(40, 160)), 2))
    tris = Delaunay(pts).simplices
    tris = tris[rng.random(len(tris)) > 0.08]
    return CHILmesh(tris, np.c_[pts, np.zeros(len(pts))])


def _scan_for_boundary_edge(b_edges, b_e2v, u, v):
    """Reference: scan every boundary edge for each lookup."""
    for eid, (a, b) in zip(b_edges, b_e2v, strict=True):
        if {a, b} == {u, v}:
            return int(eid)
    for eid, (a, b) in zip(b_edges, b_e2v, strict=True):
        if u in (a, b):
            return int(eid)
    return -1


@pytest.mark.parametrize("seed", range(6))
def test_boundary_edge_lookup_matches_full_scan(seed):
    """Every vertex pair, joined or not, in both directions, gives the edge a
    full scan gives. Includes the one-endpoint fallback and unknown vertices."""
    mesh = _random_tri_mesh(seed)
    rng = np.random.default_rng(seed)
    b_edges = rng.permutation(mesh.boundary_edges())  # order decides the fallback
    b_e2v = mesh.edge2vert(b_edges)
    index = _index_boundary_edges(b_edges, b_e2v)
    pairs = np.r_[b_e2v, b_e2v[:, ::-1], rng.integers(0, mesh.n_verts + 2, (400, 2))]
    fallbacks = 0
    for u, v in pairs.tolist():
        want = _scan_for_boundary_edge(b_edges, b_e2v, u, v)
        assert _find_boundary_edge(*index, u, v) == want
        fallbacks += want >= 0 and v not in b_e2v[b_edges == want]
    assert fallbacks > 0


def test_boundary_edge_lookup_without_edges():
    index = _index_boundary_edges(np.empty(0, dtype=int), np.empty((0, 2), dtype=int))
    assert _find_boundary_edge(*index, 0, 1) == -1


@pytest.mark.parametrize("seed", range(8))
def test_layer_sub_mesh_equals_one_built_on_all_parent_points(seed):
    """The sub-mesh keeps parent vertex ids, edge ids and orientation, whatever
    numbering its adjacency was built on."""
    mesh = _random_tri_mesh(seed)
    # The sweep can leave clockwise and emptied rows; the constructor flips the
    # first kind and must keep the second kind in place.
    rng = np.random.default_rng(seed)
    flip = rng.random(mesh.n_elems) < 0.2
    mesh.connectivity_list[flip] = mesh.connectivity_list[flip][:, ::-1]
    mesh.connectivity_list[rng.integers(0, mesh.n_elems, 3)] = 0
    for k in range(mesh.n_layers):
        sel = identify_edges_in_layer(mesh, k)
        got = sel.sub_mesh
        want = CHILmesh(mesh.connectivity_list[sel.elem_ids_global], mesh.points,
                        compute_layers=False, compute_adjacencies=True)
        assert (got.n_verts, got.n_elems, got.n_edges, got.type) == (
            want.n_verts, want.n_elems, want.n_edges, want.type)
        np.testing.assert_array_equal(got.connectivity_list, want.connectivity_list)
        np.testing.assert_array_equal(got.points, want.points)
        for key in ("Elem2Vert", "Edge2Vert", "Edge2Elem", "Elem2Edge"):
            np.testing.assert_array_equal(got.adjacencies[key], want.adjacencies[key])
        for v in range(mesh.n_verts):
            assert got.ccw_edges_around_vert(v) == want.ccw_edges_around_vert(v)
            assert got.get_vertex_elements(v) == want.get_vertex_elements(v)


def _split_grid(nx, ny):
    """Grid of unit cells, each cut along the same diagonal."""
    pts = np.array([[x, y, 0.0] for y in range(ny + 1) for x in range(nx + 1)])
    tris = []
    for y in range(ny):
        for x in range(nx):
            a = y * (nx + 1) + x
            tris += [[a, a + 1, a + nx + 2], [a, a + nx + 2, a + nx + 1]]
    return CHILmesh(np.array(tris), pts)


@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("size", [(1, 1), (2, 2), (6, 5)])
def test_every_layer_offers_merges_in_both_walking_directions(monkeypatch, size, backwards):
    """identifyEdgesFun_v2.m:L86-L88 turns the edges around when the path runs
    counter-clockwise. The outer path does, and without the turn layer 0 of a grid
    offered no merge at all; a vertex with one interior edge never offered it."""
    walk = identify_edges.paths_on_outer_vertices
    monkeypatch.setattr(identify_edges, "paths_on_outer_vertices",
                        lambda *a: [p[::-1] if backwards else p for p in walk(*a)])
    mesh = _split_grid(*size)
    for k in range(mesh.n_layers):
        sel = identify_edges_in_layer(mesh, k)
        merged = sel.sub_mesh.adjacencies["Edge2Elem"][sel.removed_edge_ids]
        assert merged.size > 0
        assert merged.min() >= 0
        assert len(np.unique(merged)) == merged.size  # no triangle twice


@pytest.mark.parametrize("size", [(1, 1), (3, 3), (6, 5), (9, 4)])
def test_cut_grid_comes_back_as_its_cells(size):
    mesh = _split_grid(*size)
    out = tri2quad(mesh)
    np.testing.assert_array_equal(out.points, mesh.points)
    nx = size[0]
    cells = {frozenset((a, a + 1, a + nx + 2, a + nx + 1))
             for y in range(size[1]) for a in range(y * (nx + 1), y * (nx + 1) + nx)}
    assert {frozenset(row) for row in out.connectivity_list.tolist()} == cells
