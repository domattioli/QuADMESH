<h1 align="center">
  <img src="https://raw.githubusercontent.com/domattioli/QuADMESH/v0.3.0/videos/quadmesh_logo.gif" alt="QuADMESH logo: triangles in, quads out" width="680">
</h1>

<p align="center">
  <strong>A Quadrangular ADvanced, automatic unstructured MESH generator for 2D shallow-water models.</strong><br>
  Python port of the MATLAB library 'QuADMESH+' <a href="https://doi.org/10.5281/zenodo.23607233">
    <img src="https://img.shields.io/badge/Thesis-QuADMESH-ba0c2f?style=flat-square&logo=book&logoColor=white&labelColor=cfd4d8" alt="QuADMESH Thesis"></a> 
</p>

<p align="center">
  <strong><a href="https://scholar.google.com/citations?user=IBFSkOcAAAAJ&hl=en">Dominik Mattioli</a><sup>1†</sup>, <a href="https://scholar.google.com/citations?user=mYPzjIwAAAAJ&hl=en">Ethan Kubatko</a><sup>2</sup></strong><br>
  <sup>†</sup>Corresponding author | <sup>1</sup>Unaffiliated | <sup>2</sup>Ohio State University (<a href="https://ceg.osu.edu/computational-hydrodynamics-and-informatics-laboratory"><img src="https://img.shields.io/badge/The CHIL-a7b1b7?labelColor=ba0c2f&logo=data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI+PHJlY3QgeD0iNCIgeT0iMiIgd2lkdGg9IjE2IiBoZWlnaHQ9IjIwIiByeD0iNyIgZmlsbD0iI2ZmZmZmZiIvPjxyZWN0IHg9IjguNSIgeT0iNyIgd2lkdGg9IjciIGhlaWdodD0iMTAiIHJ4PSIzIiBmaWxsPSIjYmEwYzJmIi8+PC9zdmc+" alt="CHIL"></a>)
</p>

- Converts an existing shallow-water triangulation into quadrilaterals: it merges adjacent triangles and adds points where that is needed.
- Has [two modes](#two-modes): the default works like the MATLAB code, and `--preserve-boundary` keeps every boundary vertex of the input. In both, every node takes its depth from the input mesh.
- Never returns an interior triangle (one without an edge on the domain boundary): `run_pipeline` raises `InteriorTriangleError` instead, and the message says what to check.
- Returns only quadrilaterals by default. A triangle can stay at the boundary only if you read the mesh with `compute_layers=False`.
- The original MATLAB code is no longer maintained and is frozen under [`archive/matlab`](https://github.com/domattioli/quadmesh/tree/development/archive/matlab).

<p align="center">
  <a href="https://pypi.org/project/quadmesh/"><img src="https://img.shields.io/pypi/v/quadmesh.svg?label=PyPI" alt="PyPI version"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+"></a>
  <a href="https://github.com/domattioli/QuADMESH/actions/workflows/tests.yml"><img src="https://github.com/domattioli/QuADMESH/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <a href="https://github.com/domattioli/QuADMESH/issues"><img src="https://img.shields.io/github/issues/domattioli/QuADMESH.svg" alt="Open issues"></a>
  <a href="https://doi.org/10.5281/zenodo.20350483"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.20350483.svg" alt="DOI"></a>
  <a href="https://github.com/domattioli/QuADMESH/blob/v0.3.0/LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License"></a>
</p>

## Table of Contents

1. [Status & Roadmap](#1-status--roadmap)
2. [Installation](#2-installation)
3. [Quick Start](#3-quick-start)
4. [Meshes from the Valence registry](#4-meshes-from-the-valence-registry)
5. [Limitations](#5-limitations)
6. [Documentation](#6-documentation)
7. [Citation](#7-citation)
8. [Related Projects](#8-related-projects)
9. [Contributing & Contact](#9-contributing--contact)
10. [License](#10-license)

## 1. Status & Roadmap

Current release: 0.3.0; see [CHANGELOG](https://github.com/domattioli/QuADMESH/blob/v0.3.0/CHANGELOG.md).

- **Now:** boundary-layer quality ([#90](https://github.com/domattioli/QuADMESH/issues/90)).
- **Next:** boundary-type-aware layer seeding ([#77](https://github.com/domattioli/QuADMESH/issues/77)); a MATLAB parity oracle ([#116](https://github.com/domattioli/QuADMESH/issues/116)); wire `tri2quad(aggressive=)` to CHILmesh `merge_elements`.
- **Later:** parallelization ([#38](https://github.com/domattioli/QuADMESH/issues/38)); evaluate a C++ or Rust backend; integration with ADMESH and CHILmesh.

[Back to top](#table-of-contents)

## 2. Installation

Needs Python 3.11 or newer; pip installs CHILmesh too.

```bash
pip install quadmesh
```

[Back to top](#table-of-contents)

## 3. Quick Start

```bash
quadmesh input.14 -o output.14
```

Useful flags (all of them: `quadmesh --help`):

- `--polygon area.csv`: outputs only the triangles with a vertex inside this polygon (X,Y per row), converted.
- `--no-post-process` skips cleanup and smoothing, `--n-smooth-iter 0` skips smoothing only.
- `--preserve-boundary`: keeps coast and islands as they are, see [Two modes](#two-modes).

The same conversion in Python:

```python
from chilmesh import CHILmesh
from quadmesh import run_pipeline
tri = CHILmesh.read_from_fort14("input.14")
quad = run_pipeline(tri)
quad.write_to_fort14("output.14")
```

### Two modes

| | Default | `preserve_boundary=True`, `--preserve-boundary` |
|---|---|---|
| Boundary vertices of the input | the cleanup may delete some, as in MATLAB; 263 of 11,802 lost | all kept |
| Quads | 79,848 | 78,073 |
| Inner vertices with four quads | 79.8 % | 89.8 % |
| Edges shorter than half the input size | 2.9 % | 1.2 % |
| Median quality | 0.927 | 0.957 |
| Quads with quality below 0.2 | 12 | 11 |
| Quads that are not convex | 0 | 0 |
| Run time | 1 | about 3 |

Sums over 30 meshes of the Valence registry with 152,791 triangles. Quality is the sine of the worst corner of a quad (1 for a rectangle). "Median quality" is the mean of the 30 mesh medians, weighted by the number of quads.

- Take the default for a fast run, or when results should be closest to the MATLAB code. The command prints how many boundary vertices were lost.
- Take `--preserve-boundary` (Python: `run_pipeline(tri, preserve_boundary=True)`) when the coast must stay exact, or when you want more regular quads and fewer short edges and can wait longer.

[Back to top](#table-of-contents)

## 4. Meshes from the Valence registry

Not needed for your own mesh. More test meshes are available through Valence, a mesh service that needs a token.

1. Sign in with GitHub at https://valence-api.iqh766c2.workers.dev .
2. A GitHub account at least 30 days old gets a token at once. The page shows it once; copy it then.
3. A token allows 500 downloads per day (reset at midnight UTC) and expires after one year.
4. Write the line `VALENCE_TOKEN=<your token>` into a local file `.env`, not into a command. Do not commit this file.

```bash
set -a; . ./.env; set +a; quadmesh --from-registry Block_O.14 -o out.14
```

[Back to top](#table-of-contents)

## 5. Limitations

- Does not generate meshes from scratch. The input must hold triangles only; a mesh that already has quads is refused (`ValueError`, exit code 2 of the command).
- The conversion adds points, some of them on the boundary. Post-processing also moves and merges interior vertices.
- The nodes get new numbers, so the output has no open or land boundary segments (NOPE and NBOU blocks). Define these segments again before you run a model. The command warns about this, `run_pipeline` does not.
- Quads along the boundary have the lowest quality ([#90](https://github.com/domattioli/quadmesh/issues/90)). A quad with a corner of 180 degrees or more can stay; a `RuntimeWarning` says how many.
- By default the cleanup may delete boundary vertices. `--preserve-boundary` prevents that, but takes about two to five times as long, and up to seven times where tiny triangles lie next to large ones.

[Back to top](#table-of-contents)

## 6. Documentation

- [Algorithm](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/algorithm.md) and [MATLAB mapping](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/MAPPING.md)
- [Python quickstart](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/python-quickstart.md) and [repository layout](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/repository-layout.md)
- [Performance and benchmarks](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/benchmarks/README.md) (`quadmesh-bench`, diagnostics)

[Back to top](#table-of-contents)

## 7. Citation

**Algorithm and theory** (cite the original thesis):

> Mattioli, DO (2017). QuADMESH+: A Quadrangular ADvanced Mesh Generator for Hydrodynamic Models. The Ohio State University, OhioLINK - Electronic Theses and Dissertations Center. Master's Thesis. http://rave.ohiolink.edu/etdc/view?acc_num=osu1500627779532088

A corrected PDF of the thesis, with every cross-reference and citation resolved, is archived at https://doi.org/10.5281/zenodo.23607233. The OhioLINK copy prints `??` for figure, chapter and citation references.

**This software** (cite the Zenodo release):

> Mattioli, DO, Kubatko, EJ (2026). QuADMESH: A Quadrangular ADvanced, automatic unstructured MESH generator for 2D shallow-water models. Zenodo. https://doi.org/10.5281/zenodo.20350483

The DOI resolves to the latest release; version DOIs are on the [Zenodo record](https://doi.org/10.5281/zenodo.20350483).

[Back to top](#table-of-contents)

## 8. Related Projects

- [ADMESH](https://github.com/domattioli/ADMESH): Python port of the ADMESH adaptive mesh generator. <a href="https://github.com/domattioli/ADMESH"><img src="https://img.shields.io/pypi/v/admesh2D?label=ADMESH&color=9ae6b4&labelColor=2f855a&logo=data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjZmZmZmZmIiBzdHJva2Utd2lkdGg9IjEuNSIgc3Ryb2tlLWxpbmVqb2luPSJyb3VuZCIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIj48cGF0aCBkPSJNMiAyMSBMMTIgMiBMMjIgMjEgWiBNMTIgMiBMNyAyMSBNMTIgMiBMMTcgMjEgTTcgMjEgTDEyIDEyIEwxNyAyMSBNMTIgMTIgTDEyIDIiLz48L3N2Zz4=" alt="ADMESH PyPI version"></a>
- [CHILmesh](https://github.com/domattioli/CHILmesh): mesh data structure, smoother, and quality analysis. <a href="https://github.com/domattioli/CHILmesh"><img src="https://img.shields.io/pypi/v/chilmesh?label=CHILmesh&color=caf0f8&labelColor=0077b6&logo=data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCIgZmlsbD0ibm9uZSIgc3Ryb2tlPSIjZmZmZmZmIiBzdHJva2Utd2lkdGg9IjEuOCIgc3Ryb2tlLWxpbmVjYXA9InJvdW5kIj48cGF0aCBkPSJNMSA4IHEzIC00IDYgMCB0NiAwIHQ2IDAgdDYgMCBNMSAxMyBxMyAtNCA2IDAgdDYgMCB0NiAwIHQ2IDAgTTEgMTggcTMgLTQgNiAwIHQ2IDAgdDYgMCB0NiAwIi8%2BPC9zdmc%2B" alt="CHILmesh PyPI version"></a>

[Back to top](#table-of-contents)

## 9. Contributing & Contact

See [CONTRIBUTING.md](https://github.com/domattioli/QuADMESH/blob/v0.3.0/CONTRIBUTING.md). To share a mesh, see [docs/share-your-mesh.md](https://github.com/domattioli/QuADMESH/blob/v0.3.0/docs/share-your-mesh.md).

Dominik Mattioli (repo owner): [GitHub](https://github.com/domattioli) | Ethan J. Kubatko: [OSU profile](https://people.engineering.osu.edu/people/kubatko.3)

[Back to top](#table-of-contents)

## 10. License

Licensed under the Apache License 2.0 (`LICENSE`, `NOTICE`), commercial use included. Versions up to 0.2.6 keep their old terms. The dependency CHILmesh has its own license; its versions 1.6.0 to 1.9.0 are for noncommercial use only. The owner asks you not to train AI models on this code: a request, not a condition (`AI-TRAINING.md`).

[Back to top](#table-of-contents)
