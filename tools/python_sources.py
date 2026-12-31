"""The shared production-source inventory for type and unused-code checks."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath


def is_production_python(path: PurePosixPath) -> bool:
    """Leave test, documentation, hidden and external code to their own checks.

    Inputs: repository-relative path. Output: eligibility for runtime Python checks.
    """
    return (
        path.suffix == ".py"
        and path.parts[0] not in {"docs", "third_party"}
        and "tests" not in path.parts
        and not any(part.startswith(".") for part in path.parts[:-1])
        and path.name != "conftest.py"
        and not path.name.startswith("test_")
        and not path.name.endswith("_test.py")
    )


def _git_sources(root: Path) -> bytes:
    """Inputs: repository root. Output: NUL-separated source paths from Git."""
    git = shutil.which("git")
    if not git:
        raise RuntimeError("Required executable `git` is not available in PATH.")
    return subprocess.run(
        [
            git,
            "-c",
            f"safe.directory={root.resolve()}",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            "*.py",
        ],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout


def production_sources(root: Path) -> list[str]:
    """Use the working tree, including new files, without staging any changes.

    Inputs: repository root. Output: sorted current Python source paths.
    """
    # Binary Git output preserves CR and LF in filenames. ls-files --cached
    # also lists deleted entries until the deletion is staged.
    sources = {
        name
        for name in map(os.fsdecode, _git_sources(root).split(b"\0"))
        if is_production_python(PurePosixPath(name)) and (root / name).is_file()
    }
    if not sources:
        raise RuntimeError("No production Python files matched the repository scope.")
    return sorted(sources)
