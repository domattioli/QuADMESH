"""Mesh element validity entry point (spec 007).

Not public chilmesh API. See issue #142.
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from scipy.spatial import cKDTree

from quadmesh.validation.broadphase import touching_box_pairs
from quadmesh.validation.predicates import (
    convex_pieces,
    corner_sines,
    effective_tol,
    overlap_depths,
    ring_areas,
    ring_vertices,
    sides_cross,
)
from quadmesh.validation.types import (
    InformationalNote,
    MeshValidityReport,
    Violation,
)

#: A quad corner with a sine at or below this is straight or reflex.
_STRAIGHT_SINE = 1e-9

#: A vertex this close to an edge, relative to the edge length, lies on it.
#: Wide enough for a midpoint that was rounded to the 10 decimals of fort.14.
_ON_EDGE = 1e-6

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


def _ids(row: np.ndarray) -> tuple[int, ...]:
    """Vertex IDs of a closed ring for messages, without the repeated first."""
    ids = tuple(row.tolist())
    return ids[:3] if ids[3] == ids[0] else ids


def _boundary_layer_elements(
    mesh: Any, notes: list[InformationalNote]
) -> np.ndarray:
    """Elements of the outermost CHILmesh layer; empty when there are no layers.

    Computes the layers in place when the mesh has none and says so in ``notes``.
    """
    layers = getattr(mesh, "layers", None)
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
    if not layers or not layers.get("OE"):
        return np.zeros(0, dtype=int)
    first = [layers["OE"][0]] + ([layers["IE"][0]] if layers.get("IE") else [])
    return np.concatenate([np.asarray(x, dtype=int).ravel() for x in first])


def _triangle_violations(
    ring: np.ndarray, is_tri: np.ndarray, on_boundary: np.ndarray, layer0: np.ndarray
) -> list[Violation]:
    """Triangles without a domain-boundary edge or outside the first layer."""
    out = [
        Violation("INTERIOR_TRIANGLE_FORBIDDEN", (e,), None,
                  f"verts={_ids(ring[e])} has no domain-boundary edge")
        for e in np.flatnonzero(is_tri & ~on_boundary).tolist()
    ]
    if layer0.size:
        deep = is_tri.copy()
        deep[layer0[layer0 < len(ring)]] = False
        out += [
            Violation("INTERIOR_LAYER_TRIANGLE_FORBIDDEN", (e,), None,
                      f"verts={_ids(ring[e])} not in layers[OE/IE][0]")
            for e in np.flatnonzero(deep).tolist()
        ]
    return out


def _vertex_sets(ring: np.ndarray) -> np.ndarray:
    """(m, 4) row per element that is equal for elements on the same vertices."""
    key = ring.copy()
    key[key[:, 3] == key[:, 0], 3] = -1  # a triangle holds its first vertex twice
    return np.sort(key, axis=1)


def _duplicate_pairs(key: np.ndarray) -> np.ndarray:
    """(k, 2) pairs of the first and each further row with an equal ``key``."""
    _, first, group = np.unique(key, axis=0, return_index=True, return_inverse=True)
    original = first[group.ravel()]
    extra = np.flatnonzero(np.arange(len(key)) != original)
    return np.column_stack([original[extra], extra])


def _hanging_nodes(
    sides: np.ndarray, owner: np.ndarray, ring: np.ndarray, xy: np.ndarray
) -> list[Violation]:
    """One HANGING_NODE per vertex in the open interior of a boundary edge.

    The element on the other side of such an edge does not have the edge, so
    the mesh does not conform there. The vertices of the element itself do not
    count: in a very flat element they lie on its long side too.

    Args:
        sides: (k, 2) vertex IDs of the edges that one element uses.
        owner: (k,) that element.
        ring: (m, 4) vertex IDs of all elements.
        xy: (n, 2) coordinates.
    """
    if len(sides) == 0:
        return []
    ids = np.unique(sides)
    start, along = xy[sides[:, 0]], xy[sides[:, 1]] - xy[sides[:, 0]]
    length = np.hypot(along[:, 0], along[:, 1])
    hits = cKDTree(xy[ids]).query_ball_point(start + 0.5 * along, 0.5 * length)
    e = np.repeat(np.arange(len(sides)), [len(h) for h in hits])
    v = ids[np.concatenate([np.asarray(h, dtype=int) for h in hits])]
    keep = (ring[owner[e]] != v[:, None]).all(axis=1) & (length[e] > 0)
    e, v = e[keep], v[keep]
    r, d, size = xy[v] - start[e], along[e], length[e] ** 2
    t = (r * d).sum(axis=1) / size
    off = np.abs(d[:, 0] * r[:, 1] - d[:, 1] * r[:, 0]) / size
    on_side = (off <= _ON_EDGE) & (t > _ON_EDGE) & (t < 1.0 - _ON_EDGE)
    e, v = e[on_side], v[on_side]
    order = np.lexsort((v, owner[e]))
    return [
        Violation("HANGING_NODE", (int(owner[k]),), None,
                  f"vert {n} lies on edge ({sides[k, 0]},{sides[k, 1]}) of elem {owner[k]}")
        for k, n in zip(e[order].tolist(), v[order].tolist(), strict=True)
    ]


def _overlapping_pairs(
    ring_xy: np.ndarray, solid: np.ndarray, bowtie: np.ndarray, tol: float
) -> np.ndarray:
    """(k, 2) sorted element pairs that cover common area deeper than ``tol``."""
    rows = np.flatnonzero(solid)
    if rows.size == 0:
        return np.zeros((0, 2), dtype=int)
    pieces, owner = convex_pieces(ring_xy[rows], bowtie[rows])
    owner = rows[owner]
    found = []
    for pair in touching_box_pairs(pieces.min(axis=1), pieces.max(axis=1)):
        pair = pair[owner[pair[:, 0]] != owner[pair[:, 1]]]
        deep = overlap_depths(pieces[pair[:, 0]], pieces[pair[:, 1]]) > tol
        found.append(np.sort(owner[pair[deep]], axis=1))
    if not found:
        return np.zeros((0, 2), dtype=int)
    return np.unique(np.concatenate(found), axis=0)


def _overlap_violations(
    pairs: np.ndarray, ring: np.ndarray, ring_xy: np.ndarray, tol: float
) -> list[Violation]:
    """EDGE_CROSSING for a pair whose sides cross, else INTERIOR_OVERLAP.

    Sides that share a vertex cannot cross in one more point, so they are
    not compared.
    """
    if len(pairs) == 0:
        return []
    i, j = pairs.T
    a, b = np.divmod(np.arange(16), 4)  # side a of i against side b of j
    nxt = np.array([1, 2, 3, 0])
    p, q = ring[i][:, a], ring[i][:, nxt[a]]
    r, s = ring[j][:, b], ring[j][:, nxt[b]]
    linked = (p == r) | (p == s) | (q == r) | (q == s)
    pi, pj = ring_xy[i], ring_xy[j]
    cross = ~linked & sides_cross(pi[:, a], pi[:, nxt[a]], pj[:, b], pj[:, nxt[b]], tol)
    out = []
    for k, (ei, ej) in enumerate(pairs.tolist()):
        if cross[k].any():
            c = int(cross[k].argmax())
            out.append(Violation(
                "EDGE_CROSSING", (ei, ej), (int(a[c]), int(b[c])),
                f"elem {ei} edge ({p[k, c]},{q[k, c]}) crosses "
                f"elem {ej} edge ({r[k, c]},{s[k, c]})"))
        else:
            out.append(Violation(
                "INTERIOR_OVERLAP", (ei, ej), None,
                f"elems {ei} and {ej} cover the same area"))
    return out


def _unusable_input(points: np.ndarray, conn: np.ndarray) -> list[Violation]:
    """Faults that leave nothing to measure: no such vertex or no position."""
    if conn.ndim != 2 or conn.shape[1] not in (3, 4):
        ids = range(conn.shape[0]) if conn.ndim == 2 else ()
        shape = f"connectivity_list has shape {conn.shape}"
        return [
            Violation("UNSUPPORTED_ELEMENT_ARITY", (e,), None, f"row={conn[e].tolist()}")
            for e in ids
        ] or [Violation("UNSUPPORTED_ELEMENT_ARITY", (), None, shape)]
    wrong = (conn < 0) | (conn >= len(points))
    if conn.shape[1] == 4:
        wrong[:, 3] &= conn[:, 3] != -1  # -1 pads a triangle
    out = [
        Violation("VERTEX_INDEX_OUT_OF_RANGE", (e,), None,
                  f"row={conn[e].tolist()} but the mesh has {len(points)} vertices")
        for e in np.flatnonzero(wrong.any(axis=1)).tolist()
    ]
    lost = np.flatnonzero(~np.isfinite(points[:, :2]).all(axis=1))
    if lost.size:
        out.append(Violation("NON_FINITE_COORDINATE", (), None,
                             f"verts={lost[:10].tolist()} ({lost.size} in total)"))
    return out


def validate_mesh_elements(
    mesh: Any,
    *,
    tol: float | None = None,
    forbid_interior_triangles: bool = True,
) -> MeshValidityReport:
    """Verify mesh element validity per spec 007.

    Every check uses x and y only; z is a depth and bends no element.

    An interior triangle is a triangle without a domain-boundary edge (an edge
    used by exactly one element), as in ``AGENTS.md``. A hole or a lost
    boundary vertex cannot be seen without the input mesh and is not reported.
    ``README.md`` in this package lists every category.

    Args:
        mesh: A CHILmesh instance (or duck-typed equivalent: exposes
            ``connectivity_list``, ``points``, ``layers``). Layers are
            computed in place when the mesh has none and interior triangles
            are forbidden.
        tol: Override for the absolute geometric tolerance, a length in the
            unit of the coordinates: an overlap this shallow, an element this
            thin or a z-range this small is ignored. If ``None``, uses
            ``1e-12 * bbox_diag`` floored at ``1e-15``.
        forbid_interior_triangles: Report INTERIOR_TRIANGLE_FORBIDDEN and
            INTERIOR_LAYER_TRIANGLE_FORBIDDEN. Turn it off for a triangle mesh
            or a mixed mesh, where such triangles are wanted.

    Returns:
        :class:`MeshValidityReport`. ``ok`` is True iff no violations.
    """
    t0 = time.perf_counter()
    violations: list[Violation] = []
    notes: list[InformationalNote] = []

    def report() -> MeshValidityReport:
        return MeshValidityReport(
            ok=not violations,
            violations=tuple(violations),
            notes=tuple(notes),
            n_elems_checked=len(conn),
            runtime_s=time.perf_counter() - t0,
        )

    conn = np.asarray(mesh.connectivity_list)
    if conn.size == 0:
        conn = conn[:0]
        notes.append(InformationalNote("EMPTY_MESH", (), "n_elems == 0"))
        return report()

    points = np.asarray(mesh.points, dtype=float)
    violations += _unusable_input(points, conn)
    if violations:
        return report()

    xy = points[:, :2]
    tol_eff = effective_tol(xy, tol)
    z_range = float(np.ptp(points[:, 2])) if points.shape[1] >= 3 else 0.0
    if z_range > tol_eff:
        notes.append(InformationalNote(
            "NON_PLANAR_MESH", (),
            f"z-range {z_range:.6g} exceeds tol {tol_eff:.6g}"))

    # Shapes. Rows without three distinct vertices take no part in the rest.
    ring, kind = ring_vertices(conn)
    violations += [
        Violation("UNSUPPORTED_ELEMENT_ARITY", (e,), None, f"row={conn[e].tolist()}")
        for e in np.flatnonzero(kind == 0).tolist()
    ]
    violations += [
        Violation("DEGENERATE_QUAD_DUPLICATE_VERTEX", (e,), None,
                  f"row={conn[e].tolist()} is neither a quad nor a padded triangle")
        for e in np.flatnonzero(kind == 2).tolist()
    ]
    unused = np.setdiff1d(np.arange(len(points)), conn)
    if unused.size:
        notes.append(InformationalNote(
            "UNUSED_VERTEX", (), f"verts={unused[:10].tolist()} ({unused.size} in total)"))

    # Edges. A triangle ring has no side from its last to its first column.
    elem, col = np.nonzero((kind != 0)[:, None] & (ring != np.roll(ring, -1, axis=1)))
    sides = np.column_stack([ring[elem, col], ring[elem, (col + 1) % 4]])
    _, edge, uses = np.unique(
        np.sort(sides, axis=1), axis=0, return_inverse=True, return_counts=True
    )
    single = uses[edge.ravel()] == 1
    on_boundary = np.zeros(len(conn), dtype=bool)
    on_boundary[elem[single]] = True

    if forbid_interior_triangles:
        layer0 = _boundary_layer_elements(mesh, notes)
        violations += _triangle_violations(
            ring, (kind == 3) | (kind == 2), on_boundary, layer0)

    # Shape of each element.
    ring_xy = xy[ring]
    area = ring_areas(ring_xy)
    size = np.linalg.norm(np.ptp(ring_xy, axis=1), axis=1)
    cross_a = sides_cross(ring_xy[:, 0], ring_xy[:, 1], ring_xy[:, 2], ring_xy[:, 3], tol_eff)
    cross_b = sides_cross(ring_xy[:, 1], ring_xy[:, 2], ring_xy[:, 3], ring_xy[:, 0], tol_eff)
    bowtie = (kind == 4) & (cross_a | cross_b)
    flat = (kind != 0) & ~bowtie & (np.abs(area) <= tol_eff * size)
    solid = (kind != 0) & ~flat
    inverted = solid & ~bowtie & (area < 0)
    turn = corner_sines(ring_xy) * np.where(area < 0, -1.0, 1.0)[:, None]
    bent = (kind == 4) & solid & ~bowtie & (turn.min(axis=1) <= _STRAIGHT_SINE)
    for e in np.flatnonzero(bowtie).tolist():
        violations.append(Violation(
            "SELF_INTERSECTING_QUAD", (e,), (0, 2) if cross_a[e] else (1, 3),
            f"verts={_ids(ring[e])} coords={ring_xy[e].tolist()}"))
    for category, mask in (
        ("DEGENERATE_ZERO_AREA", flat),
        ("INVERTED_ELEMENT", inverted),
    ):
        violations += [
            Violation(category, (e,), None, f"verts={_ids(ring[e])} signed_area={area[e]:.6g}")
            for e in np.flatnonzero(mask).tolist()
        ]
    violations += [
        Violation("NONCONVEX_QUAD", (e,), None,
                  f"verts={_ids(ring[e])} corner at vert {ring[e, turn[e].argmin()]} "
                  f"has sine {turn[e].min():.6g}")
        for e in np.flatnonzero(bent).tolist()
    ]

    # Relations between elements.
    key = _vertex_sets(ring)
    violations += [
        Violation("DUPLICATE_ELEMENT", (i, j), None,
                  f"elems {i} and {j} have the same vertices {_ids(ring[i])}")
        for i, j in _duplicate_pairs(key).tolist() if kind[i] != 0
    ]
    violations += _hanging_nodes(sides[single], elem[single], ring, xy)
    pairs = _overlapping_pairs(ring_xy, solid, bowtie, tol_eff)
    pairs = pairs[(key[pairs[:, 0]] != key[pairs[:, 1]]).any(axis=1)]  # reported above
    violations += _overlap_violations(pairs, ring, ring_xy, tol_eff)
    return report()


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
