"""059: boundary-layer routing gives quad-pure output and matches the quality reference.

The reference values are the "after" columns of
``specs/059-boundary-layer-routing/baseline-quality.md``: the output of
boundary-correct routing (layer 0 is the boundary layer). Operator ruling,
2026-10-10: the structuredMesh1 mean-skew drop (0.6963 -> 0.6466) is expected.
"""
from __future__ import annotations

import os

import numpy as np
import pytest

import chilmesh
import chilmesh.data as chdata
from chilmesh import CHILmesh

from quadmesh import run_pipeline, tri2quad
from quadmesh.quality_report import compute_quality_stats

from test_no_interior_tris import _interior_tri_count, _tri_count

_DATA = os.path.dirname(chdata.__file__)
NAMED = [
    "Block_O.14",
    "annulus_200pts.fort.14",
    "donut_domain.fort.14",
    "structuredMesh1.14",
]
QUAD_GRID = "quad_2x2.fort.14"  # four unit squares: tri2quad refuses it
BUNDLED = sorted(f for f in os.listdir(_DATA) if f.endswith(".14") and f != QUAD_GRID)

# (mean skew, worst skew) reference from baseline-quality.md.
REFERENCE = {
    "Block_O.14": (0.5440, 0.0),
    "annulus_200pts.fort.14": (0.2730, 0.0),
    "donut_domain.fort.14": (0.3339, 0.0),
    "structuredMesh1.14": (0.6466, 0.0),
}


def _load(name: str) -> CHILmesh:
    path = os.path.join(_DATA, name)
    if not os.path.exists(path):
        pytest.skip(f"{name} not bundled")
    return CHILmesh.read_from_fort14(path)


@pytest.mark.parametrize("name", NAMED)
def test_named_meshes_are_quad_pure(name):
    assert _tri_count(tri2quad(_load(name))) == 0


@pytest.mark.parametrize("name", BUNDLED)
def test_bundled_meshes_have_no_interior_residual_tris(name):
    assert _interior_tri_count(tri2quad(_load(name))) == 0


def _split_quad_grid() -> tuple[np.ndarray, np.ndarray]:
    """The bundled 2 by 2 quad grid with every square cut into two triangles."""
    grid = _load(QUAD_GRID)
    quads = np.asarray(grid.connectivity_list)
    return np.vstack([quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]]), np.asarray(grid.points)


def _area(mesh: CHILmesh) -> float:
    x, y = np.moveaxis(np.asarray(mesh.points)[np.asarray(mesh.connectivity_list), :2], 2, 0)
    return float(0.5 * np.abs((x * np.roll(y, -1, 1) - np.roll(x, -1, 1) * y).sum(1)).sum())


def test_single_layer_mesh_keeps_its_area():
    tris, points = _split_quad_grid()
    mesh = CHILmesh(tris, points)
    assert mesh.n_layers == 1
    out = tri2quad(mesh)
    assert _tri_count(out) == 0
    assert _area(out) == pytest.approx(_area(mesh)) == pytest.approx(4.0)


@pytest.mark.parametrize("convert", [tri2quad, run_pipeline])
def test_quad_mesh_is_refused(convert):
    """Three of the four vertices of each row were read before, so the output
    covered 2.0 of the 4.0 area units without an error."""
    mesh = _load(QUAD_GRID)
    with pytest.raises(ValueError, match="only a triangular mesh can be converted"):
        convert(mesh)


def test_mesh_with_one_quad_is_refused():
    tris, points = _split_quad_grid()
    quad = np.asarray(_load(QUAD_GRID).connectivity_list)[0]
    rest = np.array([t for t in tris if not set(t) <= set(quad)])
    mixed = CHILmesh(np.vstack([quad, rest[:, [0, 1, 2, 0]]]), points)
    with pytest.raises(ValueError, match="holds 1 quadrilateral"):
        tri2quad(mixed)


@pytest.mark.parametrize("pad", [0, 2])
def test_padded_triangle_rows_are_accepted(pad):
    """``[a, b, c, a]`` and ``[a, b, c, c]`` rows give the output of ``[a, b, c]``."""
    mesh = _load("donut_domain.fort.14")
    tris, points = np.asarray(mesh.connectivity_list)[:, :3], np.asarray(mesh.points)
    padded = CHILmesh(np.c_[tris, tris[:, pad]], points)
    want, got = tri2quad(CHILmesh(tris, points)), tri2quad(padded)
    assert np.asarray(padded.connectivity_list).shape[1] == 4
    assert np.array_equal(got.connectivity_list, want.connectivity_list)
    assert np.array_equal(got.points, want.points)


CHILMESH_MAJOR = int(chilmesh.__version__.split(".")[0])
REPAIRED = [(0, 1, 2, -1), (0, 0, 1, 2), (0, 1, 1, 2), (0, 1, 0, 2), (0, 1, 2, 1)]
NEGATIVE_FIRST = (-1, 0, 1, 2)


def _donut_rows(columns):
    mesh = _load("donut_domain.fort.14")
    tris = np.c_[np.asarray(mesh.connectivity_list)[:, :3], np.full(mesh.n_elems, -1)]
    return tris[:, columns], np.asarray(mesh.points)


@pytest.mark.skipif(CHILMESH_MAJOR >= 2, reason="CHILmesh 2 repairs or refuses these rows itself")
@pytest.mark.parametrize("columns", [*REPAIRED, NEGATIVE_FIRST])
@pytest.mark.parametrize("compute_layers", [True, False])
def test_other_padding_is_refused(columns, compute_layers):
    """CHILmesh 1 reads a row with -1 as a quad, and the output was a mesh with
    folded quads and several times the area. A vertex repeated in the first
    three columns ended in "tri2quad produced empty mesh" or StopIteration. From
    ``[a, b, c, b]`` CHILmesh 1 builds no edge c-a, and interior triangles stayed."""
    rows, points = _donut_rows(columns)
    padded = CHILmesh(rows, points, compute_layers=compute_layers)
    with pytest.raises(ValueError, match=r"Repeat a vertex .* three columns"):
        tri2quad(padded)


@pytest.mark.skipif(CHILMESH_MAJOR >= 2, reason="CHILmesh 2 repairs this row itself")
def test_one_wrongly_padded_row_is_refused():
    mesh = _load("donut_domain.fort.14")
    rows = np.asarray(mesh.connectivity_list)[:, [0, 1, 2, 0]]
    rows[7, 3] = rows[7, 1]
    with pytest.raises(ValueError, match=r"^1 triangle row.*the first is row 7: "):
        tri2quad(CHILmesh(rows, np.asarray(mesh.points)))


@pytest.mark.skipif(CHILMESH_MAJOR < 2, reason="CHILmesh 1 does not repair these rows")
@pytest.mark.parametrize("columns", REPAIRED)
@pytest.mark.parametrize("compute_layers", [True, False])
def test_padding_repaired_by_chilmesh_2_gives_the_plain_output(columns, compute_layers):
    """CHILmesh 2 stores these rows as ``[a, b, c, a]``, so the quads must equal
    those of the plain three-column triangles."""
    rows, points = _donut_rows(columns)
    plain = _donut_rows((0, 1, 2))[0]
    want = tri2quad(CHILmesh(plain, points, compute_layers=compute_layers))
    got = tri2quad(CHILmesh(rows, points, compute_layers=compute_layers))
    assert np.array_equal(got.connectivity_list, want.connectivity_list)
    assert np.array_equal(got.points, want.points)


@pytest.mark.skipif(CHILMESH_MAJOR < 2, reason="CHILmesh 1 stores the row and tri2quad refuses it")
def test_negative_first_vertex_is_refused_by_chilmesh_2():
    rows, points = _donut_rows(NEGATIVE_FIRST)
    with pytest.raises(ValueError, match="negative vertex id among its first three"):
        CHILmesh(rows, points)


@pytest.mark.parametrize("name", sorted(REFERENCE))
def test_quality_matches_059_reference(name):
    stats = compute_quality_stats(tri2quad(_load(name)))
    mean_ref, worst_ref = REFERENCE[name]
    assert stats["mean"] >= 0.99 * mean_ref - 1e-4, (name, stats["mean"], mean_ref)
    assert stats["min"] >= worst_ref, (name, stats["min"], worst_ref)
