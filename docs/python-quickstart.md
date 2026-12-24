# Python quickstart

For installation see the [README](../README.md).

## Convert a mesh

```python
from chilmesh import CHILmesh
from quadmesh import run_pipeline

tri = CHILmesh.read_from_fort14("mesh.14")
quad = run_pipeline(tri)
quad.write_to_fort14("out.14")
```

`run_pipeline(tri, preserve_boundary=True)` keeps every boundary vertex of the input; the default may delete some, as the MATLAB code does ([two modes](../README.md#two-modes)). It runs these steps:

1. `create_quad_domain`: select the triangles (whole mesh, or the part inside a polygon).
2. `tri2quad`: sweep the layers outward and merge pairs of triangles into quads.
3. Only with `preserve_boundary=True`: `even_out`, an internal step, to reduce flat boundary quads and irregular vertices ([algorithm, section 4.1](algorithm.md#41-with-every-boundary-vertex-kept-the-sweep-is-evened-out-first)).
4. `post_process`: doublet collapse, quad-vertex merge, boundary cleanup, smoothing.

If you call `tri2quad` and `post_process` yourself, step 3 is missing, so with `preserve_boundary=True` you get another mesh than from `run_pipeline`.

The output has no open or land boundary segments (NOPE and NBOU blocks). Define them again before you run a model.

## Command line

```bash
quadmesh mesh.14 -o out.14
quadmesh mesh.14 -o out.14 --preserve-boundary  # keep every boundary vertex
quadmesh mesh.14 -o out.14 --no-remove-edges    # do not collapse boundary quads
quadmesh mesh.14 -o out.14 --no-post-process    # stop after tri2quad
```

The functions and the MATLAB files they replace are listed in [MAPPING.md](MAPPING.md).
