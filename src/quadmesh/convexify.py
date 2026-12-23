"""Make every quad of a ``tri2quad`` result strictly convex (#147, #140).

The layer sweep leaves two kinds of non-convex quads:

* **Straight boundary corner.** A leftover triangle of the boundary layer is
  closed by a vertex at the midpoint of its boundary edge (MATLAB
  ``edgeBisection`` Case 2). Only that quad uses the new vertex, so its corner
  there is 180 degrees.
* **Dart.** Two paired triangles whose union has a reflex corner. MATLAB
  ``mergeTrianglesFun`` has no shape test, and the port's test
  (``tri2quad._quad_is_degenerate``) measures unsigned angles, so a corner of
  200 degrees counts as 160.

``convexify_quads`` (mesh in, mesh out) and ``convexify_arrays`` (arrays in,
arrays out) accept any conforming quad mesh. They re-cut a small patch around each such quad. The outline of
the patch never changes and every new quad is strictly convex, so the new quads
tile the patch exactly: no hole, no overlap, no hanging node, same area, and no
vertex moves. All new vertices are inside the patch, so the domain boundary is
not split either.
"""

from __future__ import annotations

import warnings
from functools import lru_cache
from itertools import product
from typing import Dict, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

import numpy as np

from chilmesh import CHILmesh

# A corner whose sine is at or below this is not strictly convex. The value is
# far below any usable corner and far above the rounding error of a midpoint.
FLAT_SINE = 1e-6

# Wanted worst corner sine of a re-cut patch, tried from left to right. The
# cheapest re-cut (fewest new vertices) that reaches the current value wins.
SINE_LADDER = (0.3, 0.2, 0.1, 0.05, 0.02, 0.005, FLAT_SINE)

# Starting placements per re-cut kind that go through the pattern search.
SEARCHED = 2

Cell = Tuple[int, int, int, int]
Cells = Tuple[Cell, ...]


class ConvexifyReport(NamedTuple):
    """What ``convexify_arrays`` did. ``remaining`` is 0 unless a quad has no
    area or crosses itself; every other quad has a strictly convex re-cut."""

    found: int
    remaining: int
    recuts: Dict[str, int]
    new_vertices: int


class _Patch(NamedTuple):
    rows: Tuple[int, ...]  # quads the patch is made of
    loop: List[int]  # its outline, counter-clockwise vertex ids


class _Recut(NamedTuple):
    sine: float  # worst corner sine over the new quads
    patch: _Patch
    cells: Cells  # new quads; index k < len(loop) is loop[k], else a new vertex
    new_xy: np.ndarray  # (m, 2) coordinates of the new vertices


def corner_sines(polys: np.ndarray) -> np.ndarray:
    """Signed corner sines of ``(..., k, 2)`` counter-clockwise polygons.

    Positive is convex, 0 is straight, negative is reflex. A corner next to an
    edge of length 0 gets -1. For a quad the smallest value is its minimum
    scaled Jacobian.
    """
    k = polys.shape[-2]
    ahead = polys[..., [*range(1, k), 0], :] - polys
    back = ahead[..., [k - 1, *range(k - 1)], :]
    cross = back[..., 0] * ahead[..., 1] - back[..., 1] * ahead[..., 0]
    length = np.sqrt((ahead ** 2).sum(-1) * (back ** 2).sum(-1))
    ok = length > 0.0
    return np.where(ok, cross / np.where(ok, length, 1.0), -1.0)


def _doubled_area(polys: np.ndarray) -> np.ndarray:
    ahead = np.roll(polys, -1, axis=-2)
    return (polys[..., 0] * ahead[..., 1] - ahead[..., 0] * polys[..., 1]).sum(-1)


def nonconvex_rows(quads: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Row indices of the quads that are not strictly convex, either winding."""
    quads = np.asarray(quads, dtype=int).reshape(-1, 4)
    if not len(quads):
        return np.empty(0, dtype=int)
    polys = np.asarray(points, dtype=float)[:, :2][quads]
    sign = np.where(_doubled_area(polys) < 0.0, -1.0, 1.0)
    return np.flatnonzero((sign[:, None] * corner_sines(polys)).min(axis=1) <= FLAT_SINE)


# -- cell patterns -------------------------------------------------------------


@lru_cache(maxsize=None)
def _splits(n: int) -> Tuple[Cells, ...]:
    """Every way to cut an ``n``-gon into quads without a new vertex."""

    def cut(loop: Tuple[int, ...]) -> List[Cells]:
        if len(loop) == 2:
            return [()]
        out: List[Cells] = []
        # The quad on the closing edge (loop[-1], loop[0]) has two more corners.
        for i in range(1, len(loop) - 2, 2):
            for j in range(i + 1, len(loop) - 1, 2):
                head = (loop[0], loop[i], loop[j], loop[-1])
                parts = (cut(loop[: i + 1]), cut(loop[i : j + 1]), cut(loop[j:]))
                out += [((head,) + a + b + c) for a, b, c in product(*parts)]
        return out

    return tuple(cut(tuple(range(n))))


def _turned(cells: Cells, step: int) -> Cells:
    """``cells`` of a hexagon patch with the outline turned by ``step``."""
    return tuple(tuple((v + step) % 6 if v < 6 else v for v in c) for c in cells)  # type: ignore[misc]


# One new vertex (6) joined to every second outline vertex: three quads.
_STAR: Cells = ((0, 1, 2, 6), (2, 3, 4, 6), (4, 5, 0, 6))
# Two new vertices behind the outline edge (0, 1): four quads. This is cut 2 of
# ``_tri_removal.resplit_straight_boundary_quads``.
_PAIR: Cells = ((5, 0, 6, 4), (0, 1, 7, 6), (1, 2, 3, 7), (6, 7, 3, 4))
# A smaller quad inside the quad, corner joined to corner: five quads.
_INSET: Cells = ((4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))

_STARS = tuple(_turned(_STAR, k) for k in range(2))
_PAIRS = tuple(_turned(_PAIR, k) for k in range(6))


# -- vertex placement ----------------------------------------------------------


def _worst_sine(outline: np.ndarray, new_xy: np.ndarray, cells: Cells) -> np.ndarray:
    """Worst corner sine for each of the ``(n, m, 2)`` placements ``new_xy``."""
    fixed = np.broadcast_to(outline, (len(new_xy),) + outline.shape)
    xy = np.concatenate([fixed, new_xy], axis=1)
    return corner_sines(xy[:, np.asarray(cells)]).min(axis=(1, 2))


def _improve(outline: np.ndarray, new_xy: np.ndarray, cells: Cells,
             rounds: int = 14) -> Tuple[float, np.ndarray]:
    """Pattern search for the placement with the largest worst corner sine.

    Each new vertex in turn steps towards or away from every outline vertex;
    the step is halved when no vertex improves. The steps follow the shape of
    the patch, so a long thin patch is searched as well as a round one.
    """
    best = new_xy.copy()
    sine = float(_worst_sine(outline, best[None], cells)[0])
    step = 0.25
    for _ in range(rounds):
        moved = False
        for m in range(len(best)):
            to_vertex = outline - best[m]
            moves = step * np.concatenate([to_vertex, -to_vertex])
            trial = np.repeat(best[None], len(moves), axis=0)
            trial[:, m] += moves
            sines = _worst_sine(outline, trial, cells)
            k = int(np.argmax(np.round(sines, 9)))
            if sines[k] > sine + 1e-9:
                sine, best, moved = float(sines[k]), trial[k], True
        if not moved:
            step *= 0.5
    return sine, best


def _best_seed(outline: np.ndarray, seeds: np.ndarray, cells: Cells) -> Tuple[float, np.ndarray]:
    """The placement of ``seeds`` (``(n, m, 2)``) with the best worst sine."""
    sines = np.round(_worst_sine(outline, seeds, cells), 9)
    k = int(np.argmax(sines))
    return float(sines[k]), seeds[k]


def _star_seeds(outline: np.ndarray) -> np.ndarray:
    """Points on every chord of the outline."""
    i, j = np.triu_indices(len(outline), 1)
    t = np.array([0.2, 0.35, 0.5, 0.65, 0.8])[:, None, None]
    return ((1.0 - t) * outline[i] + t * outline[j]).reshape(-1, 1, 2)


def _pair_seeds(outline: np.ndarray, step: int) -> np.ndarray:
    """Points between the two ends of outline edge ``step`` and the centre."""
    a, b, centre = outline[step], outline[(step + 1) % 6], outline.mean(axis=0)
    t = np.array([0.15, 0.3, 0.45, 0.6, 0.8])
    first = a + t[:, None] * (centre - a)
    second = b + t[:, None] * (centre - b)
    return np.array([(p, q) for p in first for q in second])


def _inset_seeds(outline: np.ndarray, notch: int) -> np.ndarray:
    """Corners of an inner quad on the rays from a point ``k`` to the corners.

    ``k`` runs along the diagonal from the bad corner ``notch``, which is inside
    the quad. For every ``k`` there, some choice of ray fractions gives five
    strictly convex quads, so this pattern works for any quad that has a
    positive area and does not cross itself.
    """
    fractions = np.array(list(product((0.15, 0.35, 0.6, 0.85), repeat=4)))
    start, end = outline[notch], outline[(notch + 2) % 4]
    seeds = []
    for u in (0.15, 0.3, 0.5, 0.7, 0.85):
        k = start + u * (end - start)
        seeds.append(k + fractions[:, :, None] * (outline - k))
    return np.concatenate(seeds)


# -- re-cutting ----------------------------------------------------------------


_OVERLAP = -1


class _QuadPatches:
    """Quads with an edge table that is kept current while patches are re-cut."""

    def __init__(self, quads: np.ndarray, points: np.ndarray) -> None:
        self.xy = [p for p in np.asarray(points, dtype=float)[:, :2]]
        polys = np.asarray(points, dtype=float)[:, :2][quads]
        flip = _doubled_area(polys) < 0.0
        self.rows: List[List[int]] = [
            [int(v) for v in (q[::-1] if f else q)] for q, f in zip(quads, flip, strict=True)
        ]
        self.changed: Set[int] = set()
        self._across: Dict[Tuple[int, int], int] = {}
        for r in range(len(self.rows)):
            self._link(r)

    def _link(self, r: int) -> None:
        q = self.rows[r]
        for k in range(4):
            edge = (q[k], q[(k + 1) % 4])
            # Two quads on the same side of an edge overlap: use neither.
            self._across[edge] = _OVERLAP if edge in self._across else r

    def outline(self, loop: Sequence[int]) -> np.ndarray:
        return np.array([self.xy[v] for v in loop])

    def is_bad(self, r: int) -> bool:
        return bool(corner_sines(self.outline(self.rows[r])).min() <= FLAT_SINE)

    def grow(self, patch: _Patch) -> Iterator[_Patch]:
        """``patch`` joined with each quad that shares exactly one edge with it."""
        n = len(patch.loop)
        for k in range(n):
            u, v = patch.loop[k], patch.loop[(k + 1) % n]
            r = self._across.get((v, u))
            if r is None or r == _OVERLAP or r in patch.rows:
                continue
            q = self.rows[r]
            t = q.index(v)
            if q[(t + 1) % 4] != u:
                continue
            loop = patch.loop[: k + 1] + [q[(t + 2) % 4], q[(t + 3) % 4]] + patch.loop[k + 1 :]
            if len(set(loop)) == n + 2:
                yield _Patch(patch.rows + (r,), loop)

    def apply(self, cut: _Recut, first_new: int) -> None:
        """Replace the quads of ``cut.patch``; extra quads go to the end."""
        self.xy += [p for p in cut.new_xy]
        ids = cut.patch.loop + [first_new + m for m in range(len(cut.new_xy))]
        for r in cut.patch.rows:
            q = self.rows[r]
            for k in range(4):
                self._across.pop((q[k], q[(k + 1) % 4]), None)
        free = sorted(cut.patch.rows)
        for cell in cut.cells:
            row = [ids[v] for v in cell]
            if free:
                r = free.pop(0)
                self.rows[r] = row
            else:
                r = len(self.rows)
                self.rows.append(row)
            self.changed.add(r)
            self._link(r)


_NO_XY = np.empty((0, 2))


def _best_split(mesh: _QuadPatches, patches: List[_Patch]) -> Optional[_Recut]:
    """Best re-cut of any of ``patches`` (one size) without a new vertex."""
    if not patches:
        return None
    ways = _splits(len(patches[0].loop))
    outlines = np.array([mesh.outline(p.loop) for p in patches])
    sines = corner_sines(outlines[:, np.asarray(ways)]).min(axis=(-1, -2))
    p, w = np.unravel_index(int(np.argmax(np.round(sines, 9))), sines.shape)
    return _Recut(float(sines[p, w]), patches[p], ways[w], _NO_XY)


def _improved(mesh: _QuadPatches, cut: _Recut) -> _Recut:
    sine, new_xy = _improve(mesh.outline(cut.patch.loop), cut.new_xy, cut.cells)
    return cut._replace(sine=sine, new_xy=new_xy)


def _best_placed(mesh: _QuadPatches, patches: List[_Patch], kind: str) -> Optional[_Recut]:
    """Best re-cut of any hexagon of ``patches`` with one or two new vertices.

    Only the ``SEARCHED`` patterns with the best starting placement are improved
    by the pattern search, which is the slow part."""
    starts: List[_Recut] = []
    for patch in patches:
        outline = mesh.outline(patch.loop)
        for step, cells in enumerate(_STARS if kind == "star" else _PAIRS):
            seeds = _star_seeds(outline) if kind == "star" else _pair_seeds(outline, step)
            sine, new_xy = _best_seed(outline, seeds, cells)
            starts.append(_Recut(sine, patch, cells, new_xy))
    starts.sort(key=lambda c: -c.sine)  # stable: ties keep the row order
    ends = [_improved(mesh, c) for c in starts[:SEARCHED]]
    return max(ends, key=lambda c: round(c.sine, 9), default=None)


def _inset(mesh: _QuadPatches, patch: _Patch) -> _Recut:
    """Re-cut of one quad with four new vertices (always possible)."""
    outline = mesh.outline(patch.loop)
    notch = int(np.argmin(corner_sines(outline)))
    sine, new_xy = _best_seed(outline, _inset_seeds(outline, notch), _INSET)
    return _improved(mesh, _Recut(sine, patch, _INSET, new_xy))


def _choose(mesh: _QuadPatches, r: int) -> Optional[Tuple[str, _Recut]]:
    """The re-cut for bad quad ``r``: see ``SINE_LADDER`` for the rule."""
    alone = _Patch((r,), list(mesh.rows[r]))
    hexagons = list(mesh.grow(alone))
    octagons: Dict[frozenset, _Patch] = {}
    for h in hexagons:
        for o in mesh.grow(h):
            octagons.setdefault(frozenset(o.rows), o)
    makers = (
        ("two quads", lambda: _best_split(mesh, hexagons)),
        ("three quads", lambda: _best_split(mesh, list(octagons.values()))),
        ("one vertex", lambda: _best_placed(mesh, hexagons, "star")),
        ("two vertices", lambda: _best_placed(mesh, hexagons, "pair")),
        ("four vertices", lambda: _inset(mesh, alone)),
    )
    done: Dict[str, Optional[_Recut]] = {}
    for wanted in SINE_LADDER:
        for kind, make in makers:
            if kind not in done:
                done[kind] = make()
            cut = done[kind]
            if cut is not None and cut.sine > wanted:
                return kind, cut
    return None


def convexify_arrays(
    quads: np.ndarray, points: np.ndarray
) -> Tuple[np.ndarray, np.ndarray, ConvexifyReport]:
    """Re-cut every quad that is not strictly convex.

    Args:
        quads: ``(n, 4)`` vertex ids. Elements that are not quads are left out
            by the caller; their edges then count as a fixed outline.
        points: ``(p, 2)`` or ``(p, 3)`` coordinates.

    Returns:
        ``(quads, points, report)``. ``points`` starts with the input rows,
        unchanged; new vertices follow, with the mean depth of their patch.
        Rows that were not re-cut keep their place and vertex order. With no
        bad quad both arrays are returned as they came in.

    Each re-cut removes at least one bad quad and makes none, so the loop over
    the bad rows ends after at most ``report.found`` re-cuts. Nothing depends on
    hash order or on a random number, so equal input gives equal output.
    """
    quads = np.asarray(quads, dtype=int).reshape(-1, 4)
    points = np.asarray(points, dtype=float)
    bad = nonconvex_rows(quads, points)
    if not len(bad):
        return quads, points, ConvexifyReport(0, 0, {}, 0)

    mesh = _QuadPatches(quads, points)
    recuts: Dict[str, int] = {}
    depths: List[np.ndarray] = []
    remaining = 0
    for r in (int(b) for b in bad):
        if r in mesh.changed:
            continue  # an earlier re-cut took this quad with it
        found = _choose(mesh, r)
        if found is None:
            remaining += 1
            continue
        kind, cut = found
        first_new = len(mesh.xy)
        mesh.apply(cut, first_new)
        recuts[kind] = recuts.get(kind, 0) + 1
        for _ in cut.new_xy:
            depths.append(points[[v for v in cut.patch.loop if v < len(points)], 2:].mean(axis=0))

    out = np.array([mesh.rows[r] if r in mesh.changed or r >= len(quads) else quads[r]
                    for r in range(len(mesh.rows))], dtype=int).reshape(-1, 4)
    if depths:
        added = np.hstack([np.array(mesh.xy[len(points):]), np.array(depths)])
        points = np.vstack([points, added])
    return out, points, ConvexifyReport(len(bad), remaining, recuts, len(depths))


def quad_row_mask(conn: np.ndarray) -> np.ndarray:
    """True for the rows with four distinct vertices.

    A triangle in a four-column table repeats a vertex (``[a, b, c, c]``) or is
    padded with a negative id (``[a, b, c, -1]``); both give False, and so does
    every row of a three-column table.
    """
    conn = np.asarray(conn)
    if conn.ndim != 2 or conn.shape[1] != 4:
        return np.zeros(len(conn), dtype=bool)
    ids = np.sort(conn, axis=1)
    return (ids[:, 0] >= 0) & (np.diff(ids, axis=1) != 0).all(axis=1)


def convexify_quads(mesh: CHILmesh, protected: Optional[Iterable[int]] = None) -> CHILmesh:
    """``mesh`` with every quad strictly convex; see ``convexify_arrays``.

    Args:
        mesh: Conforming quad or mixed mesh. It is not changed.
        protected: Ids of the vertices that must not move. This version moves
            no vertex at all, so every id is safe.

    Returns:
        ``mesh`` itself when no quad was re-cut. Otherwise a new mesh: triangle rows
        and good quads keep their place and vertex order, new vertices and
        quads follow at the end.

    Warns:
        RuntimeWarning: some quads have no strictly convex re-cut, which means
            that they have no area or cross themselves.
    """
    conn = np.asarray(mesh.connectivity_list, dtype=int)
    is_quad = quad_row_mask(conn)
    rows, points, report = convexify_arrays(conn[is_quad], mesh.points)
    warn_remaining(report)
    if report.found == report.remaining:  # nothing bad, or nothing to be done
        return mesh
    out = conn.copy()
    n = int(is_quad.sum())
    out[is_quad] = rows[:n]
    return CHILmesh(np.vstack([out, rows[n:]]), points.copy(),
                    grid_name=getattr(mesh, "grid_name", None))


def warn_remaining(report: ConvexifyReport) -> None:
    """Say how many quads stay non-convex, so that they are never hidden."""
    if report.remaining:
        warnings.warn(
            f"{report.remaining} quad(s) are not strictly convex and have no "
            "convex re-cut (no area, or the outline crosses itself)",
            RuntimeWarning, stacklevel=3)
