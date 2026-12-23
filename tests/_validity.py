"""Independent mesh-validity checker and synthetic triangulations for tests.

Nothing here imports ``quadmesh``: the checker must not share a helper, and so
a bug, with the code it judges. ``defects`` works on plain arrays and names
every broken invariant together with the offending rows, edges or vertices, so
a failing test says what is wrong and where.
"""
from __future__ import annotations

from collections import Counter
from typing import Dict, List, Sequence, Tuple

import numpy as np

Edge = Tuple[int, int]
Mesh = Tuple[np.ndarray, np.ndarray]

#: Relative tolerance for "this point lies on that line" and "same point".
GEOM_TOL = 1e-9


# ── checker ──────────────────────────────────────────────────────────────────

def elements(conn: np.ndarray) -> List[Tuple[int, ...]]:
    """Rows as vertex tuples without the padding of 4-column triangle rows.

    Two paddings are in use: ``[a, b, c, c]`` (written by ``tri2quad``) and
    ``[a, b, c, a]`` (what the ``CHILmesh`` constructor makes of it in a mixed
    mesh). Any other repeat stays in the tuple for ``defects`` to report:
    hiding it here would make a collapsed quad look like a healthy triangle.
    """
    return [tuple(r[:3]) if len(r) == 4 and r[3] in (r[2], r[0]) else tuple(r)
            for r in np.asarray(conn).tolist()]


def ring(el: Sequence[int]) -> List[Edge]:
    """Directed edges of one element, in vertex order."""
    return [(el[i], el[(i + 1) % len(el)]) for i in range(len(el))]


def boundary_edges(els: Sequence[Sequence[int]]) -> List[Edge]:
    """Directed edges whose undirected edge belongs to exactly one element."""
    n = Counter(tuple(sorted(e)) for el in els for e in ring(el))
    return [e for el in els for e in ring(el) if n[tuple(sorted(e))] == 1]


def _components(pairs) -> int:
    """Number of connected components of the graph with these edges."""
    parent: Dict[int, int] = {}

    def find(v: int) -> int:
        parent.setdefault(v, v)
        while parent[v] != v:
            parent[v] = parent[parent[v]]
            v = parent[v]
        return v

    for a, b in pairs:
        parent[find(a)] = find(b)
    return len({find(v) for v in list(parent)})


def topology(els: Sequence[Sequence[int]]) -> Tuple[int, int, int]:
    """(connected parts, connected boundary curves, Euler characteristic).

    Together these three numbers change when a hole opens, a hole closes, two
    parts merge, or a part disappears.
    """
    edges = {tuple(sorted(e)) for el in els for e in ring(el)}
    verts = {v for el in els for v in el}
    return (_components(edges), _components(boundary_edges(els)),
            len(verts) - len(edges) + len(els))


def signed_area(xy: np.ndarray) -> float:
    """Shoelace area of one polygon, positive when counter-clockwise."""
    q = xy - xy[0]  # local origin: keeps the digits of a far-away small element
    x, y = q[:, 0], q[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def corner_sines(xy: np.ndarray) -> np.ndarray:
    """Sine of the interior angle at each corner (scaled Jacobian).

    Zero or less means a straight or a reflex corner.
    """
    out = np.roll(xy, -1, 0) - xy
    into = np.roll(out, 1, 0)
    length = np.hypot(*out.T) * np.hypot(*into.T)
    cross = into[:, 0] * out[:, 1] - into[:, 1] * out[:, 0]
    return np.where(length > 0, cross / np.where(length > 0, length, 1.0), -1.0)


def _is_bowtie(xy: np.ndarray) -> bool:
    """True when two opposite sides of the quad cross."""
    def side(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    def cross(a, b, c, d):
        return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0

    return cross(*xy[[0, 1, 2, 3]]) or cross(*xy[[1, 2, 3, 0]])


def _segment_distance(pts: np.ndarray, a: np.ndarray, b: np.ndarray):
    """Distance of every point to every segment, and the foot parameter."""
    d = b - a
    t = ((pts[:, None] - a) * d).sum(2) / np.maximum((d * d).sum(1), 1e-300)
    foot = a + np.clip(t, 0, 1)[..., None] * d
    return np.hypot(*np.moveaxis(pts[:, None] - foot, 2, 0)), t


def hanging_nodes(P: np.ndarray, els, tol: float) -> List[Tuple[int, Edge]]:
    """Boundary vertices that sit strictly inside a once-used edge."""
    bnd = boundary_edges(els)
    if not bnd:
        return []
    ends = np.array(bnd)
    verts = np.unique(ends)
    dist, t = _segment_distance(P[verts], P[ends[:, 0]], P[ends[:, 1]])
    hit = (dist <= tol) & (t > 1e-6) & (t < 1 - 1e-6)
    return [(int(verts[i]), bnd[j]) for i, j in zip(*np.nonzero(hit), strict=True)
            if verts[i] not in bnd[j]]


def defects(points, conn, source: Mesh | None = None, *, boundary: str = "kept",
            area_tol: float = 1e-9) -> Dict[str, list]:
    """Broken invariants of a tri/quad mesh, by name. Empty when it is valid.

    Args:
        points: ``(n, 2+)`` vertex coordinates.
        conn: ``(m, 3 or 4)`` rows, triangles padded as ``elements`` says.
        source: ``(points, triangles)`` of the input. When given, the output
            must also cover the same domain.
        boundary: how the output boundary must relate to the one of ``source``.
            ``"kept"``: every input boundary vertex survives and every output
            boundary edge lies on the input boundary. ``"thinned"``: vertices
            may disappear, those that remain lie on the input boundary.
            ``"free"``: no demand.
        area_tol: with ``source``, allowed relative change of total area.
    """
    P, conn = np.asarray(points, float)[:, :2], np.asarray(conn)
    bad: Dict[str, list] = {}

    def report(name: str, items) -> None:
        items = list(items)
        if items:
            bad[name] = items

    if len(conn) == 0:
        return {"empty": [0]}
    report("index_range", np.nonzero(((conn < 0) | (conn >= len(P))).any(1))[0].tolist())
    if bad:
        return bad  # the coordinates of such a row do not exist
    if not np.isfinite(P).all():
        return {"not_finite": np.nonzero(~np.isfinite(P).all(1))[0].tolist()}
    els = elements(conn)
    report("unused_vertex", sorted(set(range(len(P))) - {v for e in els for v in e}))
    report("repeated_vertex", [i for i, e in enumerate(els) if len(set(e)) != len(e)])

    directed = Counter(e for el in els for e in ring(el))
    undirected = Counter(tuple(sorted(e)) for el in els for e in ring(el))
    report("doubled_edge", [e for e, n in directed.items() if n > 1])
    report("overused_edge", [e for e, n in undirected.items() if n > 2])
    if conn.shape[1] == 4:  # a 3-column table is a triangulation, not an output
        report("interior_triangle", [
            i for i, el in enumerate(els)
            if len(el) == 3 and not any(undirected[tuple(sorted(e))] == 1 for e in ring(el))])

    size = np.array([np.ptp(P[list(el)], 0).max() for el in els])
    area = np.array([signed_area(P[list(el)]) for el in els])
    report("inverted", np.nonzero(area <= 1e-12 * size**2)[0].tolist())
    report("bowtie", [i for i, el in enumerate(els) if len(el) == 4 and _is_bowtie(P[list(el)])])
    span = float(np.ptp(P, 0).max())
    report("hanging_node", hanging_nodes(P, els, GEOM_TOL * span))

    if source is not None:
        P0, els0 = np.asarray(source[0], float)[:, :2], elements(source[1])
        if topology(els) != topology(els0):
            bad["topology"] = [topology(els0), topology(els)]
        area0 = sum(signed_area(P0[list(el)]) for el in els0)
        if abs(area.sum() - area0) > area_tol * area0:
            bad["area"] = [float(area.sum() / area0 - 1)]
        if boundary != "free":
            b0, b1 = np.array(boundary_edges(els0)), np.array(boundary_edges(els))
            old, now, tol = np.unique(b0), np.unique(b1), GEOM_TOL * span
            lines = P0[b0[:, 0]], P0[b0[:, 1]]
            off = _segment_distance(P[now], *lines)[0].min(1)
            report("boundary_vertex_moved", now[off > tol].tolist())
            if boundary == "kept":
                gap = np.hypot(*np.moveaxis(P0[old][:, None] - P[now], 2, 0)).min(1)
                report("boundary_vertex_lost", old[gap > tol].tolist())
                mid = 0.5 * (P[b1[:, 0]] + P[b1[:, 1]])
                off = _segment_distance(mid, *lines)[0].min(1)
                report("boundary_edge_moved", [tuple(e) for e in b1[off > tol].tolist()])
    return bad


def nonconvex_rows(points, conn, min_sine: float = 0.0) -> List[int]:
    """Rows of quads with a corner of 180 degrees or more.

    ``min_sine`` raises the bar: a corner sine at or below it counts.
    """
    P = np.asarray(points, float)[:, :2]
    return [i for i, el in enumerate(elements(conn))
            if len(el) == 4 and corner_sines(P[list(el)]).min() <= min_sine]


# ── synthetic triangulations ─────────────────────────────────────────────────

def _delaunay(P: np.ndarray, inside) -> Mesh:
    """CCW Delaunay triangles whose centroid is ``inside``; vertices compacted."""
    from scipy.spatial import Delaunay

    T = Delaunay(P).simplices
    a, b, c = P[T[:, 0]], P[T[:, 1]], P[T[:, 2]]
    twice = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    size = np.ptp(P[T], 1).max(1)
    ok = (np.abs(twice) > 1e-9 * size**2) & inside(P[T].mean(1))
    T = np.where(twice[:, None] < 0, T[:, ::-1], T)[ok]
    used, T = np.unique(T, return_inverse=True)
    return P[used], T.reshape(-1, 3)


def _scatter(rng, border: np.ndarray, h: float, inside, lo, hi, tries: int = 1500) -> np.ndarray:
    """``border`` plus random interior points at least ``0.55 * h`` apart.

    A free disc of radius ``h / 2`` around each border edge makes the border
    part of the Delaunay triangulation.
    """
    keep = [tuple(p) for p in border]
    P = np.array(keep)
    dense = rng.uniform(0.56, 1.1)
    for q in rng.uniform(lo, hi, (tries, 2)):
        if inside(q[None])[0] and np.hypot(*(P - q).T).min() > dense * h:
            P = np.vstack([P, q])
    return P


def _polyline(corners: np.ndarray, h: float) -> np.ndarray:
    """Closed polygon sampled with a spacing of about ``h``."""
    out = []
    for a, b in zip(corners, np.roll(corners, -1, 0), strict=True):
        n = max(1, int(round(np.hypot(*(b - a)) / h)))
        out.append(a + np.arange(n)[:, None] / n * (b - a))
    return np.vstack(out)


def _in_box(x0, y0, x1, y1):
    return lambda q: (q[:, 0] > x0) & (q[:, 0] < x1) & (q[:, 1] > y0) & (q[:, 1] < y1)


def random_mesh(seed: int) -> Mesh:
    """Valid random triangulation; the seed picks one of eight domain families.

    0 annulus, 1 square, 2 channel, 3 L-shape, 4 narrow channel one or two
    triangles wide, 5 square with several square holes, 6 random convex
    polygon, 7 slit domain (U-shape).
    """
    rng = np.random.default_rng(seed)
    kind = seed % 8
    if kind == 0:
        n, ri = int(rng.integers(12, 45)), rng.uniform(0.2, 0.7)
        h = 2 * np.pi / n
        k = max(6, int(round(2 * np.pi * ri / h)))
        a, b = (np.arange(m) * 2 * np.pi / m for m in (n, k))
        border = np.vstack([np.c_[np.cos(a), np.sin(a)], ri * np.c_[np.cos(b), np.sin(b)]])
        rim = ri * np.cos(np.pi / k)

        def inside(q):
            return np.hypot(*q.T) > rim * 0.999

        def free(q):
            return (np.hypot(*q.T) > ri + 0.5 * h) & (np.hypot(*q.T) < 1 - 0.5 * h)
        return _delaunay(_scatter(rng, border, h, free, -1, 1), inside)
    if kind == 4:
        n, rows = int(rng.integers(3, 30)), int(rng.integers(1, 3))
        P = np.array([(i + (0 if j in (0, rows) else rng.uniform(-0.2, 0.2)), 0.9 * j)
                      for j in range(rows + 1) for i in range(n + 1)])
        T = []
        for j in range(rows):
            for i in range(n):
                a, b = j * (n + 1) + i, (j + 1) * (n + 1) + i
                T += ([(a, a + 1, b + 1), (a, b + 1, b)] if rng.random() < 0.5
                      else [(a, a + 1, b), (a + 1, b + 1, b)])
        return P, np.array(T)
    if kind == 6:
        n = int(rng.integers(5, 30))
        a = (np.arange(n) + rng.uniform(-0.3, 0.3, n)) * 2 * np.pi / n
        border = np.c_[np.cos(a), np.sin(a)]
        h = 2 * np.pi / n * 1.6
        apothem = np.cos(np.pi / n * 1.6)

        def free(q):
            return np.hypot(*q.T) < apothem - 0.4 * h
        return _delaunay(_scatter(rng, border, h * 0.8, free, -1, 1),
                         lambda q: np.ones(len(q), bool))

    h = 1.0 / int(rng.integers(3, 9))
    if kind in (1, 2):
        w = 1.0 if kind == 1 else 3.0
        corners = [np.array([[0, 0], [w, 0], [w, 1], [0, 1]], float)]
    elif kind == 3:
        w = 2.0
        corners = [np.array([[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]], float)]
    elif kind == 7:
        w = 3.0
        corners = [np.array([[0, 0], [3, 0], [3, 2], [2, 2], [2, 1], [1, 1], [1, 2], [0, 2]], float)]
    else:
        w, h = 3.0, 1.0 / int(rng.integers(3, 6))
        corners = [np.array([[0, 0], [3, 0], [3, 3], [0, 3]], float)]
        cells = [(0.6, 0.6), (1.8, 0.6), (0.6, 1.8), (1.8, 1.8)]
        for c in rng.permutation(4)[:int(rng.integers(1, 5))]:
            x, y = cells[c]
            corners.append(np.array([[x, y], [x, y + 0.6], [x + 0.6, y + 0.6], [x + 0.6, y]]))
    border = np.vstack([_polyline(c, h) for c in corners])
    from matplotlib.path import Path
    outer, *holes = [Path(np.vstack([c, c[:1]])) for c in corners]

    def inside(q):
        return outer.contains_points(q) & ~np.any([p.contains_points(q) for p in holes], axis=0) \
            if holes else outer.contains_points(q)
    top = max(c[:, 1].max() for c in corners)
    return _delaunay(_scatter(rng, border, h, inside, (0, 0), (w, top)), inside)


def _fan(n: int, turn: float = 0.1) -> Mesh:
    """``n`` triangles around one interior vertex."""
    a = turn + np.arange(n) * 2 * np.pi / n
    return (np.vstack([[0.0, 0.0], np.c_[np.cos(a), np.sin(a)]]),
            np.array([(0, i + 1, (i + 1) % n + 1) for i in range(n)]))


def _polygon_fan(n: int) -> Mesh:
    """Convex ``n``-gon cut from one corner: every vertex is on the boundary."""
    a = 0.1 + np.arange(n) * 2 * np.pi / n
    return np.c_[np.cos(a), np.sin(a)], np.array([(0, i, i + 1) for i in range(1, n - 1)])


def _strip(n: int) -> Mesh:
    """``n`` triangles in one row, zigzag."""
    P = np.array([(0.5 * i, 0.9 * (i % 2)) for i in range(n + 2)])
    return P, np.array([(i, i + 2, i + 1) if i % 2 == 0 else (i, i + 1, i + 2) for i in range(n)])


def join(a: Mesh, b: Mesh, shift=(0.0, 0.0), weld: float = 0.0) -> Mesh:
    """Both meshes in one table; ``b`` is moved by ``shift``.

    ``weld`` > 0 merges vertices of ``b`` that lie that close to one of ``a``.
    """
    P, Q = a[0], b[0] + np.asarray(shift)
    ids = np.arange(len(Q)) + len(P)
    if weld > 0:
        gap = np.hypot(*np.moveaxis(Q[:, None] - P, 2, 0))
        ids = np.where(gap.min(1) <= weld, gap.argmin(1), ids)
    P, T = np.vstack([P, Q]), np.vstack([a[1], ids[b[1]]])
    used, T = np.unique(T, return_inverse=True)
    return P[used], T.reshape(-1, 3)


def _grid(nx: int, ny: int, hole=()) -> Mesh:
    """Unit cells cut in two; cells in ``hole`` are left out."""
    P = np.array([(i, j) for j in range(ny + 1) for i in range(nx + 1)], float)
    T = []
    for j in range(ny):
        for i in range(nx):
            if (i, j) not in hole:
                a, b = j * (nx + 1) + i, (j + 1) * (nx + 1) + i
                T += ([(a, a + 1, b + 1), (a, b + 1, b)] if (i + j) % 2
                      else [(a, a + 1, b), (a + 1, b + 1, b)])
    used, T = np.unique(np.array(T), return_inverse=True)
    return P[used], T.reshape(-1, 3)


def odd_meshes() -> Dict[str, Mesh]:
    """Small valid triangulations of domains that are easy to get wrong."""
    out = {"one_triangle": _strip(1), "two_triangles": _strip(2)}
    out.update({f"strip_{n}": _strip(n) for n in (3, 4, 5, 6, 7, 12)})
    out.update({f"fan_{n}": _fan(n) for n in (3, 4, 5, 6, 7, 8, 9)})
    out.update({f"polygon_{n}": _polygon_fan(n) for n in (5, 6, 7, 8, 9)})
    a, b = random_mesh(1), random_mesh(9)
    out["two_parts"] = join(a, b, (1.5, 0.2))
    out["far_triangle"] = join(a, _strip(1), (3.0, 0.0))
    out["two_triangles_apart"] = join(_strip(1), _strip(1), (3.0, 0.0))
    out["parts_touch_at_node"] = join(_grid(3, 3), _grid(3, 2), (3.0, 3.0), weld=1e-9)
    out["hole_touches_boundary"] = _grid(5, 5, hole={(0, 0), (1, 1)})
    out["holes_touch"] = _grid(6, 6, hole={(2, 2), (3, 3)})
    out["ring_one_cell_wide"] = _grid(3, 3, hole={(1, 1)})
    out["frame_one_cell_wide"] = _grid(6, 5, hole={(i, j) for i in range(1, 5) for j in range(1, 4)})
    out["comb"] = _grid(7, 3, hole={(i, j) for i in (1, 3, 5) for j in (1, 2)})
    return out
