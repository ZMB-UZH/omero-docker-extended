from __future__ import annotations

import csv
import fcntl
import grp
import io
import json
import math
import os
import pwd
import re
import stat
import tempfile
import threading
from collections.abc import Iterator
from copy import deepcopy
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


def getpwuid(uid: int) -> Any:
    """Return the POSIX passwd entry for a uid.

    Inputs: numeric `uid`. Output: passwd entry. Raises: KeyError when unavailable.
    """
    return pwd.getpwuid(uid)


def getgrgid(gid: int) -> Any:
    """Return the POSIX group entry for a gid.

    Inputs: numeric `gid`. Output: group entry. Raises: KeyError when unavailable.
    """
    return grp.getgrgid(gid)


DEFAULT_STATE_PATH = "/OMERO/.admin-tools/group-quotas.json"
DEFAULT_ENFORCER_MARKER_PATH = "/OMERO/.admin-tools/quota-enforcer-installed"
DEFAULT_OMERO_DATA_DIR = "/OMERO"
DEFAULT_MANAGED_REPOSITORY_SUBDIR = "ManagedRepository"
MAX_QUOTA_BLOCKS = (1 << 53) - 1
BLOCKS_PER_GB = 1024 * 1024
DEFAULT_LOG_LIMIT = 200
EXPECTED_MANAGED_REPOSITORY_PREFIX = "%group%//%user%/"
_LEGACY_MANAGED_REPOSITORY_PREFIX = "%group%/%user%/"
STATE_SCHEMA_VERSION = 1
STATE_SCHEMA_VERSION_KEY = "state_schema_version"
AUTO_GROUP_QUOTA_ENV = "ADMIN_TOOLS_AUTO_SET_DEFAULT_GROUP_QUOTA"
DEFAULT_GROUP_QUOTA_ENV = "ADMIN_TOOLS_DEFAULT_GROUP_QUOTA_GB"
MIN_GROUP_QUOTA_ENV = "ADMIN_TOOLS_MIN_QUOTA_GB"
_RECONCILE_LOCK = threading.Lock()


@dataclass(frozen=True)
class FilesystemInfo:
    """Filesystem metadata for the managed repository root."""

    fs_type: str
    mount_point: str
    source: str


class QuotaError(RuntimeError):
    """Quota configuration, validation or persistence failed."""


class InvalidQuota(QuotaError):
    """The submitted quota or group cannot be accepted."""


class QuotaConflict(QuotaError):
    """Another administrator changed the group after it was loaded."""


QuotaUpdate = tuple[str, object] | tuple[str, object, object]


def _now_iso() -> str:
    """Return the current UTC timestamp as ISO text.

    Inputs: none. Output: `str`.
    """
    return datetime.now(timezone.utc).isoformat()


def quota_state_path() -> Path:
    """Return quota state path from environment.

    Inputs: none. Output: `Path`.
    """
    return Path(
        os.environ.get("ADMIN_TOOLS_QUOTA_STATE_PATH", DEFAULT_STATE_PATH)
    ).expanduser()


def _required_env(name: str) -> str:
    """Return the required environment.

    Inputs: `name` (str) name. Output: `str`. Raises: QuotaError when validation or
    external operations fail.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        raise QuotaError(f"Missing required environment variable: {name}")
    return value


def _parse_bool_env(name: str) -> bool:
    """Parse and validate the bool env input.

    Inputs: `name` (str) name. Output: `bool`. Raises: QuotaError when validation or
    external operations fail.
    """
    raw_value = _required_env(name).lower()
    if raw_value in {"1", "true", "yes", "on"}:
        return True
    if raw_value in {"0", "false", "no", "off"}:
        return False
    raise QuotaError(
        f"Invalid {name} value {raw_value!r}; expected one of: true/false, 1/0, yes/no, on/off."
    )


def _parse_quota_env(name: str) -> float:
    """Parse and validate the quota env input.

    Inputs: `name` (str) name. Output: `float`. Raises: QuotaError when validation or
    external operations fail.
    """
    raw_value = _required_env(name)
    try:
        parsed = float(raw_value)
    except ValueError as exc:
        raise QuotaError(
            f"Invalid {name} value; expected a numeric value in GB."
        ) from exc
    if not math.isfinite(parsed) or round(parsed, 3) <= 0:
        raise QuotaError(f"{name} must be greater than 0.")
    if round(parsed, 3) * BLOCKS_PER_GB > MAX_QUOTA_BLOCKS:
        raise QuotaError(f"{name} exceeds the supported quota range.")
    return round(parsed, 3)


def min_quota_gb() -> float:
    """Return minimum allowed quota in GB from environment.

    Inputs: none. Output: `float`.
    """
    return _parse_quota_env(MIN_GROUP_QUOTA_ENV)


def default_group_quota_gb() -> float:
    """Return default quota in GB for newly created groups from environment.

    Inputs: none. Output: `float`.
    """
    return _parse_quota_env(DEFAULT_GROUP_QUOTA_ENV)


def auto_set_default_group_quota_enabled() -> bool:
    """Return whether new OMERO groups should automatically receive default quotas.

    Inputs: none. Output: `bool`.
    """
    return _parse_bool_env(AUTO_GROUP_QUOTA_ENV)


def is_quota_enforcement_available() -> bool:
    """Return True when the host-side quota enforcer is installed.

    Inputs: none. Output: `bool`.

    The installer writes a marker file on the shared /OMERO volume when
    ext4 project quota support is confirmed and the systemd timer is
    installed.  The absence of this file means the host filesystem does
    not support quotas or the enforcer was never installed.
    """
    marker_path = quota_enforcer_marker_path()
    return marker_path.is_file()


def quota_enforcer_marker_path() -> Path:
    """Return host-side quota enforcer marker path from environment.

    Inputs: none. Output: `Path`.
    """
    return Path(
        os.environ.get(
            "ADMIN_TOOLS_QUOTA_ENFORCER_MARKER_PATH",
            DEFAULT_ENFORCER_MARKER_PATH,
        )
    )


def _safe_username(uid: int) -> str:
    """Return safe username.

    Inputs: `uid`. Output: `str`.
    """
    try:
        return getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def _safe_groupname(gid: int) -> str:
    """Return safe groupname.

    Inputs: `gid`. Output: `str`.
    """
    try:
        return getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def _path_access_summary(path: Path) -> Dict[str, object]:
    """Return deterministic access diagnostics for an on-disk path.

    Inputs: `path`. Output: `Dict[str, object]`.
    """
    uid_func = getattr(os, "geteuid", getattr(os, "getuid", lambda: 0))
    gid_func = getattr(os, "getegid", getattr(os, "getgid", lambda: 0))
    uid = uid_func()
    gid = gid_func()
    summary: Dict[str, object] = {
        "path": str(path),
        "exists": path.exists(),
        "is_directory": path.is_dir(),
        "writable": os.access(path, os.W_OK),
        "executable": os.access(path, os.X_OK),
        "effective_uid": uid,
        "effective_user": _safe_username(uid),
        "effective_gid": gid,
        "effective_group": _safe_groupname(gid),
    }
    if path.exists():
        stat_result = path.stat()
        summary.update(
            {
                "owner_uid": stat_result.st_uid,
                "owner_user": _safe_username(stat_result.st_uid),
                "owner_gid": stat_result.st_gid,
                "owner_group": _safe_groupname(stat_result.st_gid),
                "mode_octal": f"{stat_result.st_mode & 0o7777:04o}",
            }
        )
    return summary


def managed_group_root() -> Path:
    """Return the omero managed repository group root from environment value exposed by this
    OMERO-compatible object.

    Inputs: none. Output: `Path`.
    """
    configured = os.environ.get("ADMIN_TOOLS_MANAGED_GROUP_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    managed_dir = os.environ.get("CONFIG_omero_managed_dir", "").strip()
    if managed_dir:
        managed_path = Path(managed_dir).expanduser()
        if managed_path.is_absolute():
            return managed_path
    omero_data_dir = os.environ.get("OMERO_DATA_DIR", DEFAULT_OMERO_DATA_DIR).strip()
    if not omero_data_dir:
        omero_data_dir = DEFAULT_OMERO_DATA_DIR
    if managed_dir:
        return Path(omero_data_dir).expanduser() / managed_dir
    return Path(omero_data_dir).expanduser() / DEFAULT_MANAGED_REPOSITORY_SUBDIR


def resolve_managed_group_root(_known_groups: Sequence[str]) -> Tuple[Path, str]:
    """Return configured managed repository root without fallback resolution.

    Inputs: `_known_groups`. Output: `Tuple[Path, str]`.
    """
    group_root = managed_group_root()
    if group_root.exists() and group_root.is_dir():
        return group_root, "using configured managed repository root"
    return group_root, "configured managed repository root does not exist"


def _is_safe_managed_repository_root(path: Path) -> Tuple[bool, str]:
    """Return whether safe managed repository root.

    Inputs: `path`. Output: `Tuple[bool, str]`.
    """
    try:
        resolved = path.resolve()
    except FileNotFoundError:
        resolved = path

    if not path.exists() or not path.is_dir():
        return False, "path does not exist or is not a directory"

    omero_data_root = Path(
        os.environ.get("OMERO_DATA_DIR", DEFAULT_OMERO_DATA_DIR).strip()
        or DEFAULT_OMERO_DATA_DIR
    ).expanduser()
    omero_root = omero_data_root.resolve()
    try:
        resolved.relative_to(omero_root)
    except ValueError:
        if resolved != omero_root:
            return False, f"path must be within {omero_root} mount"

    return True, ""


def _ensure_parent(path: Path) -> None:
    """Ensure the parent.

    Inputs: `path` (Path) path. Output: None.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _assert_quota_state_path_safe(path)


def _assert_not_symlink(path: Path, label: str) -> None:
    """Reject symlinks in quota metadata paths.

    Inputs: `path`, `label`. Output: None. Raises: QuotaError on unsafe paths.
    """
    try:
        is_symlink = path.is_symlink()
    except OSError as exc:
        raise QuotaError(f"Could not inspect {label}: {path}") from exc
    if is_symlink:
        raise QuotaError(f"{label} must not be a symlink: {path}")


def _assert_not_world_writable(path: Path, label: str) -> None:
    """Reject world-writable quota metadata files or directories.

    Inputs: `path`, `label`. Output: None. Raises: QuotaError on unsafe modes.
    """
    try:
        mode = stat.S_IMODE(path.stat(follow_symlinks=False).st_mode)
    except OSError as exc:
        raise QuotaError(f"Could not inspect {label}: {path}") from exc
    if mode & stat.S_IWOTH:
        raise QuotaError(f"{label} must not be world-writable: {path} ({mode:04o})")


def _assert_quota_state_path_safe(path: Path) -> None:
    """Validate quota state storage before reading or writing it.

    Inputs: `path`. Output: None. Raises: QuotaError on unsafe paths.
    """
    parent = path.parent
    _assert_not_symlink(parent, "Quota state directory")
    _assert_not_symlink(path, "Quota state file")
    if parent.exists():
        if not parent.is_dir():
            raise QuotaError(f"Quota state parent is not a directory: {parent}")
        _assert_not_world_writable(parent, "Quota state directory")

    if path.exists():
        if not path.is_file():
            raise QuotaError(f"Quota state path is not a regular file: {path}")
        _assert_not_world_writable(path, "Quota state file")


@contextmanager
def _locked_state(path: Path) -> Iterator[None]:
    """Serialize quota read-modify-write transactions across runtime processes.

    Inputs: `path`, the configured state file. Output: locked context. Raises:
    QuotaError when lock validation, acquisition, or storage I/O fails.
    """
    with _RECONCILE_LOCK:
        _ensure_parent(path)
        lock_path = path.with_suffix(f"{path.suffix}.lock")
        try:
            descriptor = os.open(
                lock_path,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            )
            with os.fdopen(descriptor, "r+") as handle:
                metadata = os.fstat(handle.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                    raise QuotaError("Quota state lock must be a single regular file.")
                if stat.S_IMODE(metadata.st_mode) != 0o600:
                    raise QuotaError("Quota state lock permissions must be 0600.")
                # Never unlink this sidecar: all writers must lock the same inode.
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                yield
        except OSError as exc:
            raise QuotaError(
                "Quota state storage is unavailable; existing state was retained."
            ) from exc


def _fresh_state() -> Dict[str, object]:
    """Return a blank quota state dict.

    Inputs: none. Output: `Dict[str, object]`.
    """
    return {
        STATE_SCHEMA_VERSION_KEY: STATE_SCHEMA_VERSION,
        "quotas_gb": {},
        "logs": [],
    }


def _load_state(path: Path) -> Dict[str, object]:
    """Load the state.

    Inputs: `path` (Path) path. Output: `Dict[str, object]`. Raises: QuotaError when validation
    or the called operation fails.
    """
    _assert_quota_state_path_safe(path)
    if not path.exists():
        return _fresh_state()
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        raise QuotaError(
            "Quota state is empty; restore or explicitly initialize it before updating quotas."
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise QuotaError(
            "Quota state contains invalid JSON; existing state was retained."
        ) from exc
    if not isinstance(data, dict):
        raise QuotaError(
            "Quota state must contain a JSON object; existing state was retained."
        )
    schema_version = data.get(STATE_SCHEMA_VERSION_KEY)
    if schema_version is None:
        data[STATE_SCHEMA_VERSION_KEY] = STATE_SCHEMA_VERSION
    elif type(schema_version) is not int or schema_version != STATE_SCHEMA_VERSION:
        raise QuotaError(
            "Unsupported quota state schema version "
            f"{schema_version!r}; expected {STATE_SCHEMA_VERSION}."
        )
    if "quotas_gb" not in data:
        raise QuotaError(
            "Quota state is missing quotas_gb; existing state was retained."
        )
    data.setdefault("logs", [])
    return data


def _write_state(path: Path, state: Dict[str, object]) -> None:
    """Write the state.

    Inputs: `path` (Path) path, `state` (Dict[str, object]). Output: None. Raises:
    QuotaError when validation or the called operation fails.
    """
    state[STATE_SCHEMA_VERSION_KEY] = STATE_SCHEMA_VERSION
    _ensure_parent(path)
    serialized = json.dumps(state, indent=2, sort_keys=True, allow_nan=False)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as exc:
        raise QuotaError(
            "Quota state could not be persisted atomically. Check runtime ownership "
            "and write permissions on the state file and its directory."
        ) from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _append_log(state: Dict[str, object], level: str, message: str) -> None:
    """Append the log.

    Inputs: `state` (Dict[str, object]), `level` (str), `message` (str). Output: None.
    Raises: TypeError when validation or the called operation fails.
    """
    logs = state.setdefault("logs", [])
    if not isinstance(logs, list):
        raise TypeError(f"Expected 'logs' to be a list, got {type(logs).__name__}")
    if (
        level == "info"
        and logs
        and isinstance(logs[-1], dict)
        and logs[-1].get("level") == "info"
        and logs[-1].get("message") == message
    ):
        return
    logs.append({"timestamp": _now_iso(), "level": level, "message": message})
    if len(logs) > DEFAULT_LOG_LIMIT:
        del logs[: len(logs) - DEFAULT_LOG_LIMIT]


def _reconcile_event_cache(state: Dict[str, object]) -> Dict[str, str]:
    """Return the reconcile event cache.

    Inputs: `state` (Dict[str, object]). Output: `Dict[str, str]`.
    """
    cache = state.setdefault("_reconcile_event_cache", {})
    if not isinstance(cache, dict):
        cache = {}
        state["_reconcile_event_cache"] = cache
    # JSON object keys are strings. Rebuilding this map for each group
    # turned a single reconciliation pass into a quadratic operation.
    return cache


def _append_reconcile_event(
    state: Dict[str, object],
    *,
    event_key: str,
    level: str,
    message: str,
) -> None:
    """Append the reconcile event.

    Inputs: `state` (Dict[str, object]), `event_key` (str), `level` (str), `message`
    (str). Output: None.
    """
    cache = _reconcile_event_cache(state)
    cache_value = f"{level}|{message}"
    if level != "warning" and cache.get(event_key) == cache_value:
        return
    cache[event_key] = cache_value
    _append_log(state, level, message)


def _prune_reconcile_event_cache(
    state: Dict[str, object], valid_keys: Sequence[str]
) -> None:
    """Prune stale storage-quota reconcile events from the in-memory cache.

    Inputs: `state` (Dict[str, object]), `valid_keys` (Sequence[str]). Output: None.
    """
    cache = _reconcile_event_cache(state)
    valid = {str(key) for key in valid_keys}
    stale_keys = [key for key in cache if key not in valid]
    for key in stale_keys:
        del cache[key]


def _normalize_group(value: str) -> str:
    """Normalize the group.

    Inputs: `value` (str) input value. Output: `str`. Raises: QuotaError when validation or the
    called operation fails.
    """
    if not isinstance(value, str):
        raise InvalidQuota("Group name must be a string")
    group_name = value.strip()
    if not group_name:
        raise InvalidQuota("Group name must not be empty")
    if (
        group_name != value
        or group_name in {".", ".."}
        or "/" in group_name
        or not group_name.isprintable()
    ):
        raise InvalidQuota("Invalid group name")
    return group_name


def _normalize_quota_gb(value: object) -> Optional[float]:
    """Normalize the quota gb.

    Inputs: `value` (object) input value. Output: `Optional[float]`. Raises: QuotaError
    when validation or the called operation fails.
    """
    minimum_quota_gb = min_quota_gb()
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise InvalidQuota(f"Invalid quota value: {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidQuota("Invalid quota value: expected a number.") from exc
    if not math.isfinite(number):
        raise InvalidQuota("Invalid quota value: expected a finite number.")
    if number < minimum_quota_gb:
        minimum = f"{minimum_quota_gb:.3f}".removesuffix("0")
        raise InvalidQuota(f"Quota value must be at least {minimum} GB")
    rounded = round(number, 3)
    if rounded * BLOCKS_PER_GB > MAX_QUOTA_BLOCKS:
        raise InvalidQuota("Quota exceeds the supported block range")
    return rounded


def managed_repository_template() -> str:
    """Return the omero managed repository template for compatibility checks value exposed by
    this OMERO-compatible object.

    Inputs: none. Output: `str`.
    """
    return os.environ.get("CONFIG_omero_fs_repo_path", "").strip()


def managed_repository_compatibility() -> Dict[str, object]:
    """Managed repository template prefix for group-quota safety.

    Inputs: none. Output: `Dict[str, object]`.
    """
    template = managed_repository_template()
    compatible = template.startswith(
        (EXPECTED_MANAGED_REPOSITORY_PREFIX, _LEGACY_MANAGED_REPOSITORY_PREFIX)
    )
    return {
        "template": template,
        "expected_prefix": EXPECTED_MANAGED_REPOSITORY_PREFIX,
        "is_compatible": compatible,
    }


def detect_filesystem(path: Path) -> FilesystemInfo:
    """Detect Linux filesystem type and mountpoint for a path.

    Inputs: `path`. Output: `FilesystemInfo`.
    """
    mounts_path = Path("/proc/mounts")
    resolved = path.resolve()
    if not mounts_path.exists():
        return FilesystemInfo(fs_type="unknown", mount_point="", source="")

    best_match: Optional[Tuple[str, str, str]] = None
    for line in mounts_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        source, mount_point, fs_type = parts[:3]
        # /proc/mounts escapes whitespace and literal backslashes as octal sequences.
        mount_point = re.sub(
            r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), mount_point
        )
        mount_path = Path(mount_point)
        try:
            resolved.relative_to(mount_path)
        except ValueError:
            continue
        if best_match is None or len(mount_point) > len(best_match[1]):
            best_match = (source, mount_point, fs_type)

    if best_match is None:
        return FilesystemInfo(fs_type="unknown", mount_point="", source="")
    return FilesystemInfo(
        source=best_match[0],
        mount_point=best_match[1],
        fs_type=best_match[2],
    )


def _is_group_folder_available(group_path: Path) -> bool:
    """Return whether group folder available.

    Inputs: `group_path`. Output: `bool`.
    """
    return not group_path.is_symlink() and group_path.is_dir()


def _can_manage_group_directories(group_root: Path) -> bool:
    """Return whether manage group directories.

    Inputs: `group_root`. Output: `bool`.
    """
    return os.access(group_root, os.W_OK | os.X_OK)


def upsert_quotas(
    updates: Sequence[QuotaUpdate], source: str = "ui"
) -> Dict[str, object]:
    """Apply a batch atomically, optionally comparing previously displayed limits.

    Inputs: (group, value[, expected value]) edits. Output: committed quota state.
    An omitted expected value preserves the existing unconditional API for CSV
    and older clients. Explicit None means the group had no quota.
    """
    path = quota_state_path()
    with _locked_state(path):
        state = _load_state(path)
        quotas = state.setdefault("quotas_gb", {})
        if not isinstance(quotas, dict):
            raise TypeError(
                f"Expected 'quotas_gb' to be a dict, got {type(quotas).__name__}"
            )
        changed = False
        seen: set[str] = set()
        for update in updates:
            group_name = _normalize_group(update[0])
            if group_name in seen:
                raise InvalidQuota("Multiple changes to the same group")
            seen.add(group_name)
            quota_gb = _normalize_quota_gb(update[1])
            if len(update) == 3:
                expected = update[2]
                if expected is not None and type(expected) not in (int, float):
                    raise InvalidQuota("Expected a numeric previous quota or null")
                current = quotas.get(group_name)
                if isinstance(current, str):
                    try:
                        current = float(current)
                    except ValueError as exc:
                        raise QuotaConflict(
                            "Stored quota is not numeric; review the quota log."
                        ) from exc
                if isinstance(current, bool) or current != expected:
                    raise QuotaConflict(
                        "A quota has changed since the page was loaded."
                    )
            if quota_gb is None:
                if group_name in quotas:
                    del quotas[group_name]
                    changed = True
                    _append_log(
                        state,
                        "info",
                        f"Deleted quota for group '{group_name}' (source={source}).",
                    )
                continue

            existing_quota = quotas.get(group_name)
            if existing_quota == quota_gb:
                continue

            quotas[group_name] = quota_gb
            changed = True
            _append_log(
                state,
                "info",
                f"Updated quota for group '{group_name}' to {quota_gb:.3f} GB (source={source}).",
            )

        if changed:
            _write_state(path, state)
        return state


def import_quotas_csv(content: str) -> Dict[str, object]:
    """Inputs: UTF-8 quota template contents. Output: updated state or no changes on error."""
    reader = csv.reader(
        io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True
    )
    updates: List[Tuple[str, object]] = []
    try:
        header = next(reader, None)
        if header is None:
            raise InvalidQuota("CSV file is empty")
        if [value.strip().casefold() for value in header] != ["group", "quota [gb]"]:
            raise InvalidQuota("CSV header must be Group,Quota [GB]")
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            if len(row) < 2:
                raise InvalidQuota(
                    f"CSV row {reader.line_num} must contain at least 2 columns"
                )
            if len(row) > 2:
                raise InvalidQuota(f"CSV row {reader.line_num} has unexpected columns")
            updates.append((row[0], row[1]))
    except csv.Error as exc:
        raise InvalidQuota("Malformed quota CSV") from exc
    if not updates:
        raise InvalidQuota("CSV contains no quota rows")
    return upsert_quotas(updates, source="csv-import")


def quota_csv_template() -> str:
    """Return the csv template text for quota imports value exposed by this OMERO-compatible object.

    Inputs: none. Output: `str`.
    """
    return "Group,Quota [GB]\n"


def list_group_directories(group_root: Path) -> List[str]:
    """Return the group directories.

    Inputs: `group_root` (Path). Output: `List[str]`.
    """
    if not group_root.exists() or not group_root.is_dir():
        return []
    names = [
        entry.name
        for entry in group_root.iterdir()
        if _is_group_folder_available(entry)
    ]
    return sorted(names)


def get_state() -> Dict[str, object]:
    """Return quota state; does not mutate filesystem.

    Inputs: none. Output: `Dict[str, object]`.
    """
    path = quota_state_path()
    state = _load_state(path)
    quotas = state.get("quotas_gb", {})
    if not isinstance(quotas, dict):
        quotas = {}
    logs = state.get("logs", [])
    if not isinstance(logs, list):
        logs = []

    return {
        "quotas_gb": quotas,
        "logs": logs,
        "min_quota_gb": min_quota_gb(),
        "quota_enforcement_available": is_quota_enforcement_available(),
    }


def reconcile_quotas(known_groups: Sequence[str]) -> Dict[str, object]:
    """Reconcile quota definitions with existing directories.

    Inputs: `known_groups` (Sequence[str]). Output: `Dict[str, object]`. Raises:
    QuotaError, TypeError when validation or the called operation fails.
    """
    path = quota_state_path()
    with _locked_state(path):
        state = _load_state(path)
        quotas = state.setdefault("quotas_gb", {})
        if not isinstance(quotas, dict):
            raise TypeError(
                f"Expected 'quotas_gb' to be a dict, got {type(quotas).__name__}"
            )

        previous = deepcopy(state)
        auto_set_default_quota = auto_set_default_group_quota_enabled()
        default_quota_gb = default_group_quota_gb()
        minimum_quota_gb = min_quota_gb()
        if default_quota_gb < minimum_quota_gb:
            raise QuotaError(
                f"{DEFAULT_GROUP_QUOTA_ENV} ({default_quota_gb:.3f}) must be >= "
                f"{MIN_GROUP_QUOTA_ENV} ({minimum_quota_gb:.3f})."
            )

        unsupported = []
        for known_group_name in sorted(set(known_groups)):
            if not re.fullmatch(
                r"[A-Za-z0-9._-]+", known_group_name
            ) or known_group_name in {".", ".."}:
                unsupported.append(known_group_name)
                continue
            if auto_set_default_quota and known_group_name not in quotas:
                quotas[known_group_name] = default_quota_gb
                _append_log(
                    state,
                    "info",
                    (
                        f"Auto-created quota for new group '{known_group_name}' at "
                        f"{default_quota_gb:.3f} GB (source=auto-group-create)."
                    ),
                )

        group_root, root_reason = resolve_managed_group_root(known_groups)
        root_is_safe, root_safety_reason = _is_safe_managed_repository_root(group_root)
        available_groups = (
            set(list_group_directories(group_root)) if root_is_safe else set()
        )
        available_groups.update(set(known_groups))

        filesystem = detect_filesystem(group_root)
        repository_compatibility = managed_repository_compatibility()
        group_root_access = _path_access_summary(group_root)
        enforcer_marker = quota_enforcer_marker_path()
        enforcer_available = is_quota_enforcement_available()

        configured = []
        pending = []
        reconcile_event_keys: List[str] = []

        if not root_is_safe:
            event_key = "global:managed_group_root_unsafe"
            reconcile_event_keys.append(event_key)
            _append_reconcile_event(
                state,
                event_key=event_key,
                level="error",
                message=(
                    "ManagedRepository root is unsafe for quota enforcement: "
                    f"{group_root} ({root_safety_reason}; detection={root_reason})."
                ),
            )

        if not repository_compatibility["is_compatible"]:
            event_key = "global:repository_incompatible"
            reconcile_event_keys.append(event_key)
            _append_reconcile_event(
                state,
                event_key=event_key,
                level="error",
                message=(
                    "ManagedRepository template is incompatible with group quota enforcement. "
                    f"Recommended prefix: {EXPECTED_MANAGED_REPOSITORY_PREFIX}."
                ),
            )

        for group_name, raw_quota in sorted(quotas.items()):
            group_key = f"group:{group_name}"
            reconcile_event_keys.append(group_key)
            try:
                quota_gb = _normalize_quota_gb(raw_quota)
                if quota_gb is None:
                    raise InvalidQuota("A saved quota must be a number")
                # Match the group naming contract of the host project enforcer.
                if group_name in {".", ".."} or not re.fullmatch(
                    r"[A-Za-z0-9._-]+", group_name
                ):
                    raise InvalidQuota(
                        "Group name is not supported by the host enforcer"
                    )
            except QuotaError as exc:
                pending.append(group_name)
                _append_reconcile_event(
                    state,
                    event_key=group_key,
                    level="error",
                    message=f"Invalid stored quota for group '{group_name}': {exc}",
                )
                continue

            group_path = group_root / group_name
            if not root_is_safe:
                pending.append(group_name)
                continue
            if not repository_compatibility["is_compatible"]:
                pending.append(group_name)
                continue
            if not _is_group_folder_available(group_path):
                pending.append(group_name)
                if not _can_manage_group_directories(group_root):
                    effective_ids = (
                        f"{group_root_access['effective_uid']}:"
                        f"{group_root_access['effective_gid']}"
                    )
                    effective_names = (
                        f"{group_root_access['effective_user']}:"
                        f"{group_root_access['effective_group']}"
                    )
                    owner_names = (
                        f"{group_root_access.get('owner_user', 'unknown')}:"
                        f"{group_root_access.get('owner_group', 'unknown')}"
                    )
                    _append_reconcile_event(
                        state,
                        event_key=group_key,
                        level="info",
                        message=(
                            f"Quota pending for group '{group_name}': managed root "
                            f"{group_root} is not writable by the omeroweb process "
                            f"(uid={effective_ids} {effective_names}; "
                            f"mode={group_root_access.get('mode_octal', 'unknown')}; "
                            f"owner={owner_names}). "
                            "Waiting for OMERO.server to create/register the "
                            "directory during normal import/group operations. "
                            f"enforcer_available={enforcer_available} marker={enforcer_marker}"
                        ),
                    )
                else:
                    _append_reconcile_event(
                        state,
                        event_key=group_key,
                        level="info",
                        message=(
                            f"Quota pending for group '{group_name}': "
                            f"directory not present at {group_path}. "
                            "Waiting for OMERO.server to create/register the "
                            "directory during normal import/group operations. "
                            f"enforcer_available={enforcer_available} marker={enforcer_marker}"
                        ),
                    )
                continue

            configured.append(group_name)
            _append_reconcile_event(
                state,
                event_key=group_key,
                level="info",
                message=(
                    f"Quota for group '{group_name}' is configured at {quota_gb:.3f} GB. "
                    "Host-side enforcer will apply ext4 project quota."
                ),
            )

        _prune_reconcile_event_cache(state, reconcile_event_keys)
        if state != previous or not path.exists():
            _write_state(path, state)
        return {
            "filesystem": {
                "type": filesystem.fs_type,
                "mount_point": filesystem.mount_point,
                "source": filesystem.source,
            },
            "managed_group_root": str(group_root),
            "managed_group_root_reason": root_reason,
            "managed_group_root_access": group_root_access,
            "managed_repository": repository_compatibility,
            "unsupported_groups": unsupported,
            "available_groups": sorted(available_groups),
            "applied_groups": sorted(set(configured)),
            "pending_groups": sorted(set(pending)),
            "quotas_gb": state.get("quotas_gb", {}),
            "logs": state.get("logs", []),
            "min_quota_gb": min_quota_gb(),
            "quota_enforcement_available": enforcer_available,
            "quota_enforcer_marker_path": str(enforcer_marker),
        }
