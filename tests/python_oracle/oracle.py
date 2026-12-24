"""Expected output of the Python layer sweep, the reference for the C++ port.

The files in ``cases/`` hold small triangle meshes and what ``tri2quad`` makes
of them with ``convex_quads=False``, element by element. Two tests read them:
``tests/test_python_oracle.py`` checks that Python still gives this output, and
``cpp/tests/test_python_oracle.cpp`` checks that C++ gives it too. A change of
the Python sweep therefore fails here first and names the stage that the C++
port has to follow.

    python tests/python_oracle/oracle.py write
        Recompute the expected output of every case from its stored input.
    python tests/python_oracle/oracle.py new NAME SEED [CELLS]
        Store a new random input under NAME, with its expected output.
    python tests/python_oracle/oracle.py compare BUILD_DIR [--rand N] [MESH.14 ...]
        Convert meshes with Python and with the C++ programs in BUILD_DIR and
        report every difference. Without a mesh or --rand it takes the meshes
        bundled with CHILmesh.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from importlib import resources
from pathlib import Path

import numpy as np
from chilmesh import CHILmesh

from quadmesh._rows import row_vertices
from quadmesh.tri2quad import tri2quad_routine

CASE_DIR = Path(__file__).resolve().parent / "cases"

#: Stage name -> keywords of ``tri2quad_routine``. The convexity re-cut is off
#: in every stage because the C++ port does not have it. The stages whose name
#: starts with "flat" get a mesh without skeleton layers. Only there do the
#: global matcher and the passes for boundary triangles have work to do: the
#: layer sweep closes every triangle itself.
STAGES: dict[str, dict] = {
    "match": {"remove_boundary_tris": False},
    "core": {},
    "refuse": {"refuse_boundary_merge": True},
    "no_edge_removal": {"can_remove_edges": False},
    "flat_match": {"remove_boundary_tris": False, "point_insert": False},
    "flat_core": {},
    "flat_squeeze": {"minimize_boundary_change": False},
}

#: Stage name -> options of the C++ command line tool. "match" goes through
#: ``dump_driver``. The programs cannot run the "flat" stages, see ``cases/``.
CLI_FLAGS: dict[str, list[str]] = {
    "core": [],
    "refuse": ["--refuse-boundary-merge"],
    "no_edge_removal": ["--no-remove-edges"],
}

#: Largest coordinate difference that counts as equal. The meshes have size 1.
POINT_TOL = 1e-9


def convert(points: np.ndarray, triangles: np.ndarray, stage: str) -> tuple[np.ndarray, list[list[int]]]:
    """Points (n, 2) and element rows of ``tri2quad`` for one stage. A quad row
    has four vertices and a triangle row three."""
    pts = np.c_[np.asarray(points, float)[:, :2], np.zeros(len(points))]
    mesh = CHILmesh(np.array(triangles, dtype=int), pts, grid_name="oracle",
                    compute_layers=not stage.startswith("flat"))
    return result(tri2quad_routine(mesh, convex_quads=False, **STAGES[stage]))


def result(mesh: CHILmesh) -> tuple[np.ndarray, list[list[int]]]:
    """Points and unpadded element rows of a mesh."""
    return np.asarray(mesh.points, float)[:, :2], [list(row_vertices(r)) for r in mesh.connectivity_list]


def difference(got: tuple, want: tuple) -> str:
    """First difference between two ``(points, rows)`` results, "" when equal."""
    (p, e), (q, f) = got, want
    if len(e) != len(f) or len(p) != len(q):
        return f"{len(e)} elements and {len(p)} points, expected {len(f)} and {len(q)}"
    for i, (a, b) in enumerate(zip(e, f, strict=True)):
        if list(a) != list(b):
            n = sum(list(x) != list(y) for x, y in zip(e, f, strict=True))
            return f"element {i} is {list(a)}, expected {list(b)} ({n} of {len(e)} elements differ)"
    d = float(np.abs(np.asarray(p) - np.asarray(q)).max()) if len(p) else 0.0
    return f"a point is off by {d:.3g}" if d > POINT_TOL else ""


# -- random meshes -------------------------------------------------------------

def random_mesh(seed: int, cells: int | None = None, grid: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Random triangle mesh of a unit square, L shape, thin channel or square
    ring (``seed % 4``). ``cells`` is the number of steps along a side. With
    ``grid`` every coordinate is a multiple of ``1 / grid``."""
    from scipy.spatial import Delaunay

    rng = np.random.default_rng(seed)
    k = int(cells or rng.integers(4, 14))
    kind = seed % 4
    ny = max(2, k // 3) if kind == 2 else k
    x, y = np.meshgrid(np.arange(k + 1) / k, np.arange(ny + 1) / k, indexing="ij")
    lattice = np.c_[x.ravel(), y.ravel()]
    lo, hi = (k // 2) / k, 1.0
    if kind == 3:
        lo, hi = (k // 3) / k, (k - k // 3) / k

    def in_hole(p: np.ndarray, margin: float) -> np.ndarray:
        """Points inside the part cut out of the square, shrunk by ``margin``."""
        if kind not in (1, 3):
            return np.zeros(len(p), dtype=bool)
        return np.all((p > lo + margin) & (p < hi + (1.0 if kind == 1 else -margin)), axis=1)

    pts = lattice[~in_hole(lattice, 1e-9)]
    on_x = np.isin(pts[:, 0], (0.0, 1.0))  # on a vertical side: free along y only
    on_y = np.isin(pts[:, 1], (0.0, ny / k))
    if kind in (1, 3):
        in_box = np.all((pts >= lo) & (pts <= hi), axis=1)
        on_x |= in_box & np.isin(pts[:, 0], (lo, hi))
        on_y |= in_box & np.isin(pts[:, 1], (lo, hi))
    keep = on_x | on_y | (rng.random(len(pts)) > 0.15)  # leave a few inner points out
    pts, fixed = pts[keep], np.c_[on_x, on_y][keep]
    pts = pts + np.where(fixed, 0.0, rng.uniform(-0.38, 0.38, pts.shape) / k)
    if grid:
        pts = np.round(pts * grid) / grid
    tri = Delaunay(pts).simplices
    a, b, c = pts[tri[:, 0]], pts[tri[:, 1]], pts[tri[:, 2]]
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    tri = np.where((area < 0)[:, None], tri[:, ::-1], tri)
    tri = tri[(np.abs(area) > 1e-9) & ~in_hole((a + b + c) / 3, 0.0)]
    used = np.unique(tri)
    return pts[used], np.searchsorted(used, tri)


# -- stored cases --------------------------------------------------------------

def case_paths() -> list[Path]:
    """All stored cases."""
    return sorted(CASE_DIR.glob("*.json"))


def load_case(path: Path) -> dict:
    """One stored case as plain lists."""
    return json.loads(path.read_text(encoding="utf-8"))


def expected(case: dict, stage: str) -> tuple[np.ndarray, list[list[int]]]:
    """Stored result of one stage."""
    s = case["stages"][stage]
    return np.array(s["points"], float).reshape(-1, 2), s["elements"]


def save_case(name: str, points, triangles) -> Path:
    """Compute every stage of an input and write the case file. Each list of the
    file is on one line, so a changed stage shows up as a short diff."""
    points = np.asarray(points, float)[:, :2]
    out = [f'{{"name": {json.dumps(name)},',
           f'"points": {json.dumps(points.tolist())},',
           f'"triangles": {json.dumps(np.asarray(triangles, int).tolist())},',
           '"stages": {']
    for i, stage in enumerate(STAGES):
        p, e = convert(points, triangles, stage)
        out.append(f'"{stage}": {{"elements": {json.dumps(e)},')
        out.append(f'"points": {json.dumps(p.tolist())}}}' + ("," if i + 1 < len(STAGES) else ""))
    out.append("}}")
    path = CASE_DIR / f"{name}.json"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path


def unstable_stages(points, triangles, trials: int = 8) -> list[str]:
    """Stages whose elements or points jump when every coordinate moves by a
    relative 1e-13. Such a result hangs on a tie that another platform can break
    the other way, so it cannot be a stored case."""
    rng = np.random.default_rng(0)
    points = np.asarray(points, float)[:, :2]
    bad = []
    for stage in STAGES:
        want = convert(points, triangles, stage)
        moved = (points * (1 + 1e-13 * rng.uniform(-1, 1, points.shape)) for _ in range(trials))
        if any(difference(convert(p, triangles, stage), want) for p in moved):
            bad.append(stage)
    return bad


# -- live comparison with the C++ programs --------------------------------------

def read_fort14(path: Path) -> tuple[np.ndarray, list[list[int]]]:
    """Points and element rows of a ``.14`` file, without CHILmesh: its
    constructor can change the start vertex and the direction of a row."""
    lines = path.read_text(encoding="utf-8").splitlines()
    ne, nv = (int(v) for v in lines[1].split()[:2])
    pts = np.array([[float(v) for v in s.split()[1:3]] for s in lines[2:2 + nv]]).reshape(-1, 2)
    rows = [[int(v) - 1 for v in s.split()[2:2 + int(s.split()[1])]] for s in lines[2 + nv:2 + nv + ne]]
    return pts, rows


def run_cpp(build: Path, mesh: Path, stage: str, work: Path) -> tuple[np.ndarray, list[list[int]]]:
    """Result of the C++ port for one ``.14`` file."""
    if stage == "match":
        cmd = [build / "dump_driver", "--in", mesh.parent, "--out", work, "--mesh", mesh.stem, "--stage", "match"]
        out = work / f"{mesh.stem}.match.14"
    else:
        out = work / f"{mesh.stem}.{stage}.out.14"
        cmd = [build / "quadmesh", mesh, "-o", out, "--no-post-process", *CLI_FLAGS[stage]]
    done = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, check=False)
    if done.returncode:
        raise RuntimeError(f"{cmd[0].name} exit {done.returncode}: {done.stderr.strip()[-400:]}")
    return read_fort14(out)


def compare(build: Path, meshes: list[Path], rand: int) -> int:
    """Convert every mesh both ways, print the differences and a summary per
    stage. Returns the number of differences."""
    total = 0
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        inputs: list[Path] = []
        if not meshes and not rand:
            data = resources.files("chilmesh").joinpath("data")
            meshes = sorted(Path(str(f)) for f in data.iterdir() if f.name.endswith(".14"))
        for i, src in enumerate(meshes):
            inputs.append(work / f"{i}_{src.name.split('.')[0]}.14")
            inputs[-1].write_bytes(src.read_bytes())
        for seed in range(rand):
            p, t = random_mesh(seed)
            inputs.append(work / f"rand{seed}.14")
            CHILmesh(t, np.c_[p, np.zeros(len(p))], grid_name="r").write_to_fort14(str(inputs[-1]))
        same = dict.fromkeys(("match", *CLI_FLAGS), 0)
        for path in inputs:
            mesh = CHILmesh.read_from_fort14(path)
            if any(len(row_vertices(r)) != 3 for r in mesh.connectivity_list):
                print(f"{path.stem}: not a triangle mesh, left out")
                continue
            for stage in same:
                want = result(tri2quad_routine(mesh, convex_quads=False, **STAGES[stage]))
                try:
                    diff = difference(run_cpp(build, path, stage, work), want)
                except RuntimeError as err:
                    diff = str(err)
                same[stage] += not diff
                if diff:
                    total += 1
                    print(f"{path.stem} {stage}: {diff}")
        for stage, n in same.items():
            print(f"{stage}: {n} of {len(inputs)} meshes identical")
    return total


def main(argv: list[str] | None = None) -> int:
    """Command line entry, see the module text."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("write")
    new = sub.add_parser("new")
    new.add_argument("name")
    new.add_argument("seed", type=int)
    new.add_argument("cells", type=int, nargs="?")
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("build", type=Path)
    cmp_.add_argument("meshes", type=Path, nargs="*")
    cmp_.add_argument("--rand", type=int, default=0)
    a = ap.parse_args(argv)
    if a.cmd == "write":
        for path in case_paths():
            case = load_case(path)
            print(save_case(case["name"], case["points"], case["triangles"]).name)
        return 0
    if a.cmd == "new":
        p, t = random_mesh(a.seed, a.cells, grid=256)
        bad = unstable_stages(p, t)
        if bad:
            print(f"seed {a.seed}: the result hangs on a tie in {', '.join(bad)}; take another seed")
            return 1
        print(save_case(a.name, p, t))
        return 0
    return 1 if compare(a.build, a.meshes, a.rand) else 0


if __name__ == "__main__":
    sys.exit(main())
