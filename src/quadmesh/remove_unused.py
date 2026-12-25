"""Drop unreferenced vertices from a mesh. Port of MATLAB RemoveUnusedVertices.

MATLAB gets the vertices to remove from the caller. Here they are the ones that
the connectivity list does not use.
"""

from __future__ import annotations

import numpy as np

from chilmesh import CHILmesh


def remove_unused_vertices(mesh: CHILmesh, compute_layers: bool = True) -> CHILmesh:
    """Drop the vertices that no element uses and number the others again.

    ``compute_layers=False`` skips the layer peel of a rebuilt mesh.
    """
    used = np.unique(mesh.connectivity_list.ravel())
    if used.size == mesh.n_verts or mesh.n_elems == 0:
        return mesh

    new_mesh = mesh.submesh(
        np.arange(mesh.n_elems), compute_layers=compute_layers, compute_adjacencies=True
    )
    # submesh suffixes grid_name with "_submesh"; keep the caller's name.
    new_mesh.grid_name = getattr(mesh, "grid_name", None)
    return new_mesh
