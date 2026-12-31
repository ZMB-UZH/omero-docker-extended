"""Execute Mypy against tracked and non-ignored new production Python files."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.python_sources import (
    is_production_python as is_mypy_target,
    production_sources as list_mypy_targets,
)

__all__ = ["is_mypy_target", "list_mypy_targets"]

DEFAULT_CONFIG_FILE = "mypy.ini"


def build_mypy_command(paths: list[str], *, config_file: str) -> list[str]:
    """The Mypy command for the given source paths.

    Inputs: `paths`, `config_file`. Output: `list[str]`.
    """
    return [
        sys.executable,
        "-m",
        "mypy",
        "--config-file",
        config_file,
        "--",
        *paths,
    ]


def run_mypy(repo_root: Path, paths: list[str], *, config_file: str) -> int:
    """Mypy from the repository root.

    Inputs: `repo_root`, `paths`, `config_file`. Output: `int`.
    """
    command = build_mypy_command(paths, config_file=config_file)
    completed = subprocess.run(command, cwd=repo_root, check=False)
    return completed.returncode


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Inputs: none. Output: `argparse.ArgumentParser`.
    """
    parser = argparse.ArgumentParser(
        description="Run Mypy against tracked and non-ignored new production Python files."
    )
    parser.add_argument(
        "--repo-root",
        default=".",
        help="Repository root containing Python source files.",
    )
    parser.add_argument(
        "--config-file",
        default=DEFAULT_CONFIG_FILE,
        help=(
            "Mypy config path relative to the repository root. Defaults to "
            f"{DEFAULT_CONFIG_FILE}."
        ),
    )
    parser.add_argument(
        "--print-files",
        action="store_true",
        help="Print the production Python files that Mypy will scan.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the `tools.mypy_check` command entrypoint.

    Inputs: `argv`. Output: `int`.
    """
    args = build_parser().parse_args(argv)
    repo_root = Path(args.repo_root).resolve()
    targets = list_mypy_targets(repo_root)
    if args.print_files:
        sys.stdout.write("\n".join(targets) + "\n")
        return 0
    return run_mypy(repo_root, targets, config_file=args.config_file)


if __name__ == "__main__":
    raise SystemExit(main())
