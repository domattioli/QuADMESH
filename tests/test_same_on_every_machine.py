"""The last digit of a square root or an angle depends on the processor and on
the math library. It must not decide between two equally good choices: the same
mesh would then get other quads on another machine.

The tests change the last digit at random, as another machine would.
"""
from __future__ import annotations

import importlib
import math
import pkgutil
from pathlib import Path

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

import quadmesh
from quadmesh import run_pipeline, tri2quad

BUNDLED = Path(chilmesh.__file__).parent / "data"
CELLS = Path(__file__).resolve().parent / "fixtures" / "fan_cells"
MESHES = ["annulus_200pts.fort.14", "donut_domain.fort.14", "admesh_tri_h7.62_constant.npz"]
RUNS = {
    "sweep": lambda m: tri2quad(m, convex_quads=False),
    "sweep, fans": lambda m: tri2quad(m, convex_quads=False, fan_valence4=True),
    "default": run_pipeline,
    "boundary kept": lambda m: run_pipeline(m, preserve_boundary=True),
}


def _load(name: str) -> CHILmesh:
    if name.endswith(".npz"):
        d = np.load(CELLS / name)
        xy = np.asarray(d["points"], dtype=float)[:, :2]
        return CHILmesh(connectivity=np.asarray(d["elements"], dtype=int)[:, :3],
                        points=np.c_[xy, np.zeros(len(xy))])
    return CHILmesh.read_from_fort14(BUNDLED / name)


# Everything whose last digit depends on the processor, the math library or the BLAS.
SHAKEN = {"hypot", "arccos", "arctan2", "norm", "sqrt", "sin", "cos", "arcsin", "dot", "cross", "einsum",
          "acos", "atan2"}


class _OtherMachine:
    """numpy or math with another last digit in lengths, angles and products."""

    def __init__(self, seed: int, part=np) -> None:
        self._rng, self._part = np.random.default_rng(seed), part

    def __getattr__(self, name: str):
        found = getattr(self._part, name)
        if name == "linalg":
            other = _OtherMachine(0, found)
            other._rng = self._rng
            return other
        return self.shake(found) if name in SHAKEN else found

    def shake(self, found):
        def shaken(*args, **kwargs):
            value = found(*args, **kwargs)
            if np.asarray(value).dtype != float:
                return value
            value = value * (1.0 + self._rng.integers(-1, 2, np.shape(value)) * np.finfo(float).eps)
            return value if np.ndim(value) else float(value)

        return shaken


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("name", MESHES)
def test_last_digit_does_not_change_the_quads(name, run, monkeypatch):
    want = RUNS[run](_load(name))
    parts = [importlib.import_module(f"quadmesh.{m.name}") for m in pkgutil.iter_modules(quadmesh.__path__)
             if m.name != "__main__"]
    # ``np`` and ``math`` as modules, and functions taken from ``math`` by name.
    whole = [(p, k, m) for p in parts for k, m in (("np", np), ("math", math)) if getattr(p, k, None) is m]
    single = [(p, k) for p in parts for k in SHAKEN
              if hasattr(math, k) and getattr(p, k, None) is getattr(math, k)]
    assert len(whole) > 10
    assert ("quadmesh._regular", "hypot") in {(p.__name__, k) for p, k in single}
    for seed in (1, 2, 3):
        for part, key, module in whole:
            monkeypatch.setattr(part, key, _OtherMachine(seed, module))
        for part, key in single:
            monkeypatch.setattr(part, key, _OtherMachine(seed).shake(getattr(math, key)))
        got = RUNS[run](_load(name))
        np.testing.assert_array_equal(got.connectivity_list, want.connectivity_list)
        np.testing.assert_allclose(got.points, want.points, rtol=0, atol=1e-9)
