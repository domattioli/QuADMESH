"""Score how regular a converted mesh is and how well it keeps the wanted edge size.

    python scripts/score_mesh_regularity.py [MESH.14 ...] [--mode preserve|matlab|raw]
        [--json OUT.json]
    python scripts/score_mesh_regularity.py --compare BEFORE.json AFTER.json

Without a file it scores the four meshes bundled with chilmesh. It imports nothing
from quadmesh except the converter, so it can score any commit: set PYTHONPATH to
the ``src`` folder of that commit.

Definitions
    element     a row without its repeated vertices
    inner node  a node that is on no edge used by one element only
    valence     number of elements at a node; 4 is regular for an inner node
    size        wanted edge length at a place: the mean of h at the 3 nearest input
                nodes, weighted by 1 / distance, h being the mean length of the
                input edges at a node
    ratio       length of an output edge / size at its middle

Columns
    quads       number of quads
    x tri/2     quads as a multiple of half the number of input triangles
    val4 %      share of the inner nodes with valence 4
    short %     share of the edges with a ratio under 0.5
    fit %       share of the edges with a ratio from 0.7 to 1.4
    >1.4 %      share of the edges with a ratio over 1.4
    >2 %        share of the edges with a ratio over 2
    minq medq   smallest and median quality; quality is the smallest corner sine
    <0.2 ncvx   quads with quality under 0.2; quads that are not strictly convex
    lost        input boundary nodes that are no output boundary nodes
    area %      change of the total area
"""
from __future__ import annotations

import argparse
import json
import warnings
from pathlib import Path

import numpy as np

BUNDLED = ("donut", "annulus", "block_o", "structured")
COLUMNS = ("quads", "x tri/2", "val4 %", "short %", "fit %", ">1.4 %", ">2 %", "minq", "medq", "<0.2",
           "ncvx", "lost", "area %")


def polygons(conn) -> list[list[int]]:
    """Element rows without repeated vertices and without a -1 padding."""
    return [[v for v in dict.fromkeys(row) if v >= 0] for row in np.asarray(conn).tolist()]


def edge_use(polys) -> dict[tuple[int, int], int]:
    """Number of elements at each edge."""
    use: dict[tuple[int, int], int] = {}
    for p in polys:
        for a, b in zip(p, p[1:] + p[:1], strict=True):
            e = (min(a, b), max(a, b))
            use[e] = use.get(e, 0) + 1
    return use


def boundary_nodes(polys) -> set[int]:
    return {v for e, n in edge_use(polys).items() if n == 1 for v in e}


def valences(polys) -> dict[int, int]:
    """Number of elements at each inner node."""
    count: dict[int, int] = {}
    for p in polys:
        for v in p:
            count[v] = count.get(v, 0) + 1
    rim = boundary_nodes(polys)
    return {v: n for v, n in count.items() if v not in rim}


def size_ratios(xy_in, polys_in, xy_out, polys_out) -> np.ndarray:
    """Output edge lengths relative to the size of the input mesh at that place."""
    from scipy.spatial import cKDTree

    e = np.array(list(edge_use(polys_in)))
    length = np.hypot(*(xy_in[e[:, 0]] - xy_in[e[:, 1]]).T)
    total = np.bincount(e.ravel(), np.repeat(length, 2), len(xy_in))
    degree = np.bincount(e.ravel(), minlength=len(xy_in))
    used = np.flatnonzero(degree)
    h = total[used] / degree[used]

    o = np.array(list(edge_use(polys_out)))
    middle = 0.5 * (xy_out[o[:, 0]] + xy_out[o[:, 1]])
    k = min(3, len(used))
    distance, near = cKDTree(xy_in[used]).query(middle, k=k)
    distance, near = distance.reshape(-1, k), near.reshape(-1, k)
    weight = 1.0 / np.maximum(distance, 1e-12 * np.ptp(xy_in[used], axis=0).max())
    size = (weight * h[near]).sum(axis=1) / weight.sum(axis=1)
    return np.hypot(*(xy_out[o[:, 0]] - xy_out[o[:, 1]]).T) / size


def area(xy, p) -> float:
    q = xy[p] - xy[p[0]]
    n = np.roll(q, -1, axis=0)
    return 0.5 * float((q[:, 0] * n[:, 1] - q[:, 1] * n[:, 0]).sum())


def quality(xy, p) -> float:
    """Smallest corner sine; negative for a reflex corner of an element."""
    q = xy[p] if area(xy, p) >= 0 else xy[p[::-1]]
    ahead, back = np.roll(q, -1, axis=0) - q, np.roll(q, 1, axis=0) - q
    lengths = np.hypot(*ahead.T) * np.hypot(*back.T)
    cross = ahead[:, 0] * back[:, 1] - ahead[:, 1] * back[:, 0]
    return float(np.where(lengths > 0, cross / np.where(lengths > 0, lengths, 1), -1).min())


def score(mesh_in, mesh_out) -> dict:
    """All columns for one conversion."""
    xy_in, xy = (np.asarray(m.points, float)[:, :2] for m in (mesh_in, mesh_out))
    before, after = polygons(mesh_in.connectivity_list), polygons(mesh_out.connectivity_list)
    quads = [p for p in after if len(p) == 4]
    q = np.array([quality(xy, p) for p in quads])
    val = np.array(list(valences(after).values()))
    ratio = size_ratios(xy_in, before, xy, after)
    span = np.ptp(xy_in, axis=0).max()

    def keys(points, nodes):
        return {tuple(k) for k in np.round((points[sorted(nodes)] - xy_in.min(axis=0)) / span, 9)}

    lost = keys(xy_in, boundary_nodes(before)) - keys(xy, boundary_nodes(after))
    a, b = (sum(abs(area(x, p)) for p in ps) for x, ps in ((xy_in, before), (xy, after)))
    return dict(zip(COLUMNS, (
        len(quads), len(quads) / (len(before) / 2), 100 * float((val == 4).mean()) if len(val) else 0.0,
        100 * float((ratio < 0.5).mean()), 100 * float(((ratio >= 0.7) & (ratio <= 1.4)).mean()),
        100 * float((ratio > 1.4).mean()), 100 * float((ratio > 2).mean()),
        float(q.min()), float(np.median(q)), int((q < 0.2).sum()), int((q <= 1e-9).sum()),
        len(lost), 100 * (b - a) / a), strict=True))


def convert(mesh, mode: str):
    from quadmesh import tri2quad
    from quadmesh.pipeline import run_pipeline

    if mode == "raw":
        return tri2quad(mesh)
    out = run_pipeline(mesh, preserve_boundary=mode == "preserve")
    return out[0] if isinstance(out, tuple) else out


def load(name: str):
    import chilmesh

    if name in BUNDLED:
        return getattr(chilmesh.examples, name)()
    return chilmesh.CHILmesh.read_from_fort14(name)


def _cell(column: str, x) -> str:
    if isinstance(x, int):
        return str(x)
    return f"{x:.{ {'area %': 3, 'minq': 3, 'medq': 3, 'x tri/2': 2}.get(column, 1)}f}"


def table(runs: list[tuple[str, dict]]) -> str:
    """Markdown table. With two runs a cell holds ``before / after``."""
    lines = ["| mesh | " + " | ".join(COLUMNS) + " |", "|---" * (len(COLUMNS) + 1) + "|"]
    for name in runs[0][1]:
        rows = [r[name] for _, r in runs if name in r]
        cells = [" / ".join(_cell(c, r[c]) if c in r else "-" for r in rows) for c in COLUMNS]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("meshes", nargs="*", help="fort.14 files or names of bundled meshes")
    ap.add_argument("--mode", choices=("preserve", "matlab", "raw"), default="preserve",
                    help="run_pipeline as it is (every boundary vertex kept), with "
                         "preserve_boundary=False, or tri2quad alone")
    ap.add_argument("--json", help="write the scores to this file")
    ap.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"), help="show two saved results")
    a = ap.parse_args(argv)
    if a.compare:
        print(table([(p, json.loads(Path(p).read_text())) for p in a.compare]))
        return 0
    result = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in a.meshes or BUNDLED:
            mesh = load(name)
            result[Path(name).name] = score(mesh, convert(mesh, a.mode))
    if a.json:
        Path(a.json).write_text(json.dumps(result, indent=1))
    print(table([(a.mode, result)]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
