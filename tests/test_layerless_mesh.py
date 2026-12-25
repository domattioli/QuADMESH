"""A mesh without layers takes the experimental global matcher, and says so."""
from __future__ import annotations

import importlib
import warnings
from functools import partial

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import interior_triangle_rows, run_pipeline, tri2quad

PATH = str(chilmesh.examples.fixture_path("structuredMesh1.14"))


@pytest.mark.parametrize("convert", [tri2quad, run_pipeline, partial(run_pipeline, preserve_boundary=True)])
def test_mesh_without_layers_warns_once(convert):
    mesh = CHILmesh.read_from_fort14(PATH, compute_layers=False)
    with pytest.warns(UserWarning, match="no layers.*global matcher.*compute_layers=True") as seen:
        convert(mesh)
    assert sum("global matcher" in str(w.message) for w in seen) == 1


@pytest.mark.parametrize("convert", [tri2quad, run_pipeline, partial(run_pipeline, preserve_boundary=True)])
def test_mesh_with_layers_does_not_warn(convert):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        convert(CHILmesh.read_from_fort14(PATH))


def test_one_triangle_pair_has_a_layer():
    """The smallest mesh does not fall to the matcher either."""
    points = np.array([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], float)
    mesh = CHILmesh(np.array([[0, 1, 2], [0, 2, 3]]), points)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert tri2quad(mesh).n_elems == 1


def test_interior_triangles_in_the_output_are_counted(monkeypatch):
    """Whatever leaves them, tri2quad says how many there are."""
    module = importlib.import_module("quadmesh.tri2quad")
    monkeypatch.setattr(
        module, "_match_tris_to_quads", lambda tris, *a, **k: ([], list(range(len(tris)))))
    mesh = CHILmesh.read_from_fort14(PATH, compute_layers=False)
    expected = len(interior_triangle_rows(mesh))
    assert expected > 0
    with pytest.warns(UserWarning, match=rf"left {expected} interior triangle"):
        out = tri2quad(mesh, remove_boundary_tris=False)
    assert len(interior_triangle_rows(out)) == expected


def test_boundary_triangles_alone_are_not_reported():
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = tri2quad(CHILmesh.read_from_fort14(PATH), remove_boundary_tris=False)
    assert not interior_triangle_rows(out)
