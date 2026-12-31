"""Offline integration check for the installed web image, with synthetic pixels."""

import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import uuid

from django.conf import settings
import numpy as np
from PIL import Image
import tifffile
import zarr


def check_stores(work: Path) -> None:
    """Inputs: empty temporary workspace. Output: require independent, pixel-exact NGFF stores."""
    # Set paths before importing the installed plugin and its directory cache.
    for name in ("OMERO_TMP_PATH", "OMERO_TMPDIR", "OMERO_TEMPDIR", "TMPDIR", "HOME"):
        os.environ[name] = str(work)
    settings.configure(SECRET_KEY=secrets.token_hex(32))
    from omeroweb_import.views import core_functions as app

    job_id = uuid.uuid4().hex
    base = app._get_upload_root() / job_id
    if not all(
        path.resolve().is_relative_to(work) for path in (base, app._get_jobs_root())
    ):
        raise RuntimeError("The plugin did not honor the isolated test workspace.")
    sources = []
    inputs = {}
    for index, name in enumerate(
        ("field/view.tif", "field/view.png", "other/view.ome.tif")
    ):
        path = base / "_staged" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        pixels = (
            (np.arange(141 * 129).reshape(141, 129) * 7 + 23 * index) % 251
        ).astype(np.uint8)
        if name.endswith(".png"):
            Image.fromarray(pixels).save(path)
        else:
            tifffile.imwrite(path, pixels, metadata={"axes": "YX"})
        inputs[name] = pixels
        sources.append(
            {
                "upload_id": str(index + 1),
                "status": "uploaded",
                "relative_path": name,
                "staged_path": path.relative_to(base).as_posix(),
                "size": path.stat().st_size,
            }
        )
    job = {
        "job_id": job_id,
        "files": sources,
        "status": "importing",
        "errors": [],
        "messages": [],
        "ngff_converter_settings": {
            "max_workers": 2,
            "compression": "zlib",
            "progress": False,
        },
    }
    sentinel = base / "_staged" / "field/view.zarr" / ".zattrs"
    sentinel.parent.mkdir()
    original = b'{"sentinel":true}'
    sentinel.write_bytes(original)

    if not app._convert_ngff_sources(job, base) or job["errors"]:
        if any(" is noexec" in error for error in job["errors"]):
            raise RuntimeError(
                "Bio-Formats2Raw cannot load native libraries in its Java temporary "
                "directory. See 'Verify a web image offline' in the import guide."
            )
        raise RuntimeError("The installed converter could not process the fixtures.")
    saved = app._load_job(job_id)
    if not saved or saved["files"] != job["files"]:
        raise RuntimeError("The saved job does not match the conversion.")
    units = app._build_import_units(saved, base)
    if len(units) != len(inputs) or len({unit["staged_path"] for unit in units}) != len(
        inputs
    ):
        raise RuntimeError("Each source must have its own store.")
    if len({unit["relative_path"] for unit in units}) != len(inputs):
        raise RuntimeError("Two stores share a display path.")
    samples = 0
    for unit in units:
        output = base / unit["staged_path"]
        source = saved["files"][unit["index"]]["source_relative_path"]
        group = zarr.open_group(str(output), mode="r")
        level = np.asarray(group["0/0"])
        expected = inputs.pop(source)
        np.testing.assert_array_equal(
            level, expected[None, None, None, :, :], strict=True
        )
        samples += expected.size
    if inputs or sentinel.read_bytes() != original:
        raise RuntimeError("Missing inputs or original output was changed.")
    print(f"Verified {len(units)} independent stores and {samples} pixels.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="omero-conversion-") as directory:
        check_stores(Path(directory).resolve())
