# quadmesh.validation

Checks whether the elements of a triangle, quad or mixed mesh form a valid mesh.
Promotion to `chilmesh.validate` is tracked at issue #142.

```python
from quadmesh.validation import validate_mesh_elements

report = validate_mesh_elements(mesh)   # mesh.connectivity_list, mesh.points
report.ok                               # True when there is no violation
report.categories()                     # {"INVERTED_ELEMENT": 2, ...}
report.violations[0].element_ids        # rows of connectivity_list
```

`mesh` is a `CHILmesh` or any object with `connectivity_list` (m rows of 3 or 4
vertex IDs) and `points` (n rows of x, y and optional z). In a 4-column table a
triangle is `[a,b,c,a]`, `[a,b,c,c]` or `[a,b,c,-1]`. The arrays are not
changed. If the mesh has an empty `layers` attribute, `peel_layers()` fills it.

A `CHILmesh` turns clockwise rows counter-clockwise when it is built. To find
inverted elements, check the arrays before you build one, or after you changed
`points` or `connectivity_list` in place.

A mesh of triangles, or a mixed mesh in which triangles are wanted:

```python
validate_mesh_elements(mesh, forbid_interior_triangles=False)
```

This switches off `INTERIOR_TRIANGLE_FORBIDDEN` and
`INTERIOR_LAYER_TRIANGLE_FORBIDDEN`. The layers are then not computed.

Every check uses x and y only, so the depth in z does not change the result.

## Violations

| Category | Meaning | `element_ids` |
|---|---|---|
| `INVERTED_ELEMENT` | Clockwise vertex order, also after a fold | 1 |
| `DEGENERATE_ZERO_AREA` | No thicker than `tol` | 1 |
| `NONCONVEX_QUAD` | A corner of 180 degrees or more (sine at most 1e-9) | 1 |
| `SELF_INTERSECTING_QUAD` | Two opposite sides cross; `edge_ids` names them | 1 |
| `DEGENERATE_QUAD_DUPLICATE_VERTEX` | A repeated vertex that is not triangle padding, such as `[a,b,b,c]` | 1 |
| `UNSUPPORTED_ELEMENT_ARITY` | Fewer than 3 distinct vertices, or a table without 3 or 4 columns | 1 |
| `INTERIOR_TRIANGLE_FORBIDDEN` | A triangle without a domain-boundary edge (an edge of one element only) | 1 |
| `INTERIOR_LAYER_TRIANGLE_FORBIDDEN` | A triangle outside the first CHILmesh layer | 1 |
| `DUPLICATE_ELEMENT` | Same vertices as an earlier element | 2 |
| `EDGE_CROSSING` | Common area, and sides without a common vertex cross | 2 |
| `INTERIOR_OVERLAP` | Common area without such a crossing | 2 |
| `HANGING_NODE` | A vertex of another element inside a boundary edge, within 1e-6 of its length | 1 |
| `VERTEX_INDEX_OUT_OF_RANGE` | No such vertex. Nothing else is checked | 1 |
| `NON_FINITE_COORDINATE` | A coordinate is NaN or infinite. Nothing else is checked | 0 |

Notes do not make a mesh invalid: `EMPTY_MESH`, `UNUSED_VERTEX`,
`NON_PLANAR_MESH` (z varies by more than `tol`), `LAYERS_AUTO_TRIGGERED`,
`LAYERS_AUTO_TRIGGER_FAILED`.

## What it cannot see

A missing element looks like a hole in the domain, and a vertex that was lost
from the boundary leaves a valid mesh behind. Both need the input mesh for a
comparison. Two parts that touch along an edge but have their own vertices
there are a slit, which is valid.

## Tolerance and cost

`tol` is a length in the unit of the coordinates. The default is 1e-12 times
the diagonal of the bounding box. Overlaps that are not deeper than `tol` are
ignored. Position, rotation and unit of the coordinates do not change the
result.

100 000 elements take about 2 seconds, plus 1.5 seconds if the layers must be
computed. The time grows nearly in proportion to the number of elements, also
on a graded mesh.

## Layout

- `types.py`: `Violation`, `InformationalNote`, `MeshValidityReport`
- `predicates.py`: row padding, area, corners, crossings, overlap depth
- `broadphase.py`: pairs of elements whose bounding boxes touch
- `validator.py`: `validate_mesh_elements`
- `fixtures.py`: small meshes with one planted defect
