"""Quad-ready triangle meshing by offset layers (prototype).

Moved from ADMESH (``admesh.quad_layers``) on 2026-11-11. All
quad-preparation code lives in QuADMESH. This module does not import
ADMESH. It is a prototype and is not exported at package top level.

Design from the 2026-11-02 consensus debate (Remacle et al. 2013 L-inf
frontal idea, adapted to a truss):

1. Boundary pre-pass: split each loop at corners, resample every segment by
   the integral of ds/h, force an even node count per loop, pin everything.
2. Travel field: tau(x) = geodesic integral of ds/h from the boundary
   (Dijkstra on a fine grid), so layer i is the level set tau = i.
3. Ring seeding: every level set tau = i is resampled by ds/h with an even
   count; contour corners (offset images of domain corners) are kept.
4. Truss: per-bar rest length uses the L-inf norm in the local frame
   (n = grad tau, t = n rotated).  Nodes keep their ring tag: after each step
   they are projected back onto their own level set, so ring counts and
   parity cannot change.  Topology is frozen for the last iterations.

Prototype status: works on simply connected domains given as one simple
polyline loop with explicit corner indices.  Holes are not supported.  The
medial band (where fronts from two sides meet) gets no special treatment
beyond stopping at the last full level.  Input outside this scope raises
ValueError; a run that does not end in a valid mesh of the domain raises
RuntimeError.

2D ``np.cross`` calls were replaced by ``_cross2`` for NumPy 2 compatibility.
"""
from __future__ import annotations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra
from scipy.interpolate import RegularGridInterpolator
from scipy.spatial import Delaunay
from matplotlib.path import Path

__all__ = ["resample_boundary", "travel_field", "quad_layer_mesh"]


def _cross2(a, b):
    """Scalar 2D cross product of (..., 2) arrays (``np.cross`` for 2D input)."""
    return a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]


# ------------------------------------------------------------ input checks
def _size_values(fh, P):
    """``fh`` at ``P``; ValueError unless it gives one positive length each."""
    h = np.asarray(fh(P), dtype=float)
    if h.shape != (len(P),):
        raise ValueError(f"fh must return shape ({len(P)},) for {len(P)} points; got {h.shape}")
    if not (np.isfinite(h) & (h > 0)).all():
        raise ValueError("fh must be finite and positive on the domain's bounding box")
    return h


def _check_loop(loop, corners):
    """Float loop without a repeated end point, and sorted distinct corners.

    A repeated corner would add the whole loop a second time, and a negative
    one would start a segment at the wrong end, so neither may pass through.
    Raises ValueError when the input is no closed polyline with corners.
    """
    loop, ids = np.array(loop, dtype=float), np.asarray(corners)
    if loop.ndim != 2 or loop.shape[1] != 2:
        raise ValueError(f"loop must be (N, 2); got shape {loop.shape}")
    if not np.isfinite(loop).all():
        raise ValueError("loop holds NaN or infinite coordinates")
    if ids.size == 0:
        raise ValueError("corners must name at least one loop vertex; use [0] on a smooth loop")
    if not np.issubdtype(ids.dtype, np.integer) or ids.min() < 0 or ids.max() >= len(loop):
        raise ValueError(f"corners must be loop indices in 0..{len(loop) - 1}")
    if np.array_equal(loop[0], loop[-1]):
        loop = loop[:-1]
    if len(loop) < 3:
        raise ValueError(f"loop needs at least 3 vertices; got {len(loop)}")
    return loop, sorted({int(i) % len(loop) for i in ids.ravel()})


def _self_contact(loop, chunk=256):
    """First pair (i, j) of loop segments that cross or touch, else None.

    Neighbour segments share an end point and are not compared.  Repeated
    consecutive vertices are skipped.
    """
    ids = np.flatnonzero(np.any(loop != np.roll(loop, 1, 0), axis=1))
    A = loop[ids]
    B = np.roll(A, -1, 0)
    n = len(A)
    lo, hi = np.minimum(A, B), np.maximum(A, B)
    j = np.arange(n)
    for i0 in range(0, n, chunk):
        i = np.arange(i0, min(i0 + chunk, n))[:, None]
        cand = (j > i + 1) & ~((i == 0) & (j == n - 1))
        cand &= (lo[i] <= hi[j]).all(-1) & (lo[j] <= hi[i]).all(-1)
        p, q = np.nonzero(cand)
        p = p + i0
        u, v = B[p] - A[p], B[q] - A[q]
        hit = (_cross2(u, A[q] - A[p]) * _cross2(u, B[q] - A[p]) <= 0) & (
            _cross2(v, A[p] - A[q]) * _cross2(v, B[p] - A[q]) <= 0)
        if hit.any():
            k = int(np.argmax(hit))
            return int(ids[p[k]]), int(ids[q[k]])
    return None


def _polygon_area(P):
    """Signed area of a closed polygon (positive for counter-clockwise)."""
    P = P - P[:1]  # absolute coordinates lose the digits of a tiny polygon
    return 0.5 * float(_cross2(P, np.roll(P, -1, 0)).sum())


# ---------------------------------------------------------------- pre-pass
def _resample_open(poly, fh, n=None):
    """Resample an open polyline by integral ds/h. Returns nodes incl. ends."""
    seg = np.diff(poly, axis=0)
    ds = np.hypot(*seg.T)
    mid = 0.5 * (poly[1:] + poly[:-1])
    w = ds / _size_values(fh, mid)
    s = np.r_[0.0, np.cumsum(w)]
    if n is None:
        n = max(1, int(round(s[-1])))
    tgt = np.linspace(0.0, s[-1], n + 1)
    x = np.interp(tgt, s, poly[:, 0])
    y = np.interp(tgt, s, poly[:, 1])
    return np.c_[x, y], s[-1]


def resample_boundary(loop, corners, fh):
    """Resample a closed loop between corners; total count even.

    ``loop`` is (N, 2) dense polyline (not repeated at end); ``corners`` are
    indices into it.  Returns (nodes, corner_mask).
    """
    loop, corners = _check_loop(loop, corners)
    k = len(corners)
    pieces, lens = [], []
    for j in range(k):
        a, b = corners[j], corners[(j + 1) % k]
        idx = np.r_[a:b + 1] if b > a else np.r_[a:len(loop), 0:b + 1]
        pieces.append(loop[idx])
        lens.append(_resample_open(loop[idx], fh)[1])
    counts = [max(1, int(round(L))) for L in lens]
    if sum(counts) % 2:  # parity: fix on segment with largest rounding error
        err = [L - c for L, c in zip(lens, counts)]
        j = int(np.argmax(np.abs(err)))
        counts[j] += 1 if err[j] > 0 else -1
        if counts[j] == 0:
            counts[j] = 2
    nodes, cm = [], []
    for pc, c in zip(pieces, counts):
        q, _ = _resample_open(pc, fh, c)
        nodes.append(q[:-1])
        cm.append(np.r_[True, np.zeros(c - 1, bool)])
    return np.vstack(nodes), np.concatenate(cm)


# ------------------------------------------------------------ travel field
def travel_field(loop, fh, step):
    """tau = integral of ds/h from boundary, on a grid. Returns interpolator."""
    if not step > 0:
        raise ValueError(f"step must be positive; got {step}")
    lo, hi = loop.min(0) - step, loop.max(0) + step
    xs = np.arange(lo[0], hi[0] + step, step)
    ys = np.arange(lo[1], hi[1] + step, step)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    G = np.c_[X.ravel(), Y.ravel()]
    inside = Path(loop).contains_points(G, radius=1e-9)
    nx, ny = X.shape
    idx = np.arange(nx * ny).reshape(nx, ny)
    offs = [(1, 0), (0, 1), (1, 1), (1, -1), (2, 1), (1, 2), (2, -1), (1, -2)]
    rows, cols, wts = [], [], []
    H = _size_values(fh, G)
    for dx, dy in offs:
        a = idx[max(0, -dx):nx - max(0, dx), max(0, -dy):ny - max(0, dy)]
        b = idx[max(0, dx):nx - max(0, -dx) or None, max(0, dy):ny - max(0, -dy) or None]
        a, b = a.ravel(), b.ravel()
        ok = inside[a] & inside[b]
        a, b = a[ok], b[ok]
        L = np.hypot(dx, dy) * step
        rows += [a]; cols += [b]; wts += [L * 2.0 / (H[a] + H[b])]
    n = nx * ny
    src = n  # virtual source joined to near-boundary grid nodes
    # exact distance from inside grid nodes to the loop polyline
    d = _dist_to_polyline(G[inside], loop)
    near = np.flatnonzero(inside)[d < 2.5 * step]
    rows += [np.full(len(near), src)]; cols += [near]
    wts += [d[d < 2.5 * step] / H[near]]
    A = coo_matrix((np.concatenate(wts), (np.concatenate(rows), np.concatenate(cols))), shape=(n + 1, n + 1))
    tau = dijkstra(A, directed=False, indices=src)[:n]
    tau[~inside] = -_dist_to_polyline(G[~inside], loop) / H[~inside]
    tau = tau.reshape(nx, ny)
    return RegularGridInterpolator((xs, ys), tau, bounds_error=False, fill_value=None), (xs, ys, tau)


def _dist_to_polyline(P, loop):
    a = loop; b = np.roll(loop, -1, 0)
    best = np.full(len(P), np.inf)
    for i in range(0, len(a), 256):
        A, B = a[i:i + 256], b[i:i + 256]
        AB = B - A
        t = ((P[:, None] - A[None]) * AB[None]).sum(-1) / np.maximum((AB ** 2).sum(-1), 1e-30)
        t = np.clip(t, 0, 1)
        Q = A[None] + t[..., None] * AB[None]
        best = np.minimum(best, np.hypot(*(P[:, None] - Q).transpose(2, 0, 1)).min(1))
    return best


# ---------------------------------------------------------------- seeding
def _level_curves(grid, level):
    import contourpy
    xs, ys, tau = grid
    gen = contourpy.contour_generator(xs, ys, tau.T, line_type="Separate")
    return [c for c in gen.lines(level) if len(c) > 3]


def _corner_ids(c, closed, ang_tol=35.0):
    v1 = c - np.roll(c, 1, 0); v2 = np.roll(c, -1, 0) - c
    a = np.degrees(np.arctan2(_cross2(v1, v2), (v1 * v2).sum(1)))
    # turning over a small window catches corners smeared across grid cells
    win = np.convolve(np.r_[a[-2:], a, a[:2]], np.ones(5), "valid") if closed else a
    ids = []
    for i in np.argsort(-np.abs(win)):
        if abs(win[i]) < ang_tol:
            break
        if all(min(abs(i - j), len(c) - abs(i - j)) > 6 for j in ids):
            ids.append(int(i))
    return sorted(ids)


def _seed_ring(c, fh):
    closed = np.allclose(c[0], c[-1])
    if closed:
        c = c[:-1]
    cid = _corner_ids(c, closed)
    if not closed or len(cid) == 0:
        L = _resample_open(np.vstack([c, c[:1]]) if closed else c, fh)[1]
        n = max(2, 2 * int(round(L / 2)))
        q, _ = _resample_open(np.vstack([c, c[:1]]) if closed else c, fh, n)
        return q[:-1] if closed else q
    return resample_boundary(c, cid, fh)[0]


def _trace_ring(prev, curve, interp, fh, lev, eps, nsub=5):
    """Seed ring ``lev`` by tracing ring ``lev-1`` nodes inward along grad tau.

    Traced images keep inward edges aligned with the front normal.  The count
    is then brought to the ds/h target (even) by merging the closest pair
    (drop) or splitting the widest gap (growth), so forced runs land where
    the front compresses and are spread along the ring, not clustered.
    Returns None when the trace folds or a node cannot reach level ``lev``
    (caller falls back to resampling).
    """
    Q = prev.copy()
    for _ in range(nsub):
        n, g = _frame(interp, Q, eps)
        Q = Q + _newton_length(1.0 / nsub, g, fh(Q))[:, None] * n
    Q = _project_to_level(interp, Q, lev, fh, eps)
    if _off_level(interp, Q, lev).any():
        return None
    c = curve[:-1] if np.allclose(curve[0], curve[-1]) else curve
    closed = len(c) != len(curve)
    if not closed:
        return None
    L = np.hypot(*np.diff(np.vstack([c, c[:1]]), axis=0).T)
    mid = 0.5 * (c + np.roll(c, -1, 0))
    target = max(4, 2 * int(round((L / fh(mid)).sum() / 2)))
    # keep cyclic order of the parent ring; merge collapsed images first
    for _ in range(4 * len(Q)):
        gap = np.hypot(*(np.roll(Q, -1, 0) - Q).T) / fh(0.5 * (Q + np.roll(Q, -1, 0)))
        if len(Q) > target or (gap.min() < 0.35 and len(Q) > 3):
            i = int(np.argmin(gap)); j = (i + 1) % len(Q)
            m = 0.5 * (Q[i] + Q[j])
            Q = np.delete(Q, j, 0); Q[i if j > i else i - 1] = m
        elif len(Q) < target:
            i = int(np.argmax(gap)); j = (i + 1) % len(Q)
            Q = np.insert(Q, j, 0.5 * (Q[i] + Q[j]), 0)
        else:
            break
    if len(Q) != target:
        return None
    # snap the nearest images onto the level-curve corners (offset corners)
    for ci in _corner_ids(c, True):
        Q[int(np.argmin(np.hypot(*(Q - c[ci]).T)))] = c[ci]
    Q = _project_to_level(interp, Q, lev, fh, eps)
    folded = _polygon_area(Q) * _polygon_area(prev) <= 0 or _self_contact(Q) is not None
    return None if folded or _off_level(interp, Q, lev).any() else Q


def _medial_seeds(grid, fh, last):
    """Transition band seeds: one row of nodes on the medial ridge.

    The ridge is where tau has a kink (fronts from two sides meet): grid
    nodes beyond the last full level whose gradient magnitude collapses.
    Nodes are picked greedily along the ridge at local spacing h.
    """
    xs, ys, tau = grid
    dx = xs[1] - xs[0]
    gx, gy = np.gradient(tau, dx)
    g = np.hypot(gx, gy)
    X, Y = np.meshgrid(xs, ys, indexing="ij")
    beyond = tau > last + 0.3
    if not beyond.any():
        return np.empty((0, 2))
    Pb = np.c_[X[beyond], Y[beyond]]
    gn = g[beyond] * fh(Pb)  # 1 on a clean front, small on the ridge
    ridge = gn < 0.6
    cand = Pb[ridge] if ridge.sum() >= 2 else Pb
    tv = tau[beyond][ridge] if ridge.sum() >= 2 else tau[beyond]
    hc = fh(cand)
    sel = []
    for i in np.argsort(-tv):
        if all(np.hypot(*(cand[i] - cand[j])) > 0.95 * hc[i] for j in sel):
            sel.append(i)
    return cand[sel]


# ----------------------------------------------------------------- truss
def _frame(interp, P, eps):
    gx = (interp(P + [eps, 0]) - interp(P - [eps, 0])) / (2 * eps)
    gy = (interp(P + [0, eps]) - interp(P - [0, eps])) / (2 * eps)
    n = np.c_[gx, gy]
    nn = np.linalg.norm(n, axis=1, keepdims=True)
    return n / np.maximum(nn, 1e-12), nn[:, 0]


def _newton_length(r, g, h):
    """Length of the step that changes tau by ``r`` where its slope is ``g``.

    The slope is 1/h on a clean front and collapses on the medial ridge.  An
    uncapped ``r / g`` there throws nodes 1e9 layers away, so the step is held
    to twice the clean-front length ``|r| h``.
    """
    cap = 2.0 * np.abs(r) * h
    return np.clip(r / np.maximum(g, 1e-9), -cap, cap)


def _project_to_level(interp, P, lev, fh, eps, iters=3):
    for _ in range(iters):
        n, g = _frame(interp, P, eps)
        P = P - _newton_length(interp(P) - lev, g, fh(P))[:, None] * n
    return P


def _off_level(interp, P, lev, tol=0.25):
    """Mask of nodes more than ``tol`` layers away from level ``lev``."""
    return ~(np.abs(interp(P) - lev) <= tol)


def _triangulate(P, loop):
    t = Delaunay(P).simplices
    c = P[t].mean(1)
    keep = Path(loop).contains_points(c)
    a = P[t[:, 1]] - P[t[:, 0]]; b = P[t[:, 2]] - P[t[:, 0]]
    area = 0.5 * _cross2(a, b)
    t = t[keep & (np.abs(area) > 1e-12)]
    return np.sort(t, axis=1)


def quad_layer_mesh(loop, corners, fh, niter=60, freeze=10, dt=0.2, step=None, verbose=False, seed="trace"):
    """Build a layered, quad-ready triangle mesh.

    ``loop`` is one simple closed polyline (N, 2) in either direction,
    ``corners`` are indices into it, and ``fh(points)`` returns one positive
    edge length per point, also just outside the loop.  ``step`` is the
    spacing of the travel-time grid; the default is a sixth of the smallest
    edge length on the loop, so pass a smaller one if ``fh`` is much smaller
    inside.  ``seed="trace"`` traces each layer from the layer before it, any
    other value resamples every level curve.

    Returns a dict:

    - ``points`` (V, 2): the resampled boundary nodes first, in loop order.
    - ``elements`` (M, 3): counter-clockwise triangles.
    - ``ring``: layer tag per node (0 = boundary, -1 = core).
    - ``last_level``: number of full layers.
    - ``odd_rings``: number of layers with an odd edge count.  It is 0 on a
      quad-ready mesh; each odd ring forces a triangle in the fusion.

    Raises ValueError for input outside the scope of the prototype (hole or
    self-contact in the loop, bad corners, bad ``fh``, a domain too thin for
    one full layer) and RuntimeError when the result does not cover the
    domain.
    """
    loop, corners = _check_loop(loop, corners)
    hit = _self_contact(loop)
    if hit is not None:
        raise ValueError(
            f"loop touches or crosses itself at segments {hit[0]} and {hit[1]}; "
            "one simple outer loop is needed, holes are not supported")
    hmin = float(_size_values(fh, loop).min())
    # Work near the origin with edge lengths near 1: the tolerances below are
    # absolute, and Delaunay loses points at large coordinates.
    boundary, _ = resample_boundary(loop, corners, fh)
    origin = 0.5 * (loop.min(0) + loop.max(0))
    unit = 2.0 ** round(float(np.log2(hmin)))
    fh_world = fh

    def fh(P):
        return np.asarray(fh_world(P * unit + origin), dtype=float) / unit

    loop = (loop - origin) / unit
    b = (boundary - origin) / unit
    step = (step or hmin / 6) / unit
    interp, grid = travel_field(loop, fh, step)
    eps = step
    P = [b]; ring = [np.zeros(len(b), int)]
    tau_max = grid[2].max()
    k = 1
    n_prev = 1  # contours on the previous level; tracing needs one parent ring
    while k <= tau_max - 0.5:
        curves = _level_curves(grid, float(k))
        if seed == "trace" and len(curves) == n_prev == 1 and len(P[-1]) > 4:
            q = _trace_ring(P[-1], curves[0], interp, fh, float(k), eps)
        else:
            q = None
        if q is None:
            for c in curves:
                q = _seed_ring(c, fh)
                P.append(q); ring.append(np.full(len(q), k))
        else:
            P.append(q); ring.append(np.full(len(q), k))
        n_prev = len(curves)
        k += 1
    # core: medial ridge points beyond the last full level, isotropic
    last = k - 1
    if not any((r == 1).any() for r in ring):
        raise ValueError(
            f"no full layer fits: the domain is {tau_max:.2f} layers deep at most, "
            "1.5 are needed; use a smaller fh")
    core = _medial_seeds(grid, fh, last)
    if len(core):
        P.append(core); ring.append(np.full(len(core), -1))
    P = np.vstack(P); ring = np.concatenate(ring)
    fixed = ring == 0
    t = _triangulate(P, loop)
    for it in range(niter):
        if it < niter - freeze:
            t = _triangulate(P, loop)
        e = np.unique(np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [0, 2]]]), axis=0)
        # cross bars only between adjacent rings (core treated as last+1)
        rr = np.where(ring < 0, last + 1, ring)
        e = e[np.abs(rr[e[:, 0]] - rr[e[:, 1]]) <= 1]
        v = P[e[:, 1]] - P[e[:, 0]]
        mid = 0.5 * (P[e[:, 0]] + P[e[:, 1]])
        n, _ = _frame(interp, mid, eps)
        tt = np.c_[-n[:, 1], n[:, 0]]
        linf = np.maximum(np.abs((v * n).sum(1)), np.abs((v * tt).sum(1)))
        iso = (ring[e[:, 0]] < 0) | (ring[e[:, 1]] < 0)
        # On the ridge the slope can vanish and leave no frame: n is then zero,
        # linf too, and the bar force would be infinite.
        iso |= (n * n).sum(1) < 0.5
        linf[iso] = np.hypot(*v[iso].T)  # transition band: Euclidean rest length
        L0 = fh(mid)
        f = (L0 - linf) / np.maximum(linf, 1e-12)
        fv = -f[:, None] * v
        F = np.zeros_like(P)
        np.add.at(F, e[:, 0], fv); np.add.at(F, e[:, 1], -fv)
        F[fixed] = 0
        Pn = P + dt * F
        lay = ring > 0
        # keep ring-tag nodes on their level set (counts and parity frozen)
        for lev in np.unique(ring[lay]):
            m = np.flatnonzero(ring == lev)
            q = _project_to_level(interp, Pn[m], float(lev), fh, eps)
            # a node that lost its level (medial ridge) keeps its last place
            stuck = _off_level(interp, q, float(lev))
            q[stuck] = P[m[stuck]]
            Pn[m] = q
        core_m = ring < 0
        if core_m.any():  # core nodes stay beyond last level
            tc = interp(Pn[core_m])
            bad = tc < last + 0.25
            Pc = Pn[core_m]; Pc[bad] = P[core_m][bad]; Pn[core_m] = Pc
        move = np.abs(Pn - P).max()
        P = Pn
        if verbose and it % 10 == 0:
            print(f"iter {it}: max move {move * unit:.3f}")
    t = _triangulate(P, loop)
    t = enforce_corner_templates(P, t, ring, b, corners_xy=loop[corners])
    P, t, ring = _fix_core_parity(P, t, ring, loop, b, loop[corners])
    P, t, ring = _drop_unused(P, t, ring)
    t = _checked_ccw(P, t, b)
    points = P * unit + origin
    points[:len(b)] = boundary
    return {"points": points, "elements": t, "ring": ring, "last_level": last,
            "odd_rings": sum(n % 2 for n in _peel_rings(t))}


def _drop_unused(P, t, ring):
    """Remove inner nodes without a triangle (one of two coincident nodes)."""
    keep = ring == 0
    keep[t.ravel()] = True
    return P[keep], (np.cumsum(keep) - 1)[t], ring[keep]


def _checked_ccw(P, t, b):
    """Rows of ``t`` turned counter-clockwise, after a check of the mesh.

    Delaunay does not know the boundary edges, so a mesh can miss one or
    leave the domain without a sign.  Raises RuntimeError unless the
    triangles cover exactly the polygon ``b`` and use every node.
    """
    area = 0.5 * _cross2(P[t[:, 1]] - P[t[:, 0]], P[t[:, 2]] - P[t[:, 0]])
    e = np.sort(np.vstack([t[:, [0, 1]], t[:, [1, 2]], t[:, [0, 2]]]), axis=1)
    e, count = np.unique(e, axis=0, return_counts=True)
    i = np.arange(len(b))
    rim = np.unique(np.sort(np.c_[i, np.roll(i, -1)], axis=1), axis=0)
    want = abs(_polygon_area(b))
    faults = {
        "nodes without a triangle": len(P) - len(np.unique(t)),
        "missing or extra boundary edges": 0 if np.array_equal(e[count == 1], rim) else 1,
        "edges with more than two triangles": int((count > 2).sum()),
        "area error": 0 if abs(np.abs(area).sum() - want) <= 1e-9 * want else 1,
    }
    if any(faults.values()):
        raise RuntimeError(
            "quad_layer_mesh did not reach a valid mesh of the domain ("
            + ", ".join(k for k, v in faults.items() if v) + "); try another fh")
    return np.where((area < 0)[:, None], t[:, [0, 2, 1]], t)


# ------------------------------------------------------- topology repairs
def _flip(P, t, a, b):
    """Flip edge (a, b) shared by two triangles; returns new t or None.

    None also when the quad around the edge is not strictly convex: a and b
    must lie on opposite sides of the new edge, or the triangles overlap.
    """
    sh = np.flatnonzero((t == a).any(1) & (t == b).any(1))
    if len(sh) != 2:
        return None
    c = [v for v in t[sh[0]] if v not in (a, b)][0]
    d = [v for v in t[sh[1]] if v not in (a, b)][0]
    cd = P[d] - P[c]
    sa, sb = _cross2(cd, P[a] - P[c]), _cross2(cd, P[b] - P[c])
    if sa * sb >= 0 or min(abs(sa), abs(sb)) <= 1e-9 * (cd @ cd):
        return None
    t = t.copy()
    t[sh[0]] = sorted((a, c, d)); t[sh[1]] = sorted((b, c, d))
    return t


def _is_convex_corner(b, i):
    """True when boundary node ``i`` of polygon ``b`` turns inward."""
    u, v = b[i] - b[i - 1], b[(i + 1) % len(b)] - b[i]
    return _cross2(u, v) * _polygon_area(b) > 0


def enforce_corner_templates(P, t, ring, b, corners_xy):
    """Make each convex domain corner sit in exactly two triangles (one quad).

    The ring-1 node nearest the corner becomes the shared diagonal end; edges
    blocking corner-to-k are flipped (Lawson walk, convex quads only).  A
    reflex corner is left alone, because one quad there cannot be convex.
    """
    t = np.sort(t, axis=1)
    r1 = np.flatnonzero(ring == 1)
    for cxy in corners_xy:
        c = int(np.argmin(np.hypot(*(b - cxy).T)))
        if not _is_convex_corner(b, c):
            continue
        k = int(r1[np.argmin(np.hypot(*(P[r1] - P[c]).T))])
        for _ in range(6):
            tri = [x for x in t if c in x]
            if len(tri) == 2 and any(k in x for x in tri):
                break
            if len(tri) == 1:  # corner in one triangle: flip its opposite edge
                a, bb = [v for v in tri[0] if v != c]
                nt = _flip(P, t, a, bb)
            else:  # too many: flip the edge from c to a non-k interior node
                nbr = {v for x in tri for v in x} - {c}
                bad = [v for v in nbr if v != k and ring[v] != 0]
                nt = _flip(P, t, c, bad[0]) if bad else None
            if nt is None:
                break
            t = np.sort(nt, axis=1)
    return t


def _peel_rings(t):
    """Boundary edge count of each layer of triangles, from the outside in."""
    from collections import Counter
    rest = [tuple(x) for x in t]; out = []
    while rest:
        c = Counter(frozenset(e) for x in rest for e in ((x[0], x[1]), (x[1], x[2]), (x[0], x[2])))
        bnd = [e for e, n in c.items() if n == 1]
        if not bnd:  # closed or overlapping surface: nothing would be peeled
            raise ValueError("triangles have no boundary edge; the mesh is not planar")
        nodes = {v for e in bnd for v in e}
        out.append(len(bnd))
        rest = [x for x in rest if not set(x) & nodes]
    return out


def _fix_core_parity(P, t, ring, loop, b, corners_xy):
    """If the peel leaves an odd ring, drop one core node (try each)."""
    if all(n % 2 == 0 for n in _peel_rings(t)):
        return P, t, ring
    core = np.flatnonzero(ring < 0)
    for i in core:
        keep = np.ones(len(P), bool); keep[i] = False
        P2, r2 = P[keep], ring[keep]
        t2 = enforce_corner_templates(P2, _triangulate(P2, loop), r2, b, corners_xy)
        if all(n % 2 == 0 for n in _peel_rings(t2)):
            return P2, t2, r2
    return P, t, ring
