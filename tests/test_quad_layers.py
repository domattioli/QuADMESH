"""Tests for the quad_layers prototype.

Smoke tests on a quarter annulus, then the contract on polygon domains: a
valid counter-clockwise mesh that covers the domain, or a clear error.
"""
import numpy as np
import pytest

from quadmesh.quad_layers import (
    _cross2,
    _peel_rings,
    enforce_corner_templates,
    quad_layer_mesh,
    resample_boundary,
    travel_field,
)

RO, RI, H = 152.4, 60.96, 7.62


def _loop(m=200):
    a = np.linspace(0, np.pi / 2, m)
    loop = np.vstack([
        np.c_[np.linspace(RI, RO, m)[:-1], np.zeros(m - 1)],
        np.c_[RO * np.cos(a), RO * np.sin(a)][:-1],
        np.c_[np.zeros(m - 1), np.linspace(RO, RI, m)[:-1]],
        np.c_[RI * np.cos(a[::-1]), RI * np.sin(a[::-1])][:-1],
    ])
    return loop, [0, m - 1, 2 * (m - 1), 3 * (m - 1)]


def _fh(P):
    return np.full(len(np.atleast_2d(P)), H)


def test_boundary_prepass_even_and_on_size():
    loop, corners = _loop()
    b, cm = resample_boundary(loop, corners, _fh)
    assert len(b) % 2 == 0 and cm.sum() == 4
    e = np.hypot(*(np.roll(b, -1, 0) - b).T) / H
    assert e.min() > 0.9 and e.max() < 1.1


def test_layered_mesh_rings_even_and_corner_quads():
    loop, corners = _loop()
    r = quad_layer_mesh(loop, corners, _fh, niter=30, freeze=5)
    P, T = r["points"], r["elements"]
    u, w = P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]
    a = u[:, 0] * w[:, 1] - u[:, 1] * w[:, 0]
    assert np.all(np.abs(a) > 1e-9)
    assert all(n % 2 == 0 for n in _peel_rings(T))
    for c in loop[corners]:
        v = int(np.argmin(np.hypot(*(P - c).T)))
        assert int((T == v).any(1).sum()) == 2


# --- Contract on polygon domains -------------------------------------

_SQUARE = [[0, 0], [1, 0], [1, 1], [0, 1]]
_L_SHAPE = [[0, 0], [2, 0], [2, 1], [1, 1], [1, 2], [0, 2]]
_TEE = [[0, 0], [3, 0], [3, 1], [2, 1], [2, 2.2], [1, 2.2], [1, 1], [0, 1]]
# Two rooms of different depth: the small one runs out of layers first.
_ROOMS = [
    [0, 0], [2, 0], [2, 0.8], [3, 0.8], [3, 0.4], [4.2, 0.4],
    [4.2, 1.6], [3, 1.6], [3, 1.2], [2, 1.2], [2, 2], [0, 2],
]
_ROOMS_MIRRORED = [[4.2 - x, y] for x, y in _ROOMS][::-1]


def _polygon(vertices, m=60):
    """Closed polygon with ``m`` points per side; returns (loop, corner ids)."""
    v = np.asarray(vertices, dtype=float)
    s = np.arange(m)[:, None] / m
    loop = np.vstack([a + s * (b - a) for a, b in zip(v, np.roll(v, -1, 0), strict=True)])
    return loop, list(range(0, m * len(v), m))


def _const(h):
    return lambda P: np.full(len(P), h)


def _areas(P, T):
    return 0.5 * _cross2(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]])


def _min_angle(P, T):
    out = []
    for i in range(3):
        u = P[T[:, (i + 1) % 3]] - P[T[:, i]]
        v = P[T[:, (i + 2) % 3]] - P[T[:, i]]
        out.append(np.arctan2(np.abs(_cross2(u, v)), (u * v).sum(1)))
    return np.degrees(np.min(out))


@pytest.mark.parametrize(
    "vertices, h",
    [
        (_SQUARE, 0.1),
        (_SQUARE[::-1], 0.1),  # clockwise loop
        (_L_SHAPE, 0.12),
        (_L_SHAPE, 0.2),  # needs the core-node drop to get even rings
        (_TEE, 0.2),
        (_ROOMS, 0.2),
        (_ROOMS_MIRRORED, 0.2),
    ],
    ids=["square", "square-cw", "L-fine", "L-coarse", "tee", "rooms", "rooms-mirrored"],
)
def test_mesh_covers_the_polygon_with_valid_triangles(vertices, h):
    loop, corners = _polygon(vertices)
    boundary, _ = resample_boundary(loop, corners, _const(h))
    r = quad_layer_mesh(loop, corners, _const(h), niter=20, freeze=5)
    P, T = r["points"], r["elements"]
    x, y = np.asarray(vertices, dtype=float).T
    area = abs(0.5 * np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))

    assert np.all(_areas(P, T) > 0), "clockwise or flat triangle"
    assert _areas(P, T).sum() == pytest.approx(area, rel=1e-9)
    assert _min_angle(P, T) > 15.0
    assert len(np.unique(T)) == len(P) == len(r["ring"]), "node without a triangle"
    np.testing.assert_array_equal(P[: len(boundary)], boundary)
    e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    e, count = np.unique(e, axis=0, return_counts=True)
    i = np.arange(len(boundary))
    rim = np.unique(np.sort(np.c_[i, np.roll(i, -1)], axis=1), axis=0)
    np.testing.assert_array_equal(e[count == 1], rim)
    assert count.max() == 2
    assert r["odd_rings"] == 0
    assert all(n % 2 == 0 for n in _peel_rings(T))


@pytest.mark.parametrize("scale, shift", [(1e-7, 0.0), (1.0, 1e6), (1e5, 4e6)])
def test_result_does_not_depend_on_units_or_origin(scale, shift):
    """Degrees near zero and metres far from the origin give the same mesh."""
    loop, corners = _polygon(_SQUARE)
    want = quad_layer_mesh(loop, corners, _const(0.1), niter=20, freeze=5)
    got = quad_layer_mesh(
        loop * scale + shift, corners, _const(0.1 * scale), niter=20, freeze=5
    )
    assert len(got["elements"]) == len(want["elements"])
    assert got["last_level"] == want["last_level"] == 4
    np.testing.assert_allclose(
        _areas(got["points"], got["elements"]).sum(), scale**2, rtol=1e-6
    )


def test_repeated_corner_and_closing_vertex_are_harmless():
    """Both used to add part of the loop a second time."""
    loop, corners = _polygon(_SQUARE)
    want, want_mask = resample_boundary(loop, corners, _const(0.1))
    closed = np.vstack([loop, loop[:1]])
    got, mask = resample_boundary(closed, corners + [0, len(loop)], _const(0.1))
    np.testing.assert_allclose(got, want, atol=1e-12)
    np.testing.assert_array_equal(mask, want_mask)


_BOW_TIE = _polygon([[0, 0], [1, 1], [1, 0], [0, 1]])
_HOLE_BY_SLIT = _polygon([
    [0, 0], [2, 0], [2, 2], [0, 2], [0, 1], [0.7, 1], [0.7, 1.3],
    [1.3, 1.3], [1.3, 0.7], [0.7, 0.7], [0.7, 1], [0, 1],
])


@pytest.mark.parametrize(
    "loop, corners, fh, match",
    [
        (*_BOW_TIE, _const(0.08), "touches or crosses itself"),
        (*_HOLE_BY_SLIT, _const(0.1), "holes are not supported"),
        (_polygon(_SQUARE)[0], [], _const(0.1), "at least one loop vertex"),
        (_polygon(_SQUARE)[0], [0, 60, 120, -60], _const(0.1), "loop indices"),
        (_polygon(_SQUARE)[0], [0, 10_000], _const(0.1), "loop indices"),
        (np.full((9, 2), np.nan), [0], _const(0.1), "NaN"),
        (np.zeros((9, 3)), [0], _const(0.1), r"\(N, 2\)"),
        (np.array([[0.0, 0.0], [1.0, 0.0]]), [0], _const(0.1), "at least 3"),
        (*_polygon(_SQUARE), _const(0.0), "finite and positive"),
        (*_polygon(_SQUARE), _const(-0.1), "finite and positive"),
        (*_polygon(_SQUARE), _const(np.nan), "finite and positive"),
        (*_polygon(_SQUARE), lambda P: 0.1, "fh must return shape"),
        (*_polygon(_SQUARE), _const(0.4), "no full layer fits"),
    ],
    ids=[
        "bow-tie", "hole-by-slit", "no-corner", "negative-corner", "corner-range",
        "nan-loop", "3-columns", "2-points", "h-zero", "h-negative", "h-nan",
        "h-scalar", "too-thin",
    ],
)
def test_input_outside_the_scope_raises_value_error(loop, corners, fh, match):
    with pytest.raises(ValueError, match=match):
        quad_layer_mesh(loop, corners, fh, niter=5, freeze=2)


def test_travel_field_is_distance_over_size():
    """tau is distance / h inside, 0 on the loop and negative outside."""
    loop, _ = _polygon(_SQUARE)
    h = 0.1
    tau, _ = travel_field(loop, _const(h), h / 6)
    P = np.random.default_rng(0).uniform(0, 1, (500, 2))
    exact = np.minimum(P, 1.0 - P).min(1) / h
    np.testing.assert_allclose(tau(P), exact, atol=0.05)
    assert np.all(tau([[-0.01, 0.5], [0.5, 1.01]]) < 0)


def test_cross2_has_the_sign_of_the_3d_cross_product():
    a, b = np.random.default_rng(1).normal(size=(2, 20, 2))
    pad = np.zeros((20, 1))
    np.testing.assert_allclose(
        _cross2(a, b), np.cross(np.hstack([a, pad]), np.hstack([b, pad]))[:, 2]
    )


def test_corner_template_does_not_flip_a_reflex_quad():
    """A blocking edge inside a non-convex quad must stay.

    Node 5 blocks the corner (0, 0). It lies between the corner and the line
    from node 1 to the ring-1 node 4, so flipping edge (0, 5) would lay one
    triangle over another.
    """
    P = np.array([[0, 0], [1, 0], [1, 1], [0, 1], [0.35, 0.35], [0.3, 0.1]], dtype=float)
    ring = np.array([0, 0, 0, 0, 1, -1])
    t = np.array([[0, 1, 5], [0, 4, 5], [1, 4, 5], [1, 2, 4], [2, 3, 4], [0, 3, 4]])
    assert np.abs(_areas(P, t)).sum() == pytest.approx(1.0)
    out = enforce_corner_templates(P, t, ring, P[:4], P[:1])
    assert np.abs(_areas(P, out)).sum() == pytest.approx(1.0)


def test_peel_rings_stops_on_a_surface_without_boundary():
    """A closed surface has nothing to peel; this used to loop forever."""
    tetrahedron = np.array([[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]])
    with pytest.raises(ValueError, match="no boundary edge"):
        _peel_rings(tetrahedron)
