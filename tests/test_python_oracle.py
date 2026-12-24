"""The stored oracle of the C++ port is what the Python sweep gives today.

``cpp/tests/test_python_oracle.cpp`` holds the C++ port to the same files. When
this test fails after a wanted change of the sweep, port the change to C++ and
run ``python tests/python_oracle/oracle.py write``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "python_oracle", Path(__file__).parent / "python_oracle" / "oracle.py")
oracle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oracle)


@pytest.mark.parametrize("path", oracle.case_paths(), ids=lambda p: p.stem)
def test_sweep_gives_the_stored_elements(path):
    case = oracle.load_case(path)
    assert set(case["stages"]) == set(oracle.STAGES)
    for stage in oracle.STAGES:
        got = oracle.convert(case["points"], case["triangles"], stage)
        assert oracle.difference(got, oracle.expected(case, stage)) == "", stage


def test_difference_names_the_first_changed_element():
    """The comparison itself sees a changed row and a moved point."""
    case = oracle.load_case(oracle.case_paths()[0])
    points, rows = oracle.expected(case, "core")
    assert oracle.difference((points, rows), (points, rows)) == ""
    turned = [rows[0], rows[1][1:] + rows[1][:1], *rows[2:]]
    assert oracle.difference((points, turned), (points, rows)).startswith("element 1 is")
    assert oracle.difference((points + 1e-6, rows), (points, rows)).startswith("a point is off")
