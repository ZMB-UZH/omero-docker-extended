#!/usr/bin/env python3
"""Keep OMERO's configured temp directory as its only storage target."""

from pathlib import Path
import sys

_CONFIGURED = """        targets = []
        if custom_tmpdir:
            targets.append(path(custom_tmpdir))
"""
_FALLBACKS = """        targets.append(get_omero_userdir() / "tmp")
        targets.append(path(tempfile.gettempdir()) / "omero" / "tmp")
"""
_NEXT = "\n        # Handles existing files named tmp\n"


def restrict_tempdir(module: Path) -> None:
    """Inputs: installed omero/util/temp_files.py. Output: fail on unknown target selection."""
    source = module.read_text(encoding="utf-8")
    configured = _CONFIGURED + _NEXT
    original = _CONFIGURED + _FALLBACKS + _NEXT
    if source.count(configured) == 1 and source.count("targets.append(") == 1:
        return
    if source.count(original) != 1 or source.count("targets.append(") != 3:
        raise RuntimeError("Unexpected OMERO TempFileManager targets; review omero-py.")
    patched = source.replace(original, configured)
    compile(patched, str(module), "exec")
    module.write_text(patched, encoding="utf-8")


if __name__ == "__main__":
    restrict_tempdir(Path(sys.argv[1]))
