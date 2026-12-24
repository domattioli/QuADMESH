"""Mesh repair pass — fixes geometric defects left by topology pipeline.

Three repair operations:

1. ``_snap_boundary_midpoints`` — boundary midpoints inserted by
   ``_insert_boundary_tri_midpoint`` (or equivalent) get rewired by
   downstream doublet-collapse and quad-vertex-merge passes. Surviving
   degree-2 boundary vertices are snapped back to the exact midpoint of
   their two boundary neighbors. Runs only when the caller passes the
   original vertex count: without it an inserted midpoint cannot be told
   from an input vertex, and snapping input vertices moves the shoreline.

2. ``_fix_bowties`` — self-intersecting (bowtie) quads where edges (0,1)
   cross (2,3) or (1,2) cross (3,0) get reordered. Tries 3 vertex
   permutations + scipy ConvexHull ordering; picks the CCW non-crossing
   result that shares the most edges with other elements. A bowtie whose
   edges already match its neighbors better (a moved vertex, not a wrong
   row) is left for step 3, because a reorder would tear the mesh.

3. ``_dissolve_violation_clusters`` — clusters of elements that still
   trigger SELF_INTERSECTING_QUAD, INTERIOR_OVERLAP or EDGE_CROSSING
   violations get dissolved into their exterior boundary ring, ear-clip
   triangulated, then greedily merged tri-pair → quad.

Contract: a pass that cannot improve a place leaves it as it was, so a
repaired mesh covers the same area as the cluster ring it replaces and
gains no inverted element, no interior triangle and no concave quad. Every
change is checked with ``quadmesh.validation`` against the elements around it
and kept only if it leaves fewer violations and more of no category. A
cluster is remeshed only if the new elements cover all that the old ones
covered, because the validator cannot see a piece that is gone. A repaired
mesh may therefore still hold defects; the validator reports them.
Second copies of an element are dropped before all else. That can bring a
hanging node to light that the copy hid from the validator. Two different
simple rings on the same four vertices are not copies: the one that fits the
other elements stays, or all stay when none does, and then the validator
reports DUPLICATE_ELEMENT.

Verified on WNAT_Hagen (~49k elements): 0 interior tris,
0 SELF_INTERSECTING_QUAD, 0 INTERIOR_OVERLAP, 0 EDGE_CROSSING after
``repair_mesh``.
"""
from __future__ import annotations

import warnings
from collections import Counter
from types import SimpleNamespace
from typing import TYPE_CHECKING

import numpy as np

from .quality_report import count_concave_quads
from .validation.predicates import (
    effective_tol,
    element_vertex_ids,
    is_self_intersecting_quad,
    signed_area_polygon,
)

if TYPE_CHECKING:  # pragma: no cover
    from chilmesh import CHILmesh


# Validator categories that a dissolve-and-remesh can cure.
_DISSOLVE_CATEGORIES = frozenset(
    {"SELF_INTERSECTING_QUAD", "INTERIOR_OVERLAP", "EDGE_CROSSING"}
)


def _ring_edges(verts) -> list[tuple[int, int]]:
    """Undirected edges (low ID first) of a closed vertex ring."""
    n = len(verts)
    pairs = ((verts[k], verts[(k + 1) % n]) for k in range(n))
    return [(a, b) if a < b else (b, a) for a, b in pairs]


def _build_full_edge_map(conn: np.ndarray) -> dict[tuple[int, int], list[int]]:
    """Edge → element-id list for mixed (3 or 4 col) connectivity.

    Every padded-triangle form (``[a,b,c,a]``, ``[a,b,c,c]``, ...) counts as
    a triangle.
    """
    out: dict[tuple[int, int], list[int]] = {}
    for ei in range(conn.shape[0]):
        for key in _ring_edges(element_vertex_ids(conn[ei])):
            out.setdefault(key, []).append(ei)
    return out


def _is_bowtie(poly: np.ndarray) -> bool:
    """True when the quad ``poly`` crosses itself, at any coordinate scale."""
    low = poly.min(axis=0)
    size = float(np.linalg.norm(poly.max(axis=0) - low))
    if size == 0.0:
        return False
    return is_self_intersecting_quad((poly - low) / size, 1e-12)[0]


def _padded(rings) -> np.ndarray:
    """(m, 4) rows for rings of 3 or 4 vertex IDs."""
    rows = [e if len(e) == 4 else (*e, e[0]) for e in rings]
    return np.array(rows, dtype=int).reshape(-1, 4)


def _faults(rings, pts: np.ndarray, tol: float) -> Counter:
    """Violations per category in the mesh that consists of ``rings`` only."""
    from .validation.validator import validate_mesh_elements

    table = _padded(rings)
    used, local = np.unique(table, return_inverse=True)
    mesh = SimpleNamespace(
        connectivity_list=local.reshape(table.shape), points=pts[used, :2], layers=None)
    report = validate_mesh_elements(mesh, tol=tol, forbid_interior_triangles=False)
    return Counter(report.categories())


def _improves(old, new, others: np.ndarray, pts: np.ndarray) -> bool:
    """True when ``new`` elements in place of ``old`` ones remove a violation
    and add none.

    Args:
        old: Vertex IDs per element that goes.
        new: Vertex IDs per element that comes, on vertices of ``old``.
        others: (m, 3 or 4) rows of the rest of the mesh. Only those near
            ``old`` are looked at, because no others can touch ``new``.
        pts: (n_verts, 2+) points.
    """
    xy = pts[:, :2]
    box = xy[[v for ring in old for v in ring]]
    corners = xy[others]
    near = ((corners.min(axis=1) <= box.max(axis=0))
            & (corners.max(axis=1) >= box.min(axis=0))).all(axis=1)
    rest = [e for e in map(element_vertex_ids, others[near]) if len(e) > 2]
    tol = effective_tol(xy, None)
    before = _faults([*rest, *old], pts, tol)
    after = _faults([*rest, *new], pts, tol)
    return after.total() < before.total() and after <= before


def _snap_boundary_midpoints(
    conn: np.ndarray,
    pts: np.ndarray,
    mid_threshold: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Snap degree-2 boundary vertices to the midpoint of their neighbors.

    Args:
        conn: (n_elems, 3 or 4) connectivity.
        pts: (n_verts, 3) points; only [:, :2] gets touched.
        mid_threshold: Only snap vertex IDs >= this value. Pass the
            original vertex count (before midpoint insertion) to limit
            snapping to inserted midpoints. 0 means the count is unknown:
            nothing is snapped, because every boundary vertex, corners
            included, would move.

    Returns:
        (conn, pts) — pts modified in-place; conn unchanged. A snap that
        would turn an element of positive area inside out is not made.
    """
    if mid_threshold <= 0:
        return conn, pts
    edge_map = _build_full_edge_map(conn)

    bv_edges: dict[int, list[tuple[int, int]]] = {}
    for key, lst in edge_map.items():
        if len(lst) != 1:
            continue
        a, b = key
        bv_edges.setdefault(a, []).append(key)
        bv_edges.setdefault(b, []).append(key)

    elems_at: dict[int, set[int]] = {}
    for key, lst in edge_map.items():
        for v in key:
            if v >= mid_threshold:
                elems_at.setdefault(v, set()).update(lst)

    for v, edges in bv_edges.items():
        if v < mid_threshold:
            continue
        if len(edges) != 2:
            continue
        nbrs = [k[0] if k[1] == v else k[1] for k in edges]
        rings = [list(element_vertex_ids(conn[ei])) for ei in elems_at.get(v, ())]
        old = pts[v, :2].copy()
        before = [signed_area_polygon(pts[r, :2]) for r in rings]
        pts[v, :2] = 0.5 * (pts[nbrs[0], :2] + pts[nbrs[1], :2])
        after = [signed_area_polygon(pts[r, :2]) for r in rings]
        if any(x > 0 >= y for x, y in zip(before, after, strict=True)):
            pts[v, :2] = old

    return conn, pts


def _fix_bowties(conn: np.ndarray, pts: np.ndarray) -> tuple[np.ndarray, int]:
    """Reorder self-intersecting quad vertices to a valid CCW arrangement.

    A new order is used only if it shares at least as many edges with other
    elements as the old one, so a reorder never opens a crack, and only if it
    adds no violation: the untangled quad can cover its neighbors.

    Returns (conn, n_fixed).
    """
    try:
        from scipy.spatial import ConvexHull as _ConvexHull
        _have_scipy = True
    except ImportError:
        _have_scipy = False

    edge_map: dict[tuple[int, int], list[int]] | None = None
    n_fixed = 0
    for ei in range(conn.shape[0]):
        verts = list(element_vertex_ids(conn[ei]))
        if len(verts) != 4:
            continue
        poly = pts[verts, :2]
        if not _is_bowtie(poly):
            continue
        if edge_map is None:
            edge_map = _build_full_edge_map(conn)

        candidates: list[list[int]] = [
            [verts[0], verts[1], verts[3], verts[2]],
            [verts[0], verts[2], verts[1], verts[3]],
            [verts[0], verts[3], verts[2], verts[1]],
        ]
        if _have_scipy:
            try:
                ch = _ConvexHull(poly)
                if len(ch.vertices) == 4:
                    candidates.append([verts[i] for i in ch.vertices.tolist()])
            except Exception:
                pass

        def _shared(ring: list[int], ei: int = ei, edge_map=edge_map) -> int:
            """Edges of ``ring`` that another element also has."""
            return sum(
                any(e != ei for e in edge_map.get(k, ())) for k in _ring_edges(ring)
            )

        best: tuple[list[int], tuple[int, float]] | None = None
        for c in candidates:
            sa = signed_area_polygon(pts[c, :2])
            if sa < 0:
                c, sa = c[::-1], -sa
            if sa <= 0 or _is_bowtie(pts[c, :2]):
                continue
            rank = (_shared(c), sa)
            if best is None or rank > best[1]:
                best = (c, rank)

        if (best is not None and best[1][0] >= _shared(verts)
                and _improves([verts], [best[0]], np.delete(conn, ei, axis=0), pts)):
            for key in _ring_edges(verts):
                edge_map[key].remove(ei)
            for key in _ring_edges(best[0]):
                edge_map.setdefault(key, []).append(ei)
            conn[ei] = np.array(best[0], dtype=int)
            n_fixed += 1

    return conn, n_fixed


def _ear_clip(ring: list[int], pts: np.ndarray) -> list[tuple[int, int, int]]:
    """Triangulate a simple polygon via ear-clipping.

    Args:
        ring: Vertex IDs forming the polygon boundary (any winding).
        pts:  (n_verts, 3+) points.

    Returns:
        List of (a, b, c) triangle vertex-ID triples in CCW order. Empty when
        the ring is not a simple polygon, so no triangulation exists.
    """
    ring = list(ring)
    n = len(ring)
    if n < 3:
        return []
    if signed_area_polygon(pts[ring, :2]) < 0:
        ring = ring[::-1]

    def _cross(p0, p1, p2):
        return (p1[0] - p0[0]) * (p2[1] - p0[1]) - (p1[1] - p0[1]) * (p2[0] - p0[0])

    tris: list[tuple[int, int, int]] = []
    while len(ring) > 3:
        cur_n = len(ring)
        for i in range(cur_n):
            ear = (ring[i - 1], ring[i], ring[(i + 1) % cur_n])
            a, v, b = (pts[k, :2] for k in ear)
            if _cross(a, v, b) <= 1e-12 * float((v - a) @ (v - a) + (b - v) @ (b - v)):
                continue
            # Closed test: a vertex on the cut a-b would become a hanging node.
            blocked = any(
                min(_cross(a, v, p), _cross(v, b, p), _cross(b, a, p)) >= 0
                for p in (pts[k, :2] for k in ring if k not in ear)
            )
            if not blocked:
                tris.append(ear)
                ring.pop(i)
                break
        else:
            return []
    tris.append(tuple(ring))  # type: ignore[arg-type]
    return tris


def _merge_tri_pairs_to_quads(
    tris: list[tuple[int, ...]],
    pts: np.ndarray,
) -> list[tuple[int, ...]]:
    """Greedily merge adjacent triangle pairs into CCW non-bowtie quads.

    Each triangle takes the free neighbor that gives the best worst corner.
    """
    edge_map: dict[tuple[int, int], list[int]] = {}
    for i, t in enumerate(tris):
        for key in _ring_edges(t):
            edge_map.setdefault(key, []).append(i)

    used: set[int] = set()
    result: list[tuple[int, ...]] = []

    for i, t in enumerate(tris):
        if i in used:
            continue
        best_pair: tuple[float, int, tuple[int, ...]] | None = None
        for k in range(3):
            a, b, apex = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
            key = (a, b) if a < b else (b, a)
            for j in edge_map.get(key, []):
                if j == i or j in used:
                    continue
                far = [v for v in tris[j] if v not in (a, b)]
                if len(far) != 1 or far[0] == apex:
                    continue
                quad = (apex, a, far[0], b)
                if signed_area_polygon(pts[list(quad), :2]) < 0:
                    quad = quad[::-1]
                poly = pts[list(quad), :2]
                if signed_area_polygon(poly) <= 0 or _is_bowtie(poly):
                    continue
                corner = _min_corner_sine(poly)
                if best_pair is None or corner > best_pair[0]:
                    best_pair = (corner, j, quad)
        if best_pair:
            result.append(best_pair[2])
            used.update((i, best_pair[1]))
        else:
            result.append(t)
    return result


def _min_corner_sine(poly: np.ndarray) -> float:
    """Smallest corner sine of a CCW polygon; negative at a reflex corner."""
    out = np.roll(poly, -1, axis=0) - poly
    back = np.roll(out, 1, axis=0)
    length = np.hypot(out[:, 0], out[:, 1]) * np.hypot(back[:, 0], back[:, 1])
    cross = back[:, 0] * out[:, 1] - back[:, 1] * out[:, 0]
    return float(np.min(cross / np.where(length > 0, length, 1.0)))


def _exterior_ring(rings: list[tuple[int, ...]]) -> list[int]:
    """The one closed loop of edges that bounds a set of elements.

    Args:
        rings: Vertex IDs per element.

    Returns:
        Vertex IDs in order, or an empty list when the exterior edges are not
        exactly one loop that visits each vertex once (a hole, separate parts
        or parts joined at a vertex). Such a set has no single ring to remesh.
    """
    count: dict[tuple[int, int], int] = {}
    for verts in rings:
        for key in _ring_edges(verts):
            count[key] = count.get(key, 0) + 1
    nbrs: dict[int, list[int]] = {}
    n_exterior = 0
    for (a, b), uses in count.items():
        if uses == 1:
            n_exterior += 1
            nbrs.setdefault(a, []).append(b)
            nbrs.setdefault(b, []).append(a)
    if n_exterior < 3 or any(len(v) != 2 for v in nbrs.values()):
        return []
    start = next(iter(nbrs))
    ring, prev, cur = [start], start, nbrs[start][0]
    while cur != start:
        ring.append(cur)
        a, b = nbrs[cur]
        prev, cur = cur, (b if a == prev else a)
    return ring if len(ring) == n_exterior else []


def _covers(
    tris: list[tuple[int, int, int]],
    ring: list[int],
    rings: list[tuple[int, ...]],
    pts: np.ndarray,
) -> bool:
    """True when a remesh covers every element that it replaces.

    Elements that overlap can use an edge twice from the same side. It then
    counts as an inner edge, and the exterior ring cuts away what lies behind
    it: a square with one of its halves in the table has the outline of the
    other half.

    Args:
        tris: The triangulated inside of ``ring``.
        ring: Vertex IDs of the exterior ring.
        rings: Vertex IDs per old element.
        pts: (n_verts, 2+) points.
    """
    xy = pts[:, :2]
    corners = [xy[list(t)] for t in tris]
    size2 = float((np.ptp(xy[[v for e in rings for v in e]], axis=0) ** 2).sum())
    for old in rings:
        for piece in _lobes(xy[list(old)]):
            covered = sum(_common_area(t, piece) for t in corners)
            if covered < abs(signed_area_polygon(piece)) - 1e-9 * size2:
                return False
    # A vertex on the outline that is not in the ring would leave the boundary.
    start = xy[ring]
    along = np.roll(start, -1, axis=0) - start
    for v in {v for e in rings for v in e}.difference(ring):
        t = np.clip(((xy[v] - start) * along).sum(axis=1) / (along**2).sum(axis=1), 0.0, 1.0)
        gap2 = ((start + t[:, None] * along - xy[v]) ** 2).sum(axis=1)
        if gap2.min() <= 1e-18 * size2:
            return False
    return True


def _lobes(poly: np.ndarray) -> list[np.ndarray]:
    """The two triangles that a crossing quad covers; else ``[poly]``."""
    if len(poly) != 4 or not _is_bowtie(poly):
        return [poly]
    for k in (0, 1):  # sides k and k + 2 cross
        a, b, c, d = np.roll(poly, -k, axis=0)
        u, v = b - a, d - c
        whole = u[0] * v[1] - u[1] * v[0]
        if whole != 0:
            f = ((c[0] - a[0]) * v[1] - (c[1] - a[1]) * v[0]) / whole
            g = ((c[0] - a[0]) * u[1] - (c[1] - a[1]) * u[0]) / whole
            if 0 <= f <= 1 and 0 <= g <= 1:
                x = a + f * u
                return [np.array([x, b, c]), np.array([x, d, a])]
    return [poly]


def _remesh_cluster(
    rings: list[tuple[int, ...]],
    pts: np.ndarray,
    domain_edges: set[tuple[int, int]],
) -> list[tuple[int, ...]]:
    """Fresh elements for the area inside a cluster's exterior ring.

    Args:
        rings: Vertex IDs per element of the cluster.
        pts: (n_verts, 2+) points.
        domain_edges: Edges on the domain boundary (used by one element).

    Returns:
        New elements (3 or 4 IDs), or an empty list when the remesh would
        not be an improvement: the ring is not one simple polygon, an element
        would have no area, the old elements cover area or a corner that the
        ring leaves out, or there would be more interior triangles or more
        concave or crossing quads than before.
    """
    ring = _exterior_ring(rings)
    tris = _ear_clip(ring, pts) if ring else []
    if not tris:
        return []
    areas = [signed_area_polygon(pts[list(t), :2]) for t in tris]
    total = abs(signed_area_polygon(pts[ring, :2]))
    if min(areas) <= 0 or abs(sum(areas) - total) > 1e-9 * total:
        return []
    if not _covers(tris, ring, rings, pts):
        return []
    new = _merge_tri_pairs_to_quads(tris, pts)

    def _interior_tris(elems) -> int:
        return sum(
            len(e) == 3 and domain_edges.isdisjoint(_ring_edges(e)) for e in elems
        )

    def _concave(elems) -> int:
        quads = [e for e in elems if len(e) == 4]
        return count_concave_quads(pts, quads) if quads else 0

    if _interior_tris(new) > _interior_tris(rings) or _concave(new) > _concave(rings):
        return []
    return new


def _rows_by_vertex_set(conn: np.ndarray) -> dict[frozenset[int], list[int]]:
    """Vertex set of an element → its rows, in table order."""
    rows: dict[frozenset[int], list[int]] = {}
    for ei in range(conn.shape[0]):
        rows.setdefault(frozenset(element_vertex_ids(conn[ei])), []).append(ei)
    return rows


def _drop_duplicate_elements(conn: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """Drop rows that repeat an element, and wrong orders of its vertices.

    Of the rows on one set of vertices:

    - Rows that go round the same ring, from any start and in either
      direction, are one element. The first one stays.
    - A crossing row goes when another row on its vertices does not cross. Of
      crossing rows alone the first one stays.
    - Four points with one inside the triangle of the others have three simple
      rings, each with another area. The one that the other elements leave room
      for stays (``_fitting_ring``). If they do not decide, all stay, because a
      wrong choice takes area or a corner out of the domain.
    """
    keep = np.ones(conn.shape[0], dtype=bool)
    undecided: list[list[int]] = []
    for rows in _rows_by_vertex_set(conn).values():
        if len(rows) == 1:
            continue
        rings: dict[frozenset, int] = {}
        for ei in rows:
            rings.setdefault(frozenset(_ring_edges(element_vertex_ids(conn[ei]))), ei)
        stay = list(rings.values())
        if len(stay) > 1:
            simple = [ei for ei in stay
                      if not _is_bowtie(pts[list(element_vertex_ids(conn[ei])), :2])]
            stay = simple or stay[:1]
        keep[rows] = False
        keep[stay] = True
        if len(stay) > 1:
            undecided.append(stay)

    for rows in undecided:
        others = keep.copy()
        others[rows] = False
        fit = _fitting_ring([element_vertex_ids(conn[ei]) for ei in rows], conn[others], pts)
        if fit is not None:
            keep[rows] = False
            keep[rows[fit]] = True
    return conn if keep.all() else conn[keep]


def _fitting_ring(
    rings: list[tuple[int, ...]], others: np.ndarray, pts: np.ndarray
) -> int | None:
    """The ring among simple rings on the same four points that fits the mesh.

    One point lies inside the triangle of the other three. Each ring covers that
    triangle except for a notch: the triangle between the inner point and one
    outer edge. A ring fits when the other elements fill its notch exactly and
    reach into no other part, so nothing overlaps and dropping the other rings
    uncovers nothing.

    Args:
        rings: Vertex IDs per ring.
        others: (m, 3 or 4) rows of the rest of the mesh.
        pts: (n_verts, 2+) points.

    Returns:
        Index into ``rings``, or None when no ring fits.
    """
    def _area(ids) -> float:
        return abs(signed_area_polygon(pts[list(ids), :2]))

    four = rings[0]
    inner = max(four, key=lambda v: _area([u for u in four if u != v]))
    outer = [v for v in four if v != inner]
    tol = 1e-9 * _area(outer)
    if tol == 0.0:
        return None

    box, corners = pts[outer, :2], pts[others][:, :, :2]
    near = ((corners.min(axis=1) <= box.max(axis=0))
            & (corners.max(axis=1) >= box.min(axis=0))).all(axis=1)
    polys = [pts[list(e), :2] for e in map(element_vertex_ids, others[near]) if len(e) > 2]
    if any(len(p) == 4 and _is_bowtie(p) for p in polys):
        return None  # what a crossing element covers is not known yet

    filled, empty = {}, {}
    for a, b in _ring_edges(outer):
        notch = pts[[a, b, inner], :2]
        covered = sum(_common_area(notch, p) for p in polys)
        filled[a, b] = abs(covered - _area([a, b, inner])) <= tol
        empty[a, b] = covered <= tol
    fits = []
    for i, ring in enumerate(rings):
        at = ring.index(inner)
        a, b = sorted((ring[at - 1], ring[(at + 1) % 4]))
        if filled[a, b] and all(empty[e] for e in empty if e != (a, b)):
            fits.append(i)
    return fits[0] if len(fits) == 1 else None


def _common_area(triangle: np.ndarray, poly: np.ndarray) -> float:
    """Area that a triangle shares with a simple polygon, by clipping."""
    if signed_area_polygon(triangle) < 0:
        triangle = triangle[::-1]
    for k in range(3):
        a, b = triangle[k - 1], triangle[k]
        side = (b[0] - a[0]) * (poly[:, 1] - a[1]) - (b[1] - a[1]) * (poly[:, 0] - a[0])
        kept = []
        for m in range(len(poly)):
            p, q, dp, dq = poly[m - 1], poly[m], side[m - 1], side[m]
            if (dp < 0 < dq) or (dq < 0 < dp):
                kept.append(p + dp / (dp - dq) * (q - p))
            if dq >= 0:
                kept.append(q)
        if len(kept) < 3:
            return 0.0
        poly = np.array(kept)
    return abs(signed_area_polygon(poly))


def _violation_clusters(conn: np.ndarray, pts: np.ndarray) -> list[list[int]]:
    """Element ids that cross or overlap, grouped by shared edge or violation."""
    from chilmesh import CHILmesh

    from .validation.validator import validate_mesh_elements

    # The constructor also turns clockwise rows of ``conn`` counter-clockwise.
    snap = CHILmesh(connectivity=conn, points=pts, grid_name="_repair",
                    compute_layers=False)
    linked: dict[int, set[int]] = {}
    report = validate_mesh_elements(snap, forbid_interior_triangles=False)
    for viol in report.violations:
        if viol.category in _DISSOLVE_CATEGORIES:
            for eid in viol.element_ids:
                linked.setdefault(int(eid), set()).update(map(int, viol.element_ids))
    if not linked:
        return []
    for elems in _build_full_edge_map(conn).values():
        bad = [e for e in elems if e in linked]
        for e in bad:
            linked[e].update(bad)

    clusters: list[list[int]] = []
    visited: set[int] = set()
    for start in sorted(linked):
        if start in visited:
            continue
        cluster, queue = [], [start]
        visited.add(start)
        while queue:
            cur = queue.pop()
            cluster.append(cur)
            fresh = linked[cur] - visited
            visited |= fresh
            queue.extend(sorted(fresh))
        clusters.append(sorted(cluster))
    return clusters


def _dissolve_violation_clusters(
    conn: np.ndarray,
    pts: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Dissolve + ear-clip + merge clusters of validator-flagged elements.

    A cluster is a connected component of elements with
    SELF_INTERSECTING_QUAD, INTERIOR_OVERLAP or EDGE_CROSSING violations.
    Each cluster's exterior boundary ring is re-triangulated and merged back
    to quads. A cluster whose remesh would not be an improvement stays as it
    is (see ``_remesh_cluster`` and ``_improves``). So does one that holds an
    element whose vertices have more than one row left: which of them is right
    is not known, and a remesh around the wrong one loses a corner.
    """
    clusters = _violation_clusters(conn, pts)
    if not clusters:
        return conn, pts

    domain_edges = {k for k, v in _build_full_edge_map(conn).items() if len(v) == 1}
    twins = {ei for rows in _rows_by_vertex_set(conn).values() if len(rows) > 1 for ei in rows}
    keep = np.ones(conn.shape[0], dtype=bool)
    new_rows: list[tuple[int, ...]] = []
    wide = conn if conn.shape[1] == 4 else np.column_stack([conn, conn[:, 0]])
    for cluster in clusters:
        if not twins.isdisjoint(cluster):
            continue
        rings = [element_vertex_ids(conn[ei]) for ei in cluster]
        new = _remesh_cluster(rings, pts, domain_edges)
        if not new:
            continue
        keep[cluster] = False
        if _improves(rings, new, np.vstack([wide[keep], _padded(new_rows)]), pts):
            new_rows.extend(new)
        else:
            keep[cluster] = True
    if not new_rows:
        return conn, pts
    return np.vstack([wide[keep], _padded(new_rows)]), pts


def repair_mesh(
    conn: np.ndarray,
    pts: np.ndarray,
    mid_threshold: int = 0,
) -> tuple[np.ndarray, np.ndarray]:
    """Apply all three repair passes in order.

    Args:
        conn: (n_elems, 3 or 4) connectivity. A triangle in a 4-column row
            repeats one of its vertices.
        pts:  (n_verts, 3) points.
        mid_threshold: Vertex index below which midpoint snapping is
            skipped. Pass the original vertex count (before
            ``_insert_boundary_tri_midpoint``) to restrict snapping to
            inserted midpoints. The default 0 means unknown and snaps
            nothing.

    Returns:
        (conn, pts) — repaired copies, not the originals. ``pts`` keeps every
        row, so vertex IDs stay valid; a vertex inside a remeshed cluster can
        end up unused.
    """
    conn = conn.copy()
    pts = pts.copy()
    conn, pts = _snap_boundary_midpoints(conn, pts, mid_threshold=mid_threshold)
    # First, because the twin of a crossing quad would lie under its new order.
    conn = _drop_duplicate_elements(conn, pts)
    conn, _ = _fix_bowties(conn, pts)
    conn, pts = _dissolve_violation_clusters(conn, pts)
    return conn, pts


def repair_chilmesh(mesh: "CHILmesh") -> "CHILmesh":
    """Convenience wrapper: apply ``repair_mesh`` to a CHILmesh.

    No boundary vertex is moved: a CHILmesh does not record which of its
    boundary vertices were inserted. To snap inserted midpoints, call
    ``repair_mesh`` with ``mid_threshold``.

    Returns a new CHILmesh with the same grid_name and recomputed layers.
    Vertices that the repair took out of use are removed.
    """
    from chilmesh import CHILmesh

    from .remove_unused import remove_unused_vertices

    conn_in = np.asarray(mesh.connectivity_list, dtype=int)
    conn, pts = repair_mesh(conn_in, np.asarray(mesh.points, dtype=float))
    out = CHILmesh(
        connectivity=conn,
        points=pts,
        grid_name=mesh.grid_name,
        compute_layers=True,
    )
    used = np.unique(conn)
    dropped = used.size < np.unique(conn_in).size
    if dropped:
        out = remove_unused_vertices(out)
    # The constructor starts without the open and land boundary node lists.
    # A vertex on the domain boundary always survives; one named by an
    # internal segment may not.
    for seg in getattr(mesh, "boundary_segments", None) or []:
        nodes = np.asarray(seg["nodes"], dtype=int)
        if dropped and not np.isin(nodes, used).all():
            warnings.warn(
                "repair_chilmesh removed a vertex of a boundary segment; "
                "the segment is dropped", UserWarning, stacklevel=2)
            continue
        ids = np.searchsorted(used, nodes) if dropped else nodes.copy()
        out.boundary_segments.append({**seg, "nodes": ids})
    out.boundaries_present = getattr(mesh, "boundaries_present", False)
    return out
