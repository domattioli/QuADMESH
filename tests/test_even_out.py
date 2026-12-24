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

    def low_places(mesh):
        tries.append(mesh)
        return np.empty((0, 2)) if _is_at(mesh, near).all() else place[None]

    monkeypatch.setattr(pipeline, "_low_places", low_places)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    assert out is tries[-1] and 1 < len(tries) <= 1 + len(pipeline.LEFT_ALONE)
    kept = np.array([_is_at(quads, out.points[row]).all() for row in out.connectivity_list])
    assert 0 < kept.sum() < 0.6 * out.n_elems, "one place is left out, not all"


@pytest.mark.parametrize("counts, best", [((3, 2, 2, 3, 1), 4), ((3, 1, 2, 3, 2), 1), ((2, 2, 2, 2, 2), 4)])
def test_result_with_fewest_poor_quads_when_none_is_free_of_them(sweep, monkeypatch, counts, best):
    """The last of the five results is made without the pass; it wins a tie."""
    tris, quads = sweep
    given = []

    def low_places(mesh):
        given.append(mesh)
        return quads.points[: counts[len(given) - 1], :2]

    monkeypatch.setattr(pipeline, "_low_places", low_places)
    out = pipeline._finish_evened(quads, tris, None, lambda mesh: mesh)
    assert len(given) == 5 and out is given[best]


def test_mesh_with_triangle_or_touching_outlines_is_returned_as_it_is():
    square = np.array([(0, 0), (1, 0), (1, 1), (0, 1), (2, 1), (2, 2), (1, 2), (2, 0.5)], dtype=float)
    tris = CHILmesh(np.array([(0, 1, 2), (0, 2, 3)]), square[:4])
    mixed = CHILmesh(np.array([(0, 1, 2, 3), (1, 7, 2, 2)]), square, compute_layers=False, compute_adjacencies=True)
    assert reg.even_out(mixed, tris) is mixed
    touching = CHILmesh(np.array([(0, 1, 2, 3), (2, 4, 5, 6)]), square, compute_layers=False, compute_adjacencies=True)
    assert reg.even_out(touching, tris) is touching


# -- normal path of the pipeline ------------------------------------------------------

# What ``run_pipeline(mesh, preserve_boundary=True)`` reaches, a little rounded: quads,
# least share of regular inner vertices, most edges under half the wanted size, least
# edges of 0.5 to 2 times the size, most edges over 1.4 times the size, all in percent.
# In brackets the same numbers before this pass, on the same meshes:
#   donut      247 quads, 23.2, 28.4, 71.6, 1.4      annulus  476 quads, 35.8, 27.0, 72.3, 6.7
#   structured 351 quads, 91.8,  4.3, 95.7, 0.3      block_o 3165 quads, 80.5,  4.4, 95.6, 0.5
LIMITS = {
    # 205 quads, 64.7 % regular, 1.3 % long and a worst quad of 0.405 before the pass
    # refused changes that turn a quad over; 212, 68.1 %, 0.4 % and 0.506 since then.
    "donut": (212, 67.0, 10.5, 89.5, 1.0),
    "annulus": (415, 66.5, 14.0, 86.0, 4.5),
    "structured": (337, 96.0, 1.5, 98.5, 0.5),
    "block_o": (2751, 90.0, 1.5, 98.5, 1.8),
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
    {}, {"preserve_boundary": True, "fan_valence4": True}, {"preserve_boundary": True, "refuse_boundary_merge": True},
    {"preserve_boundary": True, "max_outer_iter": 0}, {"preserve_boundary": True, "do_post_process": False},
], ids=["default", "fans", "triangles stay", "no topology passes", "sweep only"])
def test_other_ways_do_not_use_the_pass(monkeypatch, options):
    def even_out(*args, **kwargs):
        raise AssertionError("called")

    monkeypatch.setattr(reg, "even_out", even_out)
    run_pipeline(BUNDLED["donut"](), **options)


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
