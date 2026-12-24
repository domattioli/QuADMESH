# Options for running QuADMESH in parallel

QuADMESH runs on one core. This page rates the ways to change that (issue [#38](https://github.com/domattioli/QuADMESH/issues/38)). Nothing here is implemented.

| Option | Effort | Gain |
|---|---|---|
| Convert many meshes at once, one process per mesh | low | high for batches of meshes |
| Vectorize the quality and validation checks with numpy | medium | medium, per mesh |
| Convert the separate regions of one layer in parallel | medium | small; only domains with holes or islands have such layers |
| Convert the separate parts of a domain in parallel | medium | depends on the input; most test meshes have one part |
| Sweep several layers at once | high | medium; it touches the core of the algorithm |

Start with one process per mesh. `run_pipeline` takes one mesh, returns one mesh and shares no state, so the algorithm does not change:

```python
from multiprocessing import Pool

from quadmesh import run_pipeline

if __name__ == "__main__":
    with Pool() as pool:
        results = pool.map(run_pipeline, meshes)
```

Use processes, not threads: most of the work is pure Python code, which holds the interpreter lock.

## What does not run in parallel

- Layers. Clearing the leftover triangles of a layer changes the triangles of the next layer, so the layers form a chain.
- The pairing inside a connected layer. Each pick limits the next one, so splitting the walk changes the result.
- Post-processing (`quad_vertex_merge`, `doublet_collapse`, `cleanup_boundary_quads`). Each step changes the connectivity that the next one needs.
