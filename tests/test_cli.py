"""CLI smoke test. Verify the `quadmesh` entry point reads + writes fort.14."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import chilmesh
from chilmesh import CHILmesh
from quadmesh import cli

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "meshes"


def test_cli_runs(tmp_path):
    """End-to-end CLI: read .14, run pipeline, write .14, reload."""
    input_path = FIXTURE_DIR / "Test_Case_1.14"
    if not input_path.exists():
        pytest.skip(f"fixture missing: {input_path}")
    output_path = tmp_path / "out.14"

    result = subprocess.run(
        [sys.executable, "-m", "quadmesh.cli", str(input_path),
         "-o", str(output_path), "--n-smooth-iter", "0"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}"
    assert output_path.exists()
    # Re-load to verify it's a valid fort.14.
    reloaded = CHILmesh.read_from_fort14(output_path)
    assert reloaded.n_elems > 0


@pytest.mark.parametrize("flags, keeps", [
    ([], False), (["--preserve-boundary"], True), (["--no-preserve-boundary"], False)])
def test_cli_keeps_every_boundary_vertex_only_when_asked(tmp_path, flags, keeps):
    import numpy as np
    from importlib import resources
    from scipy.spatial import cKDTree

    src = tmp_path / "in.14"
    src.write_bytes(
        resources.files("chilmesh").joinpath("data", "donut_domain.fort.14").read_bytes()
    )
    out = tmp_path / "out.14"
    result = subprocess.run(
        [sys.executable, "-m", "quadmesh.cli", str(src), "-o", str(out), *flags],
        capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, f"stderr: {result.stderr}"
    m = CHILmesh.read_from_fort14(src)
    q = CHILmesh.read_from_fort14(out)
    idx = np.unique(m.edge2vert(m.boundary_edges()).ravel()).astype(int)
    b = m.points[idx, :2]
    tol = 1e-9 * np.linalg.norm(m.points[:, :2].max(0) - m.points[:, :2].min(0))
    d, _ = cKDTree(q.points[:, :2]).query(b)
    lost = int((d > tol).sum())
    assert (lost == 0) == keeps
    (line,) = [ln for ln in result.stdout.splitlines() if ln.startswith("boundary: ")]
    assert ("all 100 boundary vertices" in line) if keeps else (f"{lost} of the 100" in line and "--preserve-boundary" in line)


def test_loss_on_a_wall_is_counted_for_each_side():
    """Two squares touch along x = 1, and each has its own vertices there. The output
    lacks the middle vertex of one side, which a search for the nearest point misses."""
    from quadmesh.benchmark._metrics import boundary_preservation
    from quadmesh.cleanup_boundary_quads import count_lost_points

    left = [(0, 0), (1, 0), (1, 0.5), (1, 1), (0, 1)]
    right = [(1, 0), (2, 0), (2, 1), (1, 1), (1, 0.5)]
    before = np.array(left + right, float)
    tris = [(0, 1, 2), (0, 2, 4), (2, 3, 4), (5, 6, 9), (6, 7, 9), (7, 8, 9)]
    rows = np.array([(0, 1, 2, 4), (2, 3, 4, 4), (5, 6, 7, 8)])
    out = CHILmesh(rows, np.c_[before[[0, 1, 2, 3, 4, 5, 6, 7, 8]], np.zeros(9)])
    assert count_lost_points(out, before) == 1
    assert boundary_preservation(before, tris, before, rows) == (1, 0)


DATA_DIR = Path(chilmesh.__file__).parent / "data"
DONUT = DATA_DIR / "donut_domain.fort.14"


def _write_grid(path: Path, n: int = 6, depth=lambda x, y: 3 * x + 7 * y + 2,
                tail: str = "0\n0\n0\n0\n") -> Path:
    """Right-triangle grid of n x n cells on a slightly bent lattice."""
    ids = np.arange((n + 1) ** 2).reshape(n + 1, n + 1) + 1
    lines = []
    for j in range(n + 1):
        for i in range(n + 1):
            x, y = i + 0.1 * np.sin(2.0 * j), j + 0.1 * np.sin(3.0 * i)
            lines.append(f"{ids[j, i]} {x:.10f} {y:.10f} {depth(x, y):.10f}")
    elems = []
    for j in range(n):
        for i in range(n):
            a, b, c, d = ids[j, i], ids[j, i + 1], ids[j + 1, i + 1], ids[j + 1, i]
            elems += [(a, b, c), (a, c, d)]
    lines += [f"{k} 3 {a} {b} {c}" for k, (a, b, c) in enumerate(elems, 1)]
    path.write_text(f"grid\n{len(elems)} {(n + 1) ** 2}\n" + "\n".join(lines) + "\n" + tail)
    return path


def test_every_output_node_keeps_the_depth_of_the_input_surface(tmp_path):
    """Inserted nodes had depth 0 and smoothed nodes the depth of their old place."""
    out = tmp_path / "out.14"
    assert cli.main([str(_write_grid(tmp_path / "in.14")), "-o", str(out)]) == 0
    pts = CHILmesh.read_from_fort14(out).points
    # A plane is reproduced exactly by linear interpolation.
    assert np.abs(pts[:, 2] - (3 * pts[:, 0] + 7 * pts[:, 1] + 2)).max() < 1e-6


def test_constant_depth_stays_constant_on_bundled_mesh(tmp_path):
    src, out = CHILmesh.read_from_fort14(DONUT), tmp_path / "out.14"
    assert np.ptp(src.points[:, 2]) == 0 and src.points[0, 2] != 0
    assert cli.main([str(DONUT), "-o", str(out)]) == 0
    assert np.allclose(CHILmesh.read_from_fort14(out).points[:, 2], src.points[0, 2])


def test_input_that_already_holds_quads_is_refused(tmp_path, capsys):
    """Half of every input quad was dropped without a message."""
    first, second = tmp_path / "first.14", tmp_path / "second.14"
    assert cli.main([str(DONUT), "-o", str(first)]) == 0
    capsys.readouterr()
    assert cli.main([str(first), "-o", str(second)]) == 2
    assert "quadrilateral" in capsys.readouterr().err
    assert not second.exists()


@pytest.mark.parametrize("content", [
    b"", b"title only\n", b"grid\n2 4\n1 0 0 0\n2 1 0 0\n", b"\x00\xff\xfe junk", b"grid\nfoo bar\n",
])
def test_unreadable_input_is_a_message_and_exit_2(tmp_path, capsys, content):
    src, out = tmp_path / "in.14", tmp_path / "out.14"
    src.write_bytes(content)
    assert cli.main([str(src), "-o", str(out)]) == 2
    assert "cannot read" in capsys.readouterr().err
    assert not out.exists()


def test_missing_output_directory_is_found_before_the_conversion(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "run_pipeline", lambda *a, **k: pytest.fail("conversion ran"))
    assert cli.main([str(DONUT), "-o", str(tmp_path / "no" / "out.14")]) == 2
    assert "output directory not found" in capsys.readouterr().err
    assert cli.main([str(DONUT), "-o", str(tmp_path)]) == 2
    assert "is a directory" in capsys.readouterr().err


def test_failed_write_keeps_the_old_output(tmp_path, capsys, monkeypatch):
    out = tmp_path / "out.14"
    out.write_text("previous result")

    def half_write(self, path, *args, **kwargs):
        Path(path).write_text("half a me")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(CHILmesh, "write_to_fort14", half_write)
    assert cli.main([str(DONUT), "-o", str(out), "--no-post-process"]) == 1
    assert "No space left" in capsys.readouterr().err
    assert out.read_text() == "previous result"
    assert os.listdir(tmp_path) == ["out.14"]


def test_output_may_be_the_input_file_through_a_symlink(tmp_path):
    src, link = _write_grid(tmp_path / "in.14"), tmp_path / "link.14"
    link.symlink_to(src)
    src.chmod(0o640)
    assert cli.main([str(src), "-o", str(link), "--no-post-process"]) == 0
    assert link.is_symlink() and src.stat().st_mode & 0o777 == 0o640
    assert CHILmesh.read_from_fort14(src).type != "Triangular"


def test_polygon_header_row_and_comments_are_optional(tmp_path):
    ring = "-1,-1\n7,-1\n7,7\n-1,7\n"
    sizes = []
    src = _write_grid(tmp_path / "in.14")
    for k, text in enumerate((ring, "x,y\n" + ring, "\ufeff# mask\nX,Y\n" + ring)):
        poly, out = tmp_path / f"p{k}.csv", tmp_path / f"o{k}.14"
        poly.write_text(text, encoding="utf-8")
        assert cli.main([str(src), "-o", str(out), "--polygon", str(poly)]) == 0
        sizes.append(CHILmesh.read_from_fort14(out).n_elems)
    assert len(set(sizes)) == 1


@pytest.mark.parametrize("text,code", [
    (None, 2), ("x,y\n0,0\n1,1\n", 2), ("0,0\n1,oops\n2,2\n", 2),
    ("100,100\n101,100\n101,101\n", 1),  # valid, but holds no triangle
])
def test_bad_polygon_is_a_message(tmp_path, capsys, text, code):
    poly, out = tmp_path / "p.csv", tmp_path / "out.14"
    if text is not None:
        poly.write_text(text)
    assert cli.main([str(DONUT), "-o", str(out), "--polygon", str(poly)]) == code
    assert capsys.readouterr().err.startswith("quadmesh: ")
    assert not out.exists()


def test_negative_iteration_count_is_refused(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([str(DONUT), "-o", str(tmp_path / "o.14"), "--n-smooth-iter", "-1"])
    assert exc.value.code == 2
    assert "must be 0 or more" in capsys.readouterr().err


def test_dropped_boundary_segments_are_announced(tmp_path, capsys):
    tail = "1\n3\n3\n1\n2\n3\n1\n3\n3 0\n5\n6\n7\n"
    src, out = _write_grid(tmp_path / "in.14", tail=tail), tmp_path / "out.14"
    kinds = [s["kind"] for s in CHILmesh.read_from_fort14(src).boundary_segments]
    assert len(kinds) == 2 and kinds.count("open") == 1
    assert cli.main([str(src), "-o", str(out)]) == 0
    assert "1 open and 1 land/flow boundary segments" in capsys.readouterr().err
    assert not CHILmesh.read_from_fort14(out).boundary_segments
