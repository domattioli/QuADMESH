"""Select the triangles to convert. Port of MATLAB createQuadDomain.m.

MATLAB can also select by the distance from the shoreline; that is not ported.
"""

from __future__ import annotations

from typing import Optional, Sequence, Union

import numpy as np
from matplotlib.path import Path as MplPath

from chilmesh import CHILmesh


PolygonInput = Union[np.ndarray, Sequence[np.ndarray]]


def create_quad_domain(mesh: CHILmesh, polygon: Optional[PolygonInput] = None) -> CHILmesh:
    """The triangles of ``mesh`` with at least one vertex inside ``polygon``.

    Args:
        mesh: Triangular CHILmesh.
        polygon: One ``(N, 2)`` array of XY points, or a list of such arrays
            (their union). ``None`` selects all triangles.

    Returns:
        New CHILmesh. It keeps all vertices, also those that no triangle uses.

    Raises:
        ValueError: no triangle has a vertex inside.
    """
    if polygon is None:
        return mesh.copy() if hasattr(mesh, "copy") else mesh

    # Normalise to list of polygons.
    if isinstance(polygon, np.ndarray) and polygon.ndim == 2:
        polygons = [polygon]
    else:
        polygons = [np.asarray(p) for p in polygon]

    in_pts = np.zeros(mesh.n_verts, dtype=bool)
    xy = mesh.points[:, :2]
    for poly in polygons:
        path = MplPath(np.asarray(poly)[:, :2])
        in_pts |= path.contains_points(xy)

    elem_in = np.any(in_pts[mesh.connectivity_list[:, :3]], axis=1)
    if not elem_in.any():
        raise ValueError("no triangle has a vertex inside the polygon")

    sub_conn = mesh.connectivity_list[elem_in]
    return CHILmesh(sub_conn, mesh.points.copy(), grid_name=getattr(mesh, "grid_name", None))
