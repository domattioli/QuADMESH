"""Handle leftover tris after tri-pair merge in a layer.

Per MATLAB ``removeTrianglesFun``, each leftover tri is routed by:

    on_mesh_bdy?  + n boundary edges  →  operation
    ----------------------------------------------
    False, ≥1     → edge_bisection (case 2)
    True,  0      → edge_insertion (case 1)
    False, 0      → edge_insertion (case 2)
    True,  2 or 3 → edge_insertion (case 3)
    True,  1, can_remove → edge_removal
    True,  1, !can_remove → edge_bisection (case 1)

The live path is ``SweepContext`` (see ``route_leftover_tri``). It keeps the
mesh conforming and restores the MATLAB bookkeeping: tElemID is split in
Domain, OE/IE/OV/IV follow edgeBisection.m:L78-L90 and edgeInsertion.m:
L150-L234, and iLayer-1 is re-triangulated (one opposite triangle for a
bisection; two fans plus one bridge for insertion CASE 2). Where MATLAB
leaves a choice, the split with vertex valences closest to ideal wins.
Every departure from MATLAB is listed in docs/MAPPING.md. The module-level
``edge_*`` functions are stand-alone helpers, not on the live path.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from itertools import combinations
from typing import Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

from chilmesh import CHILmesh


@dataclass
class LayerState:
    """Snapshot of OE/IE/OV/IV membership per layer. Tracks mutations.

    Route ops (edge_removal, edge_bisection, edge_insertion) can shift vertex
    membership across layers. Call ``sync`` after each layer to refresh the
    snapshot so subsequent identify_edges_in_layer calls see consistent state.
    """

    oe: List[np.ndarray]  # per-layer outer elements
    ie: List[np.ndarray]  # per-layer inner elements
    ov: List[np.ndarray]  # per-layer outer vertices
    iv: List[np.ndarray]  # per-layer inner vertices
    mutated: bool = False

    @classmethod
    def from_domain(cls, domain: CHILmesh) -> "LayerState":
        """Snapshot current layer membership from a domain CHILmesh."""
        layers = domain.layers
        nl = int(getattr(domain, "n_layers", 0) or 0)
        return cls(
            oe=[np.asarray(layers["OE"][i], dtype=int) for i in range(nl)],
            ie=[np.asarray(layers["IE"][i], dtype=int) for i in range(nl)],
            ov=[np.asarray(layers["OV"][i], dtype=int) for i in range(nl)],
            iv=[np.asarray(layers["IV"][i], dtype=int) for i in range(nl)],
        )

    def sync(self, domain: CHILmesh) -> None:
        """Refresh snapshot from domain after route ops have mutated it."""
        layers = domain.layers
        nl = int(getattr(domain, "n_layers", 0) or 0)
        for i in range(min(nl, len(self.oe))):
            self.oe[i] = np.asarray(layers["OE"][i], dtype=int)
            self.ie[i] = np.asarray(layers["IE"][i], dtype=int)
            self.ov[i] = np.asarray(layers["OV"][i], dtype=int)
            self.iv[i] = np.asarray(layers["IV"][i], dtype=int)
        self.mutated = False

    def mark_mutated(self) -> None:
        self.mutated = True


@dataclass
class WorkingMesh:
    """Mutable scratch state during tri2quad."""

    points: np.ndarray  # (n_verts, 3) — original points; not grown during sweep
    quads: List[np.ndarray]  # list of (4,) quad connectivity rows.
    tris: Optional[List[Optional[np.ndarray]]] = None
    _n_pts: int = field(default=0, init=False, repr=False)
    _extra_pts: List[np.ndarray] = field(default_factory=list, init=False, repr=False)
    # First id still held in ``_extra_pts``; advances on every flush so ids
    # buffered after a flush resolve to the right slot.
    _base: int = field(default=0, init=False, repr=False)
    # vertex id -> indices into ``quads`` that reference it.
    _v2q: Dict[int, Set[int]] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_n_pts", self.points.shape[0])
        object.__setattr__(self, "_base", self.points.shape[0])
        self.quads = [np.asarray(q, dtype=int).ravel() for q in self.quads]
        for i, q in enumerate(self.quads):
            for v in q.tolist():
                self._v2q.setdefault(int(v), set()).add(i)

    def add_quad(self, quad: np.ndarray) -> int:
        idx = len(self.quads)
        row = np.asarray(quad, dtype=int).ravel()
        self.quads.append(row)
        for v in row.tolist():
            self._v2q.setdefault(int(v), set()).add(idx)
        return idx

    def add_point(self, xyz: np.ndarray) -> int:
        # Buffer new points in a list; domain.points is synced at layer
        # boundaries / the end of the sweep via flush_points_to_domain().
        xyz = np.asarray(xyz, dtype=float).ravel()
        if xyz.size == 2:
            xyz = np.array([xyz[0], xyz[1], 0.0])
        idx = self._n_pts
        self._extra_pts.append(xyz)
        object.__setattr__(self, "_n_pts", idx + 1)
        return idx

    @property
    def n_pts(self) -> int:
        """Total point count including buffered new points."""
        return self._n_pts

    def get_extra_point(self, idx: int) -> np.ndarray:
        """Coordinates for a buffered (not yet flushed) new vertex."""
        return self._extra_pts[idx - self._base]

    def quads_with(self, v: int) -> Set[int]:
        """Indices of quads that reference vertex ``v``."""
        return self._v2q.get(int(v), set())

    def set_quad(self, qi: int, quad) -> None:
        """Replace all four vertices of quad ``qi`` and keep the index current."""
        for v in self.quads[qi].tolist():
            self._v2q.get(int(v), set()).discard(qi)
        self.quads[qi] = np.asarray(quad, dtype=int).ravel()
        for v in self.quads[qi].tolist():
            self._v2q.setdefault(int(v), set()).add(qi)

    def replace_vertex_in_quad(self, qi: int, old: int, new: int) -> None:
        """Rewrite ``old`` -> ``new`` in quad ``qi`` and keep the index current."""
        q = self.quads[qi]
        q[q == old] = new
        self._v2q.get(int(old), set()).discard(qi)
        self._v2q.setdefault(int(new), set()).add(qi)

    def flush_points_to_domain(self, domain) -> None:
        """Extend domain.points with all buffered new points in one vstack."""
        if not self._extra_pts:
            return
        extra = np.stack(self._extra_pts)
        domain.points = np.vstack([domain.points, extra])
        self._extra_pts.clear()
        object.__setattr__(self, "_base", self._n_pts)


def edge_removal(domain: CHILmesh, work: WorkingMesh, tri_elem_id: int,
                  bdy_edge_idx_in_tri: int) -> None:
    """Collapse one boundary edge of a tri. Two boundary verts merge to one.

    MATLAB ``edgeRemoval``: midpoint of the edge replaces the "side-1" vert;
    every reference to "side-2" vert is rewritten to "side-1". The tri vanishes
    from the mesh — it is not appended to ``work.quads``.
    """
    edge_ids = domain.elem2edge(tri_elem_id).ravel().astype(int)
    eid = int(edge_ids[bdy_edge_idx_in_tri])
    v_a, v_b = domain.edge2vert(eid).ravel().astype(int).tolist()

    mid = 0.5 * (domain.points[v_a] + domain.points[v_b])
    # Snap v_a to midpoint; rewrite v_b → v_a everywhere.
    domain.points[v_a] = mid
    cl = domain.connectivity_list
    cl[cl == v_b] = v_a
    # Rewrite any existing quads referencing v_b → v_a.
    for qi in list(work.quads_with(v_b)):
        work.replace_vertex_in_quad(qi, v_b, v_a)


def edge_bisection(domain: CHILmesh, work: WorkingMesh, tri_elem_id: int,
                    bdy_edge_idx_in_tri: int) -> Optional[int]:
    """Bisect one tri edge with a new midpoint. Tri becomes a quad.

    Returns the new vertex ID. Stand-alone helper (not on the live path, see
    ``SweepContext.bisect``); it does not split the opposite triangle. A
    caller that needs MATLAB case 2 calls ``_split_opposing_tri`` itself.
    """
    edge_ids = domain.elem2edge(tri_elem_id).ravel().astype(int)
    eid = int(edge_ids[bdy_edge_idx_in_tri])
    v_a, v_b = domain.edge2vert(eid).ravel().astype(int).tolist()

    mid = 0.5 * (domain.points[v_a] + domain.points[v_b])
    np_id = work.add_point(mid)
    # np_id only used in work.quads connectivity; domain.points[np_id] never
    # read back so no need to grow domain.points here.

    # Build new quad by slotting np_id between the (v_a, v_b) edge in conn.
    conn = domain.connectivity_list[tri_elem_id, :3].astype(int)
    # Find positions of (v_a, v_b) in conn. Cap at 3 rolls (one full cycle); if the
    # edge appears reversed (ib → ia CCW) swap v_a/v_b so the insertion is consistent.
    for _ in range(3):
        ia = np.where(conn == v_a)[0]
        ib = np.where(conn == v_b)[0]
        if ia.size == 0 or ib.size == 0:
            return None
        if (ia[0] + 1) % 3 == ib[0]:
            break
        if (ib[0] + 1) % 3 == ia[0]:
            v_a, v_b = v_b, v_a  # edge is CCW as v_b→v_a; swap to match convention
            break
        conn = np.roll(conn, -1)
    else:
        return None  # degenerate — v_a or v_b not adjacent in this tri
    # quad = [conn[0], conn[1], np_id, conn[2]]? Not quite. MATLAB inserts
    # np_id between v_a and v_b: [..., v_a, np_id, v_b, ...].
    # Build by walking conn and slotting np_id in between the v_a,v_b pair.
    ia = int(np.where(conn == v_a)[0][0])
    if conn[(ia + 1) % 3] != v_b:
        v_a, v_b = v_b, v_a
        ia = int(np.where(conn == v_a)[0][0])
    quad = np.array([conn[ia], np_id, conn[(ia + 1) % 3], conn[(ia + 2) % 3]], dtype=int)
    work.add_quad(quad)

    # Flag tri as consumed by zeroing its connectivity (caller drops zero rows).
    domain.connectivity_list[tri_elem_id, :] = 0
    return np_id


def _ccw_tri(tri: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Return ``tri`` reordered to positive (CCW) signed area."""
    p = points[tri, :2]
    area = 0.5 * (
        (p[1, 0] - p[0, 0]) * (p[2, 1] - p[0, 1])
        - (p[2, 0] - p[0, 0]) * (p[1, 1] - p[0, 1])
    )
    return tri[::-1].copy() if area < 0 else tri


def _split_opposing_tri(domain: CHILmesh, edge_id: int, np_id: int,
                         consumed_tri_id: int,
                         work: Optional["WorkingMesh"] = None) -> Optional[int]:
    """Split the iLayer-1 tri sharing ``edge_id`` at midpoint ``np_id``.

    MATLAB ``edgeBisection`` Case 2 (``edgeBisection.m:47-79``). When
    ``edge_bisection`` bisects an interior layer-boundary edge, the new midpoint
    ``np_id`` lands on that edge — leaving a hanging node on the neighbouring
    tri in iLayer-1. That neighbour must be re-triangulated so the working tri
    domain stays conforming.

    Because ``np_id`` lies *on* the shared edge, the only valid split is the
    neighbour's apex joined to ``np_id`` — exactly what MATLAB's
    ``delaunayTriangulation([opp_conn, np_id])`` yields once its degenerate
    collinear tri is dropped, so we build the two tris directly (no Delaunay).

    Returns the appended element id, or ``None`` if ``edge_id`` has no opposite
    tri (a true mesh-boundary edge) or the neighbour is not a clean triangle.
    """
    pair = domain.edge2elem(edge_id).ravel().astype(int).tolist()
    opp = [e for e in pair if e != consumed_tri_id and e >= 0]
    if not opp:
        return None
    opp_id = opp[0]

    opp_conn = domain.connectivity_list[opp_id, :3].astype(int)
    v_a, v_b = domain.edge2vert(edge_id).ravel().astype(int).tolist()
    apex = [v for v in opp_conn.tolist() if v != v_a and v != v_b]
    if len(apex) != 1:
        return None  # opp already consumed / not a tri on this edge.
    apex = apex[0]

    # #81: every id _ccw_tri indexes into domain.points must be resolvable.
    # np_id buffered in WorkingMesh is not flushed until the caller flushes,
    # and a prior split can leave apex/v_a/v_b past the current point store.
    # Return None (no split) rather than index out of bounds; there is no
    # deferred pass, so the caller must flush first if it needs the split.
    n_pts = domain.points.shape[0]
    if any(int(v) >= n_pts for v in (apex, v_a, v_b, np_id)):
        return None

    pts = domain.points
    tri1 = _ccw_tri(np.array([apex, v_a, np_id], dtype=int), pts)
    tri2 = _ccw_tri(np.array([apex, np_id, v_b], dtype=int), pts)

    width = domain.connectivity_list.shape[1]
    domain.connectivity_list[opp_id, :3] = tri1
    if width > 3:  # keep padded-triangle convention (repeat last vert)
        domain.connectivity_list[opp_id, 3:] = tri1[-1]

    new_id = domain.connectivity_list.shape[0]
    row = np.empty((1, width), dtype=domain.connectivity_list.dtype)
    row[0, :3] = tri2
    if width > 3:
        row[0, 3:] = tri2[-1]
    domain.connectivity_list = np.vstack([domain.connectivity_list, row])
    return new_id


def edge_insertion(domain: CHILmesh, work: WorkingMesh, tri_elem_id: int,
                    bdy_vert_id: int) -> Optional[int]:
    """Split a triangle through one of its verts by inserting a new edge.

    Simplified stand-alone helper (not on the live path). New point sits
    along an interior edge attached to ``bdy_vert_id``; the tri becomes a
    quad in ``work.quads``. Returns the new vertex ID.

    It does NOT re-triangulate iLayer-1 and leaves a hanging node. The live
    path (``SweepContext.vertex_split``) does the full MATLAB bookkeeping:
    edgeInsertion.m:L150-L234 (two fans plus a bridge).
    """
    conn = domain.connectivity_list[tri_elem_id, :3].astype(int)
    if bdy_vert_id not in conn.tolist():
        # Fall back to first vert.
        bdy_vert_id = int(conn[0])

    # Pick an interior edge from bdy_vert_id (one whose other endpoint isn't on the layer bdy).
    edges = list(domain.get_vertex_edges(int(bdy_vert_id)))
    if not edges:
        return None

    other_verts = []
    for e in edges:
        u, v = domain.edge2vert(int(e)).ravel().astype(int).tolist()
        other = v if u == bdy_vert_id else u
        if other in conn.tolist() and other != bdy_vert_id:
            other_verts.append(other)
    if not other_verts:
        return None

    # New point at 1/3 of the way along the first opposing edge.
    other = other_verts[0]
    new_xyz = (
        (2.0 / 3.0) * domain.points[bdy_vert_id]
        + (1.0 / 3.0) * domain.points[other]
    )
    np_id = work.add_point(new_xyz)

    # Quad = [bdy_vert_id, np_id, other, third_vert_of_tri]
    third = int([v for v in conn if v not in (bdy_vert_id, other)][0])
    quad = np.array([bdy_vert_id, np_id, other, third], dtype=int)
    work.add_quad(quad)

    domain.connectivity_list[tri_elem_id, :] = 0
    return np_id


# ── Conforming sweep state (QuADMESH tri2quad T-junction fix) ────────────────


def _corner_sines(poly: np.ndarray) -> np.ndarray:
    """Signed sine of each interior corner of a CCW polygon (> 0 = convex).

    Rounded to 9 digits. Two mirrored candidates are equally good, but their
    last digits differ from processor to processor. Rounded, they tie, and the
    next rule decides the same way on every machine."""
    k = poly.shape[0]
    out = np.empty(k)
    for i in range(k):
        e1 = poly[(i + 1) % k] - poly[i]
        e2 = poly[(i - 1) % k] - poly[i]
        n = float(np.hypot(*e1) * np.hypot(*e2))
        out[i] = (e1[0] * e2[1] - e1[1] * e2[0]) / n if n > 0.0 else -1.0
    return np.round(out, 9)


def _signed_area(poly: np.ndarray) -> float:
    """Signed area of an (N, 2) polygon (CCW positive).

    Measured from the first vertex. Products of absolute coordinates lose all
    digits of a tiny element far from the origin (edges of 1e-6 degree)."""
    x, y = (poly - poly[0]).T
    # The closing edge ends at the first vertex, now the origin: its term is 0.
    return 0.5 * float(x[:-1] @ y[1:] - x[1:] @ y[:-1])


def resplit_straight_boundary_quads(quads: np.ndarray, points: np.ndarray,
                                    min_sine: float) -> Tuple[np.ndarray, np.ndarray, int]:
    """#133 fan path: remove boundary quads with a straight corner.

    A boundary bisect leaves quad Q = (p, b, c, a) where p is the midpoint of
    the boundary edge (a, b). p is in Q only, so its corner is 180 degrees
    (scaled Jacobian 0), and a smoother with a frozen boundary cannot fix it.
    Join Q with the quad N across (b, c) or (c, a) into a hexagon
    S = (p, s1, s2, s3, s4, s5), where s1 is the node of the shared edge that
    is next to p on the boundary. Then re-cut S:

    1. On the diagonal p-s3 into (p, s1, s2, s3) and (s3, s4, s5, p). No node
       is added. This fails when s1 is also straight.
    2. Otherwise with two new interior nodes m1 and m2, into
       (s5, p, m1, s4), (p, s1, m2, m1), (s1, s2, s3, m2), (m1, m2, s3, s4).
       With g the mean of the six hexagon nodes, m1 = p + t (g - p) and
       m2 = s1 + t (g - s1), t in (1/3, 1/2, 2/3).

    Every new quad must be convex with every corner sine above ``min_sine``.
    Cut 1 is used when it passes. Among the passing candidates of one kind,
    the one with the largest worst corner sine wins. Returns
    (quads, points, number of quads re-cut).
    """
    q = [list(map(int, r)) for r in np.asarray(quads, dtype=int)]
    pts = np.asarray(points, dtype=float).copy()
    new_pts: List[np.ndarray] = []

    def xy(v):
        return pts[v, :2] if v < len(pts) else new_pts[v - len(pts)][:2]

    def poly(e):
        return np.array([xy(v) for v in e])

    def ccw(e):
        return e if _signed_area(poly(e)) > 0 else e[::-1]

    def worst(quads_xy):
        w = 1.0
        for P in quads_xy:
            if _signed_area(P) <= 0:
                return -1.0
            w = min(w, float(_corner_sines(P).min()))
        return w

    q = [ccw(e) for e in q]
    edge_el: Dict[frozenset, List[int]] = {}
    node_el: Dict[int, int] = {}
    for i, e in enumerate(q):
        for k in range(4):
            edge_el.setdefault(frozenset((e[k], e[(k + 1) % 4])), []).append(i)
            node_el[e[k]] = node_el.get(e[k], 0) + 1

    def set_quad(idx, new):
        if idx < len(q):
            old = q[idx]
            for k in range(4):
                edge_el[frozenset((old[k], old[(k + 1) % 4]))].remove(idx)
            q[idx] = new
        else:
            q.append(new)
        for k in range(4):
            edge_el.setdefault(frozenset((new[k], new[(k + 1) % 4])), []).append(idx)

    done: Set[int] = set()
    n_cut = 0
    n0 = len(q)
    for i in range(n0):
        if i in done:
            continue
        e = q[i]
        sines = _corner_sines(poly(e))
        for k in range(4):
            p = e[k]
            if node_el[p] != 1 or sines[k] > min_sine:
                continue
            Q = e[k:] + e[:k]  # p, b, c, a (CCW)
            cut1, cut2 = None, None
            for s_ in (1, 2):  # shared edge (b, c) or (c, a)
                u, v = Q[s_], Q[s_ + 1]
                nbs = [j for j in edge_el.get(frozenset((u, v)), []) if j != i]
                if len(nbs) != 1 or nbs[0] in done:
                    continue
                j = nbs[0]
                N = q[j]
                t = N.index(v)  # N is CCW and holds v -> u
                if N[(t + 1) % 4] != u:
                    continue
                Nw = N[t:] + N[:t]  # v, u, x, y
                H = Q[:s_ + 1] + [Nw[2], Nw[3]] + Q[s_ + 1:]
                if len(set(H)) != 6:
                    continue
                # S starts at p and walks toward the shared edge; flip marks a
                # walk against CCW, whose quads are reversed afterwards.
                S, flip = (H, False) if s_ == 1 else ([H[0]] + H[:0:-1], True)
                A, B = [S[0], S[1], S[2], S[3]], [S[3], S[4], S[5], S[0]]
                if flip:
                    A, B = A[::-1], B[::-1]
                w = worst([poly(A), poly(B)])
                if w > min_sine and (cut1 is None or w > cut1[0]):
                    cut1 = (w, j, A, B)
                g = np.mean([xy(vv) for vv in S], axis=0)
                for tt in (1.0 / 3.0, 0.5, 2.0 / 3.0):
                    m1 = xy(S[0]) + tt * (g - xy(S[0]))
                    m2 = xy(S[1]) + tt * (g - xy(S[1]))
                    M1, M2 = -1, -2  # placeholders until the cut is chosen
                    quads4 = [[S[5], S[0], M1, S[4]], [S[0], S[1], M2, M1],
                              [S[1], S[2], S[3], M2], [M1, M2, S[3], S[4]]]
                    if flip:
                        quads4 = [qq[::-1] for qq in quads4]
                    loc = {M1: m1, M2: m2}
                    w2 = worst([np.array([loc[v] if v < 0 else xy(v) for v in qq])
                                for qq in quads4])
                    if w2 > min_sine and (cut2 is None or w2 > cut2[0]):
                        cut2 = (w2, j, quads4, m1, m2)
            if cut1 is not None:
                _, j, A, B = cut1
                set_quad(i, A)
                set_quad(j, B)
            elif cut2 is not None:
                _, j, quads4, m1, m2 = cut2
                base = len(pts) + len(new_pts)
                z = pts[p, 2:] if pts.shape[1] > 2 else np.empty(0)
                new_pts += [np.r_[m1, z], np.r_[m2, z]]
                ids = {-1: base, -2: base + 1}
                quads4 = [[ids.get(v, v) for v in qq] for qq in quads4]
                set_quad(i, quads4[0])
                set_quad(j, quads4[1])
                set_quad(len(q), quads4[2])
                set_quad(len(q), quads4[3])
            else:
                continue
            node_el[p] = 2
            done |= {i, j}
            n_cut += 1
            break
    if new_pts:
        pts = np.vstack([pts, np.array(new_pts)])
    return np.asarray(q, dtype=int).reshape(-1, 4), pts, n_cut


class SweepContext:
    """Live mesh topology for the per-layer QuADMESH+ sweep.

    The sweep converts layers innermost first. A leftover triangle in layer
    ``L`` is closed into a quad by adding one vertex on its outer ring: the
    ring edge it shares with layer ``L - 1`` (still all triangles), or the
    domain boundary when ``L == 0``. The triangle across that ring edge is
    split at the new vertex, so the working mesh stays conforming and the
    inner layers never see a hanging node.

    Classification uses the live connectivity (``domain.connectivity_list``
    rows plus ``work.quads``), not the parent's adjacency tables, because the
    sweep appends rows and vertices as it goes. ``sync`` rebuilds the parent's
    adjacency around the next layer at each layer start so
    ``identify_edges_in_layer`` sees the current mesh.
    """

    MAX_FAN = 64
    SPLIT_FRACTIONS = (0.5, 1.0 / 3.0, 0.25, 1.0 / 6.0)
    APEX_FRACTIONS = (0.15, 0.25, 1.0 / 3.0, 0.5)
    MIN_SINE = 0.06  # about 3.4 degrees from a straight or a zero angle

    def __init__(self, domain: CHILmesh, work: WorkingMesh, consumed: set,
                 refused: set, boundary_edges, fan_valence4: bool = False) -> None:
        self.domain = domain
        self.work = work
        self.consumed = consumed
        self.refused = refused
        nl = int(getattr(domain, "n_layers", 0) or 0)
        src = domain.layers
        self.layers: Dict[str, list] = {
            k: [np.asarray(a, dtype=int).copy() for a in src.get(k, [])]
            for k in ("OE", "IE", "OV", "IV", "bEdgeIDs")
        }
        domain.layers = self.layers  # private copy; caller restores the original
        self.elem_layer: Dict[int, Tuple[int, str]] = {}
        for li in range(nl):
            for kind in ("OE", "IE"):
                for e in self.layers[kind][li].tolist():
                    self.elem_layer.setdefault(int(e), (li, kind))
        self.v2t: Dict[int, Set[int]] = {}
        cl = domain.connectivity_list
        for r in range(cl.shape[0]):
            for v in set(int(x) for x in cl[r, :3]):
                self.v2t.setdefault(v, set()).add(r)
        self.dom_bdy: Set[frozenset] = {frozenset((int(a), int(b))) for a, b in boundary_edges}
        self.dom_bdy_verts: Set[int] = {v for e in self.dom_bdy for v in e}
        # Original domain-boundary vertices: never moved (close_by_insertion).
        self.orig_bdy_verts: Set[int] = set(self.dom_bdy_verts)
        self.insert_stats: Dict[str, int] = {}
        self.insert_failed: List[int] = []
        self.layer_idx = nl - 1
        self.dirty = False
        # Row table with room to grow: ``domain.connectivity_list`` is a view of
        # its first rows once the sweep has appended one (``_append_tri``).
        self._rows = np.empty((0, cl.shape[1]), dtype=cl.dtype)
        self._ring_sets: Dict[int, Set[int]] = {}  # see ``_ring_verts``
        self._retired: Set[int] = set()  # consumed rows that ``sync`` has seen
        self._adj_layer: Optional[int] = None  # None: the input's own adjacency
        # #133 valence-4 fan (opt-in). fan_tris maps each fan node to its live
        # triangles. fan_rows is their union, fan_forbid the row pairs inside
        # one fan (they must not merge), and unroutable the rows of the current
        # layer that have no ring contact (they must be paired). fan_nodes lists
        # every inserted node, undone fans included.
        self.fan_valence4 = bool(fan_valence4)
        self.fan_tris: Dict[int, Set[int]] = {}
        self.fan_forbid: Set[frozenset] = set()
        self.fan_rows: Set[int] = set()
        self.unroutable: Set[int] = set()
        self.fan_nodes: List[int] = []
        self.fan_records: List[dict] = []
        self.fan_undone: List[int] = []
        self.fan_stats: Dict[str, int] = {}

    # -- geometry / topology queries ------------------------------------------

    def xy(self, v: int) -> np.ndarray:
        v = int(v)
        if v < self.domain.points.shape[0]:
            return np.asarray(self.domain.points[v, :2], dtype=float)
        return np.asarray(self.work.get_extra_point(v)[:2], dtype=float)

    def poly(self, verts) -> np.ndarray:
        return np.array([self.xy(v) for v in verts], dtype=float)

    def tri_row(self, r: int) -> List[int]:
        return [int(x) for x in self.domain.connectivity_list[r, :3]]

    def live(self, r: int) -> bool:
        """Row ``r`` is still a triangle of the working mesh."""
        if r in self.consumed and r not in self.refused:
            return False
        return len(set(self.tri_row(r))) == 3

    def _outer(self, r: int) -> bool:
        lay = self.elem_layer.get(r)
        return lay is not None and lay[0] < self.layer_idx and self.live(r)

    def outer_tris_on_edge(self, u: int, v: int) -> List[int]:
        both = self.v2t.get(u, set()) & self.v2t.get(v, set())
        return [r for r in both if self._outer(r)]

    def is_ring_edge(self, u: int, v: int) -> bool:
        if self.layer_idx == 0:
            return frozenset((u, v)) in self.dom_bdy
        return bool(self.outer_tris_on_edge(u, v))

    def is_ring_vert(self, v: int) -> bool:
        if self.layer_idx == 0:
            return v in self.dom_bdy_verts
        return any(self._outer(r) for r in self.v2t.get(v, ()))

    def elem_verts(self, el: Tuple[str, int]) -> List[int]:
        kind, i = el
        if kind == "q":
            return [int(x) for x in self.work.quads[i]]
        return self.tri_row(i)

    def elems_on_edge(self, u: int, v: int) -> List[Tuple[str, int]]:
        """Live quads and triangles that have ``(u, v)`` as an edge."""
        out: List[Tuple[str, int]] = []
        for qi in self.work.quads_with(u) & self.work.quads_with(v):
            q = [int(x) for x in self.work.quads[qi]]
            k = len(q)
            if any({q[j], q[(j + 1) % k]} == {u, v} for j in range(k)):
                out.append(("q", qi))
        for r in self.v2t.get(u, set()) & self.v2t.get(v, set()):
            if self.live(r):
                out.append(("t", r))
        return out

    # -- mutations ------------------------------------------------------------

    def _set_row(self, r: int, verts: List[int]) -> None:
        cl = self.domain.connectivity_list
        cl[r, :3] = verts
        if cl.shape[1] > 3:  # keep padded-triangle convention
            cl[r, 3:] = verts[-1]

    def retire_tri(self, r: int) -> None:
        """Remove triangle row ``r`` from the working mesh (zeroed row)."""
        for v in set(self.tri_row(r)):
            self.v2t.get(v, set()).discard(r)
        self.domain.connectivity_list[r, :] = 0

    def replace_vertex(self, el: Tuple[str, int], old: int, new: int) -> None:
        kind, i = el
        if kind == "q":
            self.work.replace_vertex_in_quad(i, old, new)
            return
        self._set_row(i, [new if v == old else v for v in self.tri_row(i)])
        self.v2t.get(old, set()).discard(i)
        self.v2t.setdefault(new, set()).add(i)

    # -- MATLAB Domain / layer bookkeeping --------------------------------------

    def _ccw(self, verts: List[int]) -> List[int]:
        """``verts`` reordered to positive signed area (``isPolyCCW``)."""
        verts = [int(v) for v in verts]
        return verts[::-1] if _signed_area(self.poly(verts)) < 0.0 else verts

    def _write_tri(self, r: int, verts: List[int]) -> None:
        """Overwrite triangle row ``r`` and keep the vertex index current."""
        for v in set(self.tri_row(r)):
            self.v2t.get(v, set()).discard(r)
        self._set_row(r, verts)
        for v in verts:
            self.v2t.setdefault(int(v), set()).add(r)

    def _append_tri(self, verts: List[int]) -> int:
        """Append a triangle row (padded convention); returns its row id.

        The table grows by half when it is full, so the rows copied over a whole
        sweep stay proportional to the mesh. Copying the table for each new row
        is quadratic (#137)."""
        cl = self.domain.connectivity_list
        nid = cl.shape[0]
        if cl.base is not self._rows or nid == len(self._rows):
            self._rows = np.zeros((nid + nid // 2 + 16, cl.shape[1]), dtype=cl.dtype)
            self._rows[:nid] = cl
        self.domain.connectivity_list = self._rows[: nid + 1]
        self._set_row(nid, verts)
        for v in verts:
            self.v2t.setdefault(int(v), set()).add(nid)
        return nid

    def _list_add(self, key: str, li: int, ids) -> None:
        if 0 <= li < len(self.layers.get(key, [])):
            self.layers[key][li] = np.append(
                self.layers[key][li], np.asarray(list(ids), dtype=int))
            if key == "OV" and li in self._ring_sets:
                self._ring_sets[li].update(ids)

    def _ring_verts(self, li: int) -> Set[int]:
        """Vertices on the outer ring of layer ``li``, for membership tests.

        Kept between calls: every vertex split asks, and a new set each time
        costs the ring length per split, quadratic on a long ring (#137)."""
        if li not in self._ring_sets:
            self._ring_sets[li] = set(self.layers["OV"][li].tolist())
        return self._ring_sets[li]

    def _list_drop(self, key: str, li: int, ids) -> None:
        if 0 <= li < len(self.layers.get(key, [])):
            arr = self.layers[key][li]
            self.layers[key][li] = arr[~np.isin(arr, np.asarray(list(ids), dtype=int))]

    def _set_kind(self, r: int, li: int, kind: Optional[str]) -> None:
        """Record row ``r`` as ``kind`` ('OE' / 'IE') of layer ``li``; ``None``
        leaves it in no list (MATLAB edgeInsertion.m:L234 when iOE(2))."""
        if kind is None:
            self.elem_layer.pop(r, None)
            return
        self.elem_layer[r] = (li, kind)
        self._list_add(kind, li, [r])

    def _shadow_split(self, r: int, t1: List[int], t2: List[int]) -> int:
        """Split the closed triangle ``r`` in Domain into ``t1`` (row ``r``)
        and ``t2`` (appended), the way MATLAB keeps Domain triangulated next
        to the quad it emits (edgeBisection.m:L83-L86, edgeInsertion.m:
        L224-L228). Both rows are consumed: the working mesh holds the quad.
        Returns the appended row id."""
        self._write_tri(r, self._ccw(t1))
        nid = self._append_tri(self._ccw(t2))
        self.consumed.add(r)
        self.consumed.add(nid)
        return nid

    def split_outer(self, r: int, x: int, y: int, m: int) -> int:
        """Split triangle ``r`` across its edge ``(x, y)`` at new vertex ``m``.

        MATLAB edgeBisection.m:L78-L80: the first half overwrites row ``r``
        (which keeps its OE/IE list), the second half is appended and listed
        in IE of ``r``'s layer. Row ``r`` keeps the half on ``x``. Stored vertex
        order (orientation) is kept in both halves. Returns the new row id.
        """
        row = self.tri_row(r)
        keep = [m if v == y else v for v in row]
        new = [m if v == x else v for v in row]
        self._write_tri(r, keep)
        nid = self._append_tri(new)
        lay = self.elem_layer.get(r)
        if lay is not None:
            self._set_kind(nid, lay[0], "IE")
        self.dirty = True
        return nid

    def split_ring_edge(self, x: int, y: int, m: int,
                        outer: Optional[int]) -> None:
        """Insert ``m`` on ring edge ``(x, y)``: split the outer tri, or the
        domain-boundary edge when sweeping layer 0."""
        if outer is not None:
            self.split_outer(outer, x, y, m)
        else:
            self.dom_bdy.discard(frozenset((x, y)))
            self.dom_bdy.add(frozenset((x, m)))
            self.dom_bdy.add(frozenset((m, y)))
            self.dom_bdy_verts.add(m)
        self.dirty = True

    def _ring_vertex_lists(self, m: int) -> None:
        """MATLAB edgeBisection.m:L89-L90 / edgeInsertion.m:L213-L214: the new
        ring vertex joins OV of the current layer and IV of the layer outside."""
        li = self.layer_idx
        if li > 0:
            self._list_add("OV", li, [m])
            self._list_add("IV", li - 1, [m])

    def sync(self) -> None:
        """Make the parent CHILmesh match the working mesh (points, rows,
        adjacency) so identification of layer ``layer_idx`` sees the current
        topology. The adjacency covers that layer only (``_layer_adjacency``).

        Consumed rows (merged pairs and the Domain halves of closed leftover
        triangles) are retired here. MATLAB keeps them in Domain, but the
        port's processed layers live in ``work.quads`` only, and a vertex
        split rewrites just the live elements (see MAPPING.md)."""
        if self.dirty:
            d = self.domain
            self.work.flush_points_to_domain(d)
            fresh = self.consumed - self._retired
            for r in fresh - self.refused:
                self.retire_tri(r)
            self._retired |= fresh
            d.n_verts = d.points.shape[0]
            d.n_elems = d.connectivity_list.shape[0]
            self.dirty = False
        elif self._adj_layer in (None, self.layer_idx):
            return
        self._layer_adjacency()

    def _layer_adjacency(self) -> None:
        """Set ``domain.adjacencies`` for the elements around the current layer.

        Identification reads the parent's edge tables for one thing: the paths
        along the layer's outer vertices (``chilmesh.layer_paths``). They need
        the edges of the layer's elements, and depend on the order of the edge
        ids. That order is the first encounter in the row table, so it is the
        same in a table of only the layer's rows and the rows that touch its
        outer vertices, taken in increasing order. Rebuilding the tables of the
        whole mesh for each layer costs layers * elements (#137).

        The three edge tables keep parent row and vertex ids. Rows further away
        have no edges, and the per-vertex tables are left out."""
        d, li = self.domain, self.layer_idx
        lay = [self.layers[k][li] for k in ("OE", "IE")]
        ring = self.layers["OV"][li].tolist()
        rows = np.unique(np.concatenate(
            lay + [np.fromiter(self.v2t.get(v, ()), dtype=int) for v in ring]))
        conn = d.connectivity_list[rows]
        if not conn.any():
            return  # no layer, or all of its rows are retired: nothing to identify
        verts = np.unique(conn)
        part = copy.copy(d)
        part.connectivity_list = np.searchsorted(verts, conn)
        part.n_verts, part.n_elems = len(verts), len(rows)
        part._build_adjacencies(validate=False)
        adj = part.adjacencies
        e2e = adj["Edge2Elem"]
        elem2edge = np.zeros(d.connectivity_list.shape, dtype=int)
        elem2edge[rows] = adj["Elem2Edge"]
        d.adjacencies = {
            "Edge2Vert": verts[adj["Edge2Vert"]],
            "Edge2Elem": np.where(e2e >= 0, rows[e2e], -1),
            "Elem2Edge": elem2edge,
        }
        d.n_edges = part.n_edges
        self._adj_layer = li

    # -- valence choice (operator ruling 2026-10-26) ------------------------------

    _NEW = -1  # placeholder id of the vertex a candidate would add

    def _corner_angle(self, verts: List[int], v: int) -> float:
        k = len(verts)
        i = verts.index(v)
        p = self.xy(v)
        e1 = self.xy(verts[(i + 1) % k]) - p
        e2 = self.xy(verts[(i - 1) % k]) - p
        return abs(float(np.arctan2(e1[0] * e2[1] - e1[1] * e2[0], e1 @ e2)))

    def _valence_target(self, v: int) -> float:
        """Share of a full turn that the elements at ``v`` must fill: 1 inside
        the domain; the measured interior angle / 2 pi on the domain boundary."""
        if v not in self.dom_bdy_verts:
            return 1.0
        tot = sum(self._corner_angle(self.elem_verts(("q", qi)), v)
                  for qi in self.work.quads_with(v))
        tot += sum(self._corner_angle(self.tri_row(r), v)
                   for r in self.v2t.get(v, ()) if self.live(r))
        return tot / (2.0 * np.pi)

    def _valence_cost(self, removed, added, new_on_bdy: bool) -> float:
        """Change of the summed valence deviation caused by one candidate.

        ``removed`` / ``added`` are ``(kind, verts)`` with kind ``"q"`` or
        ``"t"``; ``_NEW`` stands for the vertex the candidate adds. Every
        vertex the full candidate touches (quad, moved fan, outer fans and
        bridge) is scored on its expected final quad valence: ``nq`` quads
        plus ``nt / 2`` for ``nt`` triangles, which pair into quads when
        their layer is swept. The target is 4 inside the domain and
        ``4 * angle / 2 pi`` on the domain boundary (``_valence_target``).
        Measured on the six annulus cells and Block_O, this proxy beats the
        interim ``nq/4 + nt/6`` score (see docs/MAPPING.md)."""
        affected = {v for _, vs in list(removed) + list(added) for v in vs}
        cost = 0.0
        for v in affected:
            dq = (sum(1 for k, vs in added if k == "q" and v in vs)
                  - sum(1 for k, vs in removed if k == "q" and v in vs))
            dt = (sum(1 for k, vs in added if k == "t" and v in vs)
                  - sum(1 for k, vs in removed if k == "t" and v in vs))
            if v == self._NEW:
                nq = nt = 0
                target = 4.0 * (0.5 if new_on_bdy else 1.0)
                before = 0.0
            else:
                nq = len(self.work.quads_with(v))
                nt = sum(1 for r in self.v2t.get(v, ()) if self.live(r))
                target = 4.0 * self._valence_target(v)
                before = abs(nq + nt / 2.0 - target)
            cost += abs((nq + dq) + (nt + dt) / 2.0 - target) - before
        return cost

    @staticmethod
    def _pick(plans: List[dict]) -> Optional[dict]:
        """Lowest valence cost; then the best worst corner; then MATLAB's
        own choice (order of the candidate list)."""
        if not plans:
            return None
        return min(
            enumerate(plans),
            key=lambda ip: (round(ip[1]["cost"], 9), -ip[1]["worst"],
                            ip[1].get("pref", 0), ip[0]),
        )[1]

    # -- leftover-triangle operations -----------------------------------------

    def _ring_target(self, x: int, y: int) -> Tuple[bool, Optional[int]]:
        """``(ok, outer_row)`` for ring edge ``(x, y)``; ok is False when the
        edge is not a clean two-element ring edge."""
        if self.layer_idx == 0:
            return frozenset((x, y)) in self.dom_bdy, None
        outer = self.outer_tris_on_edge(x, y)
        if len(outer) != 1:
            return False, None
        return True, outer[0]

    def _bisect_point(self, a: int, b: int, c: int,
                      outer: Optional[int]) -> Optional[Tuple[np.ndarray, float]]:
        """New vertex for closing ``(a, b, c)`` across ring edge ``(a, b)``,
        with the worst corner sine it leaves.

        On the domain boundary (layer 0) it is the edge midpoint, as in MATLAB
        edgeBisection. Inside the mesh a midpoint would give the quad a
        180-degree corner (a geometric triangle), so the point moves from the
        midpoint toward the outer triangle's apex; the fraction with the best
        worst corner over the quad and both outer halves wins. ``None`` when
        no fraction keeps every corner above ``MIN_SINE``.
        """
        pa, pb, pc = self.xy(a), self.xy(b), self.xy(c)
        mid = 0.5 * (pa + pb)
        if outer is None:
            return mid, float(_corner_sines(np.array([pa, mid, pb, pc])).min())
        apex = [v for v in self.tri_row(outer) if v not in (a, b)]
        if len(apex) != 1:
            return None
        pz = self.xy(apex[0])
        best = None
        for t in self.APEX_FRACTIONS:
            pm = mid + t * (pz - mid)
            worst = min(
                float(_corner_sines(np.array([pa, pm, pb, pc])).min()),
                float(_corner_sines(np.array([pa, pz, pm])).min()),
                float(_corner_sines(np.array([pm, pz, pb])).min()),
            )
            if worst > self.MIN_SINE and (best is None or worst > best[1]):
                best = (pm, worst)
        return best

    def _bisect_plan(self, r: int, a: int, b: int, c: int,
                     flat_ok: bool = False) -> Optional[dict]:
        ok, outer = self._ring_target(a, b)
        if not ok:
            return None
        got = self._bisect_point(a, b, c, outer)
        if got is None:
            if not flat_ok:
                return None
            pm = 0.5 * (self.xy(a) + self.xy(b))
            got = (pm, 0.0)
        pm, worst = got
        N = self._NEW
        removed = [("t", [a, b, c])]
        added = [("q", [a, N, b, c])]
        if outer is not None:
            z = [v for v in self.tri_row(outer) if v not in (a, b)][0]
            removed.append(("t", self.tri_row(outer)))
            added += [("t", [a, N, z]), ("t", [N, b, z])]
        cost = self._valence_cost(removed, added, new_on_bdy=outer is None)
        return {"op": "bisect", "r": r, "abc": (a, b, c), "outer": outer,
                "pm": pm, "worst": worst, "cost": cost}

    def _apply_bisect(self, plan: dict) -> None:
        """MATLAB edgeBisection Case 2 bookkeeping (edgeBisection.m:L27-L90):
        quad ``(a, m, b, c)`` to the output; the outer triangle split at ``m``
        (L78-L80); ``r`` split in Domain into ``(a, m, c)`` / ``(m, b, c)``
        with the appended half in OE of this layer (L83-L88); ``m`` into
        OV of this layer and IV of the layer outside (L89-L90)."""
        r, (a, b, c), outer = plan["r"], plan["abc"], plan["outer"]
        m = self.work.add_point(np.append(plan["pm"], 0.0))
        self.work.add_quad(np.array([a, m, b, c], dtype=int))
        nid = self._shadow_split(r, [a, m, c], [m, b, c])
        self._set_kind(nid, self.layer_idx, "OE")
        self.split_ring_edge(a, b, m, outer)
        self._ring_vertex_lists(m)
        self.dirty = True

    def bisect(self, r: int, a: int, b: int, c: int, flat_ok: bool = False) -> bool:
        """Close CCW triangle ``(a, b, c)`` with ring edge ``(a, b)`` into the
        quad ``(a, m, b, c)`` and split the element across ``(a, b)`` at
        ``m`` (see ``_bisect_point``). ``flat_ok`` allows the edge midpoint
        inside the mesh as a last resort."""
        if self.fan_valence4:
            ok, outer = self._ring_target(a, b)
            if ok and outer is not None and self._fan4(r, a, b, c, outer):
                return True
        plan = self._bisect_plan(r, a, b, c, flat_ok)
        if plan is None:
            return False
        self._apply_bisect(plan)
        return True

    # -- #133 valence-4 fan ---------------------------------------------------

    FAN_FRACTIONS = (0.1, 0.2, 0.3, 0.4, 0.5)

    def _fan4_plan(self, a: int, b: int, c: int, U: int):
        """Best fan for ring edge ``(a, b)`` of leftover ``(a, b, c)`` with
        outer triangle ``U = (a, b, z)``. ``V`` is U's layer L-1 neighbour
        across ``(b, z)`` or ``(z, a)`` with apex ``w``. ``m`` sits at
        ``mid + t (mid(z, w) - mid)``; the plan with the best worst corner
        sine above ``MIN_SINE`` wins. Returns ``(pm, V, p1, p2)`` or None."""
        L = self.layer_idx
        if U in self.fan_rows:
            return None
        z = [v for v in self.tri_row(U) if v not in (a, b)][0]
        pa, pb, pc, pz = self.xy(a), self.xy(b), self.xy(c), self.xy(z)
        mid = 0.5 * (pa + pb)
        su = np.sign(_signed_area(np.array([pa, pb, pz])))
        st = np.sign(_signed_area(np.array([pa, pb, pc])))
        best = None
        for x, y, side in ((b, z, "bz"), (z, a, "za")):
            cands = [r for r in (self.v2t.get(x, set()) & self.v2t.get(y, set()))
                     if r != U and self.live(r)
                     and self.elem_layer.get(r, (None,))[0] == L - 1]
            if len(cands) != 1 or cands[0] in self.fan_rows:
                continue  # re-cutting another fan would change its valence
            V = cands[0]
            w = [v for v in self.tri_row(V) if v not in (x, y)][0]
            if self.work.quads_with(w) or any(
                    self.live(t) and self.elem_layer.get(t, (-1,))[0] >= L
                    for t in self.v2t.get(w, ())):
                continue  # a fan edge at w would face layer L
            pw = self.xy(w)
            p1, p2 = (w, z) if side == "bz" else (z, w)
            P1, P2 = self.xy(p1), self.xy(p2)
            tgt = 0.5 * (pz + pw)
            for t in self.FAN_FRACTIONS:
                pm = mid + t * (tgt - mid)
                fan = [np.array([pm, pb, P1]), np.array([pm, P1, P2]),
                       np.array([pm, P2, pa])]
                if any(np.sign(_signed_area(q)) != su for q in fan):
                    continue  # every fan tri keeps U's orientation
                if (np.sign(_signed_area(np.array([pa, pm, pc]))) != st
                        or np.sign(_signed_area(np.array([pm, pb, pc]))) != st):
                    continue
                if not all(self._fan4_has_partner(pm, x, y, (U, V))
                           for x, y in ((b, p1), (p1, p2), (p2, a))):
                    continue  # a fan tri with no valid outward pair would strand
                polys = [np.array([pa, pm, pb, pc])] + fan
                worst = min(float(_corner_sines(q if _signed_area(q) > 0 else q[::-1]).min())
                            for q in polys)
                if worst > self.MIN_SINE and (best is None or worst > best[0]):
                    best = (worst, pm, V, p1, p2)
        return None if best is None else best[1:]

    def _merge_quad(self, tri: List[int], other: List[int]) -> Tuple[List[int], float]:
        """CCW quad made of two triangles that share an edge, and the sine of
        its worst corner (-1 when they do not share exactly one edge)."""
        for i in range(3):
            x, y, o = tri[i], tri[(i + 1) % 3], tri[(i + 2) % 3]
            d = [v for v in other if v not in (x, y)]
            if x in other and y in other and len(d) == 1 and d[0] != o:
                q = self._ccw([o, x, d[0], y])
                return q, float(_corner_sines(self.poly(q)).min())
        return [], -1.0

    def _pair_ok(self, f: int, g: int) -> bool:
        """Rows ``f`` and ``g`` merge into a quad whose worst corner sine is
        above ``MIN_SINE``."""
        return self._merge_quad(self.tri_row(f), self.tri_row(g))[1] > self.MIN_SINE

    def _edge_neighbours(self, r: int) -> List[int]:
        """Free live triangles that share an edge with triangle row ``r``."""
        t = self.tri_row(r)
        out = []
        for i in range(3):
            for g in sorted(self.v2t.get(t[i], set()) & self.v2t.get(t[(i + 1) % 3], set())):
                if g != r and self.live(g) and g not in self.consumed:
                    out.append(g)
        return out

    def _fan4_has_partner(self, pm: np.ndarray, x: int, y: int, skip) -> bool:
        """Fan tri ``(m, x, y)`` has a live outward neighbour across
        ``(x, y)`` that merges into a quad with worst corner sine above
        ``MIN_SINE``. A triangle of the layer being swept does not count: it is
        routed before the fan's layer is paired, and closing it across
        ``(x, y)`` would split the fan tri and change the valence of ``m``."""
        L = self.layer_idx
        for t in self.v2t.get(x, set()) & self.v2t.get(y, set()):
            if (t in skip or not self.live(t) or t in self.consumed
                    or self.elem_layer.get(t, (L,))[0] >= L):
                continue
            d = [v for v in self.tri_row(t) if v not in (x, y)][0]
            q = np.array([pm, self.xy(x), self.xy(d), self.xy(y)])
            if _signed_area(q) < 0:
                q = q[::-1]
            if float(_corner_sines(q).min()) > self.MIN_SINE:
                return True
        return False

    def _fan4(self, r: int, a: int, b: int, c: int, U: int) -> bool:
        """Close ``(a, b, c)`` as quad ``(a, m, b, c)`` and re-cut ``U + V``
        into ``(m, b, p1), (m, p1, p2), (m, p2, a)``. Layer 0 is never
        fanned. Pairs inside the fan go to ``fan_forbid``."""
        st = self.fan_stats
        if self.layer_idx - 1 <= 0:
            st["skip_outer"] = st.get("skip_outer", 0) + 1
            return False
        plan = self._fan4_plan(a, b, c, U)
        if plan is None:
            st["fallback"] = st.get("fallback", 0) + 1
            return False
        pm, V, p1, p2 = plan
        rec = dict(a=a, b=b, c=c, U_row=self.tri_row(U), V_row=self.tri_row(V))
        ccw = _signed_area(self.poly(self.tri_row(U))) > 0
        m = self.work.add_point(np.append(pm, 0.0))
        self.work.add_quad(np.array([a, m, b, c], dtype=int))
        self.retire_tri(r)

        def oriented(t: List[int]) -> List[int]:
            """``t`` in the orientation that ``U`` had."""
            return t if (_signed_area(self.poly(t)) > 0) == ccw else t[::-1]

        self._write_tri(U, oriented([m, b, p1]))
        self._write_tri(V, oriented([m, p1, p2]))
        nid = self._append_tri(oriented([m, p2, a]))
        li, kind = self.elem_layer[U]
        self._set_kind(nid, li, kind)
        self._ring_vertex_lists(m)
        self.fan_tris[m] = set()
        self._retrack_fans([m])
        self.fan_nodes.append(m)
        rec.update(m=m, tris={frozenset(self.tri_row(x)) for x in (U, V, nid)})
        self.fan_records.append(rec)
        self.dirty = True
        st["fan"] = st.get("fan", 0) + 1
        return True

    def _retrack_fans(self, nodes: Iterable[int]) -> None:
        """Look up the live triangles of the given fan nodes again and rebuild
        their entries in ``fan_rows`` and ``fan_forbid``. A fan is known by its
        node, not by row ids: a vertex split rewrites the rows of a whole
        sector (``_apply_vertex_split``), after which the old ids can name
        triangles outside the fan and two triangles of one fan could merge."""
        nodes = list(nodes)
        for m in nodes:
            old = self.fan_tris[m]
            self.fan_rows -= old
            self.fan_forbid -= {frozenset(p) for p in combinations(old, 2)}
        for m in nodes:
            new = {t for t in self.v2t.get(m, ())
                   if self.live(t) and t not in self.consumed}
            self.fan_tris[m] = new
            self.fan_rows |= new
            self.fan_forbid |= {frozenset(p) for p in combinations(new, 2)}

    def _set_xy(self, v: int, p: np.ndarray) -> None:
        if v < self.domain.points.shape[0]:
            self.domain.points[v, :2] = p
        else:
            self.work.get_extra_point(v)[:2] = p

    def _fan_intact(self, rec: dict) -> bool:
        """The three triangles the fan made are still there and still free. A
        vertex split next to the fan can have re-cut one of them."""
        rows = self.fan_tris.get(rec["m"], set())
        return (not any(x in self.consumed for x in rows)
                and {frozenset(self.tri_row(x)) for x in rows} == rec["tris"])

    def _fan4_undo(self, k: int) -> bool:
        """Take fan ``k`` back: restore ``U`` and ``V``, drop the third fan
        row, put ``m`` back on ``(a, b)`` at the stock bisect point and split
        ``U`` there (stock ``bisect``). Only while the fan is intact."""
        rec = self.fan_records[k]
        if not self._fan_intact(rec):
            self.fan_stats["undo_blocked"] = self.fan_stats.get("undo_blocked", 0) + 1
            return False
        a, b, c, m = rec["a"], rec["b"], rec["c"], rec["m"]
        U, V, drop = sorted(self.fan_tris[m])
        li, kind = self.elem_layer.pop(drop)
        self._list_drop(kind, li, [drop])
        self.retire_tri(drop)
        self.consumed.add(drop)
        self._write_tri(U, rec["U_row"])
        self._write_tri(V, rec["V_row"])
        self._retrack_fans([m])  # no triangle holds m now: drops rows and pairs
        del self.fan_tris[m]
        got = self._bisect_point(a, b, c, U)
        pm = 0.5 * (self.xy(a) + self.xy(b)) if got is None else got[0]
        self._set_xy(m, pm)
        self.split_ring_edge(a, b, m, U)
        self.fan_undone.append(k)
        self.fan_stats["undo"] = self.fan_stats.get("undo", 0) + 1
        return True

    def fan_prune(self, layer_rows: Set[int], fold_pairs: Set[frozenset]) -> bool:
        """Prepare the pairing of this layer in fan mode. Returns True if a
        fan was undone (the caller must identify the layer again).

        1. Undo every fan in this layer with a triangle that has no ring edge
           and no allowed partner (not a fan pair, not a fold-seam pair, merged
           quad convex).
        2. Add to ``fan_forbid`` the pairs of this layer that must not merge:
           fold-seam pairs and pairs whose quad is not convex.
        3. List the rows with no ring contact in ``unroutable``. Routing closes
           a triangle on its outer ring, so such a row must find a partner;
           ``fan_strands`` and the matcher keep its last one free."""
        any_undone = False
        for k, rec in enumerate(self.fan_records):
            rows = self.fan_tris.get(rec["m"], set())
            if not rows or not rows <= layer_rows:
                continue
            for f in sorted(rows):
                t = self.tri_row(f)
                if any(self.is_ring_edge(t[i], t[(i + 1) % 3]) for i in range(3)):
                    continue
                if not any(g in layer_rows and frozenset((f, g)) not in self.fan_forbid
                           and frozenset((f, g)) not in fold_pairs and self._pair_ok(f, g)
                           for g in self._edge_neighbours(f)):
                    any_undone = self._fan4_undo(k) or any_undone
                    break
        rows = {int(g) for key in ("OE", "IE") for g in self.layers[key][self.layer_idx]}
        rows = {g for g in rows if self.live(g) and g not in self.consumed}
        self.fan_forbid |= fold_pairs
        for f in rows:
            self.fan_forbid |= {frozenset((f, g)) for g in self._edge_neighbours(f)
                                if g > f and g in rows and not self._pair_ok(f, g)}
        self.unroutable = {g for g in rows
                           if not any(self.is_ring_vert(v) for v in self.tri_row(g))}
        return any_undone

    def fan_strands(self, ga: int, gb: int) -> bool:
        """Merging rows ``ga`` and ``gb`` would take the last live partner of
        another free fan tri or unroutable tri (strand mask for merges outside
        the matcher)."""
        pair = {ga, gb}
        near = {f for g in pair for f in self._edge_neighbours(g)} - pair
        for f in near & (self.fan_rows | self.unroutable):
            part = {x for x in self._edge_neighbours(f)
                    if frozenset((f, x)) not in self.fan_forbid}
            if part and part <= pair:
                return True
        return False

    def fan_matcher_rules(self, glob: np.ndarray, layer_conn: np.ndarray) -> dict:
        """Keyword arguments for ``match_layer_heuristic`` that carry the
        fan rules (forbid, strand masking, route first) for this layer."""
        return dict(forbid_pairs=set(self.fan_forbid),
                    fan_rows=self.fan_rows | self.unroutable,
                    pair_ok=lambda x, y: self._pair_ok(int(glob[x]), int(glob[y])))

    # -- closing a stranded triangle by moving it (fan mode) --------------------

    REMATCH_DEPTH = 12

    def _rematch_steps(self, r: int, tri: List[int], used: Set[int], floor: float):
        """Ways to pair CCW triangle ``tri`` across one of its edges.

        Yields ``(worst, quad, qi, rest)``. With ``qi`` None the partner is the
        free row ``rest`` of this layer. Otherwise ``tri`` takes a corner
        triangle of quad ``qi``: ``quad`` replaces it and the triangle ``rest``
        is left over. Every new element is convex with corner sines above
        ``floor``. Fan nodes keep their valence: the two corners whose element
        count changes must not be fan nodes, and a quad on the ring next to a
        fan stays as it is."""
        fan = self.fan_tris
        for i in range(3):
            x, y, o = tri[i], tri[(i + 1) % 3], tri[(i + 2) % 3]
            for kind, e in self.elems_on_edge(x, y):
                if kind == "t":
                    if (e == r or e in self.consumed
                            or self.elem_layer.get(e, (-1,))[0] != self.layer_idx
                            or any(v in fan for v in set(tri) & set(self.tri_row(e)))):
                        continue
                    quad, worst = self._merge_quad(tri, self.tri_row(e))
                    if worst > floor:
                        yield worst, quad, None, e
                    continue
                Q = self._ccw(self.elem_verts(("q", e)))
                k = Q.index(y)
                if (e in used or Q[(k + 1) % 4] != x
                        or any(v in fan and self.is_ring_vert(v) for v in Q)):
                    continue
                q2, q3 = Q[(k + 2) % 4], Q[(k + 3) % 4]
                for loses, gains, rest in ((y, q3, [x, q2, q3]), (x, q2, [y, q2, q3])):
                    if loses in fan or gains in fan or o in rest:
                        continue
                    quad = [x, gains, y, o]
                    worst = min(float(_corner_sines(self.poly(quad)).min()),
                                float(_corner_sines(self.poly(rest)).min()))
                    if (worst > floor and _signed_area(self.poly(quad)) > 0.0
                            and _signed_area(self.poly(rest)) > 0.0):
                        yield worst, quad, e, rest

    def _close_by_rematch(self, r: int, floor: float) -> bool:
        """Close row ``r`` when it has no partner and routing cannot close it.

        ``r`` takes a corner triangle from a neighbour quad. The triangle left
        over pairs with a free triangle, is routed on the ring, or takes a
        corner triangle from the next quad in the same way: the unpaired
        triangle walks through the mesh until it can be closed. The shortest
        walk wins, then the best worst corner. Nothing changes when no walk of
        at most ``REMATCH_DEPTH`` steps works."""
        st = self.fan_stats
        start = self.tri_row(r)
        states = [(1.0, self._ccw(start), [])]
        seen = {frozenset(start)}
        for _ in range(self.REMATCH_DEPTH):
            ends, nxt = [], []
            for worst, tri, path in states:
                for w, quad, qi, rest in self._rematch_steps(
                        r, tri, {p[0] for p in path}, floor):
                    step = (min(worst, w), rest, path + [(qi, quad)])
                    if qi is None:
                        ends.append(step)
                    elif frozenset(rest) not in seen:
                        seen.add(frozenset(rest))
                        nxt.append(step)
                        if any(self.is_ring_vert(v) for v in rest):
                            ends.append(step)
            for _, rest, path in sorted(ends, key=lambda e: -e[0]):
                if self._apply_rematch(r, rest, path):
                    st["rematch"] = st.get("rematch", 0) + 1
                    return True
            states = nxt
        st["rematch_fail"] = st.get("rematch_fail", 0) + 1
        return False

    def _apply_rematch(self, r: int, rest, path) -> bool:
        """Apply one walk of ``_close_by_rematch``; put every quad and row
        ``r`` back and return False when the last triangle cannot be routed."""
        if path[-1][0] is None:  # ``rest`` is a free row: pair with it
            for qi, quad in path[:-1]:
                self.work.set_quad(qi, quad)
            self.work.add_quad(np.array(path[-1][1], dtype=int))
            self.retire_tri(r)
            self.retire_tri(rest)
            self.consumed.add(rest)
            self.dirty = True
            return True
        row = self.tri_row(r)
        saved = [(qi, self.work.quads[qi].copy()) for qi, _ in path]
        for qi, quad in path:
            self.work.set_quad(qi, quad)
        self._write_tri(r, rest)
        a, b, c = rest
        sides = ((a, b, c), (b, c, a), (c, a, b))
        if self._route_gated(r, sides, [s for s in sides if self.is_ring_edge(s[0], s[1])]):
            return True
        for qi, quad in saved:
            self.work.set_quad(qi, quad)
        self._write_tri(r, row)
        return False

    def _fan(self, r: int, b: int, start: int) -> Optional[Tuple[int, List[Tuple[str, int]]]]:
        """Walk the elements around ``b`` from triangle ``r`` across edge
        ``(b, start)`` until a ring edge ``(b, s)``. Returns ``(s, elems)``
        or ``None`` when the walk is non-manifold, open, or too long."""
        prev: Tuple[str, int] = ("t", r)
        cur = start
        elems: List[Tuple[str, int]] = []
        for _ in range(self.MAX_FAN):
            if self.is_ring_edge(b, cur):
                return (cur, elems) if elems else None
            nxt_elems = [e for e in self.elems_on_edge(b, cur) if e != prev]
            if len(nxt_elems) != 1:
                return None
            el = nxt_elems[0]
            if el == ("t", r) or el in elems:
                return None
            vs = self.elem_verts(el)
            if vs.count(b) != 1:
                return None
            k = len(vs)
            i = vs.index(b)
            nbrs = [vs[(i - 1) % k], vs[(i + 1) % k]]
            if cur not in nbrs:
                return None
            nxt = nbrs[1] if nbrs[0] == cur else nbrs[0]
            elems.append(el)
            prev, cur = el, nxt
        return None

    def _outer_sector(self, b: int, s: int, t1: int) -> Optional[Tuple[List[int], List[int]]]:
        """Triangles of the layer outside that touch ``b``, walked from ring
        edge ``(b, s)`` (MATLAB edgeInsertion.m:L150-L153). Returns
        ``(rows, w)`` with ``rows[i] = (b, w[i], w[i+1])`` up to orientation,
        ``w[0] = s``. Only the sector next to ``(b, s)`` is taken; ``None``
        when the walk closes on itself or does not stay manifold."""
        lay = self.elem_layer.get(t1)
        li = lay[0] if lay is not None else None
        rows, w = [t1], [s]
        cur = t1
        for _ in range(self.MAX_FAN):
            third = [v for v in self.tri_row(cur) if v not in (b, w[-1])]
            if len(third) != 1:
                return None
            w.append(third[0])
            if third[0] == s:
                return None
            nxt = [t for t in self.outer_tris_on_edge(b, third[0])
                   if t not in rows and self.elem_layer.get(t, (None,))[0] == li]
            if not nxt:
                return rows, w
            if len(nxt) > 1:
                return None
            rows.append(nxt[0])
            cur = nxt[0]
        return None

    def _vertex_split_plans(self, r: int, b: int, p: int, q: int) -> List[dict]:
        """Every valid way to close CCW triangle ``(b, p, q)`` whose ring
        contact is vertex ``b`` (MATLAB edgeInsertion CASE 1 / 2).

        A new vertex ``n`` goes on ring edge ``(b, s)`` of one side; ``b`` ->
        ``n`` in the elements between the triangle and that edge. In layer
        ``L > 0`` the triangles of the layer outside that touch ``b`` are
        re-triangulated as two fans (from ``n`` and from ``b``) plus one
        bridge triangle ``(n, b, w)`` (edgeInsertion.m:L150-L218); every bridge
        vertex ``w`` with valid triangles is a candidate. ``b`` is not moved,
        and the split fraction is chosen by quality (see MAPPING.md)."""
        plans: List[dict] = []
        if b in self.fan_tris:
            return plans  # a split at a fan node would change its valence (#133)
        N = self._NEW
        for side, start in (("A", p), ("B", q)):
            fan = self._fan(r, b, start)
            if fan is None:
                continue
            s, elems = fan
            ok, outer = self._ring_target(b, s)
            if not ok:
                continue
            sector = None
            if outer is not None:
                sector = self._outer_sector(b, s, outer)
                if sector is None:
                    continue
            pb, ps = self.xy(b), self.xy(s)
            olds = []
            for el in elems:
                vs = self.elem_verts(el)
                sign = 1.0 if _signed_area(self.poly(vs)) >= 0.0 else -1.0
                olds.append((vs, sign, sign * _corner_sines(self.poly(vs))))
            quad = [b, N, p, q] if side == "A" else [b, p, q, N]
            # Bridge candidates (outer triangles in polygon order n, w0..wk, b).
            bridges: List[Tuple[int, List[List[int]]]] = []
            if sector is not None:
                rows, w = sector
                k = len(rows)
                sw_matlab = (k + 3) // 2 - 1  # switchVertID - 1 (edgeInsertion.m:L180)
                s_li = self.elem_layer.get(rows[0], (self.layer_idx - 1,))[0]
                if s_li == 0:
                    ov = self.dom_bdy_verts
                else:
                    ov = self._ring_verts(s_li)
                for sw in range(1, k + 1):
                    if w[sw] in self.fan_tris:
                        continue  # the bridge would add a triangle at a fan node
                    new = ([[N, w[j], w[j + 1]] for j in range(sw)]
                           + [[w[j], w[j + 1], b] for j in range(sw, k)]
                           + [[N, w[sw], b]])
                    # Port guard (not in MATLAB): every new triangle keeps a
                    # vertex on the outer ring of its layer. A triangle with
                    # no ring contact cannot be closed when its layer is
                    # swept and would stay as an interior triangle.
                    if any(not any(v in ov for v in tri) for tri in new):
                        continue
                    bridges.append((sw, new))
                if not bridges:
                    continue
            else:
                sw_matlab = 0
                bridges.append((0, []))
            removed_base = [("t", [b, p, q])] + [
                ("q" if el[0] == "q" else "t", vs) for el, (vs, _, _) in zip(elems, olds)]
            added_base = [("q", quad)] + [
                ("q" if el[0] == "q" else "t", [N if v == b else v for v in vs])
                for el, (vs, _, _) in zip(elems, olds)]
            if sector is not None:
                removed_base += [("t", self.tri_row(t)) for t in sector[0]]
                old_min = min(float(_corner_sines(self._ccw_poly(self.tri_row(t))).min())
                              for t in sector[0])
                psign = 1.0 if _signed_area(self.poly([b, sector[1][0], sector[1][1]])) >= 0.0 else -1.0
            costs = {sw: self._valence_cost(removed_base,
                                            added_base + [("t", tri) for tri in nw],
                                            new_on_bdy=outer is None)
                     for sw, nw in bridges}
            for t in self.SPLIT_FRACTIONS:
                pn = pb + t * (ps - pb)
                xy = (lambda v, pn=pn: pn if v == N else self.xy(v))
                worst = np.inf
                valid = True
                for vs, sign, o_sin in olds:
                    poly = np.array([pn if v == b else self.xy(v) for v in vs])
                    if sign * _signed_area(poly) <= 0.0:
                        valid = False
                        break
                    n_sin = sign * _corner_sines(poly)
                    convex = o_sin > 0.0
                    if np.any(n_sin[convex] <= np.minimum(self.MIN_SINE, o_sin[convex])):
                        valid = False
                        break
                    if convex.any():
                        worst = min(worst, float(n_sin[convex].min()))
                if not valid:
                    continue
                quad_pts = np.array([xy(v) for v in quad])
                if _signed_area(quad_pts) <= 0.0:
                    continue
                q_sin = _corner_sines(quad_pts)
                if q_sin.min() <= self.MIN_SINE:
                    continue
                worst = min(worst, float(q_sin.min()))
                for sw, new in bridges:
                    w_tri = worst
                    if sw >= 2:  # sw == 1 is the plain split of (b, s, w1) at n
                        bad = False
                        for tri in new:
                            tp = np.array([xy(v) for v in tri])
                            if psign * _signed_area(tp) <= 0.0:
                                bad = True
                                break
                            ts = psign * _corner_sines(tp)
                            if ts.min() <= min(self.MIN_SINE, old_min):
                                bad = True
                                break
                            w_tri = min(w_tri, float(ts.min()))
                        if bad:
                            continue
                    cost = costs[sw]
                    plans.append({
                        "op": "vsplit", "r": r, "bpq": (b, p, q), "side": side,
                        "s": s, "elems": elems, "outer": outer, "pn": pn,
                        "sector": sector, "sw": sw, "new": new,
                        "worst": w_tri, "cost": cost,
                        "pref": 0 if sw == sw_matlab else 1,
                    })
        return plans

    def _ccw_poly(self, verts: List[int]) -> np.ndarray:
        return self.poly(self._ccw(verts))

    def _apply_vertex_split(self, plan: dict) -> None:
        """MATLAB edgeInsertion bookkeeping for the chosen candidate.

        - ``b`` -> ``n`` in the elements on the chosen side (L127-L136,
          L238-L240); quad to the output (L139-L145).
        - ``r`` split in Domain on quad diagonal 2-4 (L224-L228, splitQuad.m:
          L21-L22); ``r`` keeps its list; the appended half goes to IE of
          this layer iff it has <= 1 vertex in newBoundaryVerts (L225-L234).
        - CASE 2 (layer > 0): the outer sector is replaced by the two fans and
          the bridge; the old rows are overwritten (OE ones first, then IE),
          the extra row is appended; a new triangle is OE iff exactly one of
          its vertices is in newBoundaryVerts, else IE (L197-L218). ``n`` joins
          OV of this layer and IV of the layer outside (L213-L214).
        - CASE 1 (layer 0): the domain-boundary edge ``(b, s)`` is split.
        """
        b, p, q = plan["bpq"]
        r, s, side = plan["r"], plan["s"], plan["side"]
        n = self.work.add_point(np.append(plan["pn"], 0.0))
        for el in plan["elems"]:
            self.replace_vertex(el, b, n)
        quad = [b, n, p, q] if side == "A" else [b, p, q, n]
        self.work.add_quad(np.array(quad, dtype=int))
        # MATLAB form [V1 V2 V3 V4] = [tbVertID V2 V3 npID] (edgeInsertion.m:L145).
        v1, v2, v3, v4 = (b, q, p, n) if side == "A" else (b, p, q, n)
        sector = plan["sector"]
        s2 = sector[1][-1] if sector is not None else None
        nbv = {s, n, b} | ({s2} if s2 is not None else set())
        nid = self._shadow_split(r, [v1, v2, v4], [v2, v3, v4])
        self._set_kind(nid, self.layer_idx,
                       "IE" if sum(v in nbv for v in (v2, v3, v4)) <= 1 else None)
        if sector is None:
            self.split_ring_edge(b, s, n, None)
        else:
            rows, _ = sector
            li = self.elem_layer.get(rows[0], (self.layer_idx - 1,))[0]
            old = sorted(rows, key=lambda t: (self.elem_layer.get(t) != (li, "OE"), t))
            self._list_drop("OE", li, old)
            self._list_drop("IE", li, old)
            new = [[n if v == self._NEW else v for v in tri] for tri in plan["new"]]
            ids = []
            for t, tri in zip(old, new[:len(old)]):
                self._write_tri(t, self._ccw(tri))
                ids.append(t)
            for tri in new[len(old):]:
                ids.append(self._append_tri(self._ccw(tri)))
            for t, tri in zip(ids, new):
                kind = "OE" if sum(v in nbv for v in tri) == 1 else "IE"
                self._set_kind(t, li, kind)
            self._ring_vertex_lists(n)
            # The rows of the sector were rewritten in place: a fan triangle can
            # now be another row (#133).
            self._retrack_fans([v for v in sector[1] if v in self.fan_tris])
        self.dirty = True

    def vertex_split(self, r: int, b: int, p: int, q: int) -> bool:
        """Close CCW triangle ``(b, p, q)`` whose only ring contact is vertex
        ``b`` (see ``_vertex_split_plans``); the candidate with the lowest
        valence cost, then the best worst corner, wins."""
        plan = self._pick(self._vertex_split_plans(r, b, p, q))
        if plan is None:
            return False
        self._apply_vertex_split(plan)
        return True

    # -- last-resort closer: MATLAB edgeInsertion CASE 1 / 2 (ruling 2026-11-04)

    # edgeInsertion.m:L63-L65: del = D / 3, t = del / D. npID goes 1/3 along
    # the first ring edge and tbVertID moves 1/3 along the second one.
    INSERT_FRACTION = 1.0 / 3.0

    def _star(self, v: int) -> List[Tuple[str, int]]:
        """Every live quad and triangle that has vertex ``v``."""
        return ([("q", qi) for qi in sorted(self.work.quads_with(v))]
                + [("t", t) for t in sorted(self.v2t.get(v, ())) if self.live(t)])

    @staticmethod
    def _angle_at(pts: np.ndarray, i: int, sign: float) -> float:
        """Interior angle in (0, 2 pi) at corner ``i`` of a polygon with
        orientation ``sign``; reflex corners are kept, not folded."""
        k = pts.shape[0]
        e1 = pts[(i + 1) % k] - pts[i]
        e2 = pts[(i - 1) % k] - pts[i]
        ang = float(np.arctan2(e1[0] * e2[1] - e1[1] * e2[0], e1 @ e2))
        return (sign * ang) % (2.0 * np.pi)

    @staticmethod
    def _quad_simple(pts: np.ndarray) -> bool:
        """False for a self-intersecting (bowtie) quad."""
        def cr(o, p, q):
            return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

        def cross(a, b, c, d):
            return ((cr(c, d, a) > 0) != (cr(c, d, b) > 0)
                    and (cr(a, b, c) > 0) != (cr(a, b, d) > 0))

        return not (cross(pts[0], pts[1], pts[2], pts[3])
                    or cross(pts[1], pts[2], pts[3], pts[0]))

    def _b_fixed(self, b: int, s_np: int, s_mv: Optional[int]) -> bool:
        """``b`` must keep its position. MATLAB has no fixed vertex in
        edgeInsertion (CASE 1 moves a domain-boundary vertex, L133). The port
        never moves an original domain-boundary vertex (``preserve_boundary``
        and tests/test_no_interior_tris.py), nor a domain-boundary vertex that
        a layer > 0 ring passes through. A boundary vertex the sweep inserted
        may slide along the boundary only where the boundary is straight."""
        if b in self.orig_bdy_verts or b in self.fan_nodes:
            return True
        if b not in self.dom_bdy_verts:
            return False
        if self.layer_idx > 0 or s_mv is None:
            return True
        pb = self.xy(b)
        e1, e2 = self.xy(s_np) - pb, self.xy(s_mv) - pb
        n = float(np.hypot(*e1) * np.hypot(*e2))
        return not (n > 0.0 and abs(e1[0] * e2[1] - e1[1] * e2[0]) <= 1e-12 * n
                    and float(e1 @ e2) < 0.0)

    def _insertion_plans(self, r: int, b: int, p: int, q: int) -> List[dict]:
        """MATLAB edgeInsertion CASE 1 / 2 for CCW triangle ``(b, p, q)``
        with ring vertex ``b``, with no angle gate.

        For each side order (npID side, moved side): ``n`` goes 1/3 along the
        ring edge ``(b, s)`` of the npID side (edgeInsertion.m:L63-L67, L132)
        and the elements on that side take ``n`` for ``b`` (L123-L128,
        L136, L238-L240). ``b`` moves 1/3 along the ring edge ``(b, s2)`` of
        the other side (L133); a fixed ``b`` (``_b_fixed``) stays put. In
        layer ``L > 0`` the outer sector is re-triangulated as two fans and
        one bridge (L147-L218), MATLAB's switchVertID (L180) first.

        A candidate is kept only if it inverts nothing: every element it
        rewrites or moves keeps a positive orientation, no quad is a bowtie,
        and the corner angles at ``n`` and ``b`` still close (2 pi inside,
        pi on the boundary for ``n``, the old total for ``b``), so nothing
        folds over."""
        plans: List[dict] = []
        if b in self.fan_tris:
            return plans  # a split at a fan node would change its valence (#133)
        N = self._NEW
        st = self.insert_stats
        fans = {"A": self._fan(r, b, p), "B": self._fan(r, b, q)}
        for side in ("A", "B"):
            fan = fans[side]
            if fan is None:
                continue
            s, elems = fan
            ok, outer = self._ring_target(b, s)
            if not ok:
                continue
            sector = None
            if outer is not None:
                sector = self._outer_sector(b, s, outer)
                if sector is None:
                    continue
            other = fans["B" if side == "A" else "A"]
            s_mv = other[0] if other is not None else None
            if sector is not None:
                if s_mv is not None and s_mv != sector[1][-1]:
                    continue  # the two walks around b disagree: non-manifold
                s_mv = sector[1][-1]
            fixed = self._b_fixed(b, s, s_mv)
            if not fixed and s_mv is None:
                continue
            pb = self.xy(b)
            f = self.INSERT_FRACTION
            pn = (1.0 - f) * pb + f * self.xy(s)  # L66-L67, first row
            pb2 = pb if fixed else (1.0 - f) * pb + f * self.xy(s_mv)  # second row
            quad = [b, N, p, q] if side == "A" else [b, p, q, N]
            star = self._star(b)
            sector_rows = set(sector[0]) if sector is not None else set()
            gone = {("t", r)} | set(elems) | {("t", t) for t in sector_rows}
            bridges: List[Tuple[int, List[List[int]], bool]] = []
            if sector is not None:
                rows, w = sector
                k = len(rows)
                sw_matlab = (k + 3) // 2 - 1  # switchVertID - 1 (L180)
                s_li = self.elem_layer.get(rows[0], (self.layer_idx - 1,))[0]
                ov = self.dom_bdy_verts if s_li == 0 else self._ring_verts(s_li)
                for sw in range(1, k + 1):
                    if w[sw] in self.fan_tris:
                        continue  # the bridge would add a triangle at a fan node
                    new = ([[N, w[j], w[j + 1]] for j in range(sw)]
                           + [[w[j], w[j + 1], b] for j in range(sw, k)]
                           + [[N, w[sw], b]])
                    guard = all(any(v in ov for v in tri) for tri in new)
                    bridges.append((sw, new, guard))
                psign = 1.0 if _signed_area(self.poly([b, w[0], w[1]])) >= 0.0 else -1.0
            else:
                sw_matlab = 0
                bridges.append((0, [], True))
                psign = 1.0

            def xy(v, pn=pn, pb2=pb2):
                if v == N:
                    return pn
                return pb2 if v == b else self.xy(v)

            # Elements rewritten on the npID side and the ones that only move.
            checks: List[Tuple[List[int], float]] = [(quad, 1.0)]
            for el in elems:
                vs = self.elem_verts(el)
                sign = 1.0 if _signed_area(self.poly(vs)) >= 0.0 else -1.0
                checks.append(([N if v == b else v for v in vs], sign))
            kept_b = []
            for el in star:
                if el in gone:
                    continue
                vs = self.elem_verts(el)
                sign = 1.0 if _signed_area(self.poly(vs)) >= 0.0 else -1.0
                kept_b.append((vs, sign))
                if not fixed:
                    checks.append((vs, sign))
            b_total = 0.0
            for el in star:
                vs = self.elem_verts(el)
                sign = 1.0 if _signed_area(self.poly(vs)) >= 0.0 else -1.0
                b_total += self._angle_at(self.poly(vs), vs.index(b), sign)
            n_total = 2.0 * np.pi if outer is not None else np.pi

            def bad(polys) -> bool:
                for vs, sign in polys:
                    pts = np.array([xy(v) for v in vs])
                    if sign * _signed_area(pts) <= 0.0:
                        return True
                    if len(vs) == 4 and not self._quad_simple(pts):
                        return True
                return False

            if bad(checks):
                st["inverted_variant"] = st.get("inverted_variant", 0) + len(bridges)
                continue
            removed = [("t", [b, p, q])] + [
                ("q" if el[0] == "q" else "t", self.elem_verts(el)) for el in elems]
            added = [("q", quad)] + [
                ("q" if el[0] == "q" else "t", vs)
                for el, (vs, _) in zip(elems, checks[1:], strict=False)]
            if sector is not None:
                removed += [("t", self.tri_row(t)) for t in sector[0]]
            for sw, new, guard in bridges:
                tri_checks = [(tri, psign) for tri in new]
                if bad(tri_checks):
                    st["inverted_variant"] = st.get("inverted_variant", 0) + 1
                    continue
                polys = checks + tri_checks
                at_n = sum(self._angle_at(np.array([xy(v) for v in vs]), vs.index(N), sg)
                           for vs, sg in polys if N in vs)
                at_b = sum(self._angle_at(np.array([xy(v) for v in vs]), vs.index(b), sg)
                           for vs, sg in [(quad, 1.0)] + kept_b + tri_checks if b in vs)
                if abs(at_n - n_total) > 1e-6 or abs(at_b - b_total) > 1e-6:
                    st["folded_variant"] = st.get("folded_variant", 0) + 1
                    continue
                worst = min(float(_corner_sines(
                    np.array([xy(v) for v in (vs if sg > 0 else vs[::-1])])).min())
                    for vs, sg in polys)
                cost = self._valence_cost(removed, added + [("t", t) for t in new],
                                          new_on_bdy=outer is None)
                convex = bool(_corner_sines(np.array([xy(v) for v in quad])).min() > 0.0)
                plans.append({
                    "op": "insert", "r": r, "bpq": (b, p, q), "side": side,
                    "s": s, "elems": elems, "outer": outer, "pn": pn,
                    "pb": None if fixed else pb2, "sector": sector, "sw": sw,
                    "new": new, "worst": worst, "cost": cost, "guard": guard,
                    "convex": convex,
                    "pref": 0 if sw == sw_matlab else 1,
                })
        return plans

    def close_by_insertion(self, r: int) -> bool:
        """Last resort before a leftover triangle is given up: MATLAB
        removeTrianglesFun.m:L63-L71 sends a triangle with a ring vertex and
        no ring edge to edgeInsertion(1 | 2), which never refuses. Every ring
        vertex of the triangle is tried (``_insertion_plans``). Preference:
        bridges that pass the port guard (item 58), then the lowest valence
        cost, then MATLAB's switchVertID, then the best worst corner. With no
        candidate that inverts nothing the triangle stays, and
        ``close_interior_tris`` walks it out after the sweep."""
        st = self.insert_stats
        st["attempt"] = st.get("attempt", 0) + 1
        tri = self.tri_row(r)
        if _signed_area(self.poly(tri)) < 0.0:
            tri = tri[::-1]
        a, b, c = tri
        plans: List[dict] = []
        ring = False
        for x, y, z in ((a, b, c), (b, c, a), (c, a, b)):
            if self.is_ring_vert(x):
                ring = True
                plans += self._insertion_plans(r, x, y, z)
        if not plans:
            key = "no_ring_vertex" if not ring else "no_valid_candidate"
            st[key] = st.get(key, 0) + 1
            self.insert_failed.append(int(r))
            return False
        plan = min(enumerate(plans), key=lambda ip: (
            not ip[1]["guard"], not ip[1]["convex"], round(ip[1]["cost"], 9), ip[1]["pref"],
            -ip[1]["worst"], ip[0]))[1]
        if plan["pb"] is not None:
            self._set_xy(plan["bpq"][0], plan["pb"])  # edgeInsertion.m:L133
            st["moved_b"] = st.get("moved_b", 0) + 1
        else:
            st["fixed_b"] = st.get("fixed_b", 0) + 1
        if not plan["guard"]:
            st["guard_violated"] = st.get("guard_violated", 0) + 1
        self._apply_vertex_split(plan)
        st["closed"] = st.get("closed", 0) + 1
        return True

    def route(self, r: int, refuse_boundary_merge: bool) -> Optional[bool]:
        """Conforming ``removeTrianglesFun``: see ``route_leftover_tri``.

        MATLAB removeTrianglesFun.m:L57-L71 bisects a triangle with a ring
        edge, else closes it by a vertex split. Here a valid bisection and
        every valid vertex split compete in one pool and the lowest
        valence cost wins (bisection first on a tie);
        else the best vertex split; then a flat midpoint bisection; the last
        resort is MATLAB's ungated edgeInsertion (``close_by_insertion``)."""
        if not self.live(r):
            return None
        tri = self.tri_row(r)
        if _signed_area(self.poly(tri)) < 0.0:
            tri = tri[::-1]
        a, b, c = tri
        sides = ((a, b, c), (b, c, a), (c, a, b))
        ring = [s for s in sides if self.is_ring_edge(s[0], s[1])]
        if self.layer_idx == 0 and len(ring) >= 2 and refuse_boundary_merge:
            return False  # #98 option A: leave as a boundary triangle
        if self._route_gated(r, sides, ring):
            return True
        if self.fan_valence4 and self._close_by_rematch(r, self.MIN_SINE):
            return True
        plan = self._pick([p for p in (self._bisect_plan(r, x, y, z, flat_ok=True)
                                       for x, y, z in ring) if p is not None])
        if plan is not None:
            self._apply_bisect(plan)
            return True
        if self.fan_valence4 and self._close_by_rematch(r, 0.0):
            return True
        if self.close_by_insertion(r):
            return True
        return None

    def _route_gated(self, r: int, sides, ring) -> bool:
        """The routing steps that keep every corner above ``MIN_SINE``: the
        best of all bisections and vertex splits, else the best vertex split.
        ``sides`` are the three rotations of the CCW triangle, ``ring`` the
        ones whose first edge is a ring edge."""
        # Port tie-break: longest ring edge first (MATLAB takes the first one).
        lengths = {s: float(np.hypot(*(self.xy(s[0]) - self.xy(s[1])))) for s in ring}
        longest = max(lengths.values(), default=0.0) or 1.0
        ring = sorted(ring, key=lambda s: -round(lengths[s] / longest, 9))
        # Valence ruling: a bisection and every vertex split of this
        # triangle compete in one pool (MATLAB tries bisection first).
        plans = [p for p in (self._bisect_plan(r, x, y, z) for x, y, z in ring)
                 if p is not None]
        if plans:
            for x, y, z in sides:
                if self.is_ring_vert(x):
                    plans += self._vertex_split_plans(r, x, y, z)
            plan = self._pick(plans)
            if plan["op"] == "bisect":
                if (self.fan_valence4 and plan["outer"] is not None
                        and self._fan4(r, *plan["abc"], plan["outer"])):
                    return True
                self._apply_bisect(plan)
            else:
                self._apply_vertex_split(plan)
            return True
        plans: List[dict] = []
        for x, y, z in sides:
            if self.is_ring_vert(x):
                plans += self._vertex_split_plans(r, x, y, z)
        plan = self._pick(plans)
        if plan is None:
            return False
        self._apply_vertex_split(plan)
        return True


def route_leftover_tri(
    domain: CHILmesh,
    work: WorkingMesh,
    tri_elem_id: int,
    layer_idx: int,
    on_mesh_boundary: bool,
    can_remove_edges: bool,
    sub_b_edge_set: set,
    sub_b_vert_set: set,
    refuse_boundary_merge: bool = False,
    preserve_boundary_verts: bool = False,
    ctx: Optional[SweepContext] = None,
) -> Optional[bool]:
    """Apply the right sub-op given tri's boundary-edge count.

    Mirrors MATLAB ``removeTrianglesFun`` switch. ``sub_b_edge_set`` is the
    set of sub-mesh boundary edge IDs in *parent* indexing; ``sub_b_vert_set``
    likewise for verts.

    Returns ``True`` if the tri was converted (paired, cleared, or consumed in
    place), ``False`` if it was refused (left as a boundary triangle) because
    ``refuse_boundary_merge`` is set, and ``None`` if no sub-op applied and the
    tri is unchanged. The caller passes unchanged tris on to the closing pass.

    A boundary-edge collapse (``edgeRemoval``) is replaced by a boundary-edge
    bisection when the collapse would merge two vertices of an emitted quad;
    the collapse would turn that quad into a triangle, or when
    ``preserve_boundary_verts`` is set (a collapse would move two original
    boundary vertices).

    With ``ctx`` (the per-layer sweep), the tri is classified on its live
    outer ring instead of ``sub_b_edge_set`` / ``sub_b_vert_set``, and every
    op keeps the mesh conforming: a ring-edge bisection splits the element
    across the edge, and a tri that touches the ring at one vertex is closed
    by a vertex split (``SweepContext.vertex_split``). Edges are never
    collapsed. ``None`` leaves the tri for the closing passes.
    """
    if ctx is not None:
        return ctx.route(tri_elem_id, refuse_boundary_merge)
    # #130: no legacy dispatch. A caller without a sweep gets a one-shot
    # SweepContext on the whole domain; ``layer_idx`` picks the ring (layer 0:
    # the domain boundary). ``on_mesh_boundary``, ``can_remove_edges``,
    # ``sub_b_edge_set``, ``sub_b_vert_set`` and ``preserve_boundary_verts``
    # are kept for the signature only: the live path classifies on the ring
    # and never collapses an edge.
    from .tri2quad import _boundary_edge_set

    cl = np.asarray(domain.connectivity_list)[:, :3].astype(int)
    tris = np.array([row for row in cl if len(set(row.tolist())) == 3], dtype=int)
    saved_layers = domain.layers
    one_shot = SweepContext(domain, work, set(), set(), _boundary_edge_set(tris))
    try:
        one_shot.layer_idx = int(layer_idx)
        out = one_shot.route(int(tri_elem_id), refuse_boundary_merge)
        # Points only: the Domain halves stay (MATLAB keeps them); no retire.
        work.flush_points_to_domain(domain)
    finally:
        domain.layers = saved_layers
    return out


# ── T019 — isolated-tri handling ─────────────────────────────────────────────

def handle_isolated_tris(
    layer_conn: np.ndarray,
    layer_global_ids: np.ndarray,
    consumed: set,
    pts: np.ndarray,
    work: WorkingMesh,
) -> set:
    """Pair remaining isolated tris in a layer via edge-swap fixup (CR-5, p66).

    After the main pairing sweep, some tris may be isolated (no eligible
    neighbour in the same layer). For each such tri, attempt walk_isolated_tri
    to flip its neighbourhood so it gains a pairable neighbour, then merge.

    Thesis CR-5 (p66): intentional vertex-pairing + post-match edge-swap fixup.
    Returns the set of newly consumed global IDs.
    """
    from ._recombine import walk_isolated_tri

    adj: dict = {}
    edge2tris: dict = {}
    for i, row in enumerate(layer_conn):
        a, b, c = int(row[0]), int(row[1]), int(row[2])
        for e in (tuple(sorted((a, b))), tuple(sorted((b, c))), tuple(sorted((a, c)))):
            edge2tris.setdefault(e, []).append(i)
    for tris_list in edge2tris.values():
        if len(tris_list) == 2:
            adj.setdefault(tris_list[0], []).append(tris_list[1])
            adj.setdefault(tris_list[1], []).append(tris_list[0])

    global_to_local = {int(g): i for i, g in enumerate(layer_global_ids)}
    local_consumed = set(
        global_to_local[g] for g in consumed if g in global_to_local
    )

    work.tris = [row.copy() for row in layer_conn]
    newly_consumed: set = set()

    n = len(layer_conn)
    for li in range(n):
        if li in local_consumed:
            continue
        nbs = [nb for nb in adj.get(li, []) if nb not in local_consumed]
        if nbs:
            continue  # has neighbour — will be handled by main sweep
        # Isolated: attempt walk.
        walk_isolated_tri(work, li, pts, max_hops=4)
        # Refresh adjacency for this tri after potential flip.
        tri_new = work.tris[li]
        if tri_new is None:
            continue
        a, b, c = int(tri_new[0]), int(tri_new[1]), int(tri_new[2])
        new_nbs = []
        for e in (tuple(sorted((a, b))), tuple(sorted((b, c))), tuple(sorted((a, c)))):
            for nb in edge2tris.get(e, []):
                if nb != li and nb not in local_consumed:
                    new_nbs.append(nb)
        if not new_nbs:
            continue
        nb = new_nbs[0]
        # Merge li + nb → quad.
        try:
            va_set = set(int(v) for v in work.tris[li][:3])
            vb_set = set(int(v) for v in work.tris[nb][:3])
            shared = list(va_set & vb_set)
            if len(shared) != 2:
                continue
            unique_a = list(va_set - vb_set)[0]
            unique_b = list(vb_set - va_set)[0]
            s1, s2 = shared
            quad = np.array([unique_a, s1, unique_b, s2], dtype=int)
            work.add_quad(quad)
            local_consumed.add(li)
            local_consumed.add(nb)
            ga = int(layer_global_ids[li])
            gb = int(layer_global_ids[nb])
            newly_consumed.add(ga)
            newly_consumed.add(gb)
        except (IndexError, ValueError):
            continue

    return newly_consumed
