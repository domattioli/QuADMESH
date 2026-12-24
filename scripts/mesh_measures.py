"""Measures of a triangle, quad or mixed mesh, and the size choice. Needs numpy and scipy.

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


def segment_distance(q, a, b):
    """Distance of each point of ``q`` to the nearest segment from ``a`` to ``b``."""
    out = np.full(len(q), np.inf)
    for p, d in zip(a, b - a):
        t = np.clip((q - p) @ d / max(d @ d, 1e-300), 0, 1)
        out = np.minimum(out, np.linalg.norm(q - p - t[:, None] * d, axis=1))
    return out


def straight_sides(ring, tolerance):
    """Corners of a closed ring: the ends of its straight sides."""
    a, b = ring - np.roll(ring, 1, 0), np.roll(ring, -1, 0) - ring
    turn = np.abs(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], (a * b).sum(1)))
    ring = np.roll(ring, -int(np.argmax(turn)), 0)  # start at a sure corner
    closed = np.vstack([ring, ring[:1]])
    keep = [0]
    for end in range(2, len(closed)):
        between = closed[keep[-1] + 1:end]
        if segment_distance(between, closed[[keep[-1]]], closed[[end]]).max() > tolerance:
            keep.append(end - 1)
    return ring[keep]


def reference(points, elements, point_tolerance, corner_tolerance):
    """What every output mesh is compared with, from the input triangles."""
    diagonal = float(np.linalg.norm(np.ptp(points, axis=0)))
    loops = [points[r] for r in rings(elements)]
    corner_rings = [straight_sides(r, corner_tolerance * diagonal) for r in loops]
    return {
        "wanted": points[np.unique(boundary_edges(elements))],
        "corners": np.vstack(corner_rings), "corner_rings": corner_rings,
        "segments": (np.vstack(loops), np.vstack([np.roll(r, -1, 0) for r in loops])),
        "area": float(np.abs(signed_areas(points, elements)).sum()),
        "diagonal": diagonal, "tolerance": point_tolerance * diagonal,
    }


def outline_distance(points, elements, ref, samples=20):
    """Largest distance between the two outlines, both ways, over the diagonal."""
    def along(a, b):
        return (a + np.linspace(0, 1, samples)[:, None, None] * (b - a)).reshape(-1, 2)

    edges = boundary_edges(elements)
    mine = points[edges[:, 0]], points[edges[:, 1]]
    theirs = ref["segments"]
    return float(max(segment_distance(along(*mine), *theirs).max(),
                     segment_distance(along(*theirs), *mine).max()) / ref["diagonal"])


def overlaps(points, elements, tolerance=1e-9):
    """True when the mesh is not conforming.

    An edge is used twice in one direction, or the element areas do not add up to
    the area inside the mesh's own boundary loops (relative ``tolerance``).
    """
    elements = orient(points, elements)[0]
    seen = set()
    for row in elements.tolist():
        v = [i for i in row if i >= 0]
        for edge in zip(v, v[1:] + v[:1]):
            if edge in seen:
                return True
            seen.add(edge)
    centred = points - points.mean(0)
    a, b = boundary_edges(elements).T
    inside = 0.5 * (centred[a, 0] * centred[b, 1] - centred[a, 1] * centred[b, 0]).sum()
    total = np.abs(signed_areas(centred, elements)).sum()
    return bool(abs(total - inside) > tolerance * total)


def faults(points, elements, ref):
    """What makes a mesh not valid, one word for each fault."""
    elements, folded = orient(points, elements)
    found = {
        "corners lost": lost_points(ref["corners"], points, elements, ref["tolerance"]) > 0,
        "folded": folded > 0,
        "overlap": overlaps(points, elements),
    }
    return [name for name, present in found.items() if present]


def validity(points, elements, ref):
    """No fault: no lost corner, no folded element, no overlap."""
    return not faults(points, elements, ref)


def choose(trials, target):
    """Index of the trial ``(count, valid)`` nearest the target; valid ones go first."""
    return min(range(len(trials)),
               key=lambda i: (not trials[i][1], abs(trials[i][0] - target)))


def sicn_stats(quality, areas):
    """minSICN numbers; an element of signed area <= 0 counts as negative."""
    q = np.where(areas <= 0, -np.abs(quality), quality)
    if not len(q):
        return dict.fromkeys(("sicn_min", "sicn_q05", "sicn_median", "sicn_below_02"))
    return {"sicn_min": float(q.min()), "sicn_q05": float(np.quantile(q, 0.05)),
            "sicn_median": float(np.median(q)), "sicn_below_02": float((q < 0.2).mean())}


def kind_of(elements, triangles=False):
    """Mask of the elements whose shape is rated: the quads, or the triangles."""
    return (elements[:, 3] < 0) == triangles


def measure(points, elements, ref, triangles=False):
    """All measures but SICN. Shapes are rated on quads; on triangles for the input."""
    elements, folded = orient(points, elements)
    rated = elements[kind_of(elements, triangles)]
    angles, sines = corners(points, rated)
    jac = np.array([s.min() for s in sines])
    tri = elements[:, 3] < 0
    shape = dict.fromkeys(("angle_min", "angle_max", "jac_min", "jac_q05", "jac_median",
                           "jac_below_02", "jac_below_02_share", "not_convex"))
    if len(rated):
        shape = {
            "angle_min": float(min(a.min() for a in angles)),
            "angle_max": float(max(a.max() for a in angles)),
            "jac_min": float(jac.min()), "jac_q05": float(np.quantile(jac, 0.05)),
            "jac_median": float(np.median(jac)), "jac_below_02": int((jac < 0.2).sum()),
            "jac_below_02_share": float((jac < 0.2).mean()),
            "not_convex": int((jac <= 0).sum()),
        }
    used = np.unique(elements[elements >= 0])
    inner = np.setdiff1d(used, boundary_edges(elements))
    quads = np.bincount(elements[~tri].ravel(), minlength=len(points))
    tris = np.bincount(elements[tri, :3].ravel(), minlength=len(points))
    four = (quads[inner] == 4) & (tris[inner] == 0)
    error = abs(np.abs(signed_areas(points, elements)).sum() - ref["area"]) / ref["area"]
    return {
        "elements": len(elements),
        "triangles": int(tri.sum()),
        **shape,
        "corners_lost": lost_points(ref["corners"], points, elements, ref["tolerance"]),
        "outline_distance": outline_distance(points, elements, ref),
        "lost_points": lost_points(ref["wanted"], points, elements, ref["tolerance"]),
        "area_error": float(error) if error > 1e-12 else 0.0,  # rounding
        "valence4_pct": float(100 * four.mean()) if len(inner) else None,
        "folded": folded,
    }
