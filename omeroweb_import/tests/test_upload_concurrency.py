"""Exercise upload retries with real job files, staged bytes and competing requests."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory

from omeroweb_import.views import core_functions as core
from omeroweb_import.views import index_view as view


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    """Inputs: private scratch storage. Output: real upload view with only the gateway stubbed."""
    jobs = tmp_path / "jobs"
    files = tmp_path / "files"
    jobs.mkdir()
    files.mkdir()
    for module in (view, core):
        monkeypatch.setattr(module, "_get_upload_root", lambda: files)
        monkeypatch.setattr(module, "_get_jobs_root", lambda: jobs)
    monkeypatch.setattr(view, "_resolve_omero_host_port", lambda conn: ("server", 4064))
    monkeypatch.setattr(view, "current_username", lambda request, conn: conn.username)
    monkeypatch.setattr(
        view, "reverse", lambda name, kwargs: f"/{name}/{kwargs['job_id']}/"
    )
    monkeypatch.setattr(
        view,
        "_prepare_uploaded_job_for_request_path_import",
        lambda key, job, conn: (job, None),
    )
    started = []
    monkeypatch.setattr(view, "_start_import_thread", started.append)
    return SimpleNamespace(
        jobs=jobs,
        files=files,
        started=started,
        username="user",
        group=12,
        getUser=lambda: SimpleNamespace(getName=lambda: "user"),
        getEventContext=lambda: SimpleNamespace(groupId=12, groupName="Group"),
    )


def start(uploads, key, **options):
    """Inputs: user, retry key and options. Output: actual start response."""
    body = {
        "client_upload_id": key,
        "files": [{"relative_path": "stack.tif", "size": 6}],
        "compatibility_enabled": False,
        **options,
    }
    request = RequestFactory().post(
        "/", json.dumps(body), content_type="application/json"
    )
    return view._start_upload(request, uploads)


def chunk(uploads, job_id, data, offset=0, *, digest=True, **options):
    """Inputs: staged data and declared bounds. Output: real multipart chunk response."""
    end = offset + len(data)
    fields = {
        "upload_mode": "chunked",
        "relative_path": "stack.tif",
        "chunk_start": str(offset),
        "chunk_end": str(end),
        "file_size": "6",
        "is_last_chunk": str(int(end == 6)),
        "file": SimpleUploadedFile("stack.tif", data),
        **options,
    }
    if digest:
        fields["chunk_sha256"] = hashlib.sha256(data).hexdigest()
    return view._upload_files(RequestFactory().post("/", data=fields), job_id, uploads)


def saved_bytes(uploads, job_id):
    """Inputs: job directory and ID. Output: exact persisted bytes, not reported size."""
    entry = core._load_job(job_id)["files"][0]
    return (uploads.files / job_id / entry["staged_path"]).read_bytes()


def launch_pair(operation):
    """Inputs: two overlapping requests. Output: both completed responses."""
    barrier = threading.Barrier(2, timeout=5)

    def invoke():
        """Inputs: barrier. Output: one request response."""
        barrier.wait()
        return operation()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(invoke) for _ in range(2)]
        return [future.result(timeout=10) for future in futures]


@pytest.mark.parametrize("key", ["legacy-key", "v2-" + "7" * 32])
def test_same_start_retry_cannot_create_two_jobs(uploads, monkeypatch, key):
    """Inputs: simultaneous starts during a slow write. Output: one durable job."""
    original = view._save_job

    def slow_save(job):
        """Inputs: a complete job. Output: its real save after a scheduling delay."""
        time.sleep(0.08)
        return original(job)

    monkeypatch.setattr(view, "_save_job", slow_save)
    responses = launch_pair(lambda: start(uploads, key))
    assert [r.status_code for r in responses] == [200, 200]
    assert len({json.loads(r.content)["job_id"] for r in responses}) == 1
    assert len(list(uploads.jobs.glob("*.json"))) == 1
    assert start(uploads, key, compatibility_enabled=True).status_code == 409
    assert (
        start(uploads, key, files=[{"relative_path": "other", "size": 6}]).status_code
        == 409
    )
    uploads.getEventContext = lambda: SimpleNamespace(groupId=23, groupName="Other")
    assert start(uploads, key).status_code == 409
    uploads.username = "second"
    assert start(uploads, key).status_code == 200
    assert len(list(uploads.jobs.glob("*.json"))) == 2


def test_new_retry_keys_do_not_load_unrelated_jobs(uploads, monkeypatch):
    """Inputs: unrelated existing job. Output: no read of its job metadata."""
    unrelated = json.loads(start(uploads, "").content)["job_id"]
    original = view._load_job

    def load(job_id):
        """Inputs: requested job ID. Output: that record only."""
        assert job_id != unrelated
        return original(job_id)

    monkeypatch.setattr(view, "_load_job", load)
    key = "v2-" + "8" * 32
    first = start(uploads, key)
    assert first.status_code == 200
    assert start(uploads, key).content == first.content


@pytest.mark.parametrize("digest", [True, False])
def test_duplicate_final_chunk_cannot_duplicate_bytes_or_import(
    uploads, monkeypatch, digest
):
    """Inputs: two concurrent copies of a final chunk. Output: one append and one dispatch."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    assert chunk(uploads, job_id, b"abc", digest=digest).status_code == 200
    original = view._append_upload_chunks_to_staged_path

    def slow_append(*args):
        """Inputs: upload chunks. Output: real append after a scheduling delay."""
        time.sleep(0.08)
        return original(*args)

    monkeypatch.setattr(view, "_append_upload_chunks_to_staged_path", slow_append)
    responses = launch_pair(lambda: chunk(uploads, job_id, b"def", 3, digest=digest))
    assert saved_bytes(uploads, job_id) == b"abcdef"
    assert all(
        r.status_code == 200 and json.loads(r.content)["complete"] for r in responses
    )
    assert core._load_job(job_id)["uploaded_bytes"] == 6
    assert uploads.started == [job_id]
    assert chunk(uploads, job_id, b"ABCDEF", digest=digest).status_code == 409
    assert saved_bytes(uploads, job_id) == b"abcdef"
    assert uploads.started == [job_id]


@pytest.mark.parametrize(
    "options",
    [
        {"file_size": "3", "is_last_chunk": "1"},
        {"chunk_end": "4"},
        {"is_last_chunk": "1"},
    ],
)
def test_inconsistent_request_leaves_received_data_untouched(uploads, options):
    """Inputs: wrong total, range or end marker. Output: no truncation or import."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    assert chunk(uploads, job_id, b"abc").status_code == 200
    response = chunk(uploads, job_id, b"xyz", **options)
    assert response.status_code == 400
    assert saved_bytes(uploads, job_id) == b"abc"
    assert uploads.started == []


def test_failed_stream_does_not_leave_a_partial_append(tmp_path: Path):
    """Inputs: interrupted stream after one piece. Output: original prefix survives."""
    path = tmp_path / "part"
    path.write_bytes(b"abc")

    def interrupted():
        """Inputs: none. Output: valid data followed by a transport error."""
        yield b"d"
        raise OSError("interrupted")

    upload = SimpleNamespace(chunks=interrupted)
    result = core._append_upload_chunks_to_staged_path(tmp_path, path.name, upload)
    assert result[2] is not None
    assert path.read_bytes() == b"abc"


@pytest.mark.parametrize("state", ["imported", "skipped"])
@pytest.mark.parametrize("digest", [False, True])
def test_final_retry_after_worker_moved_staged_file(uploads, state, digest):
    """Inputs: a lost response after transfer. Output: matching replay, no second task."""
    job_id = json.loads(start(uploads, "v2-" + "0" * 32).content)["job_id"]
    assert chunk(uploads, job_id, b"abc", digest=digest).status_code == 200
    assert chunk(uploads, job_id, b"def", 3, digest=digest).status_code == 200
    job = core._load_job(job_id)
    entry = job["files"][0]
    entry["status"] = state
    job["status"] = "completed"
    assert core._save_job(job)
    target = uploads.files / job_id / entry["staged_path"]
    target.rename(target.with_name("transferred"))
    before = core._load_job(job_id)
    assert chunk(uploads, job_id, b"def", 3, digest=digest).status_code == 200
    assert chunk(uploads, job_id, b"xyz", 3, digest=digest).status_code == 409
    assert chunk(uploads, job_id, b"abc", digest=digest).status_code == 409
    assert uploads.started == [job_id]
    assert core._load_job(job_id) == before
    assert not target.exists()


def test_indexed_start_refuses_unrecoverable_or_unowned_job(uploads):
    """Inputs: partly removed state and missing identity. Output: no overwrite."""
    key = "v2-" + "d" * 32
    job_id = json.loads(start(uploads, key).content)["job_id"]
    job_file = uploads.jobs / f"{job_id}.json"
    job_file.write_text("{", encoding="utf-8")
    assert start(uploads, key).status_code == 500
    assert job_file.read_bytes() == b"{"
    job_file.rename(job_file.with_suffix(".removed"))
    (uploads.files / job_id).mkdir()
    assert start(uploads, key).status_code == 500
    assert not job_file.exists()
    uploads.username = ""
    assert start(uploads, key).status_code == 403


def test_revalidate_owner_after_taking_staging_lock(uploads, monkeypatch):
    """Inputs: job disappearing during preparation. Output: no stale writes."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    reads = iter([core._load_job(job_id), None])
    monkeypatch.setattr(view, "_load_job", lambda _id: next(reads))
    response = chunk(uploads, job_id, b"abc")
    assert not json.loads(response.content)["ok"]
    assert not list((uploads.files / job_id).iterdir())


def test_retry_digest_read_failure_leaves_prefix_unchanged(uploads, monkeypatch):
    """Inputs: final chunk cannot be hashed. Output: clean failure and retry."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    assert chunk(uploads, job_id, b"abc").status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(view, "_uploaded_file_sha256", lambda upload: (None, "no digest"))
        assert chunk(uploads, job_id, b"def", 3, digest=False).status_code == 500
    assert saved_bytes(uploads, job_id) == b"abc"
    assert chunk(uploads, job_id, b"def", 3, digest=False).status_code == 200
    assert uploads.started == [job_id]


def test_retry_cannot_adopt_unexpected_trailing_bytes(uploads):
    """Inputs: final range matches, total does not. Output: no partial acceptance."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    assert chunk(uploads, job_id, b"abc").status_code == 200
    entry = core._load_job(job_id)["files"][0]
    path = uploads.files / job_id / entry["staged_path"]
    path.write_bytes(b"abcdef-extra")
    assert chunk(uploads, job_id, b"def", 3).status_code == 409
    assert saved_bytes(uploads, job_id) == b"abcdef-extra"
    assert uploads.started == []


@pytest.mark.parametrize("method", ["append", "replace"])
@pytest.mark.parametrize("failure", ["size", "interrupt", "short-write"])
def test_failed_writes_never_publish_invalid_bytes(
    tmp_path, monkeypatch, method, failure
):
    """Inputs: inconsistent stream, short write or disconnect. Output: original bytes."""
    path = tmp_path / "image"
    path.write_bytes(b"original")

    def stream():
        """Inputs: chosen failure. Output: partial body or interrupted stream."""
        yield b"part"
        if failure == "interrupt":
            raise OSError("interrupted")

    if failure == "short-write":
        real_fdopen = core.os.fdopen

        def short_writer(*args, **kwargs):
            """Inputs: actual descriptor. Output: a stream completing a short write."""
            writer = real_fdopen(*args, **kwargs)
            write = writer.write
            writer.write = lambda data: write(data[:2])
            return writer

        monkeypatch.setattr(core.os, "fdopen", short_writer)
    upload = SimpleNamespace(size=6, chunks=stream)
    save = (
        core._append_upload_chunks_to_staged_path
        if method == "append"
        else core._replace_staged_upload_file
    )
    result = save(tmp_path, path.name, upload)
    assert result[0] is None
    assert result[-1]
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_multipart_manifest_and_duplicate_batch(uploads):
    """Inputs: wrong size then overlapping batches. Output: one writer and one task."""
    job_id = json.loads(start(uploads, "").content)["job_id"]

    def batch(content=b"abcdef"):
        """Inputs: file contents. Output: parsed upload response."""
        body = {"files": [SimpleUploadedFile("stack.tif", content)]}
        req = RequestFactory().post("/", data=body)
        return json.loads(view._upload_files(req, job_id, uploads).content)

    assert not batch(b"short")["ok"]
    assert not list((uploads.files / job_id).iterdir())
    results = launch_pair(batch)
    assert sum(result["ok"] for result in results) == 1
    assert uploads.started == [job_id]
    assert saved_bytes(uploads, job_id) == b"abcdef"


def test_write_failure_is_pending_until_that_file_recovers(uploads, monkeypatch):
    """Inputs: storage failure then retry. Output: imports begin only after recovery."""
    job_id = json.loads(start(uploads, "").content)["job_id"]

    def send():
        """Inputs: none. Output: simulated multipart response for this job."""
        req = RequestFactory().post(
            "/", data={"files": [SimpleUploadedFile("stack.tif", b"abcdef")]}
        )
        return json.loads(view._upload_files(req, job_id, uploads).content)

    with monkeypatch.context() as patch:
        patch.setattr(
            view,
            "_replace_staged_upload_file",
            lambda *args: (None, core._managed_upload_internal_error("Storage failed")),
        )
        assert send()["errors"] == ["Storage failed"]
    failed = core._load_job(job_id)
    assert failed["files"][0]["status"] == "error"
    assert failed["status"] == "uploading"
    assert core._has_pending_uploads(failed)
    assert not core._should_dispatch_import(failed)
    assert not uploads.started
    assert send()["ok"]
    assert not core._has_pending_uploads(core._load_job(job_id))
    assert uploads.started == [job_id]


def test_mixed_payload_is_rejected_before_first_file(uploads):
    """Inputs: one valid and one unexpected part. Output: no write or status change."""
    job_id = json.loads(start(uploads, "").content)["job_id"]
    before = core._load_job(job_id)
    req = RequestFactory().post(
        "/",
        data={
            "files": [
                SimpleUploadedFile("stack.tif", b"abcdef"),
                SimpleUploadedFile("extra.tif", b"abc"),
            ]
        },
    )
    response = view._upload_files(req, job_id, uploads)
    assert response.status_code == 400
    assert core._load_job(job_id) == before
    assert not list((uploads.files / job_id).iterdir())
    assert not uploads.started


@pytest.mark.parametrize("written,total", [(2, 6), (3, 5)])
def test_inconsistent_write_cannot_dispatch(written, total):
    """Inputs: incorrect write or total length. Output: failed confirmation."""
    response = view._chunk_write_validation_response(
        "job", "stack.tif", written, total, 3, 6, 6, True
    )
    assert response.status_code == 400
    assert not json.loads(response.content)["ok"]


@pytest.fixture
def reviewed_upload(uploads):
    """Inputs: isolated importer. Output: two staged images awaiting a user decision."""
    manifest = [
        {"relative_path": f"{name}.tif", "size": 6} for name in ("keep", "remove")
    ]
    key = json.loads(
        start(uploads, "", files=manifest, compatibility_enabled=True).content
    )["job_id"]
    job = core._load_job(key)
    for entry, result in zip(job["files"], ("compatible", "incompatible"), strict=True):
        entry.update(status="uploaded", compatibility=result)
        target = uploads.files / key / entry["staged_path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"abcdef")
    job.update(
        status="awaiting_confirmation",
        compatibility_status="incompatible",
        incompatible_files=["remove.tif"],
        uploaded_bytes=12,
    )
    assert core._save_job(job)
    return uploads, key


def prune(uploads, key, selection):
    """Inputs: authenticated job and selection. Output: real prune endpoint response."""
    request = RequestFactory().post(
        "/", json.dumps(selection), content_type="application/json"
    )
    return view.prune_upload(request, job_id=key, conn=uploads)


@pytest.mark.parametrize(
    "selection",
    [
        [],
        {},
        {"keep_paths": "keep.tif"},
        {"keep_paths": []},
        {"keep_paths": ["keep.tif", None]},
        {"keep_paths": ["keep.tif", "../other.tif"]},
        {"keep_paths": ["renamed.tif"]},
    ],
)
def test_malformed_selection_never_discards_staged_files(reviewed_upload, selection):
    """Inputs: malformed or stale paths. Output: both staged files and job are unchanged."""
    uploads, key = reviewed_upload
    original = core._load_job(key)
    response = prune(uploads, key, selection)
    assert response.status_code == 400
    assert core._load_job(key) == original
    assert all(
        (uploads.files / key / e["staged_path"]).read_bytes() == b"abcdef"
        for e in original["files"]
    )
    assert not uploads.started


def test_stale_review_during_dispatch_preserves_files(reviewed_upload, monkeypatch):
    """Inputs: second tab submitting after confirmation. Output: no modification or repeat dispatch."""
    uploads, key = reviewed_upload
    waiting = core._load_job(key)
    monkeypatch.setattr(view, "_load_owned_job", lambda *args: (waiting, None))
    actual = core._update_job(
        key, lambda job: dict(job, status="importing", import_thread_started=True)
    )
    response = prune(uploads, key, {"keep_paths": ["keep.tif"]})
    assert response.status_code == 409
    assert core._load_job(key) == actual
    assert (uploads.files / key / waiting["files"][1]["staged_path"]).is_file()
    assert not uploads.started


def test_unsaved_selection_does_not_remove_files(reviewed_upload, monkeypatch):
    """Inputs: metadata write refused. Output: original job bytes and staged files remain intact."""
    uploads, key = reviewed_upload
    before = core._load_job(key)

    def fail_commit(job_id, update):
        """Inputs: staged update. Output: no simulated durable write."""
        update(core._load_job(job_id))

    monkeypatch.setattr(view, "_update_job", fail_commit)
    response = prune(uploads, key, {"keep_paths": ["keep.tif"]})
    assert not json.loads(response.content)["ok"]
    assert (uploads.files / key / before["files"][1]["staged_path"]).is_file()
    assert core._load_job(key) == before


def test_resume_committed_selection_on_poll(reviewed_upload, monkeypatch):
    """Inputs: interrupted unlink. Output: exactly the selected bytes proceed after recovery."""
    uploads, key = reviewed_upload
    before = core._load_job(key)
    removed = uploads.files / key / before["files"][1]["staged_path"]
    unlink = Path.unlink

    def fail_once(path, *args, **kwargs):
        """Inputs: file path. Output: one staged removal fails before dispatch."""
        if path == removed:
            raise OSError("Temporary filesystem failure")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_once)
        response = prune(uploads, key, {"keep_paths": ["keep.tif"]})
    assert response.status_code == 500 and not uploads.started
    assert core._load_job(key)["status"] == "pruning" and removed.exists()
    poll = view.job_status(RequestFactory().post("/"), job_id=key, conn=uploads)
    assert json.loads(poll.content)["ok"] and not removed.exists()
    assert saved_bytes(uploads, key) == b"abcdef"
    assert uploads.started == [key]
    assert [entry["relative_path"] for entry in core._load_job(key)["files"]] == [
        "keep.tif"
    ]


@pytest.mark.parametrize(
    "state,phase,accepted",
    [
        ("checking", None, False),
        ("ready", "claimed", False),
        ("ready", "executing", True),
        ("importing", "executing", True),
        ("error", "interrupted", False),
        ("done", None, True),
    ],
)
def test_import_receipt_requires_worker_handoff(
    reviewed_upload, state, phase, accepted
):
    """Inputs: actual job checkpoints. Output: browser may detach only after execution begins."""
    uploads, key = reviewed_upload
    assert core._update_job(
        key, lambda job: dict(job, status=state, import_worker_phase=phase)
    )
    poll = view.job_status(RequestFactory().post("/"), job_id=key, conn=uploads)
    assert json.loads(poll.content)["import_accepted"] is accepted


@pytest.mark.parametrize(
    "classification, expected",
    [("incompatible", "awaiting_confirmation"), (None, "checking"), ("error", "ready")],
)
def test_selection_rechecks_retained_entries(reviewed_upload, classification, expected):
    """Inputs: different retained classifications. Output: matching state and byte counts."""
    uploads, key = reviewed_upload
    original = core._load_job(key)
    original["files"][0]["compatibility"] = classification
    assert core._save_job(original)
    response = prune(uploads, key, {"keep_paths": ["keep.tif"]})
    assert json.loads(response.content) == {"ok": True, "status": expected}
    job = core._load_job(key)
    assert job["uploaded_bytes"] == job["total_bytes"] == 6
    assert saved_bytes(uploads, key) == b"abcdef"
    assert not (uploads.files / key / original["files"][1]["staged_path"]).exists()
    assert uploads.started == ([key] if expected == "ready" else [])


@pytest.mark.parametrize("failure", ["selection", "mismatched", "unavailable"])
def test_failed_prune_keeps_dispatch_blocked(reviewed_upload, monkeypatch, failure):
    """Inputs: invalid durable selection or staging path. Output: no files deleted or dispatched."""
    uploads, key = reviewed_upload
    original = core._load_job(key)
    record = dict(original, status="pruning", prune_keep_paths=["keep.tif"])
    if failure == "selection":
        record["prune_keep_paths"] = []
    elif failure == "mismatched":
        record["files"][1]["staged_path"] = original["files"][0]["staged_path"]
    else:
        monkeypatch.setattr(
            view, "_resolve_staged_target_path", lambda *args: (None, "unavailable")
        )
    assert core._save_job(record)
    response = view.job_status(RequestFactory().post("/"), job_id=key, conn=uploads)
    assert response.status_code == 500 and not uploads.started
    assert sorted(p.name for p in (uploads.files / key).rglob("*.tif")) == [
        "keep.tif",
        "remove.tif",
    ]


def test_prune_completion_retry_keeps_latest_progress(reviewed_upload):
    """Inputs: delayed completion. Output: no replay after another request has finalized."""
    uploads, key = reviewed_upload
    assert prune(uploads, key, {"keep_paths": ["keep.tif"]}).status_code == 200
    finished = core._update_job(
        key, lambda job: dict(job, status="done", imported_bytes=6)
    )
    assert view._finish_prune(key) == finished
    assert uploads.started == [key]


def test_destination_failure_after_prune_does_not_dispatch(
    reviewed_upload, monkeypatch
):
    """Inputs: destination preparation failure. Output: a retained staged file and no dispatch."""
    uploads, key = reviewed_upload
    monkeypatch.setattr(
        view,
        "_prepare_ready_job_for_import_start",
        lambda key, job, conn: (job, "failed"),
    )
    response = prune(uploads, key, {"keep_paths": ["keep.tif"]})
    assert response.status_code == 500
    assert json.loads(response.content) == {
        "ok": False,
        "error": view.errors.unexpected_server_error_importing(),
    }
    assert saved_bytes(uploads, key) == b"abcdef" and not uploads.started


def multipart(uploads, job_id, *pairs):
    """Inputs: named byte strings. Output: full multipart response for a staged job."""
    body = {"files": [SimpleUploadedFile(name, data) for name, data in pairs]}
    return view._upload_files(RequestFactory().post("/", data=body), job_id, uploads)


@pytest.mark.parametrize("size", [-1, "abc", 1.5, True, "1_0", "1.5", [], {}])
def test_invalid_manifest_length_never_creates_a_job(uploads, size):
    """Inputs: invalid byte counts. Output: no persisted manifest or background import."""
    response = start(uploads, "", files=[{"relative_path": "stack.tif", "size": size}])
    assert response.status_code == 400
    assert not list(uploads.jobs.glob("*.json")) and not uploads.started


@pytest.mark.parametrize("send_chunk", [False, True])
def test_explicit_zero_never_accepts_nonempty_bytes(uploads, send_chunk):
    """Inputs: a stated empty file. Output: reject any nonempty body before staging."""
    key = json.loads(
        start(uploads, "", files=[{"relative_path": "stack.tif", "size": 0}]).content
    )["job_id"]
    result = (
        chunk(uploads, key, b"abcdef")
        if send_chunk
        else multipart(uploads, key, ("stack.tif", b"abcdef"))
    )
    assert result.status_code == 400
    assert not list((uploads.files / key).iterdir())
    assert not uploads.started
    empty = multipart(uploads, key, ("stack.tif", b""))
    assert empty.status_code == 200 and saved_bytes(uploads, key) == b""
    assert uploads.started == [key]


def test_legacy_missing_size_is_reserved_once_across_chunks(uploads):
    """Inputs: omitted size, retry and changed length. Output: one bound total."""
    manifest = [{"relative_path": "stack.tif"}]
    key = "v2-" + "7" * 32
    job_id = json.loads(start(uploads, key, files=manifest).content)["job_id"]
    assert chunk(uploads, job_id, b"abc").status_code == 200
    pending = core._load_job(job_id)
    assert pending["total_bytes"] == pending["files"][0]["size"] == 6
    assert json.loads(start(uploads, key, files=manifest).content)["job_id"] == job_id
    changed = chunk(uploads, job_id, b"d", 3, file_size="4", is_last_chunk="1")
    assert changed.status_code == 400 and saved_bytes(uploads, job_id) == b"abc"
    assert chunk(uploads, job_id, b"def", 3).status_code == 200
    done = core._load_job(job_id)
    assert done["uploaded_bytes"] == done["total_bytes"] == 6
    assert saved_bytes(uploads, job_id) == b"abcdef" and uploads.started == [job_id]


def test_unmeasured_multipart_batch_accounts_for_known_and_new_files(
    uploads, monkeypatch
):
    """Inputs: mixed known and unknown sizes. Output: all lengths fit before any write."""
    manifest = [
        {"relative_path": "a.tif", "size": "2"},
        {"relative_path": "b.tif"},
        {"relative_path": "c.tif"},
    ]
    job_id = json.loads(start(uploads, "", files=manifest).content)["job_id"]
    monkeypatch.setattr(view, "MAX_UPLOAD_BATCH_BYTES", 6)
    assert (
        multipart(uploads, job_id, ("b.tif", b"123"), ("c.tif", b"12")).status_code
        == 413
    )
    assert not list((uploads.files / job_id).iterdir())
    assert core._load_job(job_id)["total_bytes"] == 2
    assert (
        multipart(uploads, job_id, ("a.tif", b"ab"), ("b.tif", b"cd")).status_code
        == 200
    )
    assert multipart(uploads, job_id, ("c.tif", b"123")).status_code == 413
    assert not uploads.started
    assert multipart(uploads, job_id, ("c.tif", b"ef")).status_code == 200
    state = core._load_job(job_id)
    assert state["uploaded_bytes"] == state["total_bytes"] == 6
    assert uploads.started == [job_id]


@pytest.mark.parametrize("send_chunk", [False, True])
def test_unmeasured_file_requires_persisted_length(uploads, monkeypatch, send_chunk):
    """Inputs: failed size reservation. Output: no partial bytes or dispatch."""
    key = json.loads(
        start(uploads, "", files=[{"relative_path": "stack.tif"}]).content
    )["job_id"]
    monkeypatch.setattr(view, "_update_job", lambda *args: None)
    response = (
        chunk(uploads, key, b"abc")
        if send_chunk
        else multipart(uploads, key, ("stack.tif", b"abc"))
    )
    assert response.status_code == 500
    assert not list((uploads.files / key).iterdir()) and not uploads.started


def test_reservation_rechecks_file_membership_atomically(uploads):
    """Inputs: stale file ID alongside a valid one. Output: no partial reservation."""
    job_id = json.loads(
        start(uploads, "", files=[{"relative_path": "stack.tif"}]).content
    )["job_id"]
    original = core._load_job(job_id)
    upload_id = original["files"][0]["upload_id"]
    response = view._reserve_upload_sizes(job_id, {upload_id: 32, "stale": 10})
    assert response.status_code == 409
    assert core._load_job(job_id) == original


@pytest.mark.parametrize(
    "options",
    [
        {"files": [""]},
        {"files": [{"name": "stack.tif", "import_skip": "maybe"}]},
        {"files": [{"name": "stack.tif", "compatibility_skip": [False]}]},
        {"special_upload": ["sem_edx_spectra"]},
        {"compatibility_enabled": "not a boolean"},
    ],
)
def test_invalid_manifest_shape_is_a_client_error(uploads, options):
    """Inputs: malformed options. Output: no partial upload job or import."""
    response = start(uploads, "", **options)
    assert response.status_code == 400
    assert not list(uploads.jobs.glob("*.json")) and not uploads.started


def test_false_flags_do_not_skip_the_file(uploads):
    """Inputs: legacy string booleans. Output: same behavior as JSON booleans."""
    entry = {"name": "stack.tif", "import_skip": "false", "compatibility_skip": "0"}
    response = start(uploads, "", files=[entry], compatibility_enabled="false")
    job = core._load_job(json.loads(response.content)["job_id"])
    assert job["compatibility_enabled"] is False
    assert job["files"][0]["import_skip"] is False
    assert job["files"][0]["compatibility_skip"] is False


def test_size_check_rejects_directory_without_changing_it(tmp_path):
    """Inputs: directory at the file path. Output: reject it, preserving contents."""
    folder = tmp_path / "folder"
    folder.mkdir()
    member = folder / "data.bin"
    member.write_bytes(b"sample")
    size, error = core._staged_upload_size(tmp_path, "folder")
    assert size is None and "Invalid filename" in error
    assert member.read_bytes() == b"sample"


def test_append_opens_the_managed_root_once(tmp_path, monkeypatch):
    """Inputs: nested chunk. Output: one traversal, with the original size contract."""
    opened = []
    original = core._open_managed_directory_fd

    def track(root):
        """Inputs: root. Output: real descriptor with the traversal recorded."""
        opened.append(root)
        return original(root)

    monkeypatch.setattr(core, "_open_managed_directory_fd", track)
    data = SimpleUploadedFile("file.bin", b"sample")
    result = core._append_upload_chunks_to_staged_path(tmp_path, "a/b/file.bin", data)
    assert result == (6, 6, None)
    assert (tmp_path / "a/b/file.bin").read_bytes() == b"sample"
    assert opened == [tmp_path]
