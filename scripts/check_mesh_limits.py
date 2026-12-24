"""Convert a triangle mesh and check the result against fixed limits.

python scripts/check_mesh_limits.py [MESH.14 ...] [--json out.json]

Without a file, the four meshes bundled with chilmesh are checked. The mesh is
converted with preserve_boundary=True, because without it boundary vertices may be
lost. Nothing is random and no time is recorded, so the same code, mesh and
libraries give the same report. Each mesh is converted twice to prove it. The
geometry is measured by score_mesh_validity.py, without quadmesh code. Exit code 1
if a limit is missed, else 0.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import warnings
from pathlib import Path

import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_mesh_validity import DATA, loops, rows, score

# name in the report: (what it is, "max" or "min", limit)
LIMITS = {
    "not_finite": ("coordinates or depths that are not a number", "max", 0),
    "interior_triangles": ("triangles without a boundary edge", "max", 0),
    "bad_rows": ("elements that are neither triangle nor quad", "max", 0),
    "turned_over": ("elements with area <= 0", "max", 0),
    "flat_triangles": ("triangles with a corner sine of 1e-9 or less", "max", 0),
    "not_convex": ("quads with a corner of 180 degrees or more", "max", 0),
    "double_edges": ("edges used twice in one direction (overlap)", "max", 0),
    "hanging_vertices": ("vertices inside a boundary edge, more than in the input", "max", 0),
    "boundary_vertices_lost": ("input boundary vertices not on the new boundary", "max", 0),
    "boundary_loops_changed": ("difference in number of boundary loops", "max", 0),
    "area_error": ("relative change of the total area", "max", 1e-9),
    "runs_differ": ("1 if a second run gives another mesh", "max", 0),
    "triangle_percent": ("triangles left, % of all elements", "max", 5.0),
    "low_quality_percent": ("quads with quality below 0.2, % of quads", "max", 1.0),
    "median_quality": ("median quality of the quads", "min", 0.7),
}


def digest(mesh) -> str:
    h = hashlib.sha256(np.asarray(mesh.points, "<f8").tobytes())
    h.update(np.asarray(mesh.connectivity_list, "<i8").tobytes())
    return h.hexdigest()


def smallest_sines(P, tris) -> np.ndarray:
    """Smallest corner sine of each triangle, 0 or less without area."""
    if not tris:
        return np.ones(0)
    x = P[np.asarray(tris)]
    e = np.roll(x, -1, axis=1) - x
    length = np.hypot(e[..., 0], e[..., 1])
    before, before_length = np.roll(e, 1, axis=1), np.roll(length, 1, axis=1)
    cross = before[..., 0] * e[..., 1] - before[..., 1] * e[..., 0]
    both = length * before_length
    return np.where(both > 0, cross / np.where(both > 0, both, 1), 0).min(axis=1)


def boundary_vertices(elements) -> np.ndarray:
    return np.unique([v for edge in loops(elements)[1] for v in edge]).astype(int)


def measure(P0, T0, out, again=None) -> dict:
    """Values for LIMITS. ``again`` is the result of a second conversion."""
    points = np.asarray(out.points, float)
    bad = int(np.sum(~np.isfinite(points)))
    if bad:  # nothing else can be measured
        return {**dict.fromkeys(LIMITS, float("nan")), "not_finite": bad}
    # Near the origin the areas keep their digits, also for cells of 1 m in degrees.
    P0 = np.asarray(P0, float)[:, :2]
    origin = P0[T0[0][0]]
    P, P0 = points[:, :2] - origin, P0 - origin
    elements = rows(out.connectivity_list)
    s = score(P0, T0, P, out.connectivity_list)
    hanging_before = score(P0, T0, P0, T0)["hang"]  # walls without thickness
    before, after = map(int, s["loops"].split("/"))
    size = 1e-9 * max(1.0, float(np.abs(points[:, :2]).max()))
    old, new = P0[boundary_vertices(rows(T0))], P[boundary_vertices(elements)]
    # Count per place: on a wall without thickness each side has its own vertex.
    here = cKDTree(old).query_ball_point(old, size, return_length=True)
    there = cKDTree(new).query_ball_point(old, size, return_length=True) if len(new) else 0
    quads = max(1, s["nq"])
    return {
        "not_finite": 0,
        "interior_triangles": s["itri"],
        "bad_rows": s["badrow"],
        "turned_over": s["inv"],
        "flat_triangles": int(np.sum(
            smallest_sines(P, [r for r in elements if len(r) == 3]) <= 1e-9)),
        "not_convex": s["noncvx"],
        "double_edges": s["dbl"],
        "hanging_vertices": max(0, s["hang"] - hanging_before),
        "boundary_vertices_lost": round(float(np.maximum(0, 1 - there / here).sum())),
        "boundary_loops_changed": abs(after - before),
        "area_error": abs(s["dA"]),
        "runs_differ": int(again is not None and digest(out) != digest(again)),
        "triangle_percent": round(100 * s["nt"] / max(1, s["nq"] + s["nt"]), 3),
        "low_quality_percent": round(100 * (s["low"] + s["noncvx"]) / quads, 3),
        "median_quality": s["med"] if s["med"] is not None else 0.0,
    }


def missed(values: dict) -> list[str]:
    """Names of the limits that ``values`` does not keep. NaN keeps none."""
    return [k for k, (_, kind, lim) in LIMITS.items()
            if not (values[k] <= lim if kind == "max" else values[k] >= lim)]


def check(path: Path) -> dict:
    from chilmesh import CHILmesh

    from quadmesh import run_pipeline

    mesh = CHILmesh.read_from_fort14(path)
    if any(len(r) != 3 for r in rows(mesh.connectivity_list)):
        sys.exit(f"{path}: not a mesh of triangles only")
    P0 = np.asarray(mesh.points, float)[:, :2].copy()
    T0 = np.asarray(mesh.connectivity_list, int)[:, :3].copy()
    out = run_pipeline(mesh, preserve_boundary=True)
    again = run_pipeline(CHILmesh.read_from_fort14(path), preserve_boundary=True)
    values = measure(P0, T0, out, again)
    return {
        "input_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "output_sha256": digest(out),
        "input_triangles": len(T0),
        "output_elements": int(np.asarray(out.connectivity_list).shape[0]),
        "values": values,
        "missed": missed(values),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("mesh", nargs="*", type=Path, help="fort.14 files")
    ap.add_argument("--json", type=Path, help="write the report to this file")
    a = ap.parse_args(argv)
    warnings.simplefilter("ignore")
    paths = {str(p): p for p in a.mesh}  # two files may both be called fort.14
    if not paths:
        import chilmesh
        paths = {n: Path(chilmesh.__file__).parent / "data" / n for n in DATA}
    report = {}
    for name, p in paths.items():
        r = report[name] = check(p)
        print(f"{name}: {'FAIL' if r['missed'] else 'PASS'}  "
              f"{r['input_triangles']} triangles in, {r['output_elements']} elements out")
        for k, (what, kind, lim) in LIMITS.items():
            print(f"  {'MISSED' if k in r['missed'] else 'ok':6s} {k:23s} "
                  f"{r['values'][k]:<10g} {'<=' if kind == 'max' else '>='} {lim:<6g} {what}")
    if a.json:
        a.json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return int(any(r["missed"] for r in report.values()))


if __name__ == "__main__":
    sys.exit(main())
