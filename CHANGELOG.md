# Changelog

All notable changes to this project will be documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Check meshes made with 0.2.6
Version 0.2.6 can return a mesh with wrong depths or without one of its islands, and it gives no message. Python calls and the `quadmesh` command are both affected. Convert such a mesh again, or check it:

- **Depth.** Nodes that the conversion added have depth 0, and nodes that smoothing moved keep the depth of their old place. This hits nearly every mesh with depth: on two bundled meshes with a sloping bed, 55 of 240 and 14 of 388 nodes had depth 0. Look for depth 0 inside the domain, and compare the water volume with the input. Versions 0.1.0 to 0.2.5 did not write depth 0 on these meshes, but moved nodes kept their old depth there too.
- **Islands.** The boundary cleanup could fill in a very small island or cut a piece off the coast. At risk are places where the water depth is small against the element length, for example 100 m elements in 10 m of water. That is the normal case with coordinates in metres; in degrees the fault rarely shows. Compare the number of islands and the area with the input. `preserve_boundary=True` kept both in our tests.
- **Open and land boundary segments.** They are not in the output. This has not changed; the `quadmesh` command now gives a warning.

### Fixed
- `tri2quad` no longer returns quads with a corner of 180 degrees or more. A small patch around each such quad is cut again; its outline stays, and no input vertex moves (#147, #145, #140). `convex_quads=False` gives the old elements and positions.
- Post-processing no longer folds elements or cuts domain corners, and it leaves far fewer poor quads. Boundary cleanup, vertex merge and both smoothers refuse a step that would fold a neighbor. A last step moves single interior vertices, and cuts a patch again where no move can help, to raise the worst corners (#140, #145).
- Water depth no longer decides which boundary quads are cleaned up. The corner angle was measured in three dimensions, so on a mesh with depth many flat boundary quads stayed. Where the depth was small against the element length, the same cleanup could fill in a small island.
- `tri2quad`, `post_process_routine` and `run_pipeline` return every node with the depth of the input bed. Before, inserted nodes had depth 0 and smoothed nodes kept the depth of their old position. At a wall without thickness, where each side has its own depth, a node takes the depth of its own side.
- `protected_points` now keeps interior vertices too, through every step of post-processing. Before, only the boundary cleanup knew the points. A point that matches no vertex, or points given without `preserve_boundary=True`, now give a warning.
- `run_pipeline(preserve_boundary=True)` works on a mesh that was read without layers. It ended in a `KeyError`.
- `run_pipeline` with `polygon` and `preserve_boundary=True` also keeps the vertices on the line where the polygon cuts the mesh. It could delete some of them.
- `tri2quad` no longer leaves interior triangles in meshes with tiny elements far from the coordinate origin, for example edges of 0.1 m in degrees. Areas are now measured from a vertex of the element.
- `tri2quad` converts very uneven meshes, where elements lie next to others many times their size, without an interior triangle. The layer sweep leaves a triangle when every change near it would fold an element; a new last step moves such a triangle through its neighbor quads to another triangle or to the boundary. Version 0.2.6 left interior triangles in 34 of 242 made-up meshes of this kind and gave no message. Meshes that had no interior triangle keep the same output.
- The point insertion of `tri2quad` no longer makes overlapping quads at a leftover boundary triangle beside a concave outline. The triangle stays if there is no valid place for the new point. The fault showed on large meshes read without layers (`compute_layers=False`): a few edges were used twice and the area grew by about 0.004 %.
- `repair_mesh` and `repair_chilmesh` no longer move boundary vertices (a clean 4 x 4 grid lost its corners), and they keep a step only if it adds no violation. A crossed quad that is in the table more than once is mended in one run.
- `repair_mesh` no longer loses area when the table holds a concave quad and a wrong order of the same four vertices. It keeps the order that fits the neighboring elements, or every order when they do not decide.
- `repair_mesh` no longer cuts area away where elements overlap, such as a quad with one of its halves as an extra row. It replaces a group of elements only when the new elements cover everything that the old ones covered; otherwise the group stays and the validator reports it. So a vertex that was pushed out of its own patch is reported and no longer mended.
- The mesh validity checker finds duplicate, inverted, collapsed and folded elements, hanging nodes, missing vertices and invalid coordinates. It no longer reports a very flat element for its own vertex.
- `quadmesh-bench` notes appear only when the results show what they say, the stored command can be run again, and an unreadable mesh or a bad option ends with a clear message.
- Post-processing no longer reads a triangle of a mixed mesh as a quad. CHILmesh pads a triangle row as `[a, b, c, c]` or `[a, b, c, a]`; the second form was missed, so doublet collapse could raise `StopIteration` and quad-vertex merge could damage the triangle (#138).
- Quad-vertex merge no longer creates a folded or non-convex element. It moves the joined vertex to a position that keeps every neighbour valid, or it skips the merge (#144).
- `fan_valence4=True` could leave an interior triangle, or a fan node with valence 3, next to a vertex split. Fans are now tracked by their node, and a stranded triangle is moved through its neighbour quads to a partner or to the ring (#133). The default path (`fan_valence4=False`) is unchanged.
- `smooth_for_quadrangulation` keeps boundary and unused nodes exactly in place, accepts either winding, does not invert valid triangles, and raises `ValueError` on bad input.
- `quad_layers.quad_layer_mesh` returns a checked counter-clockwise mesh on domains with reflex corners, or raises a clear error. Its result has a new key `odd_rings`.
- The `quadmesh` command keeps node depths. Inserted nodes had depth 0, and smoothed nodes kept the depth of their old position; every output node now gets the depth of the input surface at its place.
- The `quadmesh` command refuses input that already holds quads, exits with code 2 on bad input and with code 1 on a failed conversion or write, replaces the output file in one step, accepts a header row in the polygon CSV, and warns when open or land boundary segments are not carried to the output.
- `scripts/fetch_fixtures.py`, `scripts/size_drift_report.py` and `scripts/check_no_cpp_in_dist.sh` report failures correctly.
- Zero interior triangles is now a hard rule of QuADMESH+ (operator ruling 2026-11-04). A leftover triangle whose only ring contact is one vertex and whose vertex splits all fail the `MIN_SINE` gates was left in place (22 triangles on WNAT_Test.14, 2 interior). `SweepContext.close_by_insertion` now closes it as MATLAB edgeInsertion CASE 1 / 2 does, with no angle gate: the new vertex goes 1/3 along one ring edge and `b` moves 1/3 along the other (edgeInsertion.m:L63-L67, L132-L133). An original domain-boundary vertex is never moved; a candidate that would invert an element is rejected.

### Added
- `convex_quads` option on `tri2quad` (default `True`), and `quadmesh.convexify.convexify_quads`, which makes the quads of any conforming quad or mixed mesh strictly convex.
- `scripts/score_mesh_validity.py` scores converted meshes without using the converter.
- `quadmesh.quad_prep` and `quadmesh.quad_layers`, moved from ADMESH (operator ruling 2026-11-11: quad preparation lives in QuADMESH). `smooth_for_quadrangulation` nudges a triangulation toward right-isoceles before fusion; import it as `quadmesh.quad_prep.smooth_for_quadrangulation` or `from quadmesh import smooth_for_quadrangulation`. `quad_layers` is a prototype and is not exported at top level. 2D `np.cross` calls in `quad_layers` were replaced by an explicit expression for NumPy 2 compatibility. QuADMESH still does not depend on ADMESH.
- `run_pipeline` raises `InteriorTriangleError` (importable from `quadmesh`) when its output holds an interior triangle; `quadmesh.interior_triangle_rows` lists them.

### Changed
- **`run_pipeline` and the `quadmesh` command keep every boundary vertex of the input.** `preserve_boundary` is now `True` by default, so coast and islands stay as they are. Version 0.2.6 deleted 39 of the 408 boundary vertices of `Block_O` with its defaults. The run takes two to three times as long as with `preserve_boundary=False`, on small meshes up to four times: 6 s instead of 2.6 s for the 5,200 triangles of `Block_O`. It takes about five times as long when the triangle size changes very fast: 13 minutes for a random mesh of 8,764 such triangles. To get the old behavior, which is that of the MATLAB code, use `preserve_boundary=False` or `quadmesh --no-preserve-boundary`. The command still accepts `--preserve-boundary`. The default of `post_process_routine` does not change.
- With every boundary vertex kept, the meshes are more regular and have no flat or concave quads. A new pass evens out the layer sweep first. It also runs where islands touch each other or the coast, and it gives a `UserWarning` with the reason when it has to skip a mesh. Against `preserve_boundary=True` in 0.2.6 on the four bundled meshes: 0 quads that are not strictly convex (5 to 49 before), 67 to 97 % of the inner vertices with four quads (42 to 94 % before), and 1 to 13 % of the edges shorter than half the input size (2 to 23 % before). The two small meshes get more quads (donut 212 instead of 169, annulus 415 instead of 356), the two others fewer. That mode took 1.5 s in 0.2.6 for `Block_O` and 0.2 s for the 580 triangles of the annulus; now it takes 6 s and 3.6 s.
- **Default output differs from 0.2.6.** `run_pipeline` and `tri2quad` return other elements, because every quad is now strictly convex and `run_pipeline` keeps every boundary vertex. Element counts and quality numbers that other projects recorded with the defaults, such as the MADMESHing benchmark, have to be measured again.
- `tri2quad` raises `ValueError` for a mesh that holds quads. Before, it read three vertices of each quad and returned half of the area without an error. It also refuses triangle rows with a padding that CHILmesh cannot read: a row in a table with four columns has to be `[a, b, c, a]` or `[a, b, c, c]`.
- `tri2quad` gives a `UserWarning` for a mesh without layers (`compute_layers=False`). It then uses the experimental global matcher, as before, and not the layer sweep, so the same mesh gives another output.
- The layer sweep compares its last-resort insertions with the right element kinds. A quad could enter the valence cost as a triangle. The output of the test meshes does not change.
- `tri2quad` leaves no interior triangle in a mesh that was read without layers. `run_pipeline` raised `InteriorTriangleError` on some of them.
- `tri2quad` gives a `UserWarning` with the number of interior triangles if its output holds any. It returned them without a word.
- `validate_mesh_elements` reports a mesh with varying depth as a note (`NON_PLANAR_MESH`), not as a violation. Its new keyword `forbid_interior_triangles` (default `True`) can switch off the two rules about interior triangles.
- The layer sweep and post-processing keep their bookkeeping at the size of the layer and peel layers once per run (#137). The output is the same.
- Edge identification builds each layer at the size of the layer, not of the whole mesh. All layers of an 80,000-triangle mesh take 1.6 s instead of 16.4 s (#137). The output is the same.
- `chilmesh` must be 1.6.0 or newer and below 3.
- Minimum Python is now 3.11. Python 3.10 reached end of life in October 2026.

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
