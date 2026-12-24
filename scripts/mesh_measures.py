"""Measures of a triangle, quad or mixed mesh. Needs numpy and scipy only.

``elements`` is an ``(n, 4)`` int array; a triangle has -1 in the last column.
"""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree


def orient(points, elements):
    """Flip all elements if most are clockwise. Return (elements, folded count).

    Folded elements are those whose signed area differs from the majority.
    """
    area = signed_areas(points, elements)
    clockwise = (area < 0).sum() > (area > 0).sum()
    folded = int((area >= 0).sum() if clockwise else (area <= 0).sum())
    out = elements.copy()
    if clockwise:
        tri = out[:, 3] < 0
        out[tri, :3] = out[tri, 2::-1]
        out[~tri] = out[~tri, ::-1]
    return out, folded


def signed_areas(points, elements):
    full = np.where(elements < 0, elements[:, :1], elements)
    x, y = points[full, 0], points[full, 1]
    return 0.5 * (x * np.roll(y, -1, 1) - y * np.roll(x, -1, 1)).sum(1)


def corners(points, elements):
    """Per element: corner angles in degrees (reflex above 180) and corner sines."""
    angles, sines = [], []
    for row in elements:
        p = points[row[row >= 0]]
        ahead, back = np.roll(p, -1, 0) - p, np.roll(p, 1, 0) - p
        cross = ahead[:, 0] * back[:, 1] - ahead[:, 1] * back[:, 0]
        dot = (ahead * back).sum(1)
        length = np.linalg.norm(ahead, axis=1) * np.linalg.norm(back, axis=1)
        angles.append(np.degrees(np.arctan2(cross, dot)) % 360)
        sines.append(np.divide(cross, length, out=np.zeros_like(cross), where=length > 0))
    return angles, sines


def boundary_edges(elements):
    """Directed edges that belong to one element only."""
    seen = {}
    for row in elements.tolist():
        v = [i for i in row if i >= 0]
        for a, b in zip(v, v[1:] + v[:1]):
            seen.setdefault(frozenset((a, b)), []).append((a, b))
    return np.array([e[0] for e in seen.values() if len(e) == 1], dtype=int).reshape(-1, 2)


def rings(elements):
    """Boundary loops as lists of node ids, in the direction of the elements."""
    ahead = {}
    for a, b in boundary_edges(elements).tolist():
        ahead.setdefault(a, []).append(b)
    out = []
    while ahead:
        ring = [next(iter(ahead))]
        while ring[-1] in ahead:
            v = ring[-1]
            nxt = ahead[v].pop()
            if not ahead[v]:
                del ahead[v]
            if nxt == ring[0]:
                break
            ring.append(nxt)
        out.append(ring)
    return out


def lost_points(wanted, points, elements, tolerance):
    """Count per place, like ``quadmesh.cleanup_boundary_quads.count_lost_points``."""
    here = cKDTree(wanted).query_ball_point(wanted, tolerance, return_length=True)
    found = points[np.unique(boundary_edges(elements))]
    there = cKDTree(found).query_ball_point(wanted, tolerance, return_length=True)
    return round(float(np.maximum(0, 1 - there / here).sum()))


def measure(points, elements, wanted, area, tolerance):
    """All measures but minSICN. ``wanted``: input boundary points; ``area``: input area."""
    elements, folded = orient(points, elements)
    angles, sines = corners(points, elements)
    jac = np.array([s.min() for s in sines])
    tri = elements[:, 3] < 0
    used = np.unique(elements[elements >= 0])
    inner = np.setdiff1d(used, boundary_edges(elements))
    quads = np.bincount(elements[~tri].ravel(), minlength=len(points))
    tris = np.bincount(elements[tri, :3].ravel(), minlength=len(points))
    four = (quads[inner] == 4) & (tris[inner] == 0)
    error = abs(np.abs(signed_areas(points, elements)).sum() - area) / area
    return {
        "elements": len(elements),
        "triangles": int(tri.sum()),
        "angle_min": float(min(a.min() for a in angles)),
        "angle_max": float(max(a.max() for a in angles)),
        "jac_min": float(jac.min()),
        "jac_q05": float(np.quantile(jac, 0.05)),
        "jac_median": float(np.median(jac)),
        "jac_below_02": int((jac < 0.2).sum()),
        "lost_points": lost_points(wanted, points, elements, tolerance),
        "area_error": float(error) if error > 1e-12 else 0.0,  # rounding
        "valence4_pct": float(100 * four.mean()) if len(inner) else None,
        "not_convex": int((jac <= 0).sum()),
        "folded": folded,
    }
