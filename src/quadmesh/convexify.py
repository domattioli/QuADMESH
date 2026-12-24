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
arrays out) accept any conforming quad mesh. They re-cut a small patch around
each such quad. The outline of the patch never changes and every new quad is
strictly convex, so the new quads tile the patch exactly: no hole, no overlap,
no hanging node, same area, and no vertex moves. All new vertices are inside the
patch, so the domain boundary is not split either.

Afterwards quads that are convex but have a very sharp or a very flat corner
(``LOW_SINE``) are re-cut the same way where that helps.
"""

from __future__ import annotations

import warnings
from functools import lru_cache
from itertools import combinations, product
from typing import Callable, Dict, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

import numpy as np

from chilmesh import CHILmesh

from ._rows import quad_row_mask

# A corner whose sine is at or below this is not strictly convex. The value is
# far below any usable corner and far above the rounding error of a midpoint.
FLAT_SINE = 1e-6

# A strictly convex quad with a corner sine up to LOW_SINE is re-cut too, if the
# re-cut reaches a higher step of SINE_LADDER. Only up to VERY_LOW_SINE may that
# add vertices: every new vertex makes the edges around it shorter than the size
# the triangle mesh asked for.
LOW_SINE = 0.2
VERY_LOW_SINE = 0.05

# Wanted worst corner sine of a re-cut patch, tried from left to right. The
# cheapest re-cut (fewest new vertices) that reaches the current value wins.
SINE_LADDER = (0.3, 0.2, 0.1, 0.05, 0.02, 0.005, FLAT_SINE)

# A new edge should have at least GOOD_SIDE times the mean length of the outline
# edges. SIDE_WEIGHT is the weight of that against the corner sines: 0.5 breaks
# the edge-length limit of tests/test_size_drift_report.py, 1.5 costs median shape.
GOOD_SIDE = 0.8
SIDE_WEIGHT = 1.0

# Largest patch, in quads, for a re-cut without and with a new vertex.
SPLIT_QUADS = 4
STAR_QUADS = 3

# Starting placements per re-cut kind that go through the pattern search.
SEARCHED = 2

Cell = Tuple[int, int, int, int]
Cells = Tuple[Cell, ...]


class ConvexifyReport(NamedTuple):
    """What ``convexify_arrays`` did."""

    found: int  # quads that were not strictly convex
    remaining: int  # quads that still are not (see ``_inset`` for when)
    improved: int  # re-cuts done for a convex quad with a low corner sine
    recuts: Dict[str, int]  # re-cuts done, by kind
    new_vertices: int


class _Patch(NamedTuple):
    rows: Tuple[int, ...]  # quads the patch is made of
    loop: List[int]  # its outline, counter-clockwise vertex ids


class _Recut(NamedTuple):
    grade: float  # see _grade
    worst: float  # see _grade
    patch: _Patch
    cells: Cells  # new quads; index k < len(loop) is loop[k], else a new vertex
    new_xy: np.ndarray  # (m, 2) coordinates of the new vertices


def corner_sines(polys: np.ndarray) -> np.ndarray:
    """Signed corner sines of ``(..., k, 2)`` counter-clockwise polygons.

    Positive is convex, 0 is straight, negative is reflex. A corner next to an
    edge of length 0 gets -1. For a quad the smallest value is its minimum
    scaled Jacobian.
    """
    return _sines(*_sides(polys))


def _sides(polys: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Vector and length of the side that starts at each corner."""
    k = polys.shape[-2]
    ahead = polys[..., [*range(1, k), 0], :] - polys
    return ahead, np.sqrt(ahead[..., 0] ** 2 + ahead[..., 1] ** 2)


def _sines(ahead: np.ndarray, length: np.ndarray) -> np.ndarray:
    """``corner_sines`` from the result of ``_sides``."""
    k = length.shape[-1]
    last = [k - 1, *range(k - 1)]
    back = ahead[..., last, :]
    cross = back[..., 0] * ahead[..., 1] - back[..., 1] * ahead[..., 0]
    scale = length * length[..., last]
    ok = scale > 0.0
    return np.where(ok, cross / np.where(ok, scale, 1.0), -1.0)


def _clockwise(quads_xy: np.ndarray) -> np.ndarray:
    """True for the ``(..., 4, 2)`` quads with a negative area. Differences
    first: map coordinates are large and the quads are small."""
    d = quads_xy[..., 2:, :] - quads_xy[..., :2, :]  # the two diagonals
    return d[..., 0, 0] * d[..., 1, 1] - d[..., 0, 1] * d[..., 1, 0] < 0.0


def nonconvex_rows(quads: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Row indices of the quads that are not strictly convex, either winding."""
    quads = np.asarray(quads, dtype=int).reshape(-1, 4)
    if not len(quads):
        return np.empty(0, dtype=int)
    polys = np.asarray(points, dtype=float)[:, :2][quads]
    sign = np.where(_clockwise(polys), -1.0, 1.0)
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


@lru_cache(maxsize=None)
def _stars(n: int) -> Tuple[Cells, ...]:
    """Every way to cut an ``n``-gon into quads with one new vertex, ``n``."""
    out = []
    for first in (0, 1):
        ring = range(first, n, 2)
        for size in range(3, len(ring) + 1):
            for ends in combinations(ring, size):
                sectors = []
                for a, b in zip(ends, ends[1:] + (ends[0] + n,), strict=True):
                    ids = [v % n for v in range(a, b + 1)] + [n]
                    ways = [tuple(tuple(ids[v] for v in c) for c in cells) for cells in _splits(len(ids))]
                    # A further edge to the new vertex belongs to a larger ``ends``.
                    sectors.append([w for w in ways if sum(n in c for c in w) == 1])
                out += [sum(parts, ()) for parts in product(*sectors)]
    return tuple(out)


# Two new vertices behind the outline edge (0, 1): four quads. This is cut 2 of
# ``_tri_removal.resplit_straight_boundary_quads``.
_PAIR: Cells = ((5, 0, 6, 4), (0, 1, 7, 6), (1, 2, 3, 7), (6, 7, 3, 4))
# A smaller quad inside the quad, corner joined to corner: five quads.
_INSET: Cells = ((4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))

_PAIRS = tuple(_turned(_PAIR, k) for k in range(6))


# -- vertex placement ----------------------------------------------------------


@lru_cache(maxsize=None)
def _new_sides(ways: Tuple[Cells, ...], n: int) -> np.ndarray:
    """``(w, c, 4)`` mask of the cell sides that are not on the ``n``-gon outline."""
    return np.array([[[not (max(e) < n and (e[0] - e[1]) % n in (1, n - 1))
                       for e in zip(c, c[1:] + c[:1], strict=True)] for c in cells] for cells in ways])


def _grade(cells_xy: np.ndarray, new: np.ndarray, outline: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """``(grade, worst)`` of sets of cells, ``cells_xy`` being ``(..., c, 4, 2)``.

    ``worst`` is the smallest corner sine over the ``c`` cells or, if smaller,
    the length of the shortest side in ``new`` relative to the mean edge of
    ``outline``. ``grade``, which the search maximises, adds two means, so that
    the cells which do not hold the worst corner get a good shape too: the mean
    over the cells of their smallest sine, and the mean over the new sides of
    their length up to ``GOOD_SIDE``. Sines do not see size, so without the
    lengths a new vertex may end up next to an old one. The grade is rounded, so
    that equal choices tie on every machine and the first one wins.
    """
    ahead, length = _sides(cells_xy)
    sine = _sines(ahead, length).min(axis=-1)
    around = np.maximum(_sides(outline)[1].mean(axis=-1), np.finfo(float).tiny)
    side = length / around.reshape(around.shape + (1,) * (length.ndim - around.ndim))
    worst = np.minimum(sine.min(axis=-1), np.where(new, side, np.inf).min(axis=(-1, -2)))
    good = (np.minimum(side / GOOD_SIDE, 1.0) * new).sum(axis=(-1, -2)) / new.sum(axis=(-1, -2))
    grade = np.where(worst > FLAT_SINE, worst + sine.mean(axis=-1) + SIDE_WEIGHT * good, worst)
    return np.round(grade, 9), worst


def _grade_placements(outline: np.ndarray, new_xy: np.ndarray,
                      cells: Cells) -> Tuple[np.ndarray, np.ndarray]:
    """``_grade`` for each of the ``(n, m, 2)`` placements ``new_xy``."""
    fixed = np.broadcast_to(outline, (len(new_xy),) + outline.shape)
    return _grade(np.concatenate([fixed, new_xy], axis=1)[:, np.asarray(cells)],
                  _new_sides((cells,), len(outline))[0], outline)


def _improve(outline: np.ndarray, new_xy: np.ndarray, cells: Cells,
             rounds: int = 14) -> Tuple[float, float, np.ndarray]:
    """Pattern search for the placement with the best grade.

    Each new vertex in turn steps towards or away from every outline vertex;
    the step is halved when no vertex improves. The steps follow the shape of
    the patch, so a long thin patch is searched as well as a round one.
    Returns ``(grade, worst, placement)``.
    """
    best = new_xy.copy()
    grades, worsts = _grade_placements(outline, best[None], cells)
    grade, worst = float(grades[0]), float(worsts[0])
    step = 0.25
    for _ in range(rounds):
        moved = False
        for m in range(len(best)):
            to_vertex = outline - best[m]
            moves = step * np.concatenate([to_vertex, -to_vertex])
            trial = np.repeat(best[None], len(moves), axis=0)
            trial[:, m] += moves
            grades, worsts = _grade_placements(outline, trial, cells)
            k = int(np.argmax(grades))
            if grades[k] > grade + 1e-9:
                grade, worst, best, moved = float(grades[k]), float(worsts[k]), trial[k], True
        if not moved:
            step *= 0.5
    return grade, worst, best


def _best_seed(outline: np.ndarray, seeds: np.ndarray, cells: Cells) -> Tuple[float, float, np.ndarray]:
    """``(grade, worst, placement)`` of the best of ``seeds`` (``(n, m, 2)``)."""
    grades, worsts = _grade_placements(outline, seeds, cells)
    k = int(np.argmax(grades))
    return float(grades[k]), float(worsts[k]), seeds[k]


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


def _cross(a: np.ndarray, b: np.ndarray) -> float:
    return float(a[0] * b[1] - a[1] * b[0])


def _inset_seeds(outline: np.ndarray, notch: int) -> np.ndarray:
    """Corners of an inner quad on the rays from a point ``k`` to the corners.

    ``k`` runs along the diagonal from the bad corner ``notch`` to the opposite
    corner, which is inside the quad. An inner corner at fraction ``f`` of its
    ray cuts the tip off a triangle ``(corner, next corner, k)``, so the four
    outer cells are strictly convex for any fractions. The inner cell is too
    when its corner on the ray to ``notch`` lies beyond the line through its two
    neighbours. That line meets the ray at ``f * reach``, with ``reach`` >= 1
    the point where the line through the two neighbours of ``notch`` meets it.
    The first seed of each ``k`` is built that way, so this pattern works for
    every bad quad with a proper outline; the others may have a better shape.
    """
    grid = np.array(list(product((0.15, 0.35, 0.6, 0.85), repeat=4)))
    start, before, after = outline[notch], outline[notch - 1], outline[(notch + 1) % 4]
    diagonal = outline[(notch + 2) % 4] - start
    chord = after - before
    seeds = []
    for u in (0.15, 0.3, 0.5, 0.7, 0.85):
        k = start + u * diagonal
        down = _cross(start - k, chord)
        reach = max(1.0, _cross(before - k, chord) / down) if down else 1.0
        safe = np.full(4, 0.5 / reach)
        safe[notch] = 0.75
        fractions = np.vstack([safe, grid])
        seeds.append(k + fractions[:, :, None] * (outline - k))
    return np.concatenate(seeds)


# -- re-cutting ----------------------------------------------------------------


_OVERLAP = -1


class _QuadPatches:
    """Quads with an edge table that is kept current while patches are re-cut."""

    def __init__(self, quads: np.ndarray, points: np.ndarray) -> None:
        self.n_given = len(points)
        self.xy = list(points[:, :2])
        self.depth = list(points[:, 2:])  # empty rows for (p, 2) points
        polys = points[:, :2][quads]
        flip = _clockwise(polys)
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

    def apply(self, cut: _Recut) -> None:
        """Replace the quads of ``cut.patch``; extra quads go to the end.

        A new vertex gets the mean depth of the patch outline."""
        ids = cut.patch.loop + [len(self.xy) + m for m in range(len(cut.new_xy))]
        depth = np.mean([self.depth[v] for v in cut.patch.loop], axis=0)
        self.xy += list(cut.new_xy)
        self.depth += [depth] * len(cut.new_xy)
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

    def table(self, given: np.ndarray) -> np.ndarray:
        """All quads as an array; a quad that was not re-cut keeps the vertex
        order it has in ``given``."""
        rows = [given[r] if r < len(given) and r not in self.changed else row
                for r, row in enumerate(self.rows)]
        return np.array(rows, dtype=int).reshape(-1, 4)


_NO_XY = np.empty((0, 2))


def _best_split(mesh: _QuadPatches, patches: List[_Patch]) -> Optional[_Recut]:
    """Best re-cut of any of ``patches`` (one size) without a new vertex."""
    if not patches:
        return None
    ways = _splits(len(patches[0].loop))
    outlines = np.array([mesh.outline(p.loop) for p in patches])
    new = _new_sides(ways, len(patches[0].loop))
    grades, worst = _grade(outlines[:, np.asarray(ways)], new, outlines)
    p, w = np.unravel_index(int(np.argmax(grades)), grades.shape)
    return _Recut(float(grades[p, w]), float(worst[p, w]), patches[p], ways[w], _NO_XY)


def _improved(mesh: _QuadPatches, cut: _Recut) -> _Recut:
    grade, worst, new_xy = _improve(mesh.outline(cut.patch.loop), cut.new_xy, cut.cells)
    return cut._replace(grade=grade, worst=worst, new_xy=new_xy)


def _refined(mesh: _QuadPatches, starts: List[_Recut]) -> Optional[_Recut]:
    """Best result of the pattern search from the ``SEARCHED`` best ``starts``.

    The search is the slow part, so the other starts do not get one."""
    ranked = sorted(starts, key=lambda c: -c.grade)  # stable: ties keep the row order
    return max((_improved(mesh, c) for c in ranked[:SEARCHED]), key=lambda c: c.grade, default=None)


def _best_star(mesh: _QuadPatches, patches: List[_Patch]) -> Optional[_Recut]:
    """Best re-cut of any of ``patches`` with one new vertex."""
    starts: List[_Recut] = []
    for patch in patches:
        outline = mesh.outline(patch.loop)
        ways, seeds = _stars(len(outline)), _star_seeds(outline)
        fixed = np.broadcast_to(outline, (len(seeds),) + outline.shape)
        cells_xy = np.concatenate([fixed, seeds], axis=1)[:, np.asarray(ways)]
        grades, worst = _grade(cells_xy, _new_sides(ways, len(outline)), outline)
        for w, k in enumerate(np.argmax(grades, axis=0)):
            starts.append(_Recut(float(grades[k, w]), float(worst[k, w]), patch, ways[w], seeds[k]))
    return _refined(mesh, starts)


def _best_pair(mesh: _QuadPatches, patches: List[_Patch]) -> Optional[_Recut]:
    """Best re-cut of any hexagon of ``patches`` with two new vertices."""
    starts: List[_Recut] = []
    for patch in patches:
        outline = mesh.outline(patch.loop)
        for step, cells in enumerate(_PAIRS):
            grade, worst, new_xy = _best_seed(outline, _pair_seeds(outline, step), cells)
            starts.append(_Recut(grade, worst, patch, cells, new_xy))
    return _refined(mesh, starts)


def _inset(mesh: _QuadPatches, patches: List[_Patch]) -> _Recut:
    """Re-cut of one quad, the only one of ``patches``, with four new vertices.

    It exists for every quad with a straight or a reflex corner. The exception
    is an outline that crosses or touches itself (so also a quad with no area),
    or one so thin that no cut has every corner sine above ``FLAT_SINE``."""
    (patch,) = patches
    outline = mesh.outline(patch.loop)
    notch = int(np.argmin(corner_sines(outline)))
    grade, worst, new_xy = _best_seed(outline, _inset_seeds(outline, notch), _INSET)
    return _improved(mesh, _Recut(grade, worst, patch, _INSET, new_xy))


def _patches_around(mesh: _QuadPatches, r: int) -> Callable[[int], List[_Patch]]:
    """A function that gives the patches of ``size`` quads which hold quad ``r``."""

    @lru_cache(maxsize=None)
    def patches(size: int) -> List[_Patch]:
        if size == 1:
            return [_Patch((r,), list(mesh.rows[r]))]
        found: Dict[frozenset, _Patch] = {}
        for smaller in patches(size - 1):
            for patch in mesh.grow(smaller):
                found.setdefault(frozenset(patch.rows), patch)
        return list(found.values())

    return patches


def _choose(mesh: _QuadPatches, r: int, above: float) -> Optional[Tuple[str, _Recut]]:
    """The re-cut for quad ``r``: see ``SINE_LADDER`` for the rule.

    ``above`` is the worst corner sine of the quad, 0 if it is not convex. The
    re-cut reaches a step of the ladder that is higher than that."""
    patches = _patches_around(mesh, r)
    makers: List[Tuple[str, Callable[[_QuadPatches, List[_Patch]], Optional[_Recut]], int]] = [
        *(("no vertex", _best_split, n) for n in range(2, SPLIT_QUADS + 1)),
        *(("one vertex", _best_star, n) for n in range(2, STAR_QUADS + 1)),
        ("two vertices", _best_pair, 2),
        ("four vertices", _inset, 1),
    ]
    done: Dict[int, Optional[_Recut]] = {}
    for wanted in SINE_LADDER:
        if wanted <= above:
            break
        for k, (kind, make, size) in enumerate(makers):
            if above > VERY_LOW_SINE and kind != "no vertex":
                break
            if k not in done:
                done[k] = make(mesh, patches(size))
            cut = done[k]
            if cut is not None and cut.worst > wanted:
                return kind, cut
    return None


def _recut_up_to(mesh: _QuadPatches, limit: float, recuts: Dict[str, int]) -> int:
    """Re-cut the quads whose worst corner sine is at most ``limit``. A quad that
    an earlier re-cut improved is left out. Returns the number of re-cuts."""

    n = 0
    sines = corner_sines(np.array(mesh.xy)[np.array(mesh.rows)]).min(axis=1)
    for r in np.flatnonzero(sines <= limit):
        sine = float(corner_sines(mesh.outline(mesh.rows[r])).min())
        if sine > limit:
            continue
        chosen = _choose(mesh, int(r), sine if sine > FLAT_SINE else 0.0)
        if chosen is not None:
            kind, cut = chosen
            recuts[kind] = recuts.get(kind, 0) + 1
            mesh.apply(cut)
            n += 1
    return n


def convexify_arrays(
    quads: np.ndarray, points: np.ndarray
) -> Tuple[np.ndarray, np.ndarray, ConvexifyReport]:
    """Re-cut every quad that is not strictly convex, then those that have a
    corner sine up to ``LOW_SINE`` and a clearly better re-cut.

    Args:
        quads: ``(n, 4)`` vertex ids. Elements that are not quads are left out
            by the caller; their edges then count as a fixed outline.
        points: ``(p, 2)`` or ``(p, 3)`` coordinates.

    Returns:
        ``(quads, points, report)``. ``points`` starts with the input rows,
        unchanged; new vertices follow, with the mean depth of their patch.
        Rows that were not re-cut keep their place and vertex order. When
        nothing was re-cut both arrays are returned as they came in.

    Each re-cut removes at least one bad quad and makes none, so the first pass
    ends after at most ``report.found`` re-cuts. The second pass visits each quad
    once. Nothing depends on hash order or on a random number, so equal input
    gives equal output.
    """
    quads = np.asarray(quads, dtype=int).reshape(-1, 4)
    points = np.asarray(points, dtype=float)
    found = len(nonconvex_rows(quads, points))
    if not len(quads):
        return quads, points, ConvexifyReport(0, 0, 0, {}, 0)

    mesh = _QuadPatches(quads, points)
    recuts: Dict[str, int] = {}
    _recut_up_to(mesh, FLAT_SINE, recuts)
    improved = _recut_up_to(mesh, LOW_SINE, recuts)
    if not recuts:
        return quads, points, ConvexifyReport(found, found, 0, {}, 0)

    new_vertices = len(mesh.xy) - mesh.n_given
    if new_vertices:
        points = np.vstack([points, np.hstack([mesh.xy[mesh.n_given:], mesh.depth[mesh.n_given:]])])
    out = mesh.table(quads)
    remaining = len(nonconvex_rows(out, points))
    return out, points, ConvexifyReport(found, remaining, improved, recuts, new_vertices)


def convexify_quads(mesh: CHILmesh, protected: Optional[Iterable[int]] = None) -> CHILmesh:
    """``mesh`` with every quad strictly convex; see ``convexify_arrays``.

    Args:
        mesh: Conforming quad or mixed mesh. It is not changed.
        protected: Ids of the vertices that must not move. It changes nothing:
            no vertex moves. (Moving interior vertices as well was tried on 79
            meshes; it saved 17 of 13009 quads on raw output and was never used
            on post-processed output.)

    Returns:
        ``mesh`` itself when no quad was re-cut. Otherwise a new mesh: triangle rows
        and good quads keep their place and vertex order, new vertices and
        quads follow at the end.

    Warns:
        RuntimeWarning: some quads have no strictly convex re-cut (see
            ``_inset`` for when); the message has their number.
    """
    conn = np.asarray(mesh.connectivity_list, dtype=int)
    is_quad = quad_row_mask(conn)
    rows, points, report = convexify_arrays(conn[is_quad], mesh.points)
    warn_remaining(report)
    if not report.recuts:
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
            "convex re-cut (the outline crosses or touches itself, or is too thin)",
            RuntimeWarning, stacklevel=3)
