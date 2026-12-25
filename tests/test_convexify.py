"""Every quad of the ``tri2quad`` output is strictly convex (#147, #140, #145).

The sweep leaves two kinds of non-convex quads: a straight corner at a vertex
that it put in the middle of a boundary edge, and darts made by merging two
triangles. ``quadmesh.convexify`` re-cuts them.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import warnings
from collections import Counter
from functools import lru_cache
from pathlib import Path

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

import _validity as val
from quadmesh import tri2quad
from quadmesh.convexify import (
    convexify_arrays,
    convexify_quads,
    corner_sines,
    nonconvex_rows,
)

BUNDLED = Path(chilmesh.__file__).parent / "data"
CELLS = Path(__file__).resolve().parent / "fixtures" / "fan_cells"
RAW_SWEEP = CELLS.parent / "baselines" / "raw_sweep.json"
# The coordinates of the same output.
RAW_SWEEP_XY = RAW_SWEEP.with_name("raw_sweep_xy.npz")
MESHES = ["Block_O.14", "annulus_200pts.fort.14", "donut_domain.fort.14", "structuredMesh1.14",
          "admesh_tri_h5.08_admesh.npz", "admesh_tri_h7.62_constant.npz"]


def _load(name: str) -> CHILmesh:
    if name.endswith(".npz"):
        d = np.load(CELLS / name)
        p = np.asarray(d["points"], dtype=float)[:, :2]
        return CHILmesh(connectivity=np.asarray(d["elements"], dtype=int)[:, :3],
                        points=np.c_[p, np.zeros(len(p))])
    return CHILmesh.read_from_fort14(BUNDLED / name)


@lru_cache(maxsize=None)
def _outputs(name: str):
    """``(triangle mesh, sweep output, default output)``."""
    mesh = _load(name)
    return mesh, tri2quad(mesh, convex_quads=False), tri2quad(mesh)


def _ids(row) -> list:
    return list(dict.fromkeys(int(v) for v in row if v >= 0))


def _signed_areas(conn, points) -> np.ndarray:
    out = []
    for row in conn:
        x, y = (points[_ids(row), :2] - points[_ids(row)[0], :2]).T
        out.append(0.5 * float(x @ np.roll(y, -1) - np.roll(x, -1) @ y))
    return np.array(out)


def _boundary(conn, points) -> set:
    """Boundary edges as coordinate pairs; also checks that no edge is used by
    more than two elements or twice in the same direction."""
    directed = Counter()
    for row, area in zip(conn, _signed_areas(conn, points), strict=True):
        ids = _ids(row) if area > 0 else _ids(row)[::-1]
        directed.update(zip(ids, ids[1:] + ids[:1], strict=True))
    assert max(directed.values()) == 1, "two elements on the same side of an edge"
    return {frozenset((tuple(points[a, :2]), tuple(points[b, :2])))
            for a, b in directed if (b, a) not in directed}


def _assert_same_region(conn0, points0, conn1, points1) -> None:
    """The second mesh covers the region of the first with the same boundary
    edges, keeps every old vertex in place and inverts nothing."""
    assert np.array_equal(points1[: len(points0)], points0)
    a0, a1 = _signed_areas(conn0, points0), _signed_areas(conn1, points1)
    assert np.all(np.sign(a1) == np.sign(a0[0]))
    assert a1.sum() == pytest.approx(a0.sum(), rel=1e-9)
    assert _boundary(conn1, points1) == _boundary(conn0, points0)


@pytest.mark.parametrize("name", MESHES)
def test_tri2quad_output_is_strictly_convex(name):
    mesh, sweep, out = _outputs(name)
    conn = np.asarray(out.connectivity_list)

    # The sweep of structuredMesh1 has squares only; the others give the test work to do.
    assert (len(nonconvex_rows(sweep.connectivity_list, sweep.points)) > 0) == (name != "structuredMesh1.14")
    assert all(len(_ids(row)) == 4 for row in conn)
    assert len(nonconvex_rows(conn, out.points)) == 0
    _assert_same_region(np.asarray(sweep.connectivity_list), sweep.points, conn, out.points)
    # Every vertex of the triangle mesh is still there, at the same place.
    n = len(mesh.points)
    assert np.array_equal(out.points[:n, :2], np.asarray(mesh.points)[:, :2])


@pytest.mark.parametrize("name", MESHES)
def test_shape_does_not_get_worse(name):
    def shape(m):
        polys = m.points[:, :2][np.asarray(m.connectivity_list)]
        return corner_sines(polys).min(axis=1)

    _, sweep, out = _outputs(name)
    before, after = shape(sweep), shape(out)
    assert np.median(after) >= np.median(before) - 0.01
    if name == "structuredMesh1.14":  # squares only, nothing to improve
        assert np.array_equal(before, after) and before.min() > 0.999
        return
    assert after.mean() > before.mean()
    assert np.sum(after < 0.2) < np.sum(before < 0.2)


# Meshes of the kinds named in the issues, made here because the meshes of the
# reports are not public. ``size(q)`` is the wanted edge length at point ``q``.


def _side(start, end, size) -> np.ndarray:
    """Points from ``start`` to just before ``end``, ``size`` apart."""
    start, end = np.array(start, dtype=float), np.array(end, dtype=float)
    length, at = float(np.hypot(*(end - start))), [0.0]
    while at[-1] < length:
        at.append(at[-1] + size(start + at[-1] / length * (end - start)))
    n = max(1, len(at) - 1)
    return start + np.array(at[:n])[:, None] / at[n] * (end - start)


def _graded_mesh(border: np.ndarray, size, seed: int) -> val.Mesh:
    """Triangles inside ``border`` with random points about ``size`` apart."""
    from matplotlib.path import Path as Outline

    inside = Outline(np.vstack([border, border[:1]])).contains_points
    points = border
    for q in np.random.default_rng(seed).uniform(border.min(0), border.max(0), (3000, 2)):
        if inside(q[None])[0] and np.hypot(*(points - q).T).min() > 0.8 * size(q):
            points = np.vstack([points, q])
    return val._delaunay(points, inside)


def _quarter_ring(seed: int) -> val.Mesh:
    """#145 a: a quarter of a ring, edge length linear in the radius."""
    def size(q):
        return 0.12 * np.hypot(*q)

    turn = np.linspace(0, np.pi / 2, 14)
    arc = np.c_[np.cos(turn), np.sin(turn)]
    border = [2.5 * arc[:-1], _side([0, 2.5], [0, 1], size), arc[:0:-1], _side([1, 0], [2.5, 0], size)]
    return _graded_mesh(np.vstack(border), size, seed)


def _graded_channel(seed: int) -> val.Mesh:
    """#145 b: a coarse channel with a line of small elements across it."""
    def size(q):
        return 0.12 * (1.0 + 1.25 * abs(q[0] - 2.0))

    corners = [(0, 0), (4, 0), (4, 1), (0, 1)]
    sides = [_side(a, b, size) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]
    return _graded_mesh(np.vstack(sides), size, seed)


def _jagged_coast(seed: int) -> val.Mesh:
    """#140: every second coast vertex is a bay, where two triangles of the
    boundary layer can join to a dart."""
    x = np.arange(0, 4.01, 0.25)
    depth = np.random.default_rng(seed).uniform(0.05, 0.12, len(x)) * (-1.0) ** np.arange(len(x))
    sides = [np.c_[x, depth], _side([4, 1.2], [0, 1.2], lambda q: 0.25)]
    return _graded_mesh(np.vstack(sides), lambda q: 0.2, seed)


@pytest.mark.parametrize("seed", [0, 1, 3])
@pytest.mark.parametrize("make, defect", [
    (_quarter_ring, "straight"), (_graded_channel, "straight"), (_jagged_coast, "dart")])
def test_reported_kinds_of_mesh_come_out_convex(make, defect, seed):
    """The sweep (``convex_quads=False``) leaves the reported defect in the
    boundary layer of every mesh: a corner of 180 degrees (scaled Jacobian 0) or
    a dart. The default output has none. ``_validity`` is the judge; it shares no
    code with the re-cut."""
    source = make(seed)
    points, tris = source
    mesh = CHILmesh(tris, np.c_[points, np.zeros(len(points))])

    sweep = tri2quad(mesh, convex_quads=False)
    conn, xy = np.asarray(sweep.connectivity_list), sweep.points[:, :2]
    bad = val.nonconvex_rows(xy, conn, 1e-9)
    coast = {v for edge in val.boundary_edges(val.elements(conn)) for v in edge}
    on_coast = [r for r in bad if coast & set(conn[r].tolist())]
    worst = np.array([val.corner_sines(xy[conn[r]]).min() for r in on_coast])
    assert np.any(np.abs(worst) < 1e-9 if defect == "straight" else worst < -0.1)

    out = tri2quad(mesh)
    assert val.nonconvex_rows(out.points, out.connectivity_list, 1e-6) == []
    assert val.defects(out.points, out.connectivity_list, source) == {}


def _shortest_side(mesh) -> float:
    polys = np.asarray(mesh.points)[:, :2][np.asarray(mesh.connectivity_list)]
    return float(np.hypot(*np.moveaxis(np.roll(polys, -1, axis=1) - polys, 2, 0)).min())


@pytest.mark.parametrize("name", MESHES)
def test_recut_makes_no_tiny_edge(name):
    """A grade that sees only corner sines put new vertices next to old ones:
    the shortest edge fell to 1.8 % of the shortest one of the sweep.

    The limit was 0.9. Block_O had 1.0 only because of the last digit of a length: the
    code of 9ec0fb0 gave 0.5 to 2.0 in 10 runs with other last digits. Now it is 0.855
    in every run (2026-12-25)."""
    _, sweep, out = _outputs(name)
    assert _shortest_side(out) >= 0.85 * _shortest_side(sweep)


def test_switched_off_skips_the_recut(monkeypatch):
    """The C++ port is compared with the plain sweep, so nothing may touch it."""
    module = importlib.import_module("quadmesh.tri2quad")

    def boom(*_args):
        raise AssertionError("convexify_arrays was called")

    monkeypatch.setattr(module, "convexify_arrays", boom)
    mesh = _load("donut_domain.fort.14")
    assert tri2quad(mesh, convex_quads=False).n_elems > 0
    with pytest.raises(AssertionError, match="was called"):
        tri2quad(mesh)


def _digest(table, kind: str) -> str:
    return hashlib.sha256(np.asarray(table).astype(kind).tobytes()).hexdigest()


@lru_cache(maxsize=None)
def _sweep_and_reference(name: str, path: str):
    """The output with ``convex_quads=False`` and its entry in ``raw_sweep.json``,
    first written by the code of commit ab19e4e, before the re-cut existed. Written
    again on 2026-12-24 for the MATLAB merge rule on counter-clockwise paths
    (docs/MAPPING.md, item 16), and on 2026-12-25 for scores rounded to 9 digits, which
    changed how ties are decided.
    The C++ port and stored results are compared with that output."""
    sweep = _outputs(name)[1] if path == "default" else tri2quad(
        _load(name), convex_quads=False, fan_valence4=True)
    return sweep, json.loads(RAW_SWEEP.read_text())[name][path]


@pytest.mark.parametrize("path", ["default", "fan"])
@pytest.mark.parametrize("name", MESHES)
def test_switched_off_output_is_the_old_output(name, path):
    """The same rows, and places that agree to 1e-9 of the size of the mesh: the last digit
    of a place depends on the processor (tests/test_same_on_every_machine.py)."""
    sweep, want = _sweep_and_reference(name, path)
    assert (sweep.n_elems, sweep.n_verts) == (want["quads"], want["vertices"])
    assert _digest(sweep.connectivity_list, "<i8") == want["connectivity"]
    with np.load(RAW_SWEEP_XY) as stored:
        old = stored[f"{name}|{path}"]
    off = np.abs(sweep.points[:, :2] - old).max(axis=1)
    rows = np.flatnonzero(off > 1e-9 * np.ptp(old, axis=0).max())
    if len(rows):
        pytest.fail(f"{len(rows)} vertices moved, by {off.max():.3e} at most: " + "; ".join(
            f"{i} from {old[i].tolist()} to {sweep.points[i, :2].tolist()}" for i in rows[:5]))


@pytest.mark.parametrize("path", ["default", "fan"])
@pytest.mark.parametrize("name", MESHES)
def test_switched_off_depth_is_the_pinned_depth_bit_for_bit(name, path):
    """Apart from x and y, because the depth of inserted vertices is a choice of
    its own."""
    # Pinned again for donut_domain, the only mesh here with a bed (depth 5 at
    # every node): inserted vertices had depth 0 and now have the depth of the
    # input surface, 5. Default fa58c89a90c2.. became 202a8911a53d.., fan
    # 97ffe46596ed.. became 4d2783328a83... x, y and connectivity did not change.
    sweep, want = _sweep_and_reference(name, path)
    assert _digest(sweep.points[:, 2], "<f8") == want["z"]


# Small patches, one per kind of re-cut: (points, quads, kind, new vertices).
_ROW = [[0, 0], [1, 0], [2, 0], [3, 0]]
PATCHES = {
    # A straight corner at 1; vertex 2 is a bend, so the cut 1-4 is enough.
    "straight, neighbour has a bend": (
        [[0, 0], [1, 0], [2, 0], [3, 0.8], [2.8, 1.8], [1.2, 1.4]],
        [[0, 1, 2, 5], [2, 3, 4, 5]], "no vertex", 0),
    # 0 to 3 are on one line: 1 and 2 both need an edge into the patch.
    "straight, neighbour straight too": (
        _ROW + [[3, 1], [1.5, 1.2]], [[0, 1, 2, 5], [2, 3, 4, 5]], "two vertices", 2),
    "straight, no neighbour": ([[0, 0], [1, 0], [2, 0], [1, 1.5]], [[0, 1, 2, 3]], "four vertices", 4),
    "dart, no neighbour": ([[0, 0], [1, 0.6], [2, 0], [1, 2]], [[0, 1, 2, 3]], "four vertices", 4),
    # Reflex at 1. A cut from 1 to 4 leaves two thin quads; one vertex does not.
    "dart next to a flat quad": (
        [[0, 0], [1, 0.5], [2, 0], [1, 2], [3, 0.2], [2.6, 1.9]],
        [[0, 1, 2, 3], [2, 4, 5, 3]], "one vertex", 1),
}


@pytest.mark.parametrize("name", sorted(PATCHES))
def test_recut_of_one_patch(name):
    points, quads, kind, new = PATCHES[name]
    points, quads = np.array(points, dtype=float), np.array(quads)
    out, xy, report = convexify_arrays(quads, points)
    assert report == (1, 0, 0, {kind: 1}, new)
    assert len(xy) == len(points) + new
    assert len(nonconvex_rows(out, xy)) == 0
    _assert_same_region(quads, points, out, xy)


def test_sharp_corner_is_removed_without_a_new_vertex():
    """Both quads are convex, but one corner is 174 degrees wide. The other way to
    cut the hexagon in two gives almost right angles."""
    points = np.array([[0.6, 1.6], [-1.8, 0.6], [-1.4, -0.8], [-1.0, -1.8], [1.2, -1.4], [1.4, -0.2]])
    quads = np.array([[0, 1, 2, 3], [3, 4, 5, 0]])
    assert 0 < corner_sines(points[quads]).min() < 0.11
    out, xy, report = convexify_arrays(quads, points)
    assert report == (0, 0, 1, {"no vertex": 1}, 0)
    assert corner_sines(xy[out]).min() > 0.9


def test_isolated_quads_always_have_a_recut():
    """A quad with a straight or reflex corner needs no neighbour. The corners
    are as wide as 350 degrees and the quads as thin as 1:20."""
    rng = np.random.default_rng(3)
    quad = np.array([[0, 1, 2, 3]])
    for case in range(200):
        half, height = rng.uniform(0.2, 1.0), rng.uniform(0.05, 1.0)
        # Tip at the top, wings left and right, notch between line and tip.
        notch = 0.0 if case % 2 else rng.uniform(0.01, 0.9) * height
        points = np.array([[-half, 0], [0, notch], [rng.uniform(0.2, 1.0), 0], [0, height]])
        turn = rng.uniform(0, 2 * np.pi)
        points = points @ [[np.cos(turn), np.sin(turn)], [-np.sin(turn), np.cos(turn)]]
        out, xy, report = convexify_arrays(quad, points)
        assert (report.found, report.remaining) == (1, 0), points
        assert len(nonconvex_rows(out, xy)) == 0
        _assert_same_region(quad, points, out, xy)


def test_result_does_not_depend_on_the_origin():
    """Projected coordinates are large (1e6) and quads small (1): a cross
    product of plain coordinates would lose the sign of the area."""
    points, quads, *_ = PATCHES["straight, neighbour straight too"]
    points, quads = np.array(points), np.array(quads)
    near, xy, _ = convexify_arrays(quads, points)
    far, xy_far, _ = convexify_arrays(quads, points * 2.0 ** -6 + [2.0 ** 22, 2.0 ** 23])
    assert np.array_equal(near, far)
    assert np.allclose((xy_far - [2.0 ** 22, 2.0 ** 23]) * 2.0 ** 6, xy, atol=1e-6)


def test_new_vertices_get_the_depth_around_them():
    points, quads, *_ = PATCHES["straight, neighbour straight too"]
    depth = np.array([10.0, 11, 12, 13, 14, 15])
    _, xyz, _ = convexify_arrays(np.array(quads), np.c_[points, depth])
    assert xyz[:6, 2].tolist() == depth.tolist()
    assert xyz[6:, 2].tolist() == [12.5, 12.5]


@pytest.mark.parametrize("pad", ["repeat", "minus one"])
def test_mixed_mesh_keeps_its_triangles(pad):
    """Triangle rows are not re-cut, not lost and not moved to another row."""
    points = np.array([[0, 0], [1, 0], [2, 0], [1, 1.5], [3, 1.4], [-1, 1.3], [0.2, 2.6]])
    tail = {"repeat": lambda t: t + t[-1:], "minus one": lambda t: t + [-1]}[pad]
    conn = np.array([tail([2, 4, 3]), [0, 1, 2, 3], tail([0, 3, 5]), tail([5, 3, 6])])
    mesh = CHILmesh(conn.copy(), np.c_[points, np.zeros(7)], grid_name="mixed")
    given, xyz = np.array(mesh.connectivity_list), np.array(mesh.points)

    out = convexify_quads(mesh, protected=range(7))

    got = np.asarray(out.connectivity_list)
    assert np.array_equal(mesh.connectivity_list, given) and np.array_equal(mesh.points, xyz)
    assert [set(_ids(got[r])) for r in (0, 2, 3)] == [{2, 4, 3}, {0, 3, 5}, {5, 3, 6}]
    assert sum(len(_ids(r)) == 3 for r in got) == 3
    assert len(got) == 3 + 5 and out.grid_name == "mixed"
    quads = np.array([r for r in got if len(_ids(r)) == 4])
    assert len(nonconvex_rows(quads, out.points)) == 0
    # CHILmesh reorders rows padded with -1, so compare them counter-clockwise.
    ccw = [[r if a > 0 else r[::-1] for r, a in zip(c, _signed_areas(c, p), strict=True)]
           for c, p in ((given, xyz), (got, out.points))]
    _assert_same_region(ccw[0], xyz, ccw[1], out.points)


def test_good_mesh_is_returned_as_it_is():
    mesh = CHILmesh(np.array([[0, 1, 2, 3]]), np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0.0]]))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert convexify_quads(mesh) is mesh


def test_quad_that_cannot_be_convex_is_reported():
    """A quad that folds back on itself (corner of 0 degrees at 0) has no
    convex re-cut. It must be counted, not hidden."""
    points = np.array([[0, 0], [1, 0], [2, 0], [1.5, 0], [0, 5], [1, 5], [1, 6], [0, 6]], dtype=float)
    quads = np.array([[0, 1, 2, 3], [4, 5, 6, 7]])
    out, xy, report = convexify_arrays(quads, points)
    assert (report.found, report.remaining, report.recuts) == (1, 1, {})
    assert np.array_equal(out, quads) and np.array_equal(xy, points)
    mesh = CHILmesh(quads, np.c_[points, np.zeros(8)])
    with pytest.warns(RuntimeWarning, match=r"1 quad\(s\) are not strictly convex"):
        assert convexify_quads(mesh) is mesh
