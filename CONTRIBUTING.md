# Contributing to QuADMESH

The project rules are in [`AGENTS.md`](AGENTS.md). The folders are listed in [docs/repository-layout.md](docs/repository-layout.md).

## Set up a dev environment

```bash
git clone https://github.com/domattioli/QuADMESH.git
cd QuADMESH
bash scripts/dev_setup.sh
. .venv/bin/activate
```

`scripts/dev_setup.sh` is the only supported setup path. It creates `.venv` and installs `quadmesh[dev]` with pytest, which pulls `chilmesh` from PyPI. To use a local CHILmesh checkout in place of the PyPI release, set `QUADMESH_CHILMESH_SRC=<path>`.

## Run the tests

```bash
pytest tests/                    # all tests except the slow ones
pytest tests/ --runslow          # slow tests too
pytest tests/test_cli.py -v      # one test file
```

The `.14` test meshes are not stored in the repository. Tests whose mesh is missing skip and print the reason. See [`tests/fixtures/README.md`](tests/fixtures/README.md) for how to get the meshes and how to handle the token.

## Branches and commits

- Work goes to `development`. Never push to `main` directly.
- Changes reach `main` through a pull request from `development`. CI runs the tests on it.
- Delete a branch after its merge.
- Commit format: `<type>: <imperative summary>`, with the type `fix`, `feat`, `docs`, `chore`, `refactor` or `test`. Example: `fix: correct quad-pair ordering in medial axis`. Do not use `wip`, `fixup!`, `tmp`, or other prefixes.

## Report and fix a bug

1. Open an issue with a reproduction (pytest output, `file:line` references, a sample mesh if possible). Use the templates in `.github/ISSUE_TEMPLATE/`.
2. Put the fix on a branch that references the issue.
3. Close the issue with one line of evidence (test run, commit SHA, or command output).

## Rules for the algorithm

- `method="quadmesh+"` must leave zero interior residual triangles (triangles with no boundary edge). `tests/test_no_interior_tris.py` checks this.
- Check [`docs/MAPPING.md`](docs/MAPPING.md) before you change the behavior. It maps the MATLAB functions to Python and lists the differences. The original MATLAB code is frozen in `archive/matlab/`.

## Share your mesh

If you have a fort.14 mesh you can share, see [docs/share-your-mesh.md](docs/share-your-mesh.md).
