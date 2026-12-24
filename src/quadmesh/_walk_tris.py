"""Walk interior triangles that the layer sweep could not close out of the mesh.

The sweep closes a leftover triangle with the elements around one of its vertices. In a
very uneven mesh every such change can fold an element, and then the triangle stays. This
step takes it away. A triangle ``(u, v, z)`` beside a quad ``(v, u, r, s)`` can change places
with the half of that quad beyond a diagonal: they become the quad ``(u, s, v, z)`` and the
triangle ``(u, r, s)``, or the quad ``(u, r, v, z)`` and the triangle ``(r, s, v)``. So it goes
from quad to quad until it meets another triangle, which makes a quad with it, or the
boundary. Every quad that does not cross itself can be passed to its opposite side.

No vertex moves, and no element is turned over. A new quad can have a straight or reflex
corner; the re-cut that follows (``convexify``) mends those.
"""
from __future__ import annotations

import heapq
from collections.abc import Sequence
from itertools import count
from typing import NamedTuple

import numpy as np

from .convexify import FLAT_SINE, LOW_SINE, corner_sines

# Cost of a step: 1 for each quad on the way, and more for a quad of poor shape. A flat or
# reflex corner costs as much as a detour through ten good quads.
POOR_COST = 4.0
NOT_CONVEX_COST = 10.0
NO_AREA = 1e-9  # a triangle whose smallest corner sine is not above this has no area
# Splitting a boundary edge adds a vertex and a straight corner.
BOUNDARY_COST = 5.0


class _Place(NamedTuple):
    """The walking triangle ``(u, v, z)``, counter-clockwise, on its way."""
    tri: tuple[int, int, int]
    elem: int                   # the element whose place it has
    came: frozenset | None      # its edge towards the quad made last
    made: list[int] | None      # that quad
    before: _Place | None


def _area(p: np.ndarray) -> float:
    d = p[1:] - p[0]
    return 0.5 * float((d[:-1, 0] * d[1:, 1] - d[:-1, 1] * d[1:, 0]).sum())


def _edges(verts: Sequence[int]):
    return zip(verts, [*verts[1:], verts[0]], strict=True)


def close_interior_tris(
    quads: Sequence[Sequence[int]],
    tris: np.ndarray,
    points: np.ndarray,
    kept: np.ndarray | None = None,
    split_boundary: bool = True,
) -> tuple[list[tuple[int, ...]], np.ndarray, np.ndarray]:
    """Remove the triangles without a boundary edge from a conforming mesh.

    Args:
        quads: Vertex ids of the quads.
        tris: ``(n, 3)`` leftover triangles.
        points: Coordinates, two or three columns.
        kept: More triangles of the mesh, which stay as they are.
        split_boundary: Close a triangle that arrives at the boundary with a new
            vertex in the middle of its boundary edge. If False it stays there.

    Returns:
        ``(quads, tris, points)``. All as given when no triangle is interior. A
        triangle stays where it is only if no way out exists.
    """
    points = np.asarray(points, dtype=float)
    xy = points[:, :2]
    given = [[int(v) for v in e] for e in (*quads, *np.asarray(tris, dtype=int).reshape(-1, 3))]
    elems: list[list[int] | None] = [e if _area(xy[e]) >= 0 else e[::-1] for e in given]
    n_tris = len(elems)
    elems += [[int(v) for v in t] for t in (() if kept is None else kept)]
    elems[n_tris:] = [e if _area(xy[e]) >= 0 else e[::-1] for e in elems[n_tris:]]

    at: dict[tuple[int, int], int] = {}  # directed edge -> element on its left

    def put(k: int, verts: list[int]) -> None:
        elems[k] = verts
        at.update((e, k) for e in _edges(verts))

    for k, verts in enumerate(elems):
        put(k, verts)

    def interior(k: int) -> bool:
        return all((b, a) in at for a, b in _edges(elems[k]))

    waiting = [k for k in range(len(quads), n_tris) if interior(k)]
    if not waiting:
        return list(quads), tris, points

    def cost(quad: list[int]) -> float:
        low = float(corner_sines(xy[quad]).min())
        if low <= FLAT_SINE:
            return 1.0 + NOT_CONVEX_COST
        return 1.0 + POOR_COST * max(0.0, 1.0 - low / LOW_SINE) + 0.5 * (1.0 - low)

    def way_out(start: int):
        """Cheapest way: the last place, the other triangle or None, and the last quad
        or the boundary edge first in the triangle."""
        order = count()
        heap = [(0.0, next(order), _Place(tuple(elems[start]), start, None, None, None), None, None)]
        seen = set()
        while heap:
            so_far, _, place, other, last = heapq.heappop(heap)
            if last is not None:
                return place, other, last
            if (place.elem, place.tri) in seen:
                continue
            seen.add((place.elem, place.tri))
            used, p = set(), place
            while p is not None:
                used.add(p.elem)
                p = p.before
            for k in range(3):
                u, v, z = place.tri[k:] + place.tri[:k]
                if frozenset((u, v)) == place.came:
                    continue
                side = at.get((v, u))
                if side is None:
                    heapq.heappush(heap, (so_far + BOUNDARY_COST, next(order), place, None, [u, v, z]))
                    continue
                if side in used or side >= n_tris:
                    continue
                ring = elems[side]
                i = ring.index(v)
                ring = ring[i:] + ring[:i]
                if len(ring) == 3:
                    quad = [u, ring[2], v, z]
                    heapq.heappush(heap, (so_far + cost(quad), next(order), place, side, quad))
                    continue
                r, s = ring[2:]
                for tri, rest, quad in (((u, r, s), (v, u, s), [u, s, v, z]),
                                        ((r, s, v), (v, u, r), [u, r, v, z])):
                    if min(corner_sines(xy[list(t)]).min() for t in (tri, rest)) <= NO_AREA:
                        continue
                    came = frozenset((quad[1], v if quad[1] == r else u))
                    step = _Place(tri, side, came, quad, place)
                    if (side, tri) not in seen:
                        heapq.heappush(heap, (so_far + cost(quad), next(order), step, None, None))
        return None

    for start in waiting:
        if elems[start] is None or not interior(start):
            continue  # an earlier walk took it
        found = way_out(start)
        if found is None:
            continue
        place, other, last = found
        way, p = [], place
        while p is not None:
            way.append(p)
            p = p.before
        touched = [p.elem for p in way] + ([] if other is None else [other])
        for k in touched:
            for e in _edges(elems[k]):
                at.pop(e, None)
            elems[k] = None
        # The quad made on leaving a place goes where the triangle was.
        for p in way:
            if p.before is not None:
                put(p.before.elem, p.made)
        if other is not None:
            put(place.elem, last)
        elif split_boundary:
            u, v, z = last
            put(place.elem, [u, len(points), v, z])
            points = np.vstack([points, 0.5 * (points[u] + points[v])])
            xy = points[:, :2]
        else:
            put(place.elem, last)

    rows = [e for e in elems[:n_tris] if e is not None]
    left = [e for e in rows if len(e) == 3]
    return ([tuple(e) for e in rows if len(e) == 4],
            np.array(left, dtype=int).reshape(-1, 3), points)
