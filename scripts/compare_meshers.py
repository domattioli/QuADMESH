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
import re
import signal
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import version
from pathlib import Path

import numpy as np
from mesh_measures import (
    choose,
    faults,
    kind_of,
    measure,
    orient,
    reference,
    sicn_stats,
    signed_areas,
    validity,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
THREADS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS")

#: (row name, worker, settings table, quadmesh environment, size search, takes triangles)
ROWS = [
    ("QuADMESH default", "quadmesh", "quadmesh", True, False, True),
    ("QuADMESH preserve_boundary", "quadmesh_preserve", "quadmesh", True, False, True),
    ("Gmsh Blossom, same triangles", "gmsh_same", "gmsh_blossom", False, False, True),
    ("Gmsh Blossom, own triangles", "gmsh_direct", "gmsh_blossom", False, True, False),
    ("Gmsh, algorithm 8, recombination 3 (all quads)", "gmsh_direct", "gmsh_all_quads",
     False, True, False),
    ("Gmsh Packing of Parallelograms", "gmsh_direct", "gmsh_packing", False, True, False),
    ("HOHQMesh", "hohqmesh", "hohqmesh", False, True, False),
    ("QuadriFlow", "quadriflow", "quadriflow", False, True, True),
]
INPUT_ROW = "input triangles"

#: (key, heading, format, better: max or min; None is not compared)
COLUMNS = [
    ("count", "elements / target", "s", None), ("triangles", "tris left", "d", min),
    ("sicn_min", "SICN min", ".3f", max), ("sicn_q05", "SICN 5%", ".3f", max),
    ("sicn_median", "SICN med", ".3f", max), ("sicn_below_02", "SICN<0.2 share", ".4f", min),
    ("angle_min", "angle min", ".1f", max), ("angle_max", "angle max", ".1f", min),
    ("jac_min", "SJ min", ".3f", max), ("jac_q05", "SJ 5%", ".3f", max),
    ("jac_median", "SJ med", ".3f", max), ("jac_below_02", "SJ<0.2", "d", min),
    ("jac_below_02_share", "SJ<0.2 share", ".4f", min),
    ("corners_lost", "corners lost", "d", min),
    ("outline_distance", "largest distance to the outline / diagonal", ".2e", min),
    ("lost_points", "input boundary points lost", "d", min),
    ("area_error", "area error", ".2e", min),
    ("valence4_pct", "valence 4 %", ".1f", max), ("not_convex", "not convex", "d", min),
    ("folded", "folded", "d", min), ("seconds", "seconds", ".3f", min),
    ("seconds_with_input", "with triangle input time", ".3f", None),
    ("status", "status", "s", None),
]
NO_VALID = "no size without a fault"


def coast_outline():
    """COAST and ISLAND from the test file, without importing it."""
    tree = ast.parse((ROOT / "tests/test_without_valence.py").read_text())
    values = {n.targets[0].id: n.value for n in tree.body
              if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
    return [ast.literal_eval(values[k]) for k in ("COAST", "ISLAND")]


def run_group(command, env, timeout):
    """``subprocess.run`` that kills the whole process group, grandchildren too."""
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, start_new_session=True) as process:
        try:
            out, err = process.communicate(timeout=timeout)
        except BaseException:
            os.killpg(process.pid, signal.SIGKILL)
            raise
    return subprocess.CompletedProcess(command, process.returncode, out, err)


class Runner:
    def __init__(self, cfg, args, tmp):
        self.cfg, self.args, self.tmp, self.n = cfg, args, Path(tmp), 0

    def __call__(self, tool, table, repo_env=False, arrays=None, builds=1, **meta):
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
        limit = builds * config["timeout_s"]
        try:
            run = run_group(
                [python, str(HERE / "compare_workers.py"), tool, str(job), str(out)], env, limit)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"timeout after {limit} s") from None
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
        # One warm-up call and up to ``repeats`` timed ones.
        return runner("admesh_input", "admesh", name=name, coast_rings=[coast, island],
                      builds=cfg["run"]["repeats"] + 1, h_max=cfg["admesh_sizes"][name])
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
    """Oriented input without unused points, and the local size at each point."""
    used = np.unique(elements[elements >= 0])
    new = np.full(len(points) + 1, -1)
    new[used] = np.arange(len(used))
    points, elements = points[used], orient(points, new[elements])[0]
    tris = elements[:, :3]
    edges = np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    edges = np.unique(np.sort(edges), axis=0)
    length = np.linalg.norm(points[edges[:, 0]] - points[edges[:, 1]], axis=1)
    size = (np.bincount(edges.ravel(), np.repeat(length, 2), len(points))
            / np.bincount(edges.ravel(), minlength=len(points)))
    return points, elements, size


def search(build, ref, target, cfg):
    """Choose the global size factor. ``build(factor)`` -> (points, elements, meta).

    Bisection on the element count, until a valid mesh is near enough. If there
    is none, sizes around the best one are tried too.
    """
    trials, errors, timeouts = [], [], 0

    def attempt(factor):
        nonlocal timeouts
        try:
            points, elements, meta = build(factor)
            count, valid = len(elements), validity(points, elements, ref)
        except Exception as exc:  # noqa: BLE001 - a size that the tool cannot mesh
            errors.append(f"factor {factor:.3f}: {exc}")
            timeouts += "timeout" in str(exc)
            return None, "timeout" in str(exc)
        trials.append((factor, count, valid, points, elements, meta))
        return count, False

    def best():
        return trials[choose([(t[1], t[2]) for t in trials], target)]

    def done():
        if not trials:
            return False
        _, count, valid = best()[:3]
        return valid and abs(count - target) <= cfg["count_tolerance"] * target

    low, high, factor = cfg["factor_min"], cfg["factor_max"], 1.0
    for _ in range(cfg["factor_steps"]):
        count, slow = attempt(factor)
        if done() or timeouts >= 3:
            break
        # Too many elements, or too slow: larger elements next.
        if slow or (count is not None and count >= target):
            low = factor
        else:
            high = factor
        factor = float(np.sqrt(low * high))
    if trials and not done():
        middle = best()[0]
        for step in np.linspace(-1, 1, cfg["scan_steps"]):
            if done() or timeouts >= 3:
                break
            near = middle * cfg["scan_factor"] ** step
            attempt(float(np.clip(near, cfg["factor_min"], cfg["factor_max"])))
    if not trials:
        raise RuntimeError("; ".join(errors[:3]) or "no elements at any size")
    return best()


def run_row(runner, cfg, tool, table, repo_env, searched, arrays, ref, target, meta):
    """One mesher on one mesh: (points, elements, seconds, note)."""
    repeats = cfg["run"]["repeats"]
    if not searched:  # one process that repeats, so that first-call costs drop out
        points, elements, out = runner(tool, table, repo_env, arrays, builds=repeats, **meta)
        return points, elements, out["seconds"], out["note"]

    def build(factor):
        return runner(tool, table, repo_env, arrays, factor=factor,
                      **{**meta, "one_build": True})

    factor, _, _, points, elements, out = search(build, ref, target, cfg["run"])
    seconds = float(np.median([build(factor)[2]["seconds"] for _ in range(repeats)]))
    return points, elements, seconds, {"factor": factor, **out["note"]}


def score(runner, points, elements, ref, target, triangles=False):
    """Measures of one mesh. A failing measure says so; it is not the tool's failure."""
    try:
        result = measure(points, elements, ref, triangles)
        found = faults(points, elements, ref)
        oriented = orient(points, elements)[0]
        meta = runner("sicn", None, arrays={"points": points, "elements": oriented})[2]
        rated = kind_of(oriented, triangles)
        result.update(sicn_stats(np.array(meta["note"]["quality"])[rated],
                                 signed_areas(points, oriented)[rated]))
    except Exception as exc:  # noqa: BLE001
        return {"status": "not measured", "reason": str(exc)}
    result["status"] = ", ".join(found) or "ok"
    count = f"{result['elements']}"
    if target:
        mark = " (over 10 % off)" if abs(result["elements"] - target) > 0.1 * target else ""
        count += f" / {target:g}{mark}"
    result["count"] = count
    return result


def compare(name, runner, cfg):
    """One mesh. No failure here or in one of its rows stops the run."""
    try:
        points, elements, made = make_input(name, runner, cfg)
        points, elements, size = prepare(points, elements)
        ref = reference(points, elements, cfg["run"]["point_tolerance"],
                        cfg["run"]["corner_tolerance"])
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "reason": f"input: {exc}"}
    admesh_seconds = made["seconds"] if name in cfg["meshes"]["admesh"] else None
    arrays = {"points": points, "elements": elements, "size": size}
    target = len(elements) / 2
    result = {"status": "ok", "input_note": made["note"], "admesh_seconds": admesh_seconds,
              "boundary_points": len(ref["wanted"]), "corners": len(ref["corners"]),
              "input": {INPUT_ROW: score(runner, points, elements, ref, None, triangles=True)},
              "table1": {}, "table2": {}}
    result["input"][INPUT_ROW]["seconds"] = admesh_seconds
    meta = {"name": name, "corner_rings": [r.tolist() for r in ref["corner_rings"]]}
    for row, tool, table, repo_env, searched, takes_triangles in ROWS:
        print(f"{name}: {row}", flush=True)
        try:
            out_points, out_elements, seconds, note = run_row(
                runner, cfg, tool, table, repo_env, searched, arrays, ref, target, meta)
        except Exception as exc:  # noqa: BLE001
            failed = {"status": "failed", "reason": str(exc)}
            result["table1"][row] = result["table2"][row] = failed
            continue
        first = score(runner, out_points, out_elements, ref, target)
        if searched and first["status"] not in ("ok", "not measured"):
            note = {**note, "search": NO_VALID}
        first.update(seconds=seconds, note=note)
        if takes_triangles and admesh_seconds is not None:
            first["seconds_with_input"] = seconds + admesh_seconds
        result["table1"][row] = first
        try:
            moved, same, out = runner("optimize", "optimizer", arrays={
                "points": out_points, "elements": out_elements})
            second = score(runner, moved, same, ref, target)
            second.update(seconds=out["seconds"], note=out["note"])
        except Exception as exc:  # noqa: BLE001
            second = {"status": "failed", "reason": f"optimizer: {exc}"}
        result["table2"][row] = second
    return result


def cell(value, fmt):
    return "-" if value is None else format(value, fmt)


def markdown_table(rows):
    lines = ["| mesher | " + " | ".join(c[1] for c in COLUMNS) + " |",
             "|---" * (len(COLUMNS) + 1) + "|"]
    for name, row in rows.items():
        values = [cell(row.get(k), f) for k, _, f, _ in COLUMNS]
        lines.append(f"| {name} | " + " | ".join(values) + " |")
    return lines


def not_best(table):
    """Measures where a QuADMESH row is not the best quad mesh of the table."""
    out = []
    quads = {k: v for k, v in table.items() if "folded" in v}
    for row in ("QuADMESH default", "QuADMESH preserve_boundary"):
        if row not in quads:
            out.append(f"{row}: {table[row]['status']}.")
            continue
        behind = []
        for key, heading, fmt, best in COLUMNS:
            values = [v[key] for v in quads.values() if v.get(key) is not None]
            mine = quads[row].get(key)
            if best and mine is not None and format(best(values), fmt) != format(mine, fmt):
                behind.append(heading)
        out.append(f"{row} is not the best in: {', '.join(behind) or 'no measure'}.")
    return out


HOW_TO_READ = """\
Elements:

- SICN: Gmsh minSICN, negative for a folded element. SJ: signed smallest corner sine.
  For a non-convex quad (only QuadriFlow rows) the sign of SICN holds, but its size
  depends on the node order. Use SJ there.
- SICN, SJ and angles rate the quads only. Triangles left are counted apart.
- The input triangles have their own table. Their scales differ from quad scales
  (an ideal triangle has SJ 0.866). Do not rank across them.
- Corners: ends of the straight sides of the input outline.
- Input boundary points lost: matters only when boundary nodes are fixed, for example
  by a neighbour mesh or forcing data.
- Status: `corners lost`, `folded`, or `overlap` (an edge used twice in one direction,
  or element areas that do not add up to the area inside the mesh's own boundary).
  A row can have more than one.
- The sentences under each table compare all measured quad rows, also rows with a fault.
- The optimizer can make a mesh worse. In the notes, `not_improved` counts elements,
  triangles included, whose smallest corner sine did not rise. `worse` is the part of
  them where it fell.

Element counts:

- QuADMESH and `Gmsh Blossom, same triangles` get one run and no count search.
- The other rows search one size factor for input triangles / 2 elements. They get
  several tries and the first size without a fault within 10 % is kept. Failed tries are
  not listed. If there is no size without a fault, the note says so.
- Gmsh and HOHQMesh take the local size from the input triangles, so they are not free
  of that input either. QuadriFlow gets no size field, only a face count.
- Every input point where the outline bends is a corner. This rule, the split of each
  side by the all-quad modes, and the size factor limit of 4 keep some searched rows
  more than 10 % above the target. Some would come nearer with a larger factor. Do not
  read those counts as a limit of the tool.
- Counts differ up to about four times on `annulus` and `donut`. Quality is not
  comparable at equal size there.

Time:

- Seconds: median of 3, one thread, no process start or import. Each includes the
  tool's own data loading; HOHQMesh also file input and output. The size search is not
  included. Repeat runs differed by up to about 1.7 times. Small differences mean nothing.
- QuADMESH needs a triangle mesh first. `with triangle input time` adds the ADMESH time
  for rows that need triangles.
- On `coast_island` and `east_coast_us` the domain is a slow Python distance function of
  this benchmark. It takes about 80 % and over 99 % of the ADMESH time there. Do not use
  those times to judge ADMESH or the rows that need triangles.
- Table 2 seconds: the optimizer only, timed once.

Limits of the comparison:

- 4 of the 10 meshes are examples of CHILmesh, a dependency of QuADMESH, and
  `coast_island` comes from the tests of QuADMESH. The outline of `east_coast_us` is a
  thinned example of HOHQMesh.
- `structured` is an easy case: QuADMESH only merges halves back into the original
  rectangles.
- Gmsh and HOHQMesh get curved outlines as short straight lines, not as their native
  curves, and must keep every bend. That is a handicap on `annulus`, `donut`,
  `unit_disk` and `admesh_annulus`.
- The default mode of QuADMESH may delete boundary vertices. It loses corners on those
  four meshes and at the cut corners of `block_o`.
- QuadriFlow remeshes 3D surfaces and does not promise to keep outline corners. No size
  was without a fault on any mesh. It is outside its intended use here; its rows show
  that, not its quality. It was used through the third-party wrapper pyQuadriFlow.

## History of the method

- A second reader found fairness faults, corrected before any full run: the Gmsh node
  moves were off, the element count search accepted broken meshes, every outline point
  was forced on Gmsh, and SICN had no sign for folded elements.
- Settings and measures were committed before the full run and not changed after it.
  This text was corrected after a second reading of the results; no number changed.
- Trials used `unit_disk`, `notched_rectangle` and `donut`. The input size of `l_shape`
  was also adjusted before the full run, to get an even triangle count.
- ADMESH is the PyPI package `admesh2d`. The first full run used version 1.2.0. This is
  the second one, with 1.3.0 and the same settings. The six ADMESH inputs keep their
  number of triangles, but some vertices moved. Rows on the four CHILmesh examples did
  not change, except for the times."""


def report(data):
    lines = ["# Mesher comparison (preliminary)", "",
             "A more rigorous method is planned for a later release.", "", "Generated by `scripts/compare_meshers.py`. Do not edit.",
             "", "## Machine and versions", ""]
    lines += [f"- {k}: {v}" for k, v in data["machine"].items()]
    lines += ["", "## Settings", "", "```toml", data["settings"].rstrip(), "```", "",
              "## How to read", "", HOW_TO_READ]
    for name, mesh in data["meshes"].items():
        lines += ["", f"## {name}", ""]
        if mesh["status"] != "ok":
            lines.append(f"Failed: {mesh['reason']}")
            continue
        admesh = cell(mesh["admesh_seconds"], ".3f")
        lines.append(f"Input boundary points: {mesh['boundary_points']}. Corners: "
                     f"{mesh['corners']}. ADMESH seconds: {admesh}. "
                     f"Input note: {mesh['input_note']}.")
        lines += ["", "### Input triangles", ""] + markdown_table(mesh["input"])
        for key, title in (("table1", "Table 1: own smoothing"),
                           ("table2", "Table 2: after the same Gmsh optimizer")):
            lines += ["", f"### {title}", ""] + markdown_table(mesh[key]) + [""]
            lines += not_best(mesh[key])
        lines += ["", "### Notes", ""]
        for row, r in mesh["table1"].items():
            text = r.get("reason") or r.get("note")
            if text:
                lines.append(f"- {row}: {text}")
            after = mesh["table2"].get(row)
            if after:
                lines.append(f"- {row}, optimizer: {after.get('reason') or after.get('note')}")
    return "\n".join(lines) + "\n"


def scrub(text):
    """Result files hold no paths of the machine that made them."""
    return re.sub(r"/(tmp|home|root|usr|var)/[^\s\"'\\:,)]*", "<path>", text)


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
            (args.out / "mesher-comparison.json").write_text(
                scrub(json.dumps(data, indent=1)) + "\n")
            (args.out / "mesher-comparison.md").write_text(scrub(report(data)))


if __name__ == "__main__":
    main()
