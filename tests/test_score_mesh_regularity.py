"""scripts/score_mesh_regularity.py on meshes whose scores can be worked out by hand."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "score_mesh_regularity.py"
spec = importlib.util.spec_from_file_location("score_mesh_regularity", SCRIPT)
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)


def _mesh(points, rows):
    points = np.asarray(points, float)
    return SimpleNamespace(points=np.c_[points, np.zeros(len(points))], connectivity_list=np.array(rows))


def _grid(n, step=1.0):
    """n x n squares, and the same squares cut into triangles (padded rows)."""
    points = [(step * x, step * y) for y in range(n + 1) for x in range(n + 1)]
    quads = [(i, i + 1, i + n + 2, i + n + 1) for y in range(n) for i in range(y * (n + 1), y * (n + 1) + n)]
    tris = [t for a, b, c, d in quads for t in ((a, b, c, a), (a, c, d, d))]
    return _mesh(points, tris), _mesh(points, quads)


def test_square_grid_is_regular():
    s = reg.score(*_grid(4))
    assert (s["quads"], s["x tri/2"], s["val4 %"]) == (16, 1.0, 100.0)
    assert (s["minq"], s["medq"], s["<0.2"], s["ncvx"], s["lost"]) == (1.0, 1.0, 0, 0, 0)
    assert s["short %"] == 0.0 and s["fit %"] == 100.0 and s["area %"] == pytest.approx(0)


def test_edges_are_measured_against_the_input_size():
    coarse, _ = _grid(2)
    _, fine = _grid(8, 0.25)
    # Input edges are 1 or sqrt(2) long, so the wanted size is over 1 everywhere.
    assert reg.score(coarse, fine)["short %"] == 100.0


def test_long_edges_are_counted():
    fine, _ = _grid(8, 0.25)
    _, coarse = _grid(2)
    s = reg.score(fine, coarse)
    assert (s["short %"], s["fit %"], s[">1.4 %"], s[">2 %"]) == (0.0, 0.0, 100.0, 100.0)
    # An edge of 0.5 is between 1.4 and 2 times the size, which is 0.25 to 0.36.
    s = reg.score(fine, _grid(4, 0.5)[1])
    assert s[">1.4 %"] == 100.0 and s[">2 %"] == 0.0


def test_a_saved_result_without_a_column_can_still_be_compared():
    row = reg.table([("old", {"m": {"quads": 1}}), ("new", {"m": {"quads": 2}})]).splitlines()[-1]
    assert row.startswith("| m | 1 / 2 | - / - |")


def test_valence_counts_inner_nodes_only_and_ignores_padding():
    hexagon = [(np.cos(a), np.sin(a)) for a in np.arange(6) * np.pi / 3]
    points = [*hexagon, (0, 0)]
    three = [[0, 1, 2, 6], [2, 3, 4, 6], [4, 5, 0, 6]]
    assert reg.valences(reg.polygons(three)) == {6: 3}
    fan = [[k, (k + 1) % 6, 6, k] for k in range(6)]
    assert reg.valences(reg.polygons(fan)) == {6: 6}
    assert reg.polygons([[4, 5, 6, -1]]) == [[4, 5, 6]]
    s = reg.score(_mesh(points, fan), _mesh(points, three))
    assert (s["val4 %"], s["x tri/2"], s["lost"]) == (0.0, 1.0, 0)


def test_dart_and_lost_boundary_node_are_counted():
    tri = _mesh([(0, 0), (2, 0), (2, 2), (0, 2), (1, 0)], [[0, 4, 3], [4, 1, 2], [4, 2, 3]])
    whole = _mesh([(0, 0), (2, 0), (2, 2), (0, 2)], [[0, 1, 2, 3]])
    s = reg.score(tri, whole)
    assert (s["lost"], s["ncvx"]) == (1, 0) and s["area %"] == pytest.approx(0)
    dart = _mesh([(0, 0), (2, 0), (0.5, 0.5), (0, 2)], [[0, 1, 2, 3]])
    s = reg.score(tri, dart)
    assert (s["ncvx"], s["<0.2"], s["lost"]) == (1, 1, 2) and s["area %"] == pytest.approx(-75)


def test_command_line_saves_and_compares(tmp_path, capsys):
    out = tmp_path / "a.json"
    assert reg.main(["structured", "--mode", "preserve", "--json", str(out)]) == 0
    assert reg.main(["--compare", str(out), str(out)]) == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert last.startswith("| structured | ") and last.count(" / ") == len(reg.COLUMNS)
