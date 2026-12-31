#!/usr/bin/env bash
set -euo pipefail

# Resolve OMERO bin. Inputs: shell arguments and environment. Output: stdout text and command status.
resolve_omero_bin() {
    local candidate=""
    local server_root=""

    if [[ -n "${OMERO_BIN:-}" ]]; then
        [[ -x "${OMERO_BIN}" ]] || {
            echo "FATAL: OMERO_BIN is set but is not executable: ${OMERO_BIN}" >&2
            return 127
        }
        printf "%s\n" "${OMERO_BIN}"
        return 0
    fi

    server_root="$(dirname "${OMERODIR}")"
    for candidate in "${server_root}"/venv*/bin/omero "${OMERODIR}"/bin/omero; do
        [[ -x "${candidate}" ]] || continue
        printf "%s\n" "${candidate}"
        return 0
    done

    echo "FATAL: OMERO CLI executable not found from OMERODIR=${OMERODIR}" >&2
    return 127
}

# Standalone images can start unprivileged with an existing server config
# and no bootstrap credentials. Diagnostics alone succeed on a stopped node.
: "${OMERODIR:?OMERODIR is required for the OMERO.server healthcheck}"
if [[ ${1:-} == --image ]] && (( EUID != 0 )); then
    omero_bin="$(resolve_omero_bin)"
    exec "${omero_bin}" admin status
fi

: "${ROOTPASS:?ROOTPASS is required for the OMERO.server healthcheck}"
: "${CONFIG_omero_managed_dir:?CONFIG_omero_managed_dir is required for the OMERO.server healthcheck}"
: "${OMERO_CLI_USER:?OMERO_CLI_USER is required for the OMERO.server healthcheck}"
: "${OMERO_CLI_HOST:?OMERO_CLI_HOST is required for the OMERO.server healthcheck}"
: "${OMERO_CLI_PORT:?OMERO_CLI_PORT is required for the OMERO.server healthcheck}"
: "${OMERO_TMPDIR:?OMERO_TMPDIR is required for the OMERO.server healthcheck}"

case "${OMERO_CLI_PORT}" in
    ""|*[!0-9]*)
        echo "FATAL: OMERO_CLI_PORT must be an integer TCP port." >&2
        exit 1
        ;;
esac

if (( ${#OMERO_CLI_PORT} > 5 || 10#${OMERO_CLI_PORT} < 1 || 10#${OMERO_CLI_PORT} > 65535 )); then
    echo "FATAL: OMERO_CLI_PORT must be between 1 and 65535." >&2
    exit 1
fi

# Resolve cli home. Inputs: shell arguments and environment. Output: stdout text and command status.
resolve_cli_home() {
    local cli_home=""

    cli_home="$(getent passwd "${OMERO_CLI_USER}" | cut -d: -f6 2>/dev/null || true)"
    if [[ -z "${cli_home}" || ! -d "${cli_home}" ]]; then
        echo "FATAL: Could not resolve an existing HOME directory for ${OMERO_CLI_USER}" >&2
        return 1
    fi

    printf "%s\n" "${cli_home}"
}

omero_bin="$(resolve_omero_bin)"
cli_home="$(resolve_cli_home)"
server_root="$(dirname "${OMERODIR}")"
python_bin="$(dirname "${omero_bin}")/python3"
if [[ ! -x "${python_bin}" ]]; then
    python_bin="$(dirname "${omero_bin}")/python"
fi
if [[ ! -x "${python_bin}" ]]; then
    echo "FATAL: could not locate the interpreter for the OMERO client." >&2
    exit 1
fi

if ! bad_root="$(find "${server_root}" -type d -name ManagedRepository -print -quit)"; then
    echo "FATAL: could not inspect the server tree for misplaced repositories." >&2
    exit 1
fi
if [[ -n "${bad_root}" ]]; then
    echo "FATAL: unexpected image-local ManagedRepository detected." >&2
    exit 1
fi

export HOME="${cli_home}"
export TMPDIR="${OMERO_TMPDIR}"
export OMERO_TEMPDIR="${OMERO_TMPDIR}"
export OMERO_USERDIR="${OMERO_TMPDIR}/userdir"
export USER="${OMERO_CLI_USER}"
export LOGNAME="${OMERO_CLI_USER}"
export LNAME="${OMERO_CLI_USER}"
export USERNAME="${OMERO_CLI_USER}"
exec runuser -p -m -u "${OMERO_CLI_USER}" -- \
    "${python_bin}" -B "$(dirname "$0")/omero_health.py"
