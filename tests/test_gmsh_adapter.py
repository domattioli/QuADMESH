"""The Gmsh adapter must return the whole domain. Skipped without a gmsh executable."""
from importlib.resources import files

import numpy as np
import pytest
from chilmesh import CHILmesh

from quadmesh.benchmark import _protocol as P
from quadmesh.benchmark.adapters.gmsh_blossom import GmshBlossom


def _area(mesh):
    xy = np.asarray(mesh.points)[:, :2][np.asarray(mesh.connectivity_list)]
    x, y = xy[..., 0], xy[..., 1]
    return np.abs((x * np.roll(y, -1, 1) - y * np.roll(x, -1, 1)).sum(1) / 2).sum()


@pytest.mark.parametrize("name", ["structuredMesh1.14", "donut_domain.fort.14"])
def test_no_elements_lost(name):
    adapter = GmshBlossom()
    if not adapter.probe().installed:
        pytest.skip("gmsh is not installed")
    mesh = CHILmesh.read_from_fort14(str(files("chilmesh") / "data" / name))
    out = adapter.run(mesh, P.AdapterOptions())
    assert out.success, out.message
    assert len(out.mesh.points) == len(mesh.points)
    assert _area(out.mesh) == pytest.approx(_area(mesh), rel=1e-9)
