"""Every conversion must return a valid mesh of the same domain.

Issues #132, #134, #140, #145 and #147 all reported a broken output that the
existing tests accepted, because they only counted triangles. Here every public
way to convert a mesh is judged by the independent checker in ``_validity.py``
on synthetic triangulations, on domains that are easy to get wrong, and on the
meshes bundled with chilmesh.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, Tuple

import numpy as np
import pytest

import chilmesh.examples as examples
from chilmesh import CHILmesh
from quadmesh import tri2quad
from quadmesh.pipeline import run_pipeline

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _validity as val  # noqa: E402

SEEDS = range(16)


@dataclass(frozen=True)
class Mode:
    """One way to convert, and what it promises about the domain boundary."""

    convert: Callable[[CHILmesh], CHILmesh]
    boundary: str = "kept"
    area_tol: float = 1e-9


#: The sweep and ``preserve_boundary=True`` keep the domain exactly.
EXACT = {
    "raw": Mode(tri2quad),
    "raw, layered": Mode(lambda m: tri2quad(m, method="layered")),
    "raw, no point insert": Mode(lambda m: tri2quad(m, point_insert=False)),
    "raw, no edge removal": Mode(lambda m: tri2quad(m, can_remove_edges=False)),
    "raw, refuse boundary merge": Mode(lambda m: tri2quad(m, refuse_boundary_merge=True)),
    "raw, valence-4 fan": Mode(lambda m: tri2quad(m, fan_valence4=True)),
    "pipeline": Mode(lambda m: run_pipeline(m, preserve_boundary=True)),
    "pipeline, fan": Mode(lambda m: run_pipeline(m, preserve_boundary=True, fan_valence4=True)),
    "pipeline, refuse boundary merge": Mode(
        lambda m: run_pipeline(m, preserve_boundary=True, refuse_boundary_merge=True)),
}
#: With ``preserve_boundary=False`` the cleanup collapses flat boundary quads, so it may drop boundary
#: vertices and, on a curved coast, shave the area between them.
CLEANED = {
    "cleaned": Mode(lambda m: run_pipeline(m, preserve_boundary=False), "thinned", 0.10),
    "cleaned, refuse boundary merge": Mode(
        lambda m: run_pipeline(m, preserve_boundary=False, refuse_boundary_merge=True), "thinned", 0.10),
}
#: Small coarse domains are mostly boundary; the area bound needs enough rows.
MIN_ROWS_FOR_AREA = 100


@lru_cache(maxsize=None)
def synthetic(seed: int) -> val.Mesh:
    return val.random_mesh(seed)


@lru_cache(maxsize=None)
def odd() -> Dict[str, val.Mesh]:
    return val.odd_meshes()


@lru_cache(maxsize=None)
def bundled(name: str) -> val.Mesh:
    mesh = getattr(examples, name)()
    return np.asarray(mesh.points)[:, :2].copy(), np.asarray(mesh.connectivity_list)[:, :3].copy()


def as_chilmesh(source: val.Mesh) -> CHILmesh:
    points, tris = source
    return CHILmesh(tris.copy(), np.c_[points, np.zeros(len(points))])


def judge(source: val.Mesh, mode: Mode, domain: val.Mesh | None = None) -> Dict[str, list]:
    """Convert ``source`` and list every defect; ``domain`` defaults to it."""
    mesh = as_chilmesh(source)
    before = mesh.points.copy(), np.array(mesh.connectivity_list)
    out = mode.convert(mesh)
    tol = mode.area_tol if len(source[1]) >= MIN_ROWS_FOR_AREA or mode.boundary == "kept" else 1.0
    bad = val.defects(out.points, out.connectivity_list, domain or source,
                      boundary=mode.boundary, area_tol=tol)
    if not (np.array_equal(mesh.points, before[0])
            and np.array_equal(mesh.connectivity_list, before[1])):
        bad["input_mutated"] = [True]
    return bad


def judge_all(sources: Dict[object, val.Mesh], mode: Mode) -> Dict[object, Dict[str, list]]:
    """Defects per mesh; meshes without a defect are left out."""
    found = {name: judge(source, mode) for name, source in sources.items()}
    return {name: bad for name, bad in found.items() if bad}


# ── the checker and its inputs ───────────────────────────────────────────────

def _square_of_quads() -> Tuple[np.ndarray, np.ndarray]:
    """3 x 3 unit quads: vertex ``4 * row + column``."""
    points = np.array([(x, y) for y in range(4) for x in range(4)], float)
    quads = [(a, a + 1, a + 5, a + 4) for r in range(3) for a in range(4 * r, 4 * r + 3)]
    return points, np.array(quads)


def _break(kind: str) -> Tuple[np.ndarray, np.ndarray]:
    points, quads = _square_of_quads()
    if kind == "index_range":
        quads[0, 0] = 16
    elif kind == "unused_vertex":
        points = np.vstack([points, [9.0, 9.0]])
    elif kind == "repeated_vertex":
        quads[4] = [5, 6, 5, 9]
    elif kind == "doubled_edge":
        quads = np.vstack([quads, quads[4]])
    elif kind == "overused_edge":
        points = np.vstack([points, [1.5, 1.5]])
        quads = np.vstack([quads, [5, 6, 16, 16]])
    elif kind == "interior_triangle":
        quads = np.vstack([np.delete(quads, 4, 0), [5, 6, 10, 10], [5, 10, 9, 9]])
    elif kind == "inverted":
        points[5] = [2.5, 2.5]
    elif kind == "bowtie":
        quads[4] = [5, 6, 9, 10]
    elif kind == "hanging_node":  # the middle quad is split, its neighbours are not
        points = np.vstack([points, [1.5, 1.0], [1.5, 2.0]])
        quads = np.vstack([np.delete(quads, 4, 0), [5, 16, 17, 9], [16, 6, 10, 17]])
    elif kind == "topology":
        quads = np.delete(quads, 4, 0)
    elif kind == "area":
        points[15] = [3.5, 3.5]
    elif kind == "boundary_vertex_lost":  # corner cell cut off at its diagonal
        quads[0] = [1, 5, 4, 4]
        points[0] = points[1]
        points, quads = np.delete(points, 0, 0), quads - 1
    elif kind == "boundary_vertex_moved":
        points[1] = [1.0, 0.1]
    elif kind == "boundary_edge_moved":
        points[1] = [1.0, -0.1]
    return points, quads


@pytest.mark.parametrize("kind", [
    "index_range", "unused_vertex", "repeated_vertex", "doubled_edge", "overused_edge",
    "interior_triangle", "inverted", "bowtie", "hanging_node", "topology", "area",
    "boundary_vertex_lost", "boundary_vertex_moved", "boundary_edge_moved"])
def test_checker_sees(kind):
    """The checker accepts a clean grid and names the defect put into it."""
    good = _square_of_quads()
    assert val.defects(*good, good) == {}
    assert kind in val.defects(*_break(kind), good)


def test_synthetic_inputs_are_valid():
    """A broken input would make every later failure meaningless."""
    sources = {**{s: synthetic(s) for s in SEEDS}, **odd()}
    bad = {k: val.defects(*src, src) for k, src in sources.items()}
    assert {k: v for k, v in bad.items() if v} == {}


# ── every way to convert ─────────────────────────────────────────────────────

@pytest.mark.parametrize("name", EXACT | CLEANED)
def test_random_domains_convert_to_valid_meshes(name):
    mode = (EXACT | CLEANED)[name]
    assert judge_all({s: synthetic(s) for s in SEEDS}, mode) == {}


@pytest.mark.parametrize("name", EXACT)
def test_odd_domains_convert_to_valid_meshes(name):
    """Single triangles, strips, fans, pinched and disconnected domains."""
    assert judge_all(odd(), EXACT[name]) == {}


@pytest.mark.parametrize("name", EXACT | CLEANED)
@pytest.mark.parametrize("mesh", ["annulus", "donut", "structured"])
def test_bundled_meshes_convert_to_valid_meshes(mesh, name):
    assert judge(bundled(mesh), (EXACT | CLEANED)[name]) == {}


@pytest.mark.parametrize("name", ["raw", "pipeline"])
def test_block_o_converts_to_a_valid_mesh(name):
    assert judge(bundled("block_o"), EXACT[name]) == {}


def _lower_left(points: np.ndarray, share=0.5719) -> np.ndarray:
    """Polygon around a bit more than the lower left quarter of the domain, or
    around another share of its width and height.

    The odd fraction keeps its edges off every grid vertex: whether a vertex
    exactly on the polygon counts as inside is not specified.
    """
    lo, hi = points.min(0), points.max(0)
    (x0, y0), (x1, y1) = lo - 1, lo + np.multiply(share, hi - lo)
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])


def _selected(source: val.Mesh, share=0.5719) -> val.Mesh:
    """The triangles with a vertex in the polygon, as ``polygon=`` documents."""
    points, tris = source
    polygon = _lower_left(points, share)
    inside = ((points > polygon.min(0)) & (points < polygon.max(0))).all(1)
    return points, tris[inside[tris].any(1)]


@pytest.mark.parametrize("keep", [False, True], ids=["cleaned", "kept"])
def test_polygon_converts_exactly_the_selected_part(keep):
    """With the outline kept that holds for the line where the polygon cuts the mesh too."""
    def convert(mesh):
        return run_pipeline(mesh, polygon=_lower_left(mesh.points[:, :2]), preserve_boundary=keep)

    mode = Mode(convert) if keep else Mode(convert, "thinned", 0.10)
    found = {s: judge(synthetic(s), mode, _selected(synthetic(s)))
             for s in SEEDS if len(_selected(synthetic(s))[1]) >= MIN_ROWS_FOR_AREA // 2}
    assert len(found) >= 5
    assert {s: bad for s, bad in found.items() if bad} == {}


# ── the answer does not depend on how the input is written down ──────────────

def _rotated(source: val.Mesh, angle: float = 0.7) -> val.Mesh:
    c, s = np.cos(angle), np.sin(angle)
    return source[0] @ np.array([[c, s], [-s, c]]), source[1]


def _shuffled_rows(source: val.Mesh) -> val.Mesh:
    rng = np.random.default_rng(5)
    points, tris = source
    tris = tris[rng.permutation(len(tris))]
    return points, np.array([np.roll(t, k) for t, k in zip(tris, rng.integers(0, 3, len(tris)), strict=True)])


def _renumbered(source: val.Mesh) -> val.Mesh:
    points, tris = source
    order = np.random.default_rng(6).permutation(len(points))
    return points[order], np.argsort(order)[tris]


VARIANTS = {
    "shifted by 1e6": lambda s: (s[0] + [1e6, -2e6], s[1]),
    "scaled by 1e6": lambda s: (s[0] * 1e6, s[1]),
    "scaled by 1e-3": lambda s: (s[0] * 1e-3, s[1]),
    "projected coordinates": lambda s: (s[0] * 3e4 + [5e5, 4.2e6], s[1]),
    "rotated": _rotated,
    "rows shuffled": _shuffled_rows,
    "vertices renumbered": _renumbered,
}


@pytest.mark.parametrize("variant", VARIANTS)
@pytest.mark.parametrize("name", ["raw", "pipeline", "cleaned"])
def test_output_stays_valid_when_the_input_is(variant, name):
    sources = {s: VARIANTS[variant](synthetic(s)) for s in (0, 1, 3, 4, 6, 8, 9, 11)}
    assert judge_all(sources, (EXACT | CLEANED)[name]) == {}


@pytest.mark.parametrize("name", ["raw", "pipeline", "cleaned"])
def test_clockwise_triangles_give_the_same_mesh(name):
    """``CHILmesh`` turns clockwise input around; the sweep must not notice."""
    mode = (EXACT | CLEANED)[name]
    for seed in (0, 1, 3, 4, 6):
        points, tris = synthetic(seed)
        out = mode.convert(as_chilmesh((points, tris[:, ::-1])))
        assert val.defects(out.points, out.connectivity_list, (points, tris),
                           boundary=mode.boundary, area_tol=1.0) == {}, seed


@pytest.mark.parametrize("options", [{}, {"fan_valence4": True}, {"refuse_boundary_merge": True}],
                         ids=["default", "fan", "refuse boundary merge"])
def test_every_vertex_on_the_cut_line_stays(options):
    """The cut line is boundary of the part but not of the whole mesh, so the
    cleanup did not know its vertices and deleted one of them here."""
    share = (0.4, 0.8)
    mode = Mode(lambda m: run_pipeline(m, polygon=_lower_left(m.points[:, :2], share),
                                       preserve_boundary=True, **options))
    assert judge(synthetic(0), mode, _selected(synthetic(0), share)) == {}


# ── determinism ──────────────────────────────────────────────────────────────

DETERMINISTIC = {"raw": {}, "fan": {"fan_valence4": True}, "refuse": {"refuse_boundary_merge": True}}


def fingerprint() -> Dict[str, list]:
    """Exact output of every ``DETERMINISTIC`` mode on a few meshes, as text."""
    out = {}
    for name, kw in DETERMINISTIC.items():
        for seed in (1, 4, 6):
            mesh = tri2quad(as_chilmesh(synthetic(seed)), **kw)
            kept, cleaned = (run_pipeline(as_chilmesh(synthetic(seed)), preserve_boundary=keep, **kw)
                             for keep in (True, False))
            out[f"{name}/{seed}"] = [
                np.asarray(a).tolist() for m in (mesh, kept, cleaned)
                for a in (m.connectivity_list, np.round(m.points, 12))]
    return out


def test_output_does_not_depend_on_the_run_or_the_hash_seed():
    """Set and dict order must not leak into the mesh.

    Strings hash differently in every process, so a set of ``("quad", 7)``
    tuples has another order each time; only a new process shows that.
    """
    import quadmesh

    here = fingerprint()
    assert fingerprint() == here
    path = os.pathsep.join([str(Path(quadmesh.__file__).parents[1]), str(Path(__file__).parent)])
    code = "import json, test_validity_invariants as t; print(json.dumps(t.fingerprint()))"
    for hash_seed in ("1", "2"):
        run = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": hash_seed})
        assert run.returncode == 0, run.stderr[-2000:]
        assert json.loads(run.stdout.splitlines()[-1]) == here, f"PYTHONHASHSEED={hash_seed}"
