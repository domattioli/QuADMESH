"""End-to-end pipeline driver. Equivalent of Main.m without the GUI."""

from __future__ import annotations

from typing import Callable, Optional, Tuple

import numpy as np

from chilmesh import CHILmesh

from .create_quad_domain import create_quad_domain
from .depth import carry_depth
from .post_process import post_process_routine
from .tri2quad import tri2quad_routine


class InteriorTriangleError(RuntimeError):
    """The output of ``run_pipeline`` holds an interior triangle: one without an edge
    on the domain boundary.

    Attributes:
        mesh: The output mesh, for inspection.
        rows: Row indices into ``mesh.connectivity_list`` of the interior
            triangles.
    """

    def __init__(self, mesh: CHILmesh, rows) -> None:
        self.mesh = mesh
        self.rows = [int(r) for r in rows]
        cl = np.asarray(mesh.connectivity_list)
        shown = ", ".join(
            f"{r}: {list(dict.fromkeys(int(v) for v in cl[r]))}" for r in self.rows[:5]
        )
        more = "" if len(self.rows) <= 5 else f" (+{len(self.rows) - 5} more)"
        x, y = np.asarray(mesh.points)[cl[self.rows[0]], :2].mean(axis=0)
        super().__init__(
            f"QuADMESH+ output has {len(self.rows)} interior triangle(s) "
            f"(no edge on the domain boundary); rows {shown}{more}; the first is "
            f"near x={x:.6g}, y={y:.6g}. Check the input there with "
            "quadmesh.validation.validate_mesh_elements(mesh, "
            "forbid_interior_triangles=False): triangles that overlap, are turned "
            "over or have almost no area must be mended. If it is valid, let the "
            "element size change more slowly there. Then convert again. The "
            "output is in the attribute 'mesh' of this error"
        )


def interior_triangle_rows(mesh: CHILmesh) -> list:
    """Rows of ``mesh`` that are interior triangles.

    Such a row has three distinct vertices (a padded ``[a, b, c, c]`` row counts)
    and no boundary edge, i.e. no edge that only one element uses.
    """
    elems = []
    for row in np.asarray(mesh.connectivity_list):
        vs = [int(x) for x in row]
        uniq = list(dict.fromkeys(vs))
        elems.append(tuple(uniq) if len(uniq) == 3 else tuple(vs))

    def edges(el):
        n = len(el)
        return [tuple(sorted((el[i], el[(i + 1) % n]))) for i in range(n)]

    count: dict = {}
    for el in elems:
        for e in edges(el):
            count[e] = count.get(e, 0) + 1
    return [
        i for i, el in enumerate(elems)
        if len(el) == 3 and not any(count[e] == 1 for e in edges(el))
    ]


def _poor_quads(mesh: CHILmesh) -> Tuple[np.ndarray, int]:
    """Middles of the quads with a corner sine under ``LOW_QUALITY``, and how many quads
    are not strictly convex.

    A sharp corner of the outline that one strictly convex quad fills does not count: it
    is as sharp in every quad mesh. The other corners of that quad do count."""
    from .cleanup_boundary_quads import LOW_QUALITY, corner_sines
    from .convexify import FLAT_SINE
    conn, xy = mesh.connectivity_list, mesh.points[:, :2]
    corner = xy[conn]
    ahead, behind = (np.roll(corner, k, axis=1) - corner for k in (-1, 1))
    alone = np.bincount(conn.ravel(), minlength=len(xy))[conn] == 1
    sines = corner_sines(xy, conn)
    sharp = alone & (sines < LOW_QUALITY) & ((ahead * behind).sum(axis=2) > 0)
    flat = sines.min(axis=1) <= FLAT_SINE
    poor = flat | (np.where(sharp, 1.0, sines).min(axis=1) < LOW_QUALITY)
    return corner[poor].mean(axis=1), int(flat.sum())


# Where the pass itself makes a poor quad, the sweep stays as it was within these
# distances, in edge lengths, one after the other.
LEFT_ALONE = (3.0, 6.0, 12.0)


def _finish_evened(quad: CHILmesh, domain: CHILmesh, protected, finish: Callable) -> CHILmesh:
    """``finish`` of ``quad`` after ``even_out``.

    If that has a poor quad, ``quad`` is also finished as it is, to compare. A place that
    is poor only after ``even_out`` is left out and all is done again. The result with the
    fewest quads that are not convex is taken, then the one with the fewest poor quads,
    then the one with the least left out."""
    from ._regular import _wanted_size, even_out
    from .convexify import convexify_quads

    def rate(mesh: CHILmesh):
        places, flat = _poor_quads(mesh)
        return (flat, len(places)), places

    even = even_out(quad, domain, protected)
    out = finish(convexify_quads(even))
    grade, places = rate(out)
    if not len(places) or even is quad:
        return out
    plain = finish(convexify_quads(quad))
    limit, known = rate(plain)
    tried, results, leave = [quad, even], [(grade, out)], []
    for radius in LEFT_ALONE:
        if not len(places):
            break
        gap = np.hypot(*(places[:, None] - known[None]).transpose(2, 0, 1)).min(axis=1, initial=np.inf)
        new = places[gap > LEFT_ALONE[0] * _wanted_size(domain, places)]
        if not len(new) and grade <= limit:
            break  # the same places are poor without the pass
        leave += [(place, radius) for place in (new if len(new) else places)]
        even = even_out(quad, domain, protected, leave)
        if any(np.array_equal(even.connectivity_list, m.connectivity_list)
               and np.array_equal(even.points[:, :2], m.points[:, :2]) for m in tried):
            continue
        tried.append(even)
        out = finish(convexify_quads(even))
        grade, places = rate(out)
        results.append((grade, out))
    return min([*results, (limit, plain)], key=lambda r: r[0])[1]


def run_pipeline(
    mesh: CHILmesh,
    polygon: Optional[np.ndarray] = None,
    can_remove_edges: bool = True,
    n_smooth_iter: int = 3,
    do_post_process: bool = True,
    max_outer_iter: int = 5,
    max_inner_iter: int = 5,
    method: str = "quadmesh+",
    truss_smooth: bool = False,
    truss_fh=None,
    refuse_boundary_merge: bool = False,
    preserve_boundary: bool = True,
    fan_valence4: bool = False,
) -> CHILmesh:
    """Convert a triangle mesh into a quad mesh: ``create_quad_domain``,
    ``tri2quad_routine``, ``post_process_routine``.

    Args:
        mesh: Triangle mesh. It is not changed.
        polygon: ``(N, 2)`` points or a list of such arrays. Only triangles with a
            vertex inside are converted; the output does not hold the others.
            Default: all.
        can_remove_edges: True lets the boundary cleanup collapse quads, False does
            not.
        n_smooth_iter: 0 skips the FEM smoother and the last repair of poor corners.
            The smoother needs one pass, so every other value gives the same mesh.
        do_post_process: False returns the output of ``tri2quad_routine``.
        max_outer_iter: Outer loop cap in ``post_process_routine``.
        max_inner_iter: Inner loop cap (doublet collapse and quad-vertex merge).
        method: ``"quadmesh+"`` or its alias ``"layered"``.
        truss_smooth: If True, apply ``truss_smoother`` before the FEM smoother.
        truss_fh: Callable or None. Target edge length for ``truss_smoother``.
        refuse_boundary_merge: True leaves a leftover triangle with two or three
            boundary edges as a triangle, so the output can be a mixed mesh.
        preserve_boundary: Keep every boundary vertex of the input mesh, so that
            coast and islands stay exactly as they are. With ``polygon`` the
            outline of the selected part stays, its cut line included. The layer
            sweep is evened out before the cleanup, so the run takes about two to
            five times as long, and longer when the triangle size changes very
            fast. The step does not run with ``fan_valence4``,
            ``refuse_boundary_merge``, ``max_outer_iter=0`` or
            ``do_post_process=False``; the vertices stay in these cases too.
            False works like MATLAB: faster, and the cleanup may delete boundary
            vertices.
        fan_valence4: True closes a leftover triangle on an interior ring edge with
            a fan around a new vertex of valence 4, not with a split of the edge.

    Returns:
        The quad mesh. A triangle at the boundary can stay where a new vertex has no
        valid place; in our tests this happened only to meshes without layers.

    Raises:
        ValueError: ``mesh`` holds a quad or a triangle row that is padded another
            way than ``[a, b, c, a]`` or ``[a, b, c, c]``, no triangle has a vertex
            inside ``polygon``, or ``method`` is unknown.
        InteriorTriangleError: the output has a triangle with no edge on the domain
            boundary. This check cannot be switched off.
    """
    domain = create_quad_domain(mesh, polygon=polygon)
    protected = None
    if preserve_boundary:
        from .cleanup_boundary_quads import boundary_points
        protected = boundary_points(domain)
    # Every boundary vertex stays: even out the sweep before its bad quads are cut
    # again, because that would close each flat boundary quad with short edges.
    # ``even_out`` takes no triangles, and the fans of #133 would not survive it.
    even = (preserve_boundary and do_post_process and max_outer_iter > 0
            and not fan_valence4 and not refuse_boundary_merge)
    quad = tri2quad_routine(
        domain, can_remove_edges=can_remove_edges, parent=mesh, method=method,
        refuse_boundary_merge=refuse_boundary_merge,
        fan_valence4=fan_valence4, convex_quads=not even,
    )

    def finish(quad: CHILmesh) -> CHILmesh:
        return post_process_routine(
            quad,
            can_remove_edges=can_remove_edges,
            n_smooth_iter=n_smooth_iter,
            max_outer_iter=max_outer_iter,
            max_inner_iter=max_inner_iter,
            truss_smooth=truss_smooth,
            truss_fh=truss_fh,
            preserve_boundary=preserve_boundary,
            protected_points=protected,
        )

    if even:
        quad = _finish_evened(quad, domain, protected, finish)
        # The pass builds its mesh without layers, and post-processing adds them only
        # when it changes something. The result has layers in every other way.
        if quad.n_layers == 0 and quad.n_elems:
            quad.peel_layers()
    elif do_post_process:
        quad = finish(quad)
    quad = carry_depth(mesh, quad)
    bad = interior_triangle_rows(quad)
    if bad:
        raise InteriorTriangleError(quad, bad)
    return quad
