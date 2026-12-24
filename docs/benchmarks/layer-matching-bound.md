# How many leftover triangles better pairing inside a layer could avoid

The per-layer sweep pairs the triangles of each layer and leaves some unpaired. These stranded triangles go to `route_leftover_tri`, which closes them with new points and lowers the quality of the quads there. This page compares the pairing of the sweep with the best possible one.

Result: a maximum matching strands 64.5 % to 100 % fewer triangles than the pairing of the sweep on 8 meshes. A simple greedy pass does not reach that; on 6 of the 8 meshes it strands more triangles than the sweep.

## Method

Each layer is paired in three ways, innermost layer first. The comparison is topological only; it skips no pair for its shape.

- Sweep: `identify_edges_in_layer` (every-other-edge walk, thesis chapter 4.1), then the greedy pass `match_layer_heuristic`, with the same bookkeeping as `_quadmesh_plus_per_layer`.
- Greedy: a greedy matching that takes the triangle with the fewest neighbours first (`greedy_maximal_matching`).
- Optimal: `networkx.max_weight_matching(..., maxcardinality=True)`.

Greedy and optimal work on the graph of the triangles of the layer, with an edge between two triangles that share an interior edge. No method may pair two triangles across a flagged edge.

## Results

Stranded triangles per mesh:

| Mesh | Triangles | Layers | Sweep | Greedy | Optimal | Optimal vs sweep | Greedy vs sweep |
|---|---:|---:|---:|---:|---:|---:|---:|
| structuredMesh1 | 660 | 5 | 20 | 0 | 0 | −100.0 % | −100.0 % |
| donut_domain | 276 | 3 | 60 | 64 | 4 | −93.3 % | +6.7 % |
| Block_O | 5,214 | 9 | 272 | 636 | 20 | −92.6 % | +133.8 % |
| Deleware_Bay | 26,698 | 17 | 1,696 | 3,496 | 186 | −89.0 % | +106.1 % |
| LakeErie_5k_500 | 24,910 | 17 | 1,676 | 3,420 | 204 | −87.8 % | +104.1 % |
| WNAT_Hagen | 98,365 | 30 | 5,509 | 9,567 | 755 | −86.3 % | +73.7 % |
| annulus_200pts | 580 | 4 | 78 | 78 | 16 | −79.5 % | 0.0 % |
| Test_Case_1 | 2,417 | 7 | 93 | 311 | 33 | −64.5 % | +234.4 % |

Four meshes from other sources (terrain, synthetic concentric, Mediterranean coast, Great Lakes) show the same:

| Mesh | Triangles | Sweep | Greedy | Optimal | Greedy vs sweep |
|---|---:|---:|---:|---:|---:|
| Baranja_Hill | 1,193 | 99 | 157 | 15 | +58.6 % |
| Onion | 9,373 | 915 | 1,221 | 213 | +33.4 % |
| Italy | 24,417 | 1,267 | 2,605 | 189 | +105.6 % |
| Lake_Michigan_mesh | 41,887 | 2,065 | 4,429 | 335 | +114.5 % |

The start vertex of the walk makes little difference: 200 runs with random starts on WNAT_Hagen stranded 5,532 ± 11 triangles, and the normal start strands 5,509.

## What follows

- Most stranded triangles come from the every-other-edge rule. The meshes do not force them.
- Only a matching with augmenting paths, as in Blossom-Quad (Remacle et al. 2012), reaches the optimum. QuADMESH+ is a port of the thesis algorithm and does not use one.
- The triangles that the optimal matching strands cannot be avoided by any pairing inside the layers. They need new points or a change of the boundary.

## Reproduce

Script: [`experiments/layer_matching_bound/bound.py`](../../experiments/layer_matching_bound/bound.py). Numbers per layer: [`experiments/layer_matching_bound/results/`](../../experiments/layer_matching_bound/results/).

```bash
bash scripts/dev_setup.sh && . .venv/bin/activate
pip install networkx    # only for this experiment
# a mesh bundled with chilmesh:
python experiments/layer_matching_bound/bound.py \
    "$(python -c 'import os,chilmesh;print(os.path.dirname(chilmesh.__file__))')/data/Block_O.14"
# your own mesh:
python experiments/layer_matching_bound/bound.py path/to/mesh.14 --json out.json
```

WNAT_Hagen runs in a few minutes. Meshes above about 250,000 triangles are not practical: the optimal matching takes O(V³) time on their largest layers.
