"""Raise the worst corners of a smoothed quad mesh.

The FEM smoother spaces vertices evenly and does not look at the shape of the
elements. Vertices that a convex re-cut placed for shape (``convexify``) are
pulled off their place, and the small quads around them get a corner close to 0
or 180 degrees. Two local steps repair that. Neither lowers the worst corner of
the mesh, makes a strictly convex element non-convex, or turns a simple polygon
into one that crosses itself. The input may hold darts; if all its elements are
simple polygons that cover the domain once, so are those of the result:

* ``lift_worst_corners`` moves one interior vertex at a time, and only to a
  place where the worst corner of the elements around it is better and every
  one of them is a simple polygon with a positive area.
* ``recut_low_quads`` cuts the patch around a quad again. It is for a quad with a
  nearly straight corner between two boundary edges: both edges are fixed, so no
  move can help, but a second quad at that vertex can.

"Corner" means the sine of the corner angle, which is the scaled Jacobian: 1 for
a right angle, 0 for a straight one.
"""

from __future__ import annotations

import numpy as np

from chilmesh import CHILmesh

from ._rows import quad_row_mask
from .cleanup_boundary_quads import LOW_QUALITY, _protected_mask, bad_corners, corner_sines
from .convexify import _choose, _QuadPatches

# Moves stop once the elements around a vertex have at least this worst corner.
# On 79 test meshes 0.4 raises the median of the worst corner per mesh from 0.28
# to 0.41 at no cost for the median quad; 0.5 starts to cost there.
MOVE_TARGET = 0.4

_SWEEPS = 10
_TURNS = np.arange(8) * np.pi / 4
_DIRECTIONS = np.column_stack([np.cos(_TURNS), np.sin(_TURNS)])
# The pattern search ends when its step is this share of the longest edge.
_SMALLEST_STEP = 1e-3


def _worst_at(
    xy: np.ndarray, rows: np.ndarray, v: int, places: np.ndarray, allowed: np.ndarray
) -> np.ndarray:
    """Worst corner over ``rows`` with vertex ``v`` at each of ``places``.

    ``-inf`` where an element has more than its ``allowed`` number of
    ``bad_corners``. Rounded, so that equal places tie on every machine and the
    first one wins.
    """
    moved = np.concatenate([xy, places])
    trial = np.repeat(rows[None], len(places), axis=0)
    at = np.broadcast_to(len(xy) + np.arange(len(places))[:, None, None], trial.shape)
    trial = np.where(trial == v, at, trial)
    sines = corner_sines(moved, trial.reshape(-1, rows.shape[1])).reshape(len(places), len(rows), -1)
    valid = (bad_corners(sines) <= allowed).all(axis=1)
    return np.where(valid, np.round(sines.min(axis=(1, 2)), 9), -np.inf)


def _best_place(xy: np.ndarray, rows: np.ndarray, v: int, target: float) -> np.ndarray:
    """Where vertex ``v`` gives the elements ``rows`` around it a better worst
    corner: pattern search from its own place, until ``target`` is reached.

    A place counts only when every strictly convex element stays so and every
    other one is a simple polygon with a positive area. The worst corner alone
    does not ensure that: next to a dart it is below 0 already, and a neighbour
    could turn over as long as its corners are less bad than that of the dart.
    The other vertices of the elements stay, so these cannot overlap then.
    """
    place = xy[v].copy()
    sines = corner_sines(xy, rows)
    allowed = np.minimum(bad_corners(sines), 1)
    best = round(float(sines.min()), 9)
    reach = float(np.hypot(*(xy[np.unique(rows)] - place).T).max())
    step = 0.5 * reach
    while best < target and step > _SMALLEST_STEP * reach:
        places = place + step * _DIRECTIONS
        worst = _worst_at(xy, rows, v, places, allowed)
        k = int(np.argmax(worst))
        if worst[k] > best:
            best, place = float(worst[k]), places[k]
        else:
            step *= 0.5
    return place


def lift_worst_corners(
    conn: np.ndarray, xy: np.ndarray, fixed: np.ndarray, target: float = MOVE_TARGET
) -> np.ndarray:
    """New ``(p, 2)`` coordinates with the worst corners raised towards ``target``.

    Args:
        conn: Element rows, padded triangles allowed.
        xy: ``(p, 2)`` coordinates. They are not changed.
        fixed: True for the vertices that must not move.

    A move changes only the elements around its vertex. It never lowers the worst
    corner among them, and none of them stops being strictly convex or a simple
    polygon (``_best_place``). So the worst corner of the mesh never drops, a
    strictly convex mesh stays strictly convex, and a valid mesh with darts stays
    valid: same area, no overlap.
    """
    xy = np.array(xy, dtype=float)
    around: dict[int, list[int]] = {}
    for i, row in enumerate(conn.tolist()):
        for v in set(row):
            around.setdefault(v, []).append(i)
    for _ in range(_SWEEPS):
        worst = corner_sines(xy, conn).min(axis=1)
        low = np.flatnonzero(worst < target)
        low = low[np.argsort(worst[low], kind="stable")]
        moved = False
        for v in dict.fromkeys(conn[low].ravel().tolist()):
            if fixed[v]:
                continue
            place = _best_place(xy, conn[around[v]], v, target)
            if not np.array_equal(place, xy[v]):
                xy[v] = place
                moved = True
        if not moved:
            break
    return xy


def recut_low_quads(
    conn: np.ndarray, points: np.ndarray, below: float = LOW_QUALITY
) -> tuple[np.ndarray, np.ndarray]:
    """Cut the patch around each quad with a corner below ``below`` again.

    Uses the re-cuts of ``convexify``: the outline of a patch stays, so no
    boundary vertex is lost or added. A re-cut is applied only when all its quads
    are better than the worst quad of the patch was. New quads and interior
    vertices go to the end; triangle rows and all other quads keep their place.
    """
    is_quad = quad_row_mask(conn)
    quads = conn[is_quad]
    low = np.flatnonzero(corner_sines(points, quads).min(axis=1) < below)
    if not len(low):
        return conn, points
    patches = _QuadPatches(quads, points)
    for r in low.tolist():
        if r in patches.changed:
            continue  # an earlier re-cut took this quad with it
        # 0: every kind of re-cut may be tried, also those that add vertices. A new
        # quad needs one when the bad corner lies between two boundary edges.
        chosen = _choose(patches, r, 0.0)
        if chosen is None:
            continue
        cut = chosen[1]
        old = corner_sines(np.array(patches.xy), np.array([patches.rows[i] for i in cut.patch.rows]))
        if cut.worst > old.min():
            patches.apply(cut)
    if not patches.changed:
        return conn, points
    table = patches.table(quads)
    out = conn.copy()
    out[is_quad] = table[: len(quads)]
    new = [np.r_[xy, depth] for xy, depth in
           zip(patches.xy[patches.n_given:], patches.depth[patches.n_given:], strict=True)]
    return np.vstack([out, table[len(quads):]]), np.vstack([points, *new]) if new else points


def improve_low_quads(mesh: CHILmesh, recut: bool = True, protected_points=None) -> CHILmesh:
    """``mesh`` with its worst corners raised: moves, re-cuts, then moves again.

    Boundary vertices and vertices at one of the ``(n, 2)`` ``protected_points``
    keep their exact place. ``recut=False`` only moves vertices, the elements
    stay. Returns a new mesh without layers, or ``mesh`` itself when there is
    nothing to do.
    """
    # Copies: CHILmesh turns clockwise rows around in the array that it is given.
    conn = np.array(mesh.connectivity_list, dtype=int)
    points = np.array(mesh.points, dtype=float)
    if conn.shape[1] != 4 or not len(conn):
        return mesh
    fixed = _protected_mask(mesh, protected_points)
    fixed[np.unique(mesh.edge2vert(mesh.boundary_edges()).ravel()).astype(int)] = True

    points[:, :2] = lift_worst_corners(conn, points[:, :2], fixed)
    new_conn, new_points = recut_low_quads(conn, points) if recut else (conn, points)
    if new_conn is not conn:
        added = len(new_points) - len(points)
        fixed = np.r_[fixed, np.zeros(added, dtype=bool)]
        new_points[:, :2] = lift_worst_corners(new_conn, new_points[:, :2], fixed)
    elif np.array_equal(points, mesh.points):
        return mesh
    return CHILmesh(new_conn, new_points, grid_name=getattr(mesh, "grid_name", None),
                    compute_layers=False, compute_adjacencies=True)
