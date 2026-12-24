"""A mesh without layers takes the experimental global matcher, and says so."""
from __future__ import annotations

import warnings

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh import run_pipeline, tri2quad

PATH = str(chilmesh.examples.fixture_path("structuredMesh1.14"))


@pytest.mark.parametrize("convert", [tri2quad, run_pipeline])
def test_mesh_without_layers_warns_once(convert):
    mesh = CHILmesh.read_from_fort14(PATH, compute_layers=False)
    with pytest.warns(UserWarning, match="no layers.*global matcher.*compute_layers=True") as seen:
        convert(mesh)
    assert sum("global matcher" in str(w.message) for w in seen) == 1


@pytest.mark.parametrize("convert", [tri2quad, run_pipeline])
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
