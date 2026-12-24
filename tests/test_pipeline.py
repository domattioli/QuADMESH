"""End-to-end pipeline tests."""

from __future__ import annotations

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import tri2quad
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.quad_vertex_merge import quad_vertex_merge
from quadmesh.cleanup_boundary_quads import cleanup_boundary_quads
from quadmesh.post_process import post_process_routine
from quadmesh.pipeline import run_pipeline


def test_doublet_collapse_no_op_on_input(test_case_1):
    """Doublet collapse should be safe even when no doublets exist."""
    out = doublet_collapse(test_case_1)
    assert out.n_elems > 0


def test_qvm_no_op_on_tri_mesh(test_case_1):
    """QVM does nothing on a pure tri mesh."""
    out = quad_vertex_merge(test_case_1)
    assert out.n_elems == test_case_1.n_elems


def test_post_process_on_tri2quad_output(test_case_1):
    """tri2quad → post_process should produce a valid CHILmesh."""
    quad = tri2quad(test_case_1, can_remove_edges=True)
    final = post_process_routine(quad, can_remove_edges=True, n_smooth_iter=10)
    assert final.n_elems > 0
    assert final.n_verts > 0
    # No zero-area elems.
    areas = final.signed_area()
    assert np.all(np.abs(areas) > 1e-12)


def test_run_pipeline_end_to_end(test_case_1):
    """The full pipeline runs without raising."""
    out = run_pipeline(
        test_case_1,
        polygon=None,
        can_remove_edges=True,
        n_smooth_iter=10,
        do_post_process=True,
    )
    assert out is not None
    assert out.n_elems > 0


def test_run_pipeline_skip_post_process(test_case_1):
    """Pipeline with do_post_process=False matches raw tri2quad behaviour."""
    raw = tri2quad(test_case_1, can_remove_edges=True)
    out = run_pipeline(
        test_case_1,
        polygon=None,
        can_remove_edges=True,
        do_post_process=False,
    )
    assert out.n_elems == raw.n_elems


def test_quads_that_stay_flat_are_counted_in_a_warning():
    """Points that crowd into one corner: some quads have no strictly convex cut."""
    import warnings

    from scipy.spatial import Delaunay

    from quadmesh.convexify import nonconvex_rows

    g, e = np.random.default_rng(1), np.linspace(0, 1, 8) ** 8
    ring = np.r_[np.c_[e, 0 * e], np.c_[0 * e, e], np.c_[e, 0 * e + 1], np.c_[0 * e + 1, e]]
    p = np.unique(np.r_[ring, g.random((30, 2)) ** 8], axis=0)
    t = Delaunay(p).simplices
    a, b = p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]]
    t = t[a[:, 0] * b[:, 1] > a[:, 1] * b[:, 0]]
    used = np.unique(t)
    mesh = CHILmesh(np.searchsorted(used, t), np.c_[p[used], np.zeros(len(used))])
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        out = run_pipeline(mesh)
    flat = len(nonconvex_rows(out.connectivity_list, out.points))
    (text,) = [str(w.message) for w in seen if "of the output" in str(w.message)]
    assert flat > 0 and text.startswith(f"{flat} quad(s) of the output")
