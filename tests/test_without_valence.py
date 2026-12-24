"""Protections that only tests on Valence meshes gave, on meshes built here.

53 tests need meshes from the token-gated Valence registry and skip without a
token. Most of what they protect is also covered on the meshes bundled with
chilmesh. This file covers the rest, so that a plain run notices it too. The
Valence tests stay: a synthetic mesh does not replace a real one.

The coast meshes stand for the kind of mesh a user converts: about 2000
triangles, an irregular outline with a narrow inlet, an island, about ten
layers, and layers that fold onto themselves.
"""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from matplotlib.path import Path as Outline

from chilmesh import CHILmesh, element_quality, examples
from quadmesh import cli, compute_quality_stats, format_quality_report, post_process, tri2quad
from quadmesh.cleanup_boundary_quads import cleanup_boundary_quads
from quadmesh.identify_edges import identify_edges_in_layer
from quadmesh.pipeline import run_pipeline

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _validity as val  # noqa: E402

# Sea with a narrow inlet to a lagoon, and one island.
COAST = [(0, 0), (6, 0), (6, 2.2), (4.4, 2.6), (4.4, 3.4), (5.6, 3.8), (5.2, 5.4),
         (3.0, 5.6), (2.6, 4.0), (3.6, 3.4), (3.6, 2.6), (0, 2.4)]
ISLAND = [(1.4, 0.9), (1.7, 1.5), (2.4, 1.4), (2.2, 0.8)]


@lru_cache(maxsize=None)
def coast(h: float, jitter: float, seed: int) -> val.Mesh:
    """Triangulated coast: jittered hexagonal lattice of spacing ``h``.

    Rows are sorted, so the mesh does not depend on the order in which the
    installed Qhull returns its triangles.
    """
    sea, land = Outline(COAST + COAST[:1]), Outline(ISLAND + ISLAND[:1])

    def inside(q):
        return sea.contains_points(q) & ~land.contains_points(q)

    border = np.vstack([val._polyline(np.array(ring, float), h) for ring in (COAST, ISLAND)])
    x, y = np.meshgrid(np.arange(-1, 8, h), np.arange(-1, 8, 0.866 * h))
    x[1::2] += h / 2
    q = np.c_[x.ravel(), y.ravel()]
    q += np.random.default_rng(seed).uniform(-jitter * h, jitter * h, q.shape)
    gap = np.hypot(*np.moveaxis(q[:, None] - border, 2, 0)).min(1)
    points, tris = val._delaunay(np.vstack([border, q[inside(q) & (gap > 0.62 * h)]]), inside)
    tris = np.array([np.roll(t, -int(np.argmin(t))) for t in tris])
    return points, tris[np.lexsort(tris.T[::-1])]


def as_chilmesh(source: val.Mesh) -> CHILmesh:
    points, tris = source
    return CHILmesh(tris.copy(), np.c_[points, np.zeros(len(points))])


# ── the size and the quality of the output ───────────────────────────────────

#: Arguments of ``coast`` -> elements in; elements out and mean quality of
#: ``post_process(tri2quad(mesh), n_smooth_iter=3)``, as in ``test_parity.py``.
#: MATLAB merge rule on counter-clockwise paths (docs/MAPPING.md, item 16):
#: fine 1787 / 0.7742 -> 1434 / 0.7985, coarse 1165 / 0.7655 -> 961 / 0.7788.
OUTPUT = {
    "fine": ((0.13, 0.18, 3), 2705, 1434, 0.7985),
    "coarse": ((0.16, 0.10, 5), 1802, 961, 0.7788),
}
COUNT_TOL = 0.02
QUALITY_TOL = 0.01


@pytest.fixture(scope="module", params=OUTPUT)
def coastal(request):
    """One coast mesh with its raw and its post-processed conversion."""
    args, n_in, n_out, mean = OUTPUT[request.param]
    source = coast(*args)
    raw = tri2quad(as_chilmesh(source))
    return SimpleNamespace(source=source, raw=raw, final=post_process(raw, n_smooth_iter=3),
                           n_in=n_in, n_out=n_out, mean=mean)


def test_coast_mesh_is_the_kind_it_stands_for(coastal):
    """A valid mesh with many layers, at least one of which folds."""
    assert val.defects(*coastal.source, coastal.source) == {}
    mesh = as_chilmesh(coastal.source)
    assert mesh.n_elems == coastal.n_in
    assert mesh.n_layers >= 8
    folds = [len(identify_edges_in_layer(mesh, k).flagged_vert_pairs) for k in range(mesh.n_layers)]
    assert sum(folds) >= 5


def test_coast_mesh_converts_to_a_valid_mesh(coastal):
    raw, final = coastal.raw, coastal.final
    assert val.defects(raw.points, raw.connectivity_list, coastal.source) == {}
    assert val.defects(final.points, final.connectivity_list, coastal.source,
                       boundary="thinned", area_tol=0.02) == {}


def test_output_size_and_quality_stay_where_they_are(coastal):
    """A change of the leftover rules once moved the element count of a Valence
    mesh by 8 percent. Its pin is skipped without a token, so nobody saw it.
    """
    stats = compute_quality_stats(coastal.final)
    advice = (
        "If the change is meant, measure every row of OUTPUT again. Also ask for a run of "
        "tests/test_parity.py with a Valence token: its Test_Case_1.14 pins skip without one."
    )
    assert abs(stats["n_elems"] - coastal.n_out) <= COUNT_TOL * coastal.n_out, (
        f"{stats['n_elems']} elements, expected {coastal.n_out}. {advice}")
    assert abs(stats["mean"] - coastal.mean) <= QUALITY_TOL, (
        f"mean quality {stats['mean']:.4f}, expected {coastal.mean}. {advice}")


# ── what the merge selection, the cleanup and the smoother promise ───────────

@pytest.mark.parametrize("name", ["annulus", "donut", "block_o", "structured"])
def test_outer_layer_offers_disjoint_merges(name):
    """``test_identify_edges.py`` asks for a merge in any layer, not in layer 0."""
    sel = identify_edges_in_layer(getattr(examples, name)(), 0)
    pairs = sel.sub_mesh.adjacencies["Edge2Elem"][sel.removed_edge_ids].ravel()
    assert len(pairs) > 0 and (pairs >= 0).all()
    assert len(np.unique(pairs)) == len(pairs), "a triangle is merged twice"


def test_shift_cleanup_keeps_every_element(coastal):
    # Without the convex re-cut there are flat boundary quads to clean up.
    raw = tri2quad(as_chilmesh(coastal.source), convex_quads=False)
    assert cleanup_boundary_quads(raw).n_elems < raw.n_elems, "nothing to clean up"
    out = cleanup_boundary_quads(raw, can_remove_edges=False)
    assert np.array_equal(out.connectivity_list, raw.connectivity_list)
    assert val.defects(out.points, out.connectivity_list) == {}


def _grid(n: int = 6) -> val.Mesh:
    """Bent grid of ``2 * n * n`` triangles."""
    points, tris = val._grid(n, n)
    return points + 0.1 * np.sin(np.array([2.0, 3.0]) * points[:, ::-1]), tris


def test_smoother_drops_a_vertex_no_element_uses():
    """Such a vertex makes the stiffness matrix singular (#35)."""
    points, tris = _grid()
    clean = post_smooth(points, tris)
    # In the middle of the table, so that the numbering has to close up.
    k = len(points) // 2
    out = post_smooth(np.insert(points, k, [2.5, 2.5], axis=0), tris + (tris >= k))
    assert out.n_verts == len(points)
    assert np.allclose(out.points, clean.points, atol=1e-9)
    assert not np.allclose(clean.points[:, :2], points), "nothing was smoothed"


def post_smooth(points, tris, n_iter: int = 1) -> CHILmesh:
    from quadmesh.post_process import fem_smoother

    return fem_smoother(as_chilmesh((points, tris)), n_iter=n_iter)


def test_smoother_with_zero_passes_moves_nothing():
    points, tris = _grid()
    assert np.array_equal(post_smooth(points, tris, n_iter=0).points[:, :2], points)


def test_pipeline_without_post_process_is_the_raw_conversion():
    raw = tri2quad(as_chilmesh(_grid()))
    out = run_pipeline(as_chilmesh(_grid()), do_post_process=False)
    assert np.array_equal(out.connectivity_list, raw.connectivity_list)
    assert np.array_equal(out.points, raw.points)


# ── the quality report and the command line ──────────────────────────────────

def test_quality_stats_and_report_agree_with_the_element_qualities():
    """Every number of the report, on a mesh where all of them differ."""
    points, tris = _grid()
    points = points.copy()
    points[24] += [0.78, 0.0]  # one interior vertex close to its neighbour
    mesh = as_chilmesh((points, tris))
    q = element_quality(mesh.points, mesh.connectivity_list, metric="skew")
    n_bad = int((q < 0.3).sum())
    assert 0 < n_bad < len(q)
    stats = compute_quality_stats(mesh)
    want = {"mean": q.mean(), "min": q.min(), "max": q.max(), "std": q.std(), "n_bad": n_bad,
            "pct_bad": 100 * n_bad / len(q), "n_elems": len(q), "n_concave": 0}
    assert stats == pytest.approx(want)
    line = format_quality_report(stats)
    for part in (f"mean={q.mean():.3f}", f"min={q.min():.3f}", f"std={q.std():.3f}",
                 f"bad(<0.3)={n_bad}/{len(q)} ({100 * n_bad / len(q):.1f}%)"):
        assert part in line


@pytest.mark.parametrize("flags, changed", [
    ([], {}),
    (["--n-smooth-iter", "0"], {"n_smooth_iter": 0}),
    (["--max-outer-iter", "7"], {"max_outer_iter": 7}),
    (["--max-inner-iter", "8"], {"max_inner_iter": 8}),
    (["--no-post-process"], {"do_post_process": False}),
    (["--no-remove-edges"], {"can_remove_edges": False}),
    (["--refuse-boundary-merge"], {"refuse_boundary_merge": True}),
    (["--preserve-boundary"], {}),
    (["--no-preserve-boundary"], {"preserve_boundary": False}),
], ids=lambda v: v[0] if isinstance(v, list) and v else None)
def test_each_command_line_option_reaches_the_pipeline(tmp_path, monkeypatch, flags, changed):
    """One option changes one argument, and the result is still written."""
    seen = {}

    def spy(mesh, **kwargs):
        seen.update(kwargs)
        return run_pipeline(mesh, **kwargs)

    monkeypatch.setattr(cli, "run_pipeline", spy)
    src, out = tmp_path / "in.14", tmp_path / "out.14"
    as_chilmesh(_grid()).write_to_fort14(str(src))
    assert cli.main([str(src), "-o", str(out), *flags]) == 0
    default = {"n_smooth_iter": 3, "max_outer_iter": 5, "max_inner_iter": 5,
               "do_post_process": True, "can_remove_edges": True,
               "refuse_boundary_merge": False, "preserve_boundary": True}
    assert {k: seen[k] for k in default} == {**default, **changed}
    assert CHILmesh.read_from_fort14(out).n_elems > 0
