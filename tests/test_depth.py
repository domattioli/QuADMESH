"""Depth transfer from the input triangles to the output nodes."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import chilmesh
import numpy as np
import pytest
from chilmesh import CHILmesh

import _validity as ref
from quadmesh import tri2quad
from quadmesh.cli import main
from quadmesh.depth import carry_depth, interpolate_depth
from quadmesh.pipeline import run_pipeline
from quadmesh.post_process import post_process_routine

SQUARE = np.array([[0, 0, 1], [2, 0, 5], [2, 2, -3], [0, 2, 4]], dtype=float)
TRIS = np.array([[0, 1, 2], [0, 2, 3]])
NO_ROWS = np.zeros((0, 3), dtype=int)


def test_input_node_keeps_its_exact_depth_in_any_order():
    order = [2, 0, 3, 1]
    assert interpolate_depth(SQUARE, TRIS, SQUARE[order]).tolist() == SQUARE[order, 2].tolist()


def test_depth_comes_from_the_triangle_that_holds_the_node():
    xy = np.array([[1.5, 0.5], [0.5, 1.5], [1.0, 1.0]])
    # First triangle: z = 1 + 2x - 4y. Second triangle: z = 1 - 3.5x + 1.5y.
    assert np.allclose(interpolate_depth(SQUARE, TRIS, xy), [2.0, 1.5, -1.0])


def test_node_just_outside_takes_the_depth_on_the_boundary():
    gap = 1e-6
    z = interpolate_depth(SQUARE, TRIS, np.array([[1.0, -gap], [2.5, 2.5]]))
    # The slope along that edge is 2, so a shift by the gap moves z by 2 gap.
    assert abs(z[0] - 3.0) <= 2 * gap
    assert z[1] == -3.0


def test_holder_beyond_the_nearest_centroids_and_far_from_the_origin():
    """A long triangle next to many small ones, at UTM-size coordinates."""
    n = 40
    x = np.linspace(0, 1, n + 1)
    pts = np.array([[v, 0.0, 0.0] for v in x] + [[0.5, 50.0, 0.0]] + [[v, -0.01, 0.0] for v in x])
    pts[:, 2] = 2 * pts[:, 0] - pts[:, 1] + 7
    fan = [[i, i + 1, n + 1] for i in range(n)]
    strip = [[n + 2 + i, n + 3 + i, i + 1] for i in range(n)]
    strip += [[n + 2 + i, i + 1, i] for i in range(n)]
    xy = np.array([[0.5125, 0.02], [0.03, 0.001]])
    want = 2 * xy[:, 0] - xy[:, 1] + 7
    shift = np.array([5e5, 4e6])
    pts[:, :2] += shift
    got = interpolate_depth(pts, np.array(fan + strip), xy + shift)
    assert np.allclose(got, want, atol=1e-6)


def test_triangle_without_area_is_never_used():
    pts = np.vstack([SQUARE, [[1, 1, 99.0]]])  # node 4 lies on the diagonal
    tris = np.vstack([TRIS, [[0, 4, 2]]])
    assert np.allclose(interpolate_depth(pts, tris, np.array([[0.5, 0.5]])), [0.0])


def test_node_that_shares_its_place_with_another_keeps_its_own_depth():
    """Two input nodes at one position, as on both sides of a thin wall."""
    pts = np.array([[0, 0, 1], [1, 0, 2], [0, 1, 3], [1, 0, 8], [0, 1, 9], [1, 1, 7]], dtype=float)
    tris = np.array([[0, 1, 2], [3, 5, 4]])
    assert interpolate_depth(pts, tris, pts).tolist() == pts[:, 2].tolist()


def test_far_outside_node_takes_the_closest_point_of_the_outline():
    """Not the closest input node, and not a point on an inner edge."""
    assert np.allclose(interpolate_depth(SQUARE, TRIS, np.array([[0.5, -3.0]])), [2.0])


@pytest.mark.parametrize("turn", [1, -1])
@pytest.mark.parametrize("start", range(4))
def test_concave_quad_is_cut_inside_itself(start, turn):
    """The dart has its inner corner at (1, 1). The other cut leaves the dart."""
    pts = np.array([[0, 0, 0], [4, 1, 0], [0, 2, 0], [1, 1, 6]], dtype=float)
    row = np.roll([0, 1, 2, 3], start)[::turn]
    source = SimpleNamespace(points=pts, connectivity_list=row[None])
    out = SimpleNamespace(points=np.array([[2.5, 1.0, 0.0]]), connectivity_list=NO_ROWS)
    # Halfway between the inner corner (depth 6) and the tip (depth 0).
    assert np.allclose(carry_depth(source, out).points[0, 2], 3.0)


# The meshes that the conversion returns, on beds that are not flat.
BUNDLED = Path(chilmesh.__file__).parent / "data"
MESHES = ["donut_domain.fort.14", "annulus_200pts.fort.14"]
BEDS = {
    "sloping": lambda x, y: 3 * x - 7 * y + 2,
    "bumpy": lambda x, y: 4 + np.sin(3 * x) * np.cos(5 * y),
}
CONVERSIONS = {
    "tri2quad": tri2quad,
    "tri2quad, sweep only": lambda m: tri2quad(m, convex_quads=False),
    "tri2quad, fan": lambda m: tri2quad(m, fan_valence4=True),
    "pipeline": lambda m: run_pipeline(m, preserve_boundary=True),
    "pipeline, boundary may change": lambda m: run_pipeline(m, preserve_boundary=False),
    "pipeline, fan": lambda m: run_pipeline(m, preserve_boundary=True, fan_valence4=True),
    "pipeline, truss": lambda m: run_pipeline(m, preserve_boundary=True, truss_smooth=True),
    "pipeline, no post-process": lambda m: run_pipeline(m, do_post_process=False),
    "post-process, repair": lambda m: post_process_routine(
        tri2quad(m, convex_quads=False), repair=True),
}


def _with_bed(name: str, bed) -> CHILmesh:
    mesh = CHILmesh.read_from_fort14(BUNDLED / name)
    points = np.array(mesh.points)
    points[:, 2] = bed(points[:, 0], points[:, 1])
    return CHILmesh(np.array(mesh.connectivity_list), points)


@lru_cache(maxsize=None)
def _converted(name: str, bed: str, how: str):
    """``(input, output)``; the input must come back as it was."""
    mesh = _with_bed(name, BEDS[bed])
    given = np.array(mesh.points), np.array(mesh.connectivity_list)
    out = CONVERSIONS[how](mesh)
    assert np.array_equal(mesh.points, given[0])
    assert np.array_equal(mesh.connectivity_list, given[1])
    return mesh, out


@pytest.mark.parametrize("how", CONVERSIONS)
@pytest.mark.parametrize("name", MESHES)
def test_sloping_bed_is_reproduced_at_every_node(name, how):
    """Linear interpolation is exact on a plane, so only rounding is left."""
    _, out = _converted(name, "sloping", how)
    x, y, z = np.asarray(out.points).T
    assert np.abs(z - BEDS["sloping"](x, y)).max() < 1e-12


def _det(u, v):
    return u[..., 0] * v[..., 1] - u[..., 1] * v[..., 0]


def _assert_nodes_on_surface(out, points, triangles, least=21) -> None:
    """A node that is still in its place keeps its depth to the last bit. Every
    other node lies on a triangle that holds it, checked one by one."""
    given = {(x, y): z for x, y, z in points.tolist()}
    corners = points[triangles]
    a, b, c = corners.transpose(1, 0, 2)
    whole = _det(b - a, c - a)
    kept = moved = 0
    for x, y, z in np.asarray(out.points).tolist():
        if (x, y) in given:
            assert z == given[x, y]
            kept += 1
            continue
        u, v, w = (corners - [x, y, 0]).transpose(1, 0, 2)
        weights = np.stack([_det(v, w), _det(w, u), _det(u, v)], axis=1) / whole[:, None]
        holds = weights.min(axis=1) > -1e-9
        depths = (weights[holds] * corners[holds, :, 2]).sum(axis=1)
        assert len(depths) and np.abs(depths - z).min() < 1e-9
        moved += 1
    assert kept > 50 and moved >= least


@pytest.mark.parametrize("how", [k for k in CONVERSIONS if k != "post-process, repair"])
@pytest.mark.parametrize("name", MESHES)
def test_bumpy_bed_is_the_surface_of_the_input_triangles(name, how):
    mesh, out = _converted(name, "bumpy", how)
    # The sweep alone adds 4 vertices to the donut and moves none.
    least = 4 if (name, how) == ("donut_domain.fort.14", "tri2quad, sweep only") else 21
    _assert_nodes_on_surface(out, np.asarray(mesh.points), mesh.connectivity_list[:, :3], least)


@pytest.mark.parametrize("repair", [False, True])
def test_post_process_alone_takes_the_depth_from_its_own_input(repair):
    """Its input holds quads. Either cut of a quad is a fair reading of its bed."""
    quads = tri2quad(_with_bed(MESHES[0], BEDS["bumpy"]))
    out = post_process_routine(quads, repair=repair)
    rows = np.asarray(quads.connectivity_list)
    triangles = np.vstack([rows[:, k] for k in ([0, 1, 2], [0, 2, 3], [0, 1, 3], [1, 2, 3])])
    _assert_nodes_on_surface(out, np.asarray(quads.points), triangles)


@pytest.mark.parametrize("how", CONVERSIONS)
def test_depth_changes_neither_places_nor_elements(how):
    _, sloping = _converted(MESHES[0], "sloping", how)
    _, bumpy = _converted(MESHES[0], "bumpy", how)
    flat = CONVERSIONS[how](_with_bed(MESHES[0], lambda x, y: 0 * x))
    assert not np.asarray(flat.points)[:, 2].any()
    for out in (sloping, bumpy):
        assert np.array_equal(out.connectivity_list, flat.connectivity_list)
        assert np.array_equal(out.points[:, :2], flat.points[:, :2])


def test_mesh_without_depth_is_returned_untouched():
    out = SimpleNamespace(points=np.array([[0.5, 0.5, 0.0]]), connectivity_list=NO_ROWS)
    before = out.points
    source = SimpleNamespace(points=SQUARE * [1, 1, 0], connectivity_list=TRIS)
    assert carry_depth(source, out).points is before


def test_arrays_shared_with_the_source_are_not_written():
    """The post-process can hand back a mesh that holds the caller's arrays."""
    points = SQUARE.copy()
    out = SimpleNamespace(points=points, connectivity_list=TRIS)
    source = SimpleNamespace(points=SQUARE[[0, 1, 2, 3]] + [0, 0, 1], connectivity_list=TRIS)
    carry_depth(source, out)
    assert np.array_equal(points, SQUARE)
    assert out.points[:, 2].tolist() == (SQUARE[:, 2] + 1).tolist()


def test_command_line_writes_the_depths_of_the_pipeline(tmp_path):
    """One place makes the depths, so both ways give the same ones."""
    src, dst = tmp_path / "in.14", tmp_path / "out.14"
    _with_bed(MESHES[0], BEDS["bumpy"]).write_to_fort14(str(src))
    assert main([str(src), "-o", str(dst)]) == 0
    want = run_pipeline(CHILmesh.read_from_fort14(src))
    got = CHILmesh.read_from_fort14(dst)
    assert np.allclose(got.points, want.points, rtol=0, atol=1e-6)


# A wall without thickness: two parts share a line, each with its own nodes.
SIDES = {
    "one step": (lambda x, y: 1 + 0 * x, lambda x, y: 9 + 0 * x),
    "two slopes": (lambda x, y: x + 2 * y + 1, lambda x, y: 30 - 3 * x + y),
}


def _two_basins(seed: int, left, right):
    """``(mesh, x of the wall)``: a random mesh and its mirror image."""
    points, tris = ref.random_mesh(seed)
    wall = points[:, 0].max()
    mirror = np.c_[2 * wall - points[:, 0], points[:, 1]]
    bed = np.r_[np.c_[points, left(*points.T)], np.c_[mirror, right(*mirror.T)]]
    return CHILmesh(np.r_[tris, tris[:, ::-1] + len(points)], bed), wall


@pytest.mark.parametrize("bed", SIDES)
@pytest.mark.parametrize("how", ["tri2quad", "tri2quad, fan", "pipeline",
                                 "pipeline, boundary may change", "post-process, repair"])
def test_each_side_of_a_wall_keeps_its_own_bed(how, bed):
    """A node put on the wall lies on triangles of both sides."""
    left, right = SIDES[bed]
    on_wall = 0
    for seed in (1, 9, 3):
        mesh, wall = _two_basins(seed, left, right)
        given = {tuple(p) for p in mesh.points[:, :2].tolist()}
        out = CONVERSIONS[how](mesh)
        x, y, z = np.asarray(out.points).T
        is_right = np.zeros(len(x), dtype=bool)
        for row in np.asarray(out.connectivity_list):
            is_right[row] = x[row].mean() > wall
        assert np.abs(z - np.where(is_right, right(x, y), left(x, y))).max() < 1e-9
        on_wall += sum((wall, q) not in given for q in y[x == wall])
    assert on_wall > 0  # otherwise there was nothing to get wrong


def test_wall_with_nodes_at_other_places_on_each_side():
    """An output node of the right part sits exactly on a node of the left one,
    where the right part has an edge."""
    source = SimpleNamespace(
        points=np.array([[0, 1, 1], [1, 0, 1], [1, 1, 1], [1, 2, 1],
                         [1, 0, 9], [1, 2, 9], [2, 1, 9]], dtype=float),
        connectivity_list=np.array([[0, 1, 2], [0, 2, 3], [4, 6, 5]]))
    out = SimpleNamespace(
        points=np.r_[source.points[:, :2], [[1, 1]]] @ np.eye(2, 3),
        connectivity_list=np.array([[0, 1, 2], [0, 2, 3], [4, 6, 7], [7, 6, 5]]))
    assert carry_depth(source, out).points[:, 2].tolist() == [1, 1, 1, 1, 9, 9, 9, 9]


def test_reflex_corner_on_a_wall_keeps_its_side():
    """Around the tip corner of the left part two large triangles lie beside the
    narrow right part. The mean of their directions points into the right part."""
    left = np.array([[0, 0], [4, 5], [-4, 5], [-1, -1], [1, -1]], dtype=float)
    fan = [[0, 2, 3], [0, 3, 4], [0, 4, 1]]
    right = left[[0, 1, 2]]
    bed = np.r_[np.c_[left, np.full(5, 1.0)], np.c_[right, np.full(3, 9.0)]]
    source = SimpleNamespace(points=bed, connectivity_list=np.array([*fan, [5, 6, 7]]))
    out = SimpleNamespace(points=bed * [1, 1, 0], connectivity_list=source.connectivity_list)
    assert carry_depth(source, out).points[:, 2].tolist() == bed[:, 2].tolist()
