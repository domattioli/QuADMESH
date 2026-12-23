"""Mesh element validity entry point (spec 007).

Test-suite-internal. Not public chilmesh API. See issue #142.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from scipy.spatial import cKDTree

from quadmesh.validation.broadphase import UniformGridIndex, all_pairs_naive
from quadmesh.validation.predicates import (
    classify_element,
    effective_tol,
    element_bboxes,
    element_vertex_ids,
    interior_point,
    is_convex_ccw,
    is_self_intersecting_quad,
    point_strictly_in_polygon,
    segment_proper_cross,
    signed_area_polygon,
)
from quadmesh.validation.types import (
    InformationalNote,
    MeshValidityReport,
    Violation,
)

_NAIVE_PAIR_THRESHOLD = 5000

# CHILmesh's concentric layer decomposition (not an image-style skeleton).
# CHILmesh 1.4.0 (#187 lexicon ratification) renamed the method:
# `_skeletonize`/`_layerize` -> private `_peel` + public `peel_layers()`.
# Resolve in preference order so the auto-trigger works across chilmesh
# versions: public `peel_layers` (>=1.4.0) -> private `_peel` (>=1.4.0)
# -> `_skeletonize` (removed; <=1.3.x fallback). See QuADMesh #55, #117.
_LAYER_TRIGGER_NAMES = ("peel_layers", "_peel", "_skeletonize")


def _resolve_layer_trigger(mesh: Any):
    """Return the CHILmesh layer-decomposition callable, or None.

    Tries the version-tolerant name chain in `_LAYER_TRIGGER_NAMES`; both
    `peel_layers()` and `_peel()` populate `mesh.layers` in place, so either
    satisfies the FR-007 auto-trigger. Returns None when no name resolves.
    """
    for name in _LAYER_TRIGGER_NAMES:
        trigger = getattr(mesh, name, None)
        if trigger is not None:
            return trigger
    return None


def _ring_edges(verts: tuple[int, ...]) -> list[tuple[int, int]]:
    """Undirected edges (low ID first) of a closed vertex ring."""
    shifted = verts[1:] + verts[:1]
    return [(min(a, b), max(a, b)) for a, b in zip(verts, shifted, strict=True)]


def _edge_use_counts(elem_verts: list[tuple[int, ...]]) -> dict[tuple[int, int], int]:
    """Number of elements on each undirected edge; 1 means a boundary edge."""
    counts: dict[tuple[int, int], int] = {}
    for verts in elem_verts:
        for edge in _ring_edges(verts):
            counts[edge] = counts.get(edge, 0) + 1
    return counts


def _same_side_pairs(
    elem_verts: list[tuple[int, ...]], solid: dict[int, int]
) -> dict[tuple[int, int], tuple[int, int]]:
    """Element pairs that lie on the same side of an edge they share.

    Walked counter-clockwise, an element has its interior left of each of its
    edges. Two elements that walk one edge in the same direction therefore
    overlap next to that edge. This catches duplicate elements and folded
    neighbours, which have no crossing edges and no vertex strictly inside.

    Args:
        elem_verts: Distinct vertex IDs per element.
        solid: Winding (+1 or -1) of each element that encloses area.

    Returns:
        ``(i, j)`` with ``i < j`` mapped to one shared directed edge.
    """
    walked: dict[tuple[int, int], list[int]] = {}
    pairs: dict[tuple[int, int], tuple[int, int]] = {}
    for elem_id, winding in solid.items():
        ring = elem_verts[elem_id][::winding]
        for edge in zip(ring, ring[1:] + ring[:1], strict=True):
            for other in walked.setdefault(edge, []):
                pairs.setdefault((min(other, elem_id), max(other, elem_id)), edge)
            walked[edge].append(elem_id)
    return pairs


def _hanging_nodes(
    elem_verts: list[tuple[int, ...]],
    edge_use: dict[tuple[int, int], int],
    points_xy: np.ndarray,
    rel_tol: float = 1e-9,
) -> list[Violation]:
    """One HANGING_NODE per vertex in the open interior of a one-element edge.

    Such an edge is not matched by the element on its other side, so the mesh
    does not conform there. ``rel_tol`` is relative to the edge length.
    """
    owner = {
        e: i for i, verts in enumerate(elem_verts) for e in _ring_edges(verts)
        if edge_use[e] == 1
    }
    if not owner:
        return []
    ids = np.array(sorted({v for e in owner for v in e}), dtype=int)
    tree = cKDTree(points_xy[ids])
    out: list[Violation] = []
    for (a, b), elem_id in owner.items():
        pa, d = points_xy[a], points_xy[b] - points_xy[a]
        length2 = float(d @ d)
        if length2 == 0.0:
            continue
        for k in sorted(tree.query_ball_point(pa + 0.5 * d, 0.5 * length2 ** 0.5)):
            v = int(ids[k])
            if v in (a, b):
                continue
            r = points_xy[v] - pa
            along = float(r @ d) / length2
            off = abs(float(d[0] * r[1] - d[1] * r[0])) / length2
            if off <= rel_tol and rel_tol < along < 1.0 - rel_tol:
                out.append(
                    Violation(
                        category="HANGING_NODE",
                        element_ids=(elem_id,),
                        edge_ids=None,
                        detail=f"vert {v} lies on edge ({a},{b}) of elem {elem_id}",
                    )
                )
    return out


def validate_mesh_elements(
    mesh: Any,
    *,
    tol: float | None = None,
) -> MeshValidityReport:
    """Verify mesh element validity per spec 007.

    An interior triangle is a triangle without a domain-boundary edge (an edge
    used by exactly one element), as in ``AGENTS.md``. A hole or a lost
    boundary vertex cannot be seen without the input mesh and is not reported.

    Args:
        mesh: A CHILmesh instance (or duck-typed equivalent: exposes
            ``connectivity_list``, ``points``, ``n_elems``, ``layers``).
        tol: Override for the absolute geometric tolerance. If ``None``,
            uses ``1e-12 * bbox_diag`` floored at ``1e-15``.

    Returns:
        :class:`MeshValidityReport`. ``ok`` is True iff no violations.
    """
    t0 = time.perf_counter()
    violations: list[Violation] = []
    notes: list[InformationalNote] = []

    n_elems = int(getattr(mesh, "n_elems", 0))
    if n_elems == 0:
        notes.append(InformationalNote("EMPTY_MESH", (), "n_elems == 0"))
        return MeshValidityReport(
            ok=True,
            violations=(),
            notes=tuple(notes),
            n_elems_checked=0,
            runtime_s=time.perf_counter() - t0,
        )

    points = np.asarray(mesh.points, dtype=float)
    if points.shape[1] >= 3:
        z = points[:, 2]
        z_range = float(z.max() - z.min())
    else:
        z_range = 0.0
    points_xy = points[:, :2]

    tol_eff = effective_tol(points_xy, tol)

    if z_range > tol_eff:
        violations.append(
            Violation(
                category="NON_PLANAR_MESH",
                element_ids=(),
                edge_ids=None,
                detail=f"z-range {z_range:.6g} exceeds tol {tol_eff:.6g}",
            )
        )

    connectivity = np.asarray(mesh.connectivity_list)
    if connectivity.ndim != 2:
        violations.append(
            Violation(
                category="UNSUPPORTED_ELEMENT_ARITY",
                element_ids=(),
                edge_ids=None,
                detail=f"connectivity_list has shape {connectivity.shape}",
            )
        )
        return MeshValidityReport(
            ok=False,
            violations=tuple(violations),
            notes=tuple(notes),
            n_elems_checked=n_elems,
            runtime_s=time.perf_counter() - t0,
        )

    elem_verts = [element_vertex_ids(connectivity[e]) for e in range(n_elems)]
    edge_use = _edge_use_counts(elem_verts)

    layers = getattr(mesh, "layers", None)
    layer0_elems: set[int] = set()
    if layers is None or not layers.get("OE"):
        # Version-tolerant layer auto-trigger (peel_layers -> _peel -> _skeletonize);
        # see _resolve_layer_trigger + QuADMesh #55, #117.
        peel = _resolve_layer_trigger(mesh)
        if peel is not None:
            try:
                peel()
                notes.append(
                    InformationalNote(
                        "LAYERS_AUTO_TRIGGERED",
                        (),
                        "validator triggered CHILmesh layer decomposition (peel_layers) for FR-007",
                    )
                )
            except Exception as exc:  # pragma: no cover
                notes.append(
                    InformationalNote(
                        "LAYERS_AUTO_TRIGGER_FAILED",
                        (),
                        f"peel_layers raised {type(exc).__name__}: {exc}",
                    )
                )
        layers = getattr(mesh, "layers", None)

    if layers and layers.get("OE"):
        oe0 = np.asarray(layers["OE"][0]).flatten()
        ie0 = np.asarray(layers["IE"][0]).flatten() if layers.get("IE") else np.array([], dtype=int)
        layer0_elems = {int(x) for x in oe0} | {int(x) for x in ie0}

    elem_types: list[str] = []
    elem_polys_xy: list[np.ndarray] = []
    # +1 or -1 (winding) for each element that encloses area without crossing itself.
    solid: dict[int, int] = {}
    for elem_id in range(n_elems):
        row = connectivity[elem_id]
        kind = classify_element(row)
        elem_types.append(kind)

        if kind == "UNSUPPORTED_ELEMENT_ARITY":
            violations.append(
                Violation(
                    category="UNSUPPORTED_ELEMENT_ARITY",
                    element_ids=(elem_id,),
                    edge_ids=None,
                    detail=f"row={row.tolist()}",
                )
            )
            elem_polys_xy.append(np.zeros((3, 2)))
            continue

        if kind == "DEGENERATE_QUAD_DUPLICATE_VERTEX":
            notes.append(
                InformationalNote(
                    category="DEGENERATE_QUAD_DUPLICATE_VERTEX",
                    element_ids=(elem_id,),
                    detail=f"row={row.tolist()}",
                )
            )

        verts = elem_verts[elem_id]
        poly = points_xy[list(verts)]
        elem_polys_xy.append(poly)

        if len(verts) == 3:
            if all(edge_use[e] != 1 for e in _ring_edges(verts)):
                violations.append(
                    Violation(
                        category="INTERIOR_TRIANGLE_FORBIDDEN",
                        element_ids=(elem_id,),
                        edge_ids=None,
                        detail=f"verts={verts} has no domain-boundary edge",
                    )
                )
            if layer0_elems and elem_id not in layer0_elems:
                violations.append(
                    Violation(
                        category="INTERIOR_LAYER_TRIANGLE_FORBIDDEN",
                        element_ids=(elem_id,),
                        edge_ids=None,
                        detail=f"verts={verts} not in layers[OE/IE][0]",
                    )
                )

        bowtie = False
        if poly.shape[0] == 4:
            bowtie, edge_pair = is_self_intersecting_quad(poly, tol_eff)
            if bowtie:
                violations.append(
                    Violation(
                        category="SELF_INTERSECTING_QUAD",
                        element_ids=(elem_id,),
                        edge_ids=edge_pair,
                        detail=f"verts={verts} coords={poly.tolist()}",
                    )
                )

        area = signed_area_polygon(poly)
        bbox_d = float(
            np.linalg.norm(poly.max(axis=0) - poly.min(axis=0))
        )
        if abs(area) <= max(tol_eff, tol_eff * bbox_d):
            notes.append(
                InformationalNote(
                    category="DEGENERATE_ZERO_AREA",
                    element_ids=(elem_id,),
                    detail=f"signed_area={area:.6g}",
                )
            )
        elif not bowtie:
            solid[elem_id] = 1 if area > 0 else -1
            if area < 0:
                violations.append(
                    Violation(
                        category="INVERTED_ELEMENT",
                        element_ids=(elem_id,),
                        edge_ids=None,
                        detail=f"verts={verts} signed_area={area:.6g}",
                    )
                )

    same_side = _same_side_pairs(elem_verts, solid)
    for (i, j), (a_id, b_id) in sorted(same_side.items()):
        violations.append(
            Violation(
                category="INTERIOR_OVERLAP",
                element_ids=(i, j),
                edge_ids=None,
                detail=f"elems {i} and {j} lie on the same side of edge ({a_id},{b_id})",
            )
        )
    violations.extend(_hanging_nodes(elem_verts, edge_use, points_xy))

    inner_pt = {e: interior_point(elem_polys_xy[e]) for e in solid}
    convex_edges = {
        e: frozenset(_ring_edges(elem_verts[e]))
        for e, winding in solid.items()
        if is_convex_ccw(elem_polys_xy[e][::winding], tol_eff)
    }

    bboxes = element_bboxes(elem_polys_xy)
    if n_elems <= _NAIVE_PAIR_THRESHOLD:
        pair_iter = all_pairs_naive(n_elems, bboxes)
    else:
        pair_iter = iter(sorted(UniformGridIndex(bboxes, n_elems).candidate_pairs()))

    for i, j in pair_iter:
        if (i, j) in same_side:
            continue
        if "UNSUPPORTED_ELEMENT_ARITY" in (elem_types[i], elem_types[j]):
            continue  # no polygon to test; reported above
        # Convex elements on opposite sides of a shared edge cannot overlap.
        if not convex_edges.get(i, frozenset()).isdisjoint(convex_edges.get(j, ())):
            continue
        poly_i = elem_polys_xy[i]
        poly_j = elem_polys_xy[j]

        verts_i = elem_verts[i]
        verts_j = elem_verts[j]
        shared_verts = set(verts_i) & set(verts_j)

        crossed = False
        ni = poly_i.shape[0]
        nj = poly_j.shape[0]
        for ei in range(ni):
            a = poly_i[ei]
            b = poly_i[(ei + 1) % ni]
            va_id = verts_i[ei]
            vb_id = verts_i[(ei + 1) % ni]
            for ej in range(nj):
                c = poly_j[ej]
                d = poly_j[(ej + 1) % nj]
                vc_id = verts_j[ej]
                vd_id = verts_j[(ej + 1) % nj]
                if {va_id, vb_id} & {vc_id, vd_id}:
                    continue
                if segment_proper_cross(a, b, c, d, tol_eff):
                    violations.append(
                        Violation(
                            category="EDGE_CROSSING",
                            element_ids=(i, j),
                            edge_ids=(ei, ej),
                            detail=f"elem {i} edge ({va_id},{vb_id}) crosses elem {j} edge ({vc_id},{vd_id})",
                        )
                    )
                    crossed = True
                    break
            if crossed:
                break

        if not crossed:
            interior_hit = False
            for ki in range(ni):
                if verts_i[ki] in shared_verts:
                    continue
                if point_strictly_in_polygon(poly_i[ki], poly_j, tol_eff):
                    violations.append(
                        Violation(
                            category="INTERIOR_OVERLAP",
                            element_ids=(i, j),
                            edge_ids=None,
                            detail=f"vert {verts_i[ki]} of elem {i} lies inside elem {j}",
                        )
                    )
                    interior_hit = True
                    break
            if not interior_hit:
                for kj in range(nj):
                    if verts_j[kj] in shared_verts:
                        continue
                    if point_strictly_in_polygon(poly_j[kj], poly_i, tol_eff):
                        violations.append(
                            Violation(
                                category="INTERIOR_OVERLAP",
                                element_ids=(i, j),
                                edge_ids=None,
                                detail=f"vert {verts_j[kj]} of elem {j} lies inside elem {i}",
                            )
                        )
                        interior_hit = True
                        break
            # Stacked elements with coincident vertices have no crossing and no
            # vertex strictly inside; a point from the middle of one still is.
            if not interior_hit and i in solid and j in solid:
                if point_strictly_in_polygon(
                    inner_pt[i], poly_j, tol_eff
                ) or point_strictly_in_polygon(inner_pt[j], poly_i, tol_eff):
                    violations.append(
                        Violation(
                            category="INTERIOR_OVERLAP",
                            element_ids=(i, j),
                            edge_ids=None,
                            detail=f"elems {i} and {j} cover the same area",
                        )
                    )

    runtime_s = time.perf_counter() - t0
    ok = not any(_is_failure(v.category) for v in violations)
    return MeshValidityReport(
        ok=ok,
        violations=tuple(violations),
        notes=tuple(notes),
        n_elems_checked=n_elems,
        runtime_s=runtime_s,
    )


def _is_failure(category: str) -> bool:
    return category in {
        "UNSUPPORTED_ELEMENT_ARITY",
        "INTERIOR_TRIANGLE_FORBIDDEN",
        "INTERIOR_LAYER_TRIANGLE_FORBIDDEN",
        "NON_PLANAR_MESH",
        "SELF_INTERSECTING_QUAD",
        "INTERIOR_OVERLAP",
        "EDGE_CROSSING",
        "INVERTED_ELEMENT",
        "HANGING_NODE",
    }


def format_failures(report: MeshValidityReport, cap_per_category: int = 10) -> str:
    """Build pytest-friendly assertion message aggregating all violation categories."""
    if report.ok:
        return "report.ok == True"
    by_cat: dict[str, list[Violation]] = {}
    for v in report.violations:
        by_cat.setdefault(v.category, []).append(v)
    lines = [
        f"validate_mesh_elements: {len(report.violations)} violations across "
        f"{len(by_cat)} categories on {report.n_elems_checked} elements "
        f"(runtime {report.runtime_s:.3f}s)"
    ]
    for cat, vs in by_cat.items():
        lines.append(f"  [{cat}] x {len(vs)}:")
        for v in vs[:cap_per_category]:
            extras = f" edges={v.edge_ids}" if v.edge_ids else ""
            lines.append(f"    elems={v.element_ids}{extras}: {v.detail}")
        if len(vs) > cap_per_category:
            lines.append(f"    ... and {len(vs) - cap_per_category} more")
    return "\n".join(lines)
