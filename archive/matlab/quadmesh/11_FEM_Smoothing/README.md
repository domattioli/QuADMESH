# Two files are not here

`FEMSmooth.m` and `extdom_edges2.m` were part of this folder from the first commit (44da4fe, 2018-07-19) until 2026-12-24. They were removed because their origin, and so their license, is not known.

- `FEMSmooth.m` moves the vertices with one direct solve. Its header says "direct solve for smoothing triangulations edited by kjr,und 2017", and a comment says "Compute lds (whatever that is)". So at least its core was not written by the author of this library.
- `extdom_edges2.m` returns the boundary edges of a triangulation. No file of this library calls it, and its arguments `(t,p)` do not follow the style of the other files. It probably came with the same smoother.

We believe, but have not proved, that the code comes from OceanMesh2D, which is under GPL-3.0.

`PostProcessRoutine.m` still calls `FEMSmooth`, but inside a `try` block: without the file it prints a message and goes on with `MCSmooth` alone. `twoPartSmoother.m` calls `FEMSmoother`, a function that was not in this archive before the removal either.

The Python port uses `direct_smoother` of [CHILmesh](https://github.com/domattioli/CHILmesh) instead, which was written from the formula of Balendran (1999), and `boundary_edges()` of the same package.
