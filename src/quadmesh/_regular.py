"""Fewer irregular vertices and fewer short edges in a quad mesh with a fixed outline.

The layer sweep closes a leftover triangle at the outline with a vertex at the
middle of its boundary edge. Two such vertices can leave together: the strip of
quads between them is closed like a zip, its two sides become one line. That
takes away the two vertices and the quads of the strip, and no vertex of the
input outline. ``_close_strips`` does this first.

After that ``_local_steps`` makes small changes near irregular vertices: turn the
edge between two quads, close a quad across its diagonal, open an edge pair into
a quad.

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
STRIPS_TRIED = 8
# Sweeps of the averaging that finds new places for the vertices of a change.
RELAX_SWEEPS = 6
# Largest patch that is cut again, in quads, and how many cuts get a full trial.
PATCH_QUADS = 4
RECUTS_TRIED = 12
# Largest patch outline that may get a new vertex.
STAR_CORNERS = 10
# Longest row of changes in ``_chains``, the cost it may run up, cuts per vertex.
CHAIN = 6
CHAIN_LOSS = 3.0
CHAIN_TRIED = 5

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
        self.next_row = 0
        self.undo: list = []
        for q in np.asarray(quads, int).tolist():
            self._add(tuple(q))
        use = {(a, b) for q in self.rows.values() for a, b in zip(q, q[1:] + q[:1], strict=True)}
        self.ahead = {a: b for a, b in use if (b, a) not in use}  # along the outline
        self.behind = {b: a for a, b in self.ahead.items()}
        self.keep = set(keep)
        self.ideal: Dict[int, int] = {v: self._ideal(v) for v in self.ahead}

    # -- basic -----------------------------------------------------------------

    def _add(self, q: Row) -> None:
        r = self.next_row
        self.next_row += 1
        self.rows[r] = q
        for v in q:
            self.at.setdefault(v, set()).add(r)

    def _drop(self, r: int) -> None:
        for v in self.rows.pop(r):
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

    def quad_with(self, a: int, b: int) -> Optional[int]:
        """The quad on the left of the edge from ``a`` to ``b``."""
        for r in self.at[a] & self.at[b]:
            q = self.rows[r]
            if q[(q.index(a) + 1) % 4] == b:
                return r
        return None

    def relax(self, sweeps: int = 30) -> None:
        """Move every inner vertex to the mean of its neighbours, ``sweeps`` times."""
        joined = {v: self.around(v) for v in sorted(self.at) if self.at[v] and v not in self.ahead}
        for _ in range(sweeps):
            for v, nb in joined.items():
                self.xy[v] = (sum(self.xy[w][0] for w in nb) / len(nb),
                              sum(self.xy[w][1] for w in nb) / len(nb))

    # -- cost ------------------------------------------------------------------

    def _valence_cost(self, v: int, n: int) -> float:
        if v in self.ideal:
            d = n - self.ideal[v]
            return d * d + (2.0 if n == 1 and self.ideal[v] > 1 else 0.0) + (
                0.0 if v in self.keep else 1.0)
        d = n - 4
        return d * d + (3.0 if n < 3 else 0.0)

    @staticmethod
    def _shape_cost(p) -> float:
        worst = 1.0
        (x0, y0), (x1, y1) = p[-1], p[0]
        for k in range(4):
            x2, y2 = p[(k + 1) % 4]
            ax, ay, bx, by = x1 - x0, y1 - y0, x2 - x1, y2 - y1
            n = hypot(ax, ay) * hypot(bx, by)
            s = (ax * by - ay * bx) / n if n > 0 else -1.0
            if s < worst:
                worst = s
            x0, y0, x1, y1 = x1, y1, x2, y2
        cost = max(0.0, 0.8 - worst)
        if worst < 0.3:
            cost += 8.0 * (0.3 - worst)
            if worst <= 1e-6:
                cost += 3.0
        return cost

    @staticmethod
    def _length_cost(pa, pb, size) -> float:
        r = hypot(pa[0] - pb[0], pa[1] - pb[1]) / size
        if r < 0.7:
            return 1.5 * (0.7 - r) + 0.1
        return 0.6 * (r - 1.4) if r > 1.4 else 0.0

    def cost(self) -> float:
        out = sum(self._valence_cost(v, len(rs)) for v, rs in self.at.items() if rs)
        edges = set()
        for q in self.rows.values():
            out += self._shape_cost([self.xy[v] for v in q])
            edges.update((min(a, b), max(a, b)) for a, b in zip(q, q[1:] + q[:1], strict=True))
        return out + sum(self._length_cost(self.xy[a], self.xy[b], 0.5 * (self.size[a] + self.size[b]))
                         for a, b in edges)

    # -- trying a change ---------------------------------------------------------

    def attempt(self, dead: Iterable[int], rows: Iterable[Row], new=(), least: float = 1e-6,
                hint: Optional[Dict[int, Place]] = None) -> Optional[_Change]:
        """The change that replaces the quads ``dead`` by ``rows``, or None when it
        breaks the mesh or gains less than ``least``."""
        dead, rows = tuple(sorted(dead)), tuple(rows)
        deadset = set(dead)
        fresh: Dict[int, List[Row]] = {}
        for q in rows:
            for v in q:
                fresh.setdefault(v, []).append(q)
        touched = set(fresh)
        for r in dead:
            touched.update(self.rows[r])
        ring: Dict[int, List[Row]] = {}  # quads around each touched vertex, after
        for v in touched:
            ring[v] = [self.rows[r] for r in self.at.get(v, ()) if r not in deadset] + fresh.get(v, [])
        gone = {v for v in touched if not ring[v]}
        if gone & self.keep:
            return None
        gain = 0.0
        for v in touched:
            if self.at.get(v):
                gain += self._valence_cost(v, len(self.at[v]))
            if ring[v]:
                gain -= self._valence_cost(v, len(ring[v]))
        if gain < min(least, 0.0) - 1.5:
            return None

        for v in touched - gone:
            outs = [q[(q.index(v) + 1) % 4] for q in ring[v]]
            ins = [q[q.index(v) - 1] for q in ring[v]]
            so, si = set(outs), set(ins)
            if len(so) != len(outs) or len(si) != len(ins):
                return None
            free_out, free_in = so - si, si - so
            if v in self.ahead:
                a, b = self.ahead[v], self.behind[v]
                while a in gone:
                    a = self.ahead[a]
                while b in gone:
                    b = self.behind[b]
                if free_out != {a} or free_in != {b}:
                    return None
            elif free_out or free_in or len(outs) < 3:
                return None  # a hole, or two quads that share two edges

        # New places.
        n0 = len(self.xy)
        place: Dict[int, Place] = dict(hint or {})
        place.update({n0 + k: p for k, p in enumerate(new)})
        near = touched - gone
        for v in list(near):
            for q in ring[v]:
                near.update(q)
        for v in near:
            if v not in ring:
                ring[v] = [self.rows[r] for r in self.at[v] if r not in deadset]
        joined = {}
        for v in sorted(near):
            if v not in self.ahead:
                nb = set()
                for q in ring[v]:
                    k = q.index(v)
                    nb.add(q[k - 1])
                    nb.add(q[(k + 1) % 4])
                joined[v] = sorted(nb)
        xy = self.xy
        now = {w: place[w] if w in place else xy[w] for nb in joined.values() for w in nb}
        for _ in range(RELAX_SWEEPS):
            for v, nb in joined.items():
                sx = sy = 0.0
                for w in nb:
                    p = now[w]
                    sx += p[0]
                    sy += p[1]
                now[v] = (sx / len(nb), sy / len(nb))

        sizes = self.size
        if new:
            nb = [w for k in range(len(new)) for w in joined[n0 + k] if w < n0]
            sizes = {v: self.size[v] if v < n0 else sum(self.size[w] for w in nb) / len(nb)
                     for v in {w for v in near for q in ring[v] for w in q}}

        after = {q for v in near for q in ring[v]}
        edges: Set[Tuple[int, int]] = set()
        for q in after:
            gain -= self._shape_cost([now[v] if v in now else xy[v] for v in q])
            edges.update((min(a, b), max(a, b)) for a, b in zip(q, q[1:] + q[:1], strict=True))
        for a, b in edges:
            gain -= self._length_cost(now.get(a) or xy[a], now.get(b) or xy[b],
                                      0.5 * (sizes[a] + sizes[b]))
        before = {r for v in near | touched for r in self.at.get(v, ())}
        edges = set()
        for r in before:
            q = self.rows[r]
            gain += self._shape_cost([xy[v] for v in q])
            edges.update((min(a, b), max(a, b)) for a, b in zip(q, q[1:] + q[:1], strict=True))
        for a, b in edges:
            gain += self._length_cost(xy[a], xy[b], 0.5 * (self.size[a] + self.size[b]))
        if gain < least:
            return None
        return _Change(gain, dead, rows, {v: now[v] for v in joined if v < n0},
                       tuple(now[n0 + k] for k in range(len(new))))

    def apply(self, c: _Change) -> Set[int]:
        """Do the change. Returns the vertices whose place or quads changed."""
        n0 = len(self.xy)
        undo = [n0, [], [self.next_row + k for k in range(len(c.rows))],
                {v: self.xy[v] for v in c.moved}, []]
        touched = {v for q in c.rows for v in q}
        for r in c.dead:
            touched.update(self.rows[r])
            undo[1].append((r, self.rows[r]))
            self._drop(r)
        for p in c.new:
            self.xy.append(p)
            self.size.append(0.0)
        for q in c.rows:
            self._add(q)
        for v, p in c.moved.items():
            self.xy[v] = p
        for k in range(len(c.new)):
            nb = [w for w in self.around(n0 + k) if w < n0]
            self.size[n0 + k] = sum(self.size[w] for w in nb) / len(nb)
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
            self.ahead[b], self.behind[a] = v, v
            self.ahead[v], self.behind[v] = a, b
            self.ideal[v] = ideal
        for r in rows:
            self._drop(r)
        for r, q in dead:
            self.rows[r] = q
            for v in q:
                self.at[v].add(r)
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
        hint = {}
        for a, vs in members.items():
            if a not in self.ahead:
                pts = [self.xy[v] for v in [a, *vs]]
                hint[a] = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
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
        if net.quad_with(*edge) is None:  # the other side
            path = [edge]
            while back[path[-1]] is not None:
                path.append(back[path[-1]])
            out.append(path)
            continue
        if n >= MAX_STRIP:
            continue
        q = net.rows[net.quad_with(*edge)]
        k = q.index(edge[0])
        a, b, c, d = q[k], q[(k + 1) % 4], q[(k + 2) % 4], q[(k + 3) % 4]
        for u, v, turn in ((d, c, 0.0), (c, b, 2.0), (a, d, 2.0)):  # seen from the next quad
            if net.quad_with(u, v) is None:
                if (v, u) in first or not any(w not in net.keep and w != start for w in (u, v)):
                    continue
            elif u in net.ahead and v in net.ahead:
                continue
            off = abs(len(net.at[u]) + len(net.at[v]) - net.ideal.get(u, 4) - net.ideal.get(v, 4))
            heapq.heappush(heap, (cost + 1.0 + turn + 0.5 * off, count, (u, v), edge, n + 1))
            count += 1
    return out


def _close_strips(net: QuadNet) -> int:
    n = 0
    while True:
        best = None
        for v in sorted(w for w in net.ahead if w not in net.keep):
            for path in _strips(net, v):
                c = net.merge(path)
                if c is not None and (best is None or c.gain > best.gain + 1e-9):
                    best = c
        if best is None:
            return n
        net.apply(best)
        n += 1


# -- small changes ----------------------------------------------------------------


@lru_cache(maxsize=None)
def _patterns(n: int) -> Tuple[Tuple[Tuple[Row, ...], ...], np.ndarray, np.ndarray]:
    """The ways to cut an ``n``-gon into quads with at most one new vertex ``n``,
    the number of quads that each has at each corner, and at the new vertex."""
    ways = _splits(n) + (_stars(n) if n <= STAR_CORNERS else ())
    count = np.array([[sum(k in c for c in cells) for k in range(n + 1)] for cells in ways])
    return ways, count[:, :n], count[:, n]


def _patches(net: QuadNet, v: int, most: int) -> List[Tuple[Tuple[int, ...], List[int]]]:
    """Patches of two to ``most`` quads that hold a quad at ``v``: the quads and
    the outline, without a vertex inside."""
    found: Dict[Tuple[int, ...], List[int]] = {}
    last = {(r,): list(net.rows[r]) for r in sorted(net.at[v])}
    for _ in range(most - 1):
        grown: Dict[Tuple[int, ...], List[int]] = {}
        for rows, loop in last.items():
            for k, u in enumerate(loop):
                w = loop[(k + 1) % len(loop)]
                r = net.quad_with(w, u)
                if r is None or r in rows:
                    continue
                key = tuple(sorted((*rows, r)))
                if key in grown:
                    continue
                q = net.rows[r]
                i = q.index(u)
                two = [q[(i + 1) % 4], q[(i + 2) % 4]]
                if two[0] in loop or two[1] in loop:
                    continue
                grown[key] = loop[: k + 1] + two + loop[k + 1:]
        found.update(grown)
        last = grown
    return list(found.items())


def _recuts(net: QuadNet, v: int, most: int, tried: int, least: float) -> List[_Change]:
    """Changes that cut a patch at ``v`` again without a new vertex: the ``tried``
    best ones for the valences, with their real gain."""
    ranked = []
    for k, (rows, loop) in enumerate(_patches(net, v, most)):
        ways, count, inner = _patterns(len(loop))
        inside = np.array([sum(w in net.rows[r] for r in rows) for w in loop])
        rest = np.array([len(net.at[w]) for w in loop]) - inside
        now = sum(net._valence_cost(w, len(net.at[w])) for w in loop)
        costs = np.array([[net._valence_cost(w, m + c) for c in range(count.max() + 1)]
                          for w, m in zip(loop, rest.tolist(), strict=True)])
        gain = now - costs[np.arange(len(loop)), count].sum(axis=1) - np.where(inner, (inner - 4) ** 2, 0)
        for i in np.flatnonzero(gain > min(-0.5, least)):
            ranked.append((-float(gain[i]), len(rows), k, int(i), rows, loop, ways[i]))
    ranked.sort(key=lambda t: t[:4])
    out = []
    for _, _, _, _, rows, loop, cells in ranked[:tried]:
        n = len(loop)
        new = ()
        if any(n in c for c in cells):
            ends = {loop[c[(c.index(n) + 1) % 4]] for c in cells if n in c}
            new = ((sum(net.xy[w][0] for w in ends) / len(ends), sum(net.xy[w][1] for w in ends) / len(ends)),)
        ids = [*loop, len(net.xy)]
        out.append(net.attempt(rows, [tuple(ids[i] for i in c) for c in cells], new, least))
    return [c for c in out if c is not None]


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
        r = net.quad_with(v, q[k - 1])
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


def _off(net: QuadNet, v: int) -> bool:
    """Is ``v`` irregular, or a vertex of the outline that may go?"""
    n = len(net.at[v])
    return n > 0 and (n != net.ideal.get(v, 4) or (v in net.ahead and v not in net.keep))


def _options(net: QuadNet, v: int, least: float, tried: int) -> List[_Change]:
    """All small changes around ``v`` that gain at least ``least``."""
    out = _recuts(net, v, PATCH_QUADS, tried, least)
    for r in sorted(net.at[v]):
        q = net.rows[r]
        out += [net.merge([(q[0], q[2])], least), net.merge([(q[1], q[3])], least)]
    out += [net.attempt(dead, rows, new, least) for dead, rows, new in _opens(net, v)]
    return [c for c in out if c is not None]


def _local_steps(net: QuadNet, rounds: int = 30) -> int:
    n = 0
    todo = set(net.at)
    for _ in range(rounds):
        again: Set[int] = set()
        for v in sorted(todo):
            if v not in net.at or not _off(net, v):
                continue
            best = max(_options(net, v, 1e-6, RECUTS_TRIED), key=lambda c: c.gain, default=None)
            if best is not None:
                again |= net.apply(best)
                n += 1
        if not again:
            break
        todo = again
    return n


def _chains(net: QuadNet, depth: int = CHAIN) -> int:
    """Rows of changes that gain only together: from each irregular vertex the best
    next change, even one that costs, up to ``depth`` times; then back to the best
    point of the row."""
    n = 0
    for v in sorted(net.at):
        if not _off(net, v):
            continue
        total = best = 0.0
        length = kept = 0
        near, seen = {v}, set()
        for _ in range(depth):
            options = []
            for w in sorted(near):
                if _off(net, w):
                    options += _options(net, w, -CHAIN_LOSS, CHAIN_TRIED)
            options.sort(key=lambda c: -c.gain)
            pick = next((c for c in options if frozenset(map(frozenset, c.rows)) not in seen), None)
            if pick is None or total + pick.gain < -CHAIN_LOSS:
                break
            seen.add(frozenset(frozenset(net.rows[r]) for r in pick.dead))
            near = net.apply(pick)
            near = {w for q in pick.rows for w in q}
            total += pick.gain
            length += 1
            if total > best + 1e-6:
                best, kept = total, length
        for _ in range(length - kept):
            net.revert()
        n += kept
    return n


def even_out(quads, points, size, keep, chains=0):
    """The net after both passes, twice."""
    net = QuadNet(quads, points, size, keep)
    done = []
    for k in range(1 + chains):
        net.relax()
        done.append(round(net.cost(), 1))
        done.append(_close_strips(net))
        net.relax()
        done.append(_local_steps(net))
        if k < chains:
            net.relax()
            done.append(_chains(net))
    net.relax()
    done.append(round(net.cost(), 1))
    return net, done
