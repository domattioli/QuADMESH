"""Post-processing must not make a mesh less valid than it was.

Valid here: every element strictly convex and counter-clockwise, no edge used
twice in the same direction, the domain outline (corners, area, holes) kept.
The checks below measure that from points and connectivity only; they use no
quadmesh helper.
"""
from __future__ import annotations

from collections import Counter
from importlib import resources

import numpy as np
import pytest
from chilmesh import CHILmesh
from scipy.spatial import Delaunay

from quadmesh import run_pipeline, tri2quad
from quadmesh._low_quads import improve_low_quads, lift_worst_corners
from quadmesh.cleanup_boundary_quads import cleanup_boundary_quads
from quadmesh.post_process import fem_smoother, post_process_routine, truss_smoother

FLAT = 1e-9


# -- independent measurements ---------------------------------------------------


def _polys(mesh):
    return [list(dict.fromkeys(int(v) for v in row)) for row in mesh.connectivity_list]


def _worst_sines(mesh) -> np.ndarray:
    """Smallest corner sine of each element."""
    out = []
    for poly in _polys(mesh):
        xy = np.asarray(mesh.points)[poly, :2]
        ahead = np.roll(xy, -1, axis=0) - xy
        back = np.roll(ahead, 1, axis=0)
        cross = back[:, 0] * ahead[:, 1] - back[:, 1] * ahead[:, 0]
        out.append(np.min(cross / (np.hypot(*ahead.T) * np.hypot(*back.T))))
    return np.array(out)


def _n_not_convex(mesh) -> int:
    return int(np.sum(_worst_sines(mesh) <= FLAT))


def _directed_edges(mesh) -> Counter:
    return Counter((a, b) for p in _polys(mesh) for a, b in zip(p, p[1:] + p[:1], strict=True))


def _outline(mesh) -> list:
    """Boundary edges: directed edges without a partner."""
    edges = _directed_edges(mesh)
    return [e for e in edges if (e[1], e[0]) not in edges]


def _assert_conforming(mesh, area=None):
    """No doubled edge, a simple outline at every vertex, and the right area.

    A crack or an overlap changes one of the three.
    """
    assert max(_directed_edges(mesh).values()) == 1
    outline = _outline(mesh)
    assert Counter(a for a, _ in outline) == Counter(b for _, b in outline)
    assert max(Counter(a for a, _ in outline).values()) == 1
    if area is not None:
        assert _area(mesh) == pytest.approx(area, rel=1e-9)


def _area(mesh) -> float:
    total = 0.0
    for poly in _polys(mesh):
        x, y = np.asarray(mesh.points)[poly, :2].T
        total += 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))
    return total


def _has_point(mesh, xy) -> bool:
    used = np.unique(mesh.connectivity_list)
    return bool(np.any(np.all(np.asarray(mesh.points)[used, :2] == np.asarray(xy, float), axis=1)))


# -- meshes ---------------------------------------------------------------------


def _bundled(name):
    return CHILmesh.read_from_fort14(str(resources.files("chilmesh").joinpath("data", name)))


def _square(seed: int, n: int = 9) -> CHILmesh:
    """Unit square, evenly spaced boundary, random interior, Delaunay triangles."""
    rng = np.random.default_rng(seed)
    s = np.linspace(0.0, 1.0, n)
    edge = np.r_[np.c_[s, 0 * s], np.c_[s, 0 * s + 1], np.c_[0 * s[1:-1], s[1:-1]],
                 np.c_[0 * s[1:-1] + 1, s[1:-1]]]
    inner = []
    for p in rng.uniform(0.06, 0.94, (400, 2)):
        if all(np.hypot(*(p - q)) > 0.09 for q in inner):
            inner.append(p)
    pts = np.r_[edge, np.array(inner)]
    tris = Delaunay(pts).simplices
    a, b, c = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
    area = (b - a)[:, 0] * (c - a)[:, 1] - (b - a)[:, 1] * (c - a)[:, 0]
    tris, area = tris[np.abs(area) > 1e-9].copy(), area[np.abs(area) > 1e-9]
    tris[area < 0] = tris[area < 0][:, ::-1]
    return CHILmesh(tris, pts)


def _annulus(seed: int) -> CHILmesh:
    """Delaunay ring between a 12-gon and a hexagon hole, random vertices between."""
    rng = np.random.default_rng(seed)
    a, b = 2 * np.pi * np.arange(12) / 12, 2 * np.pi * np.arange(6) / 6
    pts = [*np.c_[np.cos(a), np.sin(a)], *(0.4 * np.c_[np.cos(b), np.sin(b)])]
    for p in rng.uniform(-1, 1, (400, 2)):
        if 0.5 < np.hypot(*p) < 0.88 and all(np.hypot(*(p - q)) > 0.25 for q in pts):
            pts.append(p)
    pts = np.array(pts)
    tris = Delaunay(pts).simplices
    tris = tris[np.hypot(*pts[tris].mean(axis=1).T) > 0.4 * np.cos(np.pi / 6)]
    return CHILmesh(tris, pts)


# -- boundary cleanup -------------------------------------------------------------


def _corner_strip() -> CHILmesh:
    """A bad quad whose left side vertex is the corner (0, 0) of the domain.

    The bottom side has the flat vertex 1 between 0 and 2. MATLAB merges 0 and
    2 into 1, which cuts the corner off the domain.
    """
    pts = np.array([[0, 0], [1, 0], [2, 0], [1.2, 1.0], [4, 0], [4, 2], [2, 2.2], [0, 2]], float)
    quads = np.array([[0, 1, 2, 3], [2, 4, 5, 3], [3, 5, 6, 7], [0, 3, 7, 7]])
    return CHILmesh(quads, pts)


def test_collapse_keeps_a_domain_corner():
    mesh = _corner_strip()
    area = _area(mesh)
    out = cleanup_boundary_quads(mesh)
    assert out.n_elems == mesh.n_elems - 1, "the flat quad has to go"
    assert _has_point(out, (0, 0)), "domain corner deleted"
    assert _n_not_convex(out) == 0
    _assert_conforming(out, area)


@pytest.mark.parametrize("seed", range(6))
def test_collapse_never_folds_a_neighbour(seed):
    """One cleanup pass on a ring with a coarse hole. A neighbour that turns
    into a dart does not cross itself, so the old bowtie test let it through."""
    raw = tri2quad(_annulus(seed))
    out = cleanup_boundary_quads(raw)
    assert _n_not_convex(out) <= _n_not_convex(raw)
    assert _worst_sines(out).min() >= _worst_sines(raw).min() - FLAT
    _assert_conforming(out)


def test_a_refused_quad_does_not_block_its_neighbour():
    """Two flat quads share vertex 2. The first cannot collapse (its side
    vertices 0 and 2 are protected, its opposing vertex is on the boundary);
    the second can. The first used to reserve the elements around it anyway,
    so no pass ever reached the second."""
    pts = np.array([[0, 0], [1, 0], [2, 0], [3, 0], [4, 0], [6, 0],
                    [1, 1], [3, 1], [6, 2], [0, 2], [2, 2]], float)
    quads = np.array([
        [0, 1, 2, 6], [2, 3, 4, 7], [4, 5, 8, 7],
        [2, 7, 10, 6], [0, 6, 10, 9], [7, 8, 10, 10],
    ])
    mesh = CHILmesh(quads, pts)
    out = cleanup_boundary_quads(mesh, protected_points=pts[[0, 1, 2]])
    assert out.n_elems == mesh.n_elems - 1
    for i in (0, 1, 2):
        assert _has_point(out, pts[i])
    _assert_conforming(out, _area(mesh))


@pytest.mark.parametrize("seed", range(3))
def test_cleanup_keeps_the_square_a_square(seed):
    """The collapse used to cut every corner that a flat quad touched: 2 to 4
    percent of the area on these meshes."""
    out = run_pipeline(_square(seed, n=17), preserve_boundary=False)
    _assert_conforming(out, 1.0)
    for corner in ((0, 0), (1, 0), (1, 1), (0, 1)):
        assert _has_point(out, corner)


def test_coarse_curved_boundary_is_not_eaten():
    """A collapse on a boundary that turns 30 degrees per vertex cuts off a large
    part of an element each time. The domain area must stay within 1 percent."""
    n = 12
    ang = 2 * np.pi * np.arange(n) / n
    rim = np.c_[np.cos(ang), np.sin(ang)]
    mid = 0.6 * rim[1::2]
    pts = np.r_[rim, mid, [[0.0, 0.0]]]
    quads = []
    for k in range(n // 2):
        prev, nxt = 2 * k, (2 * k + 2) % n
        here, left = n + k, n + (k + 1) % (n // 2)
        quads.append([prev, 2 * k + 1, nxt, here])
        quads.append([here, nxt, left, n + n // 2])
    mesh = CHILmesh(np.array(quads), pts)
    assert _n_not_convex(mesh) == 0
    out = cleanup_boundary_quads(mesh)
    assert _area(out) == pytest.approx(_area(mesh), rel=0.01)
    assert _n_not_convex(out) == 0


def test_shift_mode_does_not_turn_flat_quads_into_darts():
    """The shift moves a flat corner into its own quad, so the inside angle
    grows from 180 to 270 degrees. On this mesh the pipeline used to return
    quads that cross their neighbours."""
    raw = tri2quad(_bundled("annulus_200pts.fort.14"))
    out = post_process_routine(raw, can_remove_edges=False)
    assert _n_not_convex(out) <= _n_not_convex(raw)
    assert _worst_sines(out).min() >= _worst_sines(raw).min() - FLAT
    _assert_conforming(out, _area(raw))


@pytest.mark.parametrize("seed", range(2))
def test_pipeline_stops_only_when_no_collapse_is_left(seed):
    """One cleanup pass skips every bad quad next to a collapsed one. The outer
    loop used to stop after five passes with removable flat quads left."""
    out = run_pipeline(_square(seed, n=25), preserve_boundary=False)
    assert cleanup_boundary_quads(out).n_elems == out.n_elems


# -- smoothers ----------------------------------------------------------------------


def _bend(tri_corner: bool = False) -> CHILmesh:
    """Channel around a sharp bend, 6 cells along and 3 across, all convex.

    Its inner bank is a coarse polygon, concave seen from the channel. The FEM
    equilibrium puts the vertices next to it on the wrong side of the bank.
    ``tri_corner`` splits one inner cell into two padded triangles.
    """
    r, th = np.meshgrid([1.0, 1.5, 2.0, 2.5], np.linspace(0, 1.7 * np.pi, 7), indexing="ij")
    pts = np.c_[(r * np.cos(th)).ravel(), (r * np.sin(th)).ravel()]
    quads = [[i * 7 + j, (i + 1) * 7 + j, (i + 1) * 7 + j + 1, i * 7 + j + 1]
             for i in range(3) for j in range(6)]
    if tri_corner:
        a, b, c, d = quads.pop(2)
        quads += [[a, b, c, c], [a, c, d, d]]
    return CHILmesh(np.array(quads), pts)


SMOOTHERS = {
    "fem": lambda m: fem_smoother(m),
    "angle-based": lambda m: fem_smoother(m, n_iter=1, method="angle-based"),
    "truss": lambda m: truss_smoother(m, n_iter=50),
}


@pytest.mark.parametrize("tri_corner", [False, True], ids=["quads", "mixed"])
@pytest.mark.parametrize("name", SMOOTHERS)
def test_smoother_never_lowers_the_worst_corner(name, tri_corner):
    mesh = _bend(tri_corner)
    rim = np.unique(_outline(mesh))
    before = mesh.points.copy()
    out = SMOOTHERS[name](mesh)
    assert _worst_sines(out).min() >= _worst_sines(mesh).min() - FLAT
    _assert_conforming(out, _area(mesh))
    assert np.array_equal(out.points[rim], before[rim]), "boundary vertex moved"
    assert np.array_equal(mesh.points, before), "the caller's mesh was changed"


def test_fem_guard_leaves_a_harmless_solution_alone():
    """The guard must not damp a smoothing step that hurts nothing."""
    mesh = tri2quad(_square(3))
    smoothed = fem_smoother(mesh)
    solution = np.asarray(mesh.direct_smoother())
    assert _worst_sines(CHILmesh(mesh.connectivity_list.copy(), solution)).min() >= (
        _worst_sines(mesh).min() - FLAT
    ), "test mesh no longer fits its purpose"
    inside = np.setdiff1d(np.arange(mesh.n_verts), np.unique(_outline(mesh)))
    assert np.array_equal(smoothed.points[inside, :2], solution[inside, :2])


def test_search_trees_follow_the_smoothed_points():
    """CHILmesh answers point queries from trees built at construction; after
    smoothing they still held the old positions."""
    mesh = _square(1)
    out = fem_smoother(mesh)
    moved = int(np.argmax(np.hypot(*(out.points - mesh.points)[:, :2].T)))
    assert not np.allclose(out.points[moved], mesh.points[moved])
    assert out.nearest_vertices(out.points[moved, :2], k=1).tolist() == [moved]


def test_failed_pass_is_reported():
    """An unknown method used to return the mesh unsmoothed without a word."""
    with pytest.warns(RuntimeWarning, match="no-such-method"):
        fem_smoother(_bend(), method="no-such-method")


# -- whole routine --------------------------------------------------------------------


OPTIONS = [
    {},
    {"preserve_boundary": True},
    {"can_remove_edges": False},
    {"truss_smooth": True},
    {"n_smooth_iter": 0},
    {"max_outer_iter": 0},
    {"max_outer_iter": 1, "max_inner_iter": 1},
]


@pytest.mark.parametrize("options", OPTIONS, ids=lambda o: next(iter(o), "default"))
@pytest.mark.parametrize("raw_options", [
    {}, {"convex_quads": False}, {"refuse_boundary_merge": True},
], ids=["convex", "old-raw", "mixed"])
@pytest.mark.parametrize("make", [
    lambda: _square(0), lambda: _square(4, n=13), lambda: _annulus(0), lambda: _annulus(4),
], ids=["square", "fine-square", "ring", "ring-2"])
def test_routine_is_never_worse_and_leaves_its_input_alone(make, raw_options, options):
    """Never more elements that are not convex and never a lower worst corner,
    whatever the options and whatever ``tri2quad`` returned."""
    source = make()
    raw = tri2quad(source, **raw_options)
    points, rows = raw.points.copy(), raw.connectivity_list.copy()
    out = post_process_routine(raw, **options)
    assert np.array_equal(raw.points, points) and np.array_equal(raw.connectivity_list, rows)
    assert _n_not_convex(out) <= _n_not_convex(raw)
    assert _worst_sines(out).min() >= _worst_sines(raw).min() - FLAT
    _assert_conforming(out)
    if options.get("preserve_boundary") or options.get("can_remove_edges") is False:
        for xy in source.points[np.unique(_outline(source)), :2]:
            assert _has_point(out, xy)
        assert _area(out) == pytest.approx(_area(source), rel=1e-9)


@pytest.mark.parametrize("keep", [False, True], ids=["cleaned", "kept"])
@pytest.mark.parametrize("make", [
    lambda: _bundled("annulus_200pts.fort.14"), lambda: _bundled("donut_domain.fort.14"),
    lambda: _bundled("structuredMesh1.14"), lambda: _square(4, n=17), lambda: _annulus(4),
], ids=["annulus", "donut", "structured", "square", "ring"])
def test_pipeline_leaves_no_poor_quad(make, keep):
    """The FEM pass pulled the vertices of a convex re-cut off their place: 14
    quads of the annulus had a scaled Jacobian under 0.2 (23 with every boundary
    vertex kept)."""
    source = make()
    out = run_pipeline(source, preserve_boundary=keep)
    assert _worst_sines(out).min() >= 0.2
    _assert_conforming(out)
    if keep:
        for xy in source.points[np.unique(_outline(source)), :2]:
            assert _has_point(out, xy)


def _wide_corner() -> CHILmesh:
    """Three quads; the outline turns by 5 degrees at vertex 1, which only the
    first quad uses. Its corner there is 175 degrees wherever vertex 3 goes."""
    dip = np.tan(np.radians(2.5))
    pts = np.array([[-1, 0], [0, -dip], [1, 0], [0, 1], [2, 2], [0, 3], [-2, 2]], float)
    return CHILmesh(np.array([[0, 1, 2, 3], [2, 4, 5, 3], [3, 5, 6, 0]]), pts)


def test_wide_outline_corner_gets_a_second_quad():
    """No move can better a corner whose two edges lie on the boundary. The patch
    is cut again, and every boundary vertex stays."""
    mesh = _wide_corner()
    assert _worst_sines(mesh).min() == pytest.approx(np.sin(np.radians(175)), abs=1e-9)
    assert _worst_sines(improve_low_quads(mesh, recut=False)).min() < 0.1
    out = improve_low_quads(mesh)
    assert _worst_sines(out).min() >= 0.2
    _assert_conforming(out, _area(mesh))
    for v in (0, 1, 2, 4, 5, 6):
        assert _has_point(out, mesh.points[v, :2])


def test_lift_moves_free_vertices_only_and_only_upwards():
    mesh = tri2quad(_annulus(4))
    fixed = np.zeros(mesh.n_verts, dtype=bool)
    fixed[np.unique(_outline(mesh))] = True
    free = np.flatnonzero(~fixed)
    fixed[free[::3]] = True
    before = mesh.points.copy()
    xy = lift_worst_corners(mesh.connectivity_list, mesh.points[:, :2], fixed)
    lifted = CHILmesh(mesh.connectivity_list.copy(), xy)
    assert np.array_equal(mesh.points, before)
    assert np.array_equal(xy[fixed], before[fixed, :2])
    assert _worst_sines(lifted).min() > _worst_sines(mesh).min() + 0.05
    again = lift_worst_corners(mesh.connectivity_list, mesh.points[:, :2], fixed)
    assert np.array_equal(xy, again), "result is not repeatable"


def test_lift_leaves_good_vertices_alone():
    mesh = _bend()
    assert _worst_sines(mesh).min() >= 0.4
    xy = lift_worst_corners(mesh.connectivity_list, mesh.points[:, :2],
                            np.zeros(mesh.n_verts, dtype=bool))
    assert np.array_equal(xy, mesh.points[:, :2])


@pytest.mark.parametrize("options", [
    {"do_post_process": False},
    {"refuse_boundary_merge": True},
    {"refuse_boundary_merge": True, "truss_smooth": True},
    {"polygon": np.array([[-0.1, -0.1], [0.55, -0.1], [0.55, 1.1], [-0.1, 1.1]])},
], ids=["raw", "mixed", "mixed-truss", "polygon"])
@pytest.mark.parametrize("keep", [False, True], ids=["cleaned", "kept"])
def test_pipeline_options_give_a_conforming_mesh(options, keep):
    source = _square(3)
    points, rows = source.points.copy(), source.connectivity_list.copy()
    out = run_pipeline(source, preserve_boundary=keep, **options)
    assert np.array_equal(source.points, points) and np.array_equal(source.connectivity_list, rows)
    _assert_conforming(out)
    if "polygon" not in options:
        assert _area(out) == pytest.approx(1.0, rel=1e-9)
        for corner in ((0, 0), (1, 0), (1, 1), (0, 1)):
            assert _has_point(out, corner)
    if options.get("refuse_boundary_merge"):
        assert any(len(p) == 3 for p in _polys(out)), "test mesh has no boundary triangle"


def test_zero_outer_iterations_only_smooths():
    raw = tri2quad(_square(0))
    out = post_process_routine(raw, max_outer_iter=0)
    assert np.array_equal(out.connectivity_list, raw.connectivity_list)


@pytest.mark.parametrize("keep", [False, True], ids=["cleaned", "kept"])
def test_water_depth_does_not_change_the_mesh(keep):
    """The third coordinate is a depth. The test for a domain corner measured
    its angle in space, so a rough bed turned flat boundary vertices into
    corners and the flat quads stayed."""
    flat = _bundled("donut_domain.fort.14")
    rough = _bundled("donut_domain.fort.14")
    flat.points[:, 2] = 0.0
    rough.points[:, 2] = 50.0 * np.random.default_rng(0).random(rough.n_verts)
    a, b = (run_pipeline(m, preserve_boundary=keep) for m in (flat, rough))
    assert np.array_equal(a.connectivity_list, b.connectivity_list)
    assert np.allclose(a.points[:, :2], b.points[:, :2], rtol=0, atol=1e-9)
