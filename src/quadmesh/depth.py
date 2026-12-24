"""Carry node depths (z) from an input mesh to the mesh made from it.

The conversion adds nodes with z = 0 and the smoother moves nodes without
changing z, so the z column of a converted mesh does not describe the bed of
the input. ``carry_depth`` reads it back. It is called where ``tri2quad``,
``post_process_routine`` and ``run_pipeline`` return their mesh.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from scipy.spatial import cKDTree

if TYPE_CHECKING:  # pragma: no cover
    from chilmesh import CHILmesh


def carry_depth(source: "CHILmesh", out: "CHILmesh") -> "CHILmesh":
    """Give every node of ``out`` the depth of the bed that ``source`` describes.

    Only the z column changes. ``source`` and its arrays stay as they are,
    also when ``out`` shares an array with it. A source without depth (z = 0
    everywhere) describes no bed, and ``out`` is returned untouched.

    Where two parts of ``source`` meet along a line but have their own nodes
    there, as at a thin wall, each side can have its own depth. A node of
    ``out`` on that line takes the depth of the side that its elements are on.

    Args:
        source: Mesh that was converted or smoothed. A quad counts as two
            triangles, cut at its widest corner.
        out: Mesh that covers the same domain.

    Returns:
        ``out``.
    """
    bed = np.asarray(source.points, dtype=float)
    if out is source or bed.shape[1] < 3 or not bed[:, 2].any():
        return out
    points = np.array(out.points, dtype=float)
    triangles = _as_triangles(np.asarray(source.connectivity_list, dtype=int), bed)
    points[:, 2] = interpolate_depth(bed, triangles, points)
    rows = _as_triangles(np.asarray(out.connectivity_list, dtype=int), points)
    nodes, inward = _inward_directions(rows, points[:, :2])
    walled, depth = _depth_at_walls(bed, triangles, points[nodes, :2], inward)
    points[nodes[walled], 2] = depth
    out.points = points
    return out


def _outline(tris: np.ndarray) -> np.ndarray:
    """(k, 2) node IDs of the edges that belong to one triangle only."""
    sides = np.sort(tris[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2), axis=1)
    sides, uses = np.unique(sides, axis=0, return_counts=True)
    return sides[(uses == 1) & (sides[:, 0] != sides[:, 1])]


def _inward_directions(tris: np.ndarray, xy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The nodes on the outline and, for each, a direction into the mesh.

    The direction goes to the centroid of the largest triangle at the node, so
    it lies strictly between two sides of that triangle. The mean over all
    triangles at the node can point out of the mesh at a reflex corner.
    """
    corners = xy[tris]
    area = np.abs(_cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]))
    order = np.argsort(area, kind="stable")
    largest = np.zeros(len(xy), dtype=int)
    largest[tris[order].ravel()] = np.repeat(order, 3)  # the last one written stays
    nodes = np.unique(_outline(tris))
    return nodes, corners[largest[nodes]].mean(axis=1) - xy[nodes]


def _as_triangles(rows: np.ndarray, points: np.ndarray) -> np.ndarray:
    """(k, 3) triangles that cover the triangles and quads in ``rows``."""
    if rows.shape[1] == 3:
        return rows
    fourth = rows[:, 3]
    is_quad = (fourth >= 0) & (fourth[:, None] != rows[:, :3]).all(axis=1)
    quads = rows[is_quad]
    xy = points[quads, :2]
    ahead, behind = np.roll(xy, -1, axis=1) - xy, np.roll(xy, 1, axis=1) - xy
    # The angle from the next to the previous side; clockwise quads count backwards.
    angle = np.arctan2(_cross(ahead, behind), (ahead * behind).sum(axis=2))
    area = _cross(xy[:, 2] - xy[:, 0], xy[:, 3] - xy[:, 1])
    angle = np.where(area[:, None] < 0, -angle, angle) % (2 * np.pi)
    first = angle.argmax(axis=1)
    ring = np.take_along_axis(quads, (first[:, None] + np.arange(4)) % 4, axis=1)
    return np.vstack([rows[~is_quad, :3], ring[:, [0, 1, 2]], ring[:, [0, 2, 3]]])


def _cross(u: np.ndarray, v: np.ndarray) -> np.ndarray:
    return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]


def interpolate_depth(
    points: np.ndarray, triangles: np.ndarray, xy: np.ndarray
) -> np.ndarray:
    """Depth of the input surface at each output node.

    A node that sits on an input node gets that node's exact depth. Every
    other node gets the linear interpolation in the triangle that holds it. A
    node outside all triangles gets the depth at the closest point of the
    outline.

    Args:
        points: (n, 3) input nodes with depth in column 2.
        triangles: (m, 3) node IDs; further columns are ignored.
        xy: (k, 2+) output nodes. A third column with the present depth
            matters only where several input nodes share one position: a node
            that already has the depth of one of them keeps it.

    Returns:
        (k,) depths.
    """
    points = np.asarray(points, dtype=float)
    nodes = np.asarray(xy, dtype=float)
    xy = nodes[:, :2]
    tris = np.asarray(triangles, dtype=int)[:, :3]
    used = np.unique(tris)
    size = float(np.linalg.norm(np.ptp(points[used, :2], axis=0)))

    tree = cKDTree(points[used, :2])
    gap, nearest = tree.query(xy)
    depth = points[used[nearest], 2]
    if nodes.shape[1] > 2:
        for k in np.flatnonzero((gap == 0) & (nodes[:, 2] != depth)).tolist():
            if nodes[k, 2] in points[used[tree.query_ball_point(xy[k], 0.0)], 2]:
                depth[k] = nodes[k, 2]

    todo = np.flatnonzero(gap > 1e-12 * size)
    if todo.size:
        depth[todo], found = _depth_inside(points, tris, xy[todo])
        outside = todo[~found]
        if outside.size:
            depth[outside] = _depth_on_outline(points, tris, xy[outside])
    return depth


def _holders(
    points: np.ndarray, tris: np.ndarray, xy: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Every pair of a position and a triangle that holds it, sides included.

    Returns:
        ``(k, t, weights)``: position, triangle and (n, 3) barycentric weights,
        sorted by position. The triangle that holds it deepest comes first,
        then the one with the lowest row.
    """
    corners = points[tris, :2]
    low, high = corners.min(axis=1), corners.max(axis=1)
    reach = 0.5 * (high - low).max(axis=1) * (1.0 + 1e-9)
    # A triangle holds only positions inside its bounding box.
    hits = cKDTree(xy).query_ball_point(0.5 * (low + high), reach, p=np.inf)
    t = np.repeat(np.arange(len(tris)), [len(h) for h in hits])
    k = np.concatenate([np.asarray(h, dtype=int) for h in hits])

    a, b, c = corners[t].transpose(1, 0, 2)
    whole = _cross(b - a, c - a)
    flat = whole == 0
    whole = np.where(flat, 1.0, whole)
    weights = np.column_stack([_cross(b - xy[k], c - xy[k]),
                               _cross(c - xy[k], a - xy[k]),
                               _cross(a - xy[k], b - xy[k])]) / whole[:, None]
    inside = np.where(flat, -np.inf, weights.min(axis=1))
    ok = np.flatnonzero(inside >= -1e-9)  # rounding on a common edge of two triangles
    ok = ok[np.lexsort((t[ok], -inside[ok], k[ok]))]
    return k[ok], t[ok], weights[ok]


def _plane_depth(z: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """Weighted corner depths. Rounding must not lead out of their range."""
    return np.clip((weights * z).sum(axis=1), z.min(axis=1), z.max(axis=1))


def _depth_inside(
    points: np.ndarray, tris: np.ndarray, xy: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Linear interpolation in the triangle that holds each position.

    Returns:
        ``(depth, found)``; ``found`` is False for a position in no triangle.
    """
    k, t, weights = _holders(points, tris, xy)
    k, best = np.unique(k, return_index=True)
    depth, found = np.zeros(len(xy)), np.zeros(len(xy), dtype=bool)
    depth[k] = _plane_depth(points[tris[t[best]], 2], weights[best])
    found[k] = True
    return depth, found


def _depth_at_walls(
    points: np.ndarray, tris: np.ndarray, xy: np.ndarray, inward: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Depth at the positions where the input has more than one.

    Args:
        points: (n, 3) input nodes with depth in column 2.
        tris: (m, 3) node IDs.
        xy: (k, 2) positions on the outline of the output.
        inward: (k, 2) direction from each position into the output elements.

    Returns:
        ``(which, depth)``: the positions held by triangles of different depth
        there, and the depth in the triangle that ``inward`` leads into.
    """
    k, t, weights = _holders(points, tris, xy)
    if k.size == 0:
        return k, np.zeros(0)
    z = points[tris[t], 2]
    depth = _plane_depth(z, weights)
    first = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
    step = np.maximum.reduceat(depth, first) - np.minimum.reduceat(depth, first)
    span = np.maximum.reduceat(z.max(axis=1), first) - np.minimum.reduceat(z.min(axis=1), first)
    # Triangles with a common edge agree on it up to rounding.
    group = np.repeat(np.arange(len(first)), np.diff(np.r_[first, len(k)]))
    at_wall = (step > 1e-6 * span)[group]
    k, t, weights, z, depth = (v[at_wall] for v in (k, t, weights, z, depth))

    # A weight of 0 grows along a direction that leads into the triangle.
    a, b, c = points[tris[t], :2].transpose(1, 0, 2)
    along = inward[k]
    growth = np.column_stack([_cross(along, b - c), _cross(along, c - a), _cross(along, a - b)])
    growth /= _cross(b - a, c - a)[:, None]
    lead = np.where(weights < 1e-6, growth, np.inf).min(axis=1)
    order = np.lexsort((t, -lead, k))
    which, best = np.unique(k[order], return_index=True)
    best = order[best]
    # At a corner the depth of the node there, to the last bit.
    corner = weights[best].argmax(axis=1)
    at_corner = weights[best, corner] > 1.0 - 1e-9
    return which, np.where(at_corner, z[best, corner], depth[best])


def _depth_on_outline(
    points: np.ndarray, tris: np.ndarray, xy: np.ndarray, chunk: int = 256
) -> np.ndarray:
    """Depth at the point of the outline that is closest to each position."""
    sides = _outline(tris)
    start, z = points[sides[:, 0], :2], points[sides, 2]
    along = points[sides[:, 1], :2] - start
    length2 = np.maximum((along**2).sum(axis=1), np.finfo(float).tiny)
    out = np.empty(len(xy))
    for low in range(0, len(xy), chunk):
        r = xy[low:low + chunk, None] - start
        f = np.clip((r * along).sum(axis=2) / length2, 0.0, 1.0)
        best = ((r - f[..., None] * along) ** 2).sum(axis=2).argmin(axis=1)
        f = f[np.arange(len(best)), best]
        out[low:low + chunk] = (1.0 - f) * z[best, 0] + f * z[best, 1]
    return out
