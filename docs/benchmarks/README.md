# Performance and benchmarks

## ENPAC2003, the largest mesh in Valence

The times and quality numbers in this section are from QuADMESH 0.1.0; the current version gives others.

`ENPAC2003` is the Eastern North Pacific tidal grid with 531,680 triangles and 272,913 nodes. QuADMESH 0.1.0 with `chilmesh` 1.0.0 converted it into 274,321 quadrilaterals with zero interior residual triangles in 773 s (12.9 min) on a single thread.

<p align="center">
  <img src="../assets/enpac_global.png" alt="QuADMESH+ quadrilateral output over the full ENPAC2003 Eastern North Pacific domain" width="680">
</p>

### Phase timing

Single run, single thread, QuADMESH 0.1.0, `chilmesh` 1.0.0.

| Phase | Time (s) | Share |
|---|---|---|
| Load + half-edge initialization | 33.9 | 4.4% |
| `create_quad_domain` | 15.0 | 1.9% |
| `tri2quad_routine` (layer-ordered sweep) | 186.8 | 24.2% |
| `post_process_routine` (collapse + cleanup + FEM smooth) | 537.6 | 69.5% |
| **Total** | **773.3** | **100%** |

### Element quality

Skew quality from 0 to 1 (1 = an ideal square), from `element_quality(metric="skew")` of `chilmesh`, for the input triangles and the output quadrilaterals of the same run.

<p align="center">
  <img src="../assets/enpac_quality_hist.png" alt="ENPAC2003 element skew-quality histogram: input triangles versus QuADMESH+ output quadrilaterals" width="640">
</p>

| Metric | Input triangles | Output quads |
|---|---|---|
| Mean | 0.875 | 0.722 |
| Median | 0.897 | 0.783 |
| Minimum | 0.150 | 0.000 |
| Std. dev. | 0.081 | 0.241 |
| Fraction below 0.30 | 0.0% | 7.6% |

Of the 20,918 quads below 0.30, 20,888 are in layer 0, the band of elements on the boundary. In that layer 20.5% of the quads are below 0.30 and the mean skew is 0.552. Every other layer has a mean skew of at least 0.80, up to 0.967 in the innermost one. Of the low-quality quads, 93.0% have two or more edges on the domain boundary. The smoother cannot improve these, because it does not move boundary nodes. Issue [#90](https://github.com/domattioli/QuADMESH/issues/90) tracks this limit.

<p align="center">
  <img src="../assets/enpac_gulf_california.png" alt="QuADMESH+ output over the Gulf of California subset of ENPAC2003" width="640"><br>
  <em>QuADMESH+ output over the Gulf of California (subset of the ENPAC2003 domain).</em>
</p>

To measure your own mesh:

```bash
# time per phase and quality histogram
python scripts/bench_quadmesh_plus.py --mesh path/to/mesh.14

# low-quality quads by mesh layer and boundary contact
python scripts/diagnose_bad_quads.py --mesh path/to/mesh.14 --tag mymesh
```

## Compare methods with `quadmesh-bench`

`quadmesh-bench` runs several triangle-to-quad methods on the same mesh and prints one table per mesh. Each row reports element count, quad fraction, residual triangles (interior and boundary), skew mean, min and standard deviation, runtime, and the boundary vertices lost (input boundary vertices with no match in the output) and added (new output boundary vertices). A method that fails or is absent gets a row with its status; the run continues.

[`0.3.0/results.md`](0.3.0/results.md) holds the table for the four bundled meshes. **It is from 2026-10-10, before every boundary vertex was kept and every quad was made convex; the current version gives other numbers.**

Gmsh Blossom-Quad and QuadriFlow are marked "requires user-installed tool": they run as subprocesses of an executable you install, and nothing from either tool ships in this package. Neither has a measured row. QuadriFlow remeshes from a cross field and may move or drop boundary vertices. Its Python route (`pyquadriflow`, installed by `quadmesh[bench-quadriflow]` on Linux and Windows only) is pre-alpha and not verified here.

```bash
quadmesh-bench --list                                  # adapters and install routes
quadmesh-bench --bundled --out docs/benchmarks/0.3.0   # table for the bundled meshes
quadmesh-bench mesh.14 --disable gmsh-blossom          # skip an adapter
```

Set `QUADMESH_BENCH_DISABLE=name1,name2` to disable adapters for every run. `--strict` returns a non-zero exit code when any row is not `ok`.
