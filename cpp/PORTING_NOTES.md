# Porting notes

## What is ported

State of 2026-12-24. The Python source it is measured against is commit 21c312c.

| Part | Python | State in C++ |
|---|---|---|
| Layer sweep | `tri2quad_routine(convex_quads=False)`, `_tri_removal.py`, `identify_edges.py`, `_match_quadmesh_plus.py` | Ported. Same elements in the same order, points within 1e-9, see "Parity" |
| Point insertion next to a boundary triangle | `_point_insert_tri_pairs` | Ported (three quads per pair) |
| `.14` reader and writer, layers, adjacency | CHILmesh | Ported |
| Post-processing | `post_process.py` and the modules it calls | Ported from commit 29f8077. Python has changed it since, C++ has not followed |

## What is missing

| Part | Python | Effect in C++ |
|---|---|---|
| Convexity re-cut, on by default in Python | `convexify.py`, `convex_quads=True` | Quads with a straight corner on the boundary and non-convex quads inside stay in the output |
| Guarded post-processing | `post_process.py`, `cleanup_boundary_quads.py`, `quad_vertex_merge.py`, `doublet_collapse.py` after 29f8077 | Post-processing can fold elements and can move or remove more boundary vertices than Python does |
| Fan around a new node | `fan_valence4=True` | No such option |
| Protected points in every step | `preserve_boundary=True`, `protected_points=` | Partly there: `--preserve-boundary` and `PostProcessOptions::protected_points` exist, but only the boundary cleanup obeys them. Doublet removal, the quad-vertex merge and the smoother do not look at protected points, so an interior point in the list can move or disappear |
| Warning about `protected_points` without `preserve_boundary` | `post_process_routine` | The list is ignored without a message |
| Warning about a mesh without layers | `tri2quad_routine`, commit 6975c7e | The global matcher runs without a message |
| Warning about interior triangles in the output | `tri2quad_routine`, commit 6975c7e | No message |
| Warning about quads that stay non-convex | `convexify.warn_remaining` | No message, the re-cut is missing |
| Depth of inserted and moved nodes | `depth.py`, `carry_depth` | An inserted node gets depth 0 and a moved node keeps its old depth. Python gives both the depth of the input bed at their place |
| Areas measured from a vertex | commit 6af7598, five places in the sweep | Rounding only. The sign of the area of a tiny element far from the origin can be wrong |
| Triangle rows with padding | `_rows.py`: `[a, b, c, a]` and `[a, b, c, c]` are triangles, wrong padding raises `ValueError` | The reader takes every row of four vertices as a quad, so `tri2quad` refuses the mesh with exit code 2 |
| Check for interior triangles | `InteriorTriangleError` in `pipeline.py` | The program does not check its output |
| Partial conversion | `--polygon` | Refused |

## Parity

The parity claim covers `tri2quad` on meshes with skeleton layers, before
post-processing, with `convex_quads=False`. The command line programs always
compute the layers. What was compared, element by element and
with points within 1e-9:

- the 4 triangle meshes bundled with CHILmesh and `random_mesh(0)` to
  `random_mesh(199)`, stages `match`, `core`, `refuse` and `no_edge_removal`,
  against Python at commit 21c312c: 204 meshes, none differs in any stage;
- the 7 stored cases, same stages, also against Python at commit b257eb3: none
  differs.

Known differences and the smallest input found for each. `random_mesh(seed,
cells)` is the function in `tests/python_oracle/oracle.py`; "differs" counts 43
meshes of 1 to 18 triangles, compared with Python at commit b257eb3.

| Difference | Smallest input | C++ | Python | Differs |
|---|---|---|---|---|
| Convexity re-cut missing | one triangle (0,0) (1,0) (0,1), `--no-post-process` | 1 quad with a straight corner | 5 quads | 25 of 43 |
| Post-processing is older | the same triangle, default options | no element at all, exit code 0 | 5 quads | 20 of 43 |
| Depth of an inserted node | the same triangle with depths 5, 6, 7 | node 4 has depth 0 | node 4 has depth 6.5 | every inserted node |
| Fan option missing | `random_mesh(2, 3)`, 10 triangles | 6 quads | 8 quads with `fan_valence4=True, convex_quads=False` | 24 of 43 |
| Padded triangle row | `1 4 1 2 3 1` in a `.14` file | exit code 2 | converted | every such row |
| Last-resort insertion | `random_mesh(147, 6, grid=256)`, 52 triangles, `--no-post-process` | `(27, 26, 32, 33)` split at one side of vertex 27 | split at the other side, 3 of 30 elements differ | 0 of 43 |
| No skeleton layers (library only) | `random_mesh(13, 4)`, 22 triangles, `compute_layers=False` | 3 of 12 elements differ | | 7 of 88 (up to 32 triangles) |

The row "Last-resort insertion" is a fault in Python, not in the port.
`SweepContext._insertion_plans` counts the elements next to a candidate with a
variable that an earlier loop left behind, so a quad enters the valence cost as a
triangle. C++ counts it as a quad. With that line corrected in Python both give
the same elements.

The last row is on purpose. Without layers the global matcher does all the work.
Python breaks its ties by the iteration order of a set, C++ by the smallest id
(ADR 0001).

A result can also change with the text of the input file. The Python sweep has
ties that rounding to the ten decimals of a `.14` file breaks: on 16 of 40 small
random meshes the same elements came out, but one inserted point lay up to 0.15
of the domain size away. C++ and Python agree when both read the same file.

## Tests and oracle data

```bash
# C++ against the stored Python output (part of ctest)
cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
cmake --build cpp/build -j
ctest --test-dir cpp/build --output-on-failure

# Python against the stored output
pytest tests/test_python_oracle.py

# Recompute the stored output after a wanted change of the Python sweep
python tests/python_oracle/oracle.py write

# Compare the programs with Python: the meshes bundled with CHILmesh, 200 random ones
python tests/python_oracle/oracle.py compare cpp/build
python tests/python_oracle/oracle.py compare cpp/build --rand 200

# Address and undefined-behaviour sanitizers
cmake -S cpp -B cpp/build-asan -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  "-DCMAKE_CXX_FLAGS=-fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer -D_GLIBCXX_ASSERTIONS"
cmake --build cpp/build-asan -j
ctest --test-dir cpp/build-asan --output-on-failure
```

`tests/python_oracle/cases/` holds seven small meshes with the Python output of
four stages. `oracle.py new NAME SEED [CELLS]` adds one and refuses an input
whose result hangs on a tie, because another platform can break it the other way.

14 test cases need a second data set that is not in the repository: large meshes
and per-stage dumps in `.scratch/cpp-port/ground_truth`, or in the directory
named by `QUADMESH_GT_DIR`. The scripts that wrote them were never committed.
Without the data these 14 are skipped, four more tests only print a warning for
their mesh part, and `fort14_python_roundtrip` passes without comparing a mesh.
The numbers they pin come from commit 29f8077, so the data would have to be
written again before they are of use.

# CHILmesh API used by QuADMESH and its C++ equivalent

The C++ `quadmesh::Mesh` (`include/quadmesh/mesh.hpp`) replaces the CHILmesh
object for `tri2quad.py`, `_tri_removal.py`, `identify_edges.py`,
`_match_quadmesh_plus.py`, `post_process.py` and `remove_unused.py`.
Semantics follow the CHILmesh pure-Python backend (`CHILMESH_BACKEND=python`),
checked element for element by `tests/test_mesh.cpp`, `test_layers.cpp`,
`test_quality.cpp` and `test_fort14.cpp` against
`.scratch/cpp-port/ground_truth/ref/*.json` (written by `ref_tables.py`).

## Name map

| Python (CHILmesh / quadmesh) | C++ |
|---|---|
| `CHILmesh(conn, pts, grid_name=, compute_layers=, compute_adjacencies=)` | `Mesh(pts, elems, name, MeshOptions{compute_adjacencies, compute_layers})` |
| `CHILmesh.read_from_fort14(path)` | `read_fort14(path, opts)` (`fort14.hpp`) |
| `mesh.write_to_fort14(path)` | `write_fort14(mesh, path)` |
| `mesh.points` (n x 3) | `mesh.points` (`std::vector<Point>`, `Point = std::array<double,3>`) |
| `mesh.connectivity_list` | `mesh.elems` (`std::vector<Elem>`, triangle `[a,b,c,-1]`) |
| row is a padded triangle (`row[3]==row[0]`, `row[2]==row[3]`, any repeat) | `is_tri(row)` (trailing `-1` only) |
| `mesh.grid_name` | `mesh.grid_name` (empty string = `None`) |
| `mesh.boundary_segments`, `mesh.boundaries_present` | same names; writer uses `mesh.boundary_raw` |
| `mesh.n_verts`, `n_elems`, `n_edges`, `n_layers` | `n_verts()`, `n_elems()`, `n_edges()`, `n_layers()` |
| `mesh.adjacencies["Edge2Vert"]`, `mesh.edge2vert(ids)` | `mesh.edge2vert[id]` |
| `mesh.adjacencies["Edge2Elem"]`, `mesh.edge2elem(ids)` | `mesh.edge2elem[id]` |
| `mesh.adjacencies["Elem2Edge"]`, `mesh.elem2edge(ids)` | `mesh.elem2edge[e]` (triangle slot 3 = `-1`) |
| `mesh.adjacencies["Vert2Edge"]`, `get_vertex_edges(v)` | `mesh.vert2edge[v]`, `get_vertex_edges(v)` (sorted vector) |
| `mesh.adjacencies["Vert2Elem"]`, `get_vertex_elements(v)` | `mesh.vert2elem[v]`, `get_vertex_elements(v)` (sorted vector) |
| `adjacencies["EdgeMap"].find_edge(a, b)` | `mesh.find_edge(a, b)` (`-1` if absent) |
| `mesh._build_adjacencies(validate=False)`, `rebuild_adjacencies()` | `mesh.build_adjacencies()` |
| `invalidate_adjacencies()` | `invalidate_adjacencies()` |
| `mesh._ensure_ccw_orientation()` | `mesh.ensure_ccw()` (run by the constructor) |
| `mesh.signed_area(ids)` | `signed_area(e)`, `signed_area()` |
| `mesh.boundary_edges()` | `boundary_edges()` |
| `mesh.boundary_node_indices()`, `unique(edge2vert(boundary_edges()))` | `boundary_node_indices()` |
| `mesh.ccw_edges_around_vert(v)` | `ccw_edges_around_vert(v)` |
| `mesh._peel()`, `peel_layers()` | `peel_layers()` (seed filters not ported) |
| `mesh.layers["OE"/"IE"/"OV"/"IV"/"bEdgeIDs"][li]` | `mesh.layers.OE[li]` etc. |
| `mesh.get_layer(li)` | `mesh.layers.*[li]` |
| `mesh.elements_in_layer(li)` | `elements_in_layer(li)` |
| `mesh.submesh(ids, compute_layers=, compute_adjacencies=)` | `submesh(ids, opts)` |
| `chilmesh.layer_paths.paths_on_outer_vertices(mesh, li)`, `mesh.paths_on_outer_vertices(li)` | `paths_on_outer_vertices(mesh, li)` |
| `chilmesh.quad_from_tri_pair(points, a, b)` | `quad_from_tri_pair(points, a, b)` |
| `quadmesh.tri2quad._layer_priority(domain, n)` | `layer_priority(mesh, n)` |
| `quadmesh.remove_unused.remove_unused_vertices(mesh)` | `remove_unused(mesh, opts)` |
| `chilmesh.element_quality(pts, conn, metric="skew")` | `element_skew(points, elems)` (`quality.hpp`) |
| `quality_report.count_concave_quads` | `count_concave_quads` |
| `quality_report.compute_quality_stats` | `compute_quality_stats` (`QualityStats`) |
| `mesh.copy()` | copy construction (`Mesh m2 = m;`) |
| `mesh.direct_smoother()` (kinf penalty, direct solve), `post_process.fem_smoother` | `direct_smoother(mesh)`, `fem_smoother(mesh, n)` (`post_process.hpp`, Eigen SparseLU) |

## Differences from Python, on purpose

- Triangles end in `-1` (ADR 0001). `elem2edge` slot 3 of a triangle row is `-1`;
  Python leaves `0` there for mixed meshes and has no slot 3 for pure triangle meshes.
  The oracle tests ignore that slot.
- `paths_on_outer_vertices`: Python collects layer edges from `elem2edge`
  including the padded edge `0` of mixed triangle rows; the port skips `-1`.
  The four ground-truth inputs are pure triangle meshes, so this is untested.
- Sets become sorted vectors (`get_vertex_edges`, `vert2elem`). Callers that
  iterate a Python set and break ties by iteration order must sort (ADR 0001).
- `remove_unused` keeps the boundary block; CHILmesh `submesh` drops
  `boundary_segments` (R-06: written back unchanged, no node remap).
- `write_fort14` writes the boundary block of the source file byte for byte
  (FR-004), including CRLF endings in Lake_Michigan_mesh.14. Python rewrites it
  as bare counts. A mesh with no source block gets Python's canonical form.
- Retired rows in `_tri_removal.py` are all-zero rows; the port has no such
  row form. Porters must delete rows (and renumber) or use another marker.
- `Mesh` throws `quadmesh::Error` on an out-of-range vertex id; reader errors
  are `InputError` (missing file) and `ParseError` (malformed).
- `Layers` carries no seed-boundary filters (`seed_boundary_kinds`,
  `seed_ibtypes`); QuADMESH never passes them.

`json.hpp` and `src/util/json.cpp` hold the small JSON reader shared by the tests
and the diff tool.

## Post-process tie site (SPEC-09)

`doublet_collapse.py:43` reproduces CPython set order exactly instead of
sorting (FR-020 needs quality within 1e-6, and ascending order missed it on
WNAT_Test and Lake_Michigan_mesh). `include/quadmesh/cpython_set.hpp`
models CPython 3.14 `set(ascending ids).copy()`; `tests/test_cpython_set.cpp`
checks it against `ground_truth/set_order.json` (`set_order_ref.py`).
No other post-process site depends on set order.
