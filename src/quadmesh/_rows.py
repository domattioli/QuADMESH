"""Element type of one connectivity row.

A mixed mesh stores a triangle in a four-column row by padding it. The padding
is not unique: ``tri2quad`` writes ``[a, b, c, c]``, and the CHILmesh
constructor rewrites that to ``[a, b, c, a]`` as soon as it computes layers or
adjacencies (its default). A test of one fixed column pair therefore reads some
triangles as quads. These helpers look at the distinct vertices instead, so
they accept every padding, including the ``-1`` sentinel.
"""

from __future__ import annotations

import numpy as np


def row_vertices(row) -> tuple[int, ...]:
    """Distinct vertex ids of a row in row order, without padding.

    The result has four entries for a quad, three for a triangle and fewer for
    a degenerate row.
    """
    return tuple(dict.fromkeys(int(v) for v in row if int(v) >= 0))


def is_quad_row(row) -> bool:
    """True when the row holds four distinct vertices, whatever the padding."""
    return len(row_vertices(row)) == 4


def quad_row_mask(conn) -> np.ndarray:
    """``is_quad_row`` for every row of an ``(n, k)`` connectivity array."""
    conn = np.asarray(conn)
    if conn.ndim != 2 or conn.shape[1] < 4:
        return np.zeros(len(conn), dtype=bool)
    ordered = np.sort(conn, axis=1)
    return (ordered[:, 0] >= 0) & np.all(ordered[:, 1:] != ordered[:, :-1], axis=1)
