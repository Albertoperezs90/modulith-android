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
from .wizard import run_wizard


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

    return parser


def _run_init(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    output_path = (repo_root / "modulith.toml").resolve()
    return run_wizard(repo_root, output_path)


def _run_default(args: argparse.Namespace) -> int:
    repo_root = args.repo.resolve()
    config_path = (args.config or (repo_root / "modulith.toml")).resolve()
    out_dir = (args.out or (repo_root / "build" / "dependency-graph")).resolve()

    try:
        config = load_config(config_path)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    try:
        paths = analyze.run(repo_root, out_dir, config)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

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
