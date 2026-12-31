"""Regression tests for import dispatch and its durable execution boundary."""

from concurrent.futures import ThreadPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import threading
from types import SimpleNamespace
import uuid

import portalocker
import pytest

from omeroweb_import.strings import errors


@pytest.fixture
def job_store(monkeypatch, tmp_path):
    """Create a ready job in an isolated directory.

    Inputs: pytest path and patch fixtures. Output: importer module and job ID.
    """
    from omeroweb_import.views import core_functions

    job_id = uuid.uuid4().hex
    monkeypatch.setattr(core_functions, "_get_jobs_root", lambda: tmp_path)
    assert core_functions._save_job(
        {"job_id": job_id, "status": "ready", "import_thread_started": False}
    )
    return core_functions, job_id


def test_simultaneous_requests_execute_one_import(job_store, monkeypatch):
    """Both requests see the same ready snapshot; only one runs the import.

    Inputs: isolated job store and patches. Output: verifies one durable completion.
    """
    core, job_id = job_store
    both_read = threading.Barrier(2, timeout=10)
    release = threading.Event()
    dispatched = []
    workers = []
    original_load = core._load_job

    def read_for_dispatch(current_id):
        """Wait until both dispatchers have read the ready snapshot.

        Inputs: job ID. Output: snapshot read before either dispatcher proceeds.
        """
        snapshot = original_load(current_id)
        both_read.wait()
        return snapshot

    def make_worker(**kwargs):
        """Keep references so the test can join every launched worker.

        Inputs: thread options. Output: real thread with those options.
        """
        worker = threading.Thread(**kwargs)
        workers.append(worker)
        return worker

    def process(current_id):
        """Complete the job after both dispatchers have returned.

        Inputs: job ID. Output: none; records the invocation and saves progress.
        """
        dispatched.append(current_id)
        assert release.wait(10)
        assert core._update_job(
            current_id, lambda job: {**job, "status": "done", "imported_bytes": 123}
        )

    monkeypatch.setattr(core, "_load_job", read_for_dispatch)
    monkeypatch.setattr(core, "threading", SimpleNamespace(Thread=make_worker))
    monkeypatch.setattr(core, "_process_import_job", process)
    try:
        with ThreadPoolExecutor(2) as executor:
            requests = [
                executor.submit(core._start_import_thread, job_id) for _ in range(2)
            ]
            for request in requests:
                request.result(timeout=15)
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=10)
            assert not worker.is_alive()

    assert dispatched == [job_id]
    assert original_load(job_id)["status"] == "done"
    assert original_load(job_id)["imported_bytes"] == 123


def test_attempt_setup_failure_releases_the_execution_lock(job_store, monkeypatch):
    """A failed dispatch setup must leave a ready job eligible for retry.

    Inputs: isolated job store and randomness fault. Output: verifies that
    the real execution lock can be reacquired without changing job state.
    """
    core, job_id = job_store

    def unavailable():
        """Model the OS failing to supply randomness for a new attempt.

        Inputs: none. Output: raises an OSError before an attempt is recorded.
        """
        raise OSError("attempt identifier unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(core.uuid, "uuid4", unavailable)
        with pytest.raises(OSError, match="attempt identifier unavailable"):
            core._start_import_thread(job_id)

    assert core._load_job(job_id)["status"] == "ready"
    ownership = core._try_import_execution_lock(job_id)
    assert ownership is not None
    ownership.close()


def _exit_while_holding_lock(path, acquired, release):
    """Model abrupt worker exit without releasing the execution lock in Python.

    Inputs: lock path and process events. Output: exits with the lock still held.
    """
    with Path(path).open("r+b") as handle:
        portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
        acquired.set()
        if release.wait(15):
            os._exit(0)


class _InlineThread:
    """Run a worker synchronously so the test can inspect its persisted result."""

    def __init__(self, *, target, args, daemon):
        """Capture a worker invocation without allocating a thread.

        Inputs: target, arguments, and thread-compatible daemon flag. Output: none.
        """
        self.target = target
        self.args = args

    def start(self):
        """Run the captured invocation in the caller.

        Inputs: stored target and arguments. Output: none after the target returns.
        """
        self.target(*self.args)


@pytest.mark.parametrize("phase", ["claimed", "executing"])
def test_poll_recovers_job_after_owning_process_exits(
    job_store, tmp_path, monkeypatch, phase
):
    """Poll an active then exited worker, without replaying ambiguous effects.

    Inputs: job store, staged file, worker phase and patches. Output: verifies recovery.
    """
    from omeroweb_import.views import index_view

    core, job_id = job_store
    original_attempt = uuid.uuid4().hex
    status = "ready" if phase == "claimed" else "importing"
    staged = tmp_path / "staged.tif"
    staged.write_bytes(b"retained input")
    assert core._update_job(
        job_id,
        lambda job: {
            **job,
            "status": status,
            "import_thread_started": True,
            "import_worker_phase": phase,
            "import_worker_attempt": original_attempt,
            "imported_bytes": 17 if phase == "executing" else 0,
        },
    )
    ownership = core._try_import_execution_lock(job_id)
    assert ownership is not None
    ownership.close()
    lock_path = tmp_path / f".{job_id}.import.lock"
    assert lock_path.stat().st_mode & 0o777 == 0o600

    calls = []

    def complete(current_id):
        """Record a recovery that invoked the importer.

        Inputs: job ID. Output: none; marks the fixture complete in the job store.
        """
        calls.append(current_id)
        assert core._update_job(current_id, lambda job: {**job, "status": "done"})

    monkeypatch.setattr(core, "_process_import_job", complete)
    monkeypatch.setattr(
        core,
        "_mark_failed_job_for_deferred_cleanup",
        lambda *_: pytest.fail("interrupted data was scheduled for cleanup"),
    )
    monkeypatch.setattr(core, "threading", SimpleNamespace(Thread=_InlineThread))
    monkeypatch.setattr(
        index_view, "_load_owned_job", lambda *args: (core._load_job(job_id), None)
    )
    request = SimpleNamespace(method="GET", user=SimpleNamespace(username="test-user"))
    context = multiprocessing.get_context("spawn")
    acquired, release = context.Event(), context.Event()
    process = context.Process(
        target=_exit_while_holding_lock, args=(lock_path, acquired, release)
    )
    process.start()
    try:
        assert acquired.wait(10)
        response = index_view.job_status(request, job_id=job_id, conn=None)
        assert json.loads(response.content)["status"] == status
        assert calls == []
    finally:
        release.set()
        process.join(timeout=10)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
    assert process.exitcode == 0

    response = index_view.job_status(request, job_id=job_id, conn=None)
    persisted = core._load_job(job_id)
    if phase == "claimed":
        assert calls == [job_id]
        assert persisted["status"] == "done"
        assert persisted["import_worker_attempt"] != original_attempt
    else:
        assert calls == []
        assert persisted["status"] == "error"
        assert persisted["import_worker_phase"] == "interrupted"
        assert persisted["reconciliation_required"] is True
        assert persisted["imported_bytes"] == 17
        assert persisted["errors"] == [errors.import_execution_interrupted()]
        assert staged.read_bytes() == b"retained input"
    assert json.loads(response.content)["status"] == persisted["status"]


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_nonregular_execution_lock_does_not_dispatch(
    job_store, tmp_path, monkeypatch, kind
):
    """Reject a non-regular lock without blocking or touching other files.

    Inputs: isolated job store and unexpected file type. Output: verifies no dispatch.
    """
    core, job_id = job_store
    target = tmp_path / "untouched"
    target.write_bytes(b"unchanged")
    entry = tmp_path / f".{job_id}.import.lock"
    if kind == "symlink":
        entry.symlink_to(target)
    else:
        os.mkfifo(entry)
    monkeypatch.setattr(
        core, "_process_import_job", lambda *_: pytest.fail("an import was dispatched")
    )
    core._start_import_thread(job_id)
    assert core._load_job(job_id)["import_thread_started"] is False
    assert target.read_bytes() == b"unchanged"


def test_claim_rechecks_a_job_that_completed_after_the_initial_read(
    job_store, monkeypatch
):
    """An old ready snapshot must not revive a terminal job.

    Inputs: job store and lock hook. Output: verifies completion survives dispatch.
    """
    core, job_id = job_store
    original_lock = core._try_import_execution_lock

    def lock_after_completion(current_id):
        """Finalize the job before the dispatcher obtains its lock.

        Inputs: job ID. Output: production lock acquisition result.
        """
        assert core._update_job(current_id, lambda job: {**job, "status": "done"})
        return original_lock(current_id)

    monkeypatch.setattr(core, "_try_import_execution_lock", lock_after_completion)
    monkeypatch.setattr(
        core, "_process_import_job", lambda *_: pytest.fail("a finished job restarted")
    )
    core._start_import_thread(job_id)
    current = core._load_job(job_id)
    assert current["status"] == "done"
    assert "import_worker_attempt" not in current


def test_unconfirmed_claim_durability_does_not_start_the_worker(job_store, monkeypatch):
    """Recover a saved claim only after a later, verified transaction.

    Inputs: job store and a transient sync failure. Output: verifies exactly one run.
    """
    core, job_id = job_store
    original_sync = core._fsync_jobs_directory
    outcomes = iter([False, True])

    def sync_jobs_directory():
        """Fail the first directory sync and perform later syncs normally.

        Inputs: queued outcomes. Output: none; raises OSError for the first attempt.
        """
        if not next(outcomes, True):
            raise OSError("test directory synchronization failure")
        original_sync()

    executions = []

    def complete(current_id):
        """Record execution after the retry confirms its own claim.

        Inputs: job ID. Output: none; persists the fixture's terminal state.
        """
        executions.append(current_id)
        assert core._update_job(current_id, lambda job: {**job, "status": "done"})

    monkeypatch.setattr(core, "_fsync_jobs_directory", sync_jobs_directory)
    monkeypatch.setattr(core, "threading", SimpleNamespace(Thread=_InlineThread))
    monkeypatch.setattr(core, "_process_import_job", complete)
    core._start_import_thread(job_id)
    uncertain = core._load_job(job_id)
    assert uncertain["import_worker_phase"] == "claimed"
    assert executions == []

    core._start_import_thread(job_id)
    committed = core._load_job(job_id)
    assert committed["status"] == "done"
    assert committed["import_worker_attempt"] != uncertain["import_worker_attempt"]
    assert executions == [job_id]


@pytest.fixture
def planning_store(job_store, tmp_path, monkeypatch):
    """Inputs: isolated job and patch fixtures. Output: three physical files in distinct datasets."""
    core, key = job_store
    root = tmp_path / "uploads"
    monkeypatch.setattr(core, "_get_upload_root", lambda: root)
    monkeypatch.setattr(core, "threading", SimpleNamespace(Thread=_InlineThread))
    entries = []
    for sample in ("first", "middle", "last"):
        rel = f"{sample}/sample.tif"
        staged = root / key / "_staged" / rel
        staged.parent.mkdir(parents=True)
        staged.write_bytes(b"fixture")
        entries.append(
            {"relative_path": rel, "status": "uploaded", "ngff_synthetic": True}
        )
    assert core._update_job(
        key,
        lambda job: {
            **job,
            "status": "checking",
            "compatibility_enabled": True,
            "compatibility_thread_active": False,
            "compatibility_status": "checking",
            "files": entries,
            "job_batch_size": 1,
        },
    )
    checked = []

    def inspect_file(session, host, port, path, dataset, relative):
        """Inputs: a staged file. Output: a recorded successful check."""
        assert path.read_bytes() == b"fixture"
        checked.append(relative)
        return {"status": "compatible", "details": "Checked"}

    monkeypatch.setattr(core, "_check_import_compatibility", inspect_file)
    return core, key, checked


def test_planning_batches_keep_all_destinations_and_do_not_repeat_probes(
    planning_store, monkeypatch
):
    """Inputs: three single-file batches. Output: a single plan covering every destination."""
    core, key, checked = planning_store
    plans = []
    build = core._build_import_units

    def counted(*args, **kwargs):
        """Inputs: job and root. Output: the original units with the planning call counted."""
        plans.append(key)
        return build(*args, **kwargs)

    monkeypatch.setattr(core, "_build_import_units", counted)
    core._start_compatibility_check_thread(key)
    saved = core._load_job(key)
    assert saved["status"] == "ready"
    assert checked == [entry["relative_path"] for entry in saved["files"]]
    assert [unit["relative_path"] for unit in saved["planned_import_units"]] == checked
    assert plans == [key]


def test_failed_planner_launch_does_not_strand_the_job(planning_store, monkeypatch):
    """Inputs: unavailable worker capacity. Output: a later request can start exactly one worker."""
    core, key, checked = planning_store

    def unavailable(**kwargs):
        """Inputs: worker options. Output: simulated thread allocation failure."""
        raise RuntimeError("thread unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(core, "threading", SimpleNamespace(Thread=unavailable))
        core._start_compatibility_check_thread(key)
    saved = core._load_job(key)
    assert saved["status"] == "checking" and not saved["compatibility_thread_active"]
    assert not checked
    core._prepare_uploaded_job_for_request_path_import(key, saved, object())
    assert len(checked) == 3 and core._load_job(key)["status"] == "ready"


def test_recover_orphaned_planner_after_first_batch(planning_store):
    """Inputs: durable progress but no owner. Output: only the unfinished batches are checked."""
    core, key, checked = planning_store
    job = core._load_job(key)
    job["compatibility_thread_active"] = True
    job["files"][0]["compatibility"] = "compatible"
    assert core._save_job(job)
    core._prepare_uploaded_job_for_request_path_import(key, job, object())
    saved = core._load_job(key)
    assert saved["status"] == "ready" and not saved["compatibility_thread_active"]
    assert checked == ["middle/sample.tif", "last/sample.tif"]
    assert len(saved["planned_import_units"]) == 3


@pytest.mark.parametrize("status", ["done", "error", "importing"])
def test_stale_poll_cannot_reopen_finished_planning(planning_store, status):
    """Inputs: a status request racing completion. Output: no plan, progress or state changes."""
    core, key, checked = planning_store
    stale = core._load_job(key)
    terminal = {**stale, "status": status, "import_thread_started": True}
    assert core._save_job(terminal)
    core._prepare_uploaded_job_for_request_path_import(key, stale, object())
    assert core._load_job(key) == terminal and not checked


def test_poll_after_last_result_recovers_without_rechecking(planning_store):
    """Inputs: orphan with all results recorded. Output: reconstituted plan, no extra checks."""
    core, key, checks = planning_store
    saved = core._load_job(key)
    saved["compatibility_thread_active"] = True
    for item in saved["files"]:
        item["compatibility"] = "compatible"
    assert core._save_job(saved)
    core._start_compatibility_check_thread(key)
    finished = core._load_job(key)
    assert len(finished["planned_import_units"]) == 3
    assert finished["status"] == "ready" and not finished["compatibility_thread_active"]
    # A late dispatcher now sees completed planning and cannot replace its record.
    core._start_compatibility_check_thread(key)
    assert core._load_job(key) == finished
    assert not checks


def test_all_import_entry_points_validate_the_entire_job_id(job_store):
    """Inputs: valid ID and a trailing newline. Output: only the exact ID can load a job."""
    from omeroweb_import.services.jobs import job_storage

    core, key = job_store
    for candidate in (key, key.upper()):
        assert job_storage.safe_job_id(candidate) and core._safe_job_id(candidate)
    for malformed in (key + "\n", key + " ", key[:-1], key + "0", None):
        assert not job_storage.safe_job_id(malformed)
        assert not core._safe_job_id(malformed)
        assert core._load_job(malformed) is None
