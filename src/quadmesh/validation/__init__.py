"""Mesh element validity checks (spec 007). See ``README.md`` in this package.

Not part of the public chilmesh API. Promotion to ``chilmesh.validate`` is tracked at issue #142.
"""
from quadmesh.validation.types import (
    InformationalNote,
    MeshValidityReport,
    Violation,
)
from quadmesh.validation.validator import validate_mesh_elements

__all__ = [
    "InformationalNote",
    "MeshValidityReport",
    "Violation",
    "validate_mesh_elements",
]
