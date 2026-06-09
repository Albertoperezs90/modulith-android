"""``modulith-android`` command-line entry point.

Two subcommands:

- ``init``: interactive wizard that writes ``modulith.toml``.
- *(default)*: read ``modulith.toml`` and run the full analysis pipeline.

The tool is a **report generator**: it never exits non-zero based on
findings. Exit codes are ``0`` (success) and ``1`` (config or I/O error).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .config import load_config
from .flows import analyze
from .progress import Progress
from .wizard import run_wizard

# Total number of phases the default run emits to stderr. Kept here so the
# ``[N/M]`` counter stays in sync with what ``flows.analyze`` actually does;
# bump in one place when adding a stage.
_PHASE_TOTAL = 8


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="modulith-android",
        description=(
            "Architectural audit for multi-module Gradle Android projects: "
            "cycles, layer violations, visibility issues, unused dependencies, "
            "and impact cascades, rendered to a self-contained HTML report."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"modulith-android {__version__}",
    )

    subparsers = parser.add_subparsers(dest="subcommand")

    init = subparsers.add_parser(
        "init",
        help="Run the interactive wizard; writes ./modulith.toml.",
    )
    init.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Repository root used by the auto-detect heuristics (defaults to cwd).",
    )

    parser.add_argument(
        "--repo",
        type=Path,
        default=Path.cwd(),
        help="Repository root for the default run (defaults to cwd).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output directory (defaults to <repo>/build/dependency-graph).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to modulith.toml (defaults to <repo>/modulith.toml).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-phase progress logging on stderr. Errors still surface.",
    )
    parser.add_argument(
        "--bucket",
        choices=("ready_to_flip", "needs_scope_expansion", "needs_review"),
        default=None,
        help=(
            "Filter the visibility tab to candidate rows in the given "
            "confidence bucket. Non-candidate rows "
            "(keep_public_*, di_required, test_only_consumer, "
            "star_import_uncertain) are dropped while the filter is "
            "active. Omit the flag to see every finding."
        ),
    )

    return parser


def _run_init(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    output_path = (repo_root / "modulith.toml").resolve()
    return run_wizard(repo_root, output_path)


def _run_default(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    config_path = (args.config or (repo_root / "modulith.toml")).resolve()
    out_dir = (args.out or (repo_root / "build" / "dependency-graph")).resolve()
    progress = Progress(total=_PHASE_TOTAL, quiet=args.quiet)

    progress.step("reading modulith.toml")
    try:
        config = load_config(config_path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        paths = analyze.run(
            repo_root,
            out_dir,
            config,
            progress=progress,
            visibility_bucket_filter=args.bucket,
        )
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    progress.finish()

    print(f"Wrote {paths['json']}")
    print(f"Wrote {paths['html']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.subcommand == "init":
        return _run_init(args)
    return _run_default(args)


if __name__ == "__main__":
    raise SystemExit(main())
