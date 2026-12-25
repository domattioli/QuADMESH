"""Geometric predicates for the element checks.

All predicates take an explicit ``tol`` and use a robust orientation sign.
"""
from __future__ import annotations

import numpy as np


def bbox_diag(points_xy: np.ndarray) -> float:
    """Return ||(max-min)||_2 of an (N, 2) point array. Returns 0 for empty/single point."""
    if points_xy.shape[0] == 0:
        return 0.0
    bbox_min = points_xy.min(axis=0)
    bbox_max = points_xy.max(axis=0)
    return float(np.linalg.norm(bbox_max - bbox_min))


def effective_tol(points_xy: np.ndarray, tol_override: float | None) -> float:
    """``tol_override``, or 1e-12 times the diagonal of the bounding box, at least 1e-15."""
    if tol_override is not None:
        return float(tol_override)
    return max(1e-15, 1e-12 * bbox_diag(points_xy))


def element_vertex_ids(row: np.ndarray) -> tuple[int, ...]:
    """Distinct vertex IDs in row order: drops -1 padding and every repeated ID.

    A triangle in a 4-column row can repeat any vertex (``[a,b,c,a]``,
    ``[a,b,c,c]``, ``[a,a,b,c]``); each form gives the same three IDs.
    """
    return tuple(dict.fromkeys(int(x) for x in row if int(x) != -1))


def _orient(ax: float, ay: float, bx: float, by: float, cx: float, cy: float, tol: float) -> int:
    cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if cross > tol:
        return 1
    if cross < -tol:
        return -1
    return 0


def segment_proper_cross(
    p: np.ndarray, q: np.ndarray, r: np.ndarray, s: np.ndarray, tol: float
) -> bool:
    """True iff open segments (p,q) and (r,s) intersect at strict interior point of both.

    Shared endpoints (any of p,q equal to any of r,s within tol) → False.
    Collinear overlap → False (treated as touching, not crossing).
    """
    if (
        _points_close(p, r, tol) or _points_close(p, s, tol)
        or _points_close(q, r, tol) or _points_close(q, s, tol)
    ):
        return False
    o1 = _orient(p[0], p[1], q[0], q[1], r[0], r[1], tol)
    o2 = _orient(p[0], p[1], q[0], q[1], s[0], s[1], tol)
    o3 = _orient(r[0], r[1], s[0], s[1], p[0], p[1], tol)
    o4 = _orient(r[0], r[1], s[0], s[1], q[0], q[1], tol)
    if o1 == 0 or o2 == 0 or o3 == 0 or o4 == 0:
        return False
    return (o1 != o2) and (o3 != o4)


def _points_close(a: np.ndarray, b: np.ndarray, tol: float) -> bool:
    return float(np.linalg.norm(a - b)) <= tol


def is_self_intersecting_quad(quad_xy: np.ndarray, tol: float) -> tuple[bool, tuple[int, int] | None]:
    """Quad vertices (4, 2) → (is_bowtie, crossing_edge_pair_indices) or (False, None).

    A quad ``v0,v1,v2,v3`` is bowtie iff edge (v0,v1) properly crosses (v2,v3),
    OR edge (v1,v2) properly crosses (v3,v0).
    """
    v0, v1, v2, v3 = quad_xy[0], quad_xy[1], quad_xy[2], quad_xy[3]
    if segment_proper_cross(v0, v1, v2, v3, tol):
        return True, (0, 2)
    if segment_proper_cross(v1, v2, v3, v0, tol):
        return True, (1, 3)
    return False, None


def signed_area_polygon(poly_xy: np.ndarray) -> float:
    """Signed area of an (N, 2) polygon (CCW positive).

    Measured from the first vertex, so the rounding error does not grow with
    the distance to the coordinate origin (projected coordinates near 1e6).
    """
    n = poly_xy.shape[0]
    if n < 3:
        return 0.0
    x = poly_xy[:, 0] - poly_xy[0, 0]
    y = poly_xy[:, 1] - poly_xy[0, 1]
    # The closing edge ends at the first vertex, now the origin: its term is 0.
    return 0.5 * float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))


def ring_vertices(conn: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Rows of any padding as closed 4-column rings.

    Args:
        conn: (m, 3 or 4) vertex IDs. A triangle in a 4-column row is
            ``[a,b,c,a]``, ``[a,b,c,c]`` or ``[a,b,c,-1]``.

    Returns:
        ``(ring, kind)``. ``ring`` is (m, 4); a triangle repeats its first
        vertex in the last column, so its fourth side has no length. ``kind``
        is 4 for a quad, 3 for a triangle, 2 for a quad row that repeats a
        vertex in another place (``[a,b,b,c]``; ``ring`` then holds its three
        distinct vertices) and 0 for a row without three distinct vertices.
    """
    conn = np.asarray(conn, dtype=int)
    ring = conn if conn.shape[1] == 4 else np.column_stack([conn, conn[:, 0]])
    ring = ring.copy()
    a, b, c, d = ring.T
    abc = (a != b) & (b != c) & (a != c)
    padded = (d == a) | (d == c) | (d == -1)
    kind = np.where(abc & padded, 3, np.where(abc & (d != b), 4, 0))
    ring[kind == 3, 3] = ring[kind == 3, 0]
    for row in np.flatnonzero(kind == 0):
        verts = element_vertex_ids(ring[row])
        if len(verts) == 3:
            kind[row] = 2
            ring[row] = (*verts, verts[0])
    return ring, kind


def _cross(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]


def ring_areas(xy: np.ndarray) -> np.ndarray:
    """Signed area of each closed ring; ``xy`` is (m, 4, 2)."""
    return 0.5 * _cross(xy[:, 2] - xy[:, 0], xy[:, 3] - xy[:, 1])


def corner_sines(xy: np.ndarray) -> np.ndarray:
    """(m, 4) sine of the turn at each corner of each ring, positive for a
    left turn. A corner next to a side without length gives 0."""
    out = np.roll(xy, -1, axis=1) - xy
    into = np.roll(out, 1, axis=1)
    length = np.hypot(out[..., 0], out[..., 1]) * np.hypot(into[..., 0], into[..., 1])
    return _cross(into, out) / np.where(length > 0, length, np.inf)


def sides_cross(
    p: np.ndarray, q: np.ndarray, r: np.ndarray, s: np.ndarray, tol: float
) -> np.ndarray:
    """True where the open segments (p,q) and (r,s) cross.

    All arguments are (..., 2). Each end must lie more than ``tol`` (a length)
    away from the line of the other segment, so touching does not count.
    """
    def offset(a, b, c):
        side = b - a
        length = np.hypot(side[..., 0], side[..., 1])
        return _cross(side, c - a) / np.where(length > 0, length, np.inf)

    def apart(d1, d2):
        return ((d1 > tol) & (d2 < -tol)) | ((d1 < -tol) & (d2 > tol))

    return apart(offset(p, q, r), offset(p, q, s)) & apart(offset(r, s, p), offset(r, s, q))


def convex_pieces(xy: np.ndarray, bowtie: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Cut elements into counter-clockwise convex rings that cover the same area.

    A convex element is one piece, a concave quad is cut along its inner
    diagonal and a quad that crosses itself at the crossing point.

    Args:
        xy: (m, 4, 2) rings of any winding.
        bowtie: (m,) True where two sides of the ring cross.

    Returns:
        ``(pieces, owner)``: (k, 4, 2) rings and the row of ``xy`` each one
        comes from.
    """
    row = np.arange(len(xy))
    xy = np.where((ring_areas(xy) < 0)[:, None, None], xy[:, ::-1], xy)
    concave = ~bowtie & (corner_sines(xy) < 0).any(axis=1)
    whole = ~(concave | bowtie)

    # Cut from the corner with the strongest right turn.
    first = corner_sines(xy[concave]).argmin(axis=1)
    order = (first[:, None] + np.arange(4)) % 4
    c = np.take_along_axis(xy[concave], order[..., None], axis=1)

    b = xy[bowtie]
    # Turn the ring until it is side 0-1 that crosses side 2-3.
    turn = ~sides_cross(b[:, 0], b[:, 1], b[:, 2], b[:, 3], 0.0)
    b = np.where(turn[:, None, None], np.roll(b, -1, axis=1), b)
    side, other = b[:, 1] - b[:, 0], b[:, 3] - b[:, 2]
    t = _cross(b[:, 2] - b[:, 0], other) / _cross(side, other)
    x = b[:, 0] + t[:, None] * side

    def tri(p, q, r):
        ring = np.stack([p, q, r, p], axis=1)
        return np.where((ring_areas(ring) < 0)[:, None, None], ring[:, ::-1], ring)

    pieces = np.concatenate([
        xy[whole],
        tri(c[:, 0], c[:, 1], c[:, 2]), tri(c[:, 0], c[:, 2], c[:, 3]),
        tri(x, b[:, 1], b[:, 2]), tri(x, b[:, 3], b[:, 0]),
    ])
    owner = np.concatenate([row[whole], row[concave], row[concave], row[bowtie], row[bowtie]])
    return pieces, owner


def overlap_depths(p: np.ndarray, q: np.ndarray) -> np.ndarray:
    """How deep the convex rings ``p[k]`` and ``q[k]`` reach into each other.

    Two convex polygons are apart exactly when one side of one of them has the
    whole other polygon on its outer side. The depth is the smallest distance
    that the other polygon reaches past any side; it is 0 or less when the
    polygons only touch or are apart.

    Args:
        p: (k, 4, 2) counter-clockwise rings.
        q: (k, 4, 2) counter-clockwise rings.
    """
    def past_sides(a, b):
        side = np.roll(a, -1, axis=1) - a
        length = np.hypot(side[..., 0], side[..., 1])
        reach = _cross(side[:, :, None], b[:, None] - a[:, :, None]).max(axis=2)
        # A side without length (padding of a triangle) separates nothing.
        return np.where(length > 0, reach / np.where(length > 0, length, 1.0), np.inf)

    return np.minimum(past_sides(p, q).min(axis=1), past_sides(q, p).min(axis=1))
