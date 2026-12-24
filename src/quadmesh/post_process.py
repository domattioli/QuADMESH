"""Post-process orchestrator. Port of MATLAB PostProcessRoutine.m.

Smoothing is a FEM direct solve, iterated n_iter passes (chilmesh
``smooth_mesh('fem')``). MATLAB's ``twoPartSmoother.m`` also ran MCSmooth on the
boundary layers, but that half was never ported — the Python path has always
been FEM-only — so the smoother is named for what it is: ``fem_smoother``.

Pipeline:
    repeat until stable (max_outer_iter):
        repeat until stable (max_inner_iter):
            doublet_collapse -> quad_vertex_merge
        cleanup_boundary_quads
    fem_smoother  (compacts unused verts, then n_iter FEM passes)
    improve_low_quads  (local moves and re-cuts where a corner is still bad)
"""
from __future__ import annotations

import copy
import warnings

import numpy as np

from chilmesh import CHILmesh

from ._low_quads import improve_low_quads
from .cleanup_boundary_quads import (
    FOLD_TOL,
    _protected_mask,
    boundary_points,
    cleanup_boundary_quads,
    corner_sines,
)
from .depth import carry_depth
from .doublet_collapse import _is_quad_row, doublet_collapse
from .quad_vertex_merge import quad_vertex_merge
from .remove_unused import remove_unused_vertices


def _safe_step(conn: np.ndarray, old: np.ndarray, new: np.ndarray) -> np.ndarray:
    """Move every vertex from ``old`` toward ``new`` as far as no element suffers.

    An element suffers when it was strictly convex and stops being so, when it
    was folded and gets worse, or when its worst corner falls below the worst
    corner of the whole mesh at ``old``. The step of the vertices of such an
    element is halved, and dropped to zero after six halvings, until no element
    suffers. An element whose vertices all stay put cannot suffer, so the loop
    ends. Without any damage the result is exactly ``new``.

    Neither FEM nor spring smoothing gives this guarantee by itself: both move
    vertices toward an equilibrium that ignores the domain outline, so next to
    a concave boundary a vertex can cross an edge.
    """
    if not np.isfinite(new).all():
        return old.copy()
    start = corner_sines(old, conn).min(axis=1)
    worst = start.min()
    share = np.ones(len(old))
    while True:
        xy = np.where((share == 1.0)[:, None], new, old + share[:, None] * (new - old))
        now = corner_sines(xy, conn).min(axis=1)
        folded = (now <= FOLD_TOL) & ((start > FOLD_TOL) | (now < start - FOLD_TOL))
        suffers = folded | (now < worst - FOLD_TOL)
        if not suffers.any():
            return xy
        near = np.unique(conn[suffers])
        share[near] = np.where(share[near] > 1.0 / 64.0, 0.5 * share[near], 0.0)


def _movable_copy(mesh: CHILmesh) -> CHILmesh:
    """Copy of ``mesh`` whose points can be changed without touching ``mesh``."""
    out = copy.copy(mesh)
    out.points = np.asarray(mesh.points, dtype=float).copy()
    out.connectivity_list = np.asarray(mesh.connectivity_list).copy()
    return out


def _refresh_after_move(mesh: CHILmesh) -> CHILmesh:
    """Rebuild what CHILmesh caches about vertex positions (its search trees)."""
    mesh.__dict__.pop("_centroids_cache", None)
    mesh.rebuild_adjacencies()
    return mesh


def _quad_rows(conn) -> "np.ndarray":
    """Select genuine quad rows from a (possibly mixed) N×4 connectivity array.

    Padded boundary triangles are stored as ``[v0, v1, v2, v2]`` (last vertex
    repeated), so a length check is insufficient on a rectangular array — use the
    canonical arity test (``row[2] != row[3]``). Returns an (M, 4) int array;
    empty (shape ``(0, 4)``) when there are no quads.
    """
    conn = np.asarray(conn)
    if conn.ndim != 2 or conn.shape[1] != 4 or conn.shape[0] == 0:
        return np.empty((0, 4), dtype=int)
    rows = [row for row in conn if _is_quad_row(row)]
    if not rows:
        return np.empty((0, 4), dtype=int)
    return np.asarray(rows, dtype=int)


def truss_smoother(
    mesh: CHILmesh,
    fh=None,
    h0: float = None,
    n_iter: int = 200,
    deltat: float = 0.2,
    dptol: float = 1e-3,
    protected_points=None,
) -> CHILmesh:
    """Spring-force mesh smoother via quad-to-4tri fan + frozen edge set.

    Splits each quad into 4 triangles sharing a centroid, extracts edge topology,
    then applies spring forces (distmesh2d-style) with frozen edges. Interior
    nodes move; boundary nodes pinned, and so are nodes at one of the ``(n, 2)``
    ``protected_points``. Returns a new mesh with original quad vertices
    repositioned, centroids discarded. No element is folded by the move
    (``_safe_step``), triangles of a mixed mesh included.
    """
    p = mesh.points[:, :2].copy()
    n_orig = len(p)

    # Get genuine quads (padded boundary tris [v0,v1,v2,v2] are NOT quads — #88)
    quads = _quad_rows(mesh.connectivity_list)
    if len(quads) == 0:
        return mesh  # No quads; return unchanged
    centroids = p[quads].mean(axis=1)  # (n_quads, 2)
    n_quads = len(quads)

    # Build p_ext: original points + centroids
    p_ext = np.vstack([p, centroids])

    # Compute h0 if not provided: median of quad edge lengths
    if h0 is None:
        quad_edges = np.concatenate([
            quads[:, [0, 1]], quads[:, [1, 2]],
            quads[:, [2, 3]], quads[:, [3, 0]]
        ])
        edge_vecs = p[quad_edges[:, 1]] - p[quad_edges[:, 0]]
        edge_lens = np.linalg.norm(edge_vecs, axis=1)
        h0 = np.median(edge_lens)

    # Extract edges from 4-tri fan: for each quad, add 8 edges
    # (4 perimeter + 4 centroid-to-corner)
    bar = []
    for i, quad in enumerate(quads):
        v0, v1, v2, v3 = quad
        c_idx = n_orig + i
        # Perimeter edges
        bar.extend([[v0, v1], [v1, v2], [v2, v3], [v3, v0]])
        # Centroid edges
        bar.extend([[c_idx, v0], [c_idx, v1], [c_idx, v2], [c_idx, v3]])

    bar = np.asarray(bar)

    # Compute initial rest lengths for centroid bars (structural-only springs)
    L0_init = np.linalg.norm(p_ext[bar[:, 1]] - p_ext[bar[:, 0]], axis=1)
    is_centroid_bar = (bar[:, 0] >= n_orig) | (bar[:, 1] >= n_orig)

    # Build per-node local h0 when fh is None
    if fh is None:
        local_h0 = np.zeros(len(p_ext))

        # Compute local h0 for original nodes (0..n_orig-1)
        quad_edges = np.concatenate([
            quads[:, [0, 1]], quads[:, [1, 2]],
            quads[:, [2, 3]], quads[:, [3, 0]]
        ])
        edge_vecs = p[quad_edges[:, 1]] - p[quad_edges[:, 0]]
        edge_lens = np.linalg.norm(edge_vecs, axis=1)

        for v in range(n_orig):
            mask = (quad_edges[:, 0] == v) | (quad_edges[:, 1] == v)
            if np.any(mask):
                local_h0[v] = np.median(edge_lens[mask])
            else:
                local_h0[v] = h0  # fallback to global median

        # Compute local h0 for centroid nodes (n_orig..n_orig+n_quads-1)
        for i, quad in enumerate(quads):
            quad_edge_lens = edge_lens[i*4:(i+1)*4]
            local_h0[n_orig + i] = np.median(quad_edge_lens)

    # Get boundary nodes
    edge_verts = mesh.edge2vert(mesh.boundary_edges())
    pinned = _protected_mask(mesh, protected_points)
    boundary_nodes = np.union1d(edge_verts.astype(int).ravel(), np.flatnonzero(pinned))

    # Pre-compute quad corner and centroid indices for inversion checking
    quad_corner_idx = quads  # (n_quads, 4)
    centroid_idx = np.arange(n_orig, n_orig + n_quads)  # (n_quads,)

    # Helper function to compute signed area of quads
    def _quad_signed_area(p, quad_indices):
        """Compute signed area of quads using shoelace formula.

        Args:
            p: (n_points, 2) array of point positions
            quad_indices: (n_quads, 4) array of quad vertex indices

        Returns:
            (n_quads,) array of signed areas
        """
        v = p[quad_indices]  # (n_quads, 4, 2)
        v = v - v[:, :1]  # absolute coordinates lose the digits of a tiny quad
        # Shoelace formula: sum of cross products of consecutive edges
        a = v[:, 0, 0] * v[:, 1, 1] - v[:, 1, 0] * v[:, 0, 1]
        a += v[:, 1, 0] * v[:, 2, 1] - v[:, 2, 0] * v[:, 1, 1]
        a += v[:, 2, 0] * v[:, 3, 1] - v[:, 3, 0] * v[:, 2, 1]
        a += v[:, 3, 0] * v[:, 0, 1] - v[:, 0, 0] * v[:, 3, 1]
        return 0.5 * a

    # Spring-force loop
    for iteration in range(n_iter):
        # Save previous positions before movement
        p_ext_prev = p_ext.copy()

        # Compute current edge vectors and lengths
        dL = p_ext[bar[:, 1]] - p_ext[bar[:, 0]]
        Lbar = np.linalg.norm(dL, axis=1)

        # Compute target lengths
        if fh is not None:
            midpoints = (p_ext[bar[:, 0]] + p_ext[bar[:, 1]]) / 2
            L0 = fh(midpoints)
        else:
            # Use per-edge local h0: average of endpoint local h0 values
            L0 = 0.5 * (local_h0[bar[:, 0]] + local_h0[bar[:, 1]])

        # Centroid bars are structural-only: use initial rest length
        L0[is_centroid_bar] = L0_init[is_centroid_bar]

        # Compute edge forces (bidirectional, no clipping)
        denom = np.maximum(Lbar, 1e-10)
        Fbar = np.maximum(L0 - Lbar, 0.0) / denom
        F_edge = Fbar[:, None] * dL / np.maximum(Lbar[:, None], 1e-10)

        # Accumulate forces per node
        F = np.zeros_like(p_ext)
        np.add.at(F, bar[:, 0], -F_edge)
        np.add.at(F, bar[:, 1], F_edge)

        # Zero boundary forces
        F[boundary_nodes] = 0

        # Update positions
        movement = deltat * F
        p_ext = p_ext + movement

        # Inversion guard: check for newly inverted quads and revert if needed
        areas_prev = _quad_signed_area(p_ext_prev, quad_corner_idx)
        areas_new = _quad_signed_area(p_ext, quad_corner_idx)

        # A quad is "newly inverted" if it was positive before and non-positive now
        newly_inverted = (areas_prev > 0) & (areas_new <= 0)

        # Revert corner nodes and centroid for any newly inverted quad
        inverted_quad_ids = np.where(newly_inverted)[0]
        for quad_id in inverted_quad_ids:
            # Revert the 4 corner nodes
            p_ext[quad_corner_idx[quad_id]] = p_ext_prev[quad_corner_idx[quad_id]]
            # Revert the centroid node
            p_ext[centroid_idx[quad_id]] = p_ext_prev[centroid_idx[quad_id]]

        # Convergence check
        max_move = np.max(np.linalg.norm(movement, axis=1))
        if max_move / h0 < dptol:
            break

    # Extract original quad vertices; discard centroids
    out = _movable_copy(mesh)
    conn = np.asarray(mesh.connectivity_list, dtype=int)
    out.points[:, :2] = _safe_step(conn, p, p_ext[:n_orig])
    return _refresh_after_move(out)


def fem_smoother(
    mesh: CHILmesh,
    n_iter: int = 3,
    method: str = "fem",
) -> CHILmesh:
    """Iterative mesh smoother. Port of MATLAB twoPartSmoother.m.

    MATLAB mixed-element path: single FEM pass. We generalise to n_iter passes.
    Default method is 'fem' (fast: ~1.5s/pass on 46k elems).
    Use method='angle-based' for higher quality at ~1400s/pass (chilmesh is slow).

    Note:
        The 'fem' path (`CHILmesh.direct_smoother`) is a connectivity-anchored global
        equilibrium solve: its stiffness matrix K is built purely from element
        connectivity (constant per-element reference matrices — no node
        positions), and the interior RHS is zero with boundary nodes pinned via
        a kinf penalty. So a single pass already lands on the equilibrium;
        further passes rebuild the same K and reproduce the result up to the
        penalty-method boundary residual (~5e-12 max coordinate drift per pass,
        ~11 orders below coordinate scale — quality metrics identical to display
        precision). Passes after the first are therefore numerical no-ops, so
        the 'fem' path short-circuits after one pass regardless of ``n_iter``
        (QuADMESH #107). Non-'fem' methods (e.g. 'angle-based') are genuinely
        iterative and run all ``n_iter`` passes. The other early exit is a
        revert-and-break, with a warning, if a pass raises.

        No pass makes the mesh less valid: where the full move would fold an
        element or lower the worst corner of the mesh, the vertices around that
        element move less (``_safe_step``).

    Args:
        mesh: CHILmesh to smooth. It is not changed.
        n_iter: Number of passes for non-'fem' methods (the 'fem' path
            short-circuits after one pass — see Note; QuADMESH #107).
        method: ``"fem"`` or a CHILmesh ``smooth_mesh`` method name.
    """
    return _fem_smooth(mesh, n_iter, method, None)


def _fem_smooth(mesh: CHILmesh, n_iter: int, method: str, protected_points) -> CHILmesh:
    """``fem_smoother`` that also keeps the vertices at ``protected_points``.

    The solver does not know about a protected interior vertex: it is put back
    after the pass, and ``_safe_step`` keeps the elements around it valid. The
    signature of the public function is a contract with other repositories, so
    the argument is here only.
    """
    mesh = _movable_copy(remove_unused_vertices(mesh))
    conn = np.asarray(mesh.connectivity_list, dtype=int)

    # Boundary vertices are pinned: direct_smoother holds them with a kinf
    # penalty (residual drift up to ~2e-10, not exactly zero) and chilmesh has
    # no fixed-vertices argument, so the exact input coordinates are restored
    # after every pass. Protected vertices are restored with them.
    _bidx = np.union1d(mesh.edge2vert(mesh.boundary_edges()).astype(int).ravel(),
                       np.flatnonzero(_protected_mask(mesh, protected_points)))
    _bxy = np.asarray(mesh.points)[_bidx, :2].copy()

    for _ in range(n_iter):
        before = np.asarray(mesh.points).copy()
        try:
            if method == "fem":
                new_pts = mesh.direct_smoother()
                mesh.points[:, :2] = np.asarray(new_pts)[:, :2]
            else:
                mesh.smooth_mesh(method=method, acknowledge_change=True)
        except Exception as exc:
            warnings.warn(
                f"fem_smoother stopped, a {method!r} pass failed: {exc}",
                RuntimeWarning, stacklevel=3,
            )
            mesh.points[...] = before
            break
        mesh.points[_bidx, :2] = _bxy
        mesh.points[:, :2] = _safe_step(conn, before[:, :2], mesh.points[:, :2].copy())
        if method == "fem":
            # #107: direct_smoother is a fixed point (position-independent K,
            # pinned boundary). Passes 2+ are numerical no-ops — skip them
            # (~n-fold smoothing wall-clock cut, output unchanged to ~5e-12).
            break

    return _refresh_after_move(mesh)


def two_part_smoother(mesh: CHILmesh, n_iter: int = 3, method: str = "fem") -> CHILmesh:
    """Deprecated alias of :func:`fem_smoother` (renamed in 58c141e).

    Kept because MADMESHing's compare.py imports this name (MADMESHing#48
    unification contract). Migrate callers to ``fem_smoother``.
    """
    warnings.warn(
        "two_part_smoother is deprecated and will be removed in 0.4.0; use fem_smoother",
        DeprecationWarning,
        stacklevel=2,
    )
    return fem_smoother(mesh, n_iter=n_iter, method=method)


def _cleanup_until_stable(mesh: CHILmesh, can_remove_edges: bool, protected_points) -> CHILmesh:
    """Repeat ``cleanup_boundary_quads`` until a pass removes no element.

    One pass skips every bad quad that touches an already collapsed one, so a
    row of flat quads along a straight side needs many passes. Each repeated
    pass removes at least one element, so the loop ends. The shift mode never
    removes an element and therefore runs once.
    """
    while True:
        n_before = mesh.n_elems
        mesh = cleanup_boundary_quads(
            mesh, can_remove_edges=can_remove_edges, protected_points=protected_points,
            compute_layers=False,
        )
        if mesh.n_elems >= n_before:
            return mesh


def _is_quad_only(mesh: CHILmesh) -> bool:
    """MATLAB runs the boundary cleanup on meshes without triangles only."""
    return getattr(mesh, "type", None) != "Mixed-Element"


def _improve_topology(
    mesh: CHILmesh, can_remove_edges: bool, protected_points,
    max_outer_iter: int, max_inner_iter: int,
) -> CHILmesh:
    """Doublet collapse, quad-vertex merge and boundary cleanup until stable."""
    outer = 0
    n_elems_prev = mesh.n_elems
    while outer < max_outer_iter:
        outer += 1
        inner = 0
        while inner < max_inner_iter:
            inner += 1
            n_before = mesh.n_elems
            mesh = doublet_collapse(
                mesh, compute_layers=False, protected_points=protected_points)
            mesh = quad_vertex_merge(
                mesh, compute_layers=False, protected_points=protected_points)
            if mesh.n_elems >= n_before:
                break

        if _is_quad_only(mesh):
            mesh = _cleanup_until_stable(mesh, can_remove_edges, protected_points)

        if mesh.n_elems >= n_elems_prev:
            break
        n_elems_prev = mesh.n_elems
    return mesh


def post_process_routine(
    mesh: CHILmesh,
    can_remove_edges: bool = True,
    n_smooth_iter: int = 3,
    max_outer_iter: int = 5,
    max_inner_iter: int = 5,
    repair: bool = False,
    truss_smooth: bool = False,
    truss_fh=None,
    preserve_boundary: bool = False,
    protected_points=None,
) -> CHILmesh:
    """Iteratively improve quad-mesh quality.

    Args:
        mesh: Quad (or mixed) CHILmesh from tri2quad.
        can_remove_edges: Allow boundary-quad collapse.
        n_smooth_iter: Passes for fem_smoother.
        max_outer_iter: Outer loop cap.
        max_inner_iter: Inner loop cap (doublet + QVM).
        repair: Apply ``repair_chilmesh`` as a final pass — snap
            boundary midpoints, fix bowties, dissolve+remesh validator
            clusters. Off by default (element count + quality drift can
            break parity baselines); opt-in via ``repair=True`` or call
            ``repair_chilmesh`` directly after this routine.
        truss_smooth: If True, apply truss_smoother before fem_smoother.
        truss_fh: Callable or None. Target edge length function for truss_smoother.
        preserve_boundary: If True, keep every original boundary vertex.
            Boundary-quad cleanup skips any collapse or shift that would
            delete or move one. Default False (MATLAB-faithful: cleanup may
            drop boundary vertices).
        protected_points: (n, 2) coordinates to keep when
            ``preserve_boundary`` is True. Default None: use the boundary
            of ``mesh`` as passed in. A vertex at one of them, interior ones
            included, is neither moved nor deleted (``repair`` does not know
            about them). A point without a vertex gives a RuntimeWarning.
    """
    if not preserve_boundary:
        if protected_points is not None:
            warnings.warn("protected_points has no effect without preserve_boundary=True",
                          RuntimeWarning, stacklevel=2)
        protected_points = None
    elif protected_points is None:
        protected_points = boundary_points(mesh)
    else:
        # The coordinates of the mesh itself, so that every step below matches.
        kept = _protected_mask(mesh, protected_points)
        protected_points = np.asarray(mesh.points)[kept, :2].copy()
    source = mesh

    def improve(m: CHILmesh) -> CHILmesh:
        return _improve_topology(
            m, can_remove_edges, protected_points, max_outer_iter, max_inner_iter
        )

    def smooth(m: CHILmesh) -> CHILmesh:
        if truss_smooth:
            m = truss_smoother(m, fh=truss_fh, protected_points=protected_points)
        return _fem_smooth(m, n_smooth_iter, "fem", protected_points)

    mesh = smooth(improve(mesh))
    # Smoothing moves the interior vertices, so a boundary collapse that would
    # have folded a neighbour before can be safe now. Every repeat removes at
    # least one element, so this ends.
    while max_outer_iter > 0 and _is_quad_only(mesh):
        cleaned = _cleanup_until_stable(mesh, can_remove_edges, protected_points)
        if cleaned.n_elems >= mesh.n_elems:
            break
        mesh = smooth(improve(cleaned))

    # Last, because the FEM solution would undo it. Without topology passes the
    # elements stay, and without smoothing passes the vertices stay.
    if n_smooth_iter > 0:
        mesh = improve_low_quads(
            mesh, recut=max_outer_iter > 0, protected_points=protected_points
        )

    if repair:
        from .repair import repair_chilmesh
        mesh = repair_chilmesh(mesh)
    mesh = carry_depth(source, mesh)

    # The rebuilds above skip the layer peel; the result needs it once (#137).
    # A mesh whose elements did not change has layers only if ``source`` had them.
    changed = not np.array_equal(mesh.connectivity_list, source.connectivity_list)
    if mesh.n_layers == 0 and mesh.n_elems and (changed or source.n_layers):
        mesh.peel_layers()
    return mesh
