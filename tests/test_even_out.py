"""The pass that evens out the sweep when every boundary vertex stays (``_regular``).

First each kind of change on a small grid that this test builds and damages, then
the rules for the outline, protected points and depth, then the normal path of
``run_pipeline`` on the bundled meshes with the numbers it reaches as limits.
"""
import importlib.util
import warnings
from pathlib import Path

import numpy as np
import pytest
from chilmesh import CHILmesh, examples

from _validity import defects
from quadmesh import _regular as reg
from quadmesh import pipeline, tri2quad
from quadmesh.cleanup_boundary_quads import LOW_QUALITY, boundary_points, corner_sines
from quadmesh.pipeline import run_pipeline

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "score_mesh_regularity.py"
_SPEC = importlib.util.spec_from_file_location("score_mesh_regularity", _PATH)
score_script = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(score_script)

BUNDLED = {name: getattr(examples, name) for name in ("donut", "annulus", "structured", "block_o")}


# -- each kind of change ----------------------------------------------------------


def _grid(nx, ny, extra=None):
    """``nx`` by ``ny`` unit quads. ``extra``: x of one more line of vertices.
    Returns quads, points and the vertices at whole numbers."""
    xs = sorted([*range(nx + 1), *([] if extra is None else [extra])])
    points = np.array([(x, y) for y in range(ny + 1) for x in xs], dtype=float)
    w = len(xs)
    quads = [(j * w + i, j * w + i + 1, (j + 1) * w + i + 1, (j + 1) * w + i)
             for j in range(ny) for i in range(w - 1)]
    return quads, points, [k for k, (x, _) in enumerate(points) if x == int(x)]


def _net(quads, points, keep, **more):
    return reg.QuadNet(quads, points, np.ones(len(points)), keep, **more)


def _irregular(net):
    """Inner vertices without four quads, and outline vertices without the ideal number."""
    return [v for v, rs in net.at.items() if rs and len(rs) != net.ideal.get(v, 4)]


def _worst(net):
    return corner_sines(np.array(net.xy), np.array(list(net.rows.values()))).min()


def _outline(net):
    """The outline as a cycle of vertices, from the smallest one."""
    v = first = min(net.ahead)
    out = []
    while not out or v != first:
        out.append(v)
        v = net.ahead[v]
    return out


def test_smoothing_folds_no_quad():
    """In a sharp bend the mean of the neighbours lies beyond the inner bank."""
    r, th = np.meshgrid([1.0, 1.5, 2.0, 2.5], np.linspace(0, 1.7 * np.pi, 7), indexing="ij")
    points = np.c_[(r * np.cos(th)).ravel(), (r * np.sin(th)).ravel()]
    quads = [(k, k + 7, k + 8, k + 1) for j in range(3) for k in range(7 * j, 7 * j + 6)]
    net = _net(quads, points, range(28))
    net.relax(200)
    assert defects(np.array(net.xy), np.array(quads)) == {}


def test_pipeline_gives_no_overlap_where_many_edges_meet():
    """Two rows of cells with up to 8 edges at one vertex. The smoothing in the pass
    folded a quad here, and the pipeline returned quads that overlap."""
    points = np.array([
        (3.945, -0.098), (5.063, 0.071), (6.094, 0.044), (6.968, -0.025), (7.946, -0.033),
        (9.042, -0.043), (9.961, 0.027), (10.934, 0.011), (12.06, -0.079), (12.92, 0.01),
        (13.966, 0.072), (14.933, -0.061), (18.046, -0.09), (6.077, 1.038), (7.06, 1.097),
        (7.933, 1.049), (8.902, 0.917), (10.038, 0.905), (11.097, 1.03), (12.011, 0.983),
        (12.936, 1.086), (13.924, 1.03), (4.021, 2.066), (5.062, 1.915), (5.924, 1.944),
        (7.023, 2.014), (8.098, 2.052), (9.083, 1.922), (10.015, 2.056), (11.04, 1.994),
        (11.912, 2.093), (12.969, 2.007), (13.966, 1.994), (15.972, 2.004)])
    tris = np.array([
        (26, 28, 30), (17, 7, 18), (25, 24, 13), (25, 26, 22), (24, 25, 22), (26, 15, 16),
        (25, 15, 26), (3, 2, 0), (5, 0, 8), (19, 7, 8), (7, 19, 18), (18, 19, 30), (32, 33, 30),
        (23, 24, 22), (24, 23, 13), (27, 26, 16), (27, 28, 26), (17, 27, 16), (27, 17, 28),
        (29, 18, 30), (28, 29, 30), (29, 17, 18), (17, 29, 28), (3, 14, 13), (14, 25, 13),
        (14, 15, 25), (2, 1, 0), (6, 17, 16), (4, 14, 3), (14, 4, 15), (4, 3, 0), (5, 4, 0),
        (15, 4, 16), (4, 5, 16), (31, 32, 30), (19, 31, 30), (31, 19, 20), (11, 9, 8),
        (10, 9, 11), (9, 19, 8), (19, 9, 20), (21, 31, 20), (9, 21, 20), (21, 9, 10), (0, 12, 8)])
    assert defects(points, tris) == {}
    out = run_pipeline(CHILmesh(tris, np.c_[points, np.zeros(len(points))]), preserve_boundary=True)
    assert defects(out.points, out.connectivity_list, (points, tris)) == {}


def test_strip_between_two_middle_vertices_is_closed():
    quads, points, whole = _grid(4, 4, extra=1.5)
    net = _net(quads, points, whole)
    assert reg._close_strips(net) == 1
    net.relax(200)
    assert len(net.rows) == 16
    assert not _irregular(net)
    assert set(net.ahead) <= set(whole)
    assert _worst(net) > 0.999


def test_strip_is_not_closed_when_its_vertices_must_stay():
    quads, points, _ = _grid(4, 4, extra=1.5)
    net = _net(quads, points, range(len(points)))
    assert reg._close_strips(net) == 0
    assert sorted(net.rows.values()) == sorted(quads)


def test_wrong_cut_of_two_quads_is_cut_again():
    quads, points, whole = _grid(5, 5)
    left, right = (13, 14, 20, 19), (14, 15, 21, 20)
    assert left in quads and right in quads
    turned = [(13, 14, 15, 21), (13, 21, 20, 19)]
    net = _net([q for q in quads if q not in (left, right)] + turned, points, whole)
    assert _irregular(net)
    reg._local_steps(net)
    assert not _irregular(net)
    assert len(net.rows) == 25


def test_closed_quad_is_opened_with_a_new_vertex():
    quads, points, whole = _grid(5, 5)
    net = _net(quads, points, whole)
    net.apply(net.merge([(14, 21)], least=-1e9))  # a vertex with six quads, two with three
    assert len(net.rows) == 24
    reg._local_steps(net)
    net.relax(200)
    assert len(net.rows) == 25
    assert not _irregular(net)
    assert _worst(net) > 0.999


def test_quad_between_two_vertices_with_three_quads_is_closed():
    quads, points, whole = _grid(6, 6)
    net = _net(quads, points, whole)
    v, new = 24, len(net.xy)  # the middle; the two quads above it get a new vertex
    above = [r for r in net.at[v] if max(net.rows[r]) > v + 6]
    rows = [tuple(new if w == v else w for w in net.rows[r]) for r in above]
    net.apply(net.attempt(above, [*rows, (v, v + 1, new, v - 1)], (tuple(points[v]),), least=-1e9))
    assert len(net.rows) == 37 and _irregular(net)
    reg._local_steps(net)
    assert len(net.rows) == 36
    assert not _irregular(net)


@pytest.mark.parametrize("flat", [1, 2])
def test_flat_corners_of_the_outline_get_a_second_quad(flat):
    """``flat`` neighbouring vertices at the bottom, a flat arc, have one quad each."""
    quads, points, _ = _grid(6, 3)
    x, r = 0.1 * points[:, 0], 10 - points[:, 1]
    points = np.c_[r * np.sin(x), -r * np.cos(x)]
    top = 7
    if flat == 1:
        old, cut = [2, 3], [(2, 3, 4, 4 + top), (2, 4 + top, 3 + top, 2 + top)]
    else:
        old, cut = [1, 2, 3], [(1, 2, 3, 4), (1, 4, 4 + top, 1 + top), (1 + top, 4 + top, 3 + top, 2 + top)]
    net = _net([q for q in quads if q[0] not in old] + cut, points, range(top))
    before = _outline(net)
    corners = [3] if flat == 1 else [2, 3]
    assert [len(net.at[v]) for v in corners] == [1] * flat
    reg._open_flats(net)
    net.relax()
    assert min(len(net.at[v]) for v in corners) >= 2
    assert _outline(net) == before
    assert _worst(net) >= LOW_QUALITY


def test_change_that_costs_is_taken_back():
    quads, points, whole = _grid(4, 4)
    net = _net(quads, points, whole)
    old = (dict(net.rows), list(net.xy), {v: set(rs) for v, rs in net.at.items()}, dict(net.left), net.cost())
    net.apply(net.merge([(6, 12)], least=-1e9))
    net.apply(net.attempt(*next(reg._opens(net, 6)), least=-1e9))
    assert net.rows != old[0]
    net.revert()
    net.revert()
    assert (net.rows, net.xy, net.at, net.left) == old[:4]
    assert net.cost() == pytest.approx(old[4], rel=1e-12)


@pytest.mark.parametrize("name", ["donut", "annulus"])
def test_remembered_costs_and_neighbours_are_right(name):
    """The pass keeps costs and neighbours of places without news. After all the
    changes they are the same as in a net made from the result."""
    tris = BUNDLED[name]()
    quads = tri2quad(tris, convex_quads=False)
    size = reg._wanted_size(tris, quads.points[:, :2])
    given = reg.vertices_at(quads, tris.points)[0]
    net = reg.QuadNet(quads.connectivity_list, quads.points, size, np.flatnonzero(given).tolist())
    net.relax()
    reg._close_strips(net)
    reg._local_steps(net)
    reg._walks(net)
    fresh = reg.QuadNet(list(net.rows.values()), net.xy, net.size, net.keep)
    assert net.cost() == pytest.approx(fresh.cost(), rel=1e-12)
    assert (net.ahead, net.behind, net.ideal) == (fresh.ahead, fresh.behind, fresh.ideal)
    for v in fresh.at:
        assert net.around(v) == fresh.around(v)
        assert {net.rows[r] for r in net.nearby(v)} == {fresh.rows[r] for r in fresh.nearby(v)}
    assert {e: net.rows[r] for e, r in net.left.items()} == {e: fresh.rows[r] for e, r in fresh.left.items()}


# -- rules for the mesh ------------------------------------------------------------


def _is_at(mesh, points):
    """For each point whether ``mesh`` has a vertex exactly there."""
    have = {tuple(p) for p in mesh.points[:, :2].tolist()}
    return np.array([tuple(p) in have for p in np.asarray(points)[:, :2].tolist()])


def _area(mesh):
    x, y = np.moveaxis(mesh.points[mesh.connectivity_list][:, :, :2], 2, 0)
    return 0.5 * float((x * np.roll(y, -1, 1) - np.roll(x, -1, 1) * y).sum())


@pytest.fixture(scope="module", params=["donut", "annulus"])
def sweep(request):
    tris = BUNDLED[request.param]()
    return tris, tri2quad(tris, convex_quads=False)


@pytest.mark.parametrize("share", [0.05, 0.3, 1.0])
def test_protected_points_stay(sweep, share):
    """Inner and outline vertices of the sweep, inserted ones too, chosen at random."""
    tris, quads = sweep
    rng = np.random.default_rng(5)
    chosen = quads.points[rng.random(quads.n_verts) < share]
    out = reg.even_out(quads, tris, protected_points=chosen)
    assert _is_at(out, chosen).all()
    assert _is_at(out, boundary_points(tris)).all()
    assert _area(out) == pytest.approx(_area(tris), rel=1e-12)
    if share == 1.0:
        assert _is_at(quads, out.points[: quads.n_verts]).all()
    else:
        assert not _is_at(out, quads.points).all()


def test_place_that_is_left_out_keeps_its_quads(sweep):
    tris, quads = sweep
    middle = quads.points[quads.connectivity_list][:, :, :2].mean(axis=1)
    place = middle[quads.n_elems // 2]
    out = reg.even_out(quads, tris, leave=[(place, 3.0)])
    size = reg._wanted_size(tris, quads.points[:, :2])[quads.connectivity_list].mean(axis=1)
    near = np.hypot(*(middle - place).T) < 3.0 * size

    def shapes(mesh):
        return {frozenset(map(tuple, q)) for q in mesh.points[mesh.connectivity_list][:, :, :2].tolist()}

    kept = {frozenset(map(tuple, q)) for q in quads.points[quads.connectivity_list[near]][:, :, :2].tolist()}
    assert len(kept) > 5
    assert kept <= shapes(out)
    assert len(shapes(quads) - shapes(out)) > quads.n_elems // 4, "the rest is evened out"


def test_poor_quad_costs_only_its_place(sweep, monkeypatch):
    """One place counts as poor as long as the pass works there."""
    tris, quads = sweep
    place = quads.points[quads.connectivity_list][:, :, :2].mean(axis=1)[quads.n_elems // 2]
    near = quads.points[np.hypot(*(quads.points[:, :2] - place).T).argsort()[:6]]
    tries = []

    def poor_quads(mesh):
        tries.append(mesh)
        return (np.empty((0, 2)) if _is_at(mesh, near).all() else place[None]), 0

    monkeypatch.setattr(pipeline, "_poor_quads", poor_quads)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    # First the pass everywhere, then the mesh without it, then the place left out.
    assert out is tries[-1] and 2 < len(tries) <= 2 + len(pipeline.LEFT_ALONE)
    kept = np.array([_is_at(quads, out.points[row]).all() for row in out.connectivity_list])
    assert 0 < kept.sum() < 0.6 * out.n_elems, "one place is left out, not all"


# (not convex, poor) of the results: with the pass, without it, then with the pass and
# a place left out with each of the three radii.
@pytest.mark.parametrize("grades, best", [
    (((0, 3), (0, 1), (0, 2), (0, 2), (0, 3)), 1),  # without the pass is really better
    (((0, 3), (0, 2), (0, 2), (0, 2), (0, 3)), 2),  # a tie: the pass, least left out
    (((0, 2), (0, 2), (0, 2), (0, 2), (0, 2)), 0),
    (((1, 1), (0, 9), (1, 1), (0, 9), (0, 9)), 3),  # convex quads come first
    (((1, 1), (0, 9), (1, 1), (1, 1), (2, 2)), 1),
])
@pytest.mark.parametrize("sweep", ["donut"], indirect=True)
def test_best_result_when_none_is_free_of_poor_quads(sweep, monkeypatch, grades, best):
    tris, quads = sweep
    here = quads.points[0, :2]
    there = quads.points[np.hypot(*(quads.points[:, :2] - here).T).argmax(), :2]
    given = []

    def poor_quads(mesh):
        given.append(mesh)
        flat, poor = grades[len(given) - 1]
        return np.tile(there if len(given) == 2 else here, (poor, 1)), flat

    monkeypatch.setattr(pipeline, "_poor_quads", poor_quads)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    assert len(given) == 5 and out is given[best]


def test_one_quad_without_area_is_worse_than_two_poor_ones(sweep):
    """The first result has one quad with a corner of 180 degrees, every later one has
    two convex quads with a corner of 174 degrees."""
    tris, quads = sweep
    flat, poor = ((0, 0), (1, 0), (2, 0), (1, 1)), ((0, 0), (1, -0.05), (2, 0), (1, 1))
    first = _separate(flat, ((5, 0), (6, 0), (6, 1), (5, 1)))
    later = _separate(poor, np.array(poor) + (5, 0))
    calls = []
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: calls.append(1) or (later if calls[1:] else first))
    assert out is later


def _separate(*quads):
    points = np.array(quads, float).reshape(-1, 2)
    return CHILmesh(np.arange(len(points)).reshape(-1, 4), np.c_[points, np.zeros(len(points))])


def test_place_that_is_poor_without_the_pass_too_costs_one_more_run(sweep, monkeypatch):
    tris, quads = sweep
    given = []

    def poor_quads(mesh):
        given.append(mesh)
        return quads.points[:1, :2], 0

    monkeypatch.setattr(pipeline, "_poor_quads", poor_quads)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    assert len(given) == 2 and out is given[0]


def test_result_that_was_there_before_is_not_finished_again(sweep, monkeypatch):
    """With every quad left out the pass gives the sweep back, for each radius."""
    tris, quads = sweep
    middle = quads.points[quads.connectivity_list][:, :, :2].mean(axis=1)
    given = []

    def poor_quads(mesh):
        given.append(mesh)
        return (np.empty((0, 2)), 0) if len(given) == 2 else (middle, 1)

    monkeypatch.setattr(pipeline, "_poor_quads", poor_quads)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    assert len(given) == 2 and out is given[1]


# -- sharp corners of the outline ------------------------------------------------------


def test_quad_that_fills_a_sharp_corner_is_not_poor():
    # 6 degrees at the first vertex.
    assert _worst_and_poor(_separate(((0, 0), (10, 0), (11, 0.5), (10, 1)))) == (True, 0, 0)
    # The same corner, but the quad is flat or folds back at the third vertex.
    assert _worst_and_poor(_separate(((0, 0), (10, 0), (10, 0.5), (10, 1)))) == (True, 1, 1)
    assert _worst_and_poor(_separate(((0, 0), (10, 0), (9, 0.5), (10, 1)))) == (True, 1, 1)
    # The sharp corner is free, a second poor corner of the same quad (177 degrees) is not.
    assert _worst_and_poor(_separate(((0, 0), (10, 0), (10.03, 0.5), (10, 1)))) == (True, 1, 0)
    # No sharp corner, but one of 175 degrees: another quad mesh can have a better one.
    assert _worst_and_poor(_separate(((0, 0), (1, -0.05), (2, 0), (1, 1)))) == (True, 1, 0)


def test_two_quads_in_a_sharp_corner_are_poor():
    points = np.array([(0, 0), (10, -1), (11, -0.5), (10, 0), (11, 0.5), (10, 1)], float)
    mesh = CHILmesh(np.array([[0, 1, 2, 3], [0, 3, 4, 5]]), np.c_[points, np.zeros(6)])
    assert _worst_and_poor(mesh) == (True, 2, 0)


def _worst_and_poor(mesh):
    """Whether a corner sine is under the limit, the poor quads, those not convex."""
    places, flat = pipeline._poor_quads(mesh)
    return corner_sines(mesh.points, mesh.connectivity_list).min() < LOW_QUALITY, len(places), flat


def _with_sharp_corners(sides, hole=False):
    """8 by 6 unit squares, cut along changing diagonals, inner vertices moved, and one
    triangle with a corner of 8 degrees on each edge of ``sides``. With ``hole`` 2 by 2
    squares are missing and a corner of 8 degrees reaches into the hole."""
    nx, ny = 8, 6
    rng = np.random.default_rng(1)
    points = np.array([(x, y) for y in range(ny + 1) for x in range(nx + 1)], float)
    inside = ((points > 0) & (points < (nx, ny))).all(axis=1)
    if hole:
        inside &= ~((points >= 3) & (points <= 5)).all(axis=1)
    points[inside] += rng.uniform(-0.25, 0.25, (int(inside.sum()), 2))
    rows = []
    for j in range(ny):
        for i in range(nx):
            if hole and i in (3, 4) and j in (3, 4):
                continue
            a = j * (nx + 1) + i
            b, c, d = a + 1, a + nx + 2, a + nx + 1
            rows += [(a, b, c), (a, c, d)] if rng.random() < 0.5 else [(a, b, d), (b, c, d)]
    points = points.tolist()
    # The outline runs from the first to the second vertex, the corner lies outside.
    places = {"right": ((8, 2), (8, 3), (15, 2.5)), "left": ((0, 4), (0, 3), (-7, 3.5)),
              "top": ((4, 6), (3, 6), (3.5, 13))}
    for side in sides:
        a, b, tip = places[side]
        rows.append((a[1] * (nx + 1) + a[0], len(points), b[1] * (nx + 1) + b[0]))
        points.append(tip)
    if hole:
        # The edge from (3, 3) to (3, 4) gets two more vertices, the corner stands on them.
        a, b = 3 * (nx + 1) + 3, 4 * (nx + 1) + 3
        r = next(k for k, t in enumerate(rows) if a in t and b in t)
        (c,) = set(rows.pop(r)) - {a, b}
        n = len(points)
        points += [(3, 3.4), (3, 3.66), (3 + 0.13 / np.tan(np.radians(4)), 3.53)]
        rows += [(a, n, c), (n, n + 1, c), (n + 1, b, c), (n, n + 2, n + 1)]
        used = sorted({v for t in rows for v in t})
        at = {v: k for k, v in enumerate(used)}
        rows, points = [[at[v] for v in t] for t in rows], [points[v] for v in used]
    return CHILmesh(np.array(rows), np.c_[np.array(points, float), np.zeros(len(points))])


# ``runs``: a second poor corner beside the sharp one, also in the result without the pass,
# takes one more run to find that out, and another one leaves that place out.
# ``quads``, ``more``, ``short``: limits against the result without the pass. They were
# 0.8, 10 and 0.5 for all before the MATLAB merge rule (docs/MAPPING.md, item 16). That
# result now has 52 to 75 quads (73 to 79 before) and more regular vertices, so less is
# left to gain. The mesh with three sharp corners is also worse itself: 19.5 % short edges
# (8.1 % before). Three of the five need a third complete run (two before).
@pytest.mark.parametrize("sides, hole, runs, quads, more, short", [
    # ``short`` was 0.75 from a run that gave 0.71. 9ec0fb0 gave 0.71 to 1.57 in 10 runs with
    # other last digits, now it is 0.85 in every run (2026-12-25).
    (["top"], False, 1, 0.95, 5, 0.86),
    (["right"], False, 3, 0.95, 6, 0.5),
    (["right", "left", "top"], False, 3, 0.8, 9, 0.6),
    ([], True, 2, 0.95, 10, 0.55),
    (["left", "top"], True, 3, 0.85, 20, 0.5),
])
def test_sharp_corners_do_not_switch_the_pass_off(monkeypatch, sides, hole, runs, quads, more, short):
    """A corner of 8 degrees leaves a low quad in every result. The pass stays on in
    the rest of the mesh, and the mesh costs at most two more complete runs."""
    tris = _with_sharp_corners(sides, hole)
    plain = pipeline.post_process_routine(
        tri2quad(tris), preserve_boundary=True, protected_points=boundary_points(tris))
    p = score_script.score(tris, plain)
    done = []
    finish = pipeline.post_process_routine
    monkeypatch.setattr(pipeline, "post_process_routine", lambda *a, **k: done.append(1) or finish(*a, **k))
    s = score_script.score(tris, run_pipeline(tris, preserve_boundary=True))
    assert len(done) == runs
    assert (s["ncvx"], s["lost"]) == (0, 0) and abs(s["area %"]) < 1e-9
    assert len(sides) + hole <= s["<0.2"] <= p["<0.2"]
    assert s["quads"] < quads * p["quads"]
    assert s["val4 %"] > p["val4 %"] + more
    assert s["short %"] < short * p["short %"]


def test_poor_corner_of_the_sweep_can_stay_beside_a_sharp_one():
    """The mesh of the next test before the MATLAB merge rule (docs/MAPPING.md, item 16).
    The result without the pass now has the corner of 177 degrees too, so the pass may
    keep it: the worst corner sine was 0.052 on 2026-12-24 (0.105 before that rule)."""
    points = np.array([(0, 0), (1, 0), (2, 0), (0, 1), (1.157, 1.206), (2, 1), (0, 2), (1, 2),
                       (2, 2), (-9.541, 1.5)])
    rows = np.array([(0, 1, 3), (1, 4, 3), (4, 1, 2), (5, 4, 2), (6, 3, 4), (7, 6, 4),
                     (4, 5, 8), (4, 8, 7), (6, 9, 3)])
    tris = CHILmesh(rows, np.c_[points, np.zeros(10)])
    plain = pipeline.post_process_routine(
        tri2quad(tris), preserve_boundary=True, protected_points=boundary_points(tris))
    out = run_pipeline(tris, preserve_boundary=True)
    worst, before = (corner_sines(m.points, m.connectivity_list).min() for m in (out, plain))
    assert worst >= before - 1e-9


def test_sharp_corner_hides_no_second_poor_corner():
    """2 by 2 squares and a triangle of 6 degrees. The quad in that corner got a second
    corner of 177 degrees, which counted as part of the sharp one."""
    points = np.array([(0, 0), (1, 0), (2, 0), (0, 1), (0.841, 1.141), (2, 1), (0, 2), (1, 2),
                       (2, 2), (-9.541, 1.5)])
    rows = np.array([(0, 1, 4), (0, 4, 3), (1, 2, 4), (2, 5, 4), (3, 4, 6), (4, 7, 6),
                     (4, 5, 8), (4, 8, 7), (6, 9, 3)])
    out = run_pipeline(CHILmesh(rows, np.c_[points, np.zeros(10)]), preserve_boundary=True)
    sines = np.sort(corner_sines(out.points, out.connectivity_list), axis=None)
    assert sines[0] == pytest.approx(np.sin(2 * np.arctan(0.5 / 9.541)), abs=1e-3)
    assert sines[1] > LOW_QUALITY


# -- what the result carries -------------------------------------------------------------


@pytest.mark.parametrize("layered", [True, False])
@pytest.mark.parametrize("name", ["two triangles", "structured"])
def test_result_has_layers_and_the_rest_of_a_mesh(name, layered):
    """Also when post-processing has nothing to do, and for a mesh read without layers."""
    if name == "structured":
        given = BUNDLED[name]()
        rows, points = np.array(given.connectivity_list), np.array(given.points, float)
    else:
        rows, points = np.array([[0, 1, 2], [0, 2, 3]]), np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0.0)])
    points[:, 2] = 4 + 0.1 * points[:, 0]
    mesh = CHILmesh(rows, points, grid_name="my grid", compute_layers=layered, compute_adjacencies=True)
    out = run_pipeline(mesh, preserve_boundary=True)
    fresh = CHILmesh(np.array(out.connectivity_list), np.array(out.points))
    assert out.n_layers == fresh.n_layers > 0
    assert out.layers.keys() == fresh.layers.keys()
    for kind, lists in fresh.layers.items():
        assert len(out.layers[kind]) == len(lists)
        assert all(np.array_equal(a, b) for a, b in zip(out.layers[kind], lists, strict=True)), kind
    assert out.adjacencies.keys() == fresh.adjacencies.keys()
    assert np.array_equal(out.edge2vert(np.arange(out.n_edges)), fresh.edge2vert(np.arange(fresh.n_edges)))
    assert out.grid_name == "my grid" and out.type == fresh.type
    assert np.allclose(out.points[:, 2], 4 + 0.1 * out.points[:, 0], rtol=0, atol=1e-9)


def test_mesh_that_cannot_be_evened_out_is_returned_with_a_reason():
    square = np.array([(0, 0), (1, 0), (1, 1), (0, 1), (2, 1), (2, 2), (1, 2), (2, 0.5)], dtype=float)
    tris = CHILmesh(np.array([(0, 1, 2), (0, 2, 3)]), square[:4])
    mixed = CHILmesh(np.array([(0, 1, 2, 3), (1, 7, 2, 2)]), square, compute_layers=False, compute_adjacencies=True)
    with pytest.warns(UserWarning, match="not evened out.* 1 triangle"):
        assert reg.even_out(mixed, tris) is mixed
    double = CHILmesh(np.array([(0, 1, 2, 3), (0, 1, 4, 2)]), square, compute_layers=False, compute_adjacencies=True)
    with pytest.warns(UserWarning, match="not evened out.* overlap"):
        assert reg.even_out(double, tris) is double


# -- islands that touch each other or the coast ------------------------------------------

def _cells_without(nx, ny, cells, halves=(), seed=3):
    """Triangle mesh of a slightly uneven grid. ``cells`` are cut out, and of the cells in
    ``halves`` the triangle below the diagonal from the lower left corner."""
    rng = np.random.default_rng(seed)
    points = np.array([(x, y, 2 + 0.1 * x) for y in range(ny + 1) for x in range(nx + 1)], dtype=float)
    points[:, :2] += rng.uniform(-0.12, 0.12, (len(points), 2))
    tris = []
    for y in range(ny):
        for x in range(nx):
            a = y * (nx + 1) + x
            b, c, d = a + 1, a + nx + 2, a + nx + 1
            if (x, y) in halves:
                tris.append((a, c, d))
            elif (x, y) not in cells:
                tris += [(a, b, c), (a, c, d)] if rng.random() < 0.5 else [(a, b, d), (b, c, d)]
    used, tris = np.unique(tris, return_inverse=True)
    return CHILmesh(tris.reshape(-1, 3), points[used])


# Name: cells to cut out, half cells to cut out, vertices that the outline passes twice.
TOUCHING = {
    "two islands": ({(3, 3), (4, 4)}, (), 1),
    "island and coast": ({(5, 0), (6, 1)}, (), 1),
    "chain of islands": ({(2, 2), (3, 3), (4, 4), (5, 5)}, (), 3),
    # The channel between y = 3 and y = 4 is one element wide.
    "in a channel": ({(x, y) for x in range(3, 8) for y in (2, 4)}, {(5, 3)}, 1),
    "at the end of a channel": ({(x, y) for x in range(3, 8) for y in (2, 4)} | {(8, 3)}, (), 2),
}


def _passed_twice(mesh):
    """Places of the vertices that the outline passes more than once."""
    ends = mesh.edge2vert(mesh.boundary_edges()).ravel()
    vertex, times = np.unique(ends, return_counts=True)
    return {tuple(p) for p in mesh.points[vertex[times > 2], :2].tolist()}


@pytest.mark.parametrize("name", TOUCHING)
def test_touching_islands_do_not_switch_the_pass_off(name, monkeypatch):
    cells, halves, touches = TOUCHING[name]
    mesh = _cells_without(11, 8, cells, halves)
    before = _passed_twice(mesh)
    assert len(before) == touches
    out = run_pipeline(mesh, preserve_boundary=True)
    assert defects(out.points[:, :2], out.connectivity_list) == {}
    assert _passed_twice(out) == before  # still one vertex each
    outline = {tuple(p) for p in boundary_points(mesh).tolist()}
    assert outline <= {tuple(p) for p in out.points[:, :2].tolist()}
    assert _area(out) == pytest.approx(_area(mesh), rel=1e-12)
    depth = {tuple(p[:2]): p[2] for p in mesh.points.tolist()}
    kept = [p for p in out.points.tolist() if tuple(p[:2]) in outline]
    assert [p[2] for p in kept] == pytest.approx([depth[tuple(p[:2])] for p in kept])
    # Without the pass:
    monkeypatch.setattr(reg, "even_out", lambda quad, *a, **k: quad)
    plain = run_pipeline(mesh, preserve_boundary=True)
    # 0.05 for all before the MATLAB merge rule; the chain of islands gains 0.035 now.
    gain = 0.03 if name == "chain of islands" else 0.05
    assert _regular_share(out) > _regular_share(plain) + gain


def _regular_share(mesh):
    inner = np.setdiff1d(np.arange(mesh.n_verts), mesh.edge2vert(mesh.boundary_edges()))
    return (np.bincount(mesh.connectivity_list.ravel(), minlength=mesh.n_verts)[inner] == 4).mean()


def test_each_fan_at_a_touching_vertex_gets_its_own_copy():
    # Three fans around vertex 0; the second one has two quads, which share the edge 0-6.
    quads = np.array([(0, 1, 2, 3), (4, 6, 0, 5), (0, 6, 7, 8), (9, 10, 11, 0)])
    split, copy_of = reg._split_fans(quads, [0], 12)
    assert copy_of == [0, 0]
    ids = [int(np.setdiff1d(row, range(1, 12))[0]) for row in split]
    assert set(ids) == {0, 12, 13} and ids[1] == ids[2] and len({ids[0], ids[1], ids[3]}) == 3
    assert np.array_equal(np.where(split >= 12, 0, split), quads)


# -- normal path of the pipeline ------------------------------------------------------

# What ``run_pipeline(mesh, preserve_boundary=True)`` reaches, a little rounded: quads,
# least share of regular inner vertices, most edges under half the wanted size, least
# edges of 0.5 to 2 times the size, most edges over 1.4 times the size, all in percent.
# In brackets the same numbers before this pass, on the same meshes:
#   donut      247 quads, 23.2, 28.4, 71.6, 1.4      annulus  476 quads, 35.8, 27.0, 72.3, 6.7
#   structured 351 quads, 91.8,  4.3, 95.7, 0.3      block_o 3165 quads, 80.5,  4.4, 95.6, 0.5
# MATLAB merge rule on counter-clockwise paths (docs/MAPPING.md, item 16): quads were
# 212, 415, 337, 2751 and regular vertices 68.1, 67.1, 96.6, 91.0 % before.
LIMITS = {
    # 205 quads, 64.7 % regular, 1.3 % long and a worst quad of 0.405 before the pass
    # refused changes that turn a quad over; 212, 68.1 %, 0.4 % and 0.506 since then.
    # 211 quads and 73.9 % came from the last digit of a length: 9ec0fb0 gave 203 to 212
    # quads and 68.0 to 74.1 % in 10 runs with other last digits. Now 202, 69.7 %, 5.5 %
    # short and 0.9 % long in every run (2026-12-25).
    "donut": (202, 69.5, 7.0, 89.5, 1.0),
    "annulus": (409, 64.5, 13.0, 86.5, 4.5),
    "structured": (330, 99.9, 0.1, 99.9, 0.1),
    "block_o": (2663, 91.5, 0.8, 99.2, 1.8),
}


@pytest.mark.parametrize("name", LIMITS)
def test_pipeline_keeps_the_boundary_and_the_regularity(name):
    tris = BUNDLED[name]()
    tris.points[:, 2] = 3.0 + 2e-3 * tris.points[:, 0] - 5e-3 * tris.points[:, 1]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = run_pipeline(tris, preserve_boundary=True)
    s = score_script.score(tris, out)
    # Rules without exception.
    assert (s["<0.2"], s["ncvx"], s["lost"]) == (0, 0, 0)
    assert _is_at(out, boundary_points(tris)).all()
    assert out.connectivity_list.shape == (s["quads"], 4), "a triangle or an odd row"
    assert abs(s["area %"]) < 1e-9
    depth = 3.0 + 2e-3 * out.points[:, 0] - 5e-3 * out.points[:, 1]
    assert np.allclose(out.points[:, 2], depth, rtol=0, atol=1e-9 * np.ptp(tris.points[:, :2]))
    # Numbers.
    quads, regular, short, wanted, long = LIMITS[name]
    assert s["quads"] == pytest.approx(quads, rel=0.03)
    assert s["val4 %"] >= regular
    assert s["short %"] <= short
    assert 100 - s["short %"] - s[">2 %"] >= wanted
    assert s[">1.4 %"] <= long


def test_pipeline_gives_the_same_mesh_twice():
    a, b = (run_pipeline(BUNDLED["annulus"](), preserve_boundary=True) for _ in range(2))
    assert np.array_equal(a.connectivity_list, b.connectivity_list)
    assert np.array_equal(a.points, b.points)


@pytest.mark.parametrize("options", [
    {"preserve_boundary": False}, {"fan_valence4": True}, {"refuse_boundary_merge": True},
    {"max_outer_iter": 0}, {"do_post_process": False},
], ids=["boundary may change", "fans", "triangles stay", "no topology passes", "sweep only"])
def test_other_ways_do_not_use_the_pass(monkeypatch, options):
    def even_out(*args, **kwargs):
        raise AssertionError("called")

    monkeypatch.setattr(reg, "even_out", even_out)
    run_pipeline(BUNDLED["donut"](), **{"preserve_boundary": True, **options})


def test_part_of_a_mesh_keeps_its_outline():
    """With a polygon the outline of the part stays, also where it cuts the mesh."""
    tris = BUNDLED["structured"]()
    low, high = tris.points[:, :2].min(axis=0), tris.points[:, :2].max(axis=0)
    x, y = 0.5 * (low + high)
    box = np.array([low - 1, (x, low[1] - 1), (x, y), (low[0] - 1, y)])
    from quadmesh.create_quad_domain import create_quad_domain
    part = create_quad_domain(tris, polygon=box)
    out = run_pipeline(tris, polygon=box, preserve_boundary=True)
    assert 0 < part.n_elems < tris.n_elems
    assert _is_at(out, boundary_points(part)).all()
    assert corner_sines(out.points, out.connectivity_list).min() >= LOW_QUALITY
