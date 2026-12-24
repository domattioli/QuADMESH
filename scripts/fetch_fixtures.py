#!/usr/bin/env python3
"""Provision QuADMESH test meshes from the domattioli/Valence registry into tests/fixtures/meshes/.

Requires VALENCE_TOKEN with Valence registry read access. Without it, only the
meshes that chilmesh bundles with the pinned bytes are copied.
Usage: python scripts/fetch_fixtures.py

Exit code: 0 if at least one mesh is in place, 1 if none is or on an error.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    """Provision test meshes and report results."""
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args(argv)
    mod_path = Path(__file__).resolve().parent.parent / "tests" / "_mesh_provision.py"
    spec = importlib.util.spec_from_file_location("_mesh_provision", mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    results = mod.provision()

    for name in sorted(results):
        print(f"{name}: {results[name]}")

    errors = {n: s for n, s in results.items() if s.startswith("error")}
    skipped = {n: s for n, s in results.items() if s.startswith("skip:")}
    present = {n: s for n, s in results.items() if s == "present"}
    # "fetched-chilmesh" is a bundled copy with the pinned bytes.
    fetched = {n: s for n, s in results.items() if s in ("fetched", "fetched-chilmesh")}

    if errors:
        print(f"\n{len(errors)} error(s)", file=sys.stderr)
        return 1

    if skipped and not present and not fetched:
        print(
            "\nno VALENCE_TOKEN with Valence read — nothing provisioned",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
