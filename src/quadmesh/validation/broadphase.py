"""Candidate pairs of elements whose bounding boxes touch (spec FR-012)."""
from __future__ import annotations

from typing import Iterator

import numpy as np
from scipy.spatial import cKDTree


def touching_box_pairs(
    low: np.ndarray, high: np.ndarray, chunk: int = 4096
) -> Iterator[np.ndarray]:
    """Yield every pair of axis-aligned boxes that touch or overlap.

    Boxes are grouped by size in powers of two, and each box looks only for
    boxes of its own or a smaller group. The cost therefore stays near
    ``n log n`` on a graded mesh, where one search radius for all boxes would
    make every small box a candidate for every other one.

    Args:
        low: (n, 2) lower corners.
        high: (n, 2) upper corners.
        chunk: Boxes per search, which bounds the memory of one result.

    Yields:
        (k, 2) index arrays with ``i < j``; no pair comes twice.
    """
    mid = 0.5 * (low + high)
    half = 0.5 * (high - low).max(axis=1)
    largest = float(half.max(initial=0.0))
    if largest == 0.0:
        return
    group = np.ceil(np.log2(np.maximum(half, 1e-9 * largest))).astype(int)
    for g in np.unique(group):
        smaller = np.flatnonzero(group <= g)
        own = np.flatnonzero(group == g)
        tree = cKDTree(mid[smaller])
        reach = 2.0 ** (int(g) + 1) * (1.0 + 1e-9)
        for start in range(0, own.size, chunk):
            i = own[start:start + chunk]
            hits = tree.query_ball_point(mid[i], reach, p=np.inf)
            i = np.repeat(i, [len(h) for h in hits])
            j = smaller[np.concatenate([np.asarray(h, dtype=int) for h in hits])]
            # Two boxes of one group find each other twice, and each finds itself.
            keep = (group[j] < g) | (i < j)
            keep &= ((low[i] <= high[j]) & (low[j] <= high[i])).all(axis=1)
            i, j = i[keep], j[keep]
            yield np.column_stack([np.minimum(i, j), np.maximum(i, j)])
