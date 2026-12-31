import json
import logging
import os
import re
import threading
import time
import uuid
from contextlib import suppress
from pathlib import Path
import omero
from typing import Any, Callable, Iterator, TypedDict

from omero.rtypes import rint

from .config import (
    get_connector_tmp_dir,
    get_export_poll_interval,
    get_export_timeout,
    get_ome_tiff_staging_root,
)
from omero_plugin_common.env_utils import (
    ENV_FILE_OMERO_CELERY,
    ENV_FILE_OMEROSERVER,
    get_env,
    get_float_env,
    get_int_env,
)

logger = logging.getLogger(__name__)

SCRIPT_NAME = get_env(
    "OMERO_IMS_SCRIPT_NAME",
    env_file=ENV_FILE_OMERO_CELERY,
)
SCRIPT_BASENAME = os.path.splitext(SCRIPT_NAME)[0]
EXPORT_ROOT = get_env(
    "OMERO_IMS_EXPORT_DIR",
    env_file=ENV_FILE_OMEROSERVER,
)
EXPORT_TIMEOUT = get_export_timeout()
EXPORT_POLL_INTERVAL = get_export_poll_interval()
PROCESS_JOB_DIR = str(get_connector_tmp_dir("jobs"))
SCRIPT_START_TIMEOUT = get_int_env(
    "OMERO_IMS_SCRIPT_START_TIMEOUT",
    env_file=ENV_FILE_OMERO_CELERY,
)
SCRIPT_START_RETRY_INTERVAL = get_float_env(
    "OMERO_IMS_SCRIPT_START_RETRY_INTERVAL",
    env_file=ENV_FILE_OMERO_CELERY,
)
PROCESSOR_CONFIG_CACHE_TTL = get_int_env(
    "OMERO_IMS_PROCESSOR_CONFIG_CACHE_TTL",
    env_file=ENV_FILE_OMERO_CELERY,
)


class _ProcessJob(TypedDict):
    """Helper type for live process job registry entries."""

    handle: Any
    created: float


_PROCESS_JOBS: dict[str, _ProcessJob] = {}
_PROCESS_JOBS_LOCK = threading.Lock()


class _ProcessorConfigCache(TypedDict):
    """Helper type for processor config cache behavior."""

    value: str | None
    checked_at: float


_PROCESSOR_CONFIG_CACHE: _ProcessorConfigCache = {"value": None, "checked_at": 0.0}


def _process_job_path(job_id):
    """Process the job path.

    Inputs: `job_id`. Output: `join` result.
    """
    return os.path.join(PROCESS_JOB_DIR, f"{job_id}.json")


def _ensure_process_job_dir():
    """Ensure process job directory.

    Inputs: no caller arguments. Output: ensures the described state and returns None.
    """
    try:
        os.makedirs(PROCESS_JOB_DIR, exist_ok=True)
    except Exception:
        logger.exception("Failed to create process job dir: %s", PROCESS_JOB_DIR)


def _write_process_job_file(job_id, payload):
    """Write the process job file.

    Inputs: `job_id`, `payload` payload. Output: None.
    """
    _ensure_process_job_dir()
    path = _process_job_path(job_id)
    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp_path, path)
    except Exception:
        logger.exception("Failed to write process job file for %s", job_id)
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception as exc:
            logger.debug(
                "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
            )


def _read_process_job_file(job_id):
    """Read the process job file.

    Inputs: `job_id`. Output: `load` result.
    """
    path = _process_job_path(job_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        logger.exception("Failed to read process job file for %s", job_id)
        return None


def _serialize_outputs(outputs):
    """Return script outputs that are safe for JSON-backed transports.

    Inputs: `outputs`. Output: `serialized`.
    """
    if not isinstance(outputs, dict):
        return None
    serialized = {}
    for key, value in outputs.items():
        output_key = str(key)
        output_value = _unwrap_rtype(value)
        try:
            json.dumps(output_value, allow_nan=False)
        except (TypeError, ValueError, OverflowError):
            logger.debug(
                "Skipping non-JSON-safe IMS output %s (%s).",
                output_key,
                type(output_value).__name__,
            )
            continue
        serialized[output_key] = output_value
    return serialized


def _monitor_process_job(job_id, proc):
    """Track a background IMS export process in the process-job registry.

    Inputs: `job_id`, `proc`. Output: None.
    """
    state, outputs = _wait_for_process(proc, EXPORT_TIMEOUT)
    normalized_state = _normalize_job_state(state) if state else "TIMEOUT"
    error = None
    if normalized_state == "TIMEOUT":
        error = "Timed out waiting for IMS export job."
    payload = {
        "job_id": job_id,
        "state": normalized_state,
        "outputs": _serialize_outputs(outputs),
        "error": error,
        "created": time.time(),
    }
    _write_process_job_file(job_id, payload)
    _forget_process_job(job_id)


def _register_process_job(proc):
    """Return the register process job.

    Inputs: `proc`. Output: `job_id`.
    """
    job_id = f"proc-{uuid.uuid4().hex}"
    logger.debug("Registering IMS process job %s", job_id)
    with _PROCESS_JOBS_LOCK:
        _PROCESS_JOBS[job_id] = {
            "handle": proc,
            "created": time.time(),
        }
    _write_process_job_file(
        job_id,
        {
            "job_id": job_id,
            "state": "RUNNING",
            "outputs": None,
            "error": None,
            "created": time.time(),
        },
    )
    thread = threading.Thread(
        target=_monitor_process_job,
        args=(job_id, proc),
        daemon=True,
    )
    thread.start()
    return job_id


def _get_process_job(job_id):
    """Return process job.

    Inputs: `job_id`. Output: `_PROCESS_JOBS.get` result.
    """
    with _PROCESS_JOBS_LOCK:
        return _PROCESS_JOBS.get(job_id)


def _forget_process_job(job_id):
    """Remove a completed IMS export process from the process-job registry.

    Inputs: `job_id`. Output: None.
    """
    with _PROCESS_JOBS_LOCK:
        _PROCESS_JOBS.pop(job_id, None)


def _poll_process_job(job_id):
    """Return the poll process job.

    Inputs: `job_id`. Output: `tuple`.
    """
    logger.debug("Polling process job %s", job_id)
    record = _get_process_job(job_id)
    if not record:
        file_record = _read_process_job_file(job_id)
        if not file_record:
            logger.debug("Process job %s not found in memory or on disk", job_id)
            return None, None, "Unknown job id"

        created = file_record.get("created")
        state = file_record.get("state")
        outputs = file_record.get("outputs")
        error = file_record.get("error")
        if state == "RUNNING" and created and time.time() - created > EXPORT_TIMEOUT:
            state = "TIMEOUT"
            error = "Timed out waiting for IMS export job."
            file_record.update({"state": state, "error": error})
            _write_process_job_file(job_id, file_record)
        return state, outputs, error

    if time.time() - record["created"] > EXPORT_TIMEOUT:
        _detach_script_process(record.get("handle"), reason="process job timeout")
        _forget_process_job(job_id)
        return "TIMEOUT", None, "Timed out waiting for IMS export job."

    proc = record["handle"]
    try:
        state = _normalize_process_poll_result(proc.poll())
    except Exception:
        state = None

    if not state:
        logger.debug("Process job %s still running", job_id)
        return None, None, None

    outputs = None
    try:
        outputs = proc.getResults(0)
    except Exception:
        outputs = None
    logger.debug(
        "Process job %s finished state=%s outputs=%s",
        job_id,
        state,
        _serialize_outputs(outputs),
    )
    _detach_script_process(proc, reason="process job completed")
    _write_process_job_file(
        job_id,
        {
            "job_id": job_id,
            "state": state,
            "outputs": _serialize_outputs(outputs),
            "error": None,
            "created": record["created"],
        },
    )
    _forget_process_job(job_id)
    return state, outputs, None


def _unwrap_rtype(v):
    # OMERO.rtypes: rstring/rlong/etc have .val
    """Return the unwrap rtype.

    Inputs: `v`. Output: `v`.
    """
    if hasattr(v, "val"):
        return v.val
    getter = getattr(v, "getValue", None)
    if callable(getter):
        try:
            return getter()
        except Exception:
            logger.debug("Suppressed getValue failure while unwrapping OMERO rtype")
    return v


def _get_script_services(conn):
    """Return script services.

    Inputs: `conn`. Output: `services`.
    """
    services: list[Any] = []
    if conn is None:
        return services
    try:
        svc = conn.getScriptService()
        if svc:
            services.append(svc)
    except Exception:
        logger.exception("Failed to get ScriptService via conn.getScriptService()")
    try:
        raw_svc = conn.c.sf.getScriptService()
        if raw_svc and raw_svc not in services:
            services.append(raw_svc)
    except Exception:
        logger.exception("Failed to get ScriptService via conn.c.sf.getScriptService()")
    return services


def _find_script_id(conn):
    """Find the script ID.

    Inputs: `conn` OMERO gateway connection. Output: `best_sid`.
    """
    best_sid = None
    best_is_official = False
    for svc in _get_script_services(conn):
        try:
            scripts = svc.getScripts()
        except Exception:
            logger.exception("ScriptService.getScripts failed")
            continue
        for s in scripts:
            name = _unwrap_rtype(getattr(s, "name", None))
            path = _unwrap_rtype(getattr(s, "path", None))
            sid = (
                _unwrap_rtype(getattr(getattr(s, "id", None), "val", None))
                if hasattr(getattr(s, "id", None), "val")
                else _unwrap_rtype(getattr(s, "id", None))
            )
            if not sid:
                try:
                    sid = s.id.val
                except Exception:
                    sid = None
            if not sid:
                continue

            is_match = False
            for candidate in (name, path):
                if not candidate:
                    continue
                candidate = str(candidate)
                basename = os.path.basename(candidate)
                basename_no_ext = os.path.splitext(basename)[0]
                candidate_no_ext = os.path.splitext(candidate)[0]
                if (
                    candidate in {SCRIPT_NAME, SCRIPT_BASENAME}
                    or candidate_no_ext in {SCRIPT_NAME, SCRIPT_BASENAME}
                    or basename in {SCRIPT_NAME, SCRIPT_BASENAME}
                    or basename_no_ext in {SCRIPT_NAME, SCRIPT_BASENAME}
                ):
                    is_match = True
                    break

            if is_match:
                sid_int = int(sid)
                is_official = False
                if path and ("omero/export" in str(path) or "official" in str(path)):
                    is_official = True

                if is_official and not best_is_official:
                    best_sid = sid_int
                    best_is_official = True
                elif is_official == best_is_official:
                    if best_sid is None or sid_int > best_sid:
                        best_sid = sid_int
    return best_sid


def _is_process_handle(job):
    """Return whether process handle.

    Inputs: `job`. Output: bool.
    """
    return hasattr(job, "poll") and hasattr(job, "getResults")


def _is_async_result(job):
    """Return whether async result.

    Inputs: `job`. Output: bool.
    """
    if job is None:
        return False
    return hasattr(job, "waitForCompleted") and (
        hasattr(job, "getResponse")
        or hasattr(job, "getResult")
        or hasattr(job, "getResults")
        or hasattr(job, "get")
    )


def _resolve_async_result(svc, meth_name, async_result):
    """Resolve the async result.

    Inputs: `svc`, `meth_name`, `async_result`. Output: `async_result`.
    """
    if async_result is None:
        return None
    if not _is_async_result(async_result):
        return async_result

    candidates = []
    if meth_name.startswith("begin_"):
        candidates.append("end_" + meth_name[len("begin_") :])
    if meth_name.endswith("_async"):
        base_name = meth_name[:-6]
        candidates.append(base_name)
        candidates.append("end_" + base_name)
    candidates.extend(["end_runScript", "end_run_script"])

    for end_name in candidates:
        end_meth = getattr(svc, end_name, None)
        if callable(end_meth):
            try:
                return end_meth(async_result)
            except Exception:
                logger.exception("ScriptService.%s failed to end async call", end_name)

    try:
        async_result.waitForCompleted()
    except Exception:
        logger.exception("AsyncResult.waitForCompleted failed")

    for getter in ("getResponse", "getResult", "getResults", "get"):
        meth = getattr(async_result, getter, None)
        if callable(meth):
            try:
                return meth()
            except Exception:
                logger.exception("AsyncResult.%s failed", getter)
    return async_result


def _iter_script_methods(svc):
    """Iterate over the script methods.

    Inputs: `svc`. Output: iterator of yielded items.
    """
    preferred = [
        "runScriptAsync",
        "runScript",
        "run_script",
        "run",
        "runScript_async",
        "run_script_async",
        "runScriptEx",
        "executeScript",
        "execute_script",
    ]
    seen = set()
    for name in preferred:
        try:
            meth = getattr(svc, name, None)
        except Exception:
            meth = None
        if callable(meth):
            seen.add(name)
            yield name, meth
    try:
        for name in dir(svc):
            if name in seen:
                continue
            lowered = name.lower()
            if lowered.startswith("begin_") or lowered.startswith("end_"):
                continue
            if "canrun" in lowered or "can_run" in lowered:
                continue
            lower_name = name.lower()
            if "script" not in lower_name:
                continue
            if "run" not in lower_name and "exec" not in lower_name:
                continue
            try:
                meth = getattr(svc, name, None)
            except Exception:
                meth = None
            if callable(meth):
                seen.add(name)
                yield name, meth
    except Exception:
        logger.exception("Failed to introspect ScriptService methods")


def _call_script_method(meth, meth_name, script_id, inputs, wait_secs):
    """Return the call script method.

    Inputs: `meth`, `meth_name`, `script_id`, `inputs`, `wait_secs`. Output: `meth`
    """
    args_to_try = []
    lowered = meth_name.lower()
    is_async = "async" in lowered or lowered.startswith("begin_")
    if is_async:
        args_to_try.extend(
            [
                (script_id, inputs),
                (script_id, inputs, None),
                (script_id, inputs, ""),
            ]
        )
        if wait_secs is not None:
            args_to_try.append((script_id, inputs, int(wait_secs)))
    else:
        if wait_secs is None:
            args_to_try.extend(
                [
                    (script_id, inputs, None),
                    (script_id, inputs),
                    (script_id, inputs, ""),
                    (script_id, inputs, 0),
                ]
            )
            try:
                args_to_try.append((script_id, inputs, rint(0)))
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
                )
        else:
            try:
                args_to_try.append((script_id, inputs, rint(int(wait_secs))))
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
                )
            args_to_try.extend(
                [
                    (script_id, inputs, int(wait_secs)),
                    (script_id, inputs, None),
                    (script_id, inputs),
                    (script_id, inputs, ""),
                ]
            )
    args_to_try.extend(
        [
            (script_id, inputs, None, None),
            (script_id, inputs, int(wait_secs or 0), None),
        ]
    )
    try:
        args_to_try.append((script_id, inputs, rint(int(wait_secs or 0)), None))
    except Exception as exc:
        logger.debug(
            "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
        )
    last_type_error: Exception | None = None
    for args in args_to_try:
        try:
            return meth(*args)
        except TypeError as exc:
            last_type_error = exc
            continue
        except ValueError as exc:
            last_type_error = exc
            continue
    raise last_type_error or RuntimeError(
        "No compatible ScriptService signature was found for the requested call."
    )


def _run_script(
    conn,
    script_id,
    image_id,
    wait_secs=None,
    status_callback: Callable[[str, dict], None] | None = None,
):
    # Build inputs
    """Run the script.

    Inputs: `conn` OMERO gateway connection, `script_id`, `image_id` OMERO image ID,
    `wait_secs`, `status_callback` (Callable[[str, dict], None] | None). Output: `proc`.
    Raises: RuntimeError when validation or the called operation fails.
    """
    try:
        from omero.rtypes import rlong

        inputs = {"Image_ID": rlong(int(image_id))}
    except Exception:
        inputs = {"Image_ID": int(image_id)}

    logger.debug(
        "Starting IMS export script id=%s image_id=%s wait_secs=%s",
        script_id,
        image_id,
        wait_secs,
    )

    services = _get_script_services(conn)
    if not services:
        raise RuntimeError("Could not start script: ScriptService unavailable")

    # Use a single, known-good call path:
    # - runScript returns a ScriptProcess
    # - MUST detach/close it, otherwise processor slots can be exhausted
    #   (causing NoProcessorAvailable for later runs).
    start_time = time.time()
    attempt = 0

    while True:
        attempt += 1
        svc = services[0]

        try:
            # waitSecs controls processor acquisition, not script completion.
            # None uses OMERO's bounded default and avoids a zero-timeout race
            # with the Processor's asynchronous validation callback.
            processor_wait = (
                rint(max(1, int(wait_secs)))
                if wait_secs is not None and wait_secs > 0
                else None
            )
            proc = svc.runScript(int(script_id), inputs, processor_wait)

            if proc is None:
                raise RuntimeError("IMS export script returned no process handle")

            # Return the ScriptProcess handle directly.
            # Caller polls via proc.poll() and collects via proc.getResults(),
            # then detaches in _wait_for_process() finally block.
            #
            # Do NOT detach here — OMERO 5.6 has no getJobStatus/getJobOutputs
            # API, so a detached handle cannot be polled. The handle stays on
            # the Processor forever, leaking a slot (causing NoProcessorAvailable
            # for all subsequent runs).
            logger.debug("IMS export script started, returning process handle")
            return proc

        except Exception as exc:
            if _is_no_processor_available(exc):
                config_value = _get_script_processor_config(conn)
                if config_value is not None:
                    try:
                        config_int = int(str(config_value).strip())
                    except (TypeError, ValueError):
                        config_int = None
                    if config_int is not None and config_int < 1:
                        raise RuntimeError(
                            "No OMERO script processor is available because "
                            f"omero.scripts.processors={config_int}. "
                            "Set CONFIG_omero_scripts_processors to a value >= 1 "
                            "and restart OMERO.server."
                        ) from exc
                nodedescriptors = _get_node_descriptors_config(conn)
                if nodedescriptors is not None and "Processor" not in nodedescriptors:
                    raise RuntimeError(
                        "No OMERO script processor is available because "
                        "omero.server.nodedescriptors does not include a Processor service. "
                        "Set CONFIG_omero_server_nodedescriptors to include Processor-0 "
                        "and restart OMERO.server."
                    ) from exc

                elapsed = time.time() - start_time
                if elapsed < SCRIPT_START_TIMEOUT:
                    if status_callback:
                        try:
                            status_callback(
                                "waiting_for_processor",
                                {
                                    "attempt": attempt,
                                    "elapsed": elapsed,
                                    "retry_in": SCRIPT_START_RETRY_INTERVAL,
                                    "timeout": SCRIPT_START_TIMEOUT,
                                },
                            )
                        except Exception:
                            logger.exception("Status callback failed during retry")
                    logger.warning(
                        "No OMERO script processor slot available; retrying in %ss "
                        "(attempt %s, elapsed %.1fs/%ss)",
                        SCRIPT_START_RETRY_INTERVAL,
                        attempt,
                        elapsed,
                        SCRIPT_START_TIMEOUT,
                    )
                    time.sleep(SCRIPT_START_RETRY_INTERVAL)
                    continue

                raise RuntimeError(
                    "Could not start IMS export: No script processor slot available "
                    f"after waiting {elapsed:.1f}s. (This usually means the Processor "
                    "service is not running, the Processor failed to start, leaked "
                    "ScriptProcess handles, or too many concurrent starts.)"
                ) from exc

            raise


def _get_script_processor_config(conn):
    """Return script processor config.

    Inputs: `conn` OMERO gateway connection. Output: configuration value.
    """
    if conn is None:
        return None
    if not _can_read_script_config(conn):
        logger.debug("Skipping omero.scripts.processors lookup for non-admin session.")
        return None
    now = time.time()
    checked_at = _PROCESSOR_CONFIG_CACHE["checked_at"]
    if checked_at and now - checked_at < PROCESSOR_CONFIG_CACHE_TTL:
        return _PROCESSOR_CONFIG_CACHE["value"]
    try:
        config_service = conn.c.sf.getConfigService()
        if config_service is None:
            return None
        value = config_service.getConfigValue("omero.scripts.processors")
        if value is None:
            return None
        value = str(value).strip()
        _PROCESSOR_CONFIG_CACHE["value"] = value
        _PROCESSOR_CONFIG_CACHE["checked_at"] = now
        return value
    except Exception as exc:
        if _is_security_violation(exc):
            logger.debug(
                "Cannot read omero.scripts.processors due to SecurityViolation. "
                "Use an admin session to check the configured processor count."
            )
        else:
            logger.exception(
                "Failed to read omero.scripts.processors configuration value"
            )
        return None


def _can_read_script_config(conn) -> bool:
    """Return whether read script config.

    Inputs: `conn`. Output: `bool`.
    """
    if conn is None:
        return False
    is_admin = getattr(conn, "isAdmin", None)
    if callable(is_admin):
        try:
            return bool(is_admin())
        except Exception:
            logger.exception("Failed to determine OMERO admin status for config read")
            return False
    return True


def _get_node_descriptors_config(conn):
    """Return node descriptors config.

    Inputs: `conn`. Output: `value` or None.
    """
    if conn is None:
        return None
    if not _can_read_script_config(conn):
        logger.debug(
            "Skipping omero.server.nodedescriptors lookup for non-admin session."
        )
        return None
    try:
        config_service = conn.c.sf.getConfigService()
        if config_service is None:
            return None
        value = config_service.getConfigValue("omero.server.nodedescriptors")
        if value is None:
            return None
        value = str(value).strip()
        if not value:
            return None
        return value
    except Exception as exc:
        if _is_security_violation(exc):
            logger.debug(
                "Cannot read omero.server.nodedescriptors due to SecurityViolation. "
                "Use an admin session to check node descriptor configuration."
            )
        else:
            logger.exception(
                "Failed to read omero.server.nodedescriptors configuration value"
            )
        return None


def _format_script_exception(exc: Exception) -> str:
    """Format the script exception.

    Inputs: `exc` (Exception). Output: `str`.
    """
    if _is_no_processor_available(exc):
        return (
            "No OMERO script processor is available to run IMS export. "
            "Start OMERO.script processors or increase omero.scripts.processors."
        )
    return str(exc)


def _is_security_violation(exc: Exception) -> bool:
    """Return whether security violation.

    Inputs: `exc`. Output: `bool`.
    """
    for err in _iter_exception_chain(exc):
        name = err.__class__.__name__
        if name == "SecurityViolation":
            return True
        message = str(err)
        if "SecurityViolation" in message:
            return True
    return False


def _collect_exception_types(candidate: object) -> tuple[type[BaseException], ...]:
    """Collect the exception types.

    Inputs: `candidate` (object). Output: `tuple[type[BaseException], ...]`.
    """
    if isinstance(candidate, type):
        if issubclass(candidate, BaseException):
            return (candidate,)
        return ()
    if not isinstance(candidate, tuple):
        return ()

    exception_types: list[type[BaseException]] = []
    for item in candidate:
        if isinstance(item, type) and issubclass(item, BaseException):
            exception_types.append(item)
    return tuple(exception_types)


def _is_no_processor_available(exc: Exception) -> bool:
    """Return whether no processor available.

    Inputs: `exc`. Output: `bool`.
    """
    no_processor_types = _collect_exception_types(
        getattr(omero, "NoProcessorAvailable", None)
    )
    for err in _iter_exception_chain(exc):
        if no_processor_types and isinstance(err, no_processor_types):
            return True
        name = err.__class__.__name__
        if name == "NoProcessorAvailable":
            return True
        message = str(err)
        if "NoProcessorAvailable" in message:
            return True
        if "No processor available" in message:
            return True
    return False


def _iter_exception_chain(exc: Exception) -> Iterator[BaseException]:
    """Iterate over the exception chain.

    Inputs: `exc` (Exception). Output: `Iterator[BaseException]`.
    """
    seen = set()
    current: BaseException | None = exc
    while current and id(current) not in seen:
        seen.add(id(current))
        yield current
        if current.__cause__ is not None:
            current = current.__cause__
            continue
        current = current.__context__


def _extract_job_id(job):
    """Extract the job ID.

    Inputs: `job`. Output: `int`.
    """
    if job is None:
        return None
    job_id = _unwrap_rtype(job)
    if isinstance(job_id, (int, str)):
        try:
            return int(job_id)
        except (TypeError, ValueError) as exc:
            logger.debug(
                "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
            )
    if isinstance(job_id, dict):
        for key in ("job_id", "jobId", "id", "JobId", "JobID"):
            if key in job_id:
                try:
                    return int(_unwrap_rtype(job_id[key]))
                except (TypeError, ValueError):
                    continue
    if isinstance(job_id, (list, tuple)) and job_id:
        for entry in job_id:
            try:
                return int(_unwrap_rtype(entry))
            except (TypeError, ValueError):
                continue

    def _get_attr_value(obj, attr_name):
        """Return attr value.

        Inputs: `obj`, `attr_name`. Output: get attr value result.
        """
        attr = getattr(obj, attr_name, None)
        if attr is None:
            return None
        try:
            return attr() if callable(attr) else attr
        except Exception:
            return None

    for attr_name in (
        "getJobId",
        "get_job_id",
        "jobId",
        "job_id",
        "getId",
        "get_id",
        "id",
        "value",
        "getValue",
    ):
        value = _get_attr_value(job_id, attr_name)
        if value is None:
            continue
        try:
            return int(_unwrap_rtype(value))
        except (TypeError, ValueError):
            continue
    return None


def _get_job_state_and_outputs(conn, job_id):
    """Try several ways to get job state/outputs across OMERO versions.

    Inputs: `conn`, `job_id`. Output: tuple.

    Returns (state, outputs_dict_or_None).
    """
    for svc in _get_script_services(conn):
        # 1) Dedicated methods (if available)
        for state_m, out_m in (
            ("getJobStatus", "getJobOutputs"),
            ("getJobInfo", "getJobOutputs"),
            ("get_job_status", "get_job_outputs"),
        ):
            state_fn = getattr(svc, state_m, None)
            out_fn = getattr(svc, out_m, None)
            if state_fn and out_fn:
                try:
                    state = state_fn(job_id)
                    outputs = out_fn(job_id)
                    logger.debug(
                        "Job %s state via %s/%s: %s outputs=%s",
                        job_id,
                        state_m,
                        out_m,
                        state,
                        _serialize_outputs(outputs),
                    )
                    return str(_unwrap_rtype(state)), outputs
                except Exception as exc:
                    logger.debug(
                        "Suppressed non-fatal exception in imaris_service.py",
                        exc_info=exc,
                    )

        # 1b) Outputs-only fallback (some versions expose getJobOutputs without status)
        out_fn = getattr(svc, "getJobOutputs", None) or getattr(
            svc, "get_job_outputs", None
        )
        if out_fn:
            try:
                outputs = out_fn(job_id)
                if outputs:
                    logger.debug(
                        "Job %s outputs via outputs-only path: %s",
                        job_id,
                        _serialize_outputs(outputs),
                    )
                    return "FINISHED", outputs
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
                )

        # 2) Older pattern: getJobs() returns job objects with .id/.status.
        get_jobs = getattr(svc, "getJobs", None)
        if get_jobs:
            try:
                jobs = get_jobs()
                for j in jobs:
                    try:
                        jid = _unwrap_rtype(
                            getattr(getattr(j, "id", None), "val", None)
                        )
                        if jid is None and hasattr(getattr(j, "id", None), "val"):
                            jid = j.id.val
                        if str(jid) == str(job_id):
                            status = _unwrap_rtype(
                                getattr(getattr(j, "status", None), "val", None)
                            ) or _unwrap_rtype(getattr(j, "status", None))
                            # Outputs usually via getJobOutputs, but if missing we return None
                            outputs = None
                            out_fn = getattr(svc, "getJobOutputs", None)
                            if out_fn:
                                try:
                                    outputs = out_fn(job_id)
                                except Exception:
                                    outputs = None
                            logger.debug(
                                "Job %s state via getJobs(): %s outputs=%s",
                                job_id,
                                status,
                                _serialize_outputs(outputs),
                            )
                            return str(status), outputs
                    except Exception:
                        logger.debug("Failed to query job state via getJobs()")
                        continue
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
                )

    return None, None


def _wait_for_process(proc, timeout):
    """Wait for the for process.

    Inputs: `proc`, `timeout` timeout seconds. Output: `tuple`.
    """
    deadline = time.time() + timeout
    last_state = None
    try:
        while time.time() < deadline:
            try:
                last_state = _normalize_process_poll_result(proc.poll())
            except Exception:
                last_state = None
            if last_state:
                break
            time.sleep(EXPORT_POLL_INTERVAL)
        outputs = None
        if last_state:
            try:
                outputs = proc.getResults(0)
            except Exception:
                outputs = None
        logger.debug(
            "Process wait completed state=%s outputs=%s",
            last_state,
            _serialize_outputs(outputs),
        )
        return last_state, outputs
    finally:
        _detach_script_process(proc, reason="process wait completed")


def _normalize_job_state(state):
    """Normalize the job state.

    Inputs: `state`. Output: `upper` result.
    """
    if state is None:
        return None
    try:
        if hasattr(state, "val"):
            state = state.val
    except Exception as exc:
        logger.debug(
            "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
        )
    try:
        if hasattr(state, "getValue"):
            state = state.getValue()
    except Exception as exc:
        logger.debug(
            "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
        )
    try:
        if hasattr(state, "name"):
            state = state.name
    except Exception as exc:
        logger.debug(
            "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
        )
    try:
        state = str(state).strip()
    except Exception:
        return None
    if not state:
        return None
    return state.upper()


def _normalize_process_poll_result(result):
    """Map an OMERO ``Process.poll`` result to a terminal state.

    Inputs: an OMERO ``RInt`` return code, raw integer, compatible textual state,
    or ``None`` while the process is running. Output: normalized state or ``None``.
    """
    if result is None:
        return None

    value = _unwrap_rtype(result)
    if isinstance(value, int):
        return "FINISHED" if value == 0 else "FAILED"

    normalized = _normalize_job_state(value)
    if normalized and re.fullmatch(r"[+-]?\d+", normalized):
        return "FINISHED" if int(normalized) == 0 else "FAILED"
    return normalized


def _detach_script_process(proc, reason=""):
    """Detach a launched IMS export process from the request lifecycle.

    Inputs: `proc`, `reason`. Output: None.
    """
    if proc is None:
        return
    close = getattr(proc, "close", None)
    if not callable(close):
        return
    try:
        close(True)
        if reason:
            logger.debug("Detached ScriptProcess (%s).", reason)
        return
    except TypeError as exc:
        logger.debug(
            "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
        )
    except Exception:
        logger.exception("Failed to detach ScriptProcess (%s).", reason)
        return

    try:
        close()
        if reason:
            logger.debug("Closed ScriptProcess (%s).", reason)
    except Exception:
        logger.exception("Failed to close ScriptProcess (%s).", reason)


def _extract_output_value(outputs, key):
    """Extract the output value.

    Inputs: `outputs`, `key` lookup key. Output: `_unwrap_rtype` result.
    """
    if outputs is None:
        return None
    v = outputs.get(key) if isinstance(outputs, dict) else None
    if v is None:
        return None
    return _unwrap_rtype(v)


def _infer_finished_from_outputs(outputs):
    """Infer the finished from outputs.

    Inputs: `outputs`. Output: `bool`.
    """
    if not isinstance(outputs, dict):
        return False
    for key in ("Export_Path", "File_Annotation_Id", "Export_Name"):
        if _extract_output_value(outputs, key):
            return True
    return False


def _raw_file_generator(store, size, chunk_size=8 * 1024 * 1024):
    """Return the raw file generator.

    Inputs: `store`, `size`, `chunk_size`. Output: iterator of yielded items.
    """
    offset = 0
    try:
        while True:
            if size is not None and offset >= size:
                break
            to_read = chunk_size if size is None else min(chunk_size, size - offset)
            data = store.read(offset, to_read)
            if not data:
                break
            if isinstance(data, memoryview):
                data = data.tobytes()
            yield data
            offset += len(data)
    finally:
        try:
            store.close()
        except Exception as exc:
            logger.debug(
                "Suppressed non-fatal exception in imaris_service.py", exc_info=exc
            )


def _sanitize_filename(filename, fallback="export.ims"):
    """Sanitize the filename.

    Inputs: `filename`, `fallback`. Output: `safe_name`.
    """
    if not filename:
        return fallback
    safe_name = str(filename).rsplit("/", 1)[-1]
    safe_name = re.sub(r"[\x00-\x1f\x7f]+", "", safe_name)
    safe_name = safe_name.replace("/", "_").replace("\\", "_")
    safe_name = safe_name.strip().strip(". ")
    if not safe_name:
        return fallback
    return safe_name


def _response_from_file_annotation(conn, file_ann_id, filename_fallback=None):
    """Return the response from file annotation.

    Inputs: `conn` OMERO gateway connection, `file_ann_id`, `filename_fallback`. Output:
    response object.
    """
    try:
        file_ann_id = int(file_ann_id)
    except (TypeError, ValueError):
        return None

    file_ann = conn.getObject("FileAnnotation", file_ann_id)
    if not file_ann:
        return None

    original_file = file_ann.getFile()
    if not original_file:
        return None

    name = None
    size = None
    try:
        name = original_file.getName()
    except Exception:
        name = None
    try:
        size = original_file.getSize()
    except Exception:
        size = None

    name = _sanitize_filename(
        _unwrap_rtype(name) or filename_fallback or "export.ims",
        fallback=filename_fallback or "export.ims",
    )
    try:
        size = int(_unwrap_rtype(size)) if size is not None else None
    except (TypeError, ValueError):
        size = None

    store = conn.c.sf.createRawFileStore()
    store.setFileId(int(_unwrap_rtype(original_file.getId())))
    from django.http import StreamingHttpResponse

    response = StreamingHttpResponse(
        _raw_file_generator(store, size),
        content_type="application/octet-stream",
    )
    if size is not None:
        response["Content-Length"] = str(size)
    response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


def _bool_from_request(value):
    """Return the bool from request.

    Inputs: `value` input value. Output: `bool`.
    """
    if value is None:
        return None
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _safe_download_roots() -> Iterator[str]:
    """Yield real filesystem roots allowed for connector download responses.

    Inputs: none. Output: iterator of real path strings.
    """
    roots = [EXPORT_ROOT]
    try:
        roots.append(str(get_ome_tiff_staging_root(create=False)))
    except Exception:
        logger.debug("OME-TIFF staging root unavailable for download validation.")
    seen: set[str] = set()
    for root in roots:
        try:
            real_root = os.path.realpath(str(root))
        except (TypeError, ValueError, OSError):
            continue
        if real_root in seen:
            continue
        seen.add(real_root)
        yield real_root


def _path_is_under_root(path_value: str, root_value: str) -> bool:
    """Return whether a real path is under a real root.

    Inputs: path and root. Output: bool.
    """
    return path_value == root_value or path_value.startswith(root_value + os.sep)


def _safe_download_path(path_value):
    """Return a normalized path only when it is in an allowed download root.

    Inputs: export path. Output: normalized path string or None.
    """
    try:
        export_path = os.path.realpath(str(path_value))
    except (TypeError, ValueError, OSError):
        return None
    for root in _safe_download_roots():
        if _path_is_under_root(export_path, root):
            return export_path
    return None


def _safe_export_path(path_value):
    """Recognize only single-attempt outputs. Older shared names can be reused.

    Inputs: candidate path. Output: validated attempt path or None.
    """
    if not path_value:
        return None
    try:
        candidate = Path(os.path.realpath(str(path_value)))
        if candidate != Path(path_value):
            return None
        if candidate.name.endswith(".ome.tif"):
            root = get_ome_tiff_staging_root(create=False)
            layout = r"image_[0-9]+/source/export-[0-9a-f]{32}/[^/]+\.ome\.tif"
        else:
            root = Path(EXPORT_ROOT)
            layout = r"image_[0-9]+/export-[0-9a-f]{32}/[^/]+\.ims"
        relative = candidate.relative_to(os.path.realpath(root))
        return candidate if re.fullmatch(layout, relative.as_posix()) else None
    except (TypeError, ValueError, OSError):
        return None


def _remove_export_file(path_value):
    """Discard one known result; leave siblings and nonempty directories alone.

    Inputs: task result. Output: only that attempt's output is removed.
    """
    candidate = _safe_export_path(path_value)
    if candidate is None:
        return False
    try:
        candidate.unlink()
    except OSError:
        logger.warning("Could not remove a cancelled export result")
        return False
    with suppress(OSError):
        candidate.parent.rmdir()
    return True


def _build_download_response(conn, outputs, export_name=None):
    """Build the download response.

    Inputs: `conn` OMERO gateway connection, `outputs`, `export_name`. Output: Django
    `HttpResponse`.
    """
    from django.http import FileResponse, HttpResponse

    export_path = _extract_output_value(outputs or {}, "Export_Path")
    export_name = export_name or _extract_output_value(outputs or {}, "Export_Name")
    file_ann_id = _extract_output_value(outputs or {}, "File_Annotation_Id")
    logger.debug(
        "Building IMS download response export_path=%s export_name=%s file_ann_id=%s",
        export_path,
        export_name,
        file_ann_id,
    )

    if export_path:
        safe_export_path = _safe_download_path(export_path)
        if safe_export_path and os.path.isfile(safe_export_path):
            filename = _sanitize_filename(
                export_name or os.path.basename(safe_export_path),
                fallback=os.path.basename(safe_export_path),
            )
            response = FileResponse(
                open(safe_export_path, "rb"),
                as_attachment=True,
                filename=filename,
            )
            response["Content-Type"] = "application/octet-stream"
            return response

    if file_ann_id:
        response = _response_from_file_annotation(conn, file_ann_id, export_name)
        if response:
            return response

    if not export_path:
        logger.error("IMS export outputs missing Export_Path and File_Annotation_Id")
        return HttpResponse("IMS export did not return a file path.", status=500)
    safe_export_path = _safe_download_path(export_path)
    if safe_export_path and not os.path.exists(safe_export_path):
        logger.error("IMS export path not found on server: %s", export_path)
        return HttpResponse("IMS export file not found on server.", status=404)
    logger.error("IMS export path invalid: %s", export_path)
    return HttpResponse("IMS export path is invalid.", status=500)
