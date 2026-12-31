"""Execute Vulture against tracked and non-ignored new production Python files."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.python_sources import (
    is_production_python as is_vulture_target,
    production_sources as list_vulture_targets,
)

__all__ = ["is_vulture_target", "list_vulture_targets"]

DEFAULT_MIN_CONFIDENCE = 100


def build_vulture_command(paths: list[str], *, min_confidence: int) -> list[str]:
    """The Vulture command for the given source paths.

    Inputs: `paths`, `min_confidence`. Output: `list[str]`.
    """
    return [
        sys.executable,
        "-m",
        "vulture",
        "--min-confidence",
        str(min_confidence),
        "--",
        *paths,
    ]


def run_vulture(repo_root: Path, paths: list[str], *, min_confidence: int) -> int:
    """Vulture from the repository root.

    Inputs: `repo_root`, `paths`, `min_confidence`. Output: `int`.
    """
    command = build_vulture_command(paths, min_confidence=min_confidence)
    completed = subprocess.run(command, cwd=repo_root, check=False)
    return completed.returncode


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Inputs: none. Output: `argparse.ArgumentParser`.
    """
    parser = argparse.ArgumentParser(
        description="Run Vulture against tracked and non-ignored new production Python files."
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root containing Python source files.",
    )
    parser.add_argument(
        "--min-confidence",
        type=int,
        default=DEFAULT_MIN_CONFIDENCE,
        help=f"Vulture minimum confidence threshold. Defaults to {DEFAULT_MIN_CONFIDENCE}.",
    )
    parser.add_argument(
        "--print-files",
        action="store_true",
        help="Print the production Python files that Vulture will scan.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the `tools.vulture_check` command entrypoint.

    Inputs: `argv`. Output: `int`.
    """
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    targets = list_vulture_targets(repo_root)
    if args.print_files:
        sys.stdout.write("\n".join(targets) + "\n")
        return 0
    return run_vulture(repo_root, targets, min_confidence=args.min_confidence)


if __name__ == "__main__":
    raise SystemExit(main())
