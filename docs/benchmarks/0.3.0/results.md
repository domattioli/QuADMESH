### Block_O.14

| Adapter | Status | Elems | Quad % | Resid tris (int/bnd) | Skew mean | Skew min | Skew std | % < 0.3 | Concave quads | Time (s) | Bnd verts lost | Bnd verts added |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| quadmesh-plus | ok | 2657 | 100.0 | 0/0 | 0.790 | 0.227 | 0.143 | 0.3 | 0 | 1.49 | 8 | 12 |
| greedy recombination (baseline) | ok | 2888 | 80.5 | 435/127 | 0.691 | 0.194 | 0.128 | 0.3 | 0 | 0.44 | 0 | 0 |
| gmsh-blossom | not installed: gmsh executable not found; install the tool separately and put it on PATH; brew install gmsh or apt install gmsh (GPL, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |
| quadriflow | not installed: pyquadriflow not importable and quadriflow executable not found; install the tool separately and put it on PATH; pyquadriflow (extra bench-quadriflow, Linux/Windows) or quadriflow executable on PATH or QUADMESH_QUADRIFLOW (MIT, pre-alpha, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |

### annulus_200pts.fort.14

| Adapter | Status | Elems | Quad % | Resid tris (int/bnd) | Skew mean | Skew min | Skew std | % < 0.3 | Concave quads | Time (s) | Bnd verts lost | Bnd verts added |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| quadmesh-plus | ok | 400 | 100.0 | 0/0 | 0.532 | 0.262 | 0.179 | 12.0 | 0 | 2.42 | 18 | 40 |
| greedy recombination (baseline) | ok | 365 | 58.9 | 52/98 | 0.455 | 0.012 | 0.193 | 26.6 | 0 | 0.03 | 0 | 0 |
| gmsh-blossom | not installed: gmsh executable not found; install the tool separately and put it on PATH; brew install gmsh or apt install gmsh (GPL, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |
| quadriflow | not installed: pyquadriflow not importable and quadriflow executable not found; install the tool separately and put it on PATH; pyquadriflow (extra bench-quadriflow, Linux/Windows) or quadriflow executable on PATH or QUADMESH_QUADRIFLOW (MIT, pre-alpha, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |

### donut_domain.fort.14

| Adapter | Status | Elems | Quad % | Resid tris (int/bnd) | Skew mean | Skew min | Skew std | % < 0.3 | Concave quads | Time (s) | Bnd verts lost | Bnd verts added |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| quadmesh-plus | ok | 140 | 100.0 | 0/0 | 0.652 | 0.272 | 0.196 | 3.6 | 0 | 0.53 | 32 | 0 |
| greedy recombination (baseline) | ok | 169 | 63.3 | 7/55 | 0.574 | 0.111 | 0.186 | 7.7 | 0 | 0.02 | 0 | 0 |
| gmsh-blossom | not installed: gmsh executable not found; install the tool separately and put it on PATH; brew install gmsh or apt install gmsh (GPL, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |
| quadriflow | not installed: pyquadriflow not importable and quadriflow executable not found; install the tool separately and put it on PATH; pyquadriflow (extra bench-quadriflow, Linux/Windows) or quadriflow executable on PATH or QUADMESH_QUADRIFLOW (MIT, pre-alpha, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |

### structuredMesh1.14

| Adapter | Status | Elems | Quad % | Resid tris (int/bnd) | Skew mean | Skew min | Skew std | % < 0.3 | Concave quads | Time (s) | Bnd verts lost | Bnd verts added |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| quadmesh-plus | ok | 330 | 100.0 | 0/0 | 1.000 | 1.000 | 0.000 | 0.0 | 0 | 0.09 | 0 | 0 |
| greedy recombination (baseline) | ok | 330 | 100.0 | 0/0 | 1.000 | 1.000 | 0.000 | 0.0 | 0 | 0.03 | 0 | 0 |
| gmsh-blossom | not installed: gmsh executable not found; install the tool separately and put it on PATH; brew install gmsh or apt install gmsh (GPL, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |
| quadriflow | not installed: pyquadriflow not importable and quadriflow executable not found; install the tool separately and put it on PATH; pyquadriflow (extra bench-quadriflow, Linux/Windows) or quadriflow executable on PATH or QUADMESH_QUADRIFLOW (MIT, pre-alpha, requires user-installed tool) |  |  |  |  |  |  |  |  |  |  |  |

Tools: greedy-tri-merge built-in, quadmesh-plus 0.3.0. Date: 2026-12-25. quadmesh 0.3.0.
Reproduce: `quadmesh-bench --bundled --out docs/benchmarks/0.3.0`

Notes:

- Lost is the number of input boundary vertices with no match in the output boundary. Added is the number of new output boundary vertices. The layer sweep of QuADMESH+ adds boundary vertices.
- Greedy recombination pairs adjacent triangles greedily; it is a reference for comparison only.
- A "not installed" row means the executable was absent on the machine that produced this table: gmsh-blossom, quadriflow.
