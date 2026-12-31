"""Converter naming, independent Zarr units and cleanup ownership."""

from pathlib import PurePosixPath

import pytest

from omeroweb_import.services.import_management.conversion import converted_paths
from omeroweb_import.views import core_functions as worker


def test_disambiguation_preserves_natural_outputs_and_extensions():
    """Inputs: repeated stems and embedded extensions. Output: unique names independent of order."""
    names = ["batch/x.tif", "batch/x.png", "batch/x.tif.czi", "x.tif"]
    by_input = dict(zip(names, converted_paths(names, 255), strict=True))
    assert by_input == {
        "batch/x.tif": PurePosixPath("batch/x.tif-1.zarr"),
        "batch/x.png": PurePosixPath("batch/x.png.zarr"),
        "batch/x.tif.czi": PurePosixPath("batch/x.tif.zarr"),
        "x.tif": PurePosixPath("x.zarr"),
    }
    assert converted_paths(names[::-1], 255) == [by_input[name] for name in names[::-1]]


def test_names_obey_encoded_byte_limit_without_splitting_unicode():
    """Inputs: colliding multibyte stems. Output: distinct, bounded filesystem names."""
    names = ["\u03bc" * 125 + ext for ext in (".tif", ".png", ".jpg")]
    paths = converted_paths(names, 255)
    assert len(set(paths)) == len(names)
    assert all(len(path.name.encode("utf-8")) <= 255 for path in paths)
    assert all(path.suffix == ".zarr" and "\ufffd" not in path.name for path in paths)
    with pytest.raises(ValueError, match="Filename limit"):
        converted_paths(["a.tif"], 5)


def test_converted_stores_do_not_probe_original_folders(tmp_path, monkeypatch):
    """Inputs: synthetic directories and original sources. Output: exact isolated cleanup paths."""
    (tmp_path / "_staged" / "batch").mkdir(parents=True)
    job = {
        "files": [
            {"relative_path": "batch/a.tif", "status": "skipped", "import_skip": True},
            {
                "relative_path": "batch/a.zarr",
                "status": "uploaded",
                "staged_path": "independent/a.zarr",
                "ngff_synthetic": True,
            },
            {
                "relative_path": "batch/b.zarr",
                "status": "uploaded",
                "staged_path": "another/b.zarr",
                "ngff_synthetic": True,
            },
        ]
    }
    monkeypatch.setattr(
        worker, "_probe_import_path", lambda *a: pytest.fail("original source probed")
    )
    units = worker._build_import_units(job, tmp_path)
    assert [unit["covered_indexes"] for unit in units] == [[1], [2]]
    assert [unit["cleanup_staged_paths"] for unit in units] == [
        ["independent/a.zarr"],
        ["another/b.zarr"],
    ]


@pytest.mark.parametrize("indexes", [[-1], [True], [1, 1], [0, 1], [0, 5], None, []])
def test_unconfirmed_unit_never_cleans_a_different_file(indexes, tmp_path, monkeypatch):
    """Inputs: inconsistent worker indexes. Output: retain all staged contents and halt cleanup."""
    source = tmp_path / "source.tif"
    source.write_bytes(b"fixture")
    files = [{"status": "uploaded", "size": 12} for _ in range(2)]
    job = {"files": files, "errors": []}
    monkeypatch.setattr(worker, "_save_job", lambda job: True)
    worker._record_import_result(
        job,
        tmp_path,
        {"index": 0},
        {
            "status": "imported",
            "covered_indexes": indexes,
            "cleanup_staged_paths": [source.name],
        },
    )
    assert all(f["status"] == "uploaded" for f in files)
    assert job["reconciliation_required"] and job["errors"]
    assert source.read_bytes() == b"fixture"
