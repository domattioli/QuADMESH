"""Tests for ``quadmesh.repair``.

Covers ``_ear_clip``, ``_merge_tri_pairs_to_quads``, ``_fix_bowties``,
``_snap_boundary_midpoints``, the ``repair_mesh`` orchestrator and
``repair_chilmesh``.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

import _validity as ref
from quadmesh import tri2quad
from quadmesh.post_process import post_process_routine
from quadmesh.repair import (
    _ear_clip,
    _fix_bowties,
    _merge_tri_pairs_to_quads,
    _snap_boundary_midpoints,
    repair_chilmesh,
    repair_mesh,
)
from quadmesh.validation import validate_mesh_elements
from test_validation_defects import _break, _mixed_mesh, grid, moved, table


def test_ear_clip_square():
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    tris = _ear_clip([0, 1, 2, 3], pts)
    assert len(tris) == 2
    # union of two tris should cover the square (sum of signed areas = 1.0)
    total = 0.0
    for (a, b, c) in tris:
        p = pts[[a, b, c], :2]
        total += 0.5 * abs(
            (p[1, 0] - p[0, 0]) * (p[2, 1] - p[0, 1])
            - (p[2, 0] - p[0, 0]) * (p[1, 1] - p[0, 1])
        )
    assert abs(total - 1.0) < 1e-12


def test_ear_clip_triangle_passthrough():
    pts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], dtype=float)
    tris = _ear_clip([0, 1, 2], pts)
    assert tris == [(0, 1, 2)]


def test_ear_clip_degenerate():
    pts = np.array([[0, 0, 0], [1, 0, 0]], dtype=float)
    assert _ear_clip([0, 1], pts) == []


def test_merge_two_tris_into_quad():
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    tris = [(0, 1, 2), (0, 2, 3)]
    merged = _merge_tri_pairs_to_quads(tris, pts)
    assert len(merged) == 1
    assert len(merged[0]) == 4
    assert set(merged[0]) == {0, 1, 2, 3}


def test_fix_bowtie_quad():
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    # bowtie: swap mid two -> (0, 2, 1, 3) makes edges (0,2) x (1,3) cross
    conn = np.array([[0, 2, 1, 3]], dtype=int)
    conn_fixed, n_fixed = _fix_bowties(conn, pts)
    assert n_fixed == 1
    # fixed quad must be CCW (positive signed area)
    p = pts[conn_fixed[0], :2]
    sa = 0.5 * float(
        np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1])
    )
    assert sa > 0


def test_fix_bowtie_noop_on_valid():
    pts = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
    conn = np.array([[0, 1, 2, 3]], dtype=int)
    conn_after, n_fixed = _fix_bowties(conn, pts)
    assert n_fixed == 0
    assert np.array_equal(conn_after, conn)


def test_snap_midpoint_on_boundary():
    # 2 quads share interior edge; v5 is a degree-2 boundary midpoint, displaced.
    pts = np.array([
        [0, 0, 0], [1, 0, 0], [2, 0, 0],
        [2, 1, 0], [1, 1, 0], [0, 1, 0],
        # displaced midpoint between v0 (0,0) and v1 (1,0) — true midpoint = (0.5, 0)
        [0.4, 0.3, 0],
    ], dtype=float)
    # Two quads sharing edge (v1, v4):
    #  - left quad: v0, v6, v1, v4, v5  → can't be quad with 5 verts. Use:
    #  - left quad uses v6 in place of v0-v1 split:
    conn = np.array([
        [v0_for, v6, v1, v4]
        for v0_for, v6, v1, v4 in [(0, 6, 1, 5)]
    ] + [[1, 2, 3, 4]], dtype=int)
    # Re-check edges: left = (0,6),(6,1),(1,5),(5,0); right = (1,2),(2,3),(3,4),(4,1)
    # Shared edge: only (1,4)? No — left has (1,5), right has (4,1). No shared edge.
    # Rework: make a chain where vertex 6 sits on the boundary between v0 and v1.
    # Left quad: [v0, v6, v5, ...] only 3 distinct boundary edges touch v6.
    # Simplest: 1 quad covers it.
    conn = np.array([[0, 6, 1, 5]], dtype=int)  # single quad with v6 as midpoint
    pts_before = pts.copy()
    conn_after, pts_after = _snap_boundary_midpoints(conn.copy(), pts.copy(), mid_threshold=6)
    # v6 should be snapped to midpoint of its two boundary neighbors.
    # In this 1-quad setup v6 is between v0 and v1 → expected (0.5, 0).
    assert np.allclose(pts_after[6, :2], [0.5, 0.0])
    # other verts unchanged
    for i in range(6):
        assert np.allclose(pts_after[i], pts_before[i])


def test_repair_mesh_idempotent_on_clean_input():
    """A clean 2x2 quad grid should pass through repair_mesh unchanged
    (no bowties, no displaced midpoints, no violations)."""
    pts = np.array([
        [0, 0, 0], [1, 0, 0], [2, 0, 0],
        [0, 1, 0], [1, 1, 0], [2, 1, 0],
        [0, 2, 0], [1, 2, 0], [2, 2, 0],
    ], dtype=float)
    conn = np.array([
        [0, 1, 4, 3],
        [1, 2, 5, 4],
        [3, 4, 7, 6],
        [4, 5, 8, 7],
    ], dtype=int)
    conn_after, pts_after = repair_mesh(conn.copy(), pts.copy(), mid_threshold=100)
    assert conn_after.shape == conn.shape
    assert np.array_equal(conn_after, conn)
    assert np.allclose(pts_after, pts)


def test_repair_mesh_preserves_padded_tri():
    pts = np.array([[0, 0, 0], [1, 0, 0], [0.5, 1, 0]], dtype=float)
    conn = np.array([[0, 1, 2, 0]], dtype=int)  # padded triangle
    conn_after, pts_after = repair_mesh(conn.copy(), pts.copy())
    assert conn_after.shape == conn.shape
    # padded tri row preserved
    assert conn_after[0, 0] == conn_after[0, 3]


# ── a repair must never do harm ──────────────────────────────────────────────

DATA = Path(chilmesh.__file__).parent / "data"


def _boundary_edges(conn) -> set:
    """Vertex pairs of the edges that one element uses."""
    count = Counter(tuple(sorted(e)) for el in ref.elements(conn) for e in ref.ring(el))
    return {e for e, uses in count.items() if uses == 1}


def _area(points, conn) -> float:
    return sum(ref.signed_area(points[list(el), :2]) for el in ref.elements(conn))


def _categories(points, conn) -> Counter:
    report = validate_mesh_elements(
        table(points[:, :2], conn), forbid_interior_triangles=False)
    return Counter(report.categories())


def _with_depth(points) -> np.ndarray:
    return np.c_[points, np.arange(len(points), dtype=float)]


def _folding_grid(columns: str):
    """5 x 5 unit squares as quads, or as triangles written in one of 3 ways."""
    points, rows = grid(5)
    if columns != "quads":
        tail = {"abc": lambda t: t, "abca": lambda t: [*t, t[0]], "abcc": lambda t: [*t, t[2]]}
        rows = [tail[columns](t) for a, b, c, d in rows for t in ([a, b, c], [a, c, d])]
    return points, np.array(rows)


# The listed seeds are meshes on which a repair step added a violation: an
# untangled quad covered its neighbors, or a remesh made concave quads.
@pytest.mark.parametrize("seed", [*range(40), 92, 139, 156, 237, 261, 262, 533, 746])
def test_repair_of_a_broken_mesh_adds_no_violation_and_moves_nothing(seed):
    points, rows = _break(*_mixed_mesh(seed), np.random.default_rng(seed))
    points = _with_depth(points)
    given = points.copy(), rows.copy()
    conn, pts = repair_mesh(rows, points)

    assert np.array_equal(points, given[0]) and np.array_equal(rows, given[1])
    assert np.array_equal(pts, points)
    before, after = _categories(points, rows), _categories(pts, conn)
    assert after <= before, f"{before} became {after}"
    on_boundary = {v for e in _boundary_edges(rows) for v in e}
    assert on_boundary <= set(np.unique(conn).tolist())
    again, _ = repair_mesh(conn, pts)
    assert np.array_equal(again, conn)


def _with_extra_row(points, rows, kind, rng) -> np.ndarray:
    """The table with one more element that lies on top of others."""
    rings = [list(dict.fromkeys(row)) for row in rows.tolist()]
    if kind == "half of a quad":
        quads = [r for r in rings if len(r) == 4]
        if not quads:
            return rows
        new = np.roll(quads[rng.integers(len(quads))], rng.integers(4))[:3][::rng.choice([1, -1])]
    else:
        pairs = [(r, q) for r in rings for q in rings if r < q and len({*r} & {*q}) == 2]
        r, q = pairs[rng.integers(len(pairs))]
        new = rng.permutation(sorted({*r, *q}))[:4 if kind == "quad over two" else 3]
        out = points[new, :2] - points[new, :2].mean(axis=0)
        new = new[np.argsort(np.arctan2(out[:, 1], out[:, 0]))]
    return np.insert(rows, rng.integers(len(rows) + 1), [*new, new[0]][:4], axis=0)


def _is_covered(where, points, rows) -> np.ndarray:
    """Which of the places lie inside an element. A crossing quad covers two
    triangles, as in the even-odd rule."""
    out = np.zeros(len(where), dtype=bool)
    x, y = where.T
    for el in ref.elements(rows):
        inside = np.zeros(len(where), dtype=bool)
        for (ax, ay), (bx, by) in ((points[a, :2], points[b, :2]) for a, b in ref.ring(el)):
            if ay != by:
                inside ^= ((ay > y) != (by > y)) & (x < ax + (y - ay) / (by - ay) * (bx - ax))
        out |= inside
    return out


@pytest.mark.parametrize("seed", [*range(12), 60, 123, 136])
@pytest.mark.parametrize(
    "damage", ["half of a quad", "triangle over two", "quad over two", "faults", "mixed"])
def test_repair_uncovers_no_place(damage, seed):
    """What an element covered stays covered. A defect that is left can be
    seen in the report; a piece that is gone cannot."""
    rng = np.random.default_rng(seed)
    points, valid = _mixed_mesh(seed)
    rows, kinds = valid, ["half of a quad", "triangle over two", "quad over two"]
    for _ in range(1 + seed % 3):
        if damage == "faults" or damage == "mixed" and rng.random() < 0.5:
            points, rows = _break(points, rows, rng)
        else:
            rows = _with_extra_row(
                points, rows, damage if damage in kinds else rng.choice(kinds), rng)
    where = points.min(axis=0) + rng.random((4000, 2)) * np.ptp(points, axis=0)
    out, pts = repair_mesh(rows, _with_depth(points))
    assert not (_is_covered(where, points, rows) & ~_is_covered(where, pts, out)).any()
    if damage in kinds:
        assert {v for e in _boundary_edges(valid) for v in e} <= set(out.ravel().tolist())
    assert np.array_equal(repair_mesh(out, pts)[0], out)


def test_wrong_ring_beside_its_neighbor_costs_no_corner():
    """The outline of the two elements that overlap leaves vertex 2 out."""
    points = _with_depth([(0, 0), (4, 0), (2, 4), (2, 1)])
    out, _ = repair_mesh(np.array([[0, 1, 2, 3], [1, 2, 3, 1]]), points)
    assert set(out.ravel().tolist()) == {0, 1, 2, 3}


@pytest.mark.parametrize("order", [(0, 2, 1, 3), (0, 1, 3, 2)])
@pytest.mark.parametrize("element", [0, 1, 5])
def test_quad_with_scrambled_vertices_gets_its_edges_back(element, order):
    """At a corner, on a side and in the interior of the grid."""
    points, rows = grid(4)
    broken = [list(r) for r in rows]
    broken[element] = [rows[element][k] for k in order]
    points = _with_depth(points)
    assert _categories(points, broken)["SELF_INTERSECTING_QUAD"] == 1

    conn, _ = repair_mesh(np.array(broken), points)

    assert not _categories(points, conn)
    assert {frozenset(r) for r in conn.tolist()} == {frozenset(r) for r in rows}
    assert _boundary_edges(conn) == _boundary_edges(rows)


@pytest.mark.parametrize("copies", [1, 2, 3])
@pytest.mark.parametrize("n,element", [(1, 0), (2, 0), (3, 4)])
def test_crossing_quad_that_is_in_the_table_more_than_once(n, element, copies):
    """The copy lay under the untangled quad and so blocked it. For a quad
    without neighbors the first run only dropped the copy, and a second run was
    needed for the rest."""
    points, rows = grid(n)
    crossed = [rows[element][k] for k in (0, 2, 1, 3)]
    twins = [crossed[k:] + crossed[:k] for k in range(copies)]
    broken = np.array(rows[:element] + rows[element + 1:] + twins)
    conn, _ = repair_mesh(broken, _with_depth(points))
    assert sorted(map(sorted, conn.tolist())) == sorted(map(sorted, rows))
    assert not _categories(points, conn)


# A square cut into a dart, its notch and a neighbor. Vertex 4 is inside the
# triangle 0-1-2, so those four vertices have three simple rings.
DART_POINTS = [(0, 0), (4, 0), (4, 4), (0, 4), (3, 1.5)]
DART, NOTCH, REST = [0, 1, 4, 2], [1, 2, 4, 1], [0, 2, 3, 0]
WRONG = [[0, 1, 2, 4], [0, 4, 1, 2]]


def _rings(rows) -> list:
    return sorted(sorted(tuple(sorted(e)) for e in ref.ring(el)) for el in ref.elements(rows))


@pytest.mark.parametrize("wrong", [WRONG[:1], WRONG[1:], WRONG])
@pytest.mark.parametrize("place", [0, 1, 2, 3])
@pytest.mark.parametrize("turn", [1, -1])
def test_ring_that_fits_its_neighbors_stays(wrong, place, turn):
    """Rows on the same four vertices are not the same element when they go
    round them in another order. The first one used to stay, right or wrong."""
    valid = [DART, NOTCH, REST]
    rows = valid[:place] + [w[::turn] for w in wrong] + valid[place:]
    points = _with_depth(np.array(DART_POINTS, dtype=float))
    conn, _ = repair_mesh(np.array(rows), points)
    assert _rings(conn) == _rings(valid)
    assert abs(_area(points, conn) - 16.0) < 1e-12


@pytest.mark.parametrize("neighbors", [[], [REST]])
def test_rings_stay_when_no_neighbor_decides(neighbors):
    """Nothing says which corner is outside the domain, so none is lost, and
    the validator still names the pair."""
    rows = np.array([WRONG[0], DART, *neighbors])
    points = _with_depth(np.array(DART_POINTS, dtype=float))
    conn, _ = repair_mesh(rows, points)
    assert np.array_equal(conn, rows)
    assert _categories(points, conn)["DUPLICATE_ELEMENT"] == 1


def test_no_remesh_around_an_undecided_ring():
    """The notch is filled in part only. A remesh of the overlap would use the
    outline of the wrong ring and lose vertex 2."""
    points = np.array([*DART_POINTS, (3.5, 2.0)], dtype=float)
    rows = np.array([WRONG[0], DART, [1, 5, 4, 1], REST])
    conn, _ = repair_mesh(rows, _with_depth(points))
    assert np.array_equal(conn, rows)


@pytest.mark.parametrize("columns", ["quads", "abc", "abca", "abcc"])
def test_fold_is_remeshed_inside_its_own_outline(columns):
    """An inner vertex jumped out of its star. A repair of the elements around
    it leaves no hole and no crack, in every way to write a triangle."""
    points, rows = _folding_grid(columns)
    fixed = 0
    for vertex, (dx, dy) in ((14, (-0.9, 0.3)), (14, (1.6, 0.2)), (15, (1.3, 1.4)), (21, (0.3, -1.7))):
        folded = _with_depth(moved(points, vertex, points[vertex] + (dx, dy)))
        before = _categories(folded, rows)
        assert before
        conn, pts = repair_mesh(rows, folded)
        after = _categories(pts, conn)
        assert after <= before
        assert np.array_equal(pts, folded)
        assert _boundary_edges(conn) == _boundary_edges(rows)
        if not after:
            assert abs(_area(pts, conn) - 25.0) < 1e-9
            fixed += 1
    # No quad grid of this kind is mended yet, it is only not made worse.
    assert fixed >= (columns != "quads")


def test_repair_chilmesh_leaves_a_clean_mesh_alone():
    """It moved every boundary vertex to the middle of its two neighbors, so
    this grid of area 16 lost its corners and came back with area 12.4."""
    points, rows = grid(4)
    mesh = CHILmesh(np.array(rows), _with_depth(points), grid_name="grid")
    out = repair_chilmesh(mesh)
    assert np.array_equal(out.points, mesh.points)
    assert np.array_equal(out.connectivity_list, mesh.connectivity_list)
    assert out.grid_name == "grid" and out.n_layers > 0


def test_repair_chilmesh_drops_only_the_vertices_that_it_freed():
    """The boundary node lists follow the new numbering."""
    points, rows = _folding_grid("abca")
    folded = _with_depth(moved(points, 14, points[14] + (-0.9, 0.3)))
    mesh = CHILmesh(rows.copy(), folded)
    shore = np.array([30, 31, 32, 33, 34, 35])
    mesh.boundary_segments = [{"kind": "land", "ibtype": 0, "nodes": shore}]
    out = repair_chilmesh(mesh)
    assert out.n_verts < mesh.n_verts  # otherwise the case tests nothing
    kept = {tuple(p) for p in out.points.tolist()}
    freed = [v for v, p in enumerate(folded.tolist()) if tuple(p) not in kept]
    assert not {v for e in _boundary_edges(rows) for v in e} & set(freed)
    (segment,) = out.boundary_segments
    assert np.array_equal(out.points[segment["nodes"]], folded[shore])


@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.parametrize("name", ["donut_domain.fort.14", "annulus_200pts.fort.14"])
def test_post_process_with_repair_moves_no_boundary_vertex(name, keep):
    """The repair is the last pass, so nothing after it can put a vertex back."""
    quads = tri2quad(CHILmesh.read_from_fort14(DATA / name))
    plain, repaired = (
        post_process_routine(quads, repair=repair, preserve_boundary=keep)
        for repair in (False, True))

    def outline(mesh):
        return {frozenset(tuple(mesh.points[v, :2]) for v in e)
                for e in _boundary_edges(np.asarray(mesh.connectivity_list))}

    assert outline(repaired) == outline(plain)
    assert (_categories(repaired.points, repaired.connectivity_list)
            <= _categories(plain.points, plain.connectivity_list))


def test_only_inserted_midpoints_are_snapped():
    """Vertices below ``mid_threshold`` are input vertices, corners included."""
    points, rows = grid(3)
    points = _with_depth(moved(points, 1, (1.0, 0.2)))
    for threshold, snapped in ((0, []), (2, [2]), (len(points), [])):
        _, pts = repair_mesh(np.array(rows), points, mid_threshold=threshold)
        changed = np.flatnonzero((pts != points).any(axis=1)).tolist()
        assert [v for v in changed if v < threshold] == []
        assert set(snapped) <= set(changed)
