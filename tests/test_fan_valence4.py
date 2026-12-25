"""#133 valence-4 fan (``fan_valence4``, default off).

Fixtures in ``fixtures/fan_cells/`` are ADMESH triangle inputs from
domattioli/quadmesh-rl-experiments (sha256 in ``sha256.txt``):
``h5.08_admesh`` from ``quadmesh_port/inputs_admesh_size/`` (0767cdb) and the
two constant cells from ``keepers/004/quadmeshplus_inputs/``. The 5.08 cells
left one hole each in an earlier fan port; they pin the closing step.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from chilmesh import CHILmesh
from quadmesh import _tri_removal as tr
from quadmesh.pipeline import run_pipeline

t2q = sys.modules["quadmesh.tri2quad"]  # the package exports a function of this name
CELLS = Path(__file__).resolve().parent / "fixtures" / "fan_cells"
# Quad count of the default path (fan off). af3c2ac gave 526, 872, 380;
# #131 (valence-driven split choice) changed it to 587, 1031, 371.
# #147: those meshes were not valid. They held 20, 13 and 7 quads with a corner of
# 180 degrees or more (scaled Jacobian 0), all of them below 0.2. The re-cut in
# ``quadmesh.convexify`` puts more quads in their place: 628, 1062, 383, of which
# none is non-convex and none is below 0.2.
# ``quadmesh._regular`` evens out the sweep when every boundary vertex is kept, as in
# ``_run``: 503, 761, 335. Regular inner vertices 72, 80, 72 % -> 90, 92, 89 %; edges
# under half the input size 10.0, 11.4, 6.1 % -> 0.6, 0.6, 1.4 %; worst scaled Jacobian
# 0.42, 0.40, 0.44 -> 0.63, 0.41, 0.58. Edges over 1.4 times the size: 0.1, 0.7, 0.2 %
# -> 0.6, 0.1, 0.4 %.
# MATLAB merge rule on counter-clockwise paths (docs/MAPPING.md, item 16): 503, 761, 335 before.
# Scores rounded to 9 digits (tests/test_same_on_every_machine.py): 5.08_admesh 506 -> 504.
DEFAULT_QUADS = {"5.08_admesh": 504, "5.08_constant": 717, "7.62_constant": 341}


def _load(name):
    d = np.load(CELLS / f"admesh_tri_h{name}.npz")
    P0 = np.asarray(d["points"])[:, :2]
    T0 = np.asarray(d["elements"])[:, :3].astype(int)
    return P0, T0


def _run(P0, T0, **kw):
    mesh = CHILmesh(connectivity=T0, points=np.c_[P0, np.zeros(len(P0))])
    q = run_pipeline(mesh, preserve_boundary=True, **kw)
    P = np.asarray(q.points)[:, :2]
    els = [list(dict.fromkeys(int(v) for v in row)) for row in np.asarray(q.connectivity_list)]
    return P, els


def _area(P, e):
    x, y = P[e, 0], P[e, 1]
    return 0.5 * float(x @ np.roll(y, -1) - np.roll(x, -1) @ y)


def _whole(P0, T0, P, els):
    """Return (triangles, doubled directed edges, boundary loops, area ratio)."""
    tris = sum(1 for e in els if len(e) == 3)
    d, und = {}, {}
    for e in els:
        e = e if _area(P, e) > 0 else e[::-1]
        for i in range(len(e)):
            k = (e[i], e[(i + 1) % len(e)])
            d[k] = d.get(k, 0) + 1
            u = (min(k), max(k))
            und[u] = und.get(u, 0) + 1
    doubled = sum(1 for v in d.values() if v > 1)
    bnd = [k for k, v in und.items() if v == 1]
    nb = {}
    for a, b in bnd:
        nb.setdefault(a, []).append(b)
        nb.setdefault(b, []).append(a)
    seen, loops = set(), 0
    for s in nb:
        if s in seen:
            continue
        loops += 1
        stack = [s]
        while stack:
            v = stack.pop()
            if v in seen:
                continue
            seen.add(v)
            stack.extend(nb[v])
    a_in = sum(abs(_area(P0, list(t))) for t in T0)
    a_out = sum(abs(_area(P, e)) for e in els)
    return tris, doubled, loops, a_out / a_in


@pytest.mark.parametrize("name", sorted(DEFAULT_QUADS))
def test_default_off_unchanged(name):
    P0, T0 = _load(name)
    P, els = _run(P0, T0)
    P2, els2 = _run(P0, T0, fan_valence4=False)
    assert len(els) == DEFAULT_QUADS[name]
    assert els == els2 and np.array_equal(P, P2)


@pytest.mark.parametrize("post", [False, True])
@pytest.mark.parametrize("name", sorted(DEFAULT_QUADS))
def test_fan_mesh_whole(name, post, monkeypatch):
    ctxs = []
    orig = tr.SweepContext.__init__

    def init(self, *a, **k):
        orig(self, *a, **k)
        ctxs.append(self)

    monkeypatch.setattr(tr.SweepContext, "__init__", init)
    P0, T0 = _load(name)
    P, els = _run(P0, T0, fan_valence4=True, do_post_process=post)
    tris, doubled, loops, ratio = _whole(P0, T0, P, els)
    assert tris == 0
    assert doubled == 0
    assert loops == 1
    assert ratio == pytest.approx(1.0, abs=1e-9)
    assert ctxs and len(ctxs[0].fan_records) > len(ctxs[0].fan_undone)


def _raw_rows(P0, T0, post):
    mesh = CHILmesh(connectivity=T0, points=np.c_[P0, np.zeros(len(P0))])
    q = run_pipeline(mesh, preserve_boundary=True, fan_valence4=True, do_post_process=post)
    return np.asarray(q.points)[:, :2], np.asarray(q.connectivity_list)


@pytest.mark.parametrize("post", [False, True])
@pytest.mark.parametrize("name", sorted(DEFAULT_QUADS))
def test_fan_rows_have_four_distinct_vertices(name, post):
    """_fan4_undo zeroes a connectivity row; no such row may reach the output."""
    P0, T0 = _load(name)
    P, rows = _raw_rows(P0, T0, post)
    assert rows.shape[1] == 4
    for r in rows:
        assert len(set(int(v) for v in r)) == 4, r


@pytest.mark.parametrize("name", sorted(DEFAULT_QUADS))
def test_fan_no_straight_corner_at_lone_node(name):
    """No quad keeps a straight corner at a node that only it uses (boundary bisect)."""
    P0, T0 = _load(name)
    P, rows = _raw_rows(P0, T0, False)
    count = np.bincount(rows.ravel(), minlength=len(P))
    for r in rows:
        r = [int(v) for v in r]
        poly = P[r] if tr._signed_area(P[r]) > 0 else P[r[::-1]]
        rr = r if tr._signed_area(P[r]) > 0 else r[::-1]
        s = tr._corner_sines(poly)
        for k, v in enumerate(rr):
            if count[v] == 1:
                assert s[k] > tr.SweepContext.MIN_SINE, (r, v, s)


@pytest.mark.parametrize("mirror", [1.0, -1.0])
def test_resplit_two_straight_nodes(mirror):
    """a, p, b, x on one straight boundary: cut 1 fails, cut 2 adds two nodes."""
    P = np.array([[0, 0], [1, 0], [2, 0], [3, 0], [3, 1], [1.5, 1.2]], float) * [mirror, 1.0]
    q, pts, n = tr.resplit_straight_boundary_quads(np.array([[0, 1, 2, 5], [2, 3, 4, 5]]), P, 0.06)
    assert n == 1 and len(q) == 4 and len(pts) == len(P) + 2
    area = sum(abs(tr._signed_area(pts[e])) for e in q)
    assert area == pytest.approx(abs(tr._signed_area(P[[0, 1, 2, 5]])) + abs(tr._signed_area(P[[2, 3, 4, 5]])))
    for e in q:
        assert tr._signed_area(pts[e]) > 0
        assert tr._corner_sines(pts[e]).min() > 0.06


def test_resplit_one_cut_no_new_node():
    """Only p is straight: cut on the diagonal p-s3, no node added."""
    P = np.array([[0, 0], [1, 0], [2, 0], [3, 0.4], [3, 1.4], [1.5, 1.2]], float)
    q, pts, n = tr.resplit_straight_boundary_quads(np.array([[0, 1, 2, 5], [2, 3, 4, 5]]), P, 0.06)
    assert n == 1 and len(q) == 2 and len(pts) == len(P)
    for e in q:
        assert tr._corner_sines(pts[e] if tr._signed_area(pts[e]) > 0 else pts[e[::-1]]).min() > 0.06


def _random_mesh(seed):
    """Graded random Delaunay mesh, deterministic per seed: an annulus for
    seeds divisible by 3, else a square or a channel."""
    from scipy.spatial import Delaunay
    g = np.random.default_rng(seed)
    kind, n = seed % 3, int(g.integers(12, 60))
    if kind == 0:
        ri = g.uniform(.2, .6)
        k = max(6, int(n * ri))
        a, b = (np.linspace(0, 2 * np.pi, c, endpoint=False) for c in (n, k))
        ring = np.r_[np.c_[np.cos(a), np.sin(a)], ri * np.c_[np.cos(b), np.sin(b)]]
        area, lo, hi, w = np.pi * (1 - ri * ri), -1, 1, 1.0
    else:
        w = 1.0 if kind == 1 else g.uniform(.15, .4)
        nx, ny = n // 2 + 2, max(2, int((n // 2 + 2) * w))
        x, y = np.linspace(0, 1, nx), np.linspace(0, w, ny + 1)
        ring = np.r_[np.c_[x, 0 * x], np.c_[x, 0 * x + w],
                     np.c_[0 * y[1:-1], y[1:-1]], np.c_[0 * y[1:-1] + 1, y[1:-1]]]
        area, lo, hi = w, 0, 1

    def inside(q, e):
        if kind == 0:
            return (np.hypot(*q.T) < 1 - e) & (np.hypot(*q.T) > ri + e)
        return (q[:, 0] > e) & (q[:, 0] < 1 - e) & (q[:, 1] > e) & (q[:, 1] < w - e)

    h = np.sqrt(area / (n * n / 12))
    tries = g.uniform(lo, hi, (6000, 2))
    if kind == 2:
        tries[:, 1] *= w
    P, grade = ring, g.uniform(0, .8)
    for q in tries[inside(tries, .5 * h)]:
        if np.min(np.hypot(*(P - q).T)) > h * (1 - grade * abs(q[0]) * .9):
            P = np.r_[P, [q]]
    T = Delaunay(P).simplices
    A = np.array([_area(P, list(t)) for t in T])
    keep = np.abs(A) > 1e-9
    if kind == 0:
        keep &= np.hypot(*P[T].mean(1).T) > ri * np.cos(np.pi / k) * .999
    T = np.array([t if a > 0 else t[::-1] for t, a in zip(T[keep], A[keep], strict=True)])
    used = np.unique(T)
    return P[used], np.searchsorted(used, T)


@pytest.mark.parametrize("seed", [8, 28, 32])
def test_fan_nodes_keep_valence_4_next_to_a_vertex_split(seed, monkeypatch):
    """Raw output: every fan node is a corner of exactly 4 quads, no triangle
    is left, and every quad that holds a fan node is convex. A vertex split on
    the fan's ring edge rewrites the fan's rows in place; the fan must still be
    recognised after that (seeds 8 and 32), and a triangle with no ring contact
    must still find a partner (seed 28). Not every mesh keeps the rule: of the fan
    nodes in seeds 0 to 149, 19 of 544 end with 3 or 5 quads."""
    ctxs, pts, partners = [], [], []
    rematch = tr.SweepContext._close_by_rematch
    monkeypatch.setattr(tr.SweepContext, "_close_by_rematch",
                        lambda *a, **k: (partners.append(rematch(*a, **k)), partners[-1])[1])
    init, per_layer = tr.SweepContext.__init__, t2q._quadmesh_plus_per_layer
    monkeypatch.setattr(tr.SweepContext, "__init__",
                        lambda self, *a, **k: (init(self, *a, **k), ctxs.append(self))[0])

    def spy(*a, **k):
        out = per_layer(*a, **k)
        pts.append(np.asarray(out[2])[:, :2])
        return out

    monkeypatch.setattr(t2q, "_quadmesh_plus_per_layer", spy)
    P0, T0 = _random_mesh(seed)
    mesh = CHILmesh(connectivity=T0, points=np.c_[P0, np.zeros(len(P0))])
    q = t2q.tri2quad_routine(mesh, fan_valence4=True)
    P, rows = np.asarray(q.points)[:, :2], np.asarray(q.connectivity_list).astype(int)
    assert all(len(set(r)) == 4 for r in rows.tolist())
    assert any(partners) == (seed == 28)
    ctx = ctxs[0]
    fans = [rec["m"] for k, rec in enumerate(ctx.fan_records) if k not in ctx.fan_undone]
    assert fans
    for m in fans:
        out_id = int(np.argmin(np.hypot(*(P - pts[0][m]).T)))
        assert np.allclose(P[out_id], pts[0][m], atol=1e-12)
        around = [r for r in rows.tolist() if out_id in r]
        assert len(around) == 4, (seed, m, around)
        for r in around:
            poly = P[r] if _area(P, r) > 0 else P[r[::-1]]
            assert tr._corner_sines(poly).min() > 0, (seed, m, r)
