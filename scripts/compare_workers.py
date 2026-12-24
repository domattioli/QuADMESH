"""One meshing tool per process: ``python compare_workers.py TOOL job.npz out.npz``.

``quadmesh*`` and ``bundled`` run in the quadmesh environment, the others in the
environment of the external tools. Only meshing is inside the timers.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np


def pad(rows):
    """Element rows of any width as (n, 4) with -1 for triangles."""
    out = []
    for row in rows:
        v = list(dict.fromkeys(int(i) for i in row if i >= 0))
        out.append(v + [-1] * (4 - len(v)))
    return np.array(out, dtype=int).reshape(-1, 4)


def timed(call, repeats):
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        result = call()
        times.append(time.perf_counter() - start)
    return result, float(np.median(times))


# ── quadmesh environment ─────────────────────────────────────────────────────

def bundled(job, cfg):
    from chilmesh import examples

    mesh = getattr(examples, job["name"])()
    elements = pad(mesh.connectivity_list)
    if (elements[:, 3] >= 0).any():
        raise ValueError("bundled mesh is not all triangles")
    return np.asarray(mesh.points)[:, :2], elements, 0.0, {}


def quadmesh(job, cfg, preserve=False):
    from chilmesh import CHILmesh

    from quadmesh.pipeline import run_pipeline

    points = np.c_[job["points"], np.zeros(len(job["points"]))]

    def call():
        mesh = CHILmesh(job["elements"][:, :3].copy(), points.copy())
        return run_pipeline(mesh, method=cfg["method"], preserve_boundary=preserve)

    out, seconds = timed(call, cfg["repeats"])
    return np.asarray(out.points)[:, :2], pad(out.connectivity_list), seconds, {}


def quadmesh_preserve(job, cfg):
    return quadmesh(job, cfg, preserve=True)


# ── external tools ───────────────────────────────────────────────────────────

def gmsh_start():
    import gmsh

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.logger.start()
    return gmsh


def gmsh_note(gmsh):
    found = [s for s in gmsh.logger.get() if s.startswith(("Warning", "Error"))]
    return {"gmsh": list(dict.fromkeys(found))[:5]} if found else {}


def gmsh_discrete(gmsh, points, elements):
    """Load a mesh as one discrete surface with its boundary as one discrete curve."""
    from mesh_measures import boundary_edges

    gmsh.clear()
    curve = gmsh.model.addDiscreteEntity(1)
    surface = gmsh.model.addDiscreteEntity(2, -1, [curve])
    edges = boundary_edges(elements)
    on_edge = np.unique(edges)
    for dim, tag, ids in ((1, curve, on_edge),
                          (2, surface, np.setdiff1d(np.arange(len(points)), on_edge))):
        xyz = np.c_[points[ids], np.zeros(len(ids))]
        gmsh.model.mesh.addNodes(dim, tag, (ids + 1).tolist(), xyz.ravel().tolist())
    gmsh.model.mesh.addElementsByType(curve, 1, [], (edges + 1).ravel().tolist())
    tri = elements[:, 3] < 0
    for kind, rows in ((2, elements[tri, :3]), (3, elements[~tri])):
        if len(rows):
            gmsh.model.mesh.addElementsByType(surface, kind, [], (rows + 1).ravel().tolist())
    return surface


def gmsh_geometry(gmsh, points, elements):
    """Load a mesh on a plane surface bounded by its own boundary edges.

    Gmsh's optimizers need this: they do nothing on a discrete surface.
    """
    from mesh_measures import rings

    gmsh.clear()
    loops, sides, point = [], [], {}
    for ring in rings(elements):
        for i in ring:
            if i not in point:
                point[i] = gmsh.model.geo.addPoint(*points[i], 0)
        lines = []
        for a, b in zip(ring, ring[1:] + ring[:1]):
            lines.append(gmsh.model.geo.addLine(point[a], point[b]))
            sides.append((lines[-1], a, b))
        loops.append(gmsh.model.geo.addCurveLoop(lines))
    surface = gmsh.model.geo.addPlaneSurface(loops)
    gmsh.model.geo.synchronize()
    for i, tag in point.items():
        gmsh.model.mesh.addNodes(0, tag, [i + 1], [*points[i], 0])
    for line, a, b in sides:
        gmsh.model.mesh.addElementsByType(line, 1, [], [a + 1, b + 1])
    rest = np.setdiff1d(np.unique(elements[elements >= 0]), list(point))
    gmsh.model.mesh.addNodes(2, surface, (rest + 1).tolist(),
                             np.c_[points[rest], np.zeros(len(rest))].ravel().tolist())
    tri = elements[:, 3] < 0
    for kind, rows in ((2, elements[tri, :3]), (3, elements[~tri])):
        if len(rows):
            gmsh.model.mesh.addElementsByType(surface, kind, [], (rows + 1).ravel().tolist())


def gmsh_read(gmsh):
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    points = xyz.reshape(-1, 3)[np.argsort(tags), :2]
    index = np.zeros(int(tags.max()) + 1, dtype=int)
    index[np.sort(tags)] = np.arange(len(tags))
    rows = []
    for kind, _, nodes in zip(*gmsh.model.mesh.getElements(2)):
        rows += index[nodes.astype(int)].reshape(-1, {2: 3, 3: 4}[int(kind)]).tolist()
    elements = pad(rows)
    used = np.unique(elements[elements >= 0])
    new = np.full(len(points) + 1, -1)
    new[used] = np.arange(len(used))
    return points[used], new[elements]


def gmsh_same(job, cfg):
    """Blossom on the very triangles that QuADMESH gets."""
    gmsh = gmsh_start()
    gmsh.option.setNumber("Mesh.RecombinationAlgorithm", cfg["recombination"])
    gmsh.option.setNumber("Mesh.RecombineAll", 1)

    def call():
        gmsh_geometry(gmsh, job["points"], job["elements"])
        gmsh.model.mesh.recombine()

    _, seconds = timed(call, cfg["repeats"])
    return *gmsh_read(gmsh), seconds, gmsh_note(gmsh)


def gmsh_direct(job, cfg):
    """Gmsh meshes the outline itself, at one size factor; size from the input triangles."""
    gmsh = gmsh_start()
    points, tris, h, factor = job["points"], job["elements"][:, :3], job["size"], job["factor"]
    loops = []
    for ring in job["corner_rings"]:
        tags = [gmsh.model.geo.addPoint(*p, 0) for p in ring]
        lines = [gmsh.model.geo.addLine(a, b) for a, b in zip(tags, tags[1:] + tags[:1])]
        loops.append(gmsh.model.geo.addCurveLoop(lines))
    gmsh.model.geo.addPlaneSurface(loops)
    gmsh.model.geo.synchronize()
    data = []
    for t in tris:
        data += [*points[t, 0], *points[t, 1], 0, 0, 0, *(factor * h[t])]
    view = gmsh.view.add("size")
    gmsh.view.addListData(view, "ST", len(tris), data)
    field = gmsh.model.mesh.field.add("PostView")
    gmsh.model.mesh.field.setNumber(field, "ViewTag", view)
    gmsh.model.mesh.field.setAsBackgroundMesh(field)
    for option, value in (("Mesh.MeshSizeExtendFromBoundary", 0),
                          ("Mesh.MeshSizeFromPoints", 0),
                          ("Mesh.MeshSizeFromCurvature", 0),
                          ("Mesh.Algorithm", cfg["algorithm"]),
                          ("Mesh.RecombineAll", 1),
                          ("Mesh.RecombinationAlgorithm", cfg["recombination"])):
        gmsh.option.setNumber(option, value)
    _, seconds = timed(lambda: gmsh.model.mesh.generate(2), 1)
    return *gmsh_read(gmsh), seconds, gmsh_note(gmsh)


def read_ism(path):
    lines = [s.split() for s in path.read_text().splitlines() if s.strip()]
    n_nodes, n_elems, order = map(int, lines[0])
    points = np.array(lines[1:1 + n_nodes], float)[:, :2]
    rows, at = [], 1 + n_nodes
    for _ in range(n_elems):
        rows.append([int(i) - 1 for i in lines[at]])
        curved = sum(map(int, lines[at + 1]))
        at += 3 + curved * (order + 1)
    return points, pad(rows)


def hohqmesh(job, cfg):
    home = Path(job["hohqmesh_dir"])
    points, tris, h = job["points"], job["elements"][:, :3], job["size"]
    factor = job["factor"]
    centroids, local = points[tris].mean(1), h[tris].mean(1)
    typical = float(np.quantile(local, cfg["background_quantile"]))
    centres = []
    for i in np.argsort(local):
        if local[i] >= cfg["refine_below"] * typical or len(centres) >= cfg["max_centres"]:
            break
        gap = cfg["centre_spacing"] * local[i]
        if all(np.hypot(*(centroids[i] - centroids[j])) >= gap for j in centres):
            centres.append(i)

    def xyz(p):
        return f"[{p[0]:.17g},{p[1]:.17g},0.0]"

    def block(name, body):
        return f"\\begin{{{name}}}\n{body}\\end{{{name}}}\n"

    def chain(k, corner):
        x, y = corner[:, 0], corner[:, 1]
        if (x * np.roll(y, -1) - y * np.roll(x, -1)).sum() < 0:
            corner = corner[::-1]  # HOHQMesh wants counter-clockwise chains
        return "".join(
            block("END_POINTS_LINE", f"name = s{k}_{i}\nxStart = {xyz(a)}\nxEnd = {xyz(b)}\n")
            for i, (a, b) in enumerate(zip(corner, np.roll(corner, -1, 0))))

    # The outer ring is the one with the largest box.
    rings = sorted(job["corner_rings"], key=lambda r: -np.prod(np.ptp(r, axis=0)))
    model = block("OUTER_BOUNDARY", chain(0, rings[0]))
    if len(rings) > 1:
        model += block("INNER_BOUNDARIES", "".join(
            block("CHAIN", f"name = hole{k}\n" + chain(k, r))
            for k, r in enumerate(rings[1:], 1)))

    with tempfile.TemporaryDirectory() as tmp:
        size = factor * typical
        control = block("RUN_PARAMETERS", (
            "mesh file name = out.mesh\nplot file name = none\nstats file name = none\n"
            "mesh file format = ISM\npolynomial order = 1\nplot file format = skeleton\n"))
        control += block("BACKGROUND_GRID",
                         f"background grid size = [{size:.17g},{size:.17g},0.0]\n")
        control += block("SPRING_SMOOTHER", (
            f"smoothing = ON\nsmoothing type = {cfg['smoother']}\n"
            f"number of iterations = {cfg['smoother_iterations']}\n"))
        if centres:
            control += block("REFINEMENT_REGIONS", "".join(block("REFINEMENT_CENTER", (
                f"type = smooth\nx0 = {xyz(centroids[i])}\nh = {factor * local[i]:.17g}\n"
                f"w = {cfg['centre_width'] * local[i]:.17g}\n")) for i in centres))
        text = block("CONTROL_INPUT", control) + block("MODEL", model) + "\\end{FILE}\n"
        Path(tmp, "job.control").write_text(text)

        def call(*args):
            # Same process group as this worker, so a timeout kills HOHQMesh too.
            return timed(lambda: subprocess.run(
                [str(home / "HOHQMesh"), *args], check=False, cwd=tmp,
                capture_output=True, text=True), 1)

        run, seconds = call("-f", "job.control", "-path", tmp)
        mesh = Path(tmp, "out.mesh")
        if run.returncode or not mesh.exists():
            tail = " | ".join((run.stdout + run.stderr).split("\n")[-12:])
            raise RuntimeError(f"exit {run.returncode}: {tail.strip()[:600]}")
        _, start = call("-version")
        note = {"refinement_centres": len(centres)}
        return *read_ism(mesh), max(seconds - start, 0.0), note


def quadriflow(job, cfg):
    from pyQuadriFlow.pyQuadriFlow import pyquadriflow

    tris = job["elements"][:, :3]
    xyz = np.c_[job["points"], np.zeros(len(job["points"]))]
    # A larger factor means larger elements, so fewer faces are requested.
    faces = max(round(len(tris) / 2 / job["factor"]**2), 4)
    out, seconds = timed(lambda: pyquadriflow(
        faces, cfg["seed"], xyz.tolist(), tris.tolist(), cfg["preserve_sharp"],
        cfg["preserve_boundary"], cfg["adaptive_scale"], cfg["aggressive_sat"],
        cfg["minimum_cost_flow"]), 1)
    points = np.array(out["vertices"], float)[:, :2]
    return points, pad(out["faces"]), seconds, {}


# ── ADMESH input and the shared optimizer ────────────────────────────────────

def inside(q, rings):
    """Even-odd rule over all rings, and the distance to them."""
    odd = np.zeros(len(q), bool)
    gap = np.full(len(q), np.inf)
    for ring in rings:
        for a, b in zip(ring, np.roll(ring, -1, 0)):
            crosses = (a[1] > q[:, 1]) != (b[1] > q[:, 1])
            with np.errstate(divide="ignore", invalid="ignore"):
                x = a[0] + (q[:, 1] - a[1]) / (b[1] - a[1]) * (b[0] - a[0])
            odd ^= crosses & (q[:, 0] < x)
            d = b - a
            t = np.clip((q - a) @ d / max(d @ d, 1e-300), 0, 1)
            gap = np.minimum(gap, np.linalg.norm(q - a - t[:, None] * d, axis=1))
    return odd, gap


def east_coast(home):
    """Outline of HOHQMesh's EastCoastUS example, read from the tool's folder (MIT)."""
    lines = (Path(home) / "Examples/2D/EastCoastUS/coastline.txt").read_text().split("\n")
    coast = np.array([s.split()[1:3] for s in lines[1:int(lines[0]) + 1]], float)
    return np.vstack([coast, [(-65.0, 28.0), (-65.0, 40.0)]])


def admesh_input(job, cfg):
    import admesh
    from admesh import domains

    name, h = job["name"], job["h_max"]
    extra = {"seed": cfg["seed"]}
    if name in ("coast_island", "east_coast_us"):
        if name == "coast_island":
            rings = job["coast_rings"]
            extra_fixed = {"pfix": np.vstack(rings)}
        else:
            rings = [east_coast(job["hohqmesh_dir"])]
            extra["simplify"] = cfg["east_coast_simplify"]
            extra_fixed = {}

        def sdf(q):
            odd, gap = inside(np.atleast_2d(q), rings)
            return np.where(odd, -gap, gap)

        low, high = rings[0].min(0), rings[0].max(0)
        domain = admesh.Domain(sdf=sdf, bbox=(*low, *high), pts=rings[0],
                               holes=tuple(rings[1:]), **extra_fixed)
    else:
        domain = {"unit_disk": domains.UNIT_DISK, "l_shape": domains.L_SHAPE,
                  "notched_rectangle": domains.NOTCHED_RECTANGLE,
                  "admesh_annulus": domains.ANNULUS}[name]

    def call():
        return admesh.triangulate(domain, h_max=h, **extra)

    call()  # compiles numba code; not timed
    mesh, seconds = timed(call, 1)
    repeats = 1
    if seconds <= cfg["slow_call_s"]:
        repeats = cfg["repeats"]
        seconds = float(np.median([seconds] + [timed(call, 1)[1] for _ in range(repeats - 1)]))
    note = {"h_max": h, "timed_runs": repeats}
    return np.asarray(mesh.nodes)[:, :2], pad(mesh.elements), seconds, note


def optimize(job, cfg):
    """Table 2: the same Gmsh optimizer for every quad mesh; boundary nodes fixed."""
    from mesh_measures import boundary_edges, corners, orient

    gmsh = gmsh_start()
    before, elements = job["points"], orient(job["points"], job["elements"])[0]
    gmsh_geometry(gmsh, before, elements)
    start = time.perf_counter()
    for method in cfg["methods"]:
        gmsh.model.mesh.optimize(method, niter=cfg["iterations"])
    seconds = time.perf_counter() - start
    # The optimizer renumbers the nodes, so follow them through the elements.
    tags, xyz, _ = gmsh.model.mesh.getNodes()
    xy = np.zeros((int(tags.max()) + 1, 2))
    xy[tags.astype(int)] = xyz.reshape(-1, 3)[:, :2]
    after, tri = before.copy(), elements[:, 3] < 0
    for kind, rows in ((2, elements[tri, :3]), (3, elements[~tri])):
        if len(rows):
            new = gmsh.model.mesh.getElementsByType(kind)[1].astype(int)
            after[rows.ravel()] = xy[new]
    fixed = np.unique(boundary_edges(elements))
    worst = [np.array([s.min() for s in corners(p, elements)[1]]) for p in (before, after)]
    note = {
        "not_improved": int((worst[1] <= worst[0] + 1e-12).sum()),
        "worse": int((worst[1] < worst[0] - 1e-12).sum()),
        "boundary_nodes": len(fixed),
        "boundary_max_move": float(np.abs(after[fixed] - before[fixed]).max(initial=0)),
        "nodes_moved": int((np.abs(after - before).max(1) > 0).sum()),
        **gmsh_note(gmsh),
    }
    return after, job["elements"], seconds, note


def sicn(job, cfg):
    """Gmsh minSICN of each element of an oriented mesh, in the order of ``elements``."""
    gmsh = gmsh_start()
    elements = job["elements"]
    gmsh_discrete(gmsh, job["points"], elements)
    quality = np.zeros(len(elements))
    tri = elements[:, 3] < 0
    for kind, mask in ((2, tri), (3, ~tri)):
        if mask.any():
            tags = gmsh.model.mesh.getElementsByType(kind)[0]
            quality[mask] = gmsh.model.mesh.getElementQualities(tags, "minSICN")
    return job["points"], elements, 0.0, {"quality": quality.tolist()}


TOOLS = {f.__name__: f for f in (bundled, quadmesh, quadmesh_preserve, gmsh_same, gmsh_direct,
                                 hohqmesh, quadriflow, admesh_input, optimize, sicn)}


def main():
    tool, job_file, out_file = sys.argv[1:4]
    with np.load(job_file) as data:
        job = json.loads(str(data["meta"]))
        job.update({k: data[k] for k in data.files if k != "meta"})
    job["corner_rings"] = [np.asarray(r, float) for r in job.get("corner_rings", [])]
    job["coast_rings"] = [np.asarray(r, float) for r in job.get("coast_rings", [])]
    points, elements, seconds, note = TOOLS[tool](job, job["config"])
    np.savez(out_file, points=points, elements=elements,
             meta=json.dumps({"seconds": seconds, "note": note}))


if __name__ == "__main__":
    main()
