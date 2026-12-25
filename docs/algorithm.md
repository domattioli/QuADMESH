# QuADMESH+ converts a triangulation into quadrilaterals layer by layer

This page describes the QuADMESH+ algorithm (Quadrangular ADvanced MESH generator for hydrodynamic models) and its Python port. Section 2 covers the algorithm of the thesis, sections 3 and 4 the default path of the port, and section 5 an experimental fallback.

The source is Mattioli (2017), chapters 3 and 4, at [`docs/Mattioli_Thesis.pdf`](Mattioli_Thesis.pdf). File and function names refer to `src/quadmesh/`.

## 1. Summary

The input is an existing triangular mesh of a 2D shallow-water domain (for example an ADCIRC `fort.14` file). The output is a quadrilateral mesh. The method merges pairs of adjacent triangles across their shared edge. The pairing adds no points. The operations that clear unpaired triangles add or move some, and the re-cut of quads that are not strictly convex (`convexify_arrays`, section 3.3) adds some.

The output must have no interior residual triangle, that is, no triangle without a domain-boundary edge. `tests/test_no_interior_tris.py` checks this. Boundary triangles can remain, also with the defaults: the point insertion (section 3.3) leaves a triangle when it finds no valid place for the new points. That happens on some meshes without layers.

## 2. The thesis algorithm matches triangles innermost layer first

### 2.1 Mesh layers

The mesh is split into layers (thesis section 3.2.1). Layer 0 is the band of elements on the domain boundary. Each further layer is the band next to the previous one, so the innermost layer is the farthest from the boundary in topological distance. The layers come from `chilmesh` (`domain.layers`, `domain.n_layers`).

Each layer L has four sets (thesis section 3.2.1, Figure 3.18):

| Set | Meaning |
|---|---|
| OE(L), outer elements | triangles of layer L that share an edge with the next layer toward the boundary |
| IE(L), inner elements | triangles of layer L that share no edge with that layer |
| OV(L), outer vertices | vertices on the outer ring of layer L |
| IV(L), inner vertices | vertices on the inner ring of layer L |

A layer can border itself (a self-intersecting layer). A flagged edge is an edge whose two endpoints are both inner vertices (thesis section 3.2.1, Figure 3.19). The two triangles beside a flagged edge are treated as non-neighbours, so that a matching never joins the two strips of a folded layer.

### 2.2 Interior layers: from the inside out, IE before OE

The sweep starts at the innermost layer and moves outward (thesis section 3.2.2 and chapter 4). In layer L, all matchings inside the layer come before any matching with the next layer outward.

Inside a layer, the algorithm selects a first triangle T1 and then its partner T2 (thesis sections 4.1.1 and 4.1.2):

- T1 is a triangle with the fewest eligible neighbours. An eligible neighbour is an unmatched neighbour in the same layer, not across a flagged edge.
- When all candidates have two or more eligible neighbours, IE triangles go first. Only OE triangles can still match into the next layer, so only IE triangles can become isolated.
- Tie-breakers then select T1 and T2 by neighbour counts and by the number of IE neighbours.

An isolated triangle has no eligible neighbour. When one appears, the thesis isolates a second unmatched triangle that shares a vertex with it. An edge swap later turns the pair into quadrilaterals (thesis section 4.1.2, Figure 4.3).

### 2.3 The boundary layer: last, OE before IE

The boundary layer has no layer outside it, so a triangle that is unmatched there stays unmatched (thesis section 4.2). Edge flips first improve the walkability of the layer (thesis section 4.2.1).

The matching then gives OE triangles priority over IE triangles (thesis section 4.2.2). The aim is that the last triangle left, if any, is an IE triangle. An IE triangle has no edge on the domain boundary, and the thesis clears it by adding one point to the boundary.

The thesis reports that this step leaves at most one triangle on the boundary in typical cases; an odd number of boundary vertices is a common cause. Larger meshes with complex boundaries can leave more. These triangles are removed by edge swap or vertex duplication (two triangles that share a vertex), by edge collapse (an OE triangle), or by edge insertion (an IE triangle) (thesis section 4.2.2).

## 3. The port

### 3.1 Selecting the path

`tri2quad` is the function `tri2quad_routine` in `tri2quad.py`.

| Input | Result |
|---|---|
| `method="quadmesh+"` (default) or its alias `"layered"`, mesh with layers | per-layer sweep `_quadmesh_plus_per_layer` (section 3.2) |
| the same methods, mesh without layers | global matcher, experimental fallback (section 5), with a `UserWarning` |
| `method="faithful"`, `"matching"` or any other value | `ValueError` |

A mesh has no layers when it was read or built with `compute_layers=False`. The output then differs from the output with layers.

### 3.2 The per-layer sweep follows `Tri2QuadRoutine.m`

`_quadmesh_plus_per_layer` (`tri2quad.py`) goes from the innermost layer to the boundary layer. In each layer it runs three steps:

1. Identify edges. `identify_edges_in_layer` (`identify_edges.py`) ports `identifyEdgesFun_v2.m`. It returns the edges to remove (each removal merges two triangles) and the flagged vertex pairs of the layer.
2. Merge pairs. `chilmesh.quad_from_tri_pair` merges each selected pair into a quadrilateral. A merge with a corner of 177 degrees or more is skipped (`_quad_is_degenerate`). Then `match_layer_heuristic` (`_match_quadmesh_plus.py`) pairs the remaining triangles of the layer with the T1 and T2 rules of the thesis. It never pairs triangles across a flagged edge.
3. Route leftovers. `route_leftover_tri` (`_tri_removal.py`) ports `removeTrianglesFun.m`. It clears an unpaired triangle by edge bisection or by a vertex split (MATLAB: `edgeInsertion`). It never collapses an edge.

MATLAB collapses a boundary edge in the boundary layer (`edgeRemoval`). That would move two original boundary vertices, so the port bisects the edge instead.

Triangles that belong to no layer go to the global matcher after the loop (section 5).

### 3.3 Stages after the sweep

`tri2quad_routine` then runs these stages in this order. The last one works on the quads, the others on the triangles that are left.

| Stage | Function | Default | Effect on points |
|---|---|---|---|
| Boundary-triangle removal | `_remove_boundary_tris` | on (`remove_boundary_tris=True`) | none (`minimize_boundary_change=None` resolves to `True`) |
| Edge swap of tri-quad-tri fans | `_edge_swap_tri_pairs` | on | none |
| Walk of interior triangles | `close_interior_tris` (`_walk_tris.py`) | on | adds one point on a boundary edge when the way ends there |
| Point insertion | `_point_insert_tri_pairs` | on (`point_insert=True`) | splits the boundary edge of the triangle at its middle and adds one interior point |
| Refused boundary triangles | appended as triangles | off (`refuse_boundary_merge=False`) | none |
| Re-cut of quads that are not strictly convex | `convexify_arrays` (`convexify.py`) | on (`convex_quads=True`) | adds interior points, moves none |

The walk acts only when the sweep left an interior triangle. In a very uneven mesh, with elements many times smaller than their neighbours, every vertex split and every insertion at a leftover triangle can fold an element, and the sweep then leaves it. The walk needs no vertex to move: a triangle beside a quad changes places with the half of that quad beyond a diagonal, so it goes from quad to quad until it meets another triangle, which makes a quad with it, or the boundary. It takes the way with the fewest and best quads. The quads on the way can get a flat or reflex corner; the re-cut that follows (`convexify_arrays`) mends them.

With `point_insert=False` the unpaired triangles stay as boundary triangles.

With `preserve_boundary=True`, `run_pipeline` makes the re-cut after the pass of section 4.1, not inside `tri2quad_routine`.

## 4. Port and thesis compared

| Topic | Thesis | Port | Code | Status |
|---|---|---|---|---|
| Layer order | innermost first, boundary last | innermost first, boundary last | `_quadmesh_plus_per_layer` | same |
| Edge selection per layer | `identifyEdgesFun_v2` | `identify_edges_in_layer` | `identify_edges.py` | same intent |
| T1 and T2 selection | full tie-breaker hierarchy (sections 4.1.1, 4.1.2) | eligible-neighbour count with IE/OE order; T2 by ladder walk | `_t1_select`, `_t2_ladder` | differs (reduced tie-breakers) |
| Flagged edges | neighbours across a flagged edge are not eligible | flagged pairs forbidden in the per-layer matcher | `_fold_seam_pairs` | same |
| Isolated triangles | isolate a partner, then edge swap | leftover routing per `removeTrianglesFun`; edge swap after the sweep | `route_leftover_tri`, `_edge_swap_tri_pairs` | differs |
| Near-flat merges | not described | merge skipped when a corner is 177 degrees or more | `_quad_is_degenerate` | port only |
| Elements outside every layer | not described | global matcher | `_match_tris_to_quads` | port only |
| Mesh without layers | not described | global matcher | `_match_tris_to_quads` | port only |
| Edge flips in the boundary layer before the matching (section 4.2.1) | flips improve the walkability of the layer | not run: the sweep passes no removed edges to `match_layer_heuristic` | `walkability_prepass` | differs |
| Boundary-layer index | the boundary layer is matched last, OE before IE; `removeTrianglesFun.m:12` tests `iLayer == 1` | layer 0 is the boundary layer | `_is_boundary_layer` | same |
| Boundary-edge collapse in the boundary layer | `edgeRemoval` when `canRemoveEdges` is true | edge bisection, so that every original boundary vertex is kept | `route_leftover_tri` | differs |
| Lone boundary triangles | add a boundary point (IE) or collapse an edge (OE) | point insertion, on by default | `_point_insert_tri_pairs` | differs |
| Boundary-quad cleanup (`cleanup_boundary_quads`) | collapses a quad whose boundary corner angle exceeds 134 degrees; may delete boundary vertices | same as MATLAB by default; `preserve_boundary=True` skips any collapse or shift that would delete or move an original boundary vertex, and evens out the sweep first (section 4.1) | `cleanup_boundary_quads.py` | same intent by default |

`run_pipeline` and the `quadmesh` command have two modes:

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

Sums over 30 meshes of the Valence registry with 152,791 triangles. Quality is the sine of the worst corner of a quad (1 for a rectangle). "Median quality" is the mean of the 30 mesh medians, weighted by the number of quads. Take the default for speed or to stay closest to the MATLAB code, and `preserve_boundary=True` when the coast must stay exact or the quads should be more regular.

With `preserve_boundary=True` every original boundary vertex stays; section 4.1 tells how. With `polygon` the outline of the selected part stays, its cut line included. By default the boundary-quad cleanup collapses side vertices into the corner, as the MATLAB code does. On the bundled meshes that loses 8 (`Block_O`), 17 (`annulus_200pts`), 32 (`donut_domain`) and 0 (`structuredMesh1`) of them. `post_process_routine` alone works like MATLAB unless it gets `preserve_boundary=True`.

### 4.1 With every boundary vertex kept, the sweep is evened out first

The sweep closes a leftover triangle at the boundary with a new vertex at the middle of its boundary edge. In MATLAB the cleanup collapses many of the flat quads that this leaves. With every boundary vertex kept it cannot, and to cut each flat quad again adds small quads and irregular vertices (an inner vertex is regular with four quads). `run_pipeline` therefore evens out the sweep before anything else (`_regular.py`, `even_out`). The pass has no counterpart in MATLAB or in the thesis. Its steps are:

1. Close the strip of quads between two middle vertices like a zip. Both vertices and the strip go.
2. Near each irregular vertex, take the best of these changes: cut a patch of two to four quads again, with at most one new vertex; close a quad across its diagonal; open two edges into a quad.
3. Move a flat quad along the boundary to a place where step 2 can remove it.
4. Give each flat boundary corner that still has one quad a second one, with new vertices behind the boundary.

Where two islands touch, or an island touches the coast, the outline passes one vertex twice. The pass gives each side its own copy of that vertex and joins the copies again at the end.

A change counts only when it lowers a cost: the valence of the vertices, the shape of the quads, and the length of the edges relative to the input edges there. No change deletes or moves a vertex of the input boundary, and none folds a quad (turns it over or makes two of its sides cross). The smoothing between the changes puts the vertices of a quad that it would fold back to their old places. If a place ends with a quad under scaled Jacobian 0.2 after post-processing, and the result without the pass has none there, the quads of the sweep stay at that place and the pass runs again for the rest. A sharp corner of the boundary (under 11.5 degrees) that one quad fills does not count, because it is as sharp in every quad mesh; the other corners of that quad do.

| Mesh | Quads per half input triangle | Regular inner vertices | Edges under half the input size |
|---|---|---|---|
| `donut_domain` | 1.36 to 1.53 | 34.3 % to 73.9 % | 13.9 % to 6.4 % |
| `annulus_200pts` | 1.48 to 1.41 | 39.6 % to 65.3 % | 26.2 % to 12.2 % |
| `Block_O` | 1.02 to 1.02 | 81.6 % to 92.1 % | 1.2 % to 0.4 % |
| `structuredMesh1` | 1.00 to 1.00 | 100.0 % to 100.0 % | 0.0 % to 0.0 % |

Each cell gives the value without and with the pass, from `scripts/score_mesh_regularity.py --mode preserve`. `donut_domain` and `annulus_200pts` stay above 1.25 quads per half triangle, and the annulus keeps many short edges. Both domains are only a few elements wide, so most quads touch the boundary: each kept boundary edge needs a quad of its own, and a flat corner without a partner can only be opened with extra vertices. In the annulus 9.7 % of the input edges are already that short.

The pass runs only with `preserve_boundary=True`, and not together with `fan_valence4=True`, `refuse_boundary_merge=True`, `max_outer_iter=0` or `do_post_process=False`. `post_process_routine` alone does not run it either. With one of these options `preserve_boundary=True` still keeps every boundary vertex of the input.

## 5. Experimental fallback: global matching

The global matcher `_match_tris_to_quads` (`tri2quad.py`) is an experiment of the port. It runs in two cases only:

- The mesh has no layers (`domain.n_layers == 0`).
- Some elements belong to no layer. They go to the matcher after the per-layer sweep.

The triangle adjacency graph has one vertex per triangle and an edge between each two triangles that share an interior edge. Merging two triangles into a quadrilateral selects one edge of this graph, so the output is a matching. The matcher aims to match every interior triangle, so that each unmatched triangle lies on the boundary. If the number of triangles is odd, at least one stays unmatched.

1. Greedy pass. The triangle with the fewest free neighbours goes first, and it takes the free neighbour that has the fewest free neighbours itself. In the second case interior triangles go before all others.
2. Augmenting paths. Each interior triangle that is still unmatched starts a breadth-first search on alternating paths (`augment`). A path that ends at a free triangle is augmenting. Swapping the matched and unmatched edges along it matches the interior triangle (Berge's theorem: a matching is maximum if and only if no augmenting path exists).

On 79 test meshes the second case did not occur, and the first case left no interior triangle. The search does not contract odd cycles, so there is no proof that it never fails. If an interior triangle stays, `tri2quad` gives a `UserWarning` with the number, and `run_pipeline` raises `InteriorTriangleError`.

The triangles that stay unmatched go to the stages in section 3.3.

## 6. Relation to Blossom-Quad

The thesis algorithm has no functional relation to Blossom-Quad (Remacle et al. 2012). The thesis cites it as prior work (thesis section 3.1.2) and uses layer-ordered heuristics in place of a global matching algorithm (thesis section 3.2.2).

The fallback in section 5 and Blossom-Quad both build quadrilaterals from a matching on the triangle adjacency graph (the dual graph of the triangulation). They differ in these ways:

| Topic | Blossom-Quad (Remacle et al. 2012) | QuADMESH fallback |
|---|---|---|
| Matching method | minimum-cost perfect matching (Edmonds' blossom algorithm) | greedy pass, then augmenting paths; no global cost minimum |
| Unmatched triangles | perfect matching targets zero unmatched triangles | unmatched triangles are moved to the boundary |
| Point insertion | part of the method that produces the all-quadrilateral mesh | the matching inserts no points; the stage `point_insert` (section 3.3) does |

## 7. MATLAB parity is the intent of the port; no test verifies it

`tests/test_parity.py` compares the Python output on Test_Case_1 and Block_O with earlier Python output, with loose tolerances. The MATLAB element counts for these meshes were never captured, because the Block_O `.mat` file cannot be read from Python.

[`MAPPING.md`](MAPPING.md) shows which MATLAB routines have a Python counterpart and where the two differ.

## Known limitations

Some boundary-layer quads can be concave. The quality report prints their number as `concave=N`.

## 8. References

- Mattioli, D. O. (2017). QuADMESH+: A Quadrangular ADvanced Mesh Generator for Hydrodynamic Models. Master's thesis, The Ohio State University. OhioLINK ETD, http://rave.ohiolink.edu/etdc/view?acc_num=osu1500627779532088. In-repo copy: [`docs/Mattioli_Thesis.pdf`](Mattioli_Thesis.pdf).
- Remacle, J.-F., Lambrechts, J., Seny, B., Marchandise, E., Johnen, A., Geuzaine, C. (2012). Blossom-Quad: a non-uniform quadrilateral mesh generator using a minimum cost perfect matching algorithm. International Journal for Numerical Methods in Engineering, 89(9), 1102-1119.
- Berge, C. (1957). Two theorems in graph theory. Proceedings of the National Academy of Sciences, 43(9), 842-844.
