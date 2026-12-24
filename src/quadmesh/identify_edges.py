"""Identify interior edges to remove in a layer, merging tri pairs to quads.

Port of MATLAB ``identifyEdgesFun_v2``. Walks each layer's outer-vertex path
and flags interior edges for removal so the two tris sharing each flagged edge
can be merged into a quad. At each path vertex, all interior edges between the
up- and down-path boundary edges are taken; elem/edge flagging prevents any
triangle from being merged twice.

Outputs go to the caller (typically the tri2quad sweep), which then performs
the merges and routes remaining tris through edge-insertion/bisection/removal.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import numpy as np

from chilmesh import CHILmesh
from chilmesh.layer_paths import paths_on_outer_vertices


@dataclass
class LayerEdgeSelection:
    """Output of one layer's identify_edges pass.

    Fields are wrt the *subdomain* (a CHILmesh of just this layer's OE+IE
    elements) unless noted.
    """

    sub_mesh: CHILmesh
    elem_ids_global: np.ndarray  # Layer's elem IDs in the parent Domain.
    boundary_edge_ids: np.ndarray  # Boundary edges of subdomain (outer ring only).
    boundary_vert_ids_global: np.ndarray  # Boundary verts (parent indexing).
    removed_edge_ids: np.ndarray  # Subdomain edges flagged for removal.
    paths: List[np.ndarray] = field(default_factory=list)  # Outer-vert paths.
    # Flagged edges (thesis §3.2.2, p39): interior sub-mesh edges whose BOTH
    # endpoints are inner vertices (IV) of this layer. When a layer folds onto
    # itself, the seam between its two bordering strips is exactly such an edge;
    # the two triangles across it must stay "invisible" to each other so the
    # matcher never merges across the fold (QuADMesh #31, thesis Figure 4.1).
    flagged_edge_ids: np.ndarray = field(
        default_factory=lambda: np.empty(0, dtype=int)
    )  # Sub-mesh edge IDs of flagged (two-IV) interior edges.
    flagged_vert_pairs: List[tuple] = field(default_factory=list)  # (min,max) parent verts.


def identify_edges_in_layer(domain: CHILmesh, layer_idx: int) -> LayerEdgeSelection:
    """Select edges for removal in layer ``layer_idx``.

    Algorithm:
        1. Build sub-mesh from layer's OE ∪ IE elems.
        2. Get outer-vertex paths from chilmesh.
        3. Filter boundary edges of sub-mesh to outer ring (both endpoints in OV).
        4. Rotate each path to start at a "corner" (vert with only one elem).
        5. Walk each path; at each vert, sort incident edges from up-path to
           down-path and flag all interior edges for removal — skipping
           already-flagged edges or elems whose neighbour was already merged.
    """
    layers = domain.layers
    oe = np.asarray(layers["OE"][layer_idx], dtype=int)
    ie = np.asarray(layers["IE"][layer_idx], dtype=int)
    elem_ids = np.concatenate([oe, ie])

    if elem_ids.size == 0:
        return LayerEdgeSelection(
            sub_mesh=None,  # type: ignore[arg-type]
            elem_ids_global=elem_ids,
            boundary_edge_ids=np.empty(0, dtype=int),
            boundary_vert_ids_global=np.empty(0, dtype=int),
            removed_edge_ids=np.empty(0, dtype=int),
        )

    # Sub-mesh defined over layer's elements (uses parent's points list and
    # parent vertex numbering).
    sub_mesh = _layer_sub_mesh(domain, elem_ids)

    ov_global = np.asarray(layers["OV"][layer_idx], dtype=int)
    iv_global = np.asarray(layers["IV"][layer_idx], dtype=int)

    # Flagged edges (thesis p39): an interior sub-mesh edge whose BOTH endpoints
    # are inner vertices of this layer. In a layer that does not fold, the inner
    # ring (IV-IV) edges are sub-mesh BOUNDARY edges; an IV-IV edge shared by two
    # layer triangles only arises where the layer self-intersects, so it is the
    # seam between the two bordering strips. Forbidding merges across it keeps the
    # two strips "invisible" to each other (QuADMesh #31, thesis Figure 4.1).
    iv_arr = np.asarray(iv_global, dtype=int)
    edge2elem_all = sub_mesh.adjacencies["Edge2Elem"]
    all_e2v = sub_mesh.edge2vert(np.arange(sub_mesh.n_edges))

    # Vectorized: mark edges whose both endpoints are inner vertices (fold seams).
    max_vid = int(all_e2v.max()) + 1 if all_e2v.size else 0
    iv_mask_arr = np.zeros(max_vid, dtype=bool)
    iv_mask_arr[iv_arr] = True
    both_iv = iv_mask_arr[all_e2v[:, 0]] & iv_mask_arr[all_e2v[:, 1]]

    e2e_arr = np.asarray(edge2elem_all)
    both_elems_valid = (e2e_arr[:, 0] >= 0) & (e2e_arr[:, 1] >= 0)
    flagged_mask = both_iv & both_elems_valid

    flagged_edge_ids = np.where(flagged_mask)[0].astype(int)
    flagged_pairs: List[tuple] = [
        (int(np.minimum(all_e2v[eid, 0], all_e2v[eid, 1])),
         int(np.maximum(all_e2v[eid, 0], all_e2v[eid, 1])))
        for eid in flagged_edge_ids
    ]

    # Outer-vertex paths in parent indexing (chilmesh helper already uses parent IDs).
    paths = paths_on_outer_vertices(domain, layer_idx)

    # Rotate each path so it starts at a vertex with only one layer-element attached
    # (an outer corner), matching the MATLAB heuristic.
    # Pre-build per-vertex layer-element count via bincount (O(n_elems × cols)).
    n_verts_total = domain.points.shape[0]
    layer_conn = domain.connectivity_list[elem_ids]
    flat = layer_conn.ravel().astype(int)
    flat = flat[flat >= 0]  # drop padding
    vert_layer_count = np.bincount(flat, minlength=n_verts_total)

    rotated_paths: List[np.ndarray] = []
    for path in paths:
        verts = np.asarray(path, dtype=int)
        if verts.size <= 1:
            rotated_paths.append(verts)
            continue
        if verts[0] == verts[-1]:
            verts = verts[:-1]
        counts = vert_layer_count[verts]
        corner = np.where(counts == 1)[0]
        if corner.size > 0:
            i = int(corner[0])
            verts = np.concatenate([verts[i + 1:], verts[:i + 1]])
        rotated_paths.append(verts)

    # Sub-mesh boundary edges & verts (parent indexing of verts).
    b_edges = sub_mesh.boundary_edges()
    b_e2v = sub_mesh.edge2vert(b_edges)

    ov_arr = np.asarray(ov_global, dtype=int)
    ov_mask_arr = np.zeros(n_verts_total, dtype=bool)
    ov_mask_arr[ov_arr] = True
    keep_mask = ov_mask_arr[b_e2v[:, 0]] & ov_mask_arr[b_e2v[:, 1]]
    b_edges = b_edges[keep_mask]
    b_e2v = b_e2v[keep_mask]

    # Adjacency tables wrt sub-mesh.
    edge2elem = sub_mesh.adjacencies["Edge2Elem"]
    n_sub_edges = sub_mesh.n_edges

    # Flag state: edge "used" if removed; elem "used" if its pair already merged.
    edge_used = np.zeros(n_sub_edges, dtype=bool)
    elem_used = np.zeros(sub_mesh.n_elems, dtype=bool)
    removed: List[int] = []

    b_edge_bool = np.zeros(n_sub_edges, dtype=bool)
    if b_edges.size:
        b_edge_bool[b_edges[b_edges < n_sub_edges]] = True

    by_pair, first_at = _index_boundary_edges(b_edges, b_e2v)

    for path in rotated_paths:
        if path.size < 2:
            continue
        # Wrap with src/dst guards (MATLAB style).
        path_wrap = np.concatenate([[path[-1]], path, [path[0]]])

        # Seed up-edge: the boundary edge linking path_wrap[0] and path_wrap[1].
        up_edge = _find_boundary_edge(by_pair, first_at, int(path_wrap[0]), int(path_wrap[1]))

        for k in range(1, len(path_wrap) - 1):
            cur_v = int(path_wrap[k])
            nxt_v = int(path_wrap[k + 1])

            ccw = np.asarray(sub_mesh.ccw_edges_around_vert(cur_v), dtype=int)
            if ccw.size == 0:
                continue

            # Down-edge: boundary edge from cur_v toward nxt_v.
            down_edge = _find_boundary_edge(by_pair, first_at, cur_v, nxt_v)

            if up_edge < 0 or down_edge < 0:
                up_edge = down_edge
                continue

            # Sort CCW so up_edge is first; if down_edge ends up at index 1 (only
            # one interior edge), no removal possible — skip.
            if up_edge not in ccw or down_edge not in ccw:
                up_edge = down_edge
                continue
            iu = int(np.where(ccw == up_edge)[0][0])
            ordered = np.concatenate([ccw[iu:], ccw[:iu]])
            idown = int(np.where(ordered == down_edge)[0][0])
            if idown <= 1:
                up_edge = down_edge
                continue
            # Not MATLAB parity (port_check item 16, docs/MAPPING.md): MATLAB
            # reverses entries 2:end when the down edge is 2nd in the 1-based fan
            # (identifyEdgesFun_v2.m:L88), i.e. idown == 1 here, which the check
            # above skips instead. This branch flips at idown == 2 (MATLAB
            # position 3). The fix is decided and follows as its own change.
            if idown == 2:
                ordered = np.concatenate([ordered[:1], ordered[1:][::-1]])
                idown = int(np.where(ordered == down_edge)[0][0])
            # Interior edges between up and down (exclusive). Take ALL of them
            # (identifyEdgesFun_v2.m:108-121, `for iEdge=2:totalNumEdges-1`); the
            # elem/edge flagging below prevents double-merge, so no every-other skip.
            interior = ordered[1:idown]
            for eid in interior:
                eid_i = int(eid)
                if edge_used[eid_i] or b_edge_bool[eid_i]:
                    continue
                if flagged_mask[eid_i]:
                    continue  # never merge across a fold seam (QuADMesh #31)
                pair = edge2elem[eid_i]
                if pair[0] < 0 or pair[1] < 0:
                    continue
                if elem_used[int(pair[0])] or elem_used[int(pair[1])]:
                    continue
                edge_used[eid_i] = True
                elem_used[int(pair[0])] = True
                elem_used[int(pair[1])] = True
                removed.append(eid_i)

            up_edge = down_edge

    return LayerEdgeSelection(
        sub_mesh=sub_mesh,
        elem_ids_global=elem_ids,
        boundary_edge_ids=b_edges,
        boundary_vert_ids_global=np.unique(b_e2v.ravel()),
        removed_edge_ids=np.asarray(removed, dtype=int),
        paths=rotated_paths,
        flagged_edge_ids=flagged_edge_ids,
        flagged_vert_pairs=flagged_pairs,
    )


def _layer_sub_mesh(domain: CHILmesh, elem_ids: np.ndarray) -> CHILmesh:
    """CHILmesh of ``elem_ids`` in parent vertex numbering, at layer-sized cost.

    ``CHILmesh(rows, domain.points)`` would allocate one set per parent vertex
    for each of its two vertex tables, so a sweep over all layers costs
    O(layers * vertices), plus the garbage-collector passes those sets trigger
    (issue #137). The adjacency is therefore built on the layer's own vertices,
    renumbered in increasing order, and the vertex ids are mapped back. Edge
    ids follow the first encounter in the rows and edges are stored as
    ``(min, max)``, so an order-preserving renumbering changes neither.

    ``Vert2Edge`` and ``Vert2Elem`` hold the layer's vertices only; any other
    vertex reads as an empty set. ``EdgeMap`` is dropped because its keys are
    the temporary ids. Layers and spatial indices are not computed.
    """
    rows = domain.connectivity_list[elem_ids]
    real = rows >= 0  # -1 is padding, not a vertex
    verts = np.unique(rows[real]).astype(np.int64)
    sub_mesh = CHILmesh(
        np.where(real, np.searchsorted(verts, rows), -1),
        domain.points[verts],
        compute_layers=False,
        compute_adjacencies=True,
        build_spatial_indices=False,
        validate=False,
    )

    conn = sub_mesh.connectivity_list  # the constructor may have flipped rows
    conn = np.where(conn >= 0, verts[conn], -1).astype(rows.dtype)
    sub_mesh.connectivity_list = conn
    sub_mesh.points = domain.points  # shared, read-only here
    sub_mesh.n_verts = domain.points.shape[0]
    adj = sub_mesh.adjacencies
    del adj["EdgeMap"]
    adj["Elem2Vert"] = conn
    adj["Edge2Vert"] = verts[adj["Edge2Vert"]]
    for key in ("Vert2Edge", "Vert2Elem"):
        local = adj[key]
        adj[key] = defaultdict(set, ((v, local[i]) for i, v in enumerate(verts.tolist())))
    return sub_mesh


def _index_boundary_edges(
    b_edges: np.ndarray, b_e2v: np.ndarray
) -> Tuple[Dict[Tuple[int, int], int], Dict[int, int]]:
    """Index a layer's boundary edges by vertex pair and by single vertex.

    Built once per layer so that each lookup along a path is O(1). Scanning
    all boundary edges for every path vertex is quadratic in the ring length,
    and on a coastline layer the ring is the whole boundary (issue #137).

    Returns ``(by_pair, first_at)``: ``by_pair[(min, max)]`` is the edge that
    joins two vertices; ``first_at[v]`` is the first edge, in ``b_edges``
    order, that touches ``v``.
    """
    by_pair: Dict[Tuple[int, int], int] = {}
    first_at: Dict[int, int] = {}
    for eid, (a, b) in zip(b_edges.tolist(), b_e2v.tolist(), strict=True):
        by_pair.setdefault((a, b) if a <= b else (b, a), eid)
        first_at.setdefault(a, eid)
        first_at.setdefault(b, eid)
    return by_pair, first_at


def _find_boundary_edge(
    by_pair: Dict[Tuple[int, int], int], first_at: Dict[int, int], u: int, v: int
) -> int:
    """Return boundary edge ID joining verts ``u`` and ``v``. ``-1`` if none."""
    eid = by_pair.get((u, v) if u <= v else (v, u))
    if eid is not None:
        return eid
    # Fall-back: edge with one endpoint matching (handles pinch verts).
    return first_at.get(u, -1)
