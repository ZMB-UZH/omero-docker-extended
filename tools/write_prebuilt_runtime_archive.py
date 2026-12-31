#!/usr/bin/env python3
"""Write a compressed Docker save archive while recording raw byte count."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import gzip
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import IO, BinaryIO, Iterator, Sequence


@contextmanager
def _gzip_writer(
    output: BinaryIO, parallel: bool
) -> Iterator[gzip.GzipFile | IO[bytes]]:
    """Inputs: archive stream and mode. Output: checked, timestamp-free gzip writer."""
    pigz = shutil.which("pigz") if parallel else None
    if pigz is None:
        if parallel:
            print("pigz unavailable; using Python gzip.", file=sys.stderr)
        with gzip.GzipFile(
            filename="", mode="wb", fileobj=output, compresslevel=1, mtime=0
        ) as writer:
            yield writer
        return

    # Keep the existing archive format. Bound CPU use and isolate the
    # compressor from GZIP/PIGZ options inherited from the invoking shell.
    with subprocess.Popen(
        [pigz, "-n", "-p", "2", "-4", "-c"],
        stdin=subprocess.PIPE,
        stdout=output,
        env={"LC_ALL": "C"},
    ) as process:
        if process.stdin is None:
            raise RuntimeError("The gzip compressor has no input stream.")
        with process.stdin as stream:
            yield stream
        status = process.wait()
        if status:
            raise RuntimeError(f"Parallel gzip exited with status {status}.")


def write_archive(
    *,
    input_stream: BinaryIO,
    archive_path: Path,
    raw_bytes_path: Path,
    parallel: bool = False,
) -> int:
    """Stream stdin to a deterministic gzip archive and return raw byte count.

    Inputs: binary stream and two output paths. Output: compressed archive,
    raw-byte-count file, and the raw byte count.
    """
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes_path.parent.mkdir(parents=True, exist_ok=True)
    if archive_path.resolve() == raw_bytes_path.resolve():
        raise ValueError("Archive and byte count must use different paths.")
    raw_bytes = 0
    # Each invocation owns both staging paths, even when running concurrently.
    # Place each next to its target for same-filesystem replacement.
    with (
        tempfile.TemporaryDirectory(dir=archive_path.parent) as data_dir,
        tempfile.TemporaryDirectory(dir=raw_bytes_path.parent) as count_dir,
    ):
        archive_tmp = Path(data_dir) / "bundle"
        raw_bytes_tmp = Path(count_dir) / "count"
        with (
            archive_tmp.open("wb") as output,
            _gzip_writer(output, parallel) as compressed,
        ):
            for chunk in iter(lambda: input_stream.read(1024 * 1024), b""):
                compressed.write(chunk)
                raw_bytes += len(chunk)

        raw_bytes_tmp.write_text(f"{raw_bytes}\n", encoding="utf-8")
        archive_tmp.replace(archive_path)
        raw_bytes_tmp.replace(raw_bytes_path)
        return raw_bytes


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Parse CLI arguments for the archive writer.

    Inputs: CLI argument sequence. Output: parsed argparse namespace.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--raw-bytes-file", type=Path, required=True)
    parser.add_argument(
        "--parallel-gzip",
        action="store_true",
        help="Prefer two-worker pigz when available.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the archive writer CLI.

    Inputs: optional CLI argument sequence and standard input. Output: status code.
    """
    args = parse_args(sys.argv[1:] if argv is None else argv)
    write_archive(
        input_stream=sys.stdin.buffer,
        archive_path=args.archive,
        raw_bytes_path=args.raw_bytes_file,
        parallel=args.parallel_gzip,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
