# Changelog

All notable changes to this project will be documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.3.0] - 2026-12-25

### What you have to do
- **License.** QuADMESH is now under the Apache License 2.0, so commercial use is allowed. The ban on AI training is gone; `AI-TRAINING.md` asks you not to train AI models on this code; that is a request, not a condition of the license. Versions up to 0.2.6 keep their old terms. `quadmesh` needs `chilmesh`, and versions 1.6.0 to 1.9.0 of `chilmesh` are for noncommercial use only.
- **Install.** You need Python 3.11 or newer (3.10 before). pip installs `chilmesh` 1.6.0 or newer, below 3. Tested with 1.6.0, 1.9.0 and the code of 2.0.0 before its release.
- **Choose a mode.** The default may still delete boundary vertices, as in MATLAB. `run_pipeline(preserve_boundary=True)` or `quadmesh --preserve-boundary` keeps them all, so coast and islands stay as they are, and now also gives more regular quads. The command prints how many boundary vertices were lost. No option gives the output of 0.2.6. The two modes side by side:

  | | Default | `preserve_boundary=True` |
  |---|---|---|
  | Boundary vertices lost (of 11,802) | 265 (626 before these changes) | 0 |
  | Quads | 79,878 (97,307 before) | 77,575 |
  | Inner vertices with four quads | 79.7 % (80.6 % before) | 92.3 % |
  | Edges shorter than half the input size | 2.9 % (7.8 % before) | 0.8 % |
  | Quads with quality below 0.2 | 9 (555 before) | 8 |
  | Quads that are not convex | 0 (385 before) | 0 |
  | Run time (before = 1), four of the meshes | about 0.3 | about 1.1 |

  Sums over 30 meshes of the Valence registry with 152,791 triangles. "Before" is the development version of 2026-12-24 without these changes, in its default mode. Quality is the sine of the worst corner of a quad (1 for a rectangle). Take the default for speed or to stay closest to the MATLAB code. Take `preserve_boundary=True` when the coast must stay exact or the quads should be more regular.
- **Run time.** Keeping the boundary takes about two to five times as long as the default: 3.9 s instead of 1.7 s for the 5,214 triangles of `Block_O`. It takes up to seven times as long where tiny triangles lie next to large ones: 10 minutes instead of 1.4 for a random mesh of this kind with 8,764 triangles.
- **Recorded numbers.** The default output differs from 0.2.6. Measure element counts and quality numbers again.
- **Input.** `tri2quad` and `run_pipeline` raise `ValueError` for a mesh that already holds quads. Version 0.2.6 read three vertices of each quad and returned half of the area without an error. In a table with four columns, write a triangle as `[a, b, c, a]` or `[a, b, c, c]`.
- **Meshes made with 0.2.6.** Check them, see the next part.

### Check meshes made with 0.2.6
Version 0.2.6 can return a damaged mesh, and it gives no message. Convert every mesh with depth again. Check the others for the last two faults:

- **Depth.** Nodes that the conversion added have depth 0, and nodes that smoothing moved keep the depth of their old place. This hits nearly every mesh with depth: on two bundled meshes with a sloping bed, 55 of 240 and 14 of 388 nodes had depth 0. Look for depth 0 inside the domain, and compare the water volume with the input. In versions 0.1.0 to 0.2.5 moved nodes kept their old depth too.
- **Islands.** The boundary cleanup could fill in a very small island or cut a piece off the coast. It happens with coordinates in metres where the elements are much longer than the water is deep, for example 100 m in 10 m of water; with degrees it is rare. Compare the number of islands and the area with the input. Meshes made by 0.2.6 with `preserve_boundary=True` kept both in our tests.
- **Holes, overlapping quads and interior triangles.** They occur in meshes with very uneven element sizes, and holes and overlaps also in meshes converted with `compute_layers=False`. Compare the area and the number of boundary loops with the input; `quadmesh.interior_triangle_rows` finds the triangles.

### Fixed
- The same mesh gives the same quads on every computer. Before, the last digit of a computed length or angle, which depends on the processor, could choose between two equally good quads. Scores are now rounded to 9 digits before they are compared.
- Every node of the output gets the depth of the input bed at its place. At a wall of zero width, each node takes the depth of its own side.
- `tri2quad` cuts a small patch again around each quad with a corner of 180 degrees or more (#140, #145, #147). The outline of the patch stays, and no input vertex moves. If no cut works, the quad stays and you get a `RuntimeWarning`.
- `tri2quad` leaves no interior triangle, that is a triangle without an edge on the boundary. Version 0.2.6 left some without a message: in 34 of 242 made-up meshes with very uneven element sizes, and in meshes with tiny elements far from the coordinate origin. A triangle at the boundary can still stay where a new vertex has no valid place: in 19 of 150 random meshes read without layers, and in none of them read with layers.
- `tri2quad` no longer leaves holes or makes overlapping quads. In 0.2.6 the area was wrong in 18 of 46 made-up meshes with very uneven element sizes, and in 43 of 150 random meshes read without layers.
- `run_pipeline(preserve_boundary=True)` no longer ends in a `KeyError` for a mesh read without layers (`compute_layers=False`). You now get a `UserWarning`: such a mesh is still converted with another, experimental method (global matching instead of the sweep from layer to layer).
- Post-processing no longer folds elements or cuts domain corners, and it leaves far fewer poor quads (#140, #144, #145). It refuses a step that would fold a neighbor. At the end it moves single vertices or cuts a patch again to raise the worst corners.
- Water depth no longer decides which boundary quads are cleaned up. The corner angle was measured in three dimensions, so many flat boundary quads stayed, and a small island in shallow water could be filled in.
- Post-processing reads a triangle row `[a, b, c, a]` of a mixed mesh as a triangle. It could raise `StopIteration` or damage the triangle (#138).
- `protected_points` keeps interior vertices too, through every step of post-processing. You get a warning if a point matches no vertex or if `preserve_boundary=True` is missing.
- `run_pipeline` with `polygon` and `preserve_boundary=True` also keeps the vertices on the line where the polygon cuts the mesh.
- `repair_mesh` and `repair_chilmesh` no longer move boundary vertices, cut area away or cause new faults. Elements that cannot be replaced without a loss of area stay, and the validator reports them.
- The mesh validity checker finds duplicate, inverted, collapsed and folded elements, hanging nodes, missing vertices and invalid coordinates. It no longer reports a vertex of a very flat element as a hanging node of that element.
- The `quadmesh` command refuses input that holds quads, exits with code 2 on bad input and with code 1 on a failed conversion or write, and keeps the old output file when it fails. It accepts a header row in the polygon CSV. It now warns that the open and land boundary segments of the input are not in the output.
- `quadmesh-bench` prints only notes that fit the results, stores a command that can be run again, and gives a clear message for an unreadable mesh or a bad option.

### Added
- The `quadmesh` command prints how many boundary vertices of the input the output lacks.
- `run_pipeline` gives a `RuntimeWarning` with the number of quads in its output that are not strictly convex or have no area.
- A form to [share a mesh](docs/share-your-mesh.md). The hint of the command pointed to a repository that does not exist.
- `scripts/check_mesh_limits.py` converts a mesh and checks it against fixed limits.
- `convex_quads` option on `tri2quad` (default `True`). `False` returns the plain layer sweep, which can hold flat and concave quads. `quadmesh.convexify.convexify_quads` does the same step for any conforming quad or mixed mesh.
- `run_pipeline` raises `InteriorTriangleError` when its output holds an interior triangle, and `tri2quad` gives a `UserWarning` with their number. `quadmesh.interior_triangle_rows` lists them.
- `quadmesh.smooth_for_quadrangulation`, moved from ADMESH: it moves the vertices of a triangle mesh toward right-angled isosceles triangles before the conversion.
- `quadmesh.quad_layers`, moved from ADMESH: a prototype that meshes a domain with triangles in layers that are ready for the conversion.
- `fan_valence4` option on `tri2quad` and `run_pipeline` (default `False`): closes a leftover triangle with a fan around a new vertex of valence 4 (#133).
- `validate_mesh_elements(mesh, forbid_interior_triangles=False)` accepts triangle meshes and mixed meshes.

### Changed
- With every boundary vertex kept, meshes are more regular than in 0.2.6 with `preserve_boundary=True`. On the four bundled meshes every quad is strictly convex (5 to 49 were not before), 65 to 100 % of the inner vertices have four quads (42 to 94 % before), and 0 to 12 % of the edges are shorter than half the input size (2 to 23 % before). The number of quads changes, for example 211 instead of 169 for the donut. A new step before the cleanup does this, and it takes most of the longer run time. If it cannot work on a mesh, you get a `UserWarning` with the reason.
- The layer sweep picks the edges to merge like the MATLAB code when it walks a ring counter-clockwise. Before, it offered no merge along the outer boundary there. At an inner vertex of a clockwise ring with a single edge between its two ring edges the choice changes too. On the four bundled meshes this gives 0.5 to 3 % fewer quads, and with `preserve_boundary=False` 6 to 16 % fewer. The default loses a few more boundary vertices: 8 instead of 4 on `Block_O`, 32 instead of 28 on `donut_domain`.
- `validate_mesh_elements` reports a mesh with varying depth as a note (`NON_PLANAR_MESH`), not as a violation.
- The layer sweep is faster on large meshes: its edge selection takes 1.6 s instead of 16.4 s on 80,000 triangles (#137).

### Removed
- `FEMSmooth.m` and `extdom_edges2.m` from the MATLAB archive, because their origin is not known ([note](archive/matlab/quadmesh/11_FEM_Smoothing/README.md)). The Python package does not use them.

## [0.2.6] - 2026-10-23

Patch release: the per-layer sweep no longer leaves hanging nodes, and the thesis PDF is replaced by a copy with every reference resolved.

### Fixed
- The per-layer QuADMESH+ sweep is conforming again. It compared sub-mesh boundary edge ids with parent edge ids, so most leftover triangles fell through to `edge_insertion`, whose opposite-triangle split is blocked by the #81 guard; each insertion left a hanging node. The sweep now classifies each leftover triangle on its live outer ring and closes it by a ring-edge split or a vertex split. It never collapses an edge. `tri2quad_routine` saves and restores the caller's mesh state. `DEFAULT_LOST` rises in the default pipeline; `preserve_boundary=True` still loses no boundary vertex. Parity pins re-measured: Test_Case_1 mean quality 0.696 to 0.811, Block_O 0.680 to 0.801.

### Changed
- `docs/Mattioli_Thesis.pdf` is a rebuild of the 2017 thesis from its LaTeX source with every cross-reference and citation resolved. The OhioLINK copy prints `??` and `[?]`. The corrected PDF is archived at [10.5281/zenodo.23607233](https://doi.org/10.5281/zenodo.23607233) and attached to each GitHub release; README, `CITATION.cff` and `.zenodo.json` point at that DOI.
- Contact lines use GitHub profile links in place of email addresses.
- CI runs the DomI release-docs lint on README, `CITATION.cff` and `.zenodo.json` changes.

### Removed
- `quadmesh._topology`: private wrapper module with no source callers. Code calls `CHILmesh.ccw_edges_around_vert`, `chilmesh.quad_from_tri_pair` and `chilmesh.quads_from_tri_pairs` directly. Other CHILmesh 1.5.5 overlaps (MSH 2.2 I/O, benchmark metrics, `create_quad_domain`, `repair` edge map and merge, quality report, signed-area predicates) stay in quadmesh because the CHILmesh versions differ in padding, precision, vertex renumbering, output keys or are private.

## [0.2.5] - 2026-10-12

Documentation and metadata release, with one algorithm fix: the boundary layer is now routed as the thesis specifies.

### Added
- `quadmesh-bench` and `quadmesh.benchmark`: adapter harness comparing QuADMESH+ with other triangle-to-quad methods and, when the executables are installed, Gmsh Blossom-Quad and QuadriFlow (subprocess only, nothing vendored). Results for the bundled meshes are in `docs/benchmarks/0.3.0/`.
- `n_concave` in `compute_quality_stats` and `concave=N` in `format_quality_report`: count of quads with a reflex corner.
- `docs/algorithm.md`: one long-form document for the thesis algorithm, the port as implemented, a thesis-versus-port difference table, the experimental global-matching fallback, its relation to Blossom-Quad (Remacle et al. 2012), and MATLAB parity status.
- `tests/test_release_metadata.py`: guard test that fails when `CITATION.cff` or `README.md` names a DOI other than the Zenodo concept DOI `10.5281/zenodo.20350483`.
- Ethan J. Kubatko (Ohio State University) as second author in `CITATION.cff`.

- `preserve_boundary` option (default `False`) on `run_pipeline` and `post_process_routine`, plus `protected_points` on `post_process_routine` and `cleanup_boundary_quads`, and the CLI flag `--preserve-boundary`. With it on, boundary-quad cleanup skips any collapse that would delete an original boundary vertex and any shift that would move one. On the four bundled meshes this changes vertices lost from 12, 18, 4 and 2 to 0, at a cost of 1 to 9 extra elements and 0.001 to 0.011 mean skew. The default stays MATLAB-faithful.

### Known limitations
- Some boundary-layer quads can be concave. Smoothing can push a wide pinned boundary corner past 180 degrees. Both are tracked for a later release.

### Changed
- Test fixtures now come from the Valence API through `chilmesh.registry` (`VALENCE_TOKEN`), pinned by SHA-256. The GitHub contents fetcher, the `GITHUB_TOKEN` path and the git-blob pins are removed. `Mixed_Test.14` left the registry (Valence#347), so its tests skip.
- Dependency pin raised to `chilmesh>=1.5.5`.
- README opening states what the conversion keeps and adds, and links to `docs/algorithm.md`. The status banner no longer carries a month stamp.
- `CITATION.cff` and `README.md` cite the Zenodo concept DOI `10.5281/zenodo.20350483` in place of the version DOI `10.5281/zenodo.20351165`.
- Version is 0.2.5 in `pyproject.toml`, `src/quadmesh/__init__.py`, and `CITATION.cff`.
- `scripts/dev_setup.sh` installs chilmesh from PyPI by default. Set `QUADMESH_CHILMESH_SRC=<path>` to editable-install a local CHILmesh checkout instead.

### Fixed
- The per-layer sweep flagged the innermost layer (`n_layers - 1`) as the boundary layer. It now flags layer 0, which is the boundary layer in `chilmesh` and in `removeTrianglesFun.m`. Output keeps zero interior residual triangles, is quad-pure by default, and keeps every original boundary vertex. Mean skew on the bundled `structuredMesh1` changes from 0.696 to 0.647, and the expected values in the quality tests were updated (spec 059).
- `fem_smoother` now restores the exact coordinates of every boundary vertex after each pass. `CHILmesh.direct_smoother` pins the boundary with a penalty and left up to 2e-10 of drift (no fixed-vertices argument exists). `tests/test_boundary_pinned_smoothing.py` covers all bundled triangular meshes. By default `run_pipeline` can still drop original boundary vertices, because `cleanup_boundary_quads` collapses boundary quads as the MATLAB code does; smoothing does not cause it. Pass `preserve_boundary=True` (CLI: `--preserve-boundary`) to keep all of them.
- `AGENTS.md` and `scripts/dev_setup.sh` stated that chilmesh is not on PyPI. It is (`chilmesh>=1.2.1`).

### Removed
- `docs/algorithm_writeup.md`. Its content is section 5 of `docs/algorithm.md`, relabelled as the experimental fallback path.

## [0.2.1] - 2026-07-13

Never tagged or published. Its changes ship in 0.2.5.

### Fixed
- Faithfulness invariant RED→GREEN: reject near-flat pairing merges in the `quadmesh+` per-layer loop, so a merge whose result has a corner ≥ 177° is skipped and no degenerate quad is emitted. Interior geometric triangles are now 0 across all fixtures (#108).
- `fem_smoother` `method="fem"` now short-circuits after the first pass (the stiffness system lands on its fixed point in one pass; passes 2+ re-solved an identical system), plus a docstring correction that removes the implied convergence early-stop (#107).
- Validator layer auto-trigger is CHILmesh 1.4.0-tolerant: prefer the public `peel_layers()` and fall back to `_skeletonize()` for chilmesh < 1.4.0. Under 1.4.0 (which removed `_skeletonize`) the `hasattr` guard had gone `False` and the FR-007 layer check silently stopped firing.

### Added
- Token-free offline test coverage: the zero-interior-triangle faithfulness gate and the #21 size-drift report now run in CI on the `chilmesh.data` bundled meshes (annulus + donut), without a Valence PAT (#109, #21).

### Changed
- Pruned dead MATLAB duplicates of the now-independent `domattioli/CHILmesh` and `domattioli/ADMESH` repos, plus MATLAB-opaque `.mat`/`.14` mesh binaries (Valence provides meshes) and old result outputs. Relocated the frozen MATLAB QuADMESH+ original out of the Python `src/` tree (`src/matlab/` → `archive/matlab/`). No effect on the distributed package: all of it was already excluded from the wheel/sdist.

## [0.2.0] - 2026-07-05

### Added
- Opt-in `refuse_boundary_merge` flag (#98 option A): guards boundary-layer merges that produced geometric defects on offline boundary geo-tri baseline.
- Offline boundary geo-tri baseline pinned as #98 CI regression gate.

### Changed
- Tests CI minimized: PR-to-main + single Python 3.11 lane (#265-style conformance).
- Agent/dev-process files de-vendored (routine instructions read from DomI canon; retros moved to DomI central corpus).

## [0.1.1] - 2026-06-15

### Changed
- `chilmesh` runtime-dependency pin raised `>=0.4.0 → >=1.2.1` (tracks released chilmesh 1.2.1).
- Source archives (git archive / sdist / GitHub-release tarball / Zenodo) exclude agent + dev-process files via `.gitattributes` `export-ignore`.

### Added / Fixed (since 0.1.0)
- `method="quadmesh+"` (the published layer-ordered per-layer loop; `"layered"` alias) is the sole and default tri-to-quad method; `"faithful"` and `"matching"` removed (now raise `ValueError`) (#46).
- Greedy interior-saturating pairing of post-sweep layer leftovers (T017/T018): zero interior triangles; post-process mean quality up (Test_Case_1 0.573 → 0.696, Block_O 0.251 → 0.680).
- Test `.14` fixtures provisioned on demand from the `domattioli/Valence` registry instead of being vendored.

## [0.1.0]

- Initial Python port of QuADMESH+ (tri-to-quad generator on top of chilmesh).
