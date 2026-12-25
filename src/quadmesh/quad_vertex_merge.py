"""Quad-vertex merge. Port of MATLAB QuadVertexMerge_v2.m with a quality guard.

A diamond is a quad (a, b, c, d) whose opposite corners a and c are interior
vertices of valence 3. The merge removes the quad and joins c to a, so the four
neighbours meet at one vertex of valence 4: five quads become four.

MATLAB merges every diamond in index order and leaves the joined vertex at a.
That can fold a neighbour. This port differs in three ways:
    1. The joined vertex goes where the worst corner of its elements is best
       (``_place``), not always to the place of a.
    2. A merge is skipped when an element of the patch would still not be
       strictly convex, or would be worse than both the worst element that the
       patch had before and the ``quality_floor`` of the mesh.
    3. Merges that share an element compete, and the best result wins. A
       skipped merge blocks nothing.

The four sides of a diamond touch a or c, so the domain boundary never changes.
The elements of a patch keep its outline. If all of them are strictly convex
and counter-clockwise, they cover the patch once: no hole, no overlap and no
duplicate. The guard therefore needs no separate test for these.
"""

from __future__ import annotations

from typing import Iterator, NamedTuple, Optional

import numpy as np

from chilmesh import CHILmesh

from ._rows import quad_row_mask
from .cleanup_boundary_quads import _protected_mask, quality_floor
from .doublet_collapse import fuse_doublet
from .remove_unused import remove_unused_vertices

_CONVEX_TOL = 1e-9
_SEARCH_STEPS = 16
_TURNS = np.arange(8) * np.pi / 4
_DIRECTIONS = np.column_stack([np.cos(_TURNS), np.sin(_TURNS)])


class _Merge(NamedTuple):
    """One accepted merge: everything needed to rank it and to apply it."""

    quality: float
    elem: int
    keep: int
    point: np.ndarray
    neighbours: list[int]
    rows: list[list[int]]


def _diamonds(
    mesh: CHILmesh, boundary: set[int]
) -> Iterator[tuple[int, tuple[int, int, int, int], list[int]]]:
    """Yield (element, corners, neighbours) for each diamond, joining corner first.

    A neighbour that is a triangle rules the diamond out. So does an element
    that holds both corners, because the merge would repeat a vertex in it.
    """
    conn = mesh.connectivity_list
    is_quad = quad_row_mask(conn)
    for elem in np.flatnonzero(is_quad).tolist():
        q = [int(v) for v in conn[elem]]
        for a, b, c, d in ((q[0], q[1], q[2], q[3]), (q[1], q[2], q[3], q[0])):
            if a in boundary or c in boundary:
                continue
            around_a = mesh.get_vertex_elements(a)
            around_c = mesh.get_vertex_elements(c)
            if len(around_a) != 3 or len(around_c) != 3 or around_a & around_c != {elem}:
                continue
            neighbours = sorted(int(e) for e in (around_a | around_c) - {elem})
            if all(is_quad[e] for e in neighbours):
                yield elem, (a, b, c, d), neighbours


def _rewire(
    mesh: CHILmesh, boundary: set[int], corners, neighbours: list[int], pinned: np.ndarray
) -> Optional[list[list[int]]]:
    """Rows of the patch after c is joined to a.

    An interior side corner b or d of valence 3 keeps two elements only. Such a
    doublet always holds a corner of at least 180 degrees, so the pair is fused
    here and the patch is judged by the result. The joined vertex is a doublet
    itself when both sides were fused. None if a pair cannot be fused or if a
    vertex in ``pinned`` would disappear.
    """
    a, b, c, d = corners
    rows = [[a if v == c else v for v in mesh.connectivity_list[e].tolist()]
            for e in neighbours]
    sides = [v for v in (b, d) if v not in boundary and len(mesh.get_vertex_elements(v)) == 3]
    gone = sides + [a] * (len(sides) == 2)
    if pinned[gone].any() or (a in gone and pinned[c]):
        return None
    for v in gone:
        pair = [r for r in rows if v in r]
        fused = fuse_doublet(*pair, v) if len(pair) == 2 else None
        if fused is None:
            return None
        rows = [r for r in rows if v not in r] + [fused]
    return rows


def _worst_corner(
    points: np.ndarray, rows: list[list[int]] | np.ndarray, a: int, places: np.ndarray
) -> np.ndarray:
    """Smallest corner sine of the quads ``rows`` with vertex ``a`` at each place.

    The sine of a corner is its scaled Jacobian: 1 for a right angle, 0 for a
    straight one, negative for a reflex corner. ``places`` is (k, 2); a corner
    with an edge of zero length counts as -1.
    """
    rows = np.asarray(rows)
    xy = np.repeat(points[rows, :2][None], len(places), axis=0)  # (k, quads, 4, 2)
    xy[:, rows == a] = places[:, None]
    after = np.roll(xy, -1, axis=2) - xy
    before = np.roll(xy, 1, axis=2) - xy
    cross = after[..., 0] * before[..., 1] - after[..., 1] * before[..., 0]
    length = np.hypot(after[..., 0], after[..., 1]) * np.hypot(before[..., 0], before[..., 1])
    sines = np.divide(cross, length, out=np.full_like(cross, -1.0), where=length > 0)
    # Rounded, so that equal places tie on every processor.
    return np.round(sines.min(axis=(1, 2)), 9)


def _place(
    points: np.ndarray, rows: list[list[int]], a: int, c: int, held: Optional[int] = None
) -> tuple[float, np.ndarray]:
    """Best (worst corner sine, position) for the joined vertex.

    With ``held`` (a or c, a protected vertex) that is the only place.

    Start from its own place, the place of c or their midpoint, whichever is
    best; a tie keeps the earlier one. A pattern search with a shrinking step
    then moves on only where the worst corner gets better. It rescues most
    diamonds that would fold a neighbour at all three places. The depth is
    taken from the line between a and c.
    """
    if held is not None:
        return float(_worst_corner(points, rows, a, points[[held], :2])[0]), points[held].copy()
    pa, pc = points[a, :2], points[c, :2]
    places = np.array([pa, pc, 0.5 * (pa + pc)])
    worst = _worst_corner(points, rows, a, places)
    k = int(np.argmax(worst > worst.max() - 1e-12))
    best, xy = float(worst[k]), places[k]
    step = 0.5 * float(np.hypot(*(pc - pa)))
    for _ in range(_SEARCH_STEPS):
        places = xy + step * _DIRECTIONS
        worst = _worst_corner(points, rows, a, places)
        k = int(np.argmax(worst))
        if worst[k] > best + 1e-12:
            best, xy = float(worst[k]), places[k]
        else:
            step *= 0.5
    axis = pc - pa
    t = float(np.clip((xy - pa) @ axis / max(axis @ axis, 1e-300), 0.0, 1.0))
    z = points[a, 2:] + t * (points[c, 2:] - points[a, 2:])
    return best, np.concatenate([xy, z])


def _plan(
    mesh: CHILmesh, boundary: set[int], elem: int, corners, neighbours: list[int],
    floor: float, pinned: np.ndarray,
) -> Optional[_Merge]:
    """The merge of one diamond, or None when the guard refuses it.

    Two vertices in ``pinned`` cannot be joined. One of them can take the other
    in, and stays where it is.
    """
    a, _b, c, _d = corners
    if pinned[a] and pinned[c]:
        return None
    rows = _rewire(mesh, boundary, corners, neighbours, pinned)
    if rows is None:
        return None
    patch = mesh.connectivity_list[[elem] + neighbours]
    before = float(_worst_corner(mesh.points, patch, a, mesh.points[[a], :2])[0])
    held = a if pinned[a] else c if pinned[c] else None
    quality, point = _place(mesh.points, rows, a, c, held)
    if quality <= _CONVEX_TOL or quality < min(floor, before):
        return None
    return _Merge(quality, elem, a, point, neighbours, rows)


def quad_vertex_merge(
    mesh: CHILmesh, compute_layers: bool = True, protected_points=None
) -> CHILmesh:
    """One pass of guarded vertex merges. Caller may loop until nothing changes.

    Accepted merges are applied best result first, and each one claims its five
    elements for the pass. The rest of the mesh is untouched, so a merge that
    shares no element with an earlier one keeps the quality it was planned with.

    ``compute_layers=False`` skips the layer peel of the new mesh. A vertex at
    one of the ``(n, 2)`` ``protected_points`` is neither removed nor moved.

    Returns:
        A new CHILmesh without the removed quads and vertices, or ``mesh``
        itself when no merge is possible.
    """
    if mesh.connectivity_list.shape[1] != 4:
        return mesh

    boundary = set(int(v) for v in mesh.boundary_node_indices())
    floor = quality_floor(mesh.points, mesh.connectivity_list)
    pinned = _protected_mask(mesh, protected_points)
    plans = [_plan(mesh, boundary, *diamond, floor, pinned)
             for diamond in _diamonds(mesh, boundary)]
    # Rounded, so that float noise does not decide between equal merges.
    plans = sorted(
        (p for p in plans if p is not None), key=lambda p: (-round(p.quality, 9), p.elem)
    )
    if not plans:
        return mesh

    conn = mesh.connectivity_list.copy()
    points = mesh.points.copy()
    claimed = np.zeros(mesh.n_elems, dtype=bool)
    deleted = np.zeros(mesh.n_elems, dtype=bool)
    for plan in plans:
        patch = [plan.elem] + plan.neighbours
        if claimed[patch].any():
            continue
        claimed[patch] = True
        kept = plan.neighbours[: len(plan.rows)]
        deleted[patch] = True
        deleted[kept] = False
        conn[kept] = plan.rows
        points[plan.keep] = plan.point

    # The rebuild below drops the stranded vertices, so ``out`` itself needs no
    # layers, adjacency or KD-trees (#137).
    out = CHILmesh(conn[~deleted], points, grid_name=getattr(mesh, "grid_name", None),
                   compute_layers=False, compute_adjacencies=False, build_spatial_indices=False)
    return remove_unused_vertices(out, compute_layers=compute_layers)
