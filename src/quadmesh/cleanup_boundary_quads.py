"""Boundary-quad cleanup. Port of MATLAB CleanupBoundaryQuads_v2.m.

A bad quad has two adjacent boundary edges with an angle over 134 degrees between
them. Two modes:

  collapse (can_remove_edges=True):  merge the side vertices into the corner and
      delete the quad (MATLAB subroutineCleanupBoundaryQuads).
  shift    (can_remove_edges=False): move the corner vertex inward to reduce the
      angle (not in MATLAB).

Both modes only apply a change that keeps the mesh valid (MATLAB has no such
check, see docs/MAPPING.md item 82). A collapse never folds a neighbour,
never deletes a sharp corner of the domain and never pinches the boundary.
Where the MATLAB collapse is refused, two other collapses of the same quad are
tried (``_merge_options``).
"""
from __future__ import annotations

import math
import warnings

import numpy as np

from chilmesh import CHILmesh

from .remove_unused import remove_unused_vertices

ANGLE_THRESHOLD_DEG = 134.0

# A corner whose sine (scaled Jacobian) is at or below this is flat or reflex.
FOLD_TOL = 1e-9

# Largest area a collapse may cut from (or add to) the domain, as a share of the
# mean area of the elements around the quad. On the coastal test meshes no
# collapse reaches 0.05; coarse curved boundaries reached 0.68.
MAX_OUTLINE_CHANGE = 0.2

# A quad whose worst corner sine is below this is poor.
LOW_QUALITY = 0.2


def quality_floor(points: np.ndarray, conn: np.ndarray) -> float:
    """Worst corner that a merge may leave in elements that were better before.

    Not under the worst corner of the whole mesh, so that a merge never lowers
    it, and never under ``LOW_QUALITY``, so that no merge makes a poor element.
    """
    return max(LOW_QUALITY, float(corner_sines(points, conn).min()))


def _polygon(row) -> list[int]:
    """Distinct vertices of one connectivity row, in order (padding dropped)."""
    return list(dict.fromkeys(int(v) for v in row))


def corner_sines(points: np.ndarray, conn: np.ndarray) -> np.ndarray:
    """Sine of every corner angle (scaled Jacobian), one row per element, 4 columns.

    Positive is convex, zero is flat, negative is reflex for a counter-clockwise
    element. Padded triangles are measured on their three distinct vertices and
    get ``inf`` in the fourth column. A row with fewer than three distinct
    vertices, or a corner next to a zero-length edge, scores -1.
    """
    pts = np.asarray(points, dtype=float)[:, :2]
    conn = np.asarray(conn, dtype=int)
    out = np.full((len(conn), 4), -1.0)
    ordered = np.sort(conn, axis=1)
    distinct = 1 + np.count_nonzero(np.diff(ordered, axis=1), axis=1)
    for n in (3, 4):
        rows = np.flatnonzero(distinct == n)
        if not len(rows):
            continue
        corners = conn[rows]
        if n < conn.shape[1]:
            corners = np.array([_polygon(row) for row in corners], dtype=int)
        xy = pts[corners]
        ahead = np.roll(xy, -1, axis=1) - xy
        behind = np.roll(ahead, 1, axis=1)
        size = np.linalg.norm(ahead, axis=2) * np.linalg.norm(behind, axis=2)
        cross = behind[..., 0] * ahead[..., 1] - behind[..., 1] * ahead[..., 0]
        out[rows, :n] = np.round(np.where(size > 0, cross / np.where(size > 0, size, 1.0), -1.0), 9)
        out[rows, n:] = np.inf
    return out


def bad_corners(sines: np.ndarray) -> np.ndarray:
    """Number of flat or reflex corners per element, from ``corner_sines``.

    It tells the shape of an element: 0 is strictly convex. 1 is a dart or a quad
    with a straight corner, still a simple polygon with a positive area. 2 or
    more is a quad whose sides cross, a clockwise element or one without area.

    When every element of a mesh has at most one, and its outline is that of the
    domain, the elements cover the domain exactly once: their winding numbers add
    up to that of the outline, and none of them is negative anywhere.
    """
    return np.count_nonzero(np.asarray(sines) <= FOLD_TOL, axis=-1)


def gets_worse(old: np.ndarray, new: np.ndarray) -> np.ndarray:
    """Boolean per element, from its ``corner_sines`` before and after a change:
    did it become invalid, or more invalid?

    True where an element that was strictly convex no longer is, where one that
    was flat or reflex got a worse corner, and where one that was a simple polygon
    is none any more. The last test is needed because a dart can cross itself
    while its worst corner gets better.
    """
    before, after = old.min(axis=1), new.min(axis=1)
    folds = (after <= FOLD_TOL) & ((before > FOLD_TOL) | (after < before - FOLD_TOL))
    return folds | ((bad_corners(new) > 1) & (bad_corners(old) <= 1))


def creates_fold(
    points_old: np.ndarray, rows_old: np.ndarray, points_new: np.ndarray, rows_new: np.ndarray
) -> np.ndarray:
    """``gets_worse`` for elements given by points and rows."""
    return gets_worse(corner_sines(points_old, rows_old), corner_sines(points_new, rows_new))


def _angle_deg(p_corner: np.ndarray, p_a: np.ndarray, p_b: np.ndarray) -> float:
    """Angle at ``p_corner`` in the plane, 0 to 180 degrees. Depth is ignored."""
    va = np.asarray(p_a, dtype=float)[:2] - np.asarray(p_corner, dtype=float)[:2]
    vb = np.asarray(p_b, dtype=float)[:2] - np.asarray(p_corner, dtype=float)[:2]
    na, nb = np.linalg.norm(va), np.linalg.norm(vb)
    if na == 0 or nb == 0:
        return 0.0
    cos = float(np.dot(va, vb) / (na * nb))
    return round(math.degrees(math.acos(max(-1.0, min(1.0, cos)))), 9)


def _shift_to_target_angle(
    p_corner: np.ndarray,
    p_a: np.ndarray,
    p_b: np.ndarray,
    p_opposing: np.ndarray,
    target_deg: float = 90.0,
) -> np.ndarray:
    """Binary search: move p_corner toward p_opposing until angle(p_a, corner, p_b) ~= target_deg."""
    p_c = np.asarray(p_corner, dtype=float)
    p_opp = np.asarray(p_opposing, dtype=float)
    p_a = np.asarray(p_a, dtype=float)
    p_b = np.asarray(p_b, dtype=float)
    lo, hi = 0.0, 1.0
    for _ in range(24):
        t = 0.5 * (lo + hi)
        new_c = p_c + t * (p_opp - p_c)
        if _angle_deg(new_c, p_a, p_b) > target_deg:
            lo = t
        else:
            hi = t
    return p_c + 0.5 * (lo + hi) * (p_opp - p_c)


def _interior_angle_deg(p_corner: np.ndarray, p_prev: np.ndarray, p_next: np.ndarray) -> float:
    """Angle inside a counter-clockwise element at ``p_corner``, 0 to 360 degrees.

    Unlike ``_angle_deg`` it tells a reflex corner (270) from a square one (90).
    """
    va = np.asarray(p_next, dtype=float)[:2] - np.asarray(p_corner, dtype=float)[:2]
    vb = np.asarray(p_prev, dtype=float)[:2] - np.asarray(p_corner, dtype=float)[:2]
    cross = float(va[0] * vb[1] - va[1] * vb[0])
    return round(math.degrees(math.atan2(cross, float(np.dot(va, vb)))) % 360.0, 9)


def _scan_bad_quads(mesh: CHILmesh):
    """Yield (elem_id, corner, opposing, ci, verts, p_prev, p_next) for bad boundary quads.

    A quad with three boundary edges has two candidate corners; each one that
    is too wide is yielded.
    """
    bdy_edges = set(int(e) for e in mesh.boundary_edges())
    cl = mesh.connectivity_list
    pts = mesh.points

    for elem_id in range(mesh.n_elems):
        verts = _polygon(cl[elem_id])
        if len(verts) != 4:
            continue  # padded tri
        edges = mesh.elem2edge(elem_id).ravel().astype(int).tolist()
        on_bdy = [int(e) in bdy_edges for e in edges]
        for ci in range(4):
            # Edge i joins verts[i] and verts[i + 1], so corner ci lies between
            # edges ci - 1 and ci.
            if not (on_bdy[ci - 1] and on_bdy[ci]):
                continue
            corner = verts[ci]
            p_prev = pts[verts[(ci - 1) % 4]]
            p_next = pts[verts[(ci + 1) % 4]]
            if _interior_angle_deg(pts[corner], p_prev, p_next) <= ANGLE_THRESHOLD_DEG:
                continue
            yield elem_id, corner, verts[(ci + 2) % 4], ci, verts, p_prev, p_next


def boundary_points(mesh: CHILmesh) -> np.ndarray:
    """XY coordinates of every boundary vertex of ``mesh``.

    A mesh that was read without layers has no adjacency tables. The boundary is
    then taken from the rows: the edges that only one element uses.
    """
    if "Edge2Vert" in (getattr(mesh, "adjacencies", None) or {}):
        idx = np.unique(mesh.edge2vert(mesh.boundary_edges()).ravel()).astype(int)
    else:
        rows = [_polygon(row) for row in np.asarray(mesh.connectivity_list)]
        edges = np.sort([e for r in rows for e in zip(r, r[1:] + r[:1], strict=True)], axis=1)
        edges, uses = np.unique(edges, axis=0, return_counts=True)
        idx = np.unique(edges[uses == 1])
    return np.asarray(mesh.points)[idx, :2].copy()


def vertices_at(mesh: CHILmesh, points) -> tuple[np.ndarray, np.ndarray]:
    """Which vertices of ``mesh`` lie at which of the ``(n, 2)`` ``points``.

    Returns ``(vertex_mask, point_mask)``: vertices at one of the points, and
    points that have a vertex. The tolerance is 1e-9 of the size of the mesh plus
    the rounding error of its coordinates, so a mesh in map coordinates (offsets
    of 1e6) matches the same way as one at the origin.
    """
    from scipy.spatial import cKDTree

    pts = np.asarray(mesh.points, dtype=float)[:, :2]
    wanted = np.atleast_2d(np.asarray(points, dtype=float))[:, :2]
    hits = cKDTree(pts).query_ball_point(wanted, _tolerance(mesh))
    vertex_mask = np.zeros(len(pts), dtype=bool)
    vertex_mask[[v for hit in hits for v in hit]] = True
    return vertex_mask, np.array([bool(hit) for hit in hits], dtype=bool)


def _tolerance(mesh: CHILmesh) -> float:
    """Largest distance at which two points count as one."""
    pts = np.asarray(mesh.points, dtype=float)[:, :2]
    span = float(np.linalg.norm(np.ptp(pts, axis=0)))
    return 1e-9 * span + 4.0 * np.finfo(float).eps * float(np.abs(pts).max())


def count_lost_points(mesh: CHILmesh, points) -> int:
    """How many of the ``(n, 2)`` ``points`` have no boundary vertex of ``mesh``.

    Counted per place: on a wall without thickness each side has its own vertex, so
    two points there need two vertices. Same tolerance as ``vertices_at``.
    """
    from scipy.spatial import cKDTree

    wanted = np.atleast_2d(np.asarray(points, dtype=float))[:, :2]
    size = _tolerance(mesh)
    here = cKDTree(wanted).query_ball_point(wanted, size, return_length=True)
    there = cKDTree(boundary_points(mesh)).query_ball_point(wanted, size, return_length=True)
    # Each of the ``here`` points of a place carries an equal share of its loss.
    return round(float(np.maximum(0, 1 - there / here).sum()))


def _protected_mask(mesh: CHILmesh, protected_points) -> np.ndarray:
    """Boolean mask over ``mesh`` vertices that coincide with a protected point.

    Warns when a point matches no vertex, because nothing is kept there.
    """
    if protected_points is None or len(protected_points) == 0:
        return np.zeros(mesh.n_verts, dtype=bool)
    mask, found = vertices_at(mesh, protected_points)
    if not found.all():
        lost = np.atleast_2d(np.asarray(protected_points, dtype=float))[~found, :2]
        warnings.warn(
            f"{len(lost)} of {len(found)} protected points match no mesh vertex and "
            f"protect nothing; the first is {lost[0].tolist()}",
            RuntimeWarning, stacklevel=3,
        )
    return mask


def _boundary_neighbours(mesh: CHILmesh) -> dict[int, list[int]]:
    """Map every boundary vertex to its neighbours along the boundary."""
    out: dict[int, list[int]] = {}
    for a, b in mesh.edge2vert(mesh.boundary_edges()).astype(int).tolist():
        out.setdefault(a, []).append(b)
        out.setdefault(b, []).append(a)
    return out


def _must_stay(v: int, around: dict[int, list[int]], pts: np.ndarray, pinned: np.ndarray) -> bool:
    """True when deleting boundary vertex ``v`` would change the domain too much.

    That is a protected vertex, a vertex where the boundary turns by as much as
    the angle that makes a boundary quad bad (a domain corner), or a vertex
    where two boundary loops touch.
    """
    nbrs = around.get(v, [])
    if pinned[v] or len(nbrs) != 2:
        return True
    return _angle_deg(pts[v], pts[nbrs[0]], pts[nbrs[1]]) <= ANGLE_THRESHOLD_DEG


def _outline_change(
    keep: int, corner: int, sides: tuple[int, int],
    around: dict[int, list[int]], pts: np.ndarray,
) -> float:
    """Area between the old and new boundary when a bad quad collapses onto ``keep``.

    ``keep`` is the flat corner or one of the two side vertices next to it; the
    others are deleted and the boundary runs straight from ``keep`` to the next
    boundary vertex on each side.
    """
    total = 0.0
    for side in sides:
        if side == keep:
            continue
        end = next(v for v in around[side] if v != corner)
        chain = (keep, side, end) if keep == corner else (keep, corner, side, end)
        xy = np.asarray(pts)[list(chain), :2]
        x, y = (xy - xy[0]).T  # absolute coordinates lose the digits of a tiny area
        total += abs(0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y)))
    return total


def _merge_options(
    corner: int, side1: int, side2: int, opposing: int,
    around: dict[int, list[int]], pts: np.ndarray, pinned: np.ndarray, max_change: float,
) -> list[tuple[int, tuple[int, ...]]]:
    """Ways to collapse a bad quad, best first, as (kept vertex, dropped vertices).

    1. MATLAB: both side vertices onto the flat corner. When one side vertex
       must stay (``_must_stay``) the three are merged onto that one instead.
       Not possible when two of the three must stay, or when the domain area
       would change by more than ``max_change``.
    2. Python only: the opposing vertex onto the flat corner. No boundary
       vertex is lost and the domain outline does not change, but the opposing
       vertex becomes a boundary vertex. Not possible when it is protected.

    Only the first form with the flat corner kept is what MATLAB does. The
    caller applies the others only where they raise the worst corner.
    """
    trio = (corner, side1, side2)
    fixed = [v for v in trio if _must_stay(v, around, pts, pinned)]
    options: list[tuple[int, tuple[int, ...]]] = []
    if len(fixed) < 2:
        keep = fixed[0] if fixed else corner
        if _outline_change(keep, corner, (side1, side2), around, pts) <= max_change:
            options.append((keep, tuple(v for v in trio if v != keep)))
    if opposing not in around and not pinned[opposing]:
        options.append((corner, (opposing,)))
    return options


def _merge_keeps_mesh_valid(
    mesh: CHILmesh, elem_id: int, keep: int, drop: tuple[int, ...], floor: float,
    must_improve: bool = False,
) -> bool:
    """Check that deleting ``elem_id`` and merging ``drop`` into ``keep`` is safe.

    Safe means, for the elements around the merged vertices: none loses a
    vertex, none that was strictly convex stops being so, none that was folded
    gets worse, no edge ends up used twice in the same direction, and the kept
    vertex still has exactly one boundary edge going out (no pinch, no closed
    hole).

    The worst corner of the elements around the merge, the deleted quad
    included, may drop, but not below ``floor`` (``quality_floor``); where it was
    lower already, not at all. With ``must_improve`` it must rise.
    """
    near = set().union(*(mesh.get_vertex_elements(int(v)) for v in (keep, *drop)))
    rows = sorted(int(e) for e in near if int(e) != elem_id)
    if not rows:
        return False
    before = np.asarray(mesh.connectivity_list)[rows].astype(int)
    after = before.copy()
    after[np.isin(after, drop)] = keep
    if any(len(_polygon(a)) != len(_polygon(b)) for a, b in zip(after, before, strict=True)):
        return False

    old = min(corner_sines(mesh.points, before).min(),
              corner_sines(mesh.points, mesh.connectivity_list[[elem_id]]).min())
    new = corner_sines(mesh.points, after).min()
    if new < min(floor, old) or (must_improve and new <= old):
        return False
    if creates_fold(mesh.points, before, mesh.points, after).any():
        return False

    out_ends: list[int] = []
    in_ends: list[int] = []
    for poly in map(_polygon, after):
        if keep in poly:
            i = poly.index(keep)
            out_ends.append(poly[(i + 1) % len(poly)])
            in_ends.append(poly[i - 1])
    if len(set(out_ends)) != len(out_ends) or len(set(in_ends)) != len(in_ends):
        return False
    return len(set(out_ends) - set(in_ends)) == 1


def cleanup_boundary_quads(
    mesh: CHILmesh, can_remove_edges: bool = True, protected_points=None,
    compute_layers: bool = True,
) -> CHILmesh:
    """One pass over the bad boundary quads. Repeat it until nothing changes.

    Args:
        mesh: Quad (or mixed) CHILmesh.
        can_remove_edges: True collapses quads (MATLAB), False shifts the corner.
        protected_points: Optional (n, 2) coordinates. A collapse that would
            delete a vertex at one of these points, or a shift that would
            move one, is skipped. Default None, as in MATLAB.
        compute_layers: False skips the layer peel of a rebuilt mesh.
    """
    if mesh.connectivity_list.shape[1] != 4:
        return mesh

    bad = list(_scan_bad_quads(mesh))
    if not bad:
        return mesh

    new_pts = mesh.points.copy()
    new_rows = mesh.connectivity_list.copy()
    pinned = _protected_mask(mesh, protected_points)

    if can_remove_edges:
        # MATLAB subroutineCleanupBoundaryQuads:
        # side1 = verts[(ci-1)%4], side2 = verts[(ci+1)%4] remapped to corner.
        # Corner stays in place. Bad quad deleted.
        # Each merge is checked on the elements around it first. An applied
        # merge claims those elements for the rest of the pass, so every check
        # sees unmodified rows; a refused quad claims nothing, else it would
        # block its neighbours on every pass.
        around = _boundary_neighbours(mesh)
        floor = quality_floor(mesh.points, mesh.connectivity_list)
        claimed: set[int] = set()
        deleted: list[int] = []
        for elem_id, corner, opposing, ci, verts, _p_prev, _p_next in bad:
            near = set().union(*(mesh.get_vertex_elements(v) for v in verts))
            if near & claimed:
                continue
            mean_area = float(np.abs(mesh.signed_area(sorted(near))).mean())
            options = _merge_options(
                corner, verts[(ci - 1) % 4], verts[(ci + 1) % 4], opposing,
                around, mesh.points, pinned, MAX_OUTLINE_CHANGE * mean_area,
            )
            for keep, drop in options:
                matlab_form = keep == corner and opposing not in drop
                if _merge_keeps_mesh_valid(
                    mesh, elem_id, keep, drop, floor, must_improve=not matlab_form
                ):
                    rows = sorted(near)
                    block = new_rows[rows]
                    block[np.isin(block, drop)] = keep
                    new_rows[rows] = block
                    deleted.append(elem_id)
                    claimed |= near
                    break
        if not deleted:
            return mesh
        new_rows = np.delete(new_rows, deleted, axis=0)
        # The rebuild below drops the stranded vertices, so ``out`` itself needs no
        # layers, adjacency or KD-trees (#137).
        out = CHILmesh(new_rows, new_pts, grid_name=getattr(mesh, "grid_name", None),
                       compute_layers=False, compute_adjacencies=False, build_spatial_indices=False)
        return remove_unused_vertices(out, compute_layers=compute_layers)
    else:
        # Shift: move corner toward opposing until angle <= target.
        for _elem_id, corner, opposing, _ci, _verts, p_prev, p_next in bad:
            if pinned[corner]:
                continue  # shift would move a protected vertex
            shifted = new_pts.copy()
            shifted[corner] = _shift_to_target_angle(
                mesh.points[corner], p_prev, p_next, mesh.points[opposing]
            )
            rows = new_rows[sorted(mesh.get_vertex_elements(corner))]
            if creates_fold(new_pts, rows, shifted, rows).any():
                continue  # shift would fold the quad
            new_pts = shifted
        return CHILmesh(new_rows, new_pts, grid_name=getattr(mesh, "grid_name", None),
                        compute_layers=compute_layers, compute_adjacencies=True)
