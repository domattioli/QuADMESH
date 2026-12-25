"""Fewer irregular vertices and fewer short edges in a quad mesh with a fixed outline.

The layer sweep closes a leftover triangle at the outline with a vertex at the
middle of its boundary edge. Two such vertices can leave together: the strip of
quads between them is closed like a zip, its two sides become one line. That
takes away the two vertices and the quads of the strip, and no vertex of the
input outline. ``_close_strips`` does this first.

After that ``_local_steps`` makes small changes near irregular vertices: cut a
patch of quads again, close a quad across its diagonal, open two edges into a quad.
``_walks`` moves a flat quad at the outline along it, to a place where one of the
small changes can take it away. ``_open_flats`` gives each flat quad that is left a
second quad at its flat corner, with new vertices when it must.

A change counts only when the cost of the place gets lower after the vertices
around it were moved to their new places. The cost holds the valence of the
vertices, the shape of the quads and the length of the edges relative to the
wanted size. The outline never changes, apart from the middle vertices.
"""
from __future__ import annotations

import heapq
import warnings
from collections import Counter
from functools import lru_cache
from math import atan2, hypot, pi
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

import numpy as np

from chilmesh import CHILmesh

from ._rows import quad_row_mask
from .cleanup_boundary_quads import _protected_mask, vertices_at
from .convexify import _INSET, _clockwise, _splits, _stars

# Longest strip that is tried, in quads, and how many strips per start vertex.
MAX_STRIP = 14
STRIPS_TRIED = 6
# Sweeps of the averaging that finds new places for the vertices of a change.
RELAX_SWEEPS = 5
# Largest patch that is cut again, in quads, and the largest outline that may get a
# new vertex inside.
PATCH_QUADS = 4
STAR_CORNERS = 10
# Full trials at one vertex: cuts of patches, among them cuts that leave the valences
# as good as they are, and quads that are closed.
RECUTS_TRIED, EVEN_TRIED, CLOSED_TRIED = 8, 4, 3
# A change must gain ``LEAST``. The quads around it, which only get other places, may
# give at most the share ``SAVED`` of their cost to that; this rules most changes out
# before their new places are known.
LEAST, SAVED = 0.1, 0.3
# Longest walk along the outline, and the cost that it may run up on the way.
WALK = 8
WALK_LOSS = 4.0

# Weights of the cost, in units of one vertex with a valence of 3 or 5: a corner sine
# below 0.3, an edge shorter than ``TOO_SHORT`` or longer than ``TOO_LONG`` times the
# wanted size, and a vertex at the middle of an edge of the input outline.
LOW, SHORT, LONG, MIDDLE = 20.0, 8.0, 5.0, 3.0
TOO_SHORT, TOO_LONG = 0.7, 1.2
# ``LOW`` at the end, when the flat quads that are left must go, and the longest row of
# new vertices behind the outline that may help there.
LAST_LOW, ROW = 50.0, 4

Row = Tuple[int, ...]
Place = Tuple[float, float]


class _Change(NamedTuple):
    gain: float
    dead: Tuple[int, ...]  # quads that go
    rows: Tuple[Row, ...]  # quads that come
    moved: Dict[int, Place]
    new: Tuple[Place, ...]  # places of new vertices, ids from len(xy)


class QuadNet:
    """Quads with the lists that local changes need."""

    def __init__(self, quads, xy, size, keep, fixed=(), frozen=(), one=None) -> None:
        """``keep``: vertices that no change may delete. ``fixed``: the same, and they
        stay in their place, like those of the outline do anyway. ``frozen``: numbers
        of the quads that stay as they are. ``one``: vertices that are the same vertex
        of the mesh, as a map to one of them (see ``_split_fans``)."""
        self.one: Dict[int, int] = one or {}
        self.xy: List[Place] = [tuple(p) for p in np.asarray(xy, float)[:, :2].tolist()]
        self.size: List[float] = np.asarray(size, float).tolist()
        self.rows: Dict[int, Row] = {}
        self.at: Dict[int, Set[int]] = {}
        self.left: Dict[Tuple[int, int], int] = {}  # quad on the left of an edge
        self.next_row = 0
        self.undo: list = []
        # Tried in vain. Each entry holds until one of its quads goes.
        self.failed: Set[tuple] = set()  # cuts of patches
        self.no_step: Dict[int, frozenset] = {}  # quads near a vertex without a small change
        self.no_strip: Dict[int, Set[int]] = {}  # quads that were searched from a vertex
        # Valence costs for 0 to ``most`` quads, one block for each kind of vertex.
        self.table = np.zeros(0)
        self.block: Dict[Tuple[int, bool], int] = {}
        self.low = LOW
        # Known until something changes nearby:
        self.price: Dict[int, float] = {}  # cost of a quad where it is now
        self.joined: Dict[int, List[int]] = {}  # vertices at the edges of a vertex
        self.cell: Dict[int, frozenset] = {}  # vertices of the quads at a vertex
        self.wide: Dict[int, frozenset] = {}  # quads at the cell of a vertex
        for q in np.asarray(quads, int).tolist():
            self._add(tuple(q))
        self.most = 16 + max(map(len, self.at.values()))
        self.ahead = {a: b for a, b in self.left if (b, a) not in self.left}  # along the outline
        self.behind = {b: a for a, b in self.ahead.items()}
        self.frozen = set(frozen)
        self.fixed = {v for r in self.frozen for v in self.rows[r]}.union(fixed)
        self.keep = {v for v in keep if v in self.ahead} | self.fixed
        self.ideal: Dict[int, int] = {v: self._ideal(v) for v in self.ahead}

    # -- basic -----------------------------------------------------------------

    def _add(self, q: Row) -> None:
        r = self.next_row
        self.next_row += 1
        self._put(r, q)

    def _put(self, r: int, q: Row) -> None:
        self.rows[r] = q
        a, b, c, d = q
        left = self.left
        left[a, b] = left[b, c] = left[c, d] = left[d, a] = r
        for v in q:
            self.at.setdefault(v, set()).add(r)

    def _drop(self, r: int) -> None:
        q = self.rows.pop(r)
        self.price.pop(r, None)
        a, b, c, d = q
        for e in ((a, b), (b, c), (c, d), (d, a)):
            if self.left.get(e) == r:
                del self.left[e]
        for v in q:
            self.at[v].discard(r)

    def _ideal(self, v: int) -> int:
        """Number of quads that fits the angle of the outline at ``v``."""
        (px, py), (nx, ny), (x, y) = self.xy[self.behind[v]], self.xy[self.ahead[v]], self.xy[v]
        ax, ay, bx, by = nx - x, ny - y, px - x, py - y
        angle = atan2(ax * by - ay * bx, ax * bx + ay * by) % (2 * pi)
        return max(1, round(round(angle / (pi / 2), 9)))  # inner round: 135 degrees is a tie

    def around(self, v: int) -> List[int]:
        """Vertices joined to ``v`` by an edge."""
        out = self.joined.get(v)
        if out is None:
            out = self.joined[v] = self._neighbours(v, [self.rows[r] for r in self.at[v]])
        return out

    @staticmethod
    def _neighbours(v: int, quads: List[Row]) -> List[int]:
        out = set()
        for q in quads:
            k = q.index(v)
            out.add(q[k - 1])
            out.add(q[k - 3])
        return sorted(out)

    def _cell(self, v: int) -> frozenset:
        out = self.cell.get(v)
        if out is None:
            out = self.cell[v] = frozenset(w for r in self.at.get(v, ()) for w in self.rows[r])
        return out

    def nearby(self, v: int) -> frozenset:
        out = self.wide.get(v)
        if out is None:
            out = self.wide[v] = frozenset().union(*(self.at[w] for w in self._cell(v)))
        return out

    def _forget(self, touched: Iterable[int]) -> None:
        """Call this before the quads at the vertices ``touched`` change."""
        for v in touched:
            for w in self._cell(v):
                self.wide.pop(w, None)
        for v in touched:
            self.cell.pop(v, None)
            self.wide.pop(v, None)
            self.joined.pop(v, None)

    def off(self, v: int) -> bool:
        """Is ``v`` irregular, or a vertex of the outline that may go?"""
        n = len(self.at[v])
        return n > 0 and (n != self.ideal.get(v, 4) or (v in self.ahead and v not in self.keep))

    def moves(self, v: int) -> bool:
        return v not in self.ahead and v not in self.fixed

    def relax(self, sweeps: int = 20) -> None:
        """Move every inner vertex to the mean of its neighbours, ``sweeps`` times.
        The vertices of a quad that this folds go back to their old places."""
        joined = [(v, self.around(v)) for v in sorted(self.at) if self.at[v] and self.moves(v)]
        self.price.clear()
        old = {v: self.xy[v] for v, _ in joined}
        self._average(joined, self.xy, sweeps)
        while back := {v for q in self.rows.values() if self._folded(q)
                       for v in q if v in old and self.xy[v] != old[v]}:
            for v in back:
                self.xy[v] = old[v]

    @staticmethod
    def _average(joined, xy, sweeps: int) -> None:
        for _ in range(sweeps):
            for v, nb in joined:
                sx = sy = 0.0
                for w in nb:
                    x, y = xy[w]
                    sx += x
                    sy += y
                n = len(nb)
                xy[v] = (sx / n, sy / n)

    # -- cost ------------------------------------------------------------------

    def valence_cost(self, v: int, n: int) -> float:
        if v in self.ideal:
            d = n - self.ideal[v]
            return d * d + (2.0 if n == 1 and d < 0 else 0.0) + (0.0 if v in self.keep else MIDDLE)
        d = n - 4
        return d * d + (3.0 if n < 3 else 0.0)

    def costs_at(self, v: int) -> int:
        """Where the valence costs of ``v`` start in ``table``."""
        kind = (self.ideal.get(v, 0), v in self.keep)
        if kind not in self.block:
            self.block[kind] = len(self.table)
            self.table = np.r_[self.table, [self.valence_cost(v, n) for n in range(self.most + 1)]]
        return self.block[kind]

    def quad_cost(self, q: Row, xy, size) -> float:
        """Shape of the quad and length of its edges. An inner edge counts half, for
        its other quad counts the rest."""
        i, j, k, m = q
        x0, y0 = xy[i]
        x1, y1 = xy[j]
        x2, y2 = xy[k]
        x3, y3 = xy[m]
        ax, ay, bx, by = x1 - x0, y1 - y0, x2 - x1, y2 - y1
        cx, cy, dx, dy = x3 - x2, y3 - y2, x0 - x3, y0 - y3
        a, b, c, d = hypot(ax, ay), hypot(bx, by), hypot(cx, cy), hypot(dx, dy)
        if a == 0.0 or b == 0.0 or c == 0.0 or d == 0.0:
            worst = -1.0
        else:
            worst = round(min((ax * by - ay * bx) / (a * b), (bx * cy - by * cx) / (b * c),
                              (cx * dy - cy * dx) / (c * d), (dx * ay - dy * ax) / (d * a)), 9)
        cost = 0.0
        if worst < 0.8:
            cost = 0.8 - worst
            if worst < 0.3:
                cost += self.low * (0.3 - worst)
                if worst <= 1e-6:
                    cost += 3.0
        si, sj, sk, sm = size[i], size[j], size[k], size[m]
        rim = self.ideal
        for r, u, v in ((2.0 * a / (si + sj), i, j), (2.0 * b / (sj + sk), j, k),
                        (2.0 * c / (sk + sm), k, m), (2.0 * d / (sm + si), m, i)):
            r = round(r, 9)
            if r < TOO_SHORT:
                t = SHORT * (TOO_SHORT - r) + 0.1
            elif r > TOO_LONG:
                t = LONG * (r - TOO_LONG)
            else:
                continue
            cost += t if u in rim and v in rim else 0.5 * t
        return cost

    def _folded(self, q: Row) -> bool:
        """Is the quad turned over, or do two of its sides cross? If not, one of its
        diagonals cuts it into two triangles that both turn the right way."""
        (ax, ay), (bx, by), (cx, cy), (dx, dy) = (self.xy[v] for v in q)
        abc = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
        acd = (cx - ax) * (dy - ay) - (cy - ay) * (dx - ax)
        abd = (bx - ax) * (dy - ay) - (by - ay) * (dx - ax)
        return max(min(abc, acd), min(abd, abc + acd - abd)) < -1e-12 * abs(abc + acd)

    def _price(self, r: int) -> float:
        cost = self.price.get(r)
        if cost is None:
            cost = self.price[r] = self.quad_cost(self.rows[r], self.xy, self.size)
        return cost

    def cost(self) -> float:
        return sum(map(self._price, self.rows)) + sum(
            self.valence_cost(v, len(rs)) for v, rs in self.at.items() if rs)

    # -- trying a change ---------------------------------------------------------

    def attempt(self, dead: Iterable[int], rows: Iterable[Row], new=(), least: float = 1e-6,
                hint: Optional[Dict[int, Place]] = None) -> Optional[_Change]:
        """The change that replaces the quads ``dead`` by ``rows``, or None when it
        breaks the mesh, folds a quad or gains less than ``least``."""
        dead, rows = tuple(sorted(dead)), tuple(rows)
        if not self.frozen.isdisjoint(dead):
            return None
        if self.one and any(len({self.one.get(v, v) for v in q}) < 4 for q in rows):
            return None
        ring: Dict[int, List[Row]] = {}  # quads around each touched vertex, after
        for q in rows:
            for v in q:
                ring.setdefault(v, []).append(q)
        touched = set(ring)
        for r in dead:
            touched.update(self.rows[r])
        gain = 0.0
        gone = set()
        for v in touched:
            now = after = len(ring.get(v, ()))
            rs = self.at.get(v)
            if rs:
                now = len(rs)
                after += now - len(rs.intersection(dead))
                gain += self.valence_cost(v, now)
            if after:
                gain -= self.valence_cost(v, after)
            else:
                gone.add(v)
        if not gone.isdisjoint(self.keep):
            return None
        before = frozenset().union(*map(self.nearby, touched)).union(dead)
        rest = sorted(before.difference(dead))
        gain += sum(map(self._price, dead))
        around = sum(map(self._price, rest))
        if gain + SAVED * around < least:
            return None
        gain += around

        for v in touched - gone:
            quads = ring.setdefault(v, [])
            quads += [self.rows[r] for r in self.at.get(v, ()) if r not in dead]
            outs, ins = set(), set()
            for q in quads:
                k = q.index(v)
                outs.add(q[k - 3])
                ins.add(q[k - 1])
            if len(outs) != len(quads) or len(ins) != len(quads):
                return None
            if v in self.ahead:
                a, b = self.ahead[v], self.behind[v]
                while a in gone:
                    a = self.ahead[a]
                while b in gone:
                    b = self.behind[b]
                if outs - ins != {a} or ins - outs != {b}:
                    return None
            elif outs != ins or len(outs) < 3:
                return None  # a hole, or two quads that share two edges

        # Move the vertices to new places, look at the cost, and move them back.
        near = touched.union(*map(self._cell, touched)) - gone
        joined = [(v, self._neighbours(v, ring[v]) if v in ring else self.around(v))
                  for v in sorted(near) if self.moves(v)]
        xy, size, n0 = self.xy, self.size, len(self.xy)
        old = {v: xy[v] for v, _ in joined if v < n0}
        xy.extend(new)
        for v, place in (hint or {}).items():
            xy[v] = place
        for _, nb in joined[len(old):]:
            nb = [w for w in nb if w < n0]
            size.append(sum(size[w] for w in nb) / len(nb))
        self._average(joined, xy, RELAX_SWEEPS)
        change = None
        after = [*rows, *(self.rows[r] for r in rest)]
        for q in after:
            gain -= self.quad_cost(q, xy, size)
            if gain < least - 1e-9:
                break
        else:
            gain = round(gain, 9)  # equal gains tie on every machine
            if gain >= least and not any(map(self._folded, after)):
                change = _Change(gain, dead, rows, {v: xy[v] for v in old}, tuple(xy[n0:]))
        for v, place in old.items():
            xy[v] = place
        del xy[n0:], size[n0:]
        return change

    def apply(self, c: _Change) -> Set[int]:
        """Do the change. Returns the vertices whose place or quads changed."""
        n0 = len(self.xy)
        undo = (n0, [(r, self.rows[r]) for r in c.dead],
                [self.next_row + k for k in range(len(c.rows))], {v: self.xy[v] for v in c.moved}, [])
        touched = {v for q in c.rows for v in q}
        for r in c.dead:
            touched.update(self.rows[r])
        self._forget(touched)
        for r in c.dead:
            self._drop(r)
        for p in c.new:
            self.xy.append(p)
            self.size.append(0.0)
        for q in c.rows:
            self._add(q)
        self._move(c.moved)
        for v in range(n0, len(self.xy)):
            nb = [w for w in self.around(v) if w < n0]
            self.size[v] = sum(self.size[w] for w in nb) / len(nb)
        for v in sorted(touched):
            if not self.at[v]:
                touched.discard(v)
                if v in self.ahead:
                    a, b = self.ahead.pop(v), self.behind.pop(v)
                    self.ahead[b], self.behind[a] = a, b
                    undo[4].append((v, a, b, self.ideal.pop(v)))
        self.undo.append(undo)
        return touched | set(c.moved)

    def _move(self, places: Dict[int, Place]) -> None:
        for v, p in places.items():
            self.xy[v] = p
            for r in self.at[v]:
                self.price.pop(r, None)

    def revert(self) -> None:
        """Take the last change back."""
        n0, dead, rows, moved, off = self.undo.pop()
        for v, a, b, ideal in reversed(off):
            self.ahead[b] = self.behind[a] = v
            self.ahead[v], self.behind[v] = a, b
            self.ideal[v] = ideal
        self._forget({v for r in rows for v in self.rows[r]}.union(*(q for _, q in dead)))
        for r in rows:
            self._drop(r)
        for r, q in dead:
            self._put(r, q)
        self._move(moved)
        for v in range(n0, len(self.xy)):
            del self.at[v]
        del self.xy[n0:], self.size[n0:]

    def closing(self, a: int, c: int, b: int, d: int) -> float:
        """What the valences cost more when a quad is closed so that its corners
        ``a`` and ``c`` become one."""
        n = [len(self.at[v]) for v in (a, c, b, d)]
        one = c if c in self.ahead else a
        return (self.valence_cost(one, n[0] + n[1] - 2) - self.valence_cost(a, n[0]) - self.valence_cost(c, n[1])
                + self.valence_cost(b, n[2] - 1) - self.valence_cost(b, n[2])
                + self.valence_cost(d, n[3] - 1) - self.valence_cost(d, n[3]))

    def merge(self, pairs: Iterable[Tuple[int, int]], least: float = 1e-6) -> Optional[_Change]:
        """The change that makes one vertex of each pair and removes the quads that
        lose their area by it."""
        into: Dict[int, int] = {}

        def root(v: int) -> int:
            while v in into:
                v = into[v]
            return v

        for u, v in pairs:
            a, b = root(u), root(v)
            if a == b:
                continue
            # A vertex that must stay wins, then one on the outline.
            rank_a, rank_b = (a in self.keep, a in self.ahead, -a), (b in self.keep, b in self.ahead, -b)
            if rank_a[0] and rank_b[0]:
                return None
            if rank_b > rank_a:
                a, b = b, a
            if b in self.ahead and a not in (self.ahead[b], self.behind[b]):
                return None
            into[b] = a
        members: Dict[int, List[int]] = {}
        for v in into:
            members.setdefault(root(v), []).append(v)
        dead: Set[int] = set()
        rows: List[Row] = []
        for v in [*into, *members]:
            for r in sorted(self.at[v] - dead):
                q = tuple(root(w) for w in self.rows[r])
                if q == self.rows[r]:
                    continue
                dead.add(r)
                n = len(set(q))
                if n == 4:
                    rows.append(q)
                elif n == 3 and not (q[0] == q[2] or q[1] == q[3]):
                    return None  # a triangle is left
        hint = {}
        for a, vs in members.items():
            if self.moves(a):
                pts = [self.xy[v] for v in [a, *vs]]
                hint[a] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        return self.attempt(dead, rows, least=least, hint=hint)


# -- strips between two middle vertices ------------------------------------------


def _strips(net: QuadNet, start: int) -> Tuple[List[List[Tuple[int, int]]], Set[int]]:
    """Cheap ways through the quads from ``start`` to other vertices of the outline
    that may go, as lists of vertex pairs to merge, and the quads that were searched."""
    first = ((net.behind[start], start), (start, net.ahead[start]))
    heap = [(0.0, k, edge, None, 0) for k, edge in enumerate(first)]
    count, back, out = 2, {}, []
    searched = set()
    while heap and len(out) < STRIPS_TRIED:
        cost, _, edge, prev, n = heapq.heappop(heap)
        if edge in back:
            continue
        back[edge] = prev
        r = net.left.get(edge)
        if r is None:  # the other side
            path = [edge]
            while back[path[-1]] is not None:
                path.append(back[path[-1]])
            out.append(path)
            continue
        searched.add(r)
        if n >= MAX_STRIP:
            continue
        q = net.rows[r]
        k = q.index(edge[0])
        a, b, c, d = q[k], q[(k + 1) % 4], q[(k + 2) % 4], q[(k + 3) % 4]
        for u, v, turn in ((d, c, 0.0), (c, b, 2.0), (a, d, 2.0)):  # seen from the next quad
            if (u, v) not in net.left:
                if (v, u) in first or not any(w not in net.keep and w != start for w in (u, v)):
                    continue
            elif u in net.ahead and v in net.ahead:
                continue
            off = abs(len(net.at[u]) + len(net.at[v]) - net.ideal.get(u, 4) - net.ideal.get(v, 4))
            heapq.heappush(heap, (cost + 1.0 + turn + 0.5 * off, count, (u, v), edge, n + 1))
            count += 1
    return out, searched


def _close_strips(net: QuadNet) -> int:
    """Best strips first; strips that touch one that was closed wait for the next
    round. Ends when no strip gains."""
    n = 0
    while True:
        found = []
        for v in sorted(w for w in net.ahead if w not in net.keep):
            if v in net.no_strip and net.no_strip[v] <= net.rows.keys():
                continue
            best = None
            strips, searched = _strips(net, v)
            for pairs in strips:
                best = net.merge(pairs, LEAST if best is None else best.gain) or best
            if best is None:
                net.no_strip[v] = searched
            else:
                found.append((-round(best.gain, 9), v, best))
        changed: Set[int] = set()
        for _, _, c in sorted(found, key=lambda t: t[:2]):
            mine = set(c.moved).union(*(net.rows.get(r, ()) for r in c.dead))
            if mine & changed or any(r not in net.rows for r in c.dead):
                continue
            changed |= net.apply(c) | mine
            n += 1
        if not found:
            return n


# -- small changes ----------------------------------------------------------------


class _Ways(NamedTuple):
    cells: Tuple[Tuple[Row, ...], ...]
    count: np.ndarray  # quads at each corner of the outline, one row per way
    inner: np.ndarray  # cost of the valence of the new vertex, 0 without one
    sets: Tuple[frozenset, ...]


@lru_cache(maxsize=None)
def _ways(n: int) -> _Ways:
    """The ways to cut an ``n``-gon into quads with at most one new vertex ``n``."""
    cells = _splits(n) + (_stars(n) if n <= STAR_CORNERS else ())
    count = np.array([[sum(k in c for c in way) for k in range(n + 1)] for way in cells])
    inner = np.where(count[:, n] > 0, (count[:, n] - 4.0) ** 2, 0.0)
    return _Ways(cells, count[:, :n], inner, tuple(frozenset(map(frozenset, way)) for way in cells))


def _patches(net: QuadNet, v: int, most: int):
    """Patches of two to ``most`` quads that hold a quad at ``v``, one list for each
    size: the quads, the outline and the number of the quads at each of its corners.
    No patch has a vertex inside."""
    last = {(r,): (net.rows[r], (1, 1, 1, 1)) for r in sorted(net.at[v])}
    out = []
    for _ in range(most - 1):
        grown: Dict[Tuple[int, ...], Tuple[Row, Row]] = {}
        for rows, (loop, count) in last.items():
            n = len(loop)
            for k, u in enumerate(loop):
                e = k + 1 if k + 1 < n else 0
                r = net.left.get((loop[e], u))
                if r is None or r in rows:
                    continue
                key = tuple(sorted((*rows, r)))
                if key in grown:
                    continue
                q = net.rows[r]
                i = q.index(u)
                x, y = q[i - 3], q[i - 2]
                if x not in loop and y not in loop:
                    more = list(count)
                    more[k] += 1
                    more[e] += 1
                    more[k + 1:k + 1] = (1, 1)
                    grown[key] = (*loop[: k + 1], x, y, *loop[k + 1:]), tuple(more)
        last = grown
        if not grown:
            break
        out.append([(rows, *rest) for rows, rest in grown.items()])
    return out


def _cut(net: QuadNet, rows, loop: Row, cells, least: float) -> Optional[_Change]:
    """The change that cuts the patch ``rows`` with the outline ``loop`` into ``cells``;
    ids from ``len(loop)`` are new vertices, placed between their neighbours."""
    n = len(loop)
    new = []
    for k in range(n, 1 + max(max(c) for c in cells)):
        ends = {loop[w] for c in cells if k in c for w in (c[c.index(k) - 1], c[c.index(k) - 3]) if w < n}
        ends = [net.xy[w] for w in sorted(ends)] or [net.xy[w] for w in loop]
        new.append((sum(p[0] for p in ends) / len(ends), sum(p[1] for p in ends) / len(ends)))
    ids = (*loop, *range(len(net.xy), len(net.xy) + len(new)))
    return net.attempt(rows, [tuple(ids[k] for k in c) for c in cells], tuple(new), least)


def _recuts(net: QuadNet, v: int, best: Optional[_Change], least: float) -> Optional[_Change]:
    """The better one of ``best`` and the best change that cuts a patch at ``v`` again.
    ``RECUTS_TRIED`` cuts with the best valences get a full trial."""
    groups, gains = [], []
    now: Dict[int, int] = {}  # where the valence cost of a vertex is in the table
    for group in _patches(net, v, PATCH_QUADS):
        n = len(group[0][1])
        ways = _ways(n)
        for w in {w for _, loop, _ in group for w in loop}.difference(now):
            now[w] = net.costs_at(w) + len(net.at[w])
        here = np.array([[now[w] for w in loop] for _, loop, _ in group])
        cost = net.table.take(here).sum(axis=1)
        if n > 6:  # one irregular corner cannot go, and small patches move it as well
            keep = np.flatnonzero(cost >= 2)
            group, here, cost = [group[k] for k in keep.tolist()], here[keep], cost[keep]
        then = (here - np.array([count for _, _, count in group], dtype=int).reshape(-1, n))[:, None] + ways.count
        gains.append(cost[:, None] - net.table.take(then).sum(axis=2) - ways.inner)
        groups.append((group, ways))
    if not gains:
        return best
    start = np.cumsum([0, *(g.size for g in gains)])
    gain = np.concatenate([g.ravel() for g in gains])
    good = np.flatnonzero(gain > min(-0.5, least))
    tried = 0
    for at in good[np.argsort(-gain[good], kind="stable")].tolist():
        if tried == RECUTS_TRIED:
            break
        g = int(np.searchsorted(start, at, side="right")) - 1
        group, ways = groups[g]
        p, i = divmod(at - int(start[g]), len(ways.cells))
        rows, loop, _ = group[p]
        value = float(gain[at])
        if value <= 0 and tried >= EVEN_TRIED:
            break
        if value == 0 and ways.sets[i] == {frozenset(loop.index(w) for w in net.rows[r]) for r in rows}:
            continue  # the quads as they are
        key = (rows, i, value, least)
        if key in net.failed:
            continue
        tried += 1
        c = _cut(net, rows, loop, ways.cells[i], least if best is None else best.gain)
        if c is not None:
            best = c
        elif best is None:
            net.failed.add(key)
    return best


def _opens(net: QuadNet, v: int):
    """Ways to open two edges at the inner vertex ``v`` into a quad."""
    if v in net.ahead or len(net.at[v]) < 5:
        return
    ring = []  # quads around v in order
    r = start = min(net.at[v])
    while True:
        q = net.rows[r]
        k = q.index(v)
        ring.append((r, q[(k + 1) % 4], q[(k + 2) % 4], q[(k + 3) % 4]))
        r = net.left[v, q[k - 1]]
        if r == start:
            break
    m, new = len(ring), len(net.xy)
    for i in range(m):
        for j in range(i + 2, m):
            if m - (j - i) < 2:
                continue
            side = ring[i:j]  # these quads get the new vertex
            rows = [(new, x, y, z) for _, x, y, z in side] + [(v, ring[i][1], new, ring[j][1])]
            yield [s[0] for s in side], rows, (net.xy[v],)


def _best_step(net: QuadNet, v: int, least: float) -> Optional[_Change]:
    """The small change around ``v`` that gains most, at least ``least``."""
    best = _recuts(net, v, None, least)
    closed = []
    for r in sorted(net.at[v]):
        a, b, c, d = net.rows[r]
        closed += [(round(net.closing(a, c, b, d), 9), r, (a, c)), (round(net.closing(b, d, a, c), 9), r, (b, d))]
    for _, _, pair in sorted(closed)[:CLOSED_TRIED]:
        best = net.merge([pair], least if best is None else best.gain) or best
    for dead, rows, new in _opens(net, v):
        best = net.attempt(dead, rows, new, least if best is None else best.gain) or best
    return best


def _local_steps(net: QuadNet, rounds: int = 20) -> int:
    n = 0
    todo = set(net.at)
    for _ in range(rounds):
        again: Set[int] = set()
        for v in sorted(todo):
            if v not in net.at or not net.off(v):
                continue
            if net.no_step.get(v) == net.nearby(v):
                continue
            best = _best_step(net, v, LEAST)
            if best is None:
                net.no_step[v] = net.nearby(v)
            else:
                again |= net.apply(best)
                n += 1
        if not again:
            break
        todo = again
    return n


def _walks(net: QuadNet) -> int:
    """Rows of changes that gain only together, from each vertex of the outline that
    has too few quads: the best next change, even one that costs, up to ``WALK``
    times; then back to the best point of the row."""
    n = 0
    for v in sorted(net.ahead):
        if not net.at.get(v) or len(net.at[v]) >= net.ideal[v]:
            continue
        total = best = 0.0
        length = kept = 0
        here, seen = v, set()
        for _ in range(WALK):
            pick = _best_step(net, here, -WALK_LOSS)
            if pick is None or total + pick.gain < -WALK_LOSS or (
                    frozenset(map(frozenset, pick.rows)) in seen):
                break
            seen.add(frozenset(frozenset(net.rows[r]) for r in pick.dead))
            net.apply(pick)
            total += pick.gain
            length += 1
            if total > best + 1e-6:
                best, kept = total, length
            # Go on from the vertex of the outline that now has too few quads.
            short = [w for w in sorted({w for q in pick.rows for w in q})
                     if w in net.ideal and net.at.get(w) and len(net.at[w]) < net.ideal[w]]
            if not short:
                break
            here = short[0]
        for _ in range(length - kept):
            net.revert()
        n += kept
    return n


@lru_cache(maxsize=None)
def _rows_behind(n: int, k: int) -> Tuple[Tuple[Row, ...], ...]:
    """Cuts of an ``n``-gon with a row of ``k`` new vertices, one behind each of its
    vertices 1 to ``k``, so that each of these gets two quads."""
    new = list(range(n, n + k))
    row = [(0, 1, n, n - 1), *((v, v + 1, n + v, n + v - 1) for v in range(1, k)), (k, k + 1, k + 2, new[-1])]
    ids = new + list(range(k + 2, n))
    return tuple((*row, *(tuple(ids[v] for v in c) for c in cells)) for cells in _splits(len(ids)))


def _open_flats(net: QuadNet) -> int:
    """Give each vertex of the outline that has one flat quad a second one, also when
    that takes new vertices: a row of them in a patch of two or three quads, or four
    in the quad."""
    net.low = LAST_LOW
    net.price.clear()
    n = 0
    for v in sorted(net.ahead):
        if not net.at.get(v) or len(net.at[v]) != 1 or net.ideal[v] < 2:
            continue
        (r,) = net.at[v]
        best = _best_step(net, v, LEAST)
        for group in _patches(net, v, 3):
            for rows, loop, _ in group:
                m = len(loop)
                for turn in range(m):
                    turned = loop[turn:] + loop[:turn]
                    for k in range(1, min(ROW, m - 3) + 1):  # the row is behind turned[1:k + 1]
                        if k > 1 and net.ahead.get(turned[k - 1]) != turned[k]:
                            break
                        if v not in turned[1:k + 1]:
                            continue
                        for cells in _rows_behind(m, k):
                            best = _cut(net, rows, turned, cells, LEAST if best is None else best.gain) or best
        k = net.rows[r].index(v)
        loop = net.rows[r][k:] + net.rows[r][:k]
        best = _cut(net, (r,), loop, _INSET, LEAST if best is None else best.gain) or best
        if best is not None:
            net.apply(best)
            n += 1
    return n


def _wanted_size(domain: CHILmesh, at: np.ndarray) -> np.ndarray:
    """Edge length that the triangles of ``domain`` have at the points ``at``: mean
    over the three nearest vertices, weighted by one over the distance, of the mean
    length of the edges at the vertex."""
    from scipy.spatial import cKDTree

    xy = np.asarray(domain.points, dtype=float)[:, :2]
    rows = np.asarray(domain.connectivity_list, dtype=int)
    ends = np.vstack([np.c_[rows[:, k], np.roll(rows, -1, axis=1)[:, k]] for k in range(rows.shape[1])])
    ends = np.unique(np.sort(ends[ends[:, 0] != ends[:, 1]], axis=1), axis=0)
    length = np.linalg.norm(xy[ends[:, 0]] - xy[ends[:, 1]], axis=1)
    used, degree = np.unique(ends, return_counts=True)
    mean = np.bincount(ends.ravel(), np.repeat(length, 2), len(xy))[used] / degree
    k = min(3, len(used))
    distance, near = cKDTree(xy[used]).query(at, k=k)
    distance, near = distance.reshape(-1, k), near.reshape(-1, k)
    weight = 1.0 / np.maximum(distance, 1e-9 * mean.min())
    return (weight * mean[near]).sum(axis=1) / weight.sum(axis=1)


def _split_fans(quads: np.ndarray, vertices, n: int) -> Tuple[np.ndarray, List[int]]:
    """Give each of ``vertices`` one copy per fan of quads around it.

    Where two islands touch, or an island touches the coast, the outline passes one
    vertex twice, and the quads around it are two fans that share no edge. ``QuadNet``
    needs one fan at a vertex. Returns the quads with the copies, numbered from ``n``,
    and the vertex that each copy stands for."""
    quads = quads.copy()
    copy_of: List[int] = []
    for v in vertices:
        rows, corners = np.nonzero(quads == v)
        after = {int(quads[r, (k + 1) % 4]): (r, k) for r, k in zip(rows, corners, strict=True)}
        before = {int(quads[r, k - 1]) for r, k in zip(rows, corners, strict=True)}
        for w in [w for w in after if w not in before][1:]:
            while w in after:
                r, k = after[w]
                w = int(quads[r, k - 1])
                quads[r, k] = n + len(copy_of)
            copy_of.append(v)
    return quads, copy_of


def _skipped(why: str) -> None:
    warnings.warn(f"the sweep was not evened out, so the mesh is less regular: {why}", UserWarning, stacklevel=3)


def even_out(mesh: CHILmesh, domain: CHILmesh, protected_points=None, leave=(), rounds: int = 2) -> CHILmesh:
    """``mesh`` with more regular vertices and fewer short edges.

    Args:
        mesh: Result of ``tri2quad`` for ``domain``. It is not changed.
        domain: The triangles it was made from. Their vertices on the outline keep
            their exact place, and their edges give the wanted size.
        protected_points: ``(n, 2)`` places. Vertices of ``mesh`` there stay and keep
            their exact place.
        leave: ``(place, radius)`` pairs. A quad with its middle that near to one of
            the places stays as it is. The radius counts in wanted edge lengths.
        rounds: How often the passes run.

    Returns:
        A new mesh with the same outline, or ``mesh`` itself when it holds a triangle
        or quads that are folded or overlap.

    Warns:
        UserWarning: ``mesh`` is returned as it is; the message tells why.
    """
    quads = np.asarray(mesh.connectivity_list, dtype=int)
    points = np.asarray(mesh.points, dtype=float)
    if not len(quads):
        return mesh
    if not quad_row_mask(quads).all():
        _skipped(f"it holds {int((~quad_row_mask(quads)).sum())} triangle(s)")
        return mesh
    quads = np.where(_clockwise(points[quads][:, :, :2])[:, None], quads[:, ::-1], quads)
    size = _wanted_size(domain, points[:, :2])
    middle = points[quads][:, :, :2].mean(axis=1)
    frozen = np.zeros(len(quads), dtype=bool)
    for place, radius in leave:
        frozen |= np.hypot(*(middle - place).T) < radius * size[quads].mean(axis=1)
    edges = {(a, b) for q in quads.tolist() for a, b in zip(q, q[1:] + q[:1], strict=True)}
    if len(edges) != 4 * len(quads):
        _skipped("some of its quads overlap")
        return mesh
    passed = Counter(a for a, b in edges if (b, a) not in edges)
    twice = sorted(v for v, times in passed.items() if times > 1)
    quads, copy_of = _split_fans(quads, twice, len(points))
    home = np.array([*range(len(points)), *copy_of])
    keep, fixed = vertices_at(mesh, domain.points)[0].copy(), _protected_mask(mesh, protected_points)
    keep[twice] = True
    net = QuadNet(quads, points[home], size[home], np.flatnonzero(keep[home]).tolist(),
                  np.flatnonzero(fixed[home]).tolist(), np.flatnonzero(frozen).tolist(),
                  dict(enumerate(copy_of, len(points))))
    if any(map(net._folded, net.rows.values())):
        _skipped("some of its quads are folded")
        return mesh
    for _ in range(rounds):
        net.relax()
        _close_strips(net)
        net.relax()
        _local_steps(net)
        _walks(net)
    net.relax()
    _open_flats(net)
    _local_steps(net)
    net.relax()
    rows = [[int(home[v]) if v < len(home) else v for v in net.rows[r]] for r in sorted(net.rows)]
    used = sorted({v for q in rows for v in q})
    row = {v: k for k, v in enumerate(used)}
    out = np.zeros((len(used), points.shape[1]))
    out[:, :2] = [net.xy[v] for v in used]
    return CHILmesh(np.array([[row[v] for v in q] for q in rows]), out,
                    grid_name=getattr(mesh, "grid_name", None), compute_layers=False,
                    compute_adjacencies=True)
