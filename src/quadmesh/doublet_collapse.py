"""Doublet collapse. Port of MATLAB DoubletCollapse.m.

Removes interior valence-2 doublets. Two quads share three vertices around
an interior vertex of valence 2; the two quads merge into one and that vertex
is removed. Other concave quads are left unchanged. The MATLAB header says it
collapses all concave quads; its code targets interior valence-2 vertices only.

In MATLAB the test was: ``interior valence-2 vertex, both elems quads``.
Output: collapsed mesh; the consumed vert ID added to ``removed_vert_ids``.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from chilmesh import CHILmesh

from ._rows import is_quad_row, row_vertices
from .cleanup_boundary_quads import _protected_mask
from .remove_unused import remove_unused_vertices

_is_quad_row = is_quad_row  # name imported by post_process


def fuse_doublet(row_a, row_b, v: int) -> Optional[list[int]]:
    """Join two quads around their common interior vertex ``v`` of valence 2.

    The result is ``row_a`` with ``v`` replaced by the vertex that only
    ``row_b`` has. None when the rows are not two quads that share exactly
    ``v`` and its two neighbours.

    The joined quad is the union of the pair, wherever ``v`` lies, so it needs
    no quality guard. It can have a reflex corner (19 of 461 doublets on the
    test corpus), but the two angles at ``v`` add up to 360 degrees, so the pair
    it replaces always held a corner of at least 180 degrees. It is inverted or
    self-crossing only if one of the pair already was. The number of bad
    elements therefore never grows, and a reflex corner, unlike a doublet, can
    be repaired by moving vertices.
    """
    a, b = row_vertices(row_a), row_vertices(row_b)
    shared = set(a) & set(b)
    if len(a) != 4 or len(b) != 4 or len(shared) != 3 or v not in shared:
        return None
    other = next(w for w in b if w not in a)
    return [other if w == v else w for w in a]


def doublet_collapse(
    mesh: CHILmesh, compute_layers: bool = True, protected_points=None
) -> CHILmesh:
    """Collapse every valence-2 interior vert whose two adjacent elems are quads.

    Returns a new CHILmesh with affected pairs merged into single quads, and
    unreferenced verts pruned. Returns ``mesh`` itself when there is no doublet.
    ``compute_layers=False`` skips the layer peel of the new mesh. A doublet
    whose vertex lies at one of the ``(n, 2)`` ``protected_points`` stays.
    """
    if mesh.connectivity_list.shape[1] != 4:
        return mesh  # No quads, nothing to do.

    bdy_verts = set(int(v) for v in mesh.boundary_node_indices())
    pinned = _protected_mask(mesh, protected_points)
    int_verts = [v for v in range(mesh.n_verts) if v not in bdy_verts and not pinned[v]]

    n_elems = mesh.n_elems
    consumed = np.zeros(n_elems, dtype=bool)
    new_rows = mesh.connectivity_list.copy()

    for v in int_verts:
        elems = list(mesh.get_vertex_elements(v))
        if len(elems) != 2:
            continue
        ea, eb = int(elems[0]), int(elems[1])
        if consumed[ea] or consumed[eb]:
            continue
        merged = fuse_doublet(new_rows[ea], new_rows[eb], v)
        if merged is None:
            continue

        new_rows[ea] = merged
        new_rows[eb] = 0  # Mark for deletion.
        consumed[eb] = True

    if not consumed.any():
        return mesh

    keep_mask = ~consumed
    new_rows = new_rows[keep_mask]
    # A collapse always strands a vertex, so remove_unused_vertices rebuilds
    # ``out``: it needs no layers, adjacency or KD-trees of its own (#137).
    out = CHILmesh(new_rows, mesh.points.copy(), grid_name=getattr(mesh, "grid_name", None),
                   compute_layers=False, build_spatial_indices=False)
    return remove_unused_vertices(out, compute_layers=compute_layers)
