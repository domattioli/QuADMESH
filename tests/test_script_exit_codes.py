"""Scripts tell the truth about what they did, without a token or network."""
from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
import tarfile
import types
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def fetch(monkeypatch):
    """fetch_fixtures.main whose provision step only returns ``fetch.results``."""
    mod = _load("fetch_fixtures")
    calls = []

    def exec_module(provision_module):
        provision_module.provision = lambda: calls.append(1) or mod.results

    class Spec:
        loader = types.SimpleNamespace(exec_module=exec_module)

    monkeypatch.setattr(mod.importlib.util, "spec_from_file_location", lambda *a: Spec)
    monkeypatch.setattr(mod.importlib.util, "module_from_spec",
                        lambda spec: types.SimpleNamespace())
    mod.calls = calls
    return mod


def test_help_does_not_start_the_download(fetch, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["fetch_fixtures.py", "--help"])
    fetch.results = {"Block_O.14": "present"}
    with pytest.raises(SystemExit) as exc:
        fetch.main()
    assert exc.value.code == 0 and not fetch.calls
    assert "usage" in capsys.readouterr().out


@pytest.mark.parametrize("status,code,message", [
    ("present", 0, ""), ("fetched", 0, ""), ("fetched-chilmesh", 0, ""),
    ("skip: no VALENCE_TOKEN", 1, "nothing provisioned"), ("error: hash", 1, "1 error(s)"),
])
def test_exit_code_says_whether_a_mesh_is_in_place(
        fetch, capsys, monkeypatch, status, code, message):
    monkeypatch.setattr(sys, "argv", ["fetch_fixtures.py"])
    fetch.results = {"Block_O.14": status, "other.14": "skip: no VALENCE_TOKEN"}
    assert fetch.main() == code
    assert message in capsys.readouterr().err


def test_size_drift_report_does_not_swap_a_missing_mesh_for_another(monkeypatch, capsys):
    mod = _load("size_drift_report")
    monkeypatch.setattr(sys, "argv", ["size_drift_report.py", "no-such-mesh.14"])
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 2
    assert "no-such-mesh.14" in capsys.readouterr().err


def _dist(path: Path, *sdist_names: str) -> Path:
    path.mkdir()
    with tarfile.open(path / "q-1.tar.gz", "w:gz") as tar:
        for name in sdist_names:
            tar.addfile(tarfile.TarInfo(f"q-1/{name}"), io.BytesIO(b""))
    with zipfile.ZipFile(path / "q-1.whl", "w") as wheel:
        wheel.writestr("quadmesh/__init__.py", "")
    return path


def test_dist_check_fails_on_cpp_and_on_an_unreadable_archive(tmp_path):
    def run(folder):
        cmd = ["bash", str(SCRIPTS / "check_no_cpp_in_dist.sh"), str(folder)]
        return subprocess.run(cmd, capture_output=True, text=True).returncode

    clean = _dist(tmp_path / "clean", "src/a.py")
    assert run(clean) == 0
    assert run(_dist(tmp_path / "cpp", "cpp/a.cc")) == 1
    (clean / "broken-1.tar.gz").write_bytes(b"not an archive")
    assert run(clean) not in (0, 1)
