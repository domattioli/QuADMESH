"""Every category of ``validate_mesh_elements``: a broken mesh and a near miss.

The near miss is a valid mesh that looks almost like the broken one, so a
check that only guesses fails one side of the pair. The second half compares
the validator with ``_validity.py``, a checker that shares no code with it,
and with an overlap test in exact arithmetic.
"""
from __future__ import annotations

from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

import _validity as ref
from quadmesh.validation import validate_mesh_elements
from quadmesh.validation.broadphase import touching_box_pairs


def table(points, rows):
    """Smallest object the validator accepts. A CHILmesh would turn clockwise
    rows and rewrite paddings, and so hide what these tests plant."""
    pts = np.asarray(points, dtype=float)
    if pts.shape[1] == 2:
        pts = np.column_stack([pts, np.zeros(len(pts))])
    conn = np.asarray(rows, dtype=int)
    return SimpleNamespace(points=pts, connectivity_list=conn, n_elems=len(conn), layers=None)


def found(points, rows, **kwargs) -> dict:
    """Violation counts by category."""
    report = validate_mesh_elements(table(points, rows), **kwargs)
    counts = report.categories()
    assert report.ok == (not counts)
    return counts


def grid(n: int):
    """n x n unit quads: (points, list of rows). Vertex (i, j) is j*(n+1)+i."""
    pts = np.array([(i, j) for j in range(n + 1) for i in range(n + 1)], dtype=float)
    rows = [[a, a + 1, a + n + 2, a + n + 1]
            for j in range(n) for i in range(n) for a in [j * (n + 1) + i]]
    return pts, rows


def moved(points, vertex, xy):
    out = np.array(points, dtype=float)
    out[vertex] = xy
    return out


def test_clean_grid_is_ok():
    assert found(*grid(4)) == {}


# ── one element ──────────────────────────────────────────────────────────────

def test_inverted_element():
    pts, rows = grid(3)
    assert found(pts, [rows[0][1:] + rows[0][:1], *rows[1:]]) == {}  # only rotated
    assert found(pts, [rows[0][::-1], *rows[1:]]) == {"INVERTED_ELEMENT": 1}


def test_folded_neighbors_after_a_vertex_moved_too_far():
    """Vertex 5 of the grid jumps past its opposite corner."""
    pts, rows = grid(3)
    assert found(moved(pts, 5, (1.4, 1.4)), rows) == {}
    folded = found(moved(pts, 5, (2.4, 2.4)), rows)
    assert folded["INVERTED_ELEMENT"] == 1
    assert folded["EDGE_CROSSING"] + folded.get("INTERIOR_OVERLAP", 0) >= 3


@pytest.mark.parametrize("bend,bad", [(0.01, False), (0.0, True), (-0.01, True)])
def test_nonconvex_quad(bend, bad):
    """Corner 2 on, inside and outside the line between corners 1 and 3."""
    pts = [(0, 0), (1, 0), (0.5 + bend, 0.5 + bend), (0, 1)]
    assert found(pts, [[0, 1, 2, 3]]) == ({"NONCONVEX_QUAD": 1} if bad else {})
    triangle = [(0, 0), (1, 0), (0, 1)]
    assert found(triangle, [[0, 1, 2, 0]]) == {}


def test_self_intersecting_quad():
    pts, rows = grid(1)
    a, b, c, d = rows[0]
    assert found(pts, [[a, b, d, c]]) == {"SELF_INTERSECTING_QUAD": 1}
    # An arrow head is concave, but no two of its sides cross.
    assert found([(0, 0), (2, 1), (0, 2), (0.5, 1)], [[0, 1, 2, 3]]) == {"NONCONVEX_QUAD": 1}


def test_zero_area_element():
    """The triangle on the seam of two quads closes the mesh without a gap."""
    pts = [(0, 0), (2, 0), (2, 1), (0, 1), (1, 1), (0, 2), (1, 2), (2, 2)]
    rows = [[0, 1, 2, 3], [3, 4, 6, 5], [4, 2, 7, 6], [3, 2, 4, 3]]
    assert found(pts, rows)["DEGENERATE_ZERO_AREA"] == 1
    thin = found(moved(pts, 4, (1, 1 + 1e-6)), rows)
    assert thin == {"INTERIOR_TRIANGLE_FORBIDDEN": 1}  # it has area; only its place is wrong


@pytest.mark.parametrize("row", [[0, 1, 1, 2], [0, 0, 1, 2], [0, 1, 2, 1], [0, 1, 0, 2]])
def test_quad_row_with_a_repeated_vertex(row):
    pts = [(0, 0), (1, 0), (0, 1)]
    assert found(pts, [row]) == {"DEGENERATE_QUAD_DUPLICATE_VERTEX": 1}
    for padded in ([0, 1, 2, 0], [0, 1, 2, 2], [0, 1, 2, -1], [0, 1, 2]):
        assert found(pts, [padded]) == {}


def test_row_without_three_vertices_and_row_of_five():
    pts = [(0, 0), (1, 0), (0, 1), (1, 1), (2, 2)]
    assert found(pts, [[0, 1, 2, 0], [1, 3, 3, 1]]) == {"UNSUPPORTED_ELEMENT_ARITY": 1}
    assert found(pts, [[0, 1, 3, 4, 2]]) == {"UNSUPPORTED_ELEMENT_ARITY": 1}


# ── relations between elements ───────────────────────────────────────────────

def _halves(padding: str, a, b, c, d):
    """Quad a-b-c-d as two triangles, padded as named."""
    pad = {"abca": lambda t: [*t, t[0]], "abcc": lambda t: [*t, t[2]], "abc-1": lambda t: [*t, -1]}
    return [pad[padding](t) for t in ((a, b, c), (a, c, d))]


@pytest.mark.parametrize("padding", ["abca", "abcc", "abc-1"])
def test_interior_triangle_in_every_padding(padding):
    pts, rows = grid(3)
    center, corner = _halves(padding, *rows[4]), _halves(padding, *rows[0])
    assert found(pts, rows[:4] + rows[5:] + center)["INTERIOR_TRIANGLE_FORBIDDEN"] == 2
    assert found(pts, rows[1:] + corner) == {}  # each half has a boundary edge


def test_triangle_that_touches_the_boundary_at_a_vertex_is_interior():
    """An edge, not a vertex, on the boundary makes a triangle a boundary one."""
    pts, rows = grid(2)
    a, b, c, d = rows[0]  # c is the center vertex
    assert found(pts, rows[1:] + [[b, c, d, b], [a, b, d, a]])["INTERIOR_TRIANGLE_FORBIDDEN"] == 1


@pytest.mark.parametrize("turn", [0, 1, 2, 3])
def test_duplicate_element(turn):
    pts, rows = grid(2)
    twin = rows[0][turn:] + rows[0][:turn]
    assert found(pts, rows + [twin]) == {"DUPLICATE_ELEMENT": 1}
    # Three shared vertices are not yet the same element.
    pts = np.vstack([pts, (-1.0, 0.5)])
    assert found(pts, rows + [[0, 3, 9, 0]]) == {}


def test_duplicate_triangle_with_another_padding_and_three_copies():
    pts = [(0, 0), (1, 0), (0, 1)]
    copies = [[0, 1, 2, 0], [1, 2, 0, 0], [2, 0, 1, 2]]
    report = validate_mesh_elements(table(pts, copies))
    twins = [v.element_ids for v in report.violations if v.category == "DUPLICATE_ELEMENT"]
    assert twins == [(0, 1), (0, 2)]
    assert "INTERIOR_OVERLAP" not in report.categories()  # one fault, one name


def test_overlap_on_the_same_side_of_a_shared_edge():
    """No sides cross and no vertex lies strictly inside the other element."""
    pts = [(0, 0), (2, 0), (2, 2), (0, 2), (2, 1), (0, 1), (0, -1), (2, -1)]
    over = found(pts, [[0, 1, 2, 3], [0, 1, 4, 5]])
    assert over == {"INTERIOR_OVERLAP": 1, "HANGING_NODE": 2}
    assert found(pts, [[0, 1, 2, 3], [6, 7, 1, 0]]) == {}


@pytest.mark.parametrize("shift,category", [(1.0, None), (0.999, "EDGE_CROSSING"), (0.0, "INTERIOR_OVERLAP")])
def test_two_separate_parts(shift, category):
    """Unit squares without a common vertex: side by side, crossing, stacked."""
    square = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=float)
    other = square + (shift, 0.25 if category == "EDGE_CROSSING" else 0.0)
    pts = np.vstack([square, other])
    assert found(pts, [[0, 1, 2, 3], [4, 5, 6, 7]]) == ({category: 1} if category else {})


def test_element_inside_the_dent_of_a_concave_quad_does_not_overlap():
    pts = [(0, 0), (4, 2), (0, 4), (2, 2), (0.2, 1.5), (1.2, 2), (0.2, 2.5), (1.5, 2), (2.5, 2.1)]
    dent = [[0, 1, 2, 3], [4, 5, 6, 4]]
    assert found(pts, dent) == {"NONCONVEX_QUAD": 1}
    into = [[0, 1, 2, 3], [4, 8, 6, 4]]
    assert found(pts, into) == {"NONCONVEX_QUAD": 1, "EDGE_CROSSING": 1}


def test_bowtie_covers_its_two_lobes_only():
    bowtie = [(0, 0), (4, 4), (4, 0), (0, 4)]  # crosses itself in (2, 2)
    between, lobe = [(1.5, 0.2), (2.5, 0.2), (2, 1)], [(3, 1.5), (3.8, 2), (3, 2.5)]
    rows = [[0, 1, 2, 3], [4, 5, 6, 4]]
    assert found(bowtie + between, rows) == {"SELF_INTERSECTING_QUAD": 1}
    assert found(bowtie + lobe, rows) == {"SELF_INTERSECTING_QUAD": 1, "INTERIOR_OVERLAP": 1}


def test_hanging_node():
    """One quad below two quads; the lower one does not know the middle vertex."""
    pts = [(0, 0), (2, 0), (2, 1), (0, 1), (1, 1), (0, 2), (1, 2), (2, 2)]
    above = [[3, 4, 6, 5], [4, 2, 7, 6]]
    assert found(pts, [[0, 1, 2, 3], *above]) == {"HANGING_NODE": 1}
    below = [[0, 1, 4, 0], [1, 2, 4, 1], [0, 4, 3, 0]]
    assert found(pts, below + above) == {}


def test_hanging_node_survives_the_rounding_of_fort14():
    """A midpoint in degrees, written with 10 decimals, is off the line by more
    than 1e-9 of a short edge. A vertex 1 % off the edge is a real gap."""
    a, b = np.array([-90.0123456789, 29.0123456789]), np.array([-90.0113331118, 29.0129999990])
    n = np.array([a[1] - b[1], b[0] - a[0]])
    mid = np.round(0.5 * (a + b), 10)
    off = abs(np.cross(np.append(b - a, 0), np.append(mid - a, 0))[2]) / ((b - a) @ (b - a))
    assert off > 1e-9
    for shift, count in ((0.0, 1), (-0.01, 0)):
        pts = [a, b, a + n, mid + shift * n, a - n, b - n]
        got = found(pts, [[0, 1, 2, 0], [4, 5, 3, 4]])
        assert got.get("HANGING_NODE", 0) == count


@pytest.mark.parametrize("points", [
    [(0, 0), (1, 0), (0.5, 1e-7)],
    [(0, 0), (1, 0), (0.6, 1e-7), (0.4, 1e-7)],
], ids=["triangle", "quad"])
def test_vertex_of_a_flat_element_does_not_hang_on_its_own_long_side(points):
    """The same vertex on the long side of another element does hang."""
    row = [0, 1, 2, len(points) - 1 if len(points) == 4 else 0]
    assert found(points, [row]) == {}
    below = [(0, 0), (1, 0), (0.5, -1)]
    apart = [row, [len(points) + k for k in (2, 1, 0, 2)]]
    assert found(points + below, apart) == {"HANGING_NODE": len(points) - 2}


def test_three_elements_on_one_edge():
    pts = [(0, 0), (1, 0), (0, 1), (0, -1), (1, -1), (1, 1)]
    assert found(pts, [[0, 1, 2, 0], [3, 1, 0, 3]]) == {}
    assert found(pts, [[0, 1, 2, 0], [3, 1, 0, 3], [0, 1, 5, 0]])["EDGE_CROSSING"] == 1


# ── input that cannot be measured ────────────────────────────────────────────

@pytest.mark.parametrize("row,bad", [
    ([0, 1, 2, 3], False), ([0, 1, 2, -1], False),
    ([0, 1, 2, 4], True), ([0, 1, 2, -2], True), ([0, 1, -1, 2], True),
])
def test_vertex_index_out_of_range(row, bad):
    pts = [(0, 0), (1, 0), (1, 1), (0, 1)]
    assert found(pts, [row]) == ({"VERTEX_INDEX_OUT_OF_RANGE": 1} if bad else {})


@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_coordinate_that_is_not_a_number(value):
    """Every comparison with NaN is false, so such a mesh used to pass."""
    pts, rows = grid(2)
    assert found(moved(pts, 4, (value, 1)), rows) == {"NON_FINITE_COORDINATE": 1}
    assert found(moved(pts, 4, (1.2, 1)), rows) == {}


def test_every_row_is_checked_even_if_the_mesh_counts_fewer():
    pts, rows = grid(2)
    mesh = table(pts, rows + [rows[0]])
    mesh.n_elems = 4
    report = validate_mesh_elements(mesh)
    assert not report.ok and report.n_elems_checked == 5


def test_empty_table_and_unused_vertex_are_notes():
    report = validate_mesh_elements(table([(0, 0)], np.zeros((0, 4), int)))
    assert report.ok and [n.category for n in report.notes] == ["EMPTY_MESH"]
    report = validate_mesh_elements(table([(0, 0), (1, 0), (0, 1), (5, 5)], [[0, 1, 2, 0]]))
    assert report.ok and [n.category for n in report.notes] == ["UNUSED_VERTEX"]


def test_interior_triangles_can_be_allowed():
    """Only the two rules about them are off, and no layers are computed."""
    pts, rows = grid(3)
    split = rows[:4] + rows[5:] + _halves("abca", *rows[4])
    mesh = table(pts, split)
    mesh.peel_layers = lambda: pytest.fail("layers are not needed")
    assert validate_mesh_elements(mesh, forbid_interior_triangles=False).ok
    assert found(pts, split) == {"INTERIOR_TRIANGLE_FORBIDDEN": 2}

    deep = table(pts, split)
    deep.layers = {"OE": [np.arange(8)], "IE": []}
    assert validate_mesh_elements(deep).categories() == {
        "INTERIOR_TRIANGLE_FORBIDDEN": 2, "INTERIOR_LAYER_TRIANGLE_FORBIDDEN": 2}
    assert validate_mesh_elements(deep, forbid_interior_triangles=False).ok

    broken = split + [split[-1], rows[0][::-1]]
    kept = found(pts, broken)
    del kept["INTERIOR_TRIANGLE_FORBIDDEN"]
    assert found(pts, broken, forbid_interior_triangles=False) == kept
    assert kept["DUPLICATE_ELEMENT"] == 2


@pytest.mark.parametrize("bed", [
    lambda x, y: 1e3 * x - 70 * y + 2,
    lambda x, y: 50 * np.sin(3 * x) * np.cos(5 * y),
], ids=["sloping", "bumpy"])
def test_depth_changes_no_verdict(bed):
    """z is a depth. It is mentioned in a note and used by no check."""
    for seed in range(12):
        points, rows = _mixed_mesh(seed)
        if seed % 4:
            points, rows = _break(points, rows, np.random.default_rng(seed))
        flat = validate_mesh_elements(table(points, rows))
        deep = validate_mesh_elements(table(np.c_[points, bed(*points.T)], rows))
        assert deep.violations == flat.violations and deep.ok == flat.ok
        assert [n.category for n in deep.notes if n not in flat.notes] == ["NON_PLANAR_MESH"]
    pts, rows = grid(4)
    assert validate_mesh_elements(table(np.c_[pts, bed(*pts.T)], rows)).ok


# ── units, position and tolerance ────────────────────────────────────────────

@pytest.mark.parametrize("scale,shift", [
    (1.0, (0, 0)), (1e-6, (0, 0)), (1e6, (0, 0)), (1.0, (5e5, 4.2e6)), (30.0, (5e5, 4.2e6)),
])
def test_verdict_does_not_depend_on_unit_rotation_or_origin(scale, shift):
    pts, rows = grid(6)
    c, s = np.cos(0.3), np.sin(0.3)

    def place(p):
        return scale * (np.asarray(p) @ np.array([[c, s], [-s, c]])) + shift

    assert found(place(pts), rows) == {}
    folded = moved(pts, 24, (4.4, 4.4))
    assert found(place(folded), rows) == found(folded, rows) != {}


def test_tolerance_is_a_length():
    """The second square reaches 0.01 into the first one."""
    square = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], dtype=float)
    pts = np.vstack([square, square + (0.99, 0.25)])
    rows = [[0, 1, 2, 3], [4, 5, 6, 7]]
    assert found(pts, rows, tol=0.009) == {"EDGE_CROSSING": 1}
    assert found(pts, rows, tol=0.011) == {}


# ── comparison with independent checks ───────────────────────────────────────

def _exact_overlap(p, q) -> float:
    """Common area of two convex counter-clockwise polygons, computed with
    fractions, so without any rounding (Sutherland-Hodgman clipping)."""
    p = [tuple(map(Fraction, v)) for v in p]
    q = [tuple(map(Fraction, v)) for v in q]
    for a, b in zip(q, q[1:] + q[:1], strict=True):
        def side(v, a=a, b=b):
            return (b[0] - a[0]) * (v[1] - a[1]) - (b[1] - a[1]) * (v[0] - a[0])
        out = []
        for u, v in zip(p, p[1:] + p[:1], strict=True):
            du, dv = side(u), side(v)
            if du >= 0:
                out.append(u)
            if (du > 0 > dv) or (du < 0 < dv):
                t = du / (du - dv)
                out.append((u[0] + t * (v[0] - u[0]), u[1] + t * (v[1] - u[1])))
        p = out
        if len(p) < 3:
            return 0.0
    return float(sum(p[k - 1][0] * p[k][1] - p[k][0] * p[k - 1][1] for k in range(len(p))) / 2)


def _exact_overlapping_pairs(points, els) -> set:
    """Element pairs with common area. Quads must not cross themselves."""
    pieces = []
    for i, el in enumerate(els):
        xy = points[list(el)]
        if ref.signed_area(xy) < 0:
            xy = xy[::-1]
        k = int(ref.corner_sines(xy).argmin())
        xy = np.roll(xy, -k, axis=0)  # cut from the reflex corner, if there is one
        for t in ([xy[[0, 1, 2]]] + ([xy[[0, 2, 3]]] if len(xy) == 4 else [])):
            if ref.signed_area(t) > 0:
                pieces.append((i, t, t.min(0), t.max(0)))
    span = float(np.ptp(points, axis=0).max())
    return {
        (min(i, j), max(i, j))
        for k, (i, p, lo, hi) in enumerate(pieces) for j, q, lo2, hi2 in pieces[:k]
        if i != j and (lo < hi2).all() and (lo2 < hi).all()
        and _exact_overlap(p.tolist(), q.tolist()) > 1e-11 * span * span
    }


def _mixed_mesh(seed: int):
    """Random triangulation with some pairs of triangles merged into quads."""
    rng = np.random.default_rng(seed)
    points, tris = ref.random_mesh(seed)
    owner, rows, used = {}, [], set()
    for i, t in enumerate(tris.tolist()):
        for k in range(3):
            owner[t[k], t[(k + 1) % 3]] = i, t[(k + 2) % 3]
    for i, (a, b, c) in enumerate(tris.tolist()):
        j, d = owner.get((c, b), (i, -1))
        if i in used:
            continue
        if j != i and j not in used and rng.random() < 0.7:
            used.add(j)
            rows.append([a, b, d, c])
        else:
            rows.append([a, b, c, [a, c][rng.integers(2)]])
        used.add(i)
    return points, np.array(rows)


def _break(points, rows, rng):
    """One random fault: the kinds of damage a topology step or a smoother does."""
    points, rows = points.copy(), rows.copy()
    i, j = rng.choice(len(rows), 2, replace=False)
    kind = rng.integers(9)
    if kind == 0:  # vertex moved, maybe out of its star
        v = rng.integers(len(points))
        points[v] += rng.normal(0, 0.15, 2) * np.ptp(points, axis=0)
    elif kind == 1:
        rows[i] = rows[i][::-1]
    elif kind == 2:
        rows = np.vstack([rows, np.roll(rows[i], 1)])
    elif kind == 3:
        rows = np.delete(rows, i, axis=0)
    elif kind == 4:
        rows[i, [1, 2]] = rows[i, [2, 1]]
    elif kind == 5:
        rows[i, rng.integers(4)] = rng.integers(len(points))
    elif kind == 6:  # one side of a mesh edge gets a midpoint, the other does not
        a, b, c = rows[i, :3]
        points = np.vstack([points, 0.5 * (points[a] + points[b])])
        m = len(points) - 1
        rest = [[a, c, rows[i, 3], a]] if len(set(rows[i])) == 4 else []
        rows = np.vstack([np.delete(rows, i, axis=0), [[a, m, c, a], [m, b, c, m]], *([rest] if rest else [])])
    elif kind == 7:
        rows = np.vstack([rows, [*rng.choice(len(points), 3, replace=False), -1]])
        rows[-1, 3] = rows[-1, 0]
    else:
        rows[i, 1] = rows[i, 2]
    return points, rows


def _by_category(report) -> dict:
    out: dict = {}
    for v in report.violations:
        out.setdefault(v.category, set()).add(v.element_ids if len(v.element_ids) > 1 else v.element_ids[0])
    return out


def _compare(points, rows) -> set:
    """Both verdicts on one mesh must name the same elements. Returns the
    categories that were seen, so that the caller can prove they all were."""
    theirs = ref.defects(points, rows)
    report = validate_mesh_elements(table(points, rows))
    ours = _by_category(report)
    els = ref.elements(rows)
    get = lambda name: set(theirs.get(name, ()))  # noqa: E731
    mine = lambda *names: set().union(*(ours.get(n, set()) for n in names))  # noqa: E731

    collapsed = get("repeated_vertex")
    assert mine("DEGENERATE_QUAD_DUPLICATE_VERTEX", "UNSUPPORTED_ELEMENT_ARITY") == collapsed
    # Whether the sides of a collapsed row count as edges is a matter of taste,
    # so triangles next to one are left out.
    near = {i for i, el in enumerate(els) if any(len({*el} & {*els[k]}) > 1 for k in collapsed)}
    assert mine("INTERIOR_TRIANGLE_FORBIDDEN") - near == get("interior_triangle") - near
    crossed = get("bowtie") - collapsed
    assert mine("SELF_INTERSECTING_QUAD") == crossed
    turned = get("inverted") - crossed - collapsed
    assert mine("INVERTED_ELEMENT", "DEGENERATE_ZERO_AREA") - collapsed == turned
    skip = collapsed | crossed | turned
    assert mine("NONCONVEX_QUAD") - skip == set(ref.nonconvex_rows(points, rows, 1e-9)) - skip
    assert any(n.category == "UNUSED_VERTEX" for n in report.notes) == ("unused_vertex" in theirs)
    twice = "doubled_edge" in theirs or "overused_edge" in theirs
    if twice:
        assert not report.ok
    if not collapsed:
        users = {tuple(sorted(e)): i for i, el in enumerate(els) for e in ref.ring(el)}
        hang = {users[tuple(sorted(e))] for _, e in theirs.get("hanging_node", ())}
        assert mine("HANGING_NODE") == hang
        if not crossed:
            pairs = mine("INTERIOR_OVERLAP", "EDGE_CROSSING", "DUPLICATE_ELEMENT")
            assert pairs == _exact_overlapping_pairs(points, els)
    return set(ours)


@pytest.mark.parametrize("seed", range(16))
def test_agrees_with_independent_checks_on_valid_random_meshes(seed):
    points, rows = _mixed_mesh(seed)
    assert _compare(points, rows) <= {"INTERIOR_TRIANGLE_FORBIDDEN", "NONCONVEX_QUAD"}


def test_agrees_with_independent_checks_on_broken_random_meshes():
    seen = set()
    for seed in range(48):
        points, rows = _mixed_mesh(seed % 16)
        seen |= _compare(*_break(points, rows, np.random.default_rng(1000 + seed)))
    assert seen >= {
        "DEGENERATE_QUAD_DUPLICATE_VERTEX", "SELF_INTERSECTING_QUAD", "INVERTED_ELEMENT",
        "NONCONVEX_QUAD", "HANGING_NODE", "INTERIOR_OVERLAP", "EDGE_CROSSING",
        "DUPLICATE_ELEMENT", "INTERIOR_TRIANGLE_FORBIDDEN",
    }


@pytest.mark.parametrize("seed", range(6))
def test_box_pairs_match_the_direct_search_on_a_graded_set(seed):
    rng = np.random.default_rng(seed)
    low = rng.uniform(0, 1, (300, 2))
    low[:50] = np.round(low[:50], 1)  # boxes that touch exactly
    high = low + 10.0 ** rng.uniform(-5, -0.5, (300, 1)) * rng.uniform(0, 1, (300, 2))
    high[:50] = low[:50] + 0.1
    direct = {(i, j) for i in range(300) for j in range(i + 1, 300)
              if (low[i] <= high[j]).all() and (low[j] <= high[i]).all()}
    got = np.vstack(list(touching_box_pairs(low, high, chunk=37))).tolist()
    assert len(got) == len(direct) and set(map(tuple, got)) == direct
