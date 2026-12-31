#!/usr/bin/env bash
# =============================================================================
# omero-quota-enforcer.sh — Host-side ext4 project-quota enforcement
#
# Reads the quota state JSON written by the omeroweb container and applies
# ext4 project quotas on the host filesystem using chattr and setquota.
#
# Must run as root on the Docker host through systemd.
# Compatible with Ubuntu 26.04 LTS and Debian 13 (Trixie).
#
# Required host packages: e2fsprogs, quota, python3, util-linux
# Required filesystem:    ext4 mounted with prjquota, project feature enabled
# =============================================================================
set -euo pipefail

DEFAULTS_FILE="${OMERO_QUOTA_DEFAULTS_FILE:-/etc/default/omero-quota-enforcer}"
if [[ -f "${DEFAULTS_FILE}" ]]; then
    # shellcheck source=/dev/null
    . "${DEFAULTS_FILE}"
fi

OMERO_DATA_DIR="${OMERO_DATA_DIR:-}"
QUOTA_STATE_FILE="${QUOTA_STATE_FILE:-${OMERO_DATA_DIR}/.admin-tools/group-quotas.json}"
MANAGED_REPO_ROOT="${MANAGED_REPO_ROOT:-${OMERO_DATA_DIR}/ManagedRepository}"
PROJECTS_FILE="${PROJECTS_FILE:-${OMERO_DATA_DIR}/.admin-tools/quota/projects}"
PROJID_FILE="${PROJID_FILE:-${OMERO_DATA_DIR}/.admin-tools/quota/projid}"
PROJECT_ID_MIN="${PROJECT_ID_MIN:-200000}"
MIN_QUOTA_GB="${MIN_QUOTA_GB:-0.10}"
LOCK_PATH="${LOCK_PATH:-/run/omero-quota-enforcer.lock}"

declare -A DESIRED_GROUPS=()
declare -A ASSIGNED_PROJECTS=()
declare -a QUOTA_GROUPS=()
declare -a QUOTA_GB_VALUES=()
declare -a QUOTA_BLOCK_VALUES=()
applied=0
failed=0
SETQUOTA_ERR=""

# Print an error and exit. Inputs: shell arguments and environment. Output: command status and side effects.
die() {
    echo "ERROR: $*" >&2
    exit 1
}

# Write a warning message. Inputs: shell arguments and environment. Output: command status and side effects.
warn() {
    echo "WARNING: $*" >&2
}

# Print usage text. Inputs: shell arguments and environment. Output: command status and side effects.
usage() {
    echo "Usage: $0" >&2
    echo "Runs one OMERO project-quota reconciliation pass using environment/defaults configuration." >&2
}

# Parse args. Inputs: shell arguments and environment. Output: command status and side effects.
parse_args() {
    if [[ "$#" -eq 0 ]]; then
        return 0
    fi

    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: Unknown argument: $1" >&2
            usage
            exit 2
            ;;
    esac
}

# Require root. Inputs: shell arguments and environment. Output: command status and side effects.
require_root() {
    [[ "$(id -u)" -eq 0 ]] || die "This script must run as root."
}

# Require command. Inputs: shell arguments and environment. Output: command status and side effects.
require_command() {
    local command_name="$1"
    command -v "${command_name}" >/dev/null 2>&1 || {
        die "Required command '${command_name}' is not available. Install packages: e2fsprogs quota python3 util-linux"
    }
}

# Return whether unsigned integer. Inputs: shell arguments and environment. Output: success or failure status.
is_unsigned_integer() {
    case "${1:-}" in
        "" | *[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

# Return whether safe group name. Inputs: shell arguments and environment. Output: success or failure status.
is_safe_group_name() {
    case "${1:-}" in
        "" | "." | ".." | *[!A-Za-z0-9._-]*) return 1 ;;
        *) return 0 ;;
    esac
}

# Perform canonical existing directory. Inputs: shell arguments and environment. Output: command status and side effects.
canonical_existing_dir() {
    local raw_path="$1"
    local label="$2"
    local resolved_path

    [[ -n "${raw_path}" ]] || die "${label} is not set."
    resolved_path="$(readlink -f -- "${raw_path}")" || {
        die "Unable to resolve ${label}: ${raw_path}"
    }
    [[ -d "${resolved_path}" ]] || die "${label} does not exist: ${resolved_path}"
    printf '%s\n' "${resolved_path}"
}

# Perform canonical existing file. Inputs: shell arguments and environment. Output: command status and side effects.
canonical_existing_file() {
    local raw_path="$1"
    local label="$2"
    local resolved_path

    [[ -n "${raw_path}" ]] || die "${label} is not set."
    resolved_path="$(readlink -f -- "${raw_path}")" || {
        die "Unable to resolve ${label}: ${raw_path}"
    }
    [[ -f "${resolved_path}" ]] || die "${label} is not a regular file: ${resolved_path}"
    printf '%s\n' "${resolved_path}"
}

# Perform path is within. Inputs: shell arguments and environment. Output: command status and side effects.
path_is_within() {
    local child="$1"
    local parent="$2"
    local parent_prefix="${parent%/}"

    if [[ "${parent_prefix}" = "" ]]; then
        parent_prefix="/"
    fi

    case "${parent_prefix}" in
        /) [[ "${child}" = /* ]] ;;
        *) [[ "${child}" = "${parent_prefix}" || "${child}" = "${parent_prefix}"/* ]] ;;
    esac
}

# Perform path is strict child. Inputs: shell arguments and environment. Output: command status and side effects.
path_is_strict_child() {
    local child="$1"
    local parent="$2"
    local parent_prefix="${parent%/}"

    [[ "${child}" != "${parent_prefix}" ]] || return 1
    path_is_within "${child}" "${parent_prefix}"
}

# Ensure regular or absent. Inputs: shell arguments and environment. Output: command status and side effects.
ensure_regular_or_absent() {
    local path="$1"
    if [[ -L "${path}" || ( -e "${path}" && ! -f "${path}" ) ]]; then
        die "Refusing to use non-regular file: ${path}"
    fi
}

# Reject world-writable quota control paths. Inputs: path and label. Output: command status.
reject_world_writable_path() {
    local path="$1"
    local label="$2"
    local mode

    [[ -e "${path}" ]] || return 0
    mode="$(stat -Lc '%a' -- "${path}")" || die "Unable to stat ${label}: ${path}"
    if (( (8#${mode} & 0002) != 0 )); then
        die "${label} must not be world-writable: ${path} (mode ${mode})"
    fi
}

# Require a quota control path to stay inside OMERO_DATA_DIR. Inputs: path and label. Output: returns after validation or exits with an error.
require_control_path_within_data_dir() {
    local raw_path="$1"
    local label="$2"
    local resolved_path

    resolved_path="$(readlink -m -- "${raw_path}")" || {
        die "Unable to resolve ${label}: ${raw_path}"
    }
    if ! path_is_strict_child "${resolved_path}" "${OMERO_DATA_DIR}"; then
        die "${label} must be inside OMERO_DATA_DIR: ${raw_path}"
    fi
}

# Secure the directory that stores host-owned mapping files. Inputs: file path and label. Output: creates root-only metadata paths.
secure_host_mapping_path() {
    local file_path="$1"
    local label="$2"
    local mapping_dir

    mapping_dir="$(dirname -- "${file_path}")"
    if [[ -L "${mapping_dir}" ]]; then
        die "${label} parent must not be a symlink: ${mapping_dir}"
    fi
    mkdir -p "${mapping_dir}"
    reject_world_writable_path "${mapping_dir}" "${label} parent"
    chown root:root "${mapping_dir}"
    chmod 0700 "${mapping_dir}"

    ensure_regular_or_absent "${file_path}"
    if [[ -e "${file_path}" ]]; then
        reject_world_writable_path "${file_path}" "${label}"
        chown root:root "${file_path}"
        chmod 0600 "${file_path}"
    fi
}

# Validate the state file before root reads quota instructions from it. Inputs: environment paths. Output: returns after safety checks.
validate_quota_state_file_security() {
    local state_dir

    state_dir="$(dirname -- "${QUOTA_STATE_FILE}")"
    [[ ! -L "${state_dir}" ]] || die "QUOTA_STATE_FILE parent must not be a symlink: ${state_dir}"
    reject_world_writable_path "${state_dir}" "QUOTA_STATE_FILE parent"
    reject_world_writable_path "${QUOTA_STATE_FILE}" "QUOTA_STATE_FILE"
}

# Perform mount context. Inputs: shell arguments and environment. Output: command status and side effects.
mount_context() {
    local target_path="$1"
    python3 - "${target_path}" <<'PY'
import os
import pathlib
import re
import sys


def unescape_mount_field(value: str) -> str:
    return re.sub(
        r"\\([0-7]{3})",
        lambda match: chr(int(match.group(1), 8)),
        value,
    )


target = pathlib.Path(sys.argv[1]).resolve()
best: tuple[int, str, str, str, str] | None = None

for line in pathlib.Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
    if " - " not in line:
        continue
    left, right = line.split(" - ", 1)
    left_parts = left.split()
    right_parts = right.split()
    if len(left_parts) < 6 or len(right_parts) < 3:
        continue

    mount_point = pathlib.Path(unescape_mount_field(left_parts[4])).resolve()
    try:
        common_path = os.path.commonpath((str(target), str(mount_point)))
    except ValueError:
        continue
    if common_path != str(mount_point):
        continue

    fs_type = right_parts[0]
    source = unescape_mount_field(right_parts[1])
    mount_options = left_parts[5]
    super_options = right_parts[2]
    options = ",".join(option for option in (mount_options, super_options) if option)
    candidate = (len(str(mount_point)), fs_type, str(mount_point), source, options)
    if best is None or candidate[0] > best[0]:
        best = candidate

if best is None:
    print("unknown\t\t\t")
else:
    _, fs_type, mount_point, source, options = best
    print("\t".join((fs_type, mount_point, source, options)))
PY
}

# Perform mount options include. Inputs: shell arguments and environment. Output: command status and side effects.
mount_options_include() {
    local options="$1"
    local wanted="$2"
    case ",${options}," in
        *",${wanted},"*) return 0 ;;
        *) return 1 ;;
    esac
}

# Load quota records. Inputs: shell arguments and environment. Output: command status and side effects.
load_quota_records() {
    local records_file="$1"
    python3 - "${QUOTA_STATE_FILE}" "${MIN_QUOTA_GB}" > "${records_file}" <<'PY'
import decimal
import json
import pathlib
import re
import sys

state_path = pathlib.Path(sys.argv[1])
try:
    min_gb = decimal.Decimal(str(sys.argv[2]))
except decimal.InvalidOperation as exc:
    raise SystemExit(f"MIN_QUOTA_GB is invalid: {sys.argv[2]!r}") from exc
if not min_gb.is_finite() or min_gb <= 0:
    raise SystemExit("MIN_QUOTA_GB must be greater than 0")

try:
    state = json.loads(state_path.read_text(encoding="utf-8"))
except Exception as exc:
    raise SystemExit(f"Unable to read quota state JSON: {exc}") from exc

if not isinstance(state, dict):
    raise SystemExit("quota state must be an object")
schema_version = state.get("state_schema_version", 1)
if type(schema_version) is not int or schema_version != 1:
    raise SystemExit("unsupported quota state schema version")
quotas = state.get("quotas_gb")
if not isinstance(quotas, dict):
    raise SystemExit("quota state field 'quotas_gb' must be an object")

safe_name = re.compile(r"^[A-Za-z0-9._-]+$")
for group_name in sorted(str(group) for group in quotas):
    if group_name in {".", ".."} or not safe_name.fullmatch(group_name):
        print(f"SKIP\t{group_name!r}\tunsafe group name")
        continue

    raw_value = quotas[group_name]
    try:
        quota_gb = decimal.Decimal(str(raw_value))
    except decimal.InvalidOperation:
        print(f"ERR\t{group_name}\tinvalid quota value: {raw_value!r}")
        continue

    if not quota_gb.is_finite() or quota_gb < min_gb:
        print(f"ERR\t{group_name}\tquota_gb ({quota_gb}) must be >= {min_gb}")
        continue

    blocks = quota_gb * decimal.Decimal(1024 * 1024)
    if not 1 <= blocks <= 2**53 - 1:
        print(f"ERR\t{group_name}\tquota outside block limit range")
        continue
    quota_blocks = int(blocks)
    print(f"OK\t{group_name}\t{quota_gb}\t{quota_blocks}")
PY
}

# Read quota records. Inputs: shell arguments and environment. Output: command status and side effects.
read_quota_records() {
    local records_file="$1"
    local status group_name quota_gb quota_blocks _message

    while IFS=$'\t' read -r status group_name quota_gb quota_blocks _message; do
        [[ -n "${status}" ]] || continue
        case "${status}" in
            OK)
                DESIRED_GROUPS["${group_name}"]=1
                QUOTA_GROUPS+=("${group_name}")
                QUOTA_GB_VALUES+=("${quota_gb}")
                QUOTA_BLOCK_VALUES+=("${quota_blocks}")
                ;;
            ERR)
                DESIRED_GROUPS["${group_name}"]=1
                echo "FAIL: Invalid quota for group '${group_name}': ${quota_gb}" >&2
                ((failed++)) || true
                ;;
            SKIP)
                echo "SKIP: ${group_name} (${quota_gb})." >&2
                ;;
            *)
                echo "FAIL: Unknown quota parser status '${status}'." >&2
                ((failed++)) || true
                ;;
        esac
    done < "${records_file}"
}

# Return whether desired group. Inputs: shell arguments and environment. Output: success or failure status.
is_desired_group() {
    local group_name="$1"
    [[ -n "${DESIRED_GROUPS[${group_name}]:-}" ]]
}

# Reserve IDs once per batch. A half-written pair is recoverable from either file.
# Inputs: group and project maps. Output: validated assignments with reserved IDs.
plan_project_mappings() {
    local records_file="$1"
    python3 -I - "${PROJECTS_FILE}" "${PROJID_FILE}" "${PROJECT_ID_MIN}" \
        "${MANAGED_REPO_ROOT}" "${MOUNT_POINT}" "${records_file}" <<'PY'
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

projects, projid = map(Path, sys.argv[1:3])
root, mount, records = map(Path, sys.argv[4:])
counter = projid.with_name(projid.name + ".last-id")
max_id = 2**32 - 2
names = {}
owners = {}
safe_name = re.compile(r"[A-Za-z0-9._-]+")


def project_id(value):
    if not re.fullmatch(r"[1-9][0-9]{0,9}", value) or int(value) > max_id:
        raise SystemExit("Invalid or exhausted project ID range")
    return int(value)


def claim(group, number):
    if not safe_name.fullmatch(group) or group in {".", ".."}:
        raise SystemExit("Invalid group in the quota mapping files")
    if names.setdefault(group, number) != number or owners.setdefault(number, group) != group:
        raise SystemExit("Conflicting quota mappings; reconcile projects and projid before retrying")


def replace_if_changed(path, before, after):
    if before == after:
        return
    fd, scratch = tempfile.mkstemp(dir=path.parent, prefix=".quota-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(after)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(scratch, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(scratch).unlink(missing_ok=True)


def append_lines(original, additions):
    if not additions:
        return original
    separator = "\n" if original and not original.endswith("\n") else ""
    return original + separator + "".join(additions)


path_text = projects.read_text(encoding="utf-8")
name_text = projid.read_text(encoding="utf-8")
path_entries, name_entries = set(), set()
for row in path_text.splitlines():
    if not row or row.startswith("#"):
        continue
    raw_id, _, path = row.partition(":")
    group = Path(path).name
    if str(root / group) != path or group in path_entries:
        raise SystemExit("Duplicate or unexpected managed directory in projects")
    claim(group, project_id(raw_id))
    path_entries.add(group)
for row in name_text.splitlines():
    if not row or row.startswith("#"):
        continue
    group, _, raw_id = row.partition(":")
    if group in name_entries:
        raise SystemExit("Duplicate group in projid")
    claim(group, project_id(raw_id))
    name_entries.add(group)

previous = ""
if counter.is_symlink():
    raise SystemExit("Invalid project ID counter")
if counter.exists():
    info = counter.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022:
        raise SystemExit("Invalid project ID counter metadata")
    previous = counter.read_text(encoding="ascii")
    if not previous.strip():
        raise SystemExit("Empty project ID counter")
highest = max(max(owners, default=0), project_id(previous.strip()) if previous else 0)
minimum = project_id(sys.argv[3])
device = mount.stat().st_dev
assignments = {}
for record in records.read_text(encoding="utf-8").splitlines():
    if not record.startswith("OK\t"):
        continue
    group = record.split("\t")[1]
    path = root / group
    try:
        info = path.lstat()
    except FileNotFoundError:
        continue
    if not stat.S_ISDIR(info.st_mode) or info.st_dev != device:
        raise SystemExit("Group must be a direct directory on the quota filesystem")
    if group not in names:
        highest = project_id(str(max(minimum, highest + 1)))
        claim(group, highest)
    assignments[group] = names[group]

# Persist the high-water mark before assignment or retirement. An old inode may
# retain its project ID even after its original directory has disappeared.
if highest:
    replace_if_changed(counter, previous, f"{highest}\n")
new_paths = [f"{number}:{root / group}\n" for group, number in names.items() if group not in path_entries]
new_names = [f"{group}:{number}\n" for group, number in names.items() if group not in name_entries]
replace_if_changed(projects, path_text, append_lines(path_text, new_paths))
replace_if_changed(projid, name_text, append_lines(name_text, new_names))
for group, number in assignments.items():
    print(group, number, sep="\t")
PY
}

# Retire exactly the recorded group and ID. Numeric-looking group names are text.
# Inputs: group and recorded ID. Output: only the matching mapping is retired.
remove_project_mapping() {
    local group_name="$1" project_id="$2" tmp_file
    tmp_file="$(mktemp "$(dirname -- "${PROJECTS_FILE}")/.rewrite.XXXXXX")"
    awk -F: -v id="${project_id}" '("x" $1) != ("x" id) { print }' "${PROJECTS_FILE}" > "${tmp_file}"
    mv -- "${tmp_file}" "${PROJECTS_FILE}"
    tmp_file="$(mktemp "$(dirname -- "${PROJID_FILE}")/.rewrite.XXXXXX")"
    awk -F: -v group="${group_name}" '("x" $1) != ("x" group) { print }' "${PROJID_FILE}" > "${tmp_file}"
    mv -- "${tmp_file}" "${PROJID_FILE}"
}

# Clear project quota. Inputs: shell arguments and environment. Output: command status and side effects.
clear_project_quota() {
    local project_id="$1"
    local setquota_err=""

    if ! setquota_err="$(setquota -P "${project_id}" 0 0 0 0 "${MOUNT_POINT}" 2>&1)"; then
        SETQUOTA_ERR="${setquota_err}"
        return 1
    fi
}

# Apply project quota. Inputs: shell arguments and environment. Output: command status and side effects.
apply_project_quota() {
    local project_id="$1"
    local quota_blocks="$2"
    local setquota_err=""

    if ! setquota_err="$(setquota -P "${project_id}" "${quota_blocks}" "${quota_blocks}" 0 0 "${MOUNT_POINT}" 2>&1)"; then
        SETQUOTA_ERR="${setquota_err}"
        return 1
    fi
}

# Clear group project attributes. Inputs: shell arguments and environment. Output: command status and side effects.
clear_group_project_attributes() {
    local group_path="$1"
    [[ -d "${group_path}" ]] || return 0
    find -P "${group_path}" -xdev -type d -exec chattr -P {} + || return 1
    find -P "${group_path}" -xdev \( -type f -o -type d \) -exec chattr -p 0 {} +
}

# Perform retag group tree once. Inputs: shell arguments and environment. Output: command status and side effects.
retag_group_tree_once() {
    local group_name="$1"
    local project_id="$2"
    local group_path="$3"
    local retag_marker_dir retag_marker_file identity previous=""

    retag_marker_dir="$(dirname -- "${PROJECTS_FILE}")"
    retag_marker_file="${retag_marker_dir}/.retag_done_${group_name}_${project_id}"
    identity="$(stat -c '%d:%i:%W' -- "${group_path}")" || return 1
    if [[ -f "${retag_marker_file}" ]]; then
        read -r previous < "${retag_marker_file}" || previous=""
        [[ "${previous}" != "${identity}" ]] || return 0
    fi

    echo "INFO: One-time retag for group '${group_name}' project_id=${project_id} under: ${group_path}"
    find -P "${group_path}" -xdev \( -type f -o -type d \) -exec chattr -p "${project_id}" {} + || return 1
    find -P "${group_path}" -xdev -type d -exec chattr +P {} + || return 1
    [[ "$(stat -c '%d:%i:%W' -- "${group_path}")" == "${identity}" ]] || return 1
    printf '%s\n' "${identity}" > "${retag_marker_file}"
}

# Perform reconcile stale mappings. Inputs: shell arguments and environment. Output: command status and side effects.
reconcile_stale_mappings() {
    local existing_project_mapping mapped_group mapped_project_id extra
    local group_path resolved_group_path marker_dir
    local -a existing_project_mappings=()

    marker_dir="$(dirname -- "${PROJECTS_FILE}")"
    mapfile -t existing_project_mappings < "${PROJID_FILE}"

    for existing_project_mapping in "${existing_project_mappings[@]}"; do
        IFS=: read -r mapped_group mapped_project_id extra <<< "${existing_project_mapping}"
        [[ -z "${extra:-}" ]] || continue
        [[ -n "${mapped_group}" && -n "${mapped_project_id}" ]] || continue
        if ! is_safe_group_name "${mapped_group}"; then
            echo "SKIP: Unsafe stale group name '${mapped_group}'." >&2
            continue
        fi
        is_desired_group "${mapped_group}" && continue
        if ! is_unsigned_integer "${mapped_project_id}"; then
            echo "SKIP: Invalid project ID '${mapped_project_id}' for stale group '${mapped_group}'." >&2
            continue
        fi

        group_path="${MANAGED_REPO_ROOT}/${mapped_group}"
        if [[ -L "${group_path}" || ( -d "${group_path}" && "$(stat -c %d -- "${group_path}")" != "$(stat -c %d -- "${MOUNT_POINT}")" ) ]]; then
            echo "FAIL: Retained stale mapping for a non-local group directory." >&2
            ((failed++)) || true
            continue
        fi
        if [[ -d "${group_path}" ]]; then
            resolved_group_path="$(readlink -f -- "${group_path}")"
            if path_is_strict_child "${resolved_group_path}" "${MANAGED_REPO_ROOT}"; then
                if ! clear_group_project_attributes "${resolved_group_path}"; then
                    echo "FAIL: Unable to clear project attributes for stale group '${mapped_group}' (path=${resolved_group_path})." >&2
                    ((failed++)) || true
                    continue
                fi
            else
                echo "FAIL: Stale group path escapes managed root: ${resolved_group_path}" >&2
                ((failed++)) || true
                continue
            fi
        fi

        if ! clear_project_quota "${mapped_project_id}"; then
            echo "FAIL: Unable to clear quota for stale group '${mapped_group}' (project_id=${mapped_project_id}): ${SETQUOTA_ERR}" >&2
            ((failed++)) || true
            continue
        fi

        rm -f -- "${marker_dir}/.retag_done_${mapped_group}_${mapped_project_id}"
        remove_project_mapping "${mapped_group}" "${mapped_project_id}"
        echo "OK: cleared stale quota mapping for group '${mapped_group}' (project_id=${mapped_project_id})."
    done
}

# Process group quota. Inputs: shell arguments and environment. Output: command status and side effects.
process_group_quota() {
    local group_name="$1"
    local quota_gb="$2"
    local quota_blocks="$3"
    local group_path resolved_group_path resolved_mount_point project_id chattr_err

    group_path="${MANAGED_REPO_ROOT}/${group_name}"
    if [[ ! -d "${group_path}" || -L "${group_path}" ]]; then
        echo "SKIP: Group directory is missing and must be created by OMERO.server: ${group_path}" >&2
        return 0
    fi

    resolved_group_path="$(readlink -f -- "${group_path}")"
    if ! path_is_strict_child "${resolved_group_path}" "${MANAGED_REPO_ROOT}"; then
        echo "SKIP: Group path '${resolved_group_path}' is not under managed root '${MANAGED_REPO_ROOT}'." >&2
        return 0
    fi

    resolved_mount_point="$(readlink -f -- "${MOUNT_POINT}")"
    if ! path_is_within "${resolved_group_path}" "${resolved_mount_point}"; then
        echo "SKIP: Group path '${resolved_group_path}' is not under mount '${resolved_mount_point}'." >&2
        return 0
    fi

    project_id="${ASSIGNED_PROJECTS[${group_name}]:-}"
    if ! is_unsigned_integer "${project_id}"; then
        echo "FAIL: Invalid project ID '${project_id}' for group '${group_name}'." >&2
        ((failed++)) || true
        return 0
    fi

    if ! chattr_err="$(chattr -p "${project_id}" "${resolved_group_path}" 2>&1)"; then
        echo "FAIL: chattr -p ${project_id} ${resolved_group_path}: ${chattr_err}" >&2
        ((failed++)) || true
        return 0
    fi
    if ! chattr_err="$(chattr +P "${resolved_group_path}" 2>&1)"; then
        echo "FAIL: chattr +P ${resolved_group_path}: ${chattr_err}" >&2
        ((failed++)) || true
        return 0
    fi

    if ! retag_group_tree_once "${group_name}" "${project_id}" "${resolved_group_path}"; then
        ((failed++)) || true
        return 0
    fi

    if ! apply_project_quota "${project_id}" "${quota_blocks}"; then
        echo "FAIL: setquota -P ${project_id} ${quota_blocks} ${quota_blocks} 0 0 ${MOUNT_POINT}: ${SETQUOTA_ERR}" >&2
        ((failed++)) || true
        return 0
    fi

    echo "OK: group='${group_name}' project_id=${project_id} quota=${quota_gb}GB (${quota_blocks} blocks) path=${resolved_group_path}"
    ((applied++)) || true
}

# Execute the command entrypoint. Inputs: shell arguments and environment. Output: command status and side effects.
main() {
    parse_args "$@"
    require_root
    for cmd in chattr setquota python3 flock find awk readlink mktemp stat chown chmod; do
        require_command "${cmd}"
    done
    is_unsigned_integer "${PROJECT_ID_MIN}" || die "PROJECT_ID_MIN must be an unsigned integer."

    OMERO_DATA_DIR="$(canonical_existing_dir "${OMERO_DATA_DIR}" "OMERO_DATA_DIR")"
    if [[ ! -f "${QUOTA_STATE_FILE}" ]]; then
        exit 0
    fi
    ensure_regular_or_absent "${QUOTA_STATE_FILE}"
    [[ ! -L "$(dirname -- "${QUOTA_STATE_FILE}")" ]] || {
        die "QUOTA_STATE_FILE parent must not be a symlink: $(dirname -- "${QUOTA_STATE_FILE}")"
    }
    require_control_path_within_data_dir "${QUOTA_STATE_FILE}" "QUOTA_STATE_FILE"
    require_control_path_within_data_dir "${PROJECTS_FILE}" "PROJECTS_FILE"
    require_control_path_within_data_dir "${PROJID_FILE}" "PROJID_FILE"
    QUOTA_STATE_FILE="$(canonical_existing_file "${QUOTA_STATE_FILE}" "QUOTA_STATE_FILE")"
    validate_quota_state_file_security
    MANAGED_REPO_ROOT="$(canonical_existing_dir "${MANAGED_REPO_ROOT}" "MANAGED_REPO_ROOT")"

    IFS=$'\t' read -r FS_TYPE MOUNT_POINT _mount_source MOUNT_OPTIONS \
        < <(mount_context "${OMERO_DATA_DIR}")
    if [[ "${FS_TYPE}" != "ext4" ]]; then
        warn "Filesystem at ${OMERO_DATA_DIR} is '${FS_TYPE}', not ext4. Skipping enforcement."
        exit 0
    fi
    [[ -n "${MOUNT_POINT}" ]] || die "Could not determine mount point for ${OMERO_DATA_DIR}."
    if ! mount_options_include "${MOUNT_OPTIONS}" prjquota \
        && ! mount_options_include "${MOUNT_OPTIONS}" project; then
        die "Filesystem at ${MOUNT_POINT} is not mounted with prjquota."
    fi

    secure_host_mapping_path "${PROJECTS_FILE}" "PROJECTS_FILE"
    secure_host_mapping_path "${PROJID_FILE}" "PROJID_FILE"

    mkdir -p "$(dirname -- "${LOCK_PATH}")"
    exec 9>"${LOCK_PATH}"
    if ! flock -n -x 9; then
        echo "Another instance is already running (lock: ${LOCK_PATH}). Exiting." >&2
        exit 0
    fi

    [[ -f "${PROJECTS_FILE}" ]] || touch "${PROJECTS_FILE}"
    [[ -f "${PROJID_FILE}" ]] || touch "${PROJID_FILE}"
    chown root:root "${PROJECTS_FILE}" "${PROJID_FILE}"
    chmod 0600 "${PROJECTS_FILE}" "${PROJID_FILE}"

    records_file="$(mktemp)"
    trap 'rm -f -- "${records_file}"' EXIT
    if ! load_quota_records "${records_file}"; then
        die "Unable to parse quota state from ${QUOTA_STATE_FILE}."
    fi
    read_quota_records "${records_file}"
    local plan group number
    plan="$(plan_project_mappings "${records_file}")" || die "No quotas applied: invalid project mappings."
    while IFS=$'\t' read -r group number; do
        if [[ -n "${group}" ]]; then
            ASSIGNED_PROJECTS["${group}"]="${number}"
        fi
    done <<< "${plan}"

    reconcile_stale_mappings

    if [[ ${#QUOTA_GROUPS[@]} -eq 0 ]]; then
        echo "No active group quotas configured; stale mappings (if any) have been reconciled."
        [[ "${failed}" -eq 0 ]] || exit 1
        exit 0
    fi

    for index in "${!QUOTA_GROUPS[@]}"; do
        process_group_quota \
            "${QUOTA_GROUPS[${index}]}" \
            "${QUOTA_GB_VALUES[${index}]}" \
            "${QUOTA_BLOCK_VALUES[${index}]}"
    done

    echo "Enforcement complete: ${applied} applied, ${failed} failed."
    [[ "${failed}" -eq 0 ]] || exit 1
}

if [[ "${BASH_SOURCE[0]}" = "$0" ]]; then
    main "$@"
fi
