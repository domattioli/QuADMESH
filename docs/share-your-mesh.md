# Share your mesh

We are building an open collection of ADCIRC fort.14 meshes for testing mesh tools. Triangular, quadrilateral and mixed meshes of any size and region are welcome, from any generator (for example ADMESH, SMS or OceanMesh2D).

## What to send

Open an issue in this repository (https://github.com/domattioli/quadmesh/issues/new) with:

1. The .14 file. Drag it into the upload box. For a large file, paste a download link instead.
2. A license: CC-BY-4.0, CC0-1.0, ODbL-1.0, or other.
3. The tool that generated the mesh.
4. A short description: region, purpose, and resolution.
5. Your consent. Confirm that you have the right to share the mesh and that it may be redistributed under the license you chose.

Remove anything confidential from the title line of the .14 file first.

## Turn off the share hint

The `quadmesh` command prints one line to stderr after it writes the first fort.14 in a run. To turn it off, set the environment variable `QUADMESH_NO_SHARE_HINT` to any non-empty value.
