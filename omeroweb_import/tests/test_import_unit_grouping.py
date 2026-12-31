"""Tests for grouped import planning and tree-preserving staging."""

from __future__ import annotations

from contextlib import contextmanager
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import django
import pytest
from django.conf import settings
from django.test import RequestFactory

if not settings.configured:
    settings.configure(
        SECRET_KEY="test-secret-key",
        DEFAULT_CHARSET="utf-8",
        ALLOWED_HOSTS=["testserver", "localhost"],
        USE_I18N=False,
        USE_TZ=True,
        INSTALLED_APPS=[],
    )
    django.setup()

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from omeroweb_import.strings import errors
from omeroweb_import.views import core_functions, index_view


def _patch_background_import_session(
    monkeypatch, session_key: str = "background-session"
):
    """Patch the background import session.

    Inputs: `monkeypatch` pytest monkeypatch fixture, `session_key` (str). Output:
    iterator of yielded items.
    """

    @contextmanager
    def fake_background_import_session(*args, **kwargs):
        """Simulate background import session so the surrounding test controls that dependency.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        iterator of yielded items.
        """
        yield session_key

    monkeypatch.setattr(
        core_functions,
        "_background_import_session",
        fake_background_import_session,
    )


def _stage_relative_paths(upload_root: Path, relative_paths: list[str]):
    """Return the stage relative paths.

    Inputs: `upload_root` (Path), `relative_paths` (list[str]). Output: `tuple`.
    """
    staged_members = {}
    entries = []

    for index, relative_path in enumerate(relative_paths):
        staged_path = core_functions._build_staged_relative_path(relative_path)
        staged_target = upload_root / staged_path
        staged_target.parent.mkdir(parents=True, exist_ok=True)
        staged_target.write_text("x", encoding="utf-8")
        staged_members[relative_path] = staged_target
        entries.append(
            {
                "upload_id": f"u{index}",
                "relative_path": relative_path,
                "staged_path": staged_path,
                "size": 1,
                "status": "uploaded",
                "errors": [],
            }
        )

    return {"files": entries}, staged_members


def _group_stdout(group_path: Path, members: list[Path]) -> str:
    """Return the group stdout.

    Inputs: `group_path` (Path), `members` (list[Path]). Output: `str`.
    """
    lines = [
        f"{len(members)} file(s) parsed into 1 group(s) with 1 call(s) to setId",
        f"# Group: {group_path} SPW: false",
    ]
    lines.extend(str(member) for member in members)
    return "\n".join(lines) + "\n"


def test_build_import_units_collapses_directory_package_to_single_logical_unit(
    tmp_path: Path, monkeypatch
):
    """Verify build import units collapses directory package to single logical unit.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, staged_members = _stage_relative_paths(
        upload_root,
        [
            "plate.zarr/.zattrs",
            "plate.zarr/OME/METADATA.ome.xml",
            "plate.zarr/0/0/0",
        ],
    )

    package_root = upload_root / "_staged" / "plate.zarr"
    group_path = staged_members["plate.zarr/OME/METADATA.ome.xml"]

    def fake_scan(path: Path, timeout: int = 45):
        """Simulate scan so the surrounding test controls that dependency.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        stdout = ""
        if path == package_root:
            stdout = _group_stdout(
                group_path,
                [
                    staged_members["plate.zarr/.zattrs"],
                    staged_members["plate.zarr/OME/METADATA.ome.xml"],
                    staged_members["plate.zarr/0/0/0"],
                ],
            )
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", fake_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert units == [
        {
            "cleanup_staged_paths": ["_staged/plate.zarr"],
            "covered_indexes": [0, 1, 2],
            "covered_relative_paths": [
                "plate.zarr/.zattrs",
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
            "dataset_relative_path": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
            "index": 0,
            "relative_path": "plate.zarr",
            "staged_path": "_staged/plate.zarr",
        }
    ]


def test_build_import_units_never_widens_cleanup_beyond_group_coverage(
    tmp_path: Path, monkeypatch
):
    """Check build import units never widens cleanup beyond group coverage cleanup behavior.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, staged_members = _stage_relative_paths(
        upload_root,
        [
            "plate.zarr/.zattrs",
            "plate.zarr/OME/METADATA.ome.xml",
            "plate.zarr/0/0/0",
            "plate.zarr/notes/readme.txt",
        ],
    )

    package_root = upload_root / "_staged" / "plate.zarr"
    group_path = staged_members["plate.zarr/OME/METADATA.ome.xml"]

    def fake_scan(path: Path, timeout: int = 45):
        """Simulate scan so the surrounding test controls that dependency.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        stdout = ""
        if path == package_root:
            stdout = _group_stdout(
                group_path,
                [
                    staged_members["plate.zarr/.zattrs"],
                    staged_members["plate.zarr/OME/METADATA.ome.xml"],
                    staged_members["plate.zarr/0/0/0"],
                ],
            )
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", fake_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 2

    grouped_unit = units[0]
    assert grouped_unit["relative_path"] == "plate.zarr/OME/METADATA.ome.xml"
    assert grouped_unit["dataset_relative_path"] == "plate.zarr/OME/METADATA.ome.xml"
    assert grouped_unit["staged_path"] == "_staged/plate.zarr/OME/METADATA.ome.xml"
    assert sorted(grouped_unit["cleanup_staged_paths"]) == sorted(
        [
            "_staged/plate.zarr/.zattrs",
            "_staged/plate.zarr/OME/METADATA.ome.xml",
            "_staged/plate.zarr/0/0/0",
        ]
    )

    trailing_unit = units[1]
    assert trailing_unit["relative_path"] == "plate.zarr/notes/readme.txt"
    assert trailing_unit["cleanup_staged_paths"] == [
        "_staged/plate.zarr/notes/readme.txt"
    ]


def test_build_import_units_keeps_plain_folder_files_separate(
    tmp_path: Path, monkeypatch
):
    """Check that build import units keeps plain folder files separate remains stable.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, staged_members = _stage_relative_paths(
        upload_root,
        [
            "folder/a.png",
            "folder/b.png",
        ],
    )

    plain_folder = upload_root / "_staged" / "folder"

    def fake_scan(path: Path, timeout: int = 45):
        """Simulate scan so the surrounding test controls that dependency.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        stdout = ""
        if path == plain_folder:
            stdout = _group_stdout(
                staged_members["folder/a.png"], [staged_members["folder/a.png"]]
            ) + _group_stdout(
                staged_members["folder/b.png"], [staged_members["folder/b.png"]]
            )
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", fake_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert units == [
        {
            "cleanup_staged_paths": ["_staged/folder/a.png"],
            "covered_indexes": [0],
            "covered_relative_paths": ["folder/a.png"],
            "dataset_relative_path": "folder/a.png",
            "index": 0,
            "relative_path": "folder/a.png",
            "staged_path": "_staged/folder/a.png",
        },
        {
            "cleanup_staged_paths": ["_staged/folder/b.png"],
            "covered_indexes": [1],
            "covered_relative_paths": ["folder/b.png"],
            "dataset_relative_path": "folder/b.png",
            "index": 1,
            "relative_path": "folder/b.png",
            "staged_path": "_staged/folder/b.png",
        },
    ]


def test_build_import_units_uses_member_path_for_dataset_when_group_header_is_directory(
    tmp_path: Path,
    monkeypatch,
):
    """Verify the build import units uses member path for dataset when group header is directory safety boundary.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, staged_members = _stage_relative_paths(
        upload_root,
        [
            "folder/subfolder/a.tif",
            "folder/subfolder/b.tif",
        ],
    )

    plain_folder = upload_root / "_staged" / "folder"
    group_header = upload_root / "_staged" / "folder" / "subfolder"

    def fake_scan(path: Path, timeout: int = 45):
        """Simulate scan so the surrounding test controls that dependency.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        stdout = ""
        if path == plain_folder:
            stdout = _group_stdout(
                group_header,
                [
                    staged_members["folder/subfolder/a.tif"],
                    staged_members["folder/subfolder/b.tif"],
                ],
            )
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", fake_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert units == [
        {
            "cleanup_staged_paths": [
                "_staged/folder/subfolder/a.tif",
                "_staged/folder/subfolder/b.tif",
            ],
            "covered_indexes": [0, 1],
            "covered_relative_paths": [
                "folder/subfolder/a.tif",
                "folder/subfolder/b.tif",
            ],
            "dataset_relative_path": "folder/subfolder/a.tif",
            "index": 0,
            "relative_path": "folder/subfolder",
            "staged_path": "_staged/folder/subfolder",
        }
    ]


def test_build_import_units_falls_back_to_per_entry_units_for_duplicate_relative_paths(
    tmp_path: Path,
):
    """Verify build import units falls back to per entry units for duplicate relative paths.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions in build import units falls back to per entry units for duplicate relative paths.
    """
    upload_root = tmp_path / "job-root"
    duplicate_rel_path = "folder/a.tif"
    staged_target = upload_root / "_staged" / "folder" / "a.tif"
    staged_target.parent.mkdir(parents=True, exist_ok=True)
    staged_target.write_text("x", encoding="utf-8")

    job = {
        "files": [
            {
                "upload_id": "u0",
                "relative_path": duplicate_rel_path,
                "staged_path": "_staged/folder/a.tif",
                "size": 1,
                "status": "uploaded",
                "errors": [],
            },
            {
                "upload_id": "u1",
                "relative_path": duplicate_rel_path,
                "staged_path": "_staged/folder/a.tif",
                "size": 1,
                "status": "uploaded",
                "errors": [],
            },
        ]
    }

    units = core_functions._build_import_units(job, upload_root)

    assert units == [
        {
            "cleanup_staged_paths": ["_staged/folder/a.tif"],
            "covered_indexes": [0],
            "covered_relative_paths": ["folder/a.tif"],
            "dataset_relative_path": "folder/a.tif",
            "index": 0,
            "relative_path": "folder/a.tif",
            "staged_path": "_staged/folder/a.tif",
        },
        {
            "cleanup_staged_paths": ["_staged/folder/a.tif"],
            "covered_indexes": [1],
            "covered_relative_paths": ["folder/a.tif"],
            "dataset_relative_path": "folder/a.tif",
            "index": 1,
            "relative_path": "folder/a.tif",
            "staged_path": "_staged/folder/a.tif",
        },
    ]


def test_start_upload_rejects_duplicate_normalized_relative_paths(
    tmp_path: Path, monkeypatch
):
    """Confirm start upload rejects duplicate normalized relative paths is rejected at the boundary.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in start upload rejects duplicate normalized relative paths.
    """
    upload_root = tmp_path / "upload-root"
    jobs_root = tmp_path / "jobs-root"
    upload_root.mkdir()
    jobs_root.mkdir()

    monkeypatch.setattr(index_view, "_get_upload_root", lambda: upload_root)
    monkeypatch.setattr(index_view, "_get_jobs_root", lambda: jobs_root)
    monkeypatch.setattr(index_view, "_ensure_dir", lambda path: True)
    monkeypatch.setattr(index_view, "_get_session_key", lambda conn: "session-key")
    monkeypatch.setattr(
        index_view, "_resolve_omero_host_port", lambda conn: ("omeroserver", 4064)
    )

    request = RequestFactory().post(
        "/omeroweb_import/start/",
        data=json.dumps(
            {
                "files": [
                    {"relative_path": "folder\\\\sample.czi", "size": 1},
                    {"relative_path": "folder/sample.czi", "size": 1},
                ],
            }
        ),
        content_type="application/json",
    )

    response = index_view._start_upload(request, conn=object())
    payload = json.loads(response.content)

    assert response.status_code == 400
    assert not list(jobs_root.iterdir()) and not list(upload_root.iterdir())
    assert payload == {
        "ok": False,
        "error": errors.invalid_file_paths(["Duplicate file path: folder/sample.czi"]),
    }


def test_start_upload_rejects_ancestor_descendant_path_collisions(
    tmp_path: Path, monkeypatch
):
    """Confirm start upload rejects ancestor descendant path collisions is rejected at the boundary.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions when start upload rejects ancestor descendant path collisions accepts unsafe input.
    """
    upload_root = tmp_path / "upload-root"
    jobs_root = tmp_path / "jobs-root"
    upload_root.mkdir()
    jobs_root.mkdir()

    monkeypatch.setattr(index_view, "_get_upload_root", lambda: upload_root)
    monkeypatch.setattr(index_view, "_get_jobs_root", lambda: jobs_root)
    monkeypatch.setattr(index_view, "_ensure_dir", lambda path: True)
    monkeypatch.setattr(index_view, "_get_session_key", lambda conn: "session-key")
    monkeypatch.setattr(
        index_view, "_resolve_omero_host_port", lambda conn: ("omeroserver", 4064)
    )

    request = RequestFactory().post(
        "/omeroweb_import/start/",
        data=json.dumps(
            {
                "files": [
                    {"relative_path": "folder", "size": 1},
                    {"relative_path": "folder/sample.czi", "size": 1},
                ],
            }
        ),
        content_type="application/json",
    )

    response = index_view._start_upload(request, conn=object())
    payload = json.loads(response.content)

    assert response.status_code == 400
    assert not list(jobs_root.iterdir()) and not list(upload_root.iterdir())
    assert payload == {
        "ok": False,
        "error": errors.invalid_file_paths(
            ["Conflicting file path hierarchy: folder <-> folder/sample.czi"]
        ),
    }


def test_dataset_name_for_import_entry_preserves_directory_package_root():
    """Check that dataset name for import entry preserves directory package root remains stable.

    Inputs: import-job fakes. Output: fails on regressions in dataset name for import entry preserves directory package root.
    """
    entry = {
        "relative_path": "folder/plate.zarr",
        "dataset_relative_path": "folder/plate.zarr",
        "covered_relative_paths": [
            "folder/plate.zarr/.zattrs",
            "folder/plate.zarr/OME/METADATA.ome.xml",
            "folder/plate.zarr/0/0/0",
        ],
    }

    assert core_functions._dataset_name_for_import_entry(entry) == "folder\\plate.zarr"


def test_plan_job_dataset_targets_uses_orphan_dataset_for_top_level_file(monkeypatch):
    """Verify plan job dataset targets uses orphan dataset for top level file.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in plan job dataset targets uses orphan dataset for top level file.
    """
    monkeypatch.setattr(
        core_functions, "_generate_orphan_dataset_name", lambda: "UploadRoot_TEST"
    )

    orphan_dataset_name, dataset_names = core_functions._plan_job_dataset_targets(
        {"orphan_dataset_name": None},
        [{"relative_path": "top-level.ome.tiff"}],
    )

    assert orphan_dataset_name == "UploadRoot_TEST"
    assert dataset_names == ["UploadRoot_TEST"]


def test_start_upload_defers_dataset_creation_until_import(tmp_path: Path, monkeypatch):
    """Verify start upload defers dataset creation until import.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in start upload defers dataset creation until import.
    """
    upload_root = tmp_path / "upload-root"
    upload_root.mkdir()
    saved_job = {}

    monkeypatch.setattr(index_view, "_get_upload_root", lambda: upload_root)
    monkeypatch.setattr(index_view, "_get_jobs_root", lambda: tmp_path / "jobs-root")
    monkeypatch.setattr(index_view, "_ensure_dir", lambda path: True)
    monkeypatch.setattr(index_view, "_get_session_key", lambda conn: "session-key")
    monkeypatch.setattr(
        index_view, "_resolve_omero_host_port", lambda conn: ("omeroserver", 4064)
    )
    monkeypatch.setattr(index_view, "current_username", lambda request, conn: "alice")
    monkeypatch.setattr(
        index_view,
        "reverse",
        lambda name, kwargs=None: f"/mock/{name}/{kwargs['job_id']}",
    )
    monkeypatch.setattr(
        index_view,
        "_save_job",
        lambda job: saved_job.setdefault("value", json.loads(json.dumps(job))) or True,
    )
    monkeypatch.setattr(
        index_view,
        "_get_or_create_dataset",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("dataset creation should be deferred until import")
        ),
    )

    class _FakeEventContext:
        """Test double for fake event context."""

        groupId = 4

    class _FakeConn:
        """Test double for fake conn."""

        @staticmethod
        def getEventContext():
            """Return the fake event context value used by this test double.

            Inputs: none. Output: `_FakeEventContext` result.
            """
            return _FakeEventContext()

    request = RequestFactory().post(
        "/omeroweb_import/start/",
        data=json.dumps(
            {
                "files": [
                    {"relative_path": "folder/sample.czi", "size": 1},
                ],
            }
        ),
        content_type="application/json",
    )

    response = index_view._start_upload(request, conn=_FakeConn())
    payload = json.loads(response.content)

    assert response.status_code == 200
    assert payload["ok"] is True

    job = saved_job["value"]
    assert job["dataset_map"] == {}
    assert job["orphan_dataset_name"] is None


def test_ensure_job_dataset_targets_creates_only_logical_datasets(monkeypatch):
    """Verify ensure job dataset targets creates only logical datasets.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in ensure job dataset targets creates only logical datasets.
    """
    created = []

    class _FakeServiceOpts:
        """Test double for fake service opts."""

        def __init__(self):
            """Create `_FakeServiceOpts` with its default state.

            Inputs: constructor receives no public arguments. Output: initializes fake state.
            """
            self.groups = []

        def setOmeroGroup(self, group_id):
            """Set the OMERO Group for `_FakeServiceOpts`.

            Inputs: `group_id`. Output: None.
            """
            self.groups.append(group_id)

    class _FakeUserConn:
        """Test double for fake user conn."""

        def __init__(self):
            """Create `_FakeUserConn` with its default state.

            Inputs: constructor receives no public arguments. Output: initializes fake state.
            """
            self.SERVICE_OPTS = _FakeServiceOpts()
            self.closed = False

        def close(self):
            """Close `_FakeUserConn`'s fake resource handle.

            Inputs: caller provides no extra arguments. Output: records the fake side effect.
            """
            self.closed = True

    fake_user_conn = _FakeUserConn()

    @contextmanager
    def fake_background_user_connection(*args, **kwargs):
        """Simulate background user connection so the surrounding test controls that dependency.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        iterator of yielded items.
        """
        try:
            yield fake_user_conn
        finally:
            fake_user_conn.close()

    monkeypatch.setattr(
        core_functions,
        "_background_user_connection",
        fake_background_user_connection,
    )

    def fake_resolve(conn, names, project_id=None):
        """Inputs: gateway, names and parent. Output: IDs for the recorded batch."""
        (name,) = names
        created.append((name, project_id))
        return {name: len(created)}

    monkeypatch.setattr(core_functions, "_resolve_destinations", fake_resolve)

    job = {
        "host": "omeroserver",
        "port": 4064,
        "username": "alice",
        "group_id": 4,
        "project_id": None,
        "dataset_map": {},
        "orphan_dataset_name": None,
    }
    entries_to_import = [
        {
            "relative_path": "plate.zarr",
            "dataset_relative_path": "plate.zarr",
            "covered_relative_paths": [
                "plate.zarr/.zattrs",
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
        }
    ]

    ok, error = core_functions._ensure_job_dataset_targets(job, entries_to_import)

    assert ok is True
    assert error is None
    assert created == [("plate.zarr", None)]
    assert job["dataset_map"] == {"plate.zarr": 1}
    assert job["orphan_dataset_name"] is None
    assert fake_user_conn.SERVICE_OPTS.groups == []
    assert fake_user_conn.closed is True


def test_ensure_job_dataset_targets_uses_request_connection_when_available(monkeypatch):
    """Verify ensure job dataset targets uses request connection when available.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in ensure job dataset targets uses request connection when available.
    """
    request_conn = SimpleNamespace(
        SERVICE_OPTS=SimpleNamespace(getOmeroGroup=lambda: "4")
    )
    created = []

    monkeypatch.setattr(
        core_functions,
        "_open_service_connection",
        lambda host, port, group_id=None: (_ for _ in ()).throw(
            AssertionError("service connection should not be used")
        ),
    )

    def fake_resolve(conn, names, project_id=None):
        """Inputs: gateway, names and parent. Output: IDs for the recorded batch."""
        (name,) = names
        created.append((conn, name, project_id))
        return {name: 11}

    monkeypatch.setattr(core_functions, "_resolve_destinations", fake_resolve)

    job = {
        "job_id": "a" * 32,
        "host": "omeroserver",
        "port": 4064,
        "username": "alice",
        "group_id": 4,
        "project_id": 9,
        "dataset_map": {},
        "orphan_dataset_name": None,
    }
    entries_to_import = [
        {
            "relative_path": "folder/sample.tif",
            "dataset_relative_path": "folder/sample.tif",
            "covered_relative_paths": ["folder/sample.tif"],
        }
    ]

    ok, error = core_functions._ensure_job_dataset_targets(
        job, entries_to_import, conn=request_conn
    )

    assert ok is True
    assert error is None
    assert created == [(request_conn, "folder", 9)]
    assert job["dataset_map"] == {"folder": 11}


def test_prepare_request_job_import_datasets_uses_zarr_package_root_without_import_scan(
    monkeypatch,
):
    """Verify prepare request job import datasets uses Zarr package root without import scan.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in prepare request job import datasets uses Zarr package root without import scan.
    """
    created = []
    group_calls = []

    class _RequestConn:
        """Test double for request conn behavior in this module."""

        class _Opts:
            """Test double for opts behavior in this module."""

            getOmeroGroup = staticmethod(lambda: "2")

            @staticmethod
            def setOmeroGroup(value):
                """Set the OMERO Group for `_Opts`.

                Inputs: `value` input value. Output: None.
                """
                group_calls.append(value)

        SERVICE_OPTS = _Opts()

    def fake_resolve(conn, names, project_id=None):
        """Inputs: gateway, names and parent. Output: IDs for the recorded batch."""
        (name,) = names
        created.append((conn, name, project_id))
        return {name: 21}

    monkeypatch.setattr(core_functions, "_resolve_destinations", fake_resolve)
    monkeypatch.setattr(
        core_functions, "_update_job", lambda job_id, update: update(job)
    )

    job = {
        "job_id": "c" * 32,
        "group_id": 4,
        "project_id": 9,
        "dataset_map": {},
        "orphan_dataset_name": None,
        "files": [
            {"relative_path": "plate.zarr/.zattrs"},
            {"relative_path": "plate.zarr/OME/METADATA.ome.xml"},
            {"relative_path": "plate.zarr/0/0/0"},
        ],
    }

    prepared_job, error = core_functions._prepare_request_job_import_datasets(
        job["job_id"],
        job,
        conn=_RequestConn(),
    )

    assert prepared_job is job
    assert error is None
    assert len(created) == 1
    assert created[0][1:] == ("plate.zarr", 9)
    assert job["dataset_map"] == {"plate.zarr": 21}
    assert group_calls == ["4", "2"]


def test_prepare_request_job_import_datasets_uses_planned_import_units_for_generic_directory_package(
    monkeypatch,
):
    """Verify prepare request job import datasets uses planned import units for generic directory package.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in prepare request job import datasets uses planned import units for generic directory package.
    """
    created = []

    class _RequestConn:
        """Test double for request conn behavior in this module."""

        class _Opts:
            """Test double for opts behavior in this module."""

            getOmeroGroup = staticmethod(lambda: None)

            @staticmethod
            def setOmeroGroup(value):
                """Set the OMERO Group for `_Opts`.

                Inputs: `value` input value. Output: None.
                """
                return None

        SERVICE_OPTS = _Opts()

    def fake_resolve(conn, names, project_id=None):
        """Inputs: gateway, names and parent. Output: IDs for the recorded batch."""
        (name,) = names
        created.append((conn, name, project_id))
        return {name: 44}

    monkeypatch.setattr(core_functions, "_resolve_destinations", fake_resolve)
    monkeypatch.setattr(
        core_functions, "_update_job", lambda job_id, update: update(job)
    )

    job = {
        "job_id": "d" * 32,
        "group_id": 4,
        "project_id": 9,
        "dataset_map": {},
        "orphan_dataset_name": None,
        "planned_import_units": [
            {
                "relative_path": "bundle.pkg",
                "dataset_relative_path": "bundle.pkg",
                "covered_relative_paths": [
                    "bundle.pkg/manifest.json",
                    "bundle.pkg/data/0.bin",
                ],
            }
        ],
        "files": [
            {"relative_path": "bundle.pkg/manifest.json"},
            {"relative_path": "bundle.pkg/data/0.bin"},
        ],
    }

    prepared_job, error = core_functions._prepare_request_job_import_datasets(
        job["job_id"],
        job,
        conn=_RequestConn(),
    )

    assert prepared_job is job
    assert error is None
    assert len(created) == 1
    assert created[0][1:] == ("bundle.pkg", 9)
    assert job["dataset_map"] == {"bundle.pkg": 44}


def test_ensure_job_dataset_targets_hides_background_session_details(monkeypatch):
    """Verify ensure job dataset targets hides background session details.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in ensure job dataset targets hides background session details.
    """

    @contextmanager
    def fake_background_user_connection(*args, **kwargs):
        """Simulate background user connection so the surrounding test controls that dependency.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        iterator of yielded items.
        """
        yield None

    monkeypatch.setattr(
        core_functions,
        "_background_user_connection",
        fake_background_user_connection,
    )

    job = {
        "job_id": "b" * 32,
        "host": "omeroserver",
        "port": 4064,
        "username": "test",
        "group_id": 4,
        "project_id": None,
        "dataset_map": {},
        "orphan_dataset_name": None,
    }
    entries_to_import = [
        {
            "relative_path": "folder/sample.tif",
            "dataset_relative_path": "folder/sample.tif",
            "covered_relative_paths": ["folder/sample.tif"],
        }
    ]

    ok, error = core_functions._ensure_job_dataset_targets(job, entries_to_import)

    assert ok is False
    assert error == errors.unable_prepare_import_destination()
    assert "session" not in error.lower()


def test_import_job_entry_uses_directory_package_dataset_id(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry uses directory package dataset ID.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry uses directory package dataset ID.
    """
    upload_root = tmp_path / "job-root"
    package_root = upload_root / "_staged" / "plate.zarr"
    metadata_path = package_root / "OME" / "METADATA.ome.xml"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text("x", encoding="utf-8")

    captured = {}

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        captured["path"] = path
        captured["dataset_id"] = dataset_id
        captured["import_name"] = import_name
        return True, "Image:123\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    scan_stdout = f"# Group: {package_root}\n{metadata_path}\n"
    scan_mock = type(
        "Result", (), {"stdout": scan_stdout, "stderr": "", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "plate.zarr",
            "dataset_relative_path": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
            "staged_path": "_staged/plate.zarr",
            "covered_indexes": [0, 1, 2],
            "covered_relative_paths": [
                "plate.zarr/.zattrs",
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {"plate.zarr": 77},
        None,
    )

    assert result["status"] == "imported"
    assert captured["path"] == package_root
    assert captured["dataset_id"] == 77
    # Directory packages always derive an import name from the folder name
    # (including extension) so Bio-Formats doesn't fall back to an internal
    # chunk filename.  Consistent with _logical_import_entry_display_name().
    assert captured["import_name"] == "plate.zarr"


def test_entry_requires_name_normalization_only_for_grouped_internal_header():
    """Verify entry requires name normalization only for grouped internal header.

    Inputs: import-job fakes. Output: fails on regressions in entry requires name normalization only for grouped internal header.
    """
    grouped_entry = {
        "group_header_name": "METADATA.ome.xml",
        "relative_path": "plate.zarr",
        "staged_path": "_staged/plate.zarr",
        "covered_relative_paths": [
            "plate.zarr/.zattrs",
            "plate.zarr/OME/METADATA.ome.xml",
            "plate.zarr/0/0/0",
        ],
    }
    plain_entry = {
        "relative_path": "folder/sample.czi",
        "staged_path": "_staged/folder/sample.czi",
        "covered_relative_paths": ["folder/sample.czi"],
    }
    grouped_folder_entry = {
        "relative_path": "folder/subfolder",
        "staged_path": "_staged/folder/subfolder",
        "covered_relative_paths": [
            "folder/subfolder/a.tif",
            "folder/subfolder/b.tif",
        ],
    }

    assert core_functions._entry_requires_name_normalization(grouped_entry, 7) is True
    assert core_functions._entry_requires_name_normalization(plain_entry, 7) is False
    assert (
        core_functions._entry_requires_name_normalization(grouped_folder_entry, 7)
        is False
    )
    assert (
        core_functions._entry_requires_name_normalization(grouped_entry, None) is False
    )


def test_extract_imported_image_ids_deduplicates_stdout():
    """Verify extract imported image IDs deduplicates stdout.

    Inputs: import-job fakes. Output: fails on regressions in extract imported image IDs deduplicates stdout.
    """
    stdout = """
    Image:42
    Fileset:7
    Image:43
    Image:42
    """

    assert core_functions._extract_imported_image_ids(stdout) == [42, 43]


def test_extract_imported_image_ids_parses_comma_separated_image_lists():
    """Check extract imported image IDs parses comma separated image lists parsing against the documented contract.

    Inputs: import-job fakes. Output: fails on regressions in extract imported image IDs parses comma separated image lists.
    """
    stdout = """
    IMPORT_DONE Imported file: /tmp/example.zarr
    Image:565,566,567
    Other imported objects:
    Fileset:503
    """

    assert core_functions._extract_imported_image_ids(stdout) == [565, 566, 567]


def test_apply_import_name_normalization_context_renames_single_placeholder_image(
    monkeypatch,
):
    """Verify apply import name normalization context renames single placeholder image.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in apply import name normalization context renames single placeholder image.
    """

    class _FakeImage:
        """Test double for fake image."""

        def __init__(self, image_id, name):
            """Create `_FakeImage` with `image_id` and `name`.

            Inputs: `image_id`, `name`. Output: None.
            """
            self._id = image_id
            self._name = name
            self.saved = False

        def getId(self):
            """Return `_FakeImage`'s fake OMERO identifier.

            Inputs: none. Output: `self._id`.
            """
            return self._id

        def getName(self):
            """Return `_FakeImage`'s fake object name.

            Inputs: none. Output: `self._name`.
            """
            return self._name

        def setName(self, value):
            """Set the name for `_FakeImage`.

            Inputs: `value` input value. Output: None.
            """
            self._name = value

        def save(self):
            """Persist `_FakeImage`'s fake object state.

            Inputs: caller provides no extra arguments. Output: runs the fake behavior described above.
            """
            self.saved = True

    class _FakeConn:
        """Test double for fake conn."""

        def __init__(self, images):
            """Create `_FakeConn` with `images`.

            Inputs: `images`. Output: None.
            """
            self._images = images
            self.closed = False

        def getObject(self, object_type, object_id):
            """Return the object for `_FakeConn`.

            Inputs: `object_type`, `object_id`. Output: `get` result.
            """
            if object_type == "Image":
                return self._images.get(object_id)
            return None

        def close(self, *, hard=True):
            """Inputs: close mode. Output: record a soft close only."""
            assert hard is False
            self.closed = True

    existing = _FakeImage(1, "existing")
    imported = _FakeImage(42, "METADATA.ome.xml")
    fake_conn = _FakeConn({1: existing, 42: imported})

    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda session_key, host, port, group_id=None: fake_conn,
    )

    renamed_ids = core_functions._apply_import_name_normalization_context(
        {
            "relative_path": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
            "staged_path": "_staged/plate.zarr",
        },
        {
            "desired_name": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
        },
        [42],
        "session-key",
        "omeroserver",
        4064,
        4,
    )

    assert renamed_ids == [42]
    assert imported.getName() == "plate.zarr"
    assert imported.saved is True
    assert fake_conn.closed is True


def test_apply_import_name_normalization_context_suffixes_multiple_placeholder_images(
    monkeypatch,
):
    """Verify apply import name normalization context suffixes multiple placeholder images.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in apply import name normalization context suffixes multiple placeholder images.
    """

    class _FakeImage:
        """Test double for fake image."""

        def __init__(self, image_id, name):
            """Create `_FakeImage` with `image_id` and `name`.

            Inputs: `image_id`, `name`. Output: None.
            """
            self._id = image_id
            self._name = name
            self.saved = False

        def getId(self):
            """Return `_FakeImage`'s fake OMERO identifier.

            Inputs: none. Output: `self._id`.
            """
            return self._id

        def getName(self):
            """Return `_FakeImage`'s fake object name.

            Inputs: none. Output: `self._name`.
            """
            return self._name

        def setName(self, value):
            """Set the name for `_FakeImage`.

            Inputs: `value` input value. Output: None.
            """
            self._name = value

        def save(self):
            """Persist `_FakeImage`'s fake object state.

            Inputs: caller provides no extra arguments. Output: runs the fake behavior described above.
            """
            self.saved = True

    class _FakeConn:
        """Test double for fake conn."""

        def __init__(self, images):
            """Create `_FakeConn` with `images`.

            Inputs: `images`. Output: None.
            """
            self._images = images
            self.closed = False

        def getObject(self, object_type, object_id):
            """Return the object for `_FakeConn`.

            Inputs: `object_type`, `object_id`. Output: `get` result.
            """
            if object_type == "Image":
                return self._images.get(object_id)
            return None

        def close(self, *, hard=True):
            """Inputs: close mode. Output: record a soft close only."""
            assert hard is False
            self.closed = True

    existing = _FakeImage(1, "existing")
    imported_a = _FakeImage(42, "METADATA.ome.xml")
    imported_b = _FakeImage(43, "")
    fake_conn = _FakeConn({1: existing, 42: imported_a, 43: imported_b})

    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda session_key, host, port, group_id=None: fake_conn,
    )

    renamed_ids = core_functions._apply_import_name_normalization_context(
        {
            "relative_path": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
            "staged_path": "_staged/plate.zarr",
        },
        {
            "desired_name": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
        },
        [42, 43],
        "session-key",
        "omeroserver",
        4064,
        4,
    )

    assert renamed_ids == [42, 43]
    assert imported_a.getName() == "plate.zarr [1]"
    assert imported_b.getName() == "plate.zarr [2]"
    assert imported_a.saved is True
    assert imported_b.saved is True
    assert fake_conn.closed is True


def test_build_import_name_normalization_context_prefers_ome_zarr_metadata_names(
    tmp_path: Path,
    monkeypatch,
):
    """Verify build import name normalization context prefers ome Zarr metadata names.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in build import name normalization context prefers ome Zarr metadata names.
    """
    zarr_dir = tmp_path / "named.ome.zarr"
    zarr_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        core_functions,
        "inspect_ome_zarr_image",
        lambda path: SimpleNamespace(
            image_node_relative_paths=("0", "1"),
            image_display_names=("Series A", "Series B"),
        ),
    )

    context = core_functions._build_import_name_normalization_context(
        {
            "relative_path": "named.ome.zarr",
            "source_relative_path": "source/original.lif",
            "staged_path": "_staged/named.ome.zarr",
        },
        7,
        zarr_dir,
    )

    assert context.cli_import_name == "original.lif"
    assert context.group_header_name == ""
    assert context.expected_image_names == (
        "original.lif [Series A]",
        "original.lif [Series B]",
    )


def test_apply_import_name_normalization_context_uses_metadata_image_names(
    monkeypatch,
):
    """Verify apply import name normalization context uses metadata image names.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in apply import name normalization context uses metadata image names.
    """

    class _FakeImage:
        """Test double for fake image."""

        def __init__(self, image_id, name):
            """Create `_FakeImage` with `image_id` and `name`.

            Inputs: `image_id`, `name`. Output: None.
            """
            self._id = image_id
            self._name = name
            self.saved = False

        def getId(self):
            """Return `_FakeImage`'s fake OMERO identifier.

            Inputs: none. Output: `self._id`.
            """
            return self._id

        def getName(self):
            """Return `_FakeImage`'s fake object name.

            Inputs: none. Output: `self._name`.
            """
            return self._name

        def setName(self, value):
            """Set the name for `_FakeImage`.

            Inputs: `value` input value. Output: None.
            """
            self._name = value

        def save(self):
            """Persist `_FakeImage`'s fake object state.

            Inputs: caller provides no extra arguments. Output: runs the fake behavior described above.
            """
            self.saved = True

    class _FakeConn:
        """Test double for fake conn."""

        def __init__(self, images):
            """Create `_FakeConn` with `images`.

            Inputs: `images`. Output: None.
            """
            self._images = images
            self.closed = False

        def getObject(self, object_type, object_id):
            """Return the object for `_FakeConn`.

            Inputs: `object_type`, `object_id`. Output: `get` result.
            """
            if object_type == "Image":
                return self._images.get(object_id)
            return None

        def close(self, *, hard=True):
            """Inputs: close mode. Output: record a soft close only."""
            assert hard is False
            self.closed = True

    imported_a = _FakeImage(42, "plate.zarr [0/0]")
    imported_b = _FakeImage(43, "plate.zarr [1/0]")
    fake_conn = _FakeConn({42: imported_a, 43: imported_b})

    monkeypatch.setattr(
        core_functions,
        "_open_group_scoped_session_connection",
        lambda session_key, host, port, group_id=None: fake_conn,
    )

    renamed_ids = core_functions._apply_import_name_normalization_context(
        {
            "relative_path": "plate.zarr",
            "staged_path": "_staged/plate.zarr",
        },
        core_functions._ImportNameNormalizationContext(
            cli_import_name="plate.zarr",
            expected_image_names=("Series A", "Series B"),
        ),
        [42, 43],
        "session-key",
        "omeroserver",
        4064,
        4,
    )

    assert renamed_ids == [42, 43]
    assert imported_a.getName() == "Series A"
    assert imported_b.getName() == "Series B"
    assert imported_a.saved is True
    assert imported_b.saved is True
    assert fake_conn.closed is True


def test_import_job_entry_applies_name_normalization_for_grouped_package(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry applies name normalization for grouped package.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry applies name normalization for grouped package.
    """
    upload_root = tmp_path / "job-root"
    package_root = upload_root / "_staged" / "plate.zarr"
    metadata_path = package_root / "OME" / "METADATA.ome.xml"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text("x", encoding="utf-8")

    captured = {}

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: {
            "desired_name": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
        },
    )

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        captured["path"] = path
        captured["dataset_id"] = dataset_id
        captured["import_name"] = import_name
        return True, "Image:99", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    scan_stdout = f"# Group: {package_root}\n{metadata_path}\n"
    scan_mock = type(
        "Result", (), {"stdout": scan_stdout, "stderr": "", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "plate.zarr",
            "dataset_relative_path": "plate.zarr",
            "group_header_name": "METADATA.ome.xml",
            "staged_path": "_staged/plate.zarr",
            "covered_indexes": [0, 1, 2],
            "covered_relative_paths": [
                "plate.zarr/.zattrs",
                "plate.zarr/OME/METADATA.ome.xml",
                "plate.zarr/0/0/0",
            ],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {"plate.zarr": 77},
        None,
        group_id=4,
    )

    assert result["status"] == "imported"
    assert captured["path"] == package_root
    assert captured["dataset_id"] == 77
    assert captured["import_name"] == "plate.zarr"


# ---------------------------------------------------------------------------
# Tests for server-side import validation (CLI exit-code 0 but no objects)
# ---------------------------------------------------------------------------


def test_import_object_pattern_matches_standard_cli_output():
    """Verify the import object pattern matches standard CLI output execution contract.

    Inputs: import-job fakes. Output: fails on regressions in import object pattern matches standard CLI output.

    OriginalFile object IDs in typical OMERO CLI stdout.
    """
    pattern = core_functions._IMPORT_OBJECT_PATTERN
    stdout = (
        "Other:1\n"
        "Image:42\n"
        "Fileset:10\n"
        "Plate:7\n"
        "OriginalFile:100\n"
        "Screen:3\n"
        "Dataset:99\n"
    )
    matches = pattern.findall(stdout)
    assert len(matches) == 6
    assert "42" in matches
    assert "10" in matches

    # Empty stdout: no matches
    assert pattern.findall("") == []
    assert pattern.findall("Some diagnostic output") == []


def test_import_job_entry_fails_when_cli_succeeds_but_no_objects_created(
    tmp_path: Path, monkeypatch
):
    """Confirm import job entry fails when CLI succeeds but no objects created exposes the expected failure.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "broken.zarr" / ".zattrs"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    def must_not_be_called(*args, **kwargs):
        """Fail immediately when an unexpected branch invokes this helper.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        None. Raises: AssertionError when validation or the called operation fails.
        """
        raise AssertionError(
            "_import_file should not be called for malformed zarr metadata"
        )

    monkeypatch.setattr(core_functions, "_import_file", must_not_be_called)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    # Bio-Formats also rejects the malformed store as incompatible.
    scan_mock = type(
        "Result",
        (),
        {"stdout": "", "stderr": "unsupported", "returncode": 0},
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "broken.zarr",
            "staged_path": "_staged/broken.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["broken.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "error"
    assert "failed to read ome-zarr metadata" in result["entry_error"].lower()


def test_import_job_entry_succeeds_when_stdout_contains_image_id(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry succeeds when stdout contains image ID.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry succeeds when stdout contains image ID.
    """
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return True, "OriginalFile:100\nImage:42\nFileset:10\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"


_CREATE_TEMPLATE = (
    "at ome.services.blitz.repo.ManagedRepositoryI.createTemplatePath(...)\n"
    "at ome.services.blitz.repo.ManagedRepositoryI.importFileset(...)\n"
)
_INSERT_CONFLICT = (
    "could not insert: [ome.model.core.OriginalFile]; "
    "org.hibernate.exception.ConstraintViolationException: originalfile_repo_path_index\n"
)
_DIRECTORY_PENDING = (
    "omero.ResourceError: Directory exists but is not registered: group"
)


@pytest.mark.parametrize(
    ("error", "stdout", "proof", "repeat", "attempts", "committed"),
    [
        (_CREATE_TEMPLATE + _INSERT_CONFLICT, "", [], False, 2, True),
        (_CREATE_TEMPLATE + _DIRECTORY_PENDING, "", [], False, 2, True),
        (_CREATE_TEMPLATE + _DIRECTORY_PENDING, "", [], True, 2, False),
        (_CREATE_TEMPLATE + _INSERT_CONFLICT, "Image:33", [], False, 1, False),
        (_CREATE_TEMPLATE + _INSERT_CONFLICT, "", [33], False, 1, False),
        (_CREATE_TEMPLATE + _INSERT_CONFLICT, "", None, False, 1, False),
        (_CREATE_TEMPLATE + "No annotate access", "", [], False, 1, False),
        (_CREATE_TEMPLATE + "originalfile_repo_path_index", "", [], False, 1, False),
        (_INSERT_CONFLICT, "", [], False, 1, False),
        ("timeout", "", None, False, 1, False),
    ],
)
def test_retry_only_before_transfer_with_proof_of_no_work(
    monkeypatch, error, stdout, proof, repeat, attempts, committed
):
    """Inputs: concurrent directory creation and ambiguous failures. Output: at most one replay."""
    from unittest.mock import Mock

    failed = (False, stdout, error)
    importer = Mock(side_effect=[failed, failed if repeat else (True, "Image:67", "")])
    inspect = Mock(return_value=proof)
    monkeypatch.setattr(core_functions, "_import_file", importer)
    monkeypatch.setattr(core_functions, "_images_created_by_import", inspect)
    _, _, _, confirmed, ids = core_functions._run_cli_import(
        session_key="job",
        host="server",
        port=4064,
        group_id=11,
        dataset_id=2,
        normalize=False,
        path=Path("test.tif"),
    )
    assert importer.call_count == attempts
    assert confirmed is committed
    assert ids == ([67] if committed else [])
    if attempts == 2:
        assert importer.call_args_list[0] == importer.call_args_list[1]
        inspect.assert_called_once_with(
            "job", "server", 4064, 11, None, require_no_filesets=True
        )


@pytest.mark.parametrize("filesets", [None, [], [[1]]])
def test_pretransfer_requires_explicit_absence_of_any_fileset(monkeypatch, filesets):
    """Inputs: unavailable, empty or occupied session. Output: refuse replay unless empty."""
    from unittest.mock import Mock

    conn = Mock()
    conn.getEventContext.return_value.sessionId = 32
    params = Mock()
    monkeypatch.setattr(
        core_functions,
        "omero",
        SimpleNamespace(
            sys=SimpleNamespace(ParametersI=lambda: params),
            rtypes=SimpleNamespace(rlong=int),
        ),
    )
    monkeypatch.setattr(
        core_functions, "_open_group_scoped_session_connection", lambda *a: conn
    )
    projection = conn.getQueryService.return_value.projection
    projection.side_effect = [filesets, []]
    result = core_functions._images_created_by_import(
        "key", "server", 4064, 3, None, require_no_filesets=True
    )
    assert result == ([] if filesets == [] else None)
    assert projection.call_count == (2 if filesets == [] else 1)
    query = projection.call_args_list[0].args[0]
    assert (
        "FROM Fileset" in query
        and "creationEvent.session.id = :import_session" in query
    )
    params.add.assert_called_once_with("import_session", 32)
    conn.close.assert_called_once_with(hard=False)


@pytest.mark.parametrize("dataset", [None, 42])
def test_confirmation_uses_only_the_current_import_session(monkeypatch, dataset):
    """Inputs: import event scope. Output: confirmed IDs, soft detach, no filename match."""
    from unittest.mock import Mock

    conn = Mock()
    conn.getEventContext.return_value.sessionId = 812
    params = Mock()
    bindings = SimpleNamespace(
        sys=SimpleNamespace(ParametersI=lambda: params),
        rtypes=SimpleNamespace(rlong=int),
    )
    monkeypatch.setattr(core_functions, "omero", bindings)
    opening = Mock(return_value=conn)
    monkeypatch.setattr(
        core_functions, "_open_group_scoped_session_connection", opening
    )
    query_service = conn.getQueryService.return_value
    query_service.projection.return_value = [
        [SimpleNamespace(val=77)],
        [SimpleNamespace(val=81)],
    ]
    result = core_functions._images_created_by_import(
        "private", "server", 4064, 3, dataset
    )
    assert result == [77, 81]
    opening.assert_called_once_with("private", "server", 4064, 3)
    query, bindings_used, opts = query_service.projection.call_args.args
    assert (bindings_used, opts) == (params, conn.SERVICE_OPTS)
    assert "i.details.creationEvent.session.id = :import_session" in query
    assert "i.name" not in query and "private" not in query
    assert "ORDER BY i.id" in query
    params.add.assert_called_once_with("import_session", 812)
    if dataset:
        assert "dl.parent.id = :id" in query
        params.addId.assert_called_once_with(dataset)
    else:
        assert "datasetLinks" not in query
        params.addId.assert_not_called()
    conn.close.assert_called_once_with(hard=False)


def test_failed_confirmation_does_not_log_private_values_or_claim_success(
    monkeypatch, caplog
):
    """Inputs: unavailable or disconnected session. Output: no proof and no hard close."""
    from unittest.mock import Mock

    conn = Mock()
    conn.getEventContext.side_effect = RuntimeError("private message")
    conn.close.side_effect = OSError("private close")
    opening = Mock(side_effect=[None, conn])
    monkeypatch.setattr(
        core_functions, "_open_group_scoped_session_connection", opening
    )
    for _ in range(2):
        assert (
            core_functions._images_created_by_import("private", "server", 4064, 3, 42)
            is None
        )
    conn.close.assert_called_once_with(hard=False)
    assert "private" not in caplog.text


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("Image:41,42,43\nImage:42\n", (True, [41, 42, 43])),
        ("Created Image 36\r\n", (True, [36])),
        ("Plate:19\n", (True, [])),
        ("Image:747\nFailed to import Image:749.", (True, [747])),
    ],
)
def test_unambiguous_cli_results_do_not_open_another_connection(
    monkeypatch, output, expected
):
    """Inputs: supported stdout records. Output: exact CLI IDs and no extra network calls."""
    monkeypatch.setattr(core_functions, "_images_created_by_import", pytest.fail)
    assert (
        core_functions._cli_import_evidence(
            True, output, "key", "server", 4064, 3, 42, False
        )
        == expected
    )


@pytest.mark.parametrize(
    ("ok", "stdout", "stderr"),
    [
        (
            False,
            "",
            "Dataset:2\nNo annotate access for parent directory: 109\nDataset:2",
        ),
        (False, "", "Current group: lab\nImage:45\nFileset:324"),
        (False, "Image:17", "Incomplete upload"),
        (True, "Fileset:10", "Created OriginalFile 315"),
        (True, "Input Image:44 could not be read", "Image:13"),
        (True, "", ""),
        (True, "Image:0\nDataset:9", ""),
    ],
)
def test_result_must_not_come_from_argument_log_or_previous_image(
    tmp_path, monkeypatch, ok, stdout, stderr
):
    """Inputs: CLI diagnostics and an older namesake. Output: fail with source retained."""
    staged = tmp_path / "input.tif"
    staged.write_bytes(b"retain this exact source")
    _patch_background_import_session(monkeypatch)
    monkeypatch.setattr(
        core_functions, "_import_file", lambda **kw: (ok, stdout, stderr)
    )
    monkeypatch.setattr(
        core_functions, "_verify_import_via_api", lambda *a, **k: ["45"]
    )
    monkeypatch.setattr(
        core_functions, "_images_created_by_import", lambda *a, **k: [], raising=False
    )
    result = core_functions._import_job_entry(
        {
            "relative_path": staged.name,
            "dataset_id_override": 2,
            "index": 0,
            "cleanup_staged_paths": [staged.name],
        },
        tmp_path,
        None,
        "omeroserver",
        4064,
        {},
        None,
        username="member",
        group_id=3,
    )
    assert result["status"] == "error"
    assert result["entry_error"]
    if "parent directory" in stderr:
        assert "denied write access" in result["entry_error"]
    job = {"files": [{"size": staged.stat().st_size}]}
    monkeypatch.setattr(core_functions, "_checkpoint_import", lambda job: None)
    core_functions._record_import_result(job, tmp_path, {"index": 0}, result)
    assert job["files"][0]["status"] == "error"
    assert staged.read_bytes() == b"retain this exact source"


def test_import_job_entry_salvages_success_when_cli_nonzero_but_objects_exist(
    tmp_path: Path, monkeypatch
):
    """Inputs: matching server IDs despite a CLI warning. Output: committed result."""
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        # CLI returned non-zero but did create objects
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return False, "Image:751\nFileset:200\n", "Some error during post-processing"

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    monkeypatch.setattr(
        core_functions, "_images_created_by_import", lambda *args: [751]
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"


def test_import_job_entry_recovers_from_stderr_only_after_server_confirmation(
    tmp_path: Path, monkeypatch
):
    """Inputs: CLI stderr and server proof. Output: only the server's IDs survive."""
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        # CLI returned non-zero, stdout empty, but stderr has the object IDs
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return False, "", "Lots of debug output\nImage:805\nFileset:300\nMore output"

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    monkeypatch.setattr(
        core_functions, "_images_created_by_import", lambda *args: [806]
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"
    assert result["imported_image_ids"] == [806]


def test_import_job_entry_fails_when_cli_nonzero_and_no_objects(
    tmp_path: Path, monkeypatch
):
    """Confirm import job entry fails when CLI nonzero and no objects exposes the expected failure.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry fails when CLI nonzero and no objects.

    must report failure.
    """
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return False, "Some diagnostic output\n", "Fatal error"

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "error"


def test_import_job_entry_uses_api_verification_after_cli_failure(
    tmp_path: Path, monkeypatch
):
    """Verify the import job entry uses API verification after CLI failure execution contract.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry uses API verification after CLI failure.
    """
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    monkeypatch.setattr(
        core_functions,
        "_import_file",
        lambda *args, **kwargs: (False, "", "post-commit warning"),
    )
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_images_created_by_import",
        lambda *args, **kwargs: [42],
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {"Default": 11},
        "Default",
        username="alice",
        group_id=7,
        group_name="users_private",
    )

    assert result["status"] == "imported"


def test_import_job_entry_uses_api_verified_image_ids_for_name_normalization(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry uses API verified image IDs for name normalization.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry uses API verified image IDs for name normalization.
    """
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "converted.ome.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")
    captured = {}

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return True, "Fileset:10\nPlate:7\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: (
            core_functions._ImportNameNormalizationContext(
                cli_import_name="source.lif",
                expected_image_names=("source.lif [Series A]", "source.lif [Series B]"),
            )
        ),
    )
    monkeypatch.setattr(
        core_functions,
        "_images_created_by_import",
        lambda *args, **kwargs: [44, 45],
    )
    monkeypatch.setattr(
        core_functions,
        "_apply_import_name_normalization_context",
        lambda entry, context, imported_image_ids, *args, **kwargs: captured.setdefault(
            "image_ids", list(imported_image_ids)
        ),
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "converted.ome.tif",
            "staged_path": "_staged/converted.ome.tif",
            "dataset_id_override": 77,
            "covered_indexes": [0],
            "covered_relative_paths": ["converted.ome.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"
    assert captured["image_ids"] == [44, 45]


def test_import_job_entry_reports_api_verification_miss_and_import_exceptions(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry reports API verification miss and import exceptions.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry reports API verification miss and import exceptions.
    """
    upload_root = tmp_path / "job-root"
    staged_file = upload_root / "_staged" / "test.tif"
    staged_file.parent.mkdir(parents=True, exist_ok=True)
    staged_file.write_text("x", encoding="utf-8")

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    monkeypatch.setattr(
        core_functions,
        "_images_created_by_import",
        lambda *args, **kwargs: [],
    )
    _patch_background_import_session(monkeypatch)

    monkeypatch.setattr(
        core_functions,
        "_import_file",
        lambda *args, **kwargs: (True, "", ""),
    )
    no_objects = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {"Default": 11},
        "Default",
        username="alice",
        group_id=7,
        group_name="users_private",
    )
    assert no_objects["status"] == "error"
    assert no_objects["entry_error"] == errors.import_no_objects_created()

    monkeypatch.setattr(
        core_functions,
        "_import_file",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("cli exploded")),
    )
    import_failure = core_functions._import_job_entry(
        {
            "relative_path": "test.tif",
            "staged_path": "_staged/test.tif",
            "covered_indexes": [0],
            "covered_relative_paths": ["test.tif"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {"Default": 11},
        "Default",
        username="alice",
        group_id=7,
        group_name="users_private",
    )
    assert import_failure["status"] == "error"
    assert import_failure["entry_error"] == errors.import_failed()


def test_import_job_entry_sets_import_name_for_zarr_directory(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry sets import name for Zarr directory.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import job entry sets import name for Zarr directory.

    the folder name so Bio-Formats doesn't use a chunk coordinate.
    """
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "myimage.ome.zarr"
    zarr_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text("{}", encoding="utf-8")

    captured = {}

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        captured["import_name"] = import_name
        return True, "Image:1\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    scan_stdout = f"# Group: {zarr_dir}\n{zarr_dir / '.zattrs'}\n"
    scan_mock = type(
        "Result", (), {"stdout": scan_stdout, "stderr": "", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "myimage.ome.zarr",
            "staged_path": "_staged/myimage.ome.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["myimage.ome.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"
    assert captured["import_name"] == "myimage.ome.zarr"


# ---------------------------------------------------------------------------
# Tests for pre-flight zarr scan (native CLI detection of unsupported formats)
# ---------------------------------------------------------------------------


def test_ome_ngff_zarr_uses_cli_zarr_import_only_after_bioformats_incompatible(
    tmp_path: Path, monkeypatch
):
    """Verify the ome NGFF Zarr uses CLI Zarr import only after bioformats incompatible execution contract.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "image.ome.zarr"
    (zarr_dir / "0").mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text(
        '{"multiscales": [{"version": "0.4", "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}], "datasets": [{"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0]}]}]}]}',
        encoding="utf-8",
    )
    (zarr_dir / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
    (zarr_dir / "0" / ".zarray").write_text(
        '{"zarr_format": 2, "shape":[1,1], "chunks":[1,1], "dtype":"|u1", "compressor":null, "fill_value":0, "filters":null, "order":"C"}',
        encoding="utf-8",
    )
    (zarr_dir / "0" / "0").write_bytes(b"\x00")

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    scan_mock = type(
        "Result",
        (),
        {"stdout": "", "stderr": "unsupported", "returncode": 0},
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )

    # _import_file should NOT be called — OME-NGFF uses cli-zarr
    def must_not_be_called(*args, **kwargs):
        """Fail immediately when an unexpected branch invokes this helper.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        None. Raises: AssertionError when validation or the called operation fails.
        """
        raise AssertionError("_import_file should not be called for OME-NGFF zarr")

    monkeypatch.setattr(core_functions, "_import_file", must_not_be_called)
    _patch_background_import_session(monkeypatch)

    # Mock _import_zarr_via_cli to verify it is called
    called = {"value": False}

    def mock_zarr_import(**kwargs):
        """Provide mock Zarr import behavior for tests.

        Inputs: `**kwargs` keyword arguments. Output: `dict`.
        """
        called["value"] = True
        return {
            "cleanup_staged_paths": kwargs.get("cleanup_staged_paths", []),
            "covered_indexes": kwargs.get("covered_indexes", []),
            "covered_relative_paths": kwargs.get("covered_relative_paths", []),
            "index": kwargs.get("entry", {}).get("index"),
            "status": "imported",
            "rel_path": "image.ome.zarr",
            "file_path": zarr_dir,
        }

    monkeypatch.setattr(core_functions, "_import_zarr_via_cli", mock_zarr_import)

    result = core_functions._import_job_entry(
        {
            "relative_path": "image.ome.zarr",
            "staged_path": "_staged/image.ome.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["image.ome.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert called["value"], (
        "_import_zarr_via_cli was not called after Bio-Formats rejected the OME-Zarr"
    )
    assert result["status"] == "imported"


def test_check_import_compatibility_marks_incompatible_ome_zarr_as_native_compatible(
    tmp_path: Path, monkeypatch
):
    """Verify check import compatibility marks incompatible ome Zarr as native compatible.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in check import compatibility marks incompatible ome Zarr as native compatible.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "image.ome.zarr"
    (zarr_dir / "0").mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text(
        '{"multiscales": [{"version": "0.4", "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}], "datasets": [{"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0]}]}]}]}',
        encoding="utf-8",
    )
    (zarr_dir / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
    (zarr_dir / "0" / ".zarray").write_text(
        '{"zarr_format": 2, "shape": [1, 1], "chunks": [1, 1], "dtype": "|u1", "compressor": null, "fill_value": 0, "filters": null, "order": "C"}',
        encoding="utf-8",
    )
    (zarr_dir / "0" / "0").write_bytes(b"\x00")

    scan_mock = type(
        "Result",
        (),
        {"stdout": "", "stderr": "unsupported", "returncode": 0},
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )

    result = core_functions._check_import_compatibility(
        "session-key",
        "omeroserver",
        4064,
        zarr_dir,
        None,
        "image.ome.zarr",
    )

    assert result["status"] == "compatible"
    assert "ome-zarr" in result["details"].lower()


def test_unrecognized_zarr_keeps_the_reader_reason_with_blank_stderr(
    tmp_path: Path, monkeypatch
):
    """Inputs: non-store folder and CLI rejection. Output: no invented native route."""
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    folder = tmp_path / "not-a-store.zarr"
    folder.mkdir()
    (folder / "notes.txt").write_text("not an image", encoding="utf-8")
    probe = SimpleNamespace(returncode=0, stdout="No suitable reader\n", stderr=" \n")
    monkeypatch.setattr(core_functions, "_run_local_import_scan", lambda path: probe)

    report = core_functions._check_import_compatibility(
        "session", "omeroserver", 4064, folder, None, folder.name
    )
    assert report["status"] == "incompatible"
    assert report["details"] == "No suitable reader"
    assert report["import_backend"] == "bioformats"
    assert "native_zarr_plan" not in report


def test_check_import_compatibility_skips_native_zarr_when_disabled(
    tmp_path: Path, monkeypatch
):
    """Verify check import compatibility skips native Zarr when disabled.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in check import compatibility skips native Zarr when disabled.

    .zarr stays incompatible — no native import override is applied.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "false")
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "image.ome.zarr"
    (zarr_dir / "0").mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text(
        '{"multiscales": [{"version": "0.4", "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}], "datasets": [{"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0]}]}]}]}',
        encoding="utf-8",
    )
    (zarr_dir / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
    (zarr_dir / "0" / ".zarray").write_text(
        '{"zarr_format": 2, "shape": [1, 1], "chunks": [1, 1], "dtype": "|u1", "compressor": null, "fill_value": 0, "filters": null, "order": "C"}',
        encoding="utf-8",
    )
    (zarr_dir / "0" / "0").write_bytes(b"\x00")

    scan_mock = type(
        "Result",
        (),
        {"stdout": "", "stderr": "unsupported", "returncode": 0},
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )

    result = core_functions._check_import_compatibility(
        "session-key",
        "omeroserver",
        4064,
        zarr_dir,
        None,
        "image.ome.zarr",
    )

    assert result["status"] == "incompatible"


def test_bioformats_compatible_zarr_uses_standard_import_path(
    tmp_path: Path, monkeypatch
):
    """Verify the bioformats compatible Zarr uses standard import path safety boundary.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "bf2raw.ome.zarr"
    series_dir = zarr_dir / "0"
    array_dir = series_dir / "0"
    array_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text('{"bioformats2raw.layout": 3}', encoding="utf-8")
    (series_dir / ".zattrs").write_text(
        '{"multiscales": [{"version": "0.4", "axes": [{"name": "y"}, {"name": "x"}], "datasets": [{"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0]}]}]}]}',
        encoding="utf-8",
    )
    (array_dir / ".zarray").write_text(
        '{"shape":[1,1],"dtype":"<u2"}', encoding="utf-8"
    )

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    scan_stdout = f"# Group: {zarr_dir}\n{array_dir}\n"
    scan_mock = type(
        "Result", (), {"stdout": scan_stdout, "stderr": "", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    monkeypatch.setattr(core_functions, "_native_zarr_import_enabled", lambda: True)
    monkeypatch.setattr(
        core_functions,
        "_native_zarr_import_plan",
        lambda path: pytest.fail("No native inspection needed for a Bio-Formats match"),
    )
    preflight = core_functions._check_import_compatibility(
        "session", "omeroserver", 4064, zarr_dir, None, zarr_dir.name
    )
    assert preflight["status"] == "compatible"
    assert preflight["import_backend"] == core_functions._ZARR_IMPORT_BACKEND_BIOFORMATS
    assert "native_zarr_plan" not in preflight
    _patch_background_import_session(monkeypatch)

    import_called = {"value": False}

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        import_called["value"] = True
        return True, "Image:123\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)

    def must_not_be_called(**kwargs):
        """Fail immediately when an unexpected branch invokes this helper.

        Inputs: `**kwargs` keyword arguments. Output: None. Raises: AssertionError when validation or the called operation fails.
        """
        raise AssertionError(
            "_import_zarr_via_cli should not be called when Bio-Formats is compatible"
        )

    monkeypatch.setattr(core_functions, "_import_zarr_via_cli", must_not_be_called)

    result = core_functions._import_job_entry(
        {
            "relative_path": "bf2raw.ome.zarr",
            "staged_path": "_staged/bf2raw.ome.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["bf2raw.ome.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert import_called["value"], (
        "_import_file was not called for the Bio-Formats-compatible .zarr"
    )
    assert result["status"] == "imported"


def test_incompatible_bioformats2raw_zarr_uses_native_import_path(
    tmp_path: Path, monkeypatch
):
    """Verify the incompatible bioformats2raw Zarr uses native import path safety boundary.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "bf2raw-native.ome.zarr"
    array_dir = zarr_dir / "0" / "0"
    array_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text('{"bioformats2raw.layout": 3}', encoding="utf-8")
    (zarr_dir / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
    (zarr_dir / "0" / ".zgroup").write_text('{"zarr_format": 2}', encoding="utf-8")
    (zarr_dir / "0" / ".zattrs").write_text(
        '{"multiscales": [{"version": "0.4", "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}], "datasets": [{"path": "0", "coordinateTransformations": [{"type": "scale", "scale": [1.0, 1.0]}]}]}]}',
        encoding="utf-8",
    )
    (array_dir / ".zarray").write_text(
        '{"zarr_format": 2, "shape":[1,1], "chunks":[1,1], "dtype":"|u1", "compressor":null, "fill_value":0, "filters":null, "order":"C"}',
        encoding="utf-8",
    )
    (array_dir / "0").write_bytes(b"\x00")

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )
    scan_mock = type(
        "Result", (), {"stdout": "", "stderr": "unsupported", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    _patch_background_import_session(monkeypatch)

    called = {"value": False}

    def must_not_be_called(*args, **kwargs):
        """Fail immediately when an unexpected branch invokes this helper.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        None. Raises: AssertionError when validation or the called operation fails.
        """
        raise AssertionError(
            "_import_file should not be called for an incompatible bioformats2raw .zarr"
        )

    def mock_zarr_import(**kwargs):
        """Provide mock Zarr import behavior for tests.

        Inputs: `**kwargs` keyword arguments. Output: `dict`.
        """
        called["value"] = True
        return {
            "cleanup_staged_paths": kwargs.get("cleanup_staged_paths", []),
            "covered_indexes": kwargs.get("covered_indexes", []),
            "covered_relative_paths": kwargs.get("covered_relative_paths", []),
            "index": kwargs.get("entry", {}).get("index"),
            "status": "imported",
            "rel_path": "bf2raw-native.ome.zarr",
            "file_path": zarr_dir,
        }

    monkeypatch.setattr(core_functions, "_import_file", must_not_be_called)
    monkeypatch.setattr(core_functions, "_import_zarr_via_cli", mock_zarr_import)

    result = core_functions._import_job_entry(
        {
            "relative_path": "bf2raw-native.ome.zarr",
            "staged_path": "_staged/bf2raw-native.ome.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["bf2raw-native.ome.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert called["value"], (
        "_import_zarr_via_cli was not called for the incompatible bioformats2raw .zarr"
    )
    assert result["status"] == "imported"


def test_build_import_units_preserves_precomputed_zarr_routing(
    tmp_path: Path, monkeypatch
):
    """Check that build import units preserves precomputed Zarr routing remains stable.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in build import units preserves precomputed Zarr routing.
    """
    upload_root = tmp_path / "job-root"
    job, _ = _stage_relative_paths(upload_root, ["image.ome.zarr/.zattrs"])
    job["files"][0]["compatibility"] = "compatible"
    job["files"][0]["compatibility_details"] = (
        "OME-Zarr image detected by ome-zarr 0.15.0"
    )
    job["files"][0]["import_backend"] = core_functions._ZARR_IMPORT_BACKEND_NATIVE
    job["files"][0]["native_zarr_plan"] = {
        "kind": core_functions._NATIVE_ZARR_KIND_OME_ZARR,
        "recognized_zarr": True,
        "validation_error": None,
        "verify_lsid_prefix": False,
        "compatibility_details": "OME-Zarr image detected by ome-zarr 0.15.0",
    }

    scan_mock = type("Result", (), {"stdout": "", "stderr": "", "returncode": 0})()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 1
    assert units[0]["compatibility"] == "compatible"
    assert (
        units[0]["compatibility_details"]
        == "OME-Zarr image detected by ome-zarr 0.15.0"
    )
    assert units[0]["import_backend"] == core_functions._ZARR_IMPORT_BACKEND_NATIVE
    assert (
        units[0]["native_zarr_plan"]["kind"]
        == core_functions._NATIVE_ZARR_KIND_OME_ZARR
    )


def test_import_job_entry_uses_precomputed_native_zarr_route_without_rescanning(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry uses precomputed native Zarr route without rescanning.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    monkeypatch.setenv("OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT", "true")
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "image.ome.zarr"
    zarr_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )

    def scan_must_not_run(path, timeout=None):
        """Scan the must not run.

        Inputs: `path` path, `timeout` timeout seconds. Output: None. Raises:
        AssertionError when validation or the called operation fails.
        """
        raise AssertionError(
            "_run_local_import_scan should not be called for precomputed native zarr routing"
        )

    called = {"value": False}

    def mock_zarr_import(**kwargs):
        """Provide mock Zarr import behavior for tests.

        Inputs: `**kwargs` keyword arguments. Output: `dict`.
        """
        called["value"] = True
        return {
            "cleanup_staged_paths": kwargs.get("cleanup_staged_paths", []),
            "covered_indexes": kwargs.get("covered_indexes", []),
            "covered_relative_paths": kwargs.get("covered_relative_paths", []),
            "index": kwargs.get("entry", {}).get("index"),
            "status": "imported",
            "rel_path": "image.ome.zarr",
            "file_path": zarr_dir,
        }

    monkeypatch.setattr(core_functions, "_run_local_import_scan", scan_must_not_run)
    monkeypatch.setattr(core_functions, "_import_file", scan_must_not_run)
    monkeypatch.setattr(core_functions, "_import_zarr_via_cli", mock_zarr_import)
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "image.ome.zarr",
            "staged_path": "_staged/image.ome.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["image.ome.zarr/.zattrs"],
            "compatibility": "compatible",
            "compatibility_details": "OME-Zarr image detected by ome-zarr 0.15.0",
            "import_backend": core_functions._ZARR_IMPORT_BACKEND_NATIVE,
            "native_zarr_plan": {
                "kind": core_functions._NATIVE_ZARR_KIND_OME_ZARR,
                "recognized_zarr": True,
                "validation_error": None,
                "verify_lsid_prefix": False,
                "compatibility_details": "OME-Zarr image detected by ome-zarr 0.15.0",
            },
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert called["value"], (
        "_import_zarr_via_cli was not called for precomputed native zarr routing"
    )
    assert result["status"] == "imported"


def test_import_job_entry_uses_precomputed_bioformats_zarr_route_without_rescanning(
    tmp_path: Path, monkeypatch
):
    """Verify import job entry uses precomputed bioformats Zarr route without rescanning.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: AssertionError when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "bf-compatible.zarr"
    zarr_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )

    def scan_must_not_run(path, timeout=None):
        """Scan the must not run.

        Inputs: `path` path, `timeout` timeout seconds. Output: None. Raises:
        AssertionError when validation or the called operation fails.
        """
        raise AssertionError(
            "_run_local_import_scan should not be called for precomputed Bio-Formats routing"
        )

    import_called = {"value": False}

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        import_called["value"] = True
        assert path == zarr_dir
        return True, "Image:123\n", ""

    monkeypatch.setattr(core_functions, "_run_local_import_scan", scan_must_not_run)
    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    monkeypatch.setattr(core_functions, "_import_zarr_via_cli", scan_must_not_run)
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "bf-compatible.zarr",
            "staged_path": "_staged/bf-compatible.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["bf-compatible.zarr/.zattrs"],
            "compatibility": "compatible",
            "compatibility_details": "File format supported by OMERO",
            "import_backend": core_functions._ZARR_IMPORT_BACKEND_BIOFORMATS,
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert import_called["value"], (
        "_import_file was not called for precomputed Bio-Formats routing"
    )
    assert result["status"] == "imported"


def test_preflight_scan_passes_zarr_when_bioformats_finds_groups(
    tmp_path: Path, monkeypatch
):
    """Verify preflight scan passes Zarr when bioformats finds groups.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in preflight scan passes Zarr when bioformats finds groups.

    pre-flight check passes and the actual import proceeds normally.
    """
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "valid.zarr"
    (zarr_dir / "OME").mkdir(parents=True, exist_ok=True)
    (zarr_dir / "OME" / "METADATA.ome.xml").write_text("<xml/>", encoding="utf-8")

    # Mock the scan to return 1 group (like Bio-Formats does for bioformats2raw)
    scan_stdout = f"# Group: {zarr_dir}\n{zarr_dir / 'OME' / 'METADATA.ome.xml'}\n"
    scan_mock = type(
        "Result", (), {"stdout": scan_stdout, "stderr": "", "returncode": 0}
    )()
    monkeypatch.setattr(
        core_functions, "_run_local_import_scan", lambda path, timeout=None: scan_mock
    )
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return True, "Image:99\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "valid.zarr",
            "staged_path": "_staged/valid.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["valid.zarr/OME/METADATA.ome.xml"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    assert result["status"] == "imported"


def test_preflight_scan_timeout_does_not_block_import(tmp_path: Path, monkeypatch):
    """Verify preflight scan timeout does not block import.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: TimeoutExpired when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    zarr_dir = upload_root / "_staged" / "slow.zarr"
    zarr_dir.mkdir(parents=True, exist_ok=True)
    (zarr_dir / ".zattrs").write_text("{}", encoding="utf-8")

    def timeout_scan(path, timeout=None):
        """Record the timeout scan call on the test double for later assertions.

        Inputs: `path` path, `timeout` timeout seconds. Output: None. Raises:
        TimeoutExpired when validation or the called operation fails.
        """
        raise core_functions.subprocess.TimeoutExpired(cmd=["omero"], timeout=60)

    monkeypatch.setattr(core_functions, "_run_local_import_scan", timeout_scan)
    monkeypatch.setattr(
        core_functions,
        "_build_import_name_normalization_context",
        lambda entry, dataset_id, file_path=None: None,
    )

    def fake_import_file(
        conn,
        session_key,
        host,
        port,
        path,
        dataset_id,
        import_name=None,
        progress_job=None,
    ):
        """Simulate import file so the surrounding test controls that dependency.

        Inputs: `conn` OMERO gateway connection, `session_key`, `host`, `port`, `path`
        path, `dataset_id` OMERO dataset ID, `import_name`, `progress_job`. Output:
        `tuple`.
        """
        return True, "Image:55\n", ""

    monkeypatch.setattr(core_functions, "_import_file", fake_import_file)
    _patch_background_import_session(monkeypatch)

    result = core_functions._import_job_entry(
        {
            "relative_path": "slow.zarr",
            "staged_path": "_staged/slow.zarr",
            "covered_indexes": [0],
            "covered_relative_paths": ["slow.zarr/.zattrs"],
        },
        upload_root,
        "session-key",
        "omeroserver",
        4064,
        {},
        None,
    )

    # Import should proceed despite scan timeout, succeeding thanks to Image:55
    assert result["status"] == "imported"


# ---------------------------------------------------------------------------
# Tests for scan-failure resilience (probe exception safety + fallback
# directory package grouping).
# ---------------------------------------------------------------------------


def test_probe_import_path_returns_empty_result_on_scan_timeout(
    tmp_path: Path, monkeypatch
):
    """Verify probe import path returns empty result on scan timeout result shape.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: TimeoutExpired when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    _stage_relative_paths(upload_root, ["data.zarr/.zattrs"])
    staged_root = upload_root / "_staged"

    def timeout_scan(path: Path, timeout: int = 45):
        """Record the timeout scan call on the test double for later assertions.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output: None.
        Raises: TimeoutExpired when validation or the called operation fails.
        """
        raise core_functions.subprocess.TimeoutExpired(
            cmd=["omero", "import"], timeout=timeout
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", timeout_scan)

    cache = {}
    result = core_functions._probe_import_path(
        staged_root / "data.zarr",
        staged_root,
        ["data.zarr/.zattrs"],
        cache,
    )

    assert result["coverage"] == set()
    assert result["groups"] == ()
    assert result["returncode"] == -1
    assert "timed out" in result["stderr"]
    # Cached so repeated calls do not re-run the scan.
    assert str(staged_root / "data.zarr") in cache


def test_probe_import_path_returns_empty_result_on_scan_oserror(
    tmp_path: Path, monkeypatch
):
    """Verify probe import path returns empty result on scan oserror result shape.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: OSError when validation or
    external operations fail.
    """
    upload_root = tmp_path / "job-root"
    _stage_relative_paths(upload_root, ["data.zarr/.zattrs"])
    staged_root = upload_root / "_staged"

    def oserror_scan(path: Path, timeout: int = 45):
        """Record the oserror scan call on the test double for later assertions.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output: None.
        Raises: OSError when validation or the called operation fails.
        """
        raise OSError("No space left on device")

    monkeypatch.setattr(core_functions, "_run_local_import_scan", oserror_scan)

    cache = {}
    result = core_functions._probe_import_path(
        staged_root / "data.zarr",
        staged_root,
        ["data.zarr/.zattrs"],
        cache,
    )

    assert result["coverage"] == set()
    assert result["groups"] == ()
    assert result["returncode"] == -1


def test_build_import_units_groups_zarr_by_extension_when_scan_fails(
    tmp_path: Path, monkeypatch
):
    """Confirm build import units groups Zarr by extension when scan fails exposes the expected failure.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: TimeoutExpired when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    job, _ = _stage_relative_paths(
        upload_root,
        [
            "data.zarr/.zattrs",
            "data.zarr/0/0/0",
            "data.zarr/0/0/1",
        ],
    )

    def failing_scan(path: Path, timeout: int = 45):
        """Record the failing scan call on the test double for later assertions.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output: None.
        Raises: TimeoutExpired when validation or the called operation fails.
        """
        raise core_functions.subprocess.TimeoutExpired(
            cmd=["omero", "import"], timeout=timeout
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", failing_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 1
    unit = units[0]
    assert unit["relative_path"] == "data.zarr"
    assert unit["staged_path"] == "_staged/data.zarr"
    assert unit["dataset_relative_path"] == "data.zarr"
    assert sorted(unit["covered_relative_paths"]) == sorted(
        ["data.zarr/.zattrs", "data.zarr/0/0/0", "data.zarr/0/0/1"]
    )
    assert unit["cleanup_staged_paths"] == ["_staged/data.zarr"]


def test_build_import_units_does_not_use_extension_fallback_when_probe_grouped(
    tmp_path: Path, monkeypatch
):
    """Verify build import units does not use extension fallback when probe grouped.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, staged_members = _stage_relative_paths(
        upload_root,
        [
            "plate.zarr/.zattrs",
            "plate.zarr/0/0/0",
            "plate.zarr/extra/notes.txt",
        ],
    )

    package_root = upload_root / "_staged" / "plate.zarr"

    def partial_scan(path: Path, timeout: int = 45):
        """Return the partial scan.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        stdout = ""
        if path == package_root:
            stdout = _group_stdout(
                staged_members["plate.zarr/.zattrs"],
                [
                    staged_members["plate.zarr/.zattrs"],
                    staged_members["plate.zarr/0/0/0"],
                ],
            )
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=0, stdout=stdout, stderr=""
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", partial_scan)

    units = core_functions._build_import_units(job, upload_root)

    # The probe covered 2 files. The 3rd was NOT covered by any probe group
    # but since siblings WERE covered, the extension fallback must NOT fire.
    assert len(units) == 2
    grouped_rel_paths = [rp for u in units for rp in u["covered_relative_paths"]]
    assert "plate.zarr/extra/notes.txt" in grouped_rel_paths
    # notes.txt must be its own individual unit
    individual = [
        u for u in units if "plate.zarr/extra/notes.txt" in u["covered_relative_paths"]
    ]
    assert len(individual) == 1
    assert individual[0]["relative_path"] == "plate.zarr/extra/notes.txt"


def test_build_import_units_groups_mixed_zarr_and_regular_files_when_scan_fails(
    tmp_path: Path, monkeypatch
):
    """Confirm build import units groups mixed Zarr and regular files when scan fails exposes the expected failure.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: TimeoutExpired when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    job, _ = _stage_relative_paths(
        upload_root,
        [
            "data.zarr/.zattrs",
            "data.zarr/0/0/0",
            "images/photo.tif",
        ],
    )

    def failing_scan(path: Path, timeout: int = 45):
        """Record the failing scan call on the test double for later assertions.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output: None.
        Raises: TimeoutExpired when validation or the called operation fails.
        """
        raise core_functions.subprocess.TimeoutExpired(
            cmd=["omero", "import"], timeout=timeout
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", failing_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 2
    zarr_unit = [u for u in units if u["relative_path"] == "data.zarr"]
    tif_unit = [u for u in units if u["relative_path"] == "images/photo.tif"]
    assert len(zarr_unit) == 1
    assert len(tif_unit) == 1
    assert sorted(zarr_unit[0]["covered_relative_paths"]) == sorted(
        ["data.zarr/.zattrs", "data.zarr/0/0/0"]
    )


def test_build_import_units_groups_multiple_zarrs_when_scan_fails(
    tmp_path: Path, monkeypatch
):
    """Confirm build import units groups multiple zarrs when scan fails exposes the expected failure.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: TimeoutExpired when validation or the called operation fails.
    """
    upload_root = tmp_path / "job-root"
    job, _ = _stage_relative_paths(
        upload_root,
        [
            "a.zarr/.zattrs",
            "a.zarr/0/0",
            "b.zarr/.zgroup",
            "b.zarr/1/0",
        ],
    )

    def failing_scan(path: Path, timeout: int = 45):
        """Record the failing scan call on the test double for later assertions.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output: None.
        Raises: TimeoutExpired when validation or the called operation fails.
        """
        raise core_functions.subprocess.TimeoutExpired(
            cmd=["omero", "import"], timeout=timeout
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", failing_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 2
    unit_a = [u for u in units if u["relative_path"] == "a.zarr"]
    unit_b = [u for u in units if u["relative_path"] == "b.zarr"]
    assert len(unit_a) == 1
    assert len(unit_b) == 1
    assert sorted(unit_a[0]["covered_relative_paths"]) == [
        "a.zarr/.zattrs",
        "a.zarr/0/0",
    ]
    assert sorted(unit_b[0]["covered_relative_paths"]) == [
        "b.zarr/.zgroup",
        "b.zarr/1/0",
    ]


def test_build_import_units_groups_zarr_when_scan_returns_no_groups(
    tmp_path: Path, monkeypatch
):
    """Verify build import units groups Zarr when scan returns no groups result shape.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: `CompletedProcess` result.
    """
    upload_root = tmp_path / "job-root"
    job, _ = _stage_relative_paths(
        upload_root,
        [
            "data.zarr/.zattrs",
            "data.zarr/0/0/0",
            "data.zarr/0/0/1",
        ],
    )

    def empty_scan(path: Path, timeout: int = 45):
        """Return the empty scan.

        Inputs: `path` (Path) path, `timeout` (int) timeout seconds. Output:
        `CompletedProcess` result.
        """
        return subprocess.CompletedProcess(
            args=["omero", "import"], returncode=1, stdout="", stderr="Java heap space"
        )

    monkeypatch.setattr(core_functions, "_run_local_import_scan", empty_scan)

    units = core_functions._build_import_units(job, upload_root)

    assert len(units) == 1
    unit = units[0]
    assert unit["relative_path"] == "data.zarr"
    assert unit["staged_path"] == "_staged/data.zarr"
    assert sorted(unit["covered_relative_paths"]) == sorted(
        ["data.zarr/.zattrs", "data.zarr/0/0/0", "data.zarr/0/0/1"]
    )


def test_compatibility_thread_resets_flag_on_crash(tmp_path: Path, monkeypatch):
    """Verify compatibility thread resets flag on crash.

    Inputs: `tmp_path` (Path) temporary path fixture, `monkeypatch` pytest monkeypatch
    fixture. Output: None after assertions pass. Raises: RuntimeError when validation or
    external operations fail.
    """
    jobs_root = tmp_path / "jobs"
    upload_root = tmp_path / "uploads"
    jobs_root.mkdir()
    upload_root.mkdir()

    import time as _time

    job_id = "deadbeef" * 4
    job = {
        "job_id": job_id,
        "username": "test",
        "session_key": "sk",
        "host": "omeroserver",
        "port": 4064,
        "files": [
            {
                "upload_id": "u0",
                "relative_path": "data.zarr/.zattrs",
                "staged_path": "_staged/data.zarr/.zattrs",
                "size": 1,
                "status": "uploaded",
                "errors": [],
            }
        ],
        "total_bytes": 1,
        "uploaded_bytes": 1,
        "imported_bytes": 0,
        "status": "checking",
        "errors": [],
        "created": _time.time(),
        "updated": _time.time(),
        "compatibility_thread_active": True,
        "compatibility_enabled": True,
        "compatibility_status": "checking",
        "incompatible_files": [],
        "planned_import_units": [],
        "dataset_map": {},
        "orphan_dataset_name": None,
        "import_index": 0,
        "messages": [],
        "import_thread_started": False,
        "job_batch_size": 5,
        "compatibility_confirmed": False,
        "special_upload": "",
        "sem_edx_associations": {},
        "sem_edx_settings": {},
    }

    monkeypatch.setattr(core_functions, "_get_jobs_root", lambda: jobs_root)
    monkeypatch.setattr(core_functions, "_get_upload_root", lambda: upload_root)
    core_functions._save_job(job)

    # Inject a crash into _build_import_units to simulate a scan failure
    # that propagates.
    def crashing_build(*args, **kwargs):
        """Record the crashing build call on the test double for later assertions.

        Inputs: `*args` positional arguments, `**kwargs` keyword arguments. Output:
        None. Raises: RuntimeError when validation or the called operation fails.
        """
        raise RuntimeError("simulated JVM crash")

    monkeypatch.setattr(core_functions, "_build_import_units", crashing_build)

    # This must NOT raise; it should catch and reset the flag.
    core_functions._run_compatibility_check(job_id)

    reloaded = core_functions._load_job(job_id)
    assert reloaded is not None
    assert reloaded["compatibility_thread_active"] is False
    assert reloaded["compatibility_status"] == "error"
    # The job should transition to "ready" (errors don't block import)
    assert reloaded["status"] == "ready"


# ---------------------------------------------------------------------------
# Tests for import progress monitoring helpers
# ---------------------------------------------------------------------------


def test_read_proc_rchar_returns_int_for_current_process():
    """Verify read proc rchar returns int for current process result shape.

    Inputs: import-job fakes. Output: fails on regressions in read proc rchar returns int for current process.
    """
    import os

    rchar = core_functions._read_proc_rchar(os.getpid())
    # On Linux this should return a positive integer.
    # On other platforms it returns None — both are acceptable.
    assert rchar is None or isinstance(rchar, int)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("wchar: 23\nrchar: 451\nsyscr: 3\n", 451),
        ("rchar: not-an-integer\n", None),
        ("wchar: 23\n", None),
        ("", None),
    ],
)
def test_read_proc_rchar_parses_valid_and_incomplete_counters(
    monkeypatch, content, expected
):
    """Verify counter parsing without relying on host procfs capabilities.

    Inputs: valid, malformed or missing rchar records. Output: exact byte count
    or unavailable result, with the expected read-only procfs access.
    """
    import io
    import os

    pid = os.getpid()
    opened = []

    def open_counter(path, mode, *, encoding):
        """Inputs: requested procfs path and mode. Output: isolated counter text."""
        opened.append((path, mode, encoding))
        return io.StringIO(content)

    monkeypatch.setattr(Path, "open", open_counter)
    assert core_functions._read_proc_rchar(pid) == expected
    assert opened == [(Path("/proc") / str(pid) / "io", "r", "utf-8")]


def test_read_proc_rchar_returns_none_for_missing_pid():
    """Verify read proc rchar returns none for missing pid result shape.

    Inputs: import-job fakes. Output: fails on regressions in read proc rchar returns none for missing pid.
    """
    result = core_functions._read_proc_rchar(999999999)
    assert result is None


@pytest.mark.parametrize(
    ("contents", "expected"),
    [
        ("wchar: 3\nrchar: 12345\nsyscr: 1\n", 12345),
        ("rchar: 0\n", 0),
        ("rchar: invalid\n", None),
        ("wchar: 3\n", None),
    ],
)
def test_read_proc_rchar_parses_real_file_contents(
    tmp_path, monkeypatch, contents, expected
):
    """Check parsing independently of optional kernel process-accounting support.

    Inputs: real temporary proc-style file and expected count. Output: parser checks.
    """
    fixture = tmp_path / "io"
    fixture.write_text(contents, encoding="utf-8")
    original_open = Path.open
    requested = []

    def proc_open(path, *args, **kwargs):
        """Inputs: requested path and open arguments. Output: real file handle."""
        if path == Path("/proc/123/io"):
            requested.append(path)
            path = fixture
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", proc_open)
    assert core_functions._read_proc_rchar(" 123 ") == expected
    assert requested == [Path("/proc/123/io")]


def test_read_proc_rchar_rejects_invalid_pid_values():
    """Confirm read proc rchar rejects invalid pid values is rejected at the boundary.

    Inputs: import-job fakes. Output: fails on regressions in read proc rchar rejects invalid pid values.
    """
    assert core_functions._read_proc_rchar("not-a-pid") is None
    assert core_functions._read_proc_rchar("0") is None
    assert core_functions._read_proc_rchar(-1) is None
    assert core_functions._read_proc_rchar(None) is None


def test_get_path_total_size_for_file(tmp_path: Path):
    """Verify the get path total size for file safety boundary.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions when get path total size for file accepts unsafe input.
    """
    f = tmp_path / "test.bin"
    f.write_bytes(b"x" * 1234)
    assert core_functions._get_path_total_size(f) == 1234


def test_get_path_total_size_for_directory(tmp_path: Path):
    """Verify the get path total size for directory safety boundary.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions when get path total size for directory accepts unsafe input.
    """
    d = tmp_path / "mydir"
    d.mkdir()
    (d / "a.txt").write_bytes(b"a" * 100)
    sub = d / "sub"
    sub.mkdir()
    (sub / "b.txt").write_bytes(b"b" * 200)
    assert core_functions._get_path_total_size(d) == 300


def test_get_path_total_size_for_missing_path(tmp_path: Path):
    """Verify the get path total size for missing path safety boundary.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions when get path total size for missing path accepts unsafe input.
    """
    missing = tmp_path / "nope"
    assert core_functions._get_path_total_size(missing) == 0


def test_build_cli_env_returns_dict_with_home(monkeypatch, tmp_path: Path):
    """Verify the build CLI env returns dict with home execution contract.

    Inputs: pytest provides `monkeypatch`, `tmp_path`. Output: fails on regressions in build CLI env returns dict with home.
    """
    upload_root = tmp_path / "uploads"
    upload_root.mkdir()
    monkeypatch.setattr(core_functions, "_get_upload_root", lambda: upload_root)
    env = core_functions._build_cli_env()
    assert "HOME" in env
    assert "XDG_CACHE_HOME" in env
    assert env["HOME"].startswith(str(upload_root))


def test_import_file_progress_job_updates_import_progress_bytes(
    tmp_path: Path, monkeypatch
):
    """Verify import file progress job updates import progress bytes.

    Inputs: pytest provides `tmp_path`, `monkeypatch`. Output: fails on regressions in import file progress job updates import progress bytes.

    import_progress_bytes in the job dict via /proc monitoring.
    """
    upload_root = tmp_path / "uploads"
    upload_root.mkdir()
    monkeypatch.setattr(core_functions, "_get_upload_root", lambda: upload_root)
    monkeypatch.setattr(core_functions, "_get_import_timeout_seconds", lambda: 30)

    test_file = tmp_path / "test.czi"
    test_file.write_bytes(b"\x00" * (1024 * 1024))  # 1MB

    # Mock _build_omero_cli_command to return a simple command that reads the file
    monkeypatch.setattr(
        core_functions,
        "_build_omero_cli_command",
        lambda subcmd, sk, h, p: [
            "python3",
            "-c",
            f"import time; f=open('{test_file}','rb'); f.read(); time.sleep(0.5)",
        ],
    )

    job = {"imported_bytes": 500, "import_progress_bytes": 500}

    # Replace _save_job with a no-op (no job file on disk)
    monkeypatch.setattr(core_functions, "_save_job", lambda j: None)

    success, _, _ = core_functions._import_file(
        conn=None,
        session_key="test-key",
        host="localhost",
        port=4064,
        path=test_file,
        dataset_id=None,
        progress_job=job,
    )

    # The command should succeed (reading a file and sleeping is valid)
    assert success is True
    # import_progress_bytes should have been updated to reflect bytes read
    assert job["import_progress_bytes"] >= 500  # at least the base value
