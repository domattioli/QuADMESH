# How far edge lengths drift from the input size

The numbers on this page were measured with the experimental global matcher, which `tri2quad` uses for a mesh without layers, and not with the default layer sweep.

`scripts/size_drift_report.py` compares the edge lengths of the output with those of the input mesh. The size at an input vertex, `h_local`, is the mean length of the edges there. Each edge is divided by `h_local` of the input vertex nearest to its midpoint. A ratio from 0.5 to 2.0 means that the mesh keeps the input size within a factor of two at that place.

The stages are `input-tris` (the input), `post-tri2quad` (after `tri2quad_routine`) and `post-smooth` (after `post_process_routine`).

## Results (2026-07-23)

Test_Case_1, nearly uniform:

| stage | n_edges | p5 | p50 | p95 | mean | frac in [0.5,2.0] | min | max |
|---|---|---|---|---|---|---|---|---|
| input-tris | 3736 | 0.892 | 0.998 | 1.120 | 1.002 | 1.000 | 0.776 | 1.566 |
| post-tri2quad | 2535 | 0.886 | 0.996 | 1.120 | 1.000 | 0.999 | 0.361 | 1.562 |
| post-smooth | 2409 | 0.635 | 0.949 | 1.286 | 0.962 | 0.994 | 0.190 | 2.020 |

LakeErie_5k_500, graded from 5000 to 500:

| stage | n_edges | p5 | p50 | p95 | mean | frac in [0.5,2.0] | min | max |
|---|---|---|---|---|---|---|---|---|
| input-tris | 38179 | 0.788 | 0.999 | 1.230 | 1.003 | 1.000 | 0.603 | 1.732 |
| post-tri2quad | 25729 | 0.789 | 1.005 | 1.234 | 1.007 | 1.000 | 0.291 | 1.732 |
| post-smooth | 24444 | 0.620 | 0.951 | 1.345 | 0.963 | 0.990 | 0.161 | 2.314 |

Deleware_Bay_hmin_100_hmax_20000, graded with a contrast of 200 to 1:

| stage | n_edges | p5 | p50 | p95 | mean | frac in [0.5,2.0] | min | max |
|---|---|---|---|---|---|---|---|---|
| input-tris | 41157 | 0.820 | 0.996 | 1.193 | 1.002 | 1.000 | 0.493 | 2.074 |
| post-tri2quad | 27816 | 0.820 | 0.996 | 1.193 | 1.002 | 1.000 | 0.288 | 2.074 |
| post-smooth | 26482 | 0.634 | 0.952 | 1.330 | 0.963 | 0.992 | 0.170 | 3.671 |

- `tri2quad` hardly changes the distribution. It only adds a few short edges.
- The drift comes from post-processing. The median edge gets about 5 % shorter, and at most 1 % of the edges leave the range from 0.5 to 2.0. The smoother does not know the input size.
- The longest edge relative to the input (3.67) is on the mesh with the highest size contrast.

To bring the size into the smoothing, use `post_process_routine(truss_smooth=True, truss_fh=<size function>)`.

## Reproduce

```bash
python scripts/size_drift_report.py path/to/mesh.14
python scripts/size_drift_report.py --offline    # bundled meshes, no Valence needed
```
