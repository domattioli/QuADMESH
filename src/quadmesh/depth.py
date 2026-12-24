"""Carry node depths (z) from the input triangles to the converted mesh."""

from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

_NEAREST = 24  # triangles tried per node before a search over all of them


def _clamped_barycentric(
    xy: np.ndarray, corners: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Barycentric weights of points in triangles, clamped into the triangle.

    Args:
        xy: (..., 2) points.
        corners: (..., 3, 2) triangle corners, same leading shape as ``xy``.

    Returns:
        ``(weights, miss)``: (..., 3) weights that are 0 or more and sum to 1,
        and the distance from each point to the position these weights give
        (0 when the point is inside; infinite for a triangle without area).
    """
    e1 = corners[..., 1, :] - corners[..., 0, :]
    e2 = corners[..., 2, :] - corners[..., 0, :]
    r = xy - corners[..., 0, :]
    det = e1[..., 0] * e2[..., 1] - e1[..., 1] * e2[..., 0]
    safe = np.where(det == 0, 1.0, det)
    w1 = (r[..., 0] * e2[..., 1] - r[..., 1] * e2[..., 0]) / safe
    w2 = (e1[..., 0] * r[..., 1] - e1[..., 1] * r[..., 0]) / safe
    w = np.clip(np.stack([1.0 - w1 - w2, w1, w2], axis=-1), 0.0, None)
    w /= w.sum(axis=-1, keepdims=True)
    miss = np.linalg.norm((w[..., None] * corners).sum(axis=-2) - xy, axis=-1)
    return w, np.where(det == 0, np.inf, miss)


def interpolate_depth(
    points: np.ndarray, triangles: np.ndarray, xy: np.ndarray
) -> np.ndarray:
    """Depth of the input surface at each output node.

    The conversion adds nodes with z = 0 and the smoother moves nodes without
    changing z, so the z column of a converted mesh does not describe the
    input bathymetry. This reads it back from the input: a node that sits on
    an input node gets that node's exact depth, every other node gets the
    linear interpolation in the triangle that holds it, or in the closest one
    when rounding puts it just outside.

    Args:
        points: (n, 3) input nodes with depth in column 2.
        triangles: (m, 3) node IDs; further columns are ignored.
        xy: (k, 2+) output nodes.

    Returns:
        (k,) depths.
    """
    points = np.asarray(points, dtype=float)
    xy = np.asarray(xy, dtype=float)[:, :2]
    tris = np.asarray(triangles, dtype=int)[:, :3]
    size = float(np.linalg.norm(np.ptp(points[:, :2], axis=0)))

    gap, nearest = cKDTree(points[:, :2]).query(xy)
    depth = points[nearest, 2].copy()
    todo = np.flatnonzero(gap > 1e-12 * size)
    if todo.size == 0:
        return depth

    corners = points[tris][:, :, :2]
    k = min(_NEAREST, len(tris))
    _, near = cKDTree(corners.mean(axis=1)).query(xy[todo], k=k)
    near = near.reshape(todo.size, k)
    weights, miss = _clamped_barycentric(xy[todo][:, None, :], corners[near])
    pick = miss.argmin(axis=1)
    rows = np.arange(todo.size)
    tri, best = near[rows, pick], weights[rows, pick]
    for i in np.flatnonzero(miss[rows, pick] > 1e-9 * size):
        w_all, miss_all = _clamped_barycentric(xy[todo[i]], corners)
        tri[i] = int(miss_all.argmin())
        best[i] = w_all[tri[i]]
    depth[todo] = (best * points[tris[tri], 2]).sum(axis=1)
    return depth
