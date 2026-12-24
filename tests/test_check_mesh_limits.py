"""The fixed-limit check passes on a good result and names what is wrong in a bad one."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_mesh_limits.py"
P = np.array([[0, 0], [1, 0], [2, 0], [0, 1], [1, 1], [2, 1]], float)
T = np.array([[0, 1, 4], [0, 4, 3], [1, 2, 5], [1, 5, 4]])
GOOD = [[0, 1, 4, 3], [1, 2, 5, 4]]


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("check_mesh_limits", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _out(rows, points=P):
    return SimpleNamespace(points=np.array(points, float), connectivity_list=np.array(rows))


def test_good_mesh_keeps_every_limit(mod):
    values = mod.measure(P, T, _out(GOOD), _out(GOOD))
    assert set(values) == set(mod.LIMITS) and mod.missed(values) == []


@pytest.mark.parametrize("rows,name", [
    ([[0, 1, 4, 3], [4, 5, 2, 1]], "turned_over"),
    ([[0, 1, 4, 3], [1, 2, 5, 4], [1, 2, 5, 4]], "double_edges"),
    ([[0, 1, 4, 3]], "area_error"),
    ([[0, 1, 4, 3]], "boundary_vertices_lost"),
    ([[0, 1, 4, 4], [0, 4, 3, 3], [1, 2, 5, 4]], "triangle_percent"),
])
def test_bad_mesh_names_the_missed_limit(mod, rows, name):
    assert name in mod.missed(mod.measure(P, T, _out(rows)))


def test_other_result_of_the_second_run_is_found(mod):
    moved = P.copy()
    moved[4, 0] += 1e-12
    assert mod.missed(mod.measure(P, T, _out(GOOD), _out(GOOD, moved))) == ["runs_differ"]


def test_not_finite_depth_or_place_is_found(mod):
    for column in (0, 2):
        points = np.c_[P, np.zeros(len(P))]
        points[4, column] = np.nan
        assert "not_finite" in mod.missed(mod.measure(P, T, _out(GOOD, points)))


def test_triangle_with_almost_no_area_is_found(mod):
    p = np.array([[0, 0], [1, 0], [2, 0], [2, 1], [0, 1], [1, 1e-17]], float)
    t = np.array([[0, 5, 4], [5, 3, 4], [5, 2, 3], [0, 1, 5], [1, 2, 5]])
    assert "flat_triangles" in mod.missed(mod.measure(p, t, _out(t, p)))


def test_boundary_vertex_that_became_an_inner_vertex_is_found(mod):
    ring = np.array([[0, 0], [1, 0], [2, 0], [3, 0], [0, 1], [1, 1], [2, 1], [3, 1],
                     [0, 2], [1, 2], [2, 2], [3, 2], [0, 3], [1, 3], [2, 3], [3, 3]], float)
    cells = [[a, a + 1, a + 5, a + 4] for a in (0, 1, 2, 4, 5, 6, 8, 9, 10)]
    hole = [c for c in cells if c[0] != 5]
    tris = np.array([x for a, b, c, d in hole for x in ([a, b, c], [a, c, d])])
    values = mod.measure(ring, tris, _out(cells, ring))
    assert values["boundary_vertices_lost"] == 4


@pytest.mark.parametrize("edge", [1e-5, 1e-6])
def test_small_cells_far_from_the_origin_keep_the_area_limit(mod, edge):
    n = 60
    x, y = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
    p = np.c_[-75.0 + edge * x.ravel(), 35.0 + edge * y.ravel()]
    cells = [[i * (n + 1) + j, (i + 1) * (n + 1) + j, (i + 1) * (n + 1) + j + 1, i * (n + 1) + j + 1]
             for i in range(n) for j in range(n)]
    tris = np.array([t for a, b, c, d in cells for t in ([a, b, c], [a, c, d])])
    assert mod.missed(mod.measure(p, tris, _out(cells, p))) == []


def test_wall_without_thickness_in_the_input_is_no_defect(mod):
    # Two squares side by side that meet at x = 1 with own vertices on each side.
    p = np.array([[0, 0], [1, 0], [1, 1], [0, 1], [1, 0], [2, 0], [2, 1], [1, 1],
                  [1, .5], [0, .5]], float)
    t = np.array([[0, 1, 8], [0, 8, 9], [9, 8, 2], [9, 2, 3], [4, 5, 6], [4, 6, 7]])
    out = _out([[0, 1, 8, 9], [9, 8, 2, 3], [4, 5, 6, 7]], p)
    assert mod.missed(mod.measure(p, t, out)) == []
    # One side of the wall loses its vertex; the other side has one at the same place.
    moved = p.copy()
    moved[7] = (1, .9)
    assert "boundary_vertices_lost" in mod.missed(mod.measure(p, t, _out(out.connectivity_list, moved)))


def test_two_files_with_one_name_are_both_reported(mod, tmp_path, monkeypatch, capsys):
    good = {"input_triangles": 1, "output_elements": 1,
            "values": dict.fromkeys(mod.LIMITS, 0)}
    monkeypatch.setattr(mod, "check", lambda p: {
        **good, "missed": ["area_error"] if p.parent.name == "a" else []})
    assert mod.main([str(tmp_path / "a" / "fort.14"), str(tmp_path / "b" / "fort.14")]) == 1
    assert capsys.readouterr().out.count("fort.14") == 2


def test_nan_keeps_no_limit(mod):
    values = dict.fromkeys(mod.LIMITS, float("nan"))
    assert mod.missed(values) == list(mod.LIMITS)


def test_exit_code_and_same_report_bytes(mod, tmp_path, capsys, monkeypatch):
    chilmesh = pytest.importorskip("chilmesh")
    mesh = Path(chilmesh.__file__).parent / "data" / "donut_domain.fort.14"
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    assert mod.main([str(mesh), "--json", str(a)]) == 0
    assert mod.main([str(mesh), "--json", str(b)]) == 0
    assert a.read_bytes() == b.read_bytes()
    monkeypatch.setitem(mod.LIMITS, "median_quality", ("", "min", 1.1))
    assert mod.main([str(mesh)]) == 1 and "FAIL" in capsys.readouterr().out
