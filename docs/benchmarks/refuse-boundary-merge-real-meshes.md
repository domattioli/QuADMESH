# Two ways to avoid flat boundary quads, measured on ADCIRC meshes

The numbers on this page were measured with an earlier version: the current version returns 0 flat quads on `Block_O`, with and without the option, and not 274.

The sweep makes quads with a corner near 180 degrees along the boundary. Two changes that only alter connectivity were measured against that. Neither helps.

In the tables, a flat quad has a corner of 178 degrees or more, or an edge of length zero. No run left an interior triangle.

## Keep leftover boundary triangles (`refuse_boundary_merge=True`)

The option leaves a leftover triangle with two or three boundary edges as a triangle.

| Mesh | Input triangles | Flat quads, default | Flat quads, option | Skew mean, default | Skew mean, option |
|---|---|---|---|---|---|
| Test_Case_1 | 2,417 | 97 | 97 | 0.5593 | 0.5593 |
| Block_O | 5,214 | 274 | 274 | 0.5418 | 0.5418 |
| LakeErie_5k_500 | 24,910 | 1,684 | 1,684 | 0.5071 | 0.5071 |
| Deleware_Bay | 26,698 | 1,724 | 1,724 | 0.5275 | 0.5275 |
| WNAT_Hagen | 98,365 | 5,723 | 5,723 | 0.4993 | 0.4993 |
| WNAT_Onur | 246,186 | 15,730 | 15,730 | 0.5047 | 0.5047 |

The option changes nothing on these meshes, because the flat quads do not come from the leftover triangles. Script: `scripts/exp_refuse_boundary_merge.py`.

## Flip edges in the boundary layer before the sweep

Edge flips in the boundary layer reduce the number of unmatched triangles there. This was an experiment; the code is not in the package.

| Mesh | Flips | Unmatched triangles | Flat quads | Skew mean |
|---|---|---|---|---|
| Test_Case_1 | 7 | 7 to 0 | 97 to 97 | 0.5593 to 0.5597 |
| Block_O | 34 | 34 to 0 | 274 to 290 | 0.5418 to 0.5379 |
| LakeErie_5k_500 | 200 | 201 to 1 | 1,684 to 1,812 | 0.5071 to 0.5019 |

The flips add flat quads and lower the mean skew slightly on the two larger meshes. The outline of the domain fixes the shape of a quad that follows it, so a change of connectivity alone does not remove the flat corner (issue [#90](https://github.com/domattioli/QuADMESH/issues/90)).
