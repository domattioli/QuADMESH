# QuADMESH

QuADMESH is a Python port of QuADMESH+, a layer-ordered algorithm that converts triangular meshes into quadrilateral meshes for 2D shallow-water models. The maintained package is Python. The original MATLAB implementation is frozen for reference.

## Hard rules

The QuADMESH+ faithfulness invariant is non-negotiable: `tri2quad` must leave zero interior residual triangles. An interior residual triangle has no domain-boundary edge. Boundary triangles may remain in intermediate or explicitly configured output. `tests/test_no_interior_tris.py` enforces this invariant.

`method="quadmesh+"` is the canonical and default method. `method="layered"` is its supported alias. The removed `"matching"` and `"faithful"` values must raise `ValueError`.

The per-layer implementation is named `_quadmesh_plus_per_layer`. Do not use "faithful" as a method name. It may describe port fidelity.

## Repository layout

- `src/quadmesh/`: maintained Python package and CLI.
- `src/quadmesh/quad_prep.py`: pre-quadrangulation triangle smoother `smooth_for_quadrangulation` (moved from ADMESH 2026-11-11).
- `src/quadmesh/quad_layers.py`: offset-layer quad-ready meshing, prototype (moved from ADMESH 2026-11-11).
- `tests/`: pytest suite and fixture provisioning support.
- `docs/MAPPING.md`: MATLAB-to-Python function map and CHILmesh integration notes.
- `archive/matlab/`: frozen MATLAB reference. It is not installable.
- `scripts/`: setup, fixture, benchmark, diagnostic, and repository health tools.

## Setup, test, and run

```bash
bash scripts/dev_setup.sh
. .venv/bin/activate
pytest tests/
python -m quadmesh.cli input.14 -o output.14
```

`scripts/dev_setup.sh` creates `.venv` and installs `quadmesh[dev]`, which pulls `chilmesh>=1.5.5` from PyPI. To develop against a local CHILmesh checkout, set `QUADMESH_CHILMESH_SRC=<path>` (for example `../CHILmesh`); the script then editable-installs that checkout. This override is optional.

## Testing and data

Valence `.14` fixtures are fetched into the gitignored `tests/fixtures/meshes/` and checked against pinned SHA-256 hashes. Without access, Valence-dependent tests skip. The provisioning protocol and token handling are in `tests/fixtures/README.md`. To use `VALENCE_TOKEN` from a local `.env`, use the `use-env-secret` skill; never put the token on a command line.

## Project conventions

CHILmesh is an external dependency. Use its public APIs, including `ccw_edges_around_vert` and `CHILmesh(compute_adjacencies=...)`. The previously filed CHILmesh API issues are closed; do not re-file them. `two_part_smoother` is deprecated in favor of `fem_smoother`. The `tri2quad(aggressive=)` option is reserved for future integration with `merge_elements`.

Use `docs/MAPPING.md` to check MATLAB parity and current port coverage before changing algorithm behavior.

## Governance

This repo is a downstream consumer of `domattioli/DomI`; universal rules live in DomI `.claude/policies/`. `scripts/instructions_on_start.sh` checks `.domi-pin` drift at session start. During spec-kit work, artifacts live in local `.specify/` and `specs/`; the final implementation task moves them to DomI `specs/consumers/quadmesh/`.
