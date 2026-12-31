from __future__ import annotations

from iter_test_helpers import next_or_fail

import copy
import logging
import sys
import types
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from omeroweb_import.views import core_functions


class _Lock:
    """Test double for lock behavior in this module."""

    @staticmethod
    def acquire(timeout=None):
        """Acquire `_Lock`'s fake lock.

        Inputs: `timeout`. Output: bool.
        """
        return True

    @staticmethod
    def release():
        """Release `_Lock`'s fake lock.

        Inputs: caller provides no extra arguments. Output: records the fake side effect.
        """
        return None


class _ImportedImage:
    """Test double for imported image behavior in this module."""

    def __init__(self, image_id: int, name: str):
        """Create `_ImportedImage` with `image_id` and `name`.

        Inputs: `image_id`, `name`. Output: None.
        """
        self.id = image_id
        self._name = name
        self.saved = 0

    def getName(self):
        """Return `_ImportedImage`'s fake object name.

        Inputs: none. Output: `self._name`.
        """
        return self._name

    def setName(self, name):
        """Set the name for `_ImportedImage`.

        Inputs: `name` name. Output: None.
        """
        self._name = name

    def save(self):
        """Persist `_ImportedImage`'s fake object state.

        Inputs: caller provides no extra arguments. Output: runs the fake behavior described above.
        """
        self.saved += 1

    @staticmethod
    def listParents():
        """Return `_ImportedImage`'s fake parent listing.

        Inputs: none. Output: list.
        """
        return [SimpleNamespace(getId=lambda: 77)]


def _base_job(job_id: str) -> dict:
    """Return the base job.

    Inputs: `job_id` (str). Output: `dict`.
    """
    return {
        "job_id": job_id,
        "username": "alice",
        "host": "omeroserver",
        "port": 4064,
        "status": "ready",
        "files": [],
        "errors": [],
        "messages": [],
    }


def _install_process_job_defaults(
    monkeypatch: pytest.MonkeyPatch,
    job: dict,
    upload_root: Path,
):
    """Install the process job defaults.

    Inputs: `monkeypatch` (pytest.MonkeyPatch) pytest monkeypatch fixture, `job` (dict),
    `upload_root` (Path). Output: `tuple`.
    """
    saved_jobs: list[dict] = []
    job_state = {"job": job}

    monkeypatch.setattr(core_functions, "_get_import_lock", lambda username: _Lock())
    monkeypatch.setattr(core_functions, "_load_job", lambda job_id: job_state["job"])
    monkeypatch.setattr(core_functions, "_get_upload_root", lambda: upload_root.parent)
    monkeypatch.setattr(
        core_functions, "_resolve_job_batch_size", lambda current_job: 50
    )
    monkeypatch.setattr(
        core_functions, "_build_import_units", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(
        core_functions,
        "_ensure_job_dataset_targets",
        lambda *args, **kwargs: (True, None),
    )
    monkeypatch.setattr(
        core_functions,
        "_open_admin_connection",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_open_service_connection",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_background_import_session",
        lambda *args, **kwargs: nullcontext("independent-session"),
    )
    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_import_job_entry",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_build_sem_edx_associations_from_entries",
        lambda entries: {},
    )
    monkeypatch.setattr(
        core_functions,
        "_resolve_staged_target_path",
        lambda root, staged_path: (root / staged_path, None),
    )
    monkeypatch.setattr(core_functions, "_validate_session", lambda conn: True)
    monkeypatch.setattr(
        core_functions,
        "_dataset_name_for_path",
        lambda relative_path, orphan_dataset_name: "Dataset",
    )
    monkeypatch.setattr(
        core_functions,
        "_append_job_error",
        lambda payload, message: payload.setdefault("errors", []).append(message),
    )
    monkeypatch.setattr(
        core_functions,
        "_append_job_message",
        lambda payload, message: payload.setdefault("messages", []).append(message),
    )
    monkeypatch.setattr(
        core_functions,
        "_append_txt_attachment_message",
        lambda payload, txt_name, image_name, success: payload.setdefault(
            "messages", []
        ).append(f"{txt_name}:{image_name}:{success}"),
    )
    monkeypatch.setattr(
        core_functions,
        "_attach_txt_to_image_service",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_batch_find_images_by_name",
        lambda conn, names, dataset_id: {
            name: _ImportedImage(index + 1, name) for index, name in enumerate(names)
        },
    )
    monkeypatch.setattr(core_functions, "_get_id", lambda obj: getattr(obj, "id", None))
    monkeypatch.setattr(
        core_functions, "safe_remove_job_data", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        core_functions,
        "_mark_failed_job_for_deferred_cleanup",
        lambda *args, **kwargs: None,
    )

    def _save_job(payload):
        """Save the job.

        Inputs: `payload` payload. Output: `bool`.
        """
        saved_jobs.append(copy.deepcopy(payload))
        job_state["job"] = payload
        return True

    monkeypatch.setattr(core_functions, "_save_job", _save_job)
    return job_state, saved_jobs


def _import_fixture(tmp_path, filenames):
    """Inputs: isolated staging area and source names. Output: upload job and staged files."""
    job = _base_job("c" * 32)
    root = tmp_path / "uploads" / job["job_id"]
    for index, name in enumerate(filenames):
        path = root / "_staged" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes([index + 1]))
        job["files"].append(
            {
                "relative_path": name,
                "staged_path": str(path.relative_to(root)),
                "upload_id": str(index + 1),
                "size": 1,
                "status": "uploaded",
            }
        )
    return job, root


@pytest.mark.parametrize("stage", ["start", "entry", "final", "read"])
def test_worker_stops_on_lost_checkpoint(monkeypatch, tmp_path, stage):
    """Inputs: a lost state update or read. Output: no unconfirmed cleanup or following import."""
    job, root = _import_fixture(tmp_path, ["first.tif", "second.tif"])
    job.update(import_worker_phase="executing", import_worker_attempt="attempt")
    _install_process_job_defaults(monkeypatch, job, root)
    stored = [copy.deepcopy(job)]
    started = []
    removed = []
    cleanup = []
    units = [
        {"relative_path": row["relative_path"], "index": i, "covered_indexes": [i]}
        for i, row in enumerate(job["files"])
    ]

    def run(entry, *_args, **_kwargs):
        """Inputs: selected unit. Output: one successful import awaiting persistence."""
        started.append(entry["index"])
        return dict(
            entry,
            status="imported",
            cleanup_staged_paths=["_staged/" + entry["relative_path"]],
        )

    def save(state):
        """Inputs: one write. Output: reject selected boundary before replacing state."""
        if stage == "start" or (
            stage == "entry" and state["files"][0]["status"] == "imported"
        ):
            return False
        if stage == "final" and state["status"] == "done":
            return False
        stored.append(copy.deepcopy(state))
        return True

    def read(_job_id):
        """Inputs: job ID. Output: immutable durable snapshot or interrupted reload."""
        if stage == "read" and started:
            return None
        return copy.deepcopy(stored[-1])

    monkeypatch.setattr(core_functions, "_save_job", save)
    monkeypatch.setattr(core_functions, "_load_job", read)
    monkeypatch.setattr(core_functions, "_build_import_units", lambda *_: units)
    monkeypatch.setattr(core_functions, "_import_job_entry", run)
    monkeypatch.setattr(
        core_functions, "safe_remove_job_data", lambda *a: removed.append(a)
    )
    monkeypatch.setattr(
        core_functions,
        "_mark_failed_job_for_deferred_cleanup",
        lambda *a: cleanup.append(a),
    )
    core_functions._process_import_job(job["job_id"])
    assert (
        started == {"start": [], "entry": [0], "final": [0, 1], "read": [0, 1]}[stage]
    )
    assert not removed and not cleanup
    assert stored[-1]["status"] != "done"
    if stage in {"start", "entry"}:
        assert (root / "_staged" / "first.tif").read_bytes() == b"\x01"
        assert (root / "_staged" / "second.tif").read_bytes() == b"\x02"


def test_conversion_keeps_same_stem_files_distinct(monkeypatch, tmp_path):
    """Inputs: equal stems, other folders, stale output. Output: distinct stores and intact originals."""
    job, root = _import_fixture(
        tmp_path, ["A/view.tif", "A/view.png", "B/view.tif", "other.tif"]
    )
    job["special_upload"] = "ngff_converter"
    stale = root / "_staged" / "other.zarr"
    stale.mkdir()
    (stale / "pixels").write_bytes(b"unchanged")
    _install_process_job_defaults(monkeypatch, job, root)
    monkeypatch.setattr(
        core_functions,
        "_build_bioformats2raw_command",
        lambda src, dst, _opts: [src, dst],
    )
    monkeypatch.setattr(core_functions, "_build_cli_env", lambda: {})

    def convert(command, **_kwargs):
        """Inputs: converter paths. Output: store with verifiable original bytes."""
        src, dest = map(Path, command)
        dest.mkdir(exist_ok=True)
        (dest / ".zgroup").write_text('{"zarr_format":2}', encoding="utf-8")
        (dest / "pixels").write_bytes(src.read_bytes())
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_functions.subprocess, "run", convert)
    core_functions._process_import_job(job["job_id"])
    outputs = [entry for entry in job["files"] if entry.get("ngff_synthetic")]
    assert len({e["staged_path"] for e in outputs}) == 4
    assert [e["relative_path"] for e in outputs] == [
        "A/view.tif.zarr",
        "A/view.png.zarr",
        "B/view.zarr",
        "other.zarr",
    ]
    for entry in outputs:
        initial = (root / "_staged" / entry["source_relative_path"]).read_bytes()
        assert (root / entry["staged_path"] / "pixels").read_bytes() == initial
    assert (stale / "pixels").read_bytes() == b"unchanged"


@pytest.mark.parametrize("failure", ["missing", "empty", "exception"])
def test_partial_converter_failure_never_reports_success(
    monkeypatch, tmp_path, failure
):
    """Inputs: one valid and one failed conversion. Output: honest error, no success cleanup."""
    job, root = _import_fixture(tmp_path, ["a.tif", "b.tif"])
    job["special_upload"] = "ngff_converter"
    if failure == "missing":
        (root / "_staged" / "b.tif").unlink()
    _install_process_job_defaults(monkeypatch, job, root)
    removed = []
    monkeypatch.setattr(
        core_functions, "safe_remove_job_data", lambda *a: removed.append(a)
    )
    monkeypatch.setattr(
        core_functions,
        "_build_bioformats2raw_command",
        lambda src, dst, _opts: [src, dst],
    )
    monkeypatch.setattr(core_functions, "_build_cli_env", lambda: {})

    def convert(command, **_kwargs):
        """Inputs: converter paths. Output: one valid output, one failed conversion."""
        if Path(command[0]).name == "a.tif":
            Path(command[1]).mkdir()
            (Path(command[1]) / "zarr.json").write_text(
                '{"zarr_format":3}', encoding="utf-8"
            )
        elif failure == "empty":
            Path(command[1]).mkdir()
        elif failure == "exception":
            raise RuntimeError("private-converter-detail")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(core_functions.subprocess, "run", convert)
    core_functions._process_import_job(job["job_id"])
    assert job["files"][1]["status"] == "error"
    assert job["status"] == "error"
    assert job["errors"] and "b.tif" in str(job["errors"])
    assert not removed
    assert "private-converter-detail" not in str(job)


def test_spectrum_checkpoint_loss_closes_connection_without_reporting_an_attachment_error(
    monkeypatch, tmp_path
):
    """Inputs: failed checkpoint after attachments. Output: retain the interruption and close the gateway."""
    job, root = _import_fixture(tmp_path, ["frame.tif"])
    job.update(special_upload="sem_edx_spectra", sem_edx_associations={"frame.tif": []})
    _install_process_job_defaults(monkeypatch, job, root)
    closed = []
    calls = []

    @contextmanager
    def owned(*args, **kwargs):
        """Inputs: connection request. Output: an owned connection with observable cleanup."""
        try:
            yield object()
        finally:
            closed.append(True)

    monkeypatch.setattr(core_functions, "_background_user_connection", owned)
    monkeypatch.setattr(core_functions, "_sem_edx_image_cache", lambda *_: {})
    monkeypatch.setattr(
        core_functions,
        "_save_job",
        lambda state: calls.append(state["status"]) or False,
    )
    with pytest.raises(core_functions._ImportStateUnavailable):
        core_functions._process_spectra(job, root)
    assert closed == [True]
    assert calls == ["ready"]
    assert job["errors"] == []


def test_failed_error_checkpoint_does_not_claim_success_or_retry_import(
    monkeypatch, tmp_path, caplog
):
    """Inputs: planner interruption followed by a failed error write. Output: retain staged data."""
    job, root = _import_fixture(tmp_path, ["frame.tif"])
    _install_process_job_defaults(monkeypatch, job, root)
    writes = []

    def fail_plan(*_args):
        """Inputs: valid staged job. Output: unexpected planner interruption."""
        raise OSError("test planner interrupted")

    def persist(state):
        """Inputs: attempted write. Output: state storage fails after startup."""
        writes.append(state["status"])
        return state["status"] != "error"

    monkeypatch.setattr(core_functions, "_build_import_units", fail_plan)
    monkeypatch.setattr(core_functions, "_save_job", persist)
    monkeypatch.setattr(
        core_functions,
        "safe_remove_job_data",
        lambda *_: pytest.fail("payload removed"),
    )
    with caplog.at_level(logging.ERROR):
        core_functions._process_import_job(job["job_id"])
    assert writes == ["importing", "error"]
    assert "Could not record failure" in caplog.text
    assert (root / "_staged" / "frame.tif").read_bytes() == b"\x01"


def test_sem_edx_duplicate_filenames_keep_dataset_identity(monkeypatch, tmp_path):
    """Each spectrum must target its image, even when folder basenames repeat.

    Inputs: isolated job storage and connection doubles. Output: exact target and
    spectrum assertions across two same-named images in separate datasets.
    """
    job = _base_job("d" * 32)
    job.update(
        special_upload="sem_edx_spectra",
        dataset_map={"first": 11, "second": 22},
        sem_edx_settings={
            "create_tables": False,
            "create_figures_attachments": False,
            "create_figures_images": False,
        },
        sem_edx_associations={
            "first/image.tif": ["first/spectrum.txt"],
            "second/image.tif": ["second/spectrum.txt"],
        },
    )
    upload_root = tmp_path / job["job_id"]
    for folder in ("first", "second"):
        staged = upload_root / "_staged" / folder / "spectrum.txt"
        staged.parent.mkdir(parents=True)
        staged.write_text(folder, encoding="utf-8")
        job["files"].append(
            {
                "relative_path": f"{folder}/spectrum.txt",
                "staged_path": f"_staged/{folder}/spectrum.txt",
                "status": "uploaded",
                "size": len(folder),
            }
        )
    _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_background_user_connection",
        lambda *_args, **_kwargs: nullcontext(object()),
    )
    monkeypatch.setattr(
        core_functions,
        "_dataset_name_for_path",
        lambda relative_path, _orphan: relative_path.split("/")[0],
    )
    queries = []

    def find_images(_conn, names, dataset_id):
        """Return an image identity tied to the requested dataset.

        Inputs: requested names and dataset ID. Output: name-to-image mapping.
        """
        queries.append((tuple(names), dataset_id))
        return {name: _ImportedImage(dataset_id, name) for name in names}

    monkeypatch.setattr(core_functions, "_batch_find_images_by_name", find_images)
    attached = []
    monkeypatch.setattr(
        core_functions,
        "_attach_txt_to_image_service",
        lambda _conn, image_id, path, *_args, **_kwargs: attached.append(
            (image_id, path.read_text(encoding="utf-8"))
        ),
    )

    core_functions._process_import_job(job["job_id"])

    assert attached == [(11, "first"), (22, "second")]
    assert queries == [(("image.tif",), 11), (("image.tif",), 22)]
    assert job["status"] == "done"


@pytest.mark.parametrize(
    ("unit", "file_status"),
    [({"covered_indexes": [0]}, "error"), ({"index": 0}, "error"), ({}, "uploaded")],
)
def test_unexpected_import_failure_is_persisted_and_retains_payload(
    monkeypatch, tmp_path, unit, file_status
):
    """An unexpected worker exception must not turn a failed import into success.

    Inputs: a disposable staged file and an injected import exception. Output:
    persisted job/file errors without private diagnostics or successful cleanup.
    """
    job = _base_job("e" * 32)
    job["files"] = [{"relative_path": "image.tif", "size": 6, "status": "uploaded"}]
    upload_root = tmp_path / job["job_id"]
    upload_root.mkdir()
    payload = upload_root / "image.tif"
    payload.write_bytes(b"pixels")
    _, saved = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_build_import_units",
        lambda *_args, **_kwargs: [dict(unit, relative_path="image.tif")],
    )

    def fail_import(*_args, **_kwargs):
        """Fail outside the normal CLI-error return path.

        Inputs: ignored import arguments. Output: a private diagnostic exception.
        """
        raise RuntimeError("private-worker-diagnostic")

    monkeypatch.setattr(core_functions, "_import_job_entry", fail_import)
    removed = []
    monkeypatch.setattr(
        core_functions, "safe_remove_job_data", lambda *args: removed.append(args)
    )
    core_functions._process_import_job(job["job_id"])
    assert saved[-1]["status"] == "error"
    assert saved[-1]["files"][0]["status"] == file_status
    assert saved[-1]["errors"] == [
        core_functions.errors.unexpected_server_error_importing()
    ]
    assert "private-worker-diagnostic" not in str(saved[-1])
    assert removed == []
    assert payload.read_bytes() == b"pixels"


def test_core_function_remaining_helper_paths_cover_last_direct_branches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify core function remaining helper paths cover last direct branches.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions in core function remaining helper paths cover last direct branches.
    """
    assert (
        core_functions._has_read_write_permissions(
            SimpleNamespace(
                canEdit=lambda: False,
                canWrite=lambda: False,
                getDetails=lambda: SimpleNamespace(getPermissions=lambda: None),
            )
        )
        is False
    )

    monkeypatch.setattr(
        core_functions,
        "_should_start_import_plan_build",
        lambda job_dict: False,
    )
    monkeypatch.setattr(
        core_functions,
        "_planned_import_units_for_request",
        lambda job_dict: [],
    )
    waiting_job = {
        "job_id": "a" * 32,
        "compatibility_enabled": True,
        "status": "checking",
    }
    assert core_functions._prepare_uploaded_job_for_request_path_import(
        "a" * 32,
        waiting_job,
        conn=None,
    ) == (waiting_job, None)
    monkeypatch.setattr(
        core_functions,
        "_prepare_request_job_import_datasets",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not run")),
    )
    assert (
        core_functions._prepare_uploaded_job_for_request_path_import(
            "a" * 32,
            {
                "job_id": "a" * 32,
                "compatibility_enabled": True,
                "compatibility_thread_active": False,
                "status": "awaiting_confirmation",
            },
            conn=None,
        )[1]
        is None
    )

    images = [
        _ImportedImage(1, "Normalized [1]"),
        _ImportedImage(2, "group-header.ome.tif"),
    ]
    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda *args, **kwargs: SimpleNamespace(
            getObject=lambda object_type, image_id: images[image_id - 1],
            close=lambda: None,
        ),
    )
    monkeypatch.setattr(
        core_functions,
        "_image_name_requires_normalization",
        lambda current_name, group_header_name: True,
    )
    monkeypatch.setattr(core_functions, "_get_id", lambda obj: obj.id)
    renamed = core_functions._apply_import_name_normalization_context(
        {"relative_path": "plate.zarr"},
        {"desired_name": "Normalized", "group_header_name": "group-header.ome.tif"},
        [1, 2],
        "session",
        "omeroserver",
        4064,
        None,
    )
    assert renamed == [2]
    assert images[0].getName() == "Normalized [1]"
    assert images[1].getName() == "Normalized [2]"

    monkeypatch.setattr(
        core_functions,
        "_managed_child_lstat",
        lambda parent_fd, child_name, display_path: None,
    )
    monkeypatch.setattr(
        core_functions.os,
        "open",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk failure")),
    )
    with pytest.raises(OSError, match="disk failure"):
        fd = core_functions._open_managed_upload_file_fd(
            7,
            "demo.txt",
            0,
            "demo.txt",
        )
        core_functions.os.close(fd)

    assert core_functions._looks_like_directory_package_root(
        [
            "plate.zarr/.zattrs",
            "plate.zarr/OME/METADATA.ome.xml",
        ],
        "plate.zarr",
        "plate.zarr/OME/METADATA.ome.xml",
        [
            "plate.zarr/.zattrs",
            "plate.zarr/OME/METADATA.ome.xml",
        ],
    )
    assert (
        core_functions._looks_like_directory_package_root(
            [
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
            "plate.zarr",
            "plate.zarr/OME/METADATA.ome.xml",
            [
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
        )
        is True
    )
    assert (
        core_functions._looks_like_directory_package_root(
            [
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
            "plate.zarr",
            "",
            [
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
        )
        is True
    )

    compatibility_job = {
        "job_id": "b" * 32,
        "compatibility_enabled": True,
        "files": [],
    }
    job_state = {"job": compatibility_job}
    monkeypatch.setattr(core_functions, "_load_job", lambda job_id: job_state["job"])
    monkeypatch.setattr(
        core_functions, "_get_upload_root", lambda: tmp_path / "uploads"
    )
    monkeypatch.setattr(
        core_functions,
        "_build_import_units",
        lambda *args, **kwargs: [{"staged_path": "", "relative_path": ""}],
    )
    monkeypatch.setattr(
        core_functions,
        "_serialize_import_unit_plan",
        lambda unit: {"relative_path": unit.get("relative_path")},
    )
    monkeypatch.setattr(core_functions, "_refresh_job_status", lambda job_dict: None)
    monkeypatch.setattr(
        core_functions,
        "_compatibility_pending_entries",
        lambda job_dict: [],
    )
    monkeypatch.setattr(
        core_functions,
        "_should_start_compatibility_check",
        lambda job_dict: False,
    )
    monkeypatch.setattr(core_functions, "_resolve_job_batch_size", lambda job_dict: 1)

    def _update_job(job_id, mutator):
        """Update the job.

        Inputs: `job_id`, `mutator`. Output: update job result.
        """
        job_state["job"] = mutator(job_state["job"])
        return job_state["job"]

    monkeypatch.setattr(core_functions, "_update_job", _update_job)
    core_functions._run_compatibility_check_inner("b" * 32)
    assert compatibility_job["planned_import_units"] == [{"relative_path": ""}]

    monkeypatch.setattr(
        core_functions,
        "_native_zarr_import_plan",
        lambda zarr_path: SimpleNamespace(
            kind="native", validation_error="broken zarr"
        ),
    )
    assert (
        core_functions._prepare_native_zarr_copy(tmp_path / "demo.zarr")
        == "broken zarr"
    )
    assert (
        core_functions.messages.job_error_with_path("demo.ome.tif", "")
        == "Import failure: demo.ome.tif"
    )


def test_process_import_job_returns_early_when_jobs_disappear_or_are_terminal(
    monkeypatch: pytest.MonkeyPatch,
):
    """Verify process import job returns early when jobs disappear or are terminal result shape.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in process import job returns early when jobs disappear or are terminal.
    """
    monkeypatch.setattr(core_functions, "_load_job", lambda job_id: None)
    core_functions._process_import_job("m" * 32)

    initial_job = _base_job("n" * 32)
    load_sequence = iter([initial_job, None])
    monkeypatch.setattr(
        core_functions, "_load_job", lambda job_id: next_or_fail(load_sequence)
    )
    monkeypatch.setattr(core_functions, "_get_import_lock", lambda username: _Lock())
    core_functions._process_import_job("n" * 32)

    terminal_job = _base_job("o" * 32)
    load_sequence = iter([terminal_job, {**terminal_job, "status": "done"}])
    monkeypatch.setattr(
        core_functions, "_load_job", lambda job_id: next_or_fail(load_sequence)
    )
    monkeypatch.setattr(core_functions, "_get_import_lock", lambda username: _Lock())
    core_functions._process_import_job("o" * 32)


def test_process_import_job_handles_group_lookup_close_warning_and_missing_upload_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify process import job handles group lookup close warning and missing upload root.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions in process import job handles group lookup close warning and missing upload root.
    """
    job = _base_job("p" * 32)
    job["group_id"] = 17
    upload_root = tmp_path / "uploads" / job["job_id"]
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_open_admin_connection",
        lambda *args, **kwargs: SimpleNamespace(
            close=lambda: (_ for _ in ()).throw(RuntimeError("close failed"))
        ),
    )
    monkeypatch.setattr(
        core_functions,
        "_resolve_group_name",
        lambda conn, group_id, group_name=None: "scientists",
    )

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert job["group_name"] == "scientists"


def test_process_import_job_marks_jobs_error_when_dataset_preparation_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Confirm process import job marks jobs error when dataset preparation fails exposes the expected failure.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions when process import job marks jobs error when dataset preparation fails stops reporting the expected error.
    """
    job = _base_job("q" * 32)
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_build_import_units",
        lambda *args, **kwargs: [{"relative_path": "demo.ome.tif"}],
    )
    monkeypatch.setattr(
        core_functions,
        "_ensure_job_dataset_targets",
        lambda *args, **kwargs: (False, "dataset creation failed"),
    )

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert saved_jobs[-1]["errors"][-1] == "dataset creation failed"


def test_process_import_job_cleans_up_import_payloads_and_unlinks_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify process import job cleans up import payloads and unlinks files.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions in process import job cleans up import payloads and unlinks files.
    """
    job = _base_job("r" * 32)
    job["files"] = [{"relative_path": "demo.ome.tif", "size": 3, "status": "uploaded"}]
    upload_root = tmp_path / "uploads" / job["job_id"]
    cleanup_dir = upload_root / "_staged" / "folder"
    cleanup_file = upload_root / "_staged" / "demo.ome.tif"
    cleanup_dir.mkdir(parents=True)
    cleanup_file.parent.mkdir(parents=True, exist_ok=True)
    cleanup_file.write_text("payload", encoding="utf-8")
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_build_import_units",
        lambda *args, **kwargs: [
            {"covered_indexes": [0], "relative_path": "demo.ome.tif"}
        ],
    )
    monkeypatch.setattr(
        core_functions,
        "_import_job_entry",
        lambda *args, **kwargs: {
            "status": "imported",
            "covered_indexes": [0],
            "rel_path": "demo.ome.tif",
            "imported_image_ids": [123],
            "cleanup_staged_paths": [
                "_staged/folder",
                "_staged/demo.ome.tif",
            ],
        },
    )
    monkeypatch.setattr(
        core_functions.shutil,
        "rmtree",
        lambda target, ignore_errors=False: (_ for _ in ()).throw(
            OSError("cannot remove directory")
        ),
    )

    core_functions._process_import_job(job["job_id"])

    assert cleanup_file.exists() is False
    assert saved_jobs[-1]["status"] == "done"
    assert saved_jobs[-1]["files"][0]["imported_image_ids"] == [123]
    assert any(
        "Import success: demo.ome.tif" in message
        for message in saved_jobs[-1]["messages"]
    )


def test_process_import_job_reports_sem_edx_background_connection_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify process import job reports SEM EDX service connection failures.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions in process import job reports SEM EDX service connection failures.
    """
    job = _base_job("s" * 32)
    job["special_upload"] = "sem_edx_spectra"
    job["sem_edx_associations"] = {"image-1.ome.tif": ["spectra.txt"]}
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert any(
        "failed to open background connection" in message
        for message in saved_jobs[-1]["messages"]
    )


def test_process_import_job_reuses_plot_cache_and_handles_reconnect_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify process import job reuses plot cache and handles reconnect failures.

    Inputs: `monkeypatch` (pytest.MonkeyPatch) pytest monkeypatch fixture, `tmp_path`
    (Path) temporary path fixture. Output: `_Conn` result. Raises: RuntimeError when validation or the called operation fails.
    """
    job = _base_job("t" * 32)
    job["special_upload"] = "sem_edx_spectra"
    job["dataset_map"] = {"Dataset": 77}
    job["sem_edx_settings"] = {
        "create_tables": True,
        "create_figures_attachments": True,
        "create_figures_images": False,
    }
    job["files"] = [
        {
            "relative_path": "spectra.txt",
            "staged_path": "_staged/spectra.txt",
            "size": 1,
            "status": "uploaded",
        }
    ]
    job["sem_edx_associations"] = {"broken.ome.tif": "not-a-list"}
    for index in range(11):
        job["sem_edx_associations"][f"image-{index}.ome.tif"] = ["spectra.txt"]

    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    txt_path = upload_root / "_staged" / "spectra.txt"
    txt_path.parent.mkdir(parents=True, exist_ok=True)
    txt_path.write_text("spectrum", encoding="utf-8")
    plot_path = tmp_path / "plot.png"
    plot_path.write_text("plot", encoding="utf-8")

    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)

    open_calls = {"count": 0}

    class _Conn:
        """Test double for conn behavior in this module."""

        @staticmethod
        def close():
            """Close `_Conn`'s fake resource handle.

            Inputs: caller provides no extra arguments. Output: records the fake side effect.
            """
            raise RuntimeError("expired connection")

    def _open_background_connection(*args, **kwargs):
        """Open the service connection.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        `_Conn` result. Raises: RuntimeError when validation or external operations
        fail.
        """
        open_calls["count"] += 1
        if open_calls["count"] == 1:
            return _Conn()
        raise RuntimeError("reopen failed")

    fake_parser = types.ModuleType("omeroweb_import.services.omero.sem_edx_parser")
    plot_calls = []

    def render_plot(current_txt_path, output_path, *, output_stream):
        """Inputs: source and output stream/path. Output: artifact and cache-miss record."""
        plot_calls.append(current_txt_path)
        output_stream.write(plot_path.read_bytes())
        return output_path

    fake_parser.create_edx_spectrum_plot = render_plot
    monkeypatch.setitem(
        sys.modules,
        "omeroweb_import.services.omero.sem_edx_parser",
        fake_parser,
    )
    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        _open_background_connection,
    )
    monkeypatch.setattr(core_functions, "_validate_session", lambda conn: False)

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert any(
        message.startswith("spectra.txt:image-0.ome.tif:True")
        for message in saved_jobs[-1]["messages"]
    )
    assert plot_calls == [txt_path]


def test_process_import_job_logs_sem_edx_outer_exceptions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
    """Verify process import job logs SEM EDX outer exceptions.

    Inputs: pytest provides `monkeypatch`, `tmp_path`, `caplog`. Output: fails on regressions in process import job logs SEM EDX outer exceptions.
    """
    job = _base_job("u" * 32)
    job["special_upload"] = "sem_edx_spectra"
    job["dataset_map"] = {"Dataset": 77}
    job["sem_edx_settings"] = {
        "create_tables": True,
        "create_figures_attachments": False,
        "create_figures_images": False,
    }
    job["sem_edx_associations"] = {"image-1.ome.tif": ["spectra.txt"]}
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda *args, **kwargs: SimpleNamespace(
            close=lambda *, hard=True: (_ for _ in ()).throw(
                RuntimeError("close failed")
            )
        ),
    )
    monkeypatch.setattr(
        core_functions,
        "_batch_find_images_by_name",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("cache load failed")
        ),
    )
    caplog.set_level(logging.WARNING, logger=core_functions.logger.name)

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert any(
        "SEM EDX txt attachment failed" in record.message for record in caplog.records
    )
    assert any(
        "Failed to close temporary user OMERO connection" in record.message
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "connection",
        "reconnect",
        "lookup",
        "attachment",
        "missing_image",
        "missing_file",
        "unreadable_spectrum",
        "table",
        "plot attachment",
    ],
)
def test_sem_edx_completion_preserves_uploads_after_attachment_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str | None
):
    """Only fully completed attachment processing may remove the upload payload.

    Inputs: isolated job storage and injected service/file failure boundaries.
    Output: persisted failure state and deferred retention, or successful cleanup.
    """
    job = _base_job("b" * 32)
    job.update(
        special_upload="sem_edx_spectra",
        dataset_map={"Dataset": 77},
        sem_edx_settings={
            "create_tables": failure == "table",
            "create_figures_attachments": failure
            in ("plot attachment", "unreadable_spectrum"),
            "create_figures_images": False,
        },
        sem_edx_associations={
            f"image-{index}.ome.tif": ["spectra.txt"]
            for index in range(11 if failure == "reconnect" else 1)
        },
        files=[
            {
                "relative_path": "spectra.txt",
                "import_skip": True,
                "staged_path": "_staged/spectra.txt",
                "size": 8,
                "status": "uploaded",
            }
        ],
    )
    upload_root = tmp_path / "uploads" / job["job_id"]
    staged = upload_root / "_staged" / "spectra.txt"
    staged.parent.mkdir(parents=True)
    if failure != "missing_file":
        staged.write_text("spectrum", encoding="utf-8")
    record_result = core_functions._append_txt_attachment_message
    _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(core_functions, "_append_txt_attachment_message", record_result)
    persisted = {"job": copy.deepcopy(job)}

    def save_job(payload):
        """Model a committed JSON record without sharing mutable worker state.

        Inputs: worker job payload. Output: successful independent stored copy.
        """
        persisted["job"] = copy.deepcopy(payload)
        return True

    monkeypatch.setattr(core_functions, "_save_job", save_job)
    monkeypatch.setattr(
        core_functions, "_load_job", lambda _job_id: copy.deepcopy(persisted["job"])
    )
    connection_calls = []

    def open_connection(*_args, **_kwargs):
        """Inject initial or resumed service-connection unavailability.

        Inputs: ignored connection arguments. Output: connection double or None.
        """
        connection_calls.append(True)
        if failure == "connection" or (
            failure == "reconnect" and len(connection_calls) > 1
        ):
            return None
        return SimpleNamespace(close=lambda: None)

    def fail_service(*_args, **_kwargs):
        """Raise a private diagnostic to test the stored-job disclosure boundary.

        Inputs: ignored service arguments. Output: a raised diagnostic exception.
        """
        raise RuntimeError("private-diagnostic-must-not-reach-job-state")

    monkeypatch.setattr(
        core_functions, "_open_group_scoped_session_connection", open_connection
    )
    monkeypatch.setattr(
        core_functions, "_validate_session", lambda _conn: failure != "reconnect"
    )
    if failure == "lookup":
        monkeypatch.setattr(core_functions, "_batch_find_images_by_name", fail_service)
    elif failure == "attachment":
        monkeypatch.setattr(
            core_functions, "_attach_txt_to_image_service", fail_service
        )
    elif failure in ("table", "plot attachment"):
        monkeypatch.setattr(
            core_functions, "_create_job_edx_plot", lambda *_args: staged
        )
        monkeypatch.setattr(
            core_functions,
            "_attach_txt_to_image_service",
            lambda *args, **kwargs: (failure,),
        )
    elif failure == "unreadable_spectrum":
        monkeypatch.setattr(core_functions, "_create_job_edx_plot", lambda *_args: None)
    elif failure == "missing_image":
        monkeypatch.setattr(
            core_functions, "_batch_find_images_by_name", lambda *_args, **_kwargs: {}
        )
    removed = []
    retained = []
    monkeypatch.setattr(
        core_functions, "safe_remove_job_data", lambda *args: removed.append(args)
    )
    monkeypatch.setattr(
        core_functions,
        "_mark_failed_job_for_deferred_cleanup",
        lambda job_id: retained.append(job_id),
    )

    core_functions._process_import_job(job["job_id"])

    final_job = persisted["job"]
    assert (
        core_functions.messages.skipped_non_importable("spectra.txt")
        not in final_job["messages"]
    )
    assert final_job["status"] == ("error" if failure else "done")
    assert bool(final_job["errors"]) == bool(failure)
    assert retained == ([job["job_id"]] if failure else [])
    assert len(removed) == (0 if failure else 1)
    if failure in ("table", "plot attachment", "unreadable_spectrum"):
        assert final_job["files"][0]["status"] == "imported"
        assert final_job["imported_bytes"] == 8
        assert any("Txt attachment success" in msg for msg in final_job["messages"])
        assert any(
            ("plot" if failure == "unreadable_spectrum" else failure) in msg
            for msg in final_job["errors"]
        )
    assert "private-diagnostic" not in repr(final_job)
    if failure != "missing_file":
        assert staged.read_text(encoding="utf-8") == "spectrum"


@pytest.mark.parametrize("failure", [None, "connection", "lookup", "session"])
def test_sem_edx_lookups_use_independent_importer_sessions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str | None
):
    """Keep lookup/reconnection identity and resource cleanup bound to the importer.

    Inputs: a grouped job with eleven attachments and injected setup/lookup failures.
    Output: independent sessions close once and never use the browser/service session.
    """
    job = _base_job("c" * 32)
    job.update(
        group_id=91,
        group_name="new-import-group",
        session_key="browser-session-must-not-be-used",
        special_upload="sem_edx_spectra",
        dataset_map={"Dataset": 77},
        sem_edx_settings={
            "create_tables": False,
            "create_figures_attachments": False,
            "create_figures_images": False,
        },
        sem_edx_associations={
            f"image-{index}.ome.tif": ["spectra.txt"] for index in range(11)
        },
        files=[
            {
                "relative_path": "spectra.txt",
                "staged_path": "spectra.txt",
                "size": 8,
                "status": "uploaded",
            }
        ],
    )
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    (upload_root / "spectra.txt").write_text("spectrum", encoding="utf-8")
    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    events = []

    @contextmanager
    def independent_session(username, host, port, **kwargs):
        """Record creation and cleanup of each independent importer session.

        Inputs: requested identity and group. Output: unique key or unavailable session.
        """
        assert (username, host, port) == ("alice", "omeroserver", 4064)
        assert kwargs["group_id"] == 91
        assert kwargs["group_name"] == "new-import-group"
        key = f"independent-{len(events)}"
        events.append(("session-open", key))
        try:
            yield None if failure == "session" else key
        finally:
            events.append(("session-close", key))

    def open_connection(key, host, port, **kwargs):
        """Refuse browser sessions and record connection lifetime.

        Inputs: independent key and group. Output: a close-recording connection.
        """
        assert key.startswith("independent-")
        assert (host, port, kwargs["group_id"]) == ("omeroserver", 4064, 91)
        if failure == "connection":
            return None
        events.append(("connection-open", key))

        def close(*, hard=True):
            """Inputs: close mode. Output: require a soft close before ending the session."""
            assert hard is False
            events.append(("connection-close", key))

        return SimpleNamespace(close=close)

    def forbidden_service(*args, **kwargs):
        """Reject service-account use for importer-owned lookups.

        Inputs: ignored arguments. Output: immediate test failure.
        """
        pytest.fail("SEM lookup must not use the service account")

    def failed_lookup(*args, **kwargs):
        """Exercise cleanup after processing fails inside an acquired session.

        Inputs: ignored query arguments. Output: raised processing exception.
        """
        raise RuntimeError("lookup unavailable")

    attachment_calls = []
    attach = core_functions._attach_txt_to_image_service

    def independent_attachment(*args, **kwargs):
        """Check attachment writes cannot inherit a browser session key.

        Inputs: attachment arguments. Output: the existing attachment test double.
        """
        assert not kwargs.get("session_key")
        attachment_calls.append(True)
        return attach(*args, **kwargs)

    monkeypatch.setattr(
        core_functions, "_background_import_session", independent_session
    )
    monkeypatch.setattr(
        core_functions, "_open_group_scoped_session_connection", open_connection
    )
    monkeypatch.setattr(core_functions, "_open_service_connection", forbidden_service)
    monkeypatch.setattr(
        core_functions, "_attach_txt_to_image_service", independent_attachment
    )
    monkeypatch.setattr(core_functions, "_validate_session", lambda conn: False)
    if failure == "lookup":
        monkeypatch.setattr(core_functions, "_batch_find_images_by_name", failed_lookup)

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == ("error" if failure else "done")
    session_keys = [key for event, key in events if event == "session-open"]
    assert len(session_keys) == (1 if failure else 2)
    expected = []
    for key in session_keys:
        expected.append(("session-open", key))
        if failure not in {"connection", "session"}:
            expected.extend([("connection-open", key), ("connection-close", key)])
        expected.append(("session-close", key))
    assert events == expected
    assert len(attachment_calls) == (0 if failure else 11)


def test_start_import_thread_covers_missing_job_and_thread_start_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify start import thread covers missing job and thread start failures.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in start import thread covers missing job and thread start failures.
    Raises: RuntimeError when validation or the called operation fails.
    """
    monkeypatch.setattr(core_functions, "_get_jobs_root", lambda: tmp_path)
    job_id = "a" * 32
    core_functions._start_import_thread(job_id)
    assert not (tmp_path / f".{job_id}.import.lock").exists()
    job = {"job_id": job_id, "status": "ready", "import_thread_started": False}
    assert core_functions._save_job(job)

    class _BrokenThread:
        """Test double for broken thread behavior in this module."""

        def __init__(self, *args, **kwargs):
            """Create `_BrokenThread` with its default state.

            Inputs: `*args`, `**kwargs`. Output: None.
            """
            self.args = args
            self.kwargs = kwargs

        @staticmethod
        def start():
            """Start `_BrokenThread`'s fake operation.

            Inputs: caller provides no extra arguments. Output: records the fake side effect.
            """
            raise RuntimeError("thread start failed")

    monkeypatch.setattr(core_functions.threading, "Thread", _BrokenThread)
    core_functions._start_import_thread(job_id)
    saved = core_functions._load_job(job_id)
    assert saved["import_thread_started"] is False
    assert "import_worker_phase" not in saved
    ownership = core_functions._try_import_execution_lock(job_id)
    assert ownership is not None
    ownership.close()


def test_process_import_job_handles_ngff_converter_mixed_outcomes_and_synthetic_entries(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Verify process import job handles NGFF converter mixed outcomes and synthetic entries.

    Inputs: `monkeypatch` (pytest.MonkeyPatch) pytest monkeypatch fixture, `tmp_path`
    (Path) temporary path fixture. Output: `SimpleNamespace` result. Raises:
    AssertionError, RuntimeError, TimeoutExpired when validation or external operations
    fail.
    """
    job = _base_job("x" * 32)
    job["special_upload"] = "ngff_converter"
    job["ngff_converter_settings"] = {"compression": "zlib"}
    job["files"] = [
        {
            "upload_id": "missing",
            "relative_path": "missing.lif",
            "staged_path": "missing.lif",
            "size": 1,
            "status": "uploaded",
            "errors": [],
        },
        {
            "upload_id": "fail",
            "relative_path": "fail.lif",
            "staged_path": "fail.lif",
            "size": 2,
            "status": "uploaded",
            "errors": [],
        },
        {
            "upload_id": "no-output",
            "relative_path": "no-output.lif",
            "staged_path": "no-output.lif",
            "size": 3,
            "status": "uploaded",
            "errors": [],
        },
        {
            "upload_id": "ok",
            "relative_path": "ok.lif",
            "staged_path": "ok.lif",
            "size": 4,
            "status": "uploaded",
            "errors": [],
        },
        {
            "upload_id": "timeout",
            "relative_path": "timeout.lif",
            "staged_path": "timeout.lif",
            "size": 5,
            "status": "uploaded",
            "errors": [],
        },
        {
            "upload_id": "explode",
            "relative_path": "explode.lif",
            "staged_path": "explode.lif",
            "size": 6,
            "status": "uploaded",
            "errors": [],
        },
    ]
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    for filename in (
        "fail.lif",
        "no-output.lif",
        "ok.lif",
        "timeout.lif",
        "explode.lif",
    ):
        (upload_root / filename).write_text("pixels", encoding="utf-8")

    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_normalize_ngff_converter_settings",
        lambda settings: {"compression": "zlib"},
    )
    monkeypatch.setattr(
        core_functions,
        "_build_bioformats2raw_command",
        lambda source_file, zarr_output, settings: [source_file, zarr_output],
    )
    monkeypatch.setattr(core_functions, "_build_cli_env", lambda: {"TEST": "1"})
    monkeypatch.setattr(
        core_functions,
        "_get_ngff_converter_timeout_seconds",
        lambda: 123,
    )

    def _run(cmd, timeout, env=None, start_new_session=False):
        """Return a fake conversion result for cmd and timeout.

        Inputs: `cmd`, `timeout`, `env`, `start_new_session`. Output:
        `SimpleNamespace` result.
        Raises: AssertionError, RuntimeError, TimeoutExpired when validation or external
        """
        assert env == {"TEST": "1"}
        assert start_new_session is True
        assert timeout == 123
        source_name = Path(cmd[0]).name
        zarr_output = Path(cmd[1])
        if source_name == "fail.lif":
            return SimpleNamespace(returncode=5, stdout="", stderr="reader failed")
        if source_name == "no-output.lif":
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        if source_name == "ok.lif":
            zarr_output.mkdir(parents=True)
            (zarr_output / ".zgroup").write_text('{"zarr_format":2}', encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        if source_name == "timeout.lif":
            raise core_functions.subprocess.TimeoutExpired(cmd, timeout)
        if source_name == "explode.lif":
            raise RuntimeError("explode")
        raise AssertionError(f"Unexpected conversion command: {cmd}")

    monkeypatch.setattr(core_functions.subprocess, "run", _run)

    core_functions._process_import_job(job["job_id"])

    latest_job = saved_jobs[-1]
    synthetic_entries = [
        entry for entry in latest_job["files"] if entry.get("ngff_synthetic")
    ]
    assert latest_job["status"] == "error"
    assert any(
        "OME-NGFF converter (OME-Zarr) complete: 1 converted, 5 errors" in message
        for message in latest_job["messages"]
    )
    assert len(synthetic_entries) == 1
    staged = Path(synthetic_entries[0]["staged_path"])
    assert staged.name == "ok.zarr" and staged.parent.name.startswith("ngff-")
    assert (upload_root / staged / ".zgroup").is_file()
    assert synthetic_entries == [
        {
            "upload_id": "ngff_ok",
            "relative_path": "ok.zarr",
            "source_relative_path": "ok.lif",
            "staged_path": str(staged),
            "size": 4,
            "status": "uploaded",
            "errors": [],
            "compatibility_skip": False,
            "import_skip": False,
            "ngff_synthetic": True,
        }
    ]
    assert latest_job["files"][0]["status"] == "error"
    assert (
        "Source file not found for conversion: missing.lif"
        in latest_job["files"][0]["errors"][0]
    )
    assert latest_job["files"][1]["status"] == "error"
    assert (
        latest_job["files"][1]["errors"][0]
        == "bioformats2raw failed (exit 5): reader failed"
    )
    assert latest_job["files"][2]["status"] == "error"
    assert (
        "zarr output not found: no-output.zarr" in latest_job["files"][2]["errors"][0]
    )
    assert latest_job["files"][3]["status"] == "skipped"
    assert latest_job["files"][3]["import_skip"] is True
    assert latest_job["files"][3]["ngff_converted"] is True
    assert latest_job["files"][4]["status"] == "error"
    assert (
        "bioformats2raw timed out after 123s for timeout.lif"
        in latest_job["files"][4]["errors"][0]
    )
    assert latest_job["files"][5]["status"] == "error"
    assert latest_job["files"][5]["errors"] == [
        "bioformats2raw could not complete the conversion."
    ]


def test_process_import_job_marks_ngff_converter_jobs_error_when_every_conversion_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    """Confirm process import job marks NGFF converter jobs error when every conversion fails exposes the expected failure.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions when process import job marks NGFF converter jobs error when every conversion fails stops reporting the expected error.
    """
    job = _base_job("y" * 32)
    job["special_upload"] = "ngff_converter"
    job["ngff_converter_settings"] = {"compression": "zlib"}
    job["files"] = [
        {
            "upload_id": "fail",
            "relative_path": "fail.lif",
            "staged_path": "fail.lif",
            "size": 2,
            "status": "uploaded",
            "errors": [],
        }
    ]
    upload_root = tmp_path / "uploads" / job["job_id"]
    upload_root.mkdir(parents=True)
    (upload_root / "fail.lif").write_text("pixels", encoding="utf-8")

    _, saved_jobs = _install_process_job_defaults(monkeypatch, job, upload_root)
    monkeypatch.setattr(
        core_functions,
        "_normalize_ngff_converter_settings",
        lambda settings: {"compression": "zlib"},
    )
    monkeypatch.setattr(
        core_functions,
        "_build_bioformats2raw_command",
        lambda source_file, zarr_output, settings: [source_file, zarr_output],
    )
    monkeypatch.setattr(
        core_functions.subprocess,
        "run",
        lambda cmd, **_kwargs: SimpleNamespace(
            returncode=9,
            stdout="",
            stderr="broken",
        ),
    )

    core_functions._process_import_job(job["job_id"])

    assert saved_jobs[-1]["status"] == "error"
    assert (
        saved_jobs[-1]["errors"][-1]
        == "All OME-NGFF converter (OME-Zarr) jobs failed. No files to import."
    )
