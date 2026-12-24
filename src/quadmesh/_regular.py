"""Fewer irregular vertices and fewer short edges in a quad mesh with a fixed outline.

The layer sweep closes a leftover triangle at the outline with a vertex at the
middle of its boundary edge. Two such vertices can leave together: the strip of
quads between them is closed like a zip, its two sides become one line. That
takes away the two vertices and the quads of the strip, and no vertex of the
input outline. ``_close_strips`` does this first.

After that ``_local_steps`` makes small changes near irregular vertices: cut a
patch of quads again, close a quad across its diagonal, open two edges into a quad.
``_walks`` moves a flat quad at the outline along it, to a place where one of the
small changes can take it away.

A change counts only when the cost of the place gets lower after the vertices
around it were moved to their new places. The cost holds the valence of the
vertices, the shape of the quads and the length of the edges relative to the
wanted size.
"""
from __future__ import annotations

import heapq
from functools import lru_cache
from math import atan2, hypot, pi
from typing import Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

import numpy as np

from .convexify import _splits, _stars

# Longest strip that is tried, in quads, and how many strips per start vertex.
MAX_STRIP = 14
STRIPS_TRIED = 6
# Sweeps of the averaging that finds new places for the vertices of a change.
RELAX_SWEEPS = 5
# Largest patch that is cut again, in quads, how many cuts get a full trial, and
# the largest outline that may get a new vertex inside.
PATCH_QUADS = 4
RECUTS_TRIED = 8
STAR_CORNERS = 10
# Longest walk along the outline, and the cost that it may run up on the way.
WALK = 8
WALK_LOSS = 4.0

# Weights of the cost, in units of one vertex with a valence of 3 or 5.
LOW, SHORT, LONG, MIDDLE = 20.0, 5.0, 3.0, 3.0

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

    def __init__(self, quads, xy, size, keep) -> None:
        """``keep``: vertices that no change may delete."""
        self.xy: List[Place] = [tuple(p) for p in np.asarray(xy, float)[:, :2].tolist()]
        self.size: List[float] = np.asarray(size, float).tolist()
        self.rows: Dict[int, Row] = {}
        self.at: Dict[int, Set[int]] = {}
        self.left: Dict[Tuple[int, int], int] = {}  # quad on the left of an edge
        self.next_row = 0
        self.undo: list = []
        self.failed: Set[tuple] = set()  # cuts that were tried in vain
        for q in np.asarray(quads, int).tolist():
            self._add(tuple(q))
        self.ahead = {a: b for a, b in self.left if (b, a) not in self.left}  # along the outline
        self.behind = {b: a for a, b in self.ahead.items()}
        self.keep = set(keep)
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
        return max(1, round(angle / (pi / 2)))

    def around(self, v: int) -> List[int]:
        """Vertices joined to ``v`` by an edge."""
        out = set()
        for r in self.at[v]:
            q = self.rows[r]
            k = q.index(v)
            out.add(q[k - 1])
            out.add(q[(k + 1) % 4])
        return sorted(out)

    def off(self, v: int) -> bool:
        """Is ``v`` irregular, or a vertex of the outline that may go?"""
        n = len(self.at[v])
        return n > 0 and (n != self.ideal.get(v, 4) or (v in self.ahead and v not in self.keep))

    def relax(self, sweeps: int = 20) -> None:
        """Move every inner vertex to the mean of its neighbours, ``sweeps`` times."""
        joined = [(v, self.around(v)) for v in sorted(self.at) if self.at[v] and v not in self.ahead]
        xy = self.xy
        for _ in range(sweeps):
            for v, nb in joined:
                sx = sy = 0.0
                for w in nb:
                    p = xy[w]
                    sx += p[0]
                    sy += p[1]
                xy[v] = (sx / len(nb), sy / len(nb))

    def copy(self) -> "QuadNet":
        new = object.__new__(QuadNet)
        new.__dict__.update(self.__dict__)
        new.xy, new.size, new.undo, new.failed = list(self.xy), list(self.size), [], set(self.failed)
        for name in ("rows", "left", "ahead", "behind", "ideal"):
            setattr(new, name, dict(getattr(self, name)))
        new.at = {v: set(rs) for v, rs in self.at.items()}
        return new

    def split_flat(self, v: int) -> Set[int]:
        """Give the flat vertex ``v`` of a single quad a second one: cut the quad
        from ``v`` to the opposite corner and put a vertex at the middle of both
        outline edges at ``v``, so that both halves are quads."""
        (r,) = self.at[v]
        q = self.rows[r]
        k = q.index(v)
        a, b, c = q[k - 1], q[(k + 1) % 4], q[(k + 2) % 4]
        self._drop(r)
        m = len(self.xy)
        for i, (x, y) in enumerate(((a, v), (v, b))):
            self.xy.append((0.5 * (self.xy[x][0] + self.xy[y][0]), 0.5 * (self.xy[x][1] + self.xy[y][1])))
            self.size.append(0.5 * (self.size[x] + self.size[y]))
            self.ideal[m + i] = 2
            self.ahead[x], self.ahead[m + i] = m + i, y
            self.behind[y], self.behind[m + i] = m + i, x
        self._add((a, m, v, c))
        self._add((v, m + 1, b, c))
        return {a, b, c, v, m, m + 1}

    # -- cost ------------------------------------------------------------------

    def valence_cost(self, v: int, n: int) -> float:
        if v in self.ideal:
            d = n - self.ideal[v]
            return d * d + (2.0 if n == 1 and d < 0 else 0.0) + (0.0 if v in self.keep else MIDDLE)
        d = n - 4
        return d * d + (3.0 if n < 3 else 0.0)

    @staticmethod
    def shape_cost(p0, p1, p2, p3) -> float:
        ax, ay = p1[0] - p0[0], p1[1] - p0[1]
        bx, by = p2[0] - p1[0], p2[1] - p1[1]
        cx, cy = p3[0] - p2[0], p3[1] - p2[1]
        dx, dy = p0[0] - p3[0], p0[1] - p3[1]
        a, b, c, d = hypot(ax, ay), hypot(bx, by), hypot(cx, cy), hypot(dx, dy)
        if a == 0.0 or b == 0.0 or c == 0.0 or d == 0.0:
            worst = -1.0
        else:
            worst = min((ax * by - ay * bx) / (a * b), (bx * cy - by * cx) / (b * c),
                        (cx * dy - cy * dx) / (c * d), (dx * ay - dy * ax) / (d * a))
        if worst >= 0.8:
            return 0.0
        cost = 0.8 - worst
        if worst < 0.3:
            cost += LOW * (0.3 - worst)
            if worst <= 1e-6:
                cost += 3.0
        return cost

    @staticmethod
    def length_cost(pa, pb, twice) -> float:
        """``twice``: sum of the wanted sizes at both ends."""
        r = 2.0 * hypot(pa[0] - pb[0], pa[1] - pb[1]) / twice
        if r < 0.7:
            return SHORT * (0.7 - r) + 0.1
        return LONG * (r - 1.4) if r > 1.4 else 0.0

    def _place_cost(self, quads: Iterable[Row], xy, size) -> float:
        """Shape of the quads and length of their edges."""
        cost = 0.0
        edges = set()
        for q in quads:
            a, b, c, d = q
            cost += self.shape_cost(xy[a], xy[b], xy[c], xy[d])
            for e in ((a, b) if a < b else (b, a), (b, c) if b < c else (c, b),
                      (c, d) if c < d else (d, c), (d, a) if d < a else (a, d)):
                if e not in edges:
                    edges.add(e)
                    cost += self.length_cost(xy[e[0]], xy[e[1]], size[e[0]] + size[e[1]])
        return cost

    def cost(self) -> float:
        return self._place_cost(self.rows.values(), self.xy, self.size) + sum(
            self.valence_cost(v, len(rs)) for v, rs in self.at.items() if rs)

    # -- trying a change ---------------------------------------------------------

    def attempt(self, dead: Iterable[int], rows: Iterable[Row], new=(), least: float = 1e-6,
                hint: Optional[Dict[int, Place]] = None) -> Optional[_Change]:
        """The change that replaces the quads ``dead`` by ``rows``, or None when it
        breaks the mesh or gains less than ``least``."""
        dead, rows = tuple(sorted(dead)), tuple(rows)
        deadset = set(dead)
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
            rs = self.at.get(v)
            if rs:
                gain += self.valence_cost(v, len(rs))
                stay = [self.rows[r] for r in rs if r not in deadset]
                if stay:
                    ring.setdefault(v, []).extend(stay)
            if v in ring:
                gain -= self.valence_cost(v, len(ring[v]))
            else:
                gone.add(v)
        if gone & self.keep:
            return None

        alive = touched - gone
        near = set(alive)
        for v in alive:
            outs, ins = set(), set()
            for q in ring[v]:
                k = q.index(v)
                outs.add(q[(k + 1) % 4])
                ins.add(q[k - 1])
                near.update(q)
            if len(outs) != len(ring[v]) or len(ins) != len(ring[v]):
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

        before = {r for v in near | gone for r in self.at.get(v, ())}
        gain += self._place_cost([self.rows[r] for r in before], self.xy, self.size)
        if gain < least:
            return None  # even perfect shapes would not be enough

        # New places.
        n0 = len(self.xy)
        now = dict(hint or {})
        now.update({n0 + k: p for k, p in enumerate(new)})
        joined = []
        for v in sorted(near):
            if v not in ring:
                ring[v] = [self.rows[r] for r in self.at[v] if r not in deadset]
            if v not in self.ahead:
                nb = set()
                for q in ring[v]:
                    k = q.index(v)
                    nb.add(q[k - 1])
                    nb.add(q[(k + 1) % 4])
                joined.append((v, sorted(nb)))
        after = {q for v in near for q in ring[v]}
        for q in after:
            for w in q:
                if w not in now:
                    now[w] = self.xy[w]
        for _ in range(RELAX_SWEEPS):
            for v, nb in joined:
                sx = sy = 0.0
                for w in nb:
                    p = now[w]
                    sx += p[0]
                    sy += p[1]
                now[v] = (sx / len(nb), sy / len(nb))

        size = self.size
        if new:
            size = {v: self.size[v] for v in now if v < n0}
            for v, nb in joined:
                if v >= n0:
                    old = [w for w in nb if w < n0]
                    size[v] = sum(self.size[w] for w in old) / len(old)
        gain -= self._place_cost(after, now, size)
        if gain < least:
            return None
        return _Change(gain, dead, rows, {v: now[v] for v, _ in joined if v < n0},
                       tuple(now[n0 + k] for k in range(len(new))))

    def apply(self, c: _Change) -> Set[int]:
        """Do the change. Returns the vertices whose place or quads changed."""
        n0 = len(self.xy)
        undo = (n0, [(r, self.rows[r]) for r in c.dead],
                [self.next_row + k for k in range(len(c.rows))], {v: self.xy[v] for v in c.moved}, [])
        touched = {v for q in c.rows for v in q}
        for r in c.dead:
            touched.update(self.rows[r])
            self._drop(r)
        for p in c.new:
            self.xy.append(p)
            self.size.append(0.0)
        for q in c.rows:
            self._add(q)
        for v, p in c.moved.items():
            self.xy[v] = p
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

    def revert(self) -> None:
        """Take the last change back."""
        n0, dead, rows, moved, off = self.undo.pop()
        for v, a, b, ideal in reversed(off):
            self.ahead[b] = self.behind[a] = v
            self.ahead[v], self.behind[v] = a, b
            self.ideal[v] = ideal
        for r in rows:
            self._drop(r)
        for r, q in dead:
            self._put(r, q)
        for v, p in moved.items():
            self.xy[v] = p
        for v in range(n0, len(self.xy)):
            del self.at[v]
        del self.xy[n0:], self.size[n0:]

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
            if a not in self.ahead:
                pts = [self.xy[v] for v in [a, *vs]]
                hint[a] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        return self.attempt(dead, rows, least=least, hint=hint)


# -- strips between two middle vertices ------------------------------------------


def _strips(net: QuadNet, start: int) -> List[List[Tuple[int, int]]]:
    """Cheap ways through the quads from ``start`` to other vertices of the outline
    that may go, as lists of vertex pairs to merge."""
    first = ((net.behind[start], start), (start, net.ahead[start]))
    heap = [(0.0, k, edge, None, 0) for k, edge in enumerate(first)]
    count, back, out = 2, {}, []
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
    return out


def _close_strips(net: QuadNet) -> int:
    """Best strips first; strips that touch one that was closed wait for the next
    round. Ends when no strip gains."""
    n = 0
    while True:
        found = []
        for v in sorted(w for w in net.ahead if w not in net.keep):
            best = max((c for c in (net.merge(p) for p in _strips(net, v)) if c is not None),
                       key=lambda c: c.gain, default=None)
            if best is not None:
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
    size: the quads and the outline, without a vertex inside."""
    last = {(r,): net.rows[r] for r in sorted(net.at[v])}
    out = []
    for _ in range(most - 1):
        grown: Dict[Tuple[int, ...], Row] = {}
        for rows, loop in last.items():
            for k, u in enumerate(loop):
                r = net.left.get((loop[(k + 1) % len(loop)], u))
                if r is None or r in rows:
                    continue
                key = tuple(sorted((*rows, r)))
                if key in grown:
                    continue
                q = net.rows[r]
                i = q.index(u)
                x, y = q[(i + 1) % 4], q[(i + 2) % 4]
                if x not in loop and y not in loop:
                    grown[key] = (*loop[: k + 1], x, y, *loop[k + 1:])
        last = grown
        if not grown:
            break
        out.append(list(grown.items()))
    return out


def _recuts(net: QuadNet, v: int, tried: int, least: float) -> List[_Change]:
    """Changes that cut a patch at ``v`` again: the ``tried`` best ones for the
    valences, with their real gain."""
    ranked = []
    for group in _patches(net, v, PATCH_QUADS):
        loops = [loop for _, loop in group]
        n = len(loops[0])
        ways = _ways(n)
        top = int(ways.count.max()) + 1
        costs = np.empty((len(group), n, top))
        now = np.empty(len(group))
        for p, (rows, loop) in enumerate(group):
            inside = [0] * n
            for r in rows:
                for w in net.rows[r]:
                    inside[loop.index(w)] += 1
            total = 0.0
            for k, w in enumerate(loop):
                m = len(net.at[w])
                total += net.valence_cost(w, m)
                m -= inside[k]
                costs[p, k] = [net.valence_cost(w, m + c) for c in range(top)]
            now[p] = total
        gain = now[:, None] - costs[:, np.arange(n), ways.count].sum(axis=2) - ways.inner
        for p, i in np.argwhere(gain > min(-0.5, least)).tolist():
            ranked.append((-float(gain[p, i]), n, p, i, group[p]))
    ranked.sort(key=lambda t: t[:4])
    out: List[_Change] = []
    for g, n, _, i, (rows, loop) in ranked:
        if tried == 0:
            break
        ways = _ways(n)
        if g == 0 and ways.sets[i] == {frozenset(loop.index(w) for w in net.rows[r]) for r in rows}:
            continue  # the quads as they are
        key = (rows, i, g, least)
        if key in net.failed:
            continue
        tried -= 1
        new = ()
        if ways.inner[i] or any(n in c for c in ways.cells[i]):
            ends = {loop[c[(c.index(n) + 1) % 4]] for c in ways.cells[i] if n in c}
            new = ((sum(net.xy[w][0] for w in ends) / len(ends), sum(net.xy[w][1] for w in ends) / len(ends)),)
        ids = (*loop, len(net.xy))
        c = net.attempt(rows, [tuple(ids[k] for k in cell) for cell in ways.cells[i]], new, least)
        if c is None:
            net.failed.add(key)
        else:
            out.append(c)
    return out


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


def _options(net: QuadNet, v: int, least: float) -> List[_Change]:
    """All small changes around ``v`` that gain at least ``least``."""
    out = _recuts(net, v, RECUTS_TRIED, least)
    for r in sorted(net.at[v]):
        q = net.rows[r]
        out += [net.merge([(q[0], q[2])], least), net.merge([(q[1], q[3])], least)]
    out += [net.attempt(dead, rows, new, least) for dead, rows, new in _opens(net, v)]
    return [c for c in out if c is not None]


def _local_steps(net: QuadNet, todo: Optional[Set[int]] = None, rounds: int = 20) -> int:
    n = 0
    todo = set(net.at) if todo is None else todo
    for _ in range(rounds):
        again: Set[int] = set()
        for v in sorted(todo):
            if v not in net.at or not net.off(v):
                continue
            best = max(_options(net, v, 1e-6), key=lambda c: c.gain, default=None)
            if best is not None:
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
        here, seen, changed = v, set(), set()
        for _ in range(WALK):
            options = sorted(_options(net, here, -WALK_LOSS), key=lambda c: -c.gain)
            pick = next((c for c in options if frozenset(map(frozenset, c.rows)) not in seen), None)
            if pick is None or total + pick.gain < -WALK_LOSS:
                break
            seen.add(frozenset(frozenset(net.rows[r]) for r in pick.dead))
            changed |= net.apply(pick)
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


def _pair_flats(net: QuadNet) -> Tuple[QuadNet, int]:
    """Take flat quads at the outline away in pairs.

    ``split_flat`` turns each one into two quads at a middle vertex, and strips
    between these are closed. What is left of a pair is joined again. Returns the
    old net when that does not gain."""
    new = net.copy()
    flats = [v for v in sorted(net.ahead) if v in net.keep and len(net.at[v]) == 1 < net.ideal[v]]
    for v in flats:
        new.split_flat(v)
    n = _close_strips(new)
    for v in flats:
        m1, m2 = new.behind[v], new.ahead[v]
        if m1 in new.keep or m2 in new.keep or len(new.at[m1]) != 1 or len(new.at[m2]) != 1:
            continue
        (r,), (s,) = new.at[m1], new.at[m2]
        if len(new.at[v]) == 2 and {r, s} == new.at[v]:
            a, b = new.behind[m1], new.ahead[m2]
            q = new.rows[r]
            c = q[(q.index(v) + 1) % 4]
            change = new.attempt((r, s), [(a, v, b, c)], (), -1e9)
            if change is not None:
                new.apply(change)
                n -= 1
    new.relax()
    return (new, n) if new.cost() < net.cost() - 1e-6 else (net, 0)


def even_out(quads, points, size, keep, rounds: int = 2):
    """The net after all passes."""
    net = QuadNet(quads, points, size, keep)
    done = []
    for _ in range(rounds):
        net.relax()
        done.append(round(net.cost(), 1))
        done.append(_close_strips(net))
        net.relax()
        done.append(_local_steps(net))
        net.relax()
        net, n = _pair_flats(net)
        done.append(("flats", n, round(net.cost(), 1)))
        done.append(_local_steps(net))
        done.append(_walks(net))
    net.relax()
    done.append(round(net.cost(), 1))
    return net, done
