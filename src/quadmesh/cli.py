"""The ``quadmesh`` command. Replaces MATLAB Main.m without the GUI."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import numpy as np

from chilmesh import CHILmesh

from .cleanup_boundary_quads import boundary_points, count_lost_points
from .create_quad_domain import create_quad_domain
from .pipeline import InteriorTriangleError, run_pipeline
from .share_hint import maybe_log_share_hint
from .quality_report import compute_quality_stats, format_quality_report


def _is_number_row(line: str) -> bool:
    """True when every comma-separated field of ``line`` is a number."""
    try:
        [float(field) for field in line.split(",")]
    except ValueError:
        return False
    return True


def _load_polygon(path: Path) -> np.ndarray:
    """Load CSV of XY points. Two columns (x, y). Header row optional."""
    text = path.read_text(encoding="utf-8-sig")
    lines = [ln.split("#")[0] for ln in text.splitlines()]
    lines = [ln for ln in lines if ln.strip()]
    if lines and not _is_number_row(lines[0]):
        lines = lines[1:]
    if len(lines) < 3:
        raise ValueError(f"polygon CSV must have ≥3 points; got {len(lines)}")
    data = np.loadtxt(lines, delimiter=",", ndmin=2)
    if data.shape[1] < 2:
        raise ValueError(f"polygon CSV must have ≥2 cols (XY); got {data.shape}")
    return data[:, :2]


def _count(text: str) -> int:
    """argparse type: an integer that is not negative."""
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {value}")
    return value


def _output_problem(path: Path) -> str | None:
    """Why ``path`` cannot be written, or None. Checked before the conversion
    starts, so a typing error does not cost the whole run."""
    if path.is_dir():
        return f"output is a directory: {path}"
    if not path.parent.is_dir():
        return f"output directory not found: {path.parent}"
    if not os.access(path if path.exists() else path.parent, os.W_OK):
        return f"output is not writable: {path}"
    return None


def _write_output(mesh: CHILmesh, path: Path) -> None:
    """Write ``mesh`` to ``path``; on failure ``path`` keeps its old content.

    The mesh goes to a temporary file in the same directory, which then
    replaces ``path`` in one step. The output may therefore be the input
    file. A device or pipe such as ``/dev/stdout`` cannot be replaced and is
    written directly.
    """
    target = Path(os.path.realpath(path))
    if target.exists() and not target.is_file():
        mesh.write_to_fort14(str(target))
        return
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        mesh.write_to_fort14(str(tmp))
        if target.exists():
            tmp.chmod(target.stat().st_mode & 0o7777)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _boundary_loss_warning(mesh: CHILmesh) -> str | None:
    """Message for open and land boundary segments that the output will lack."""
    segments = getattr(mesh, "boundary_segments", None) or []
    if not segments:
        return None
    n_open = sum(s["kind"] == "open" for s in segments)
    return (
        f"warning: {n_open} open and {len(segments) - n_open} land/flow boundary "
        "segments of the input are not in the output. The conversion renumbers "
        "nodes; define the NOPE/NBOU blocks again before you run a model."
    )


def _boundary_report(mesh: CHILmesh, out: CHILmesh, polygon, preserve: bool) -> str:
    """One line: how many boundary vertices of the input the output lacks."""
    before = boundary_points(create_quad_domain(mesh, polygon=polygon))
    n = len(before)
    lost = count_lost_points(out, before)
    where = "input" if polygon is None else "selected part"
    if not lost:
        return f"boundary: all {n} boundary vertices of the {where} are kept"
    hint = "" if preserve else "; --preserve-boundary keeps them all"
    return f"boundary: {lost} of the {n} boundary vertices of the {where} are lost{hint}"


def main(argv=None) -> int:
    """Entry point. Returns CLI exit code (0 on success)."""
    parser = argparse.ArgumentParser(
        prog="quadmesh",
        description="Convert a triangle mesh into a quad mesh (fort.14 files).",
    )
    parser.add_argument("input", type=Path, nargs="?", default=None,
                         help="Input fort.14 path.")
    parser.add_argument("--from-registry", metavar="NAME", default=None,
                         help="Fetch mesh NAME from the Valence registry "
                              "instead of reading a file. Needs the environment "
                              "variable VALENCE_TOKEN. VALENCE_API_URL sets another "
                              "API address.")
    parser.add_argument("-o", "--output", type=Path, required=True,
                         help="Output fort.14 path.")
    parser.add_argument("--polygon", type=Path, default=None,
                         help="CSV file with one X,Y point per row. The output holds "
                              "only the part made from triangles with a vertex "
                              "inside the polygon.")
    parser.add_argument("--no-post-process", action="store_true",
                         help="Skip doublet collapse, vertex merge, boundary cleanup "
                              "and smoothing.")
    parser.add_argument("--no-remove-edges", action="store_true",
                         help="Do not collapse quads at the boundary.")
    parser.add_argument("--n-smooth-iter", type=_count, default=3,
                         help="0 skips smoothing and the last repair of poor corners. "
                              "The smoother needs one pass, so every other value "
                              "gives the same mesh (default 3).")
    parser.add_argument("--max-outer-iter", type=_count, default=5,
                         help="Most rounds of collapse, merge and boundary cleanup "
                              "(default 5).")
    parser.add_argument("--max-inner-iter", type=_count, default=5,
                         help="Most repeats of collapse and merge in one round "
                              "(default 5).")
    parser.add_argument("--refuse-boundary-merge", action="store_true",
                        help="Leave a leftover triangle with two or three boundary "
                             "edges as a triangle (mixed output).")
    parser.add_argument("--preserve-boundary", action=argparse.BooleanOptionalAction,
                        default=False,
                        help="Keep every boundary vertex of the input, so that the "
                             "coast does not change. This takes about two to five "
                             "times as long. The default works like MATLAB and may "
                             "delete boundary vertices; the command prints how many.")
    args = parser.parse_args(argv)

    if (args.input is None) == (args.from_registry is None):
        parser.error("give exactly one of: input path or --from-registry NAME")

    def fail(message: str, code: int = 2) -> int:
        """Report on stderr; 2 = bad input or arguments, 1 = conversion failed."""
        print(f"quadmesh: {message}", file=sys.stderr)
        return code

    problem = _output_problem(args.output)
    if problem:
        return fail(problem)

    if args.from_registry is not None:
        from . import registry
        try:
            mesh = registry.fetch_mesh(args.from_registry)
        except (registry.RegistryError, ImportError) as exc:
            return fail(str(exc))
        label = args.from_registry
    else:
        if not args.input.exists():
            parser.error(f"input not found: {args.input}")
        try:
            mesh = CHILmesh.read_from_fort14(args.input)
        except IndexError:
            return fail(f"cannot read {args.input}: the fort.14 file is empty or cut off")
        except (OSError, ValueError) as exc:
            return fail(f"cannot read {args.input}: {exc}")
        label = args.input.name
    print(f"loaded: {label} — {mesh.n_elems} elems, {mesh.n_verts} verts, {mesh.n_layers} layers")

    if getattr(mesh, "type", None) not in (None, "Triangular"):
        return fail(
            f"{label} holds quadrilateral elements ({mesh.type}); "
            "only a triangular mesh can be converted"
        )

    polygon = None
    if args.polygon:
        try:
            polygon = _load_polygon(args.polygon)
        except (OSError, ValueError) as exc:
            return fail(f"cannot read polygon {args.polygon}: {exc}")

    warning = _boundary_loss_warning(mesh)
    if warning:
        print(f"quadmesh: {warning}", file=sys.stderr)

    try:
        out = run_pipeline(
            mesh,
            polygon=polygon,
            can_remove_edges=not args.no_remove_edges,
            n_smooth_iter=args.n_smooth_iter,
            do_post_process=not args.no_post_process,
            max_outer_iter=args.max_outer_iter,
            max_inner_iter=args.max_inner_iter,
            refuse_boundary_merge=args.refuse_boundary_merge,
            preserve_boundary=args.preserve_boundary,
        )
    except InteriorTriangleError as exc:
        return fail(f"conversion failed: {exc}", 1)
    except ValueError as exc:
        if polygon is None:
            raise  # not about the input: keep the traceback
        return fail(f"conversion failed: {exc}", 1)

    stats = compute_quality_stats(out)
    print(f"output: {out.n_elems} elems, {out.n_verts} verts")
    print(_boundary_report(mesh, out, polygon, args.preserve_boundary))
    print(format_quality_report(stats))
    try:
        _write_output(out, args.output)
    except OSError as exc:
        return fail(f"cannot write {args.output}: {exc}", 1)
    maybe_log_share_hint()
    print(f"written: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
