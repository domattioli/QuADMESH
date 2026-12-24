"""Compare QuADMESH with other quad meshers. Settings: compare_meshers.toml.

Run with the Python that has gmsh, admesh2d, pyQuadriFlow, numpy and scipy:

    python scripts/compare_meshers.py --quadmesh-python .venv/bin/python \
        --hohqmesh /path/to/HOHQMesh [--mesh unit_disk --out /tmp/smoke]
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import platform
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import version
from pathlib import Path

import numpy as np
from mesh_measures import boundary_edges, measure, orient, rings, signed_areas

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
THREADS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS")

#: (row name, worker, settings table, runs in the quadmesh environment)
ROWS = [
    ("QuADMESH default", "quadmesh", "quadmesh", True),
    ("QuADMESH preserve_boundary", "quadmesh_preserve", "quadmesh", True),
    ("Gmsh Blossom, same triangles", "gmsh_same", "gmsh_blossom", False),
    ("Gmsh Blossom, own triangles", "gmsh_direct", "gmsh_blossom", False),
    ("Gmsh Packing of Parallelograms", "gmsh_direct", "gmsh_packing", False),
    ("HOHQMesh", "hohqmesh", "hohqmesh", False),
    ("QuadriFlow", "quadriflow", "quadriflow", False),
]
INPUT_ROW = "ADMESH triangles (input)"

#: (key, heading, format, better: max or min; None is not compared)
COLUMNS = [
    ("elements", "elements", "d", None), ("triangles", "tris left", "d", min),
    ("sicn_min", "SICN min", ".3f", max), ("sicn_q05", "SICN 5%", ".3f", max),
    ("sicn_median", "SICN med", ".3f", max), ("sicn_below_02", "SICN<0.2 share", ".4f", min),
    ("angle_min", "angle min", ".1f", max), ("angle_max", "angle max", ".1f", min),
    ("jac_min", "SJ min", ".3f", max), ("jac_q05", "SJ 5%", ".3f", max),
    ("jac_median", "SJ med", ".3f", max), ("jac_below_02", "SJ<0.2", "d", min),
    ("lost_points", "points lost", "d", min), ("area_error", "area error", ".2e", min),
    ("valence4_pct", "valence 4 %", ".1f", max), ("not_convex", "not convex", "d", min),
    ("folded", "folded", "d", min), ("seconds", "seconds", ".3f", min),
]


def coast_outline():
    """COAST and ISLAND from the test file, without importing it."""
    tree = ast.parse((ROOT / "tests/test_without_valence.py").read_text())
    values = {n.targets[0].id: n.value for n in tree.body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    return [ast.literal_eval(values[k]) for k in ("COAST", "ISLAND")]


class Runner:
    def __init__(self, cfg, args, tmp):
        self.cfg, self.args, self.tmp, self.n = cfg, args, Path(tmp), 0

    def __call__(self, tool, table, repo_env=False, arrays=None, **meta):
        """Run one worker; return (points, elements, meta) or raise RuntimeError."""
        self.n += 1
        job, out = self.tmp / f"job{self.n}.npz", self.tmp / f"out{self.n}.npz"
        config = {**self.cfg["run"], **(self.cfg.get(table) or {})}
        meta.update(config=config, hohqmesh_dir=str(self.args.hohqmesh))
        np.savez(job, meta=json.dumps(meta), **(arrays or {}))
        env = {**os.environ, **dict.fromkeys(THREADS, "1")}
        env.pop("PYTHONPATH", None)
        python = sys.executable
        if repo_env:
            python, env["PYTHONPATH"] = self.args.quadmesh_python, str(ROOT / "src")
        try:
            run = subprocess.run(
                [python, str(HERE / "compare_workers.py"), tool, str(job), str(out)],
                env=env, check=False, capture_output=True, text=True, timeout=config["timeout_s"])
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"timeout after {config['timeout_s']} s") from None
        if run.returncode:
            last = run.stderr.strip().split("\n")[-1] if run.stderr.strip() else "no message"
            raise RuntimeError(f"exit {run.returncode}: {last[:600]}")
        with np.load(out) as data:
            return data["points"], data["elements"], json.loads(str(data["meta"]))


def make_input(name, runner, cfg):
    if name in cfg["meshes"]["bundled"]:
        return runner("bundled", None, True, name=name)
    coast, island = coast_outline()
    try:
        return runner("admesh_input", "admesh", name=name, coast_rings=[coast, island],
                      h_max=cfg["admesh_sizes"][name])
    except RuntimeError as exc:
        if name != "coast_island":
            raise
        code = ("import sys, numpy as np; sys.path.insert(0, sys.argv[1]);"
                "from test_without_valence import coast; p, t = coast(*{});"
                "np.savez(sys.argv[2], points=p, elements=np.c_[t, -np.ones(len(t), int)])"
                .format(tuple(cfg["admesh"]["coast_fallback"])))
        out = runner.tmp / "coast.npz"
        subprocess.run([runner.args.quadmesh_python, "-c", code, str(ROOT / "tests"), str(out)],
                       env={**os.environ, "PYTHONPATH": str(ROOT / "src")}, check=True)
        with np.load(out) as data:
            note = {"fallback": f"function coast(), because ADMESH failed: {exc}"}
            return data["points"], data["elements"], {"seconds": None, "note": note}


def prepare(points, elements):
    """Arrays that every tool gets: oriented input, boundary rings, local size."""
    used = np.unique(elements[elements >= 0])
    new = np.full(len(points) + 1, -1)
    new[used] = np.arange(len(used))
    points, elements = points[used], orient(points, new[elements])[0]
    loops = rings(elements)
    tris = elements[:, :3]
    edges = np.unique(np.sort(np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])), axis=0)
    length = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
    size = (np.bincount(edges.ravel(), np.repeat(length, 2), len(points))
            / np.bincount(edges.ravel(), minlength=len(points)))
    return points, elements, loops, size


def score(runner, points, elements, wanted, area, tolerance):
    result = measure(points, elements, wanted, area, tolerance)
    arrays = {"points": points, "elements": orient(points, elements)[0]}
    result.update(runner("sicn", None, arrays=arrays)[2]["note"])
    return result


def compare(name, runner, cfg):
    try:
        points, elements, made = make_input(name, runner, cfg)
    except RuntimeError as exc:
        return {"status": "failed", "reason": f"input: {exc}"}
    points, elements, loops, size = prepare(points, elements)
    wanted = points[np.unique(boundary_edges(elements))]
    area = float(np.abs(signed_areas(points, elements)).sum())
    tolerance = cfg["run"]["point_tolerance"] * float(np.linalg.norm(np.ptp(points, axis=0)))
    admesh_seconds = made["seconds"] if name in cfg["meshes"]["admesh"] else None
    arrays = {"points": points, "elements": elements, "size": size}
    result = {"status": "ok", "input_note": made["note"], "admesh_seconds": admesh_seconds,
              "boundary_points": len(wanted), "table1": {}, "table2": {}}
    result["table1"][INPUT_ROW] = {**score(runner, points, elements, wanted, area, tolerance),
                                   "seconds": admesh_seconds, "status": "ok"}
    for row, tool, table, repo_env in ROWS:
        print(f"{name}: {row}", flush=True)
        try:
            out_points, out_elements, meta = runner(
                tool, table, repo_env, arrays, name=name, rings=loops)
            first = score(runner, out_points, out_elements, wanted, area, tolerance)
        except RuntimeError as exc:
            failed = {"status": "failed", "reason": str(exc)}
            result["table1"][row] = result["table2"][row] = failed
            continue
        result["table1"][row] = {**first, "seconds": meta["seconds"], "status": "ok",
                                 "note": meta["note"]}
        try:
            moved, same, meta = runner("optimize", "optimizer", arrays={
                "points": out_points, "elements": out_elements})
            result["table2"][row] = {
                **score(runner, moved, same, wanted, area, tolerance),
                "seconds": meta["seconds"], "status": "ok", "note": meta["note"]}
        except RuntimeError as exc:
            result["table2"][row] = {"status": "failed", "reason": str(exc)}
    return result


def cell(value, fmt):
    return "-" if value is None else format(value, fmt)


def markdown_table(rows):
    lines = ["| mesher | " + " | ".join(c[1] for c in COLUMNS) + " |",
             "|---" * (len(COLUMNS) + 1) + "|"]
    for name, row in rows.items():
        if row["status"] == "ok":
            values = [cell(row.get(k), f) for k, _, f, _ in COLUMNS]
        else:
            values = ["failed"] + [""] * (len(COLUMNS) - 1)
        lines.append(f"| {name} | " + " | ".join(values) + " |")
    return lines


def not_best(table):
    """Measures where a QuADMESH row is not the best quad mesh of the table."""
    out = []
    quads = {k: v for k, v in table.items() if k != INPUT_ROW and v["status"] == "ok"}
    for row in ("QuADMESH default", "QuADMESH preserve_boundary"):
        if row not in quads:
            out.append(f"{row} failed.")
            continue
        behind = []
        for key, heading, fmt, best in COLUMNS:
            values = [v[key] for v in quads.values() if v.get(key) is not None]
            mine = quads[row].get(key)
            if best and mine is not None and format(best(values), fmt) != format(mine, fmt):
                behind.append(heading)
        out.append(f"{row} is not the best in: {', '.join(behind) or 'no measure'}.")
    return out


def report(data):
    lines = ["# Mesher comparison", "", "Generated by `scripts/compare_meshers.py`. Do not edit.",
             "", "## Machine and versions", ""]
    lines += [f"- {k}: {v}" for k, v in data["machine"].items()]
    lines += ["", "## Settings", "", "```toml", data["settings"].rstrip(), "```", "",
              "## How to read", "",
              "- SICN: Gmsh minSICN. SJ: signed smallest corner sine of an element.",
              ("- The input row holds triangles. Triangle and quad scales differ. "
               "Do not rank across them."),
              "- Seconds: median, one thread, meshing only. Table 2 seconds: the optimizer only.",
              "- QuADMESH and `Gmsh Blossom, same triangles` are not tuned to an element count.",
              "- The other rows search one size factor for input triangles / 2 elements."]
    for name, mesh in data["meshes"].items():
        lines += ["", f"## {name}", ""]
        if mesh["status"] != "ok":
            lines.append(f"Failed: {mesh['reason']}")
            continue
        admesh = cell(mesh["admesh_seconds"], ".3f")
        lines.append(f"Input boundary points: {mesh['boundary_points']}. "
                     f"ADMESH seconds: {admesh}. Input note: {mesh['input_note']}.")
        for key, title in (("table1", "Table 1: own smoothing"),
                           ("table2", "Table 2: after the same Gmsh optimizer")):
            lines += ["", f"### {title}", ""] + markdown_table(mesh[key]) + [""]
            lines += not_best(mesh[key])
        lines += ["", "### Notes", ""]
        for row, r in mesh["table1"].items():
            text = r["reason"] if r["status"] != "ok" else r.get("note")
            if text:
                lines.append(f"- {row}: {text}")
            after = mesh["table2"].get(row)
            if after:
                lines.append(f"- {row}, optimizer: {after.get('note') or after.get('reason')}")
    return "\n".join(lines) + "\n"


def machine(args):
    cpu = platform.processor()
    for line in Path("/proc/cpuinfo").read_text().split("\n"):
        if line.startswith("model name"):
            cpu = line.split(":", 1)[1].strip()
            break
    found = {"cpu": cpu, "cores": os.cpu_count(), "system": platform.platform(),
             "python (tools)": platform.python_version()}
    for name in ("gmsh", "admesh2d", "pyQuadriFlow", "numpy", "scipy", "numba"):
        found[name] = version(name)
    code = ("import platform, numpy, scipy; from importlib.metadata import version as v;"
            "print(platform.python_version(), 'numpy', numpy.__version__, 'scipy',"
            "scipy.__version__, 'chilmesh', v('chilmesh'))")
    found["python (quadmesh)"] = subprocess.run(
        [args.quadmesh_python, "-c", code], check=False, capture_output=True,
        text=True).stdout.strip()
    for name, folder in (("quadmesh commit", ROOT), ("HOHQMesh", args.hohqmesh)):
        found[name] = subprocess.run(["git", "-C", str(folder), "describe", "--always", "--dirty"],
                                     check=False, capture_output=True,
                                     text=True).stdout.strip()
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--quadmesh-python", required=True)
    ap.add_argument("--hohqmesh", type=Path, required=True, help="folder with the HOHQMesh binary")
    ap.add_argument("--mesh", action="append", help="only this mesh; needs --out")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/benchmarks/0.3.0")
    args = ap.parse_args()
    if args.mesh and args.out == ap.get_default("out"):
        ap.error("--mesh needs --out, so that a part run does not replace the full result")
    args.hohqmesh = args.hohqmesh.resolve()
    args.quadmesh_python = os.path.abspath(args.quadmesh_python)
    settings = (HERE / "compare_meshers.toml").read_text()
    cfg = tomllib.loads(settings)
    names = args.mesh or cfg["meshes"]["bundled"] + cfg["meshes"]["admesh"]
    args.out.mkdir(parents=True, exist_ok=True)
    data = {"machine": machine(args), "settings": settings, "meshes": {}}
    with tempfile.TemporaryDirectory() as tmp:
        runner = Runner(cfg, args, tmp)
        for name in names:
            data["meshes"][name] = compare(name, runner, cfg)
            (args.out / "mesher-comparison.json").write_text(json.dumps(data, indent=1) + "\n")
            (args.out / "mesher-comparison.md").write_text(report(data))


if __name__ == "__main__":
    main()
