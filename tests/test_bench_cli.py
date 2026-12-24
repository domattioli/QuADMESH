"""quadmesh-bench CLI exit codes and listing (spec 058)."""
from __future__ import annotations

import json
import os
import shlex

import pytest

import chilmesh
from quadmesh.benchmark import register
from quadmesh.benchmark._protocol import unregister
from quadmesh.benchmark.cli import main
from test_bench_runner import Missing

DONUT = os.path.join(os.path.dirname(chilmesh.__file__), "data", "donut_domain.fort.14")


@pytest.fixture
def missing():
    register(Missing)
    yield
    unregister(Missing.name)


def test_list(capsys):
    assert main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "quadmesh-plus" in out and "greedy-tri-merge" in out and "available" in out


def test_list_shows_disabled_and_hint(capsys, missing):
    assert main(["--list", "--disable", "greedy-tri-merge"]) == 0
    out = capsys.readouterr().out
    assert "greedy-tri-merge\tclean-room\tbase\tdisabled" in out
    assert "not installed: install fake-tool" in out


def test_unknown_adapter_exit_2(capsys):
    assert main([DONUT, "--adapters", "nope"]) == 2
    assert "known" in capsys.readouterr().err


def test_strict_exit_codes(missing):
    args = [DONUT, "--adapters", "greedy-tri-merge,fake-missing"]
    assert main(args) == 0
    assert main(args + ["--strict"]) == 1
    assert main([DONUT, "--adapters", "greedy-tri-merge", "--strict"]) == 0


def test_disable_and_show_disabled(capsys):
    args = [DONUT, "--adapters", "quadmesh-plus,greedy-tri-merge", "--disable", "greedy-tri-merge"]
    assert main(args) == 0
    assert "| greedy recombination (baseline) |" not in capsys.readouterr().out
    assert main(args + ["--show-disabled"]) == 0
    assert "| greedy recombination (baseline) | disabled" in capsys.readouterr().out


def test_out_writes_files(tmp_path):
    assert main([DONUT, "--adapters", "greedy-tri-merge", "--out", str(tmp_path)]) == 0
    assert (tmp_path / "results.md").exists() and (tmp_path / "results.json").exists()


def test_unreadable_mesh_is_a_message_and_exit_2(tmp_path, capsys):
    """Found before any adapter runs, so no finished row is thrown away."""
    broken = tmp_path / "broken.14"
    broken.write_text("title only\n")
    for path in (tmp_path / "missing.14", broken):
        assert main([DONUT, str(path), "--adapters", "greedy-tri-merge"]) == 2
        out, err = capsys.readouterr()
        assert str(path) in err and "cannot read mesh" in err
        assert out == ""


@pytest.mark.parametrize("limit", ["0", "-5", "nan", "soon"])
def test_time_limit_must_be_above_zero(limit, capsys):
    """With 0 every row was a timeout."""
    with pytest.raises(SystemExit) as stop:
        main([DONUT, "--adapters", "greedy-tri-merge", f"--timeout={limit}"])
    assert stop.value.code == 2
    assert "--timeout" in capsys.readouterr().err


def test_out_that_names_a_file_is_refused_before_the_run(tmp_path, capsys):
    taken = tmp_path / "results"
    taken.write_text("mine")
    assert main([DONUT, "--adapters", "greedy-tri-merge", "--out", str(taken)]) == 2
    out, err = capsys.readouterr()
    assert str(taken) in err and out == ""
    assert taken.read_text() == "mine"


def test_stored_command_can_be_run_again(tmp_path):
    """It is in both files, and a path with a space stays one argument."""
    out = tmp_path / "my results"
    args = [DONUT, "--adapters", "greedy-tri-merge", "--out", str(out)]
    assert main(args) == 0
    command = json.loads((out / "results.json").read_text())["command"]
    assert shlex.split(command) == ["quadmesh-bench", *args]
    assert command in (out / "results.md").read_text()
