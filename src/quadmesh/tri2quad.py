"""Tri-to-quad routine.

Pairs adjacent triangles into quadrilaterals. The pairing is computed by a
**global triangle-adjacency matching biased to saturate interior triangles**:
every triangle whose three edges are all interior (a "interior triangle") is
guaranteed to be matched, so it is merged into a quad rather than left behind.
Because an odd triangle count forces at least one unmatched triangle, the bias
steers that residue onto the domain boundary, where a leftover triangle is
acceptable.

This guarantees **zero interior residual triangles** after matching (verified
across the canonical fixtures). Only adjacent tri *pairs* are merged — no new
points are inserted — so the matched output is conforming by construction.

The leftover boundary triangles are then eliminated by ``_remove_boundary_tris``
(a port of the MATLAB QuADMESH+ ``removeTrianglesFun`` on-mesh-boundary path:
edge removal for single-boundary-edge tris, truncation otherwise), making the
final result **quad-pure** by default. Pass ``remove_boundary_tris=False`` to
keep the quad-*dominant* matched output (padded boundary tris).
"""

from __future__ import annotations

import heapq
import warnings
from collections import deque
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from chilmesh import CHILmesh

from ._rows import quad_row_mask
from ._walk_tris import close_interior_tris
from .convexify import convexify_arrays, warn_remaining
from .depth import carry_depth


def _tri_edges(tri) -> List[Tuple[int, int]]:
    a, b, c = int(tri[0]), int(tri[1]), int(tri[2])
    return [tuple(sorted(e)) for e in ((a, b), (b, c), (c, a))]


def _boundary_edge_set(tris: np.ndarray) -> Set[Tuple[int, int]]:
    """Edges incident to exactly one triangle = domain boundary edges."""
    count: Dict[Tuple[int, int], int] = {}
    for tri in tris:
        for e in _tri_edges(tri):
            count[e] = count.get(e, 0) + 1
    return {e for e, c in count.items() if c == 1}


def _segments_cross(a, b, c, d) -> bool:
    """True iff open segments ab and cd properly intersect (strict crossing)."""
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    d1, d2 = cross(c, d, a), cross(c, d, b)
    d3, d4 = cross(a, b, c), cross(a, b, d)
    return (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0)


def _quad_quality(p: np.ndarray) -> float:
    """Min-angle quad shape quality in [0, 1] (1 = square). ``p`` is (4, 2)."""
    worst = 0.0
    for i in range(4):
        a = p[(i - 1) % 4] - p[i]
        b = p[(i + 1) % 4] - p[i]
        na, nb = float(np.hypot(*a)), float(np.hypot(*b))
        if na < 1e-12 or nb < 1e-12:
            return 0.0
        cos = float(np.clip(np.dot(a, b) / (na * nb), -1.0, 1.0))
        worst = max(worst, abs(np.degrees(np.arccos(cos)) - 90.0))
    return max(0.0, 1.0 - worst / 90.0)


def _pair_quad_quality(tris: np.ndarray, P: np.ndarray, i: int, j: int) -> float:
    """Shape quality of the quad formed by merging adjacent tris ``i`` and ``j``."""
    si = {int(v) for v in tris[i]}
    sj = {int(v) for v in tris[j]}
    sh = si & sj
    if len(sh) != 2:
        return 0.0
    a, b = tuple(sh)
    o1 = next(int(v) for v in tris[i] if int(v) not in sh)
    o2 = next(int(v) for v in tris[j] if int(v) not in sh)
    return _quad_quality(P[[o1, a, o2, b]])


def _quad_ok(p: np.ndarray) -> bool:
    """Quad ``p`` (4, 2) is simple (no bowtie), CCW, and non-degenerate."""
    if _segments_cross(p[0], p[1], p[2], p[3]):
        return False
    if _segments_cross(p[1], p[2], p[3], p[0]):
        return False
    p = p - p[0]  # absolute coordinates lose the digits of a tiny quad
    area2 = float(
        np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1])
    )
    return area2 > 1e-12


def _match_tris_to_quads(
    tris: np.ndarray,
    points: np.ndarray,
    prio_arr: Optional[np.ndarray] = None,
    quality_aware: bool = False,
    seed_pairs: Optional[List[Tuple[int, int]]] = None,
    forbidden_edges: Optional[Set[Tuple[int, int]]] = None,
) -> Tuple[List[Tuple[int, int, int, int]], List[int]]:
    """Pair adjacent triangles into quads, saturating interior triangles.

    Args:
        tris: ``(N, 3)`` triangle connectivity.
        points: ``(M, >=2)`` coordinates (for CCW orientation of quads).
        prio_arr: optional ``(N,)`` int priority per triangle (lower = matched
            first). ``None`` → interior-first (0 if interior else 1). The
            ``method="layered"`` path passes a layer-ordered priority
            (``_layer_priority``: innermost layer first, IE before OE).
            Whatever the priority, the augmenting-path fixup still guarantees
            **zero interior residual triangles**.
        forbidden_edges: optional set of ``(min, max)`` vertex-pair tuples that
            must NOT be used as a merge diagonal. These are the layer **flagged
            edges** (thesis p39: an interior edge whose both endpoints are inner
            vertices) — the seam where a self-folding layer's two strips border
            each other. The two triangles sharing such an edge are made
            non-adjacent here so the matcher never merges across the fold
            (QuADMesh #31, thesis Figure 4.1).
        seed_pairs: optional list of ``(i, j)`` global tri indices to pre-match
            before the greedy pass. The structured every-other-edge sweep
            (``_sweep_pairs``, thesis ``identifyEdgesFun_v2``) supplies
            layer-aligned pairs here so the quads follow the layer strips
            (square-ish, fewer slivers) instead of arbitrary greedy adjacency.
            Invalid seeds (already used, or not edge-adjacent) are skipped; the
            greedy pass + augmenting fixup still cover the residue and guarantee
            **zero interior residual triangles**.

    Returns:
        ``(quads, leftover_idx)`` — list of CCW 4-tuples and the indices of
        triangles left unmatched (guaranteed to be boundary triangles unless
        the adjacency graph cannot saturate the interior set).
    """
    n = len(tris)
    bset = _boundary_edge_set(tris)
    P = points[:, :2]

    # Triangle adjacency: two tris adjacent iff they share an edge.
    edge_to_tris: Dict[Tuple[int, int], List[int]] = {}
    for i, tri in enumerate(tris):
        for e in _tri_edges(tri):
            edge_to_tris.setdefault(e, []).append(i)
    adj: List[Set[int]] = [set() for _ in range(n)]
    for e, lst in edge_to_tris.items():
        if len(lst) != 2:
            continue
        if forbidden_edges and e in forbidden_edges:
            continue  # fold-seam (flagged) edge — strips stay invisible (#31)
        a, b = lst
        adj[a].add(b)
        adj[b].add(a)

    interior: Set[int] = {
        i for i, tri in enumerate(tris)
        if not any(e in bset for e in _tri_edges(tri))
    }

    matched: Dict[int, int] = {}
    used: Set[int] = set()

    if prio_arr is None:
        prio_arr = np.fromiter(
            (0 if i in interior else 1 for i in range(n)), dtype=int, count=n
        )

    def prio(i: int) -> int:
        return int(prio_arr[i])

    # Pre-match the structured-sweep pairs (layer-aligned) before greedy. Only
    # accept edge-adjacent, currently-free pairs; the rest of the mesh is then
    # filled greedily and the augmenting fixup guarantees zero interior residue.
    if seed_pairs:
        for a, b in seed_pairs:
            a, b = int(a), int(b)
            if a in used or b in used or b not in adj[a]:
                continue
            matched[a] = b
            matched[b] = a
            used.add(a)
            used.add(b)

    def rematch(w: int, prev: Dict[int, Optional[int]]) -> None:
        """Match ``w`` with the triangle before it, and so on back to the start."""
        while w is not None:
            u = prev[w]
            matched[w] = u
            matched[u] = w
            used.update((w, u))
            w = prev[u]

    def augment(start: int, swap: bool) -> bool:
        """Match the free interior triangle ``start`` by rerouting matches.

        An alternating path to another free triangle matches both ends. If
        there is none (always so for the last one of an odd number) and
        ``swap`` is set, a path to the nearest matched boundary triangle
        leaves that one free instead."""
        prev: Dict[int, Optional[int]] = {start: None}
        queue = deque([start])
        spare = None  # boundary triangle that gives up its partner
        while queue:
            u = queue.popleft()
            for w in adj[u]:
                if w in prev:
                    continue
                if w not in used:  # free vertex → augment along path
                    prev[w] = u
                    rematch(w, prev)
                    return True
                partner = matched.get(w)
                if partner is not None and partner not in prev:
                    prev[w] = u
                    prev[partner] = w
                    queue.append(partner)
                    if swap and spare is None and partner not in interior:
                        spare = partner
        if spare is None:
            return False
        del matched[spare]
        used.discard(spare)
        rematch(prev[spare], prev)
        return True

    # Greedy match, interior triangles first, most-constrained (fewest free
    # neighbors) first, via a lazy heap. Near-linear: each match only updates
    # the matched pair's neighbors, avoiding an O(n^2) full rescan per pick.
    free_deg = [sum(1 for j in adj[i] if j not in used) for i in range(n)]
    heap: List[Tuple[int, int, int]] = [
        (prio(i), free_deg[i], i) for i in range(n) if i not in used
    ]
    heapq.heapify(heap)

    while heap:
        _, d, i = heapq.heappop(heap)
        if i in used:
            continue
        if d != free_deg[i]:  # stale entry → reinsert at current degree
            heapq.heappush(heap, (prio(i), free_deg[i], i))
            continue
        cand = [j for j in adj[i] if j not in used]
        if not cand:
            continue
        if quality_aware:
            # Ch4 T2 refinement: among same-priority partners, pick the one that
            # forms the best-shaped quad (then most-constrained).
            j = min(cand, key=lambda y: (prio(y), -_pair_quad_quality(tris, P, i, y), free_deg[y]))
        else:
            j = min(cand, key=lambda y: (prio(y), free_deg[y]))
        matched[i] = j
        matched[j] = i
        used.add(i)
        used.add(j)
        # Matching i,j removes them as free neighbors of their own neighbors.
        for x in (i, j):
            for nb in adj[x]:
                if nb not in used:
                    free_deg[nb] -= 1
                    heapq.heappush(heap, (prio(nb), free_deg[nb], nb))

    # Fixup: any interior triangle still unmatched → reroute via augmenting path.
    # The swap comes last: a free triangle can still be the end of a later path.
    for swap in (False, True):
        for i in list(interior):
            if i not in used:
                augment(i, swap)

    quads: List[Tuple[int, int, int, int]] = []
    seen: Set[Tuple[int, int]] = set()
    P = points[:, :2]
    for i, j in matched.items():
        key = (min(i, j), max(i, j))
        if key in seen:
            continue
        seen.add(key)
        shared = set(int(v) for v in tris[i]) & set(int(v) for v in tris[j])
        if len(shared) != 2:
            continue
        a, b = tuple(shared)
        o1 = next(int(v) for v in tris[i] if int(v) not in shared)
        o2 = next(int(v) for v in tris[j] if int(v) not in shared)
        quad = [o1, a, o2, b]
        p = P[quad] - P[o1]  # relative, else a tiny quad loses its digits
        area2 = np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1])
        if area2 < 0:
            quad = [o1, b, o2, a]
        quads.append(tuple(quad))

    leftover = [i for i in range(n) if i not in used]
    return quads, leftover


def _remove_boundary_tris(
    quads: List[Tuple[int, int, int, int]],
    leftover_idx: List[int],
    tris: np.ndarray,
    points: np.ndarray,
    bset: Set[Tuple[int, int]],
    can_remove_edges: bool,
    minimize_boundary_change: bool = False,
) -> Tuple[List[Tuple[int, int, int, int]], np.ndarray, List[int]]:
    """Eliminate leftover boundary triangles so the output is quad-pure.

    Port of MATLAB ``removeTrianglesFun`` for the on-mesh-boundary case — the
    only case interior-saturating matching can leave (every leftover tri has
    >=1 domain-boundary edge). Routing per leftover tri:

    * ``n_bdy == 1`` and ``can_remove_edges`` → **edge removal** (squeeze):
      collapse the boundary edge by merging its two verts to their midpoint.
      The tri's two interior edges fuse, so the quads flanking them share an
      edge and the tri vanishes. Conforming by construction.
    * otherwise (``n_bdy >= 2``, or ``n_bdy == 1`` with ``can_remove_edges``
      False) → **drop** the tri (MATLAB ``edgeInsertion`` case-3 truncation).

    A squeeze is skipped (the tri dropped instead) if merging would collapse a
    quad — i.e. some quad already contains both edge endpoints.

    **Interior** leftover tris (no boundary edge, ``n_bdy == 0``) are NEVER
    dropped — dropping one leaves a hole. They are returned as ``kept`` for the
    caller to emit as padded tris. The matching path never produces interior
    leftovers (interior-saturating), so it stays quad-pure; the partial faithful
    sweep does, so this keeps its output hole-free (quad-dominant).

    Returns ``(quads, points, kept)`` — ``kept`` = indices of interior leftover
    tris to emit (empty for the matching path).
    """
    if not leftover_idx:
        return quads, points, []

    quad_arr = (
        np.asarray(quads, dtype=int).reshape(-1, 4)
        if quads
        else np.empty((0, 4), dtype=int)
    )
    pts = points.copy()

    inc: Dict[int, List[Tuple[int, int]]] = {}
    for r in range(quad_arr.shape[0]):
        for c in range(4):
            inc.setdefault(int(quad_arr[r, c]), []).append((r, c))

    parent: Dict[int, int] = {}

    def find(v: int) -> int:
        while v in parent:
            v = parent[v]
        return v

    # Priority ladder for clearing a remaining BOUNDARY tri (least alteration of
    # the ORIGINAL boundary vertices first):
    #   T1 edge-swap / vertex-duplication with a vtx-adjacent remaining tri ->
    #      quad (0 vert alteration, no shrink). Preferred (thesis Fig 3.2/3.3).
    #      M3 TODO: needs an interior-edge flip + neighbour rewire — not yet safe.
    #   T2 edge insertion / add boundary point for an IE_L tri (0 original-vert
    #      alteration, adds resolution). M3 TODO (degenerate for n_bdy==1 alone).
    #   T3 drop: tri removed, original boundary verts a,b untouched (interior
    #      apex joins the boundary). 0 original-vert alteration; mild shrink.
    #   T4 edge collapse / squeeze: faithful edgeRemoval but MOVES+deletes the 2
    #      original boundary verts. Last resort.
    # minimize_boundary_change=True selects T3 (drop) over T4 (squeeze).
    kept: List[int] = []
    for ti in leftover_idx:
        tri = tris[ti]
        bdy = [e for e in _tri_edges(tri) if e in bset]
        if len(bdy) == 0:
            kept.append(ti)  # interior tri — emit, never drop (would hole)
            continue
        if minimize_boundary_change:
            # T3': emit the residual boundary tri unchanged — preserves ALL
            # original boundary verts (and area; no orphaned corners). Output is
            # quad-dominant (boundary tris allowed by the thesis), not quad-pure.
            kept.append(ti)
            continue
        if len(bdy) >= 2:
            continue  # drop (boundary truncation, n_bdy>=2)
        # T024 (CR-4): prefer drop (T3) over squeeze (T4); squeeze only when
        # can_remove_edges=True AND the squeeze is valid. Edge-insertion path
        # (T2) is handled upstream by route_leftover_tri in faithful sweep.
        if not can_remove_edges:
            continue  # drop — no squeeze allowed
        va, vb = (find(bdy[0][0]), find(bdy[0][1]))
        if va == vb:
            continue

        # Moving va to the edge midpoint and rewriting vb->va affects every
        # quad incident to either vert. Reject the squeeze (drop the tri) if it
        # would collapse, flip, or self-intersect (bowtie) any of them.
        new_va = 0.5 * (pts[va] + pts[vb])
        affected = {r for r, _ in inc.get(va, ())} | {r for r, _ in inc.get(vb, ())}
        ok = True
        for r in affected:
            row = [va if int(v) == vb else int(v) for v in quad_arr[r]]
            if len(set(row)) != 4:
                ok = False
                break
            poly = np.array(
                [new_va[:2] if v == va else pts[v][:2] for v in row], dtype=float
            )
            if not _quad_ok(poly):
                ok = False
                break
        if not ok:
            continue  # unsafe squeeze -> drop tri instead

        pts[va] = new_va
        parent[vb] = va
        for (r, c) in inc.get(vb, ()):
            quad_arr[r, c] = va
            inc.setdefault(va, []).append((r, c))
        inc[vb] = []

    return [tuple(int(v) for v in row) for row in quad_arr], pts, kept


def _edge_swap_tri_pairs(
    quads: List[Tuple[int, int, int, int]],
    tris: np.ndarray,
    points: np.ndarray,
) -> Tuple[List[Tuple[int, int, int, int]], np.ndarray]:
    """Edge-swap residual tri pairs into quads (thesis Fig 3.2).

    Two residual tris sharing one vertex ``s`` with exactly **one quad between
    them** (a tri-quad-tri fan ``s,a,b,c,d,e``) are recombined by swapping the
    two interior edges ``{s-b, s-d}`` for ``{s-c}`` → two quads ``(s,a,b,c)`` and
    ``(s,c,d,e)``. **No vertex is added, moved, or dropped** — so every boundary
    vertex is preserved, unlike squeeze. Each candidate swap is applied only if
    both resulting quads are valid (``_quad_ok``).

    Selection is **most-constrained-first**: each swap consumes its two tris *and*
    the shared quad, so two candidate swaps that share a quad conflict. Picking
    the swap whose tris/quad have the fewest alternative candidates first avoids a
    greedy pick blocking a second feasible swap (e.g. 4 tris around 2 quads → 2
    swaps, not 1). Iterates to a fixpoint.
    """
    P = points[:, :2]
    elems: List[List[int]] = [list(q) for q in quads] + [
        [int(v) for v in t] for t in np.asarray(tris).reshape(-1, 3)
    ]

    def ccw(qd: List[int]) -> List[int]:
        p = P[qd] - P[qd[0]]  # relative, else a tiny quad loses its digits
        area2 = float(
            np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1])
        )
        return qd if area2 > 0 else qd[::-1]

    def candidates() -> List[Tuple[int, int, int, List[int], List[int]]]:
        v2e: Dict[int, Set[int]] = {}
        for ei, e in enumerate(elems):
            for v in set(e):
                v2e.setdefault(v, set()).add(ei)
        out: List[Tuple[int, int, int, List[int], List[int]]] = []
        seen: Set[Tuple[int, int, int]] = set()
        for ei, e in enumerate(elems):
            if len(set(e)) != 3:
                continue
            for s in set(e):
                fan = v2e[s]
                tri_f = [k for k in fan if len(set(elems[k])) == 3]
                quad_f = [k for k in fan if len(set(elems[k])) == 4]
                if len(tri_f) != 2 or len(quad_f) != 1 or ei not in tri_f:
                    continue
                t2 = tri_f[0] if tri_f[1] == ei else tri_f[1]
                q = quad_f[0]
                key = (min(ei, t2), max(ei, t2), q)
                if key in seen:
                    continue
                seen.add(key)
                T1, T2, Q = set(elems[ei]), set(elems[t2]), set(elems[q])
                b, d = (T1 & Q) - {s}, (T2 & Q) - {s}
                c = Q - {s} - b - d
                a, e2 = T1 - {s} - b, T2 - {s} - d
                if not (len(a) == len(b) == len(c) == len(d) == len(e2) == 1):
                    continue
                av, bv, cv, dv, ev = a.pop(), b.pop(), c.pop(), d.pop(), e2.pop()
                q1, q2 = ccw([s, av, bv, cv]), ccw([s, cv, dv, ev])
                if _quad_ok(P[q1]) and _quad_ok(P[q2]):
                    out.append((ei, t2, q, q1, q2))
        return out

    changed = True
    while changed:
        changed = False
        cands = candidates()
        if not cands:
            break
        tri_use: Dict[int, int] = {}
        quad_use: Dict[int, int] = {}
        for i, j, q, _, _ in cands:
            tri_use[i] = tri_use.get(i, 0) + 1
            tri_use[j] = tri_use.get(j, 0) + 1
            quad_use[q] = quad_use.get(q, 0) + 1
        cands.sort(key=lambda c: tri_use[c[0]] + tri_use[c[1]] + quad_use[c[2]])
        used: Set[int] = set()
        consumed: Set[int] = set()
        new_elems: List[List[int]] = []
        for i, j, q, q1, q2 in cands:
            if i in used or j in used or q in used:
                continue
            used |= {i, j, q}
            consumed |= {i, j, q}
            new_elems += [q1, q2]
            changed = True
        if changed:
            elems = [e for k, e in enumerate(elems) if k not in consumed] + new_elems

    quads_out = [tuple(int(v) for v in e) for e in elems if len(set(e)) == 4]
    tri_rows = [e for e in elems if len(set(e)) == 3]
    tris_out = (
        np.asarray(tri_rows, dtype=int).reshape(-1, 3)
        if tri_rows
        else np.empty((0, 3), dtype=int)
    )
    return quads_out, tris_out


def _ordered_loop(perimeter: List[Tuple[int, int]]) -> Optional[List[int]]:
    """Walk perimeter edges into an ordered vertex loop. ``None`` if not a cycle."""
    adj: Dict[int, List[int]] = {}
    for u, v in perimeter:
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)
    if any(len(a) != 2 for a in adj.values()):
        return None
    start = perimeter[0][0]
    loop = [start]
    prev, cur = None, start
    while True:
        nxts = [w for w in adj[cur] if w != prev]
        if not nxts:
            return None
        nxt = nxts[0]
        if nxt == start:
            break
        loop.append(nxt)
        prev, cur = cur, nxt
        if len(loop) > len(perimeter) + 1:
            return None
    return loop


def _point_insert_tri_pairs(
    quads: List[Tuple[int, int, int, int]],
    tris: np.ndarray,
    points: np.ndarray,
    kept=None,
) -> Tuple[List[Tuple[int, int, int, int]], np.ndarray, np.ndarray]:
    """Clear lone residual tris by point insertion (thesis edge insertion).

    A lone boundary tri cannot become a single quad without a degenerate
    (colinear) vertex. Instead, pair it with an edge-adjacent quad: the union is
    a pentagon. An odd polygon has no all-quad cover, so the tri's
    domain-boundary edge is split at its midpoint ``m`` (boundary shape
    unchanged) and an interior point ``p`` is added: the hexagon becomes
    **three quads** ``(m,L1,L2,p)``, ``(L2,L3,L4,p)``, ``(L4,L5,m,p)``.

    Adds two points per insertion and **preserves every original vertex**.
    Local: only the tri + its neighbour quad change; the rest of the pentagon
    perimeter is unchanged and the split edge is on the domain boundary ->
    conforming, no hole. Applied only if all three quads are valid
    (``_quad_ok``) and min quality >= 0.1; a tri with no domain-boundary edge
    is left as is. Iterates to a fixpoint.

    ``kept``: triangles beside ``tris`` and ``quads`` that stay as they are.

    Returns ``(quads, remaining_tris, points)`` with new points appended to
    ``points``.
    """
    pts = points.copy()
    elems: List[List[int]] = [list(q) for q in quads] + [
        [int(v) for v in t] for t in np.asarray(tris).reshape(-1, 3)
    ]

    def ccw(qd: List[int], P: np.ndarray) -> List[int]:
        p = P[qd] - P[qd[0]]  # relative, else a tiny quad loses its digits
        area2 = float(
            np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1])
        )
        return qd if area2 > 0 else qd[::-1]

    # Edges of the triangles that stay: an element is on their other side.
    kept_edges = set() if kept is None else {
        tuple(sorted((t[i - 1], t[i]))) for t in np.asarray(kept).tolist() for i in range(3)}
    changed = True
    while changed:
        changed = False
        edge2elem: Dict[Tuple[int, int], List[int]] = {}
        for ei, e in enumerate(elems):
            n = len(e)
            for i in range(n):
                edge2elem.setdefault(
                    tuple(sorted((e[i], e[(i + 1) % n]))), []
                ).append(ei)
        consumed: Set[int] = set()
        new_elems: List[List[int]] = []
        new_pts: List[np.ndarray] = []
        for ti, e in enumerate(elems):
            if ti in consumed or len(set(e)) != 3:
                continue
            for i in range(3):
                edge = tuple(sorted((e[i], e[(i + 1) % 3])))
                nbrs = [
                    x
                    for x in edge2elem[edge]
                    if x != ti and x not in consumed and len(set(elems[x])) == 4
                ]
                if not nbrs:
                    continue
                q = nbrs[0]
                perim: List[Tuple[int, int]] = []
                cnt: Dict[Tuple[int, int], int] = {}
                for el in (elems[ti], elems[q]):
                    n = len(el)
                    for k in range(n):
                        ed = tuple(sorted((el[k], el[(k + 1) % n])))
                        cnt[ed] = cnt.get(ed, 0) + 1
                perim = [ed for ed, c in cnt.items() if c == 1]
                loop = _ordered_loop(perim)
                if loop is None or len(loop) != 5:
                    continue
                # A pentagon has an odd number of sides, so no set of quads
                # covers it (4 * n_quads = 2 * interior + boundary edges).
                # Split one domain-boundary edge of the tri at its midpoint
                # ``m`` (the boundary shape is unchanged): the hexagon
                # (m, L1..L5) plus an interior point ``p`` gives three quads
                # (m, L1, L2, p), (L2, L3, L4, p), (L4, L5, m, p). ``m`` sits
                # where ``p`` splits its straight angle. No domain-boundary
                # edge on the tri -> no conforming cover; the tri stays.
                bdy = []
                for k in range(3):
                    a_, b_ = e[k], e[(k + 1) % 3]
                    ab = tuple(sorted((a_, b_)))
                    if len(edge2elem[ab]) == 1 and ab not in kept_edges:
                        bdy.append((a_, b_))
                if not bdy:
                    continue
                LP5 = pts[loop][:, :2]
                zc = float(pts[loop][:, 2].mean()) if pts.shape[1] > 2 else 0.0
                pt = pts.shape[0]  # temp id of the interior point in `tmp`
                mt = pts.shape[0] + 1  # temp id of the boundary midpoint
                centroid5 = LP5.mean(axis=0)
                diag = float(np.linalg.norm(LP5.max(axis=0) - LP5.min(axis=0)))

                def _scan(cands, hexa, mxy):
                    bq, bsel = -1.0, None
                    for pxy in cands:
                        tmp = np.vstack([pts[:, :2], pxy.reshape(1, -1), mxy.reshape(1, -1)])
                        raw = [[hexa[0], hexa[1], hexa[2], pt],
                               [hexa[2], hexa[3], hexa[4], pt],
                               [hexa[4], hexa[5], hexa[0], pt]]
                        qs = [ccw(qq, tmp) for qq in raw]
                        # ``p`` outside a concave outline turns one quad over,
                        # and it then overlaps the others.
                        same_way = len({qq is rr for qq, rr in zip(qs, raw, strict=True)}) == 1
                        if same_way and all(_quad_ok(tmp[qq]) for qq in qs):
                            mq = min(_quad_quality(tmp[qq]) for qq in qs)
                            if mq > bq:
                                bq, bsel = mq, (pxy, [list(qq) for qq in qs])
                    return bq, bsel

                best_q, best, best_m = -1.0, None, None
                for a_, b_ in bdy:
                    ia, ib = loop.index(a_), loop.index(b_)
                    # Insert m between a_ and b_ in loop order; rotate to m.
                    if (ia + 1) % 5 == ib:
                        hexa = [mt] + loop[ib:] + loop[:ib]
                    else:
                        hexa = [mt] + loop[ia:] + loop[:ia]
                    mxy = 0.5 * (pts[a_, :2] + pts[b_, :2])
                    HP = np.vstack([mxy, pts[hexa[1:]][:, :2]])
                    cen = HP.mean(axis=0)
                    cands = [cen, 0.5 * (cen + mxy), centroid5]
                    xs = np.linspace(HP[:, 0].min(), HP[:, 0].max(), 6)[1:-1]
                    ys = np.linspace(HP[:, 1].min(), HP[:, 1].max(), 6)[1:-1]
                    cands += [np.array([x, y]) for x in xs for y in ys]
                    for k in range(6):
                        em = 0.5 * (HP[k] + HP[(k + 1) % 6])
                        inward = cen - em
                        nrm = float(np.linalg.norm(inward))
                        if nrm > 1e-12:
                            cands += [em + t * diag * inward / nrm for t in (0.1, 0.2, 0.3)]
                    bq, bsel = _scan(cands, hexa, mxy)
                    if bsel is not None and bq > best_q:
                        best_q, best, best_m = bq, bsel, (mxy, a_, b_)
                if best is None or best_q < 0.1:
                    continue  # no acceptable placement -> leave tri (rare)
                pxy, qls = best
                mxy, a_, b_ = best_m
                pid = pts.shape[0] + len(new_pts)
                new_pts.append(np.array([pxy[0], pxy[1], zc])[: pts.shape[1]])
                mid = pts.shape[0] + len(new_pts)
                zm = 0.5 * (pts[a_, 2] + pts[b_, 2]) if pts.shape[1] > 2 else 0.0
                new_pts.append(np.array([mxy[0], mxy[1], zm])[: pts.shape[1]])
                for ql in qls:
                    new_elems.append([pid if v == pt else (mid if v == mt else v) for v in ql])
                consumed |= {ti, q}
                changed = True
                break
        if changed:
            if new_pts:
                pts = np.vstack([pts, *[p.reshape(1, -1) for p in new_pts]])
            elems = [e for k, e in enumerate(elems) if k not in consumed] + new_elems

    quads_out = [tuple(int(v) for v in e) for e in elems if len(set(e)) == 4]
    tri_rows = [e for e in elems if len(set(e)) == 3]
    tris_out = (
        np.asarray(tri_rows, dtype=int).reshape(-1, 3)
        if tri_rows
        else np.empty((0, 3), dtype=int)
    )
    return quads_out, tris_out, pts


def _is_boundary_layer(li: int) -> bool:
    """True for the CHILmesh boundary layer.

    CHILmesh numbers skeleton layers from the domain boundary inward, so layer 0
    holds the triangles that touch the domain boundary. MATLAB
    ``removeTrianglesFun.m:12`` tests ``iLayer == 1`` (1-based), which is
    ``li == 0`` here.
    """
    return li == 0


def _layer_priority(domain: CHILmesh, n: int) -> np.ndarray:
    """Per-triangle match priority from the skeleton layers (Ch 4 ordering).

    Encodes the thesis priorities as one sortable int (lower = matched first):
    **innermost layer first**; **IE before OE** in interior layers (only IE_L can
    isolate); but **OE before IE in the boundary layer** (thesis §4.2 — match OE_L
    first so the last residual is an IE_L, which is cleared without touching the
    domain boundary). A tri in layer ``li`` gets ``2*(n_layers-1-li) + off``.
    Triangles with no layer membership sort last.
    """
    layers = domain.layers
    nl = domain.n_layers
    prio = np.full(n, 2 * nl + 1, dtype=int)
    for li in range(nl):
        rank = nl - 1 - li  # innermost layer (largest li) -> rank 0
        ie_off, oe_off = (1, 0) if _is_boundary_layer(li) else (0, 1)  # boundary layer: OE first
        for e in np.asarray(layers["IE"][li], dtype=int):
            prio[int(e)] = 2 * rank + ie_off
        for e in np.asarray(layers["OE"][li], dtype=int):
            prio[int(e)] = 2 * rank + oe_off
    return prio


def _sweep_pairs(
    domain: CHILmesh,
) -> Tuple[List[Tuple[int, int]], Set[Tuple[int, int]]]:
    """Structured every-other-edge sweep → (merge pairs, flagged-edge set).

    Port driver for thesis ``identifyEdgesFun_v2`` (Ch 4 §4.1): walk each
    skeleton layer **innermost first**, flag every-other interior edge, and emit
    the two tris flanking each flagged edge as a pair. Because the per-layer pass
    marks each element used at most once and elements partition across layers,
    the emitted pairs are disjoint — safe to seed the matcher with.

    The sweep alone leaves unpaired interior tris (every-other skips some); those
    are closed by the greedy pass + augmenting fixup in ``_match_tris_to_quads``,
    so the **zero interior residual** guarantee is preserved. The win is shape:
    sweep pairs run along the layer strips, yielding square-ish quads instead of
    the skewed slivers arbitrary greedy adjacency produces.

    The second return value is the set of **flagged edges** (thesis p39 / Figure
    4.1) as ``(min, max)`` vertex-pair tuples — the fold seams where a layer
    self-intersects. The matcher forbids merging across these so the two
    bordering strips are never stitched into one quad (QuADMesh #31).
    """
    from .identify_edges import identify_edges_in_layer

    pairs: List[Tuple[int, int]] = []
    flagged: Set[Tuple[int, int]] = set()
    nl = int(getattr(domain, "n_layers", 0) or 0)
    for li in range(nl - 1, -1, -1):  # innermost layer first
        sel = identify_edges_in_layer(domain, li)
        if sel.sub_mesh is None:
            continue
        for pr in sel.flagged_vert_pairs:
            flagged.add((int(pr[0]), int(pr[1])))
        if sel.removed_edge_ids.size == 0:
            continue
        e2e = sel.sub_mesh.adjacencies["Edge2Elem"]
        glob = np.asarray(sel.elem_ids_global, dtype=int)
        for eid in np.asarray(sel.removed_edge_ids, dtype=int):
            row = np.asarray(e2e[int(eid)]).ravel()
            if row.size < 2 or int(row[0]) < 0 or int(row[1]) < 0:
                continue
            a, b = int(row[0]), int(row[1])
            if a >= glob.size or b >= glob.size:
                continue
            pairs.append((int(glob[a]), int(glob[b])))
    return pairs, flagged


def fold_bridge_quads(
    quads: List[List[int]],
    flagged_edges: Set[Tuple[int, int]],
) -> List[int]:
    """Indices of quads that bridge a fold seam (QuADMesh #33).

    A *fold-bridge quad* is a quadmesh+-matched quad whose diagonal (the merged
    triangles' shared edge) is a **flagged edge** — an interior edge whose both
    endpoints are inner vertices, marking where a self-folding layer's two
    bordering strips meet (thesis p39 / Figure 4.1). The quadmesh+ matcher
    forbids these merges (#31); this metric makes the defect class measurable
    and regression-pinnable rather than relying on a bespoke per-test probe.

    Args:
        quads: list of 4-vertex quads ``[q0, q1, q2, q3]`` (diagonals are
            ``(q0, q2)`` and ``(q1, q3)``), as returned by
            :func:`_match_tris_to_quads`.
        flagged_edges: set of ``(min, max)`` flagged-edge vertex pairs, as
            returned by :func:`_sweep_pairs`.

    Returns:
        Indices into ``quads`` of every quad whose either diagonal is flagged.
        Empty list ⇒ no fold bridges (the faithful invariant).
    """
    offenders: List[int] = []
    for idx, q in enumerate(quads):
        d1 = tuple(sorted((q[0], q[2])))
        d2 = tuple(sorted((q[1], q[3])))
        if d1 in flagged_edges or d2 in flagged_edges:
            offenders.append(idx)
    return offenders


def count_fold_bridge_quads(
    quads: List[List[int]],
    flagged_edges: Set[Tuple[int, int]],
) -> int:
    """Number of fold-bridge quads (see :func:`fold_bridge_quads`)."""
    return len(fold_bridge_quads(quads, flagged_edges))


def _quad_is_degenerate(points, quad, max_angle_deg: float = 177.0) -> bool:
    """True if the 4-vertex ``quad`` has a near-flat corner (>= ``max_angle_deg``).

    A quad with a ~180 deg corner is geometrically a triangle; accepting such a
    merge violates the faithfulness invariant (zero interior residual tris, #108).
    Guards both per-layer merge sites so a bad pair is skipped and its tris fall
    through to a better partner or leftover routing instead of forming a sliver.
    """
    v = [int(x) for x in np.asarray(quad).ravel()[:4]]
    if len(set(v)) != 4:
        return False  # padded/collapsed rows are handled elsewhere
    p = np.asarray(points)[v, :2]
    for i in range(4):
        e1 = p[(i - 1) % 4] - p[i]
        e2 = p[(i + 1) % 4] - p[i]
        n1 = float(np.hypot(*e1))
        n2 = float(np.hypot(*e2))
        if n1 < 1e-12 or n2 < 1e-12:
            return True
        ang = np.degrees(np.arccos(np.clip(np.dot(e1, e2) / (n1 * n2), -1.0, 1.0)))
        if ang >= max_angle_deg:
            return True
    return False


def _fold_seam_pairs(sel, glob: np.ndarray) -> Set[frozenset]:
    """T018 fold seam: ``sel.flagged_vert_pairs`` as global elem pairs."""
    out: Set[frozenset] = set()
    if not sel.flagged_vert_pairs:
        return out
    fv = {(int(min(p)), int(max(p))) for p in sel.flagged_vert_pairs}
    n_sub_edges = sel.sub_mesh.n_edges
    e2v_all = sel.sub_mesh.edge2vert(np.arange(n_sub_edges))
    e2e_sub = sel.sub_mesh.adjacencies["Edge2Elem"]
    for eidx in range(n_sub_edges):
        u, v = int(e2v_all[eidx, 0]), int(e2v_all[eidx, 1])
        if (min(u, v), max(u, v)) in fv:
            row = np.asarray(e2e_sub[eidx]).ravel()
            if row.size >= 2 and int(row[0]) >= 0 and int(row[1]) >= 0:
                la2, lb2 = int(row[0]), int(row[1])
                if la2 < glob.size and lb2 < glob.size:
                    out.add(frozenset([int(glob[la2]), int(glob[lb2])]))
    return out


def _quadmesh_plus_per_layer(
    domain: CHILmesh,
    tris: np.ndarray,
    can_remove_edges: bool,
    refuse_boundary_merge: bool = False,
    fan_valence4: bool = False,
) -> Tuple[List[Tuple[int, int, int, int]], List[int], np.ndarray, set,
           np.ndarray, Set[Tuple[int, int]]]:
    """True MATLAB Tri2QuadRoutine per-layer loop.

    Mirrors ``Tri2QuadRoutine.m``: innermost layer first, per-layer
    identifyEdges → mergeTriangles → removeTriangles, then a fallback global
    matcher for any elements not covered by the skeleton layers.

    Returns ``(quads, leftover_idx, points, refused, tris_out, bset_out)``.
    The sweep keeps the mesh conforming: a leftover tri gains its fourth
    corner on its outer ring and the tri across that ring is split, so rows
    are rewritten and appended as it goes. ``tris_out`` is the final tri
    table (consumed rows zeroed); ``leftover_idx`` and ``refused`` index into
    it. ``bset_out`` is the domain-boundary edge set after layer-0 splits.
    ``points`` is the augmented vertex table.

    Mutates ``domain`` (points, connectivity, layers, adjacency); the caller
    restores it.
    """
    from ._tri_removal import SweepContext, WorkingMesh, route_leftover_tri
    from chilmesh import quad_from_tri_pair

    def merge_tri_pair(mesh, la: int, lb: int) -> np.ndarray:
        conn = mesh.connectivity_list
        return quad_from_tri_pair(
            mesh.points, conn[la, :3].astype(int), conn[lb, :3].astype(int)
        )
    from .identify_edges import identify_edges_in_layer

    work = WorkingMesh(points=domain.points.copy(), quads=[])
    consumed: Set[int] = set()  # global elem IDs already merged or routed
    refused: set = set()

    nl = int(getattr(domain, "n_layers", 0) or 0)
    ctx = SweepContext(domain, work, consumed, refused, _boundary_edge_set(tris),
                       fan_valence4=fan_valence4)
    layers = domain.layers  # ctx's private copy; grows as outer tris split

    # All elem IDs that belong to at least one layer — the rest fall through to
    # the global matcher below.
    all_layer_elems: Set[int] = set()
    for li in range(nl):
        all_layer_elems.update(int(e) for e in layers["OE"][li])
        all_layer_elems.update(int(e) for e in layers["IE"][li])

    for li in range(nl - 1, -1, -1):  # MATLAB: nLayers downto 1 (innermost first)
        ctx.layer_idx = li
        ctx.sync()  # adjacency must see the rows/points the last layer added
        try:
            sel = identify_edges_in_layer(domain, li)
        except Exception:
            continue
        if sel.sub_mesh is None:
            continue
        if fan_valence4 and ctx.fan_records:
            # #133 closing step (b), before any pairing in this layer: undo a
            # fan whose tri has no allowed partner and no ring edge, then
            # re-identify the layer on the restored topology.
            redo = ctx.fan_prune(set(int(g) for g in sel.elem_ids_global),
                                 _fold_seam_pairs(sel, np.asarray(sel.elem_ids_global, dtype=int)))
            if redo:
                ctx.sync()
                try:
                    sel = identify_edges_in_layer(domain, li)
                except Exception:
                    continue
                if sel.sub_mesh is None:
                    continue

        e2e = sel.sub_mesh.adjacencies["Edge2Elem"]
        glob = np.asarray(sel.elem_ids_global, dtype=int)
        local_consumed: Set[int] = set()

        # Merge flagged edge pairs → quads (mergeTrianglesFun).
        # identify_edges_in_layer output is the primary authority; T017 heuristic
        # ordering is applied at the per-layer routing level, not as a gate here.
        e2e = sel.sub_mesh.adjacencies["Edge2Elem"]
        for eid in sel.removed_edge_ids:
            row = np.asarray(e2e[int(eid)]).ravel()
            if row.size < 2 or int(row[0]) < 0 or int(row[1]) < 0:
                continue
            la, lb = int(row[0]), int(row[1])
            if la >= glob.size or lb >= glob.size:
                continue
            ga, gb = int(glob[la]), int(glob[lb])
            if ga in consumed or gb in consumed:
                continue
            if la in local_consumed or lb in local_consumed:
                continue
            if fan_valence4 and frozenset((ga, gb)) in ctx.fan_forbid:
                continue  # #133: pairs inside one fan never merge
            if fan_valence4 and ctx.fan_strands(ga, gb):
                continue  # #133 strand mask
            try:
                quad = merge_tri_pair(sel.sub_mesh, la, lb)
            except (ValueError, IndexError):
                continue
            if _quad_is_degenerate(sel.sub_mesh.points, quad):
                continue  # #108: near-flat merge is a geometric tri — leave unmerged
            work.add_quad(quad)
            consumed.add(ga)
            consumed.add(gb)
            local_consumed.add(la)
            local_consumed.add(lb)

        # T017/T018: greedy interior-saturating pairing of remaining layer tris
        # (thesis Ch 4.1 greedy extension; Ch 4.2 fold-seam forbiddance). Pairs
        # adjacent unmatched tris into quads before routing genuine residuals.
        from ._match_quadmesh_plus import match_layer_heuristic
        ie_ids = np.asarray(layers["IE"][li], dtype=int)
        oe_ids = np.asarray(layers["OE"][li], dtype=int)
        layer_conn = domain.connectivity_list[glob]

        # T018 fold-seam: flagged_vert_pairs (parent verts) -> forbidden global elem pairs.
        flagged_global_pairs = _fold_seam_pairs(sel, glob)

        already = {int(glob[i]) for i in local_consumed}
        try:
            greedy_pairs, _ = match_layer_heuristic(
                layer_conn=layer_conn,
                layer_global_ids=glob,
                ie_global_ids=ie_ids,
                oe_global_ids=oe_ids,
                pts=domain.points,
                flagged_pairs=flagged_global_pairs,
                already_consumed=already,
                is_boundary_layer=_is_boundary_layer(li),
                **(ctx.fan_matcher_rules(glob, layer_conn) if fan_valence4 else {}),
            )
        except Exception:
            greedy_pairs = []
        for la, lb in greedy_pairs:
            ga, gb = int(glob[la]), int(glob[lb])
            if ga in consumed or gb in consumed:
                continue
            if la in local_consumed or lb in local_consumed:
                continue
            try:
                quad = merge_tri_pair(sel.sub_mesh, la, lb)
            except (ValueError, IndexError):
                continue
            if _quad_is_degenerate(sel.sub_mesh.points, quad):
                continue  # #108: near-flat merge is a geometric tri — leave unmerged
            work.add_quad(quad)
            consumed.add(ga); consumed.add(gb)
            local_consumed.add(la); local_consumed.add(lb)

        # Route leftover (unmatched) tris (removeTrianglesFun).
        # Boundary layer = CHILmesh layer 0 (MATLAB removeTrianglesFun.m:12,
        # ``iLayer == 1``). ``ctx`` classifies each tri on its live outer ring;
        # ``sel.boundary_edge_ids`` are sub-mesh edge ids and must not be
        # compared with parent edge ids.
        on_mesh_boundary = _is_boundary_layer(li)
        b_vert_set = set(int(v) for v in sel.boundary_vert_ids_global)

        for gid in glob:
            gid_i = int(gid)
            if gid_i in consumed:
                continue
            try:
                handled = route_leftover_tri(
                    domain, work, gid_i, li,
                    on_mesh_boundary=on_mesh_boundary,
                    can_remove_edges=can_remove_edges,
                    sub_b_edge_set=set(),
                    sub_b_vert_set=b_vert_set,
                    refuse_boundary_merge=refuse_boundary_merge,
                    preserve_boundary_verts=True,
                    ctx=ctx,
                )
            except Exception:
                handled = None  # leave the tri in place; never drop it (hole)
            if handled is None:
                continue  # unchanged: leave for leftover_idx and the closing pass
            if handled is False:
                refused.add(gid_i)
            consumed.add(gid_i)

    # Flush buffered new points to domain in one batch vstack.
    work.flush_points_to_domain(domain)
    tris_out = np.asarray(domain.connectivity_list)[:, :3].astype(int).copy()
    for i in consumed - refused:
        tris_out[i] = 0

    # Global matcher fallback for any elems not covered by skeleton layers.
    unclaimed_idx = [
        i for i in range(len(tris))
        if i not in consumed
        and i not in all_layer_elems
        and len(set(tris_out[i].tolist())) == 3  # skip zero/degenerate rows
    ]
    if unclaimed_idx:
        unclaimed_tris = tris_out[unclaimed_idx]
        unc_quads, unc_left_local = _match_tris_to_quads(
            unclaimed_tris, domain.points
        )
        for q in unc_quads:
            work.add_quad(np.asarray(q, dtype=int))
        unc_left_set = set(unc_left_local)
        consumed.update(
            unclaimed_idx[j]
            for j in range(len(unclaimed_idx))
            if j not in unc_left_set
        )

    # Remaining tris: in consumed set but zero-row means consumed-in-place (fine).
    # Not in consumed = genuinely unhandled, pass to downstream cleanup.
    leftover_idx = [
        i for i in range(len(tris_out))
        if i not in consumed and len(set(tris_out[i].tolist())) == 3
    ]
    points_out = domain.points.copy()
    bset_out = {tuple(sorted(int(v) for v in e)) for e in ctx.dom_bdy}

    return ([tuple(int(v) for v in q) for q in work.quads], leftover_idx,
            points_out, refused, tris_out, bset_out)


def _require_triangles(conn: np.ndarray) -> None:
    """Raise ``ValueError`` unless every row of ``conn`` is a triangle that this
    code and CHILmesh read the same way: three columns, or a fourth one that
    repeats the first or the third vertex. The code reads only three columns, so
    half of a quad would be lost without a word. From ``[a, b, c, b]`` CHILmesh
    builds no edge ``c-a``, which leaves interior triangles in the output."""
    n_quads = int(quad_row_mask(conn).sum())
    if n_quads:
        raise ValueError(
            f"the mesh holds {n_quads} quadrilateral element(s); "
            "only a triangular mesh can be converted"
        )
    if conn.ndim == 2 and conn.shape[1] > 3:
        a, b, c, last = conn[:, :4].T
        good = (a != b) & (b != c) & (c != a) & ((last == a) | (last == c)) & (conn >= 0).all(axis=1)
        wrong = np.flatnonzero(~good)
        if wrong.size:
            raise ValueError(
                f"{wrong.size} triangle row(s) are padded in a way that cannot be read, "
                f"the first is row {wrong[0]}: {conn[wrong[0]].tolist()}. Repeat a vertex "
                "in the last column, as in [a, b, c, a] or [a, b, c, c], or give the "
                "triangles as a table with three columns"
            )


def tri2quad_routine(
    domain: CHILmesh,
    can_remove_edges: bool = True,
    parent: Optional[CHILmesh] = None,
    aggressive: bool = False,
    remove_boundary_tris: bool = True,
    method: str = "quadmesh+",
    minimize_boundary_change: Optional[bool] = None,
    point_insert: bool = True,
    refuse_boundary_merge: bool = False,
    fan_valence4: bool = False,
    convex_quads: bool = True,
) -> CHILmesh:
    """Convert ``domain`` (triangular) into a quad CHILmesh.

    Adjacent triangles are paired into quadrilaterals via interior-saturating
    matching, guaranteeing zero interior residual triangles. The leftover
    boundary triangles are then eliminated (``removeTrianglesFun`` port) so the
    result is **quad-pure**: ``n_bdy == 1`` tris are squeezed out via edge
    removal, ``n_bdy >= 2`` tris are truncated.

    Args:
        domain: Triangular CHILmesh to convert. A four-column table is fine as
            long as the last column repeats the first or the third vertex.
        can_remove_edges: Allow boundary-edge collapse (squeeze) for ``n_bdy``
            == 1 leftover tris. If False, those tris are dropped instead.
        parent: Original parent mesh; only used to inherit ``grid_name``.
        aggressive: Reserved; currently unused.
        remove_boundary_tris: Eliminate leftover boundary triangles for a
            quad-pure result (default). Set False to emit them as padded rows
            (quad-dominant — the prior matching-only behaviour).
        method: ``"quadmesh+"`` (default and only method) = the published
            QuADMESH+ layer-ordered sweep (Ch 4 priority: innermost layer
            first, IE before OE) + augmenting-path saturation — **zero
            interior residual tris**, requires skeleton layers. ``"layered"``
            is accepted as a mechanism-name alias. ``"faithful"`` and
            ``"matching"`` were removed entirely per #46 (2026-06-12) and now
            raise ``ValueError``.
        minimize_boundary_change: prefer ops that do not alter ORIGINAL boundary
            vertices when clearing residual boundary tris — drop (preserve a,b)
            over squeeze (collapse, which moves+deletes them). ``None`` →
            auto: True (preserve original boundary vertices).
        point_insert: layered path only — clear remaining lone boundary tris by
            pairing each with a neighbour quad + inserting an interior point →
            two quads (quad-pure, every original vertex preserved). Default True.
            Set False to leave them as residual tris (quad-dominant, higher
            per-element quality; point placement is currently crude/centroid).
        refuse_boundary_merge: opt-in (#98 option A, default OFF). When True,
            leftover boundary tris with 2-3 domain-boundary edges are emitted as
            boundary triangles (mixed tri/quad mesh) instead of being merged into
            degenerate ~180-degree quads. Default OFF = byte-identical behavior.
        fan_valence4: opt-in (#133, default OFF). Close a leftover tri on an
            interior ring edge with a 3-triangle fan around a new node, and
            steer the layer matcher so the node ends with valence 4.
        convex_quads: re-cut every quad that is not strictly convex (#147, default
            ON; see ``convexify.convexify_arrays``). The re-cut adds only
            interior vertices and moves none. Set False for the output of the
            layer sweep as it is, bit for bit, which holds quads with a straight
            corner on the boundary and darts inside.

    Raises:
        ValueError: ``domain`` holds a quadrilateral or a triangle that is
            padded another way than ``[a, b, c, a]`` or ``[a, b, c, c]``, or
            ``method`` is unknown.

    Warns:
        RuntimeWarning: ``convex_quads`` is on and some quads could not be made
            strictly convex. That happens only for a quad whose outline crosses
            or touches itself, or is extremely thin.
        UserWarning: ``domain`` has no layers (``compute_layers=False``), so the
            experimental global matcher runs and not the layer sweep.
        UserWarning: the output holds interior triangles. The message gives the
            number. No test mesh gives this warning.

    Returns:
        A new CHILmesh of quads (quad-pure by default), or quads plus residual
        boundary triangles (padded) when ``remove_boundary_tris`` is False.
    """
    _require_triangles(np.asarray(domain.connectivity_list))

    if parent is None:
        parent = domain

    points = domain.points.copy()
    tris = np.asarray(domain.connectivity_list)[:, :3].astype(int)

    if method == "quadmesh+":
        # "quadmesh+" is the canonical published algorithm name (QuADMESH+);
        # "layered" remains the mechanism-name alias.
        method = "layered"

    if method in ("faithful", "matching"):
        raise ValueError(
            f"method={method!r} was removed (QuADMesh#46, 2026-06-12); "
            "use 'quadmesh+' (the published QuADMESH+ layer-ordered sweep)"
        )

    if method == "layered":
        nl_check = int(getattr(domain, "n_layers", 0) or 0)
        if nl_check > 0:
            # True per-layer loop: identifyEdges → mergePairs → routeLeftovers per layer
            # (mirrors Tri2QuadRoutine.m).  The sweep rewrites and appends
            # points, connectivity rows, layers and adjacency; it works on
            # private copies and the originals are put back so the caller's
            # mesh comes back untouched (callers and session-scoped test
            # fixtures share the input object).
            saved = {
                k: getattr(domain, k)
                for k in ("points", "connectivity_list", "layers",
                          "adjacencies", "n_verts", "n_elems", "n_edges", "type")
                if hasattr(domain, k)
            }
            domain.points = np.asarray(domain.points).copy()
            domain.connectivity_list = np.asarray(domain.connectivity_list).copy()
            try:
                (quads, leftover_idx, points, refused_idx, tris,
                 bset_sweep) = _quadmesh_plus_per_layer(
                    domain, tris, can_remove_edges,
                    refuse_boundary_merge=refuse_boundary_merge,
                    fan_valence4=fan_valence4,
                )
            finally:
                for k, v in saved.items():
                    setattr(domain, k, v)
        else:
            # No skeleton layers: the global matcher (docs/algorithm.md, section 5).
            warnings.warn(
                "the mesh has no layers, so tri2quad uses the experimental global "
                "matcher and not the QuADMESH+ layer sweep; the output differs. For "
                "the layer sweep read or build the mesh with compute_layers=True, "
                "the default of CHILmesh",
                UserWarning,
                stacklevel=2,
            )
            refused_idx: set = set()
            bset_sweep = None
            prio = _layer_priority(domain, len(tris))
            try:
                seed, forbidden = _sweep_pairs(domain)
            except Exception:
                seed, forbidden = None, None
            quads, leftover_idx = _match_tris_to_quads(
                tris, points, prio, seed_pairs=seed, forbidden_edges=forbidden
            )
    else:
        raise ValueError(f"unknown method {method!r} (use 'quadmesh+')")

    if remove_boundary_tris and leftover_idx:
        bset = bset_sweep if bset_sweep is not None else _boundary_edge_set(tris)
        mbc = (
            minimize_boundary_change
            if minimize_boundary_change is not None
            else True  # layered (sole path) preserves original boundary verts
        )
        quads, points, leftover_idx = _remove_boundary_tris(
            quads, leftover_idx, tris, points, bset, can_remove_edges, mbc
        )

    surviving_tris = tris[leftover_idx] if leftover_idx else np.empty((0, 3), dtype=int)

    # Edge-swap residual tri pairs (tri-quad-tri fans) -> quads, preserving every
    # vertex (preferred over squeeze; thesis Fig 3.2). Reduces residual tris.
    if surviving_tris.size > 0 and quads:
        quads, surviving_tris = _edge_swap_tri_pairs(quads, surviving_tris, points)

    # Interior triangles that the sweep could not close without folding an element
    # (very uneven meshes): walk them to another triangle or to the boundary.
    if surviving_tris.size > 0 and quads:
        quads, surviving_tris, points = close_interior_tris(
            quads, surviving_tris, points, kept=tris[sorted(refused_idx)] if refused_idx else None,
            split_boundary=remove_boundary_tris and not refuse_boundary_merge)

    # Point insertion: clear remaining lone tris by pairing each with a neighbour
    # quad (pentagon) + an interior point -> 2 quads. Adds resolution, preserves
    # every original (incl. boundary) vertex. Makes the quadmesh+ path quad-pure.
    if point_insert and method == "layered" and surviving_tris.size > 0 and quads:
        quads, surviving_tris, points = _point_insert_tri_pairs(
            quads, surviving_tris, points,
            kept=tris[sorted(refused_idx)] if refused_idx else None,
        )

    # #98 option A: append refused boundary tris as padded triangles AFTER all
    # tri-clearing passes (edge-swap / point-insert / squeeze) so they survive
    # as boundary triangles rather than being re-merged into degenerate quads.
    if refused_idx:
        refused_tris = tris[sorted(refused_idx)]
        surviving_tris = (
            np.vstack([surviving_tris, refused_tris])
            if surviving_tris.size
            else refused_tris
        )

    quads_arr = (
        np.asarray(quads, dtype=int).reshape(-1, 4)
        if quads
        else np.empty((0, 4), dtype=int)
    )

    if quads_arr.size == 0 and surviving_tris.size == 0:
        raise RuntimeError("tri2quad produced empty mesh")

    # #133 fan path only: re-cut boundary quads that have a straight corner at
    # a boundary bisect midpoint (scaled Jacobian 0). Needs a quad-only mesh.
    if fan_valence4 and quads_arr.size > 0 and surviving_tris.size == 0:
        from ._tri_removal import SweepContext, resplit_straight_boundary_quads
        quads_arr, points, _ = resplit_straight_boundary_quads(
            quads_arr, points, SweepContext.MIN_SINE)

    if convex_quads and quads_arr.size > 0:
        quads_arr, points, report = convexify_arrays(quads_arr, points)
        warn_remaining(report)

    if quads_arr.size > 0 and surviving_tris.size > 0:
        tris_padded = np.hstack([surviving_tris, surviving_tris[:, [2]]])
        conn_out = np.vstack([quads_arr, tris_padded])
    elif quads_arr.size > 0:
        conn_out = quads_arr
    else:
        conn_out = np.hstack([surviving_tris, surviving_tris[:, [2]]])

    used = np.unique(conn_out.ravel())
    remap = -np.ones(points.shape[0], dtype=int)
    remap[used] = np.arange(used.size)
    conn_out = remap[conn_out]
    pts_out = points[used]

    out = CHILmesh(conn_out, pts_out, grid_name=getattr(parent, "grid_name", None))
    if surviving_tris.size > 0:
        # Imported here because pipeline imports this module.
        from .pipeline import interior_triangle_rows

        n_interior = len(interior_triangle_rows(out))
        if n_interior:
            warnings.warn(
                f"tri2quad left {n_interior} interior triangle(s) in the output "
                "(see quadmesh.interior_triangle_rows); run_pipeline refuses such "
                "a mesh",
                UserWarning,
                stacklevel=2,
            )
    return carry_depth(domain, out)
