"""No step changes the mesh it is given, or hands parts of it to its result.

CHILmesh turns clockwise rows around in the array that it is given. A step that
passes the table of its input on would so change the mesh of the caller, and a later
change of the result would too.
"""
import importlib

import numpy as np
import pytest
from chilmesh import examples

from quadmesh import tri2quad
from quadmesh._low_quads import improve_low_quads
from quadmesh._regular import even_out
from quadmesh.cleanup_boundary_quads import cleanup_boundary_quads
from quadmesh.convexify import convexify_quads
from quadmesh.doublet_collapse import doublet_collapse
from quadmesh.pipeline import run_pipeline
from quadmesh.quad_vertex_merge import quad_vertex_merge

post = importlib.import_module("quadmesh.post_process")

STEPS = {
    "doublet_collapse": lambda tris, quads: doublet_collapse(quads),
    "quad_vertex_merge": lambda tris, quads: quad_vertex_merge(quads),
    "cleanup_boundary_quads": lambda tris, quads: cleanup_boundary_quads(quads),
    "improve_low_quads": lambda tris, quads: improve_low_quads(quads),
    "improve_low_quads, only moves": lambda tris, quads: improve_low_quads(quads, recut=False),
    "convexify_quads": lambda tris, quads: convexify_quads(quads),
    "even_out": lambda tris, quads: even_out(quads, tris),
    "fem_smoother": lambda tris, quads: post.fem_smoother(quads),
    "truss_smoother": lambda tris, quads: post.truss_smoother(quads),
    "post_process_routine": lambda tris, quads: post.post_process_routine(quads),
    "run_pipeline": lambda tris, quads: run_pipeline(tris, preserve_boundary=True),
    "run_pipeline, boundary may change": lambda tris, quads: run_pipeline(tris, preserve_boundary=False),
}


@pytest.mark.parametrize("clockwise", [False, True], ids=["ccw", "some clockwise rows"])
@pytest.mark.parametrize("step", STEPS)
def test_step_leaves_its_input_alone(step, clockwise):
    tris = examples.annulus()
    quads = tri2quad(tris, convex_quads=False)
    if clockwise:
        rows = np.array(quads.connectivity_list)
        rows[::3] = rows[::3, ::-1]
        quads.connectivity_list = rows
    arrays = [m for mesh in (tris, quads) for m in (mesh.connectivity_list, mesh.points)]
    before = [a.copy() for a in arrays]
    out = STEPS[step](tris, quads)
    assert all(np.array_equal(a, b) for a, b in zip(arrays, before, strict=True))
    if out is not quads:
        assert not any(np.shares_memory(a, b) for a in arrays for b in (out.connectivity_list, out.points))
