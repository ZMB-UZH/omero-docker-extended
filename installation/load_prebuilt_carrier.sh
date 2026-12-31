#!/usr/bin/env bash
# shellcheck shell=bash

set -euo pipefail

PREBUILT_IMAGE_REPOSITORY="${PREBUILT_IMAGE_REPOSITORY:-strmt7/omero-docker-extended}"
PREBUILT_IMAGE_RELEASE="${PREBUILT_IMAGE_RELEASE:-}"
PREBUILT_IMAGE_REF="${PREBUILT_IMAGE_REF:-}"
PREBUILT_IMAGE_DIGEST="${PREBUILT_IMAGE_DIGEST:-}"
OMERO_TMP_PATH="${OMERO_TMP_PATH:-}"
MANIFEST_CONTAINER_PATH="/omero-prebuilt/prebuilt-manifest.json"
BUNDLE_CONTAINER_PATH="/omero-prebuilt/runtime-images.tar.gz"
identity_tool="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/tools/runtime_image_identity.py"

# Exit with an installer error. Inputs: shell arguments and environment. Output: process termination.
fail() {
    echo "ERROR: $*" >&2
    exit 1
}

# Validate a docker image reference component. Inputs: shell arguments and environment. Output: command status or process termination.
validate_image_component() {
    local label="$1"
    local value="$2"

    [ -n "${value}" ] || fail "${label} cannot be empty."
    [[ "${value}" != -* ]] || fail "${label} cannot start with a dash."
    case "${value}" in
        *[!A-Za-z0-9._:/@-]*)
            fail "${label} contains unsupported characters: ${value}"
            ;;
    esac
    case "${value}" in
        latest|*:latest|*:latest@*)
            fail "${label} must not use the floating latest tag."
            ;;
    esac
}

# Validate and print a Docker content digest. Inputs: shell arguments. Output: digest on stdout or process termination.
normalize_sha256_digest() {
    local label="$1"
    local value="$2"
    local hex_digest=""

    [ -n "${value}" ] || fail "${label} cannot be empty."
    case "${value}" in
        sha256:*)
            hex_digest="${value#sha256:}"
            ;;
        *)
            fail "${label} must use sha256:<64 lowercase hex characters>."
            ;;
    esac
    [ "${#hex_digest}" -eq 64 ] || fail "${label} must contain exactly 64 lowercase hex characters."
    case "${hex_digest}" in
        *[!0-9a-f]*)
            fail "${label} must contain only lowercase hexadecimal characters."
            ;;
    esac
    printf '%s' "${value}"
}

# Resolve the carrier image reference. Inputs: shell arguments and environment. Output: stdout image reference or process termination.
resolve_carrier_image_ref() {
    local carrier_digest=""

    if [ -n "${PREBUILT_IMAGE_REF}" ]; then
        validate_image_component "PREBUILT_IMAGE_REF" "${PREBUILT_IMAGE_REF}"
        case "${PREBUILT_IMAGE_REF}" in
            *@sha256:*)
                carrier_digest="${PREBUILT_IMAGE_REF##*@}"
                normalize_sha256_digest "PREBUILT_IMAGE_REF digest" "${carrier_digest}" >/dev/null
                printf '%s' "${PREBUILT_IMAGE_REF}"
                ;;
            *)
                carrier_digest="$(normalize_sha256_digest "PREBUILT_IMAGE_DIGEST" "${PREBUILT_IMAGE_DIGEST}")"
                printf '%s@%s' "${PREBUILT_IMAGE_REF}" "${carrier_digest}"
                ;;
        esac
        return 0
    fi

    validate_image_component "PREBUILT_IMAGE_REPOSITORY" "${PREBUILT_IMAGE_REPOSITORY}"
    validate_image_component "PREBUILT_IMAGE_RELEASE" "${PREBUILT_IMAGE_RELEASE}"
    carrier_digest="$(normalize_sha256_digest "PREBUILT_IMAGE_DIGEST" "${PREBUILT_IMAGE_DIGEST}")"
    printf '%s:%s@%s' "${PREBUILT_IMAGE_REPOSITORY}" "${PREBUILT_IMAGE_RELEASE}" "${carrier_digest}"
}

# Extract the digest from the resolved carrier ref. Inputs: shell arguments. Output: digest on stdout.
carrier_ref_digest() {
    local ref="$1"
    local digest="${ref##*@}"

    [ "${digest}" != "${ref}" ] || fail "Resolved carrier image reference is not digest-pinned."
    normalize_sha256_digest "resolved carrier digest" "${digest}"
}

[ -n "${OMERO_TMP_PATH}" ] || fail "OMERO_TMP_PATH is required."
[ -d "${OMERO_TMP_PATH}" ] || fail "OMERO_TMP_PATH does not exist: ${OMERO_TMP_PATH}"

carrier_ref="$(resolve_carrier_image_ref)"
expected_carrier_digest="$(carrier_ref_digest "${carrier_ref}")"
work_dir="$(mktemp -d "${OMERO_TMP_PATH%/}/prebuilt-carrier.XXXXXX")"
container_id=""
expected_ids_file="${work_dir}/runtime-image-ids"
required_images_file="${work_dir}/required-images.txt"
bundle_bytes_file="${work_dir}/runtime-images.bytes"
bundle_uncompressed_bytes_file="${work_dir}/runtime-images-uncompressed.bytes"
manifest_path="${work_dir}/prebuilt-manifest.json"

# Remove temporary carrier resources. Inputs: shell arguments and environment. Output: best-effort cleanup side effects.
cleanup() {
    if [[ -n "${container_id}" ]]; then
        docker rm -- "${container_id}" >/dev/null || echo "Warning: could not remove temporary carrier container." >&2
    fi
    rm -rf "${work_dir}"
}
trap cleanup EXIT

# Stream the compressed runtime image archive out of the carrier container.
# Inputs: environment. Output: archive bytes on stdout.
stream_carrier_bundle() {
    docker cp "${container_id}:${BUNDLE_CONTAINER_PATH}" - | tar -xO
}

echo "Pulling prebuilt carrier image: ${carrier_ref}"
docker pull "${carrier_ref}"
if ! docker image inspect "${carrier_ref}" --format '{{range .RepoDigests}}{{println .}}{{end}}' \
    | grep -F "@${expected_carrier_digest}" >/dev/null; then
    fail "Pulled carrier image does not expose the expected digest: ${expected_carrier_digest}"
fi

if ! created="$(docker create --pull=never "${carrier_ref}")"; then
    fail "Docker did not confirm creation of a temporary carrier container."
fi
normalize_sha256_digest "Temporary container ID" "sha256:${created}" >/dev/null
container_id="$created"
docker cp "${container_id}:${MANIFEST_CONTAINER_PATH}" "${manifest_path}"

[ -s "${manifest_path}" ] || fail "Carrier manifest is empty."

python3 - \
    "${manifest_path}" \
    "${PREBUILT_IMAGE_RELEASE}" \
    "${bundle_bytes_file}" \
    "${bundle_uncompressed_bytes_file}" \
    "${expected_ids_file}" > "${required_images_file}" <<'PY'
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

manifest_path = Path(sys.argv[1])
expected_release = sys.argv[2]
bundle_bytes_path = Path(sys.argv[3])
bundle_uncompressed_bytes_path = Path(sys.argv[4])
expected_ids_path = Path(sys.argv[5])

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
    raise SystemExit("Carrier manifest schema_version must be 1.")

release = manifest.get("release")
if expected_release and release != expected_release:
    raise SystemExit(
        f"Carrier manifest release mismatch: expected {expected_release}, got {release}"
    )

required_images = manifest.get("required_images")
if not isinstance(required_images, list) or not required_images:
    raise SystemExit("Carrier manifest required_images must be a non-empty list.")

safe_ref = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$")
for image in required_images:
    if not isinstance(image, str) or not image:
        raise SystemExit("Carrier manifest contains an invalid image reference.")
    if not safe_ref.fullmatch(image):
        raise SystemExit(f"Unsupported image reference in manifest: {image}")
    if image == "latest" or image.endswith(":latest") or ":latest@" in image:
        raise SystemExit(f"Floating latest tag is not allowed: {image}")
    if ":" not in image.rsplit("/", 1)[-1] or image.endswith(":"):
        raise SystemExit("Required images must have an explicit version or digest.")
if len(set(required_images)) != len(required_images):
    raise SystemExit("Carrier contains duplicate references.")

expected_ids = []
if "runtime_fingerprints_v1" in manifest:
    identities = manifest["runtime_fingerprints_v1"]
    if not isinstance(identities, dict) or set(identities) != set(required_images):
        raise SystemExit("Runtime image fingerprints must cover the required inventory exactly.")
    for image in required_images:
        value = identities[image]
        if not isinstance(value, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise SystemExit("Invalid runtime image fingerprint.")
        expected_ids.append(value)
expected_ids_path.write_text("\n".join(expected_ids), encoding="utf-8")

runtime_images_archive = manifest.get("runtime_images_archive")
if runtime_images_archive != "runtime-images.tar.gz":
    raise SystemExit("Carrier manifest runtime_images_archive must be runtime-images.tar.gz.")

expected_sha256 = manifest.get("image_archive_sha256")
if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
    raise SystemExit("Carrier manifest must include image_archive_sha256.")

runtime_images_archive_bytes = manifest.get("runtime_images_archive_bytes")
if (
    type(runtime_images_archive_bytes) is not int
    or not 0 < runtime_images_archive_bytes <= sys.maxsize
):
    raise SystemExit("Carrier manifest must include positive runtime_images_archive_bytes.")

runtime_images_uncompressed_bytes = manifest.get("runtime_images_uncompressed_bytes")
if (
    type(runtime_images_uncompressed_bytes) is not int
    or not 0 < runtime_images_uncompressed_bytes <= sys.maxsize - 1023
):
    raise SystemExit(
        "Carrier manifest must include positive runtime_images_uncompressed_bytes."
    )

bundle_bytes_path.write_text(str(runtime_images_archive_bytes), encoding="utf-8")
bundle_uncompressed_bytes_path.write_text(
    str(runtime_images_uncompressed_bytes),
    encoding="utf-8",
)
print("\n".join(required_images))
PY

expected_bundle_bytes="$(cat "${bundle_bytes_file}")"
expected_uncompressed_bytes="$(cat "${bundle_uncompressed_bytes_file}")"
bundle_verification="$(
    stream_carrier_bundle | python3 -c '
from __future__ import annotations

import hashlib
import sys

expected_bytes = int(sys.argv[1])
digest = hashlib.sha256()
actual_bytes = 0
for chunk in iter(lambda: sys.stdin.buffer.read(1024 * 1024), b""):
    actual_bytes += len(chunk)
    digest.update(chunk)
if actual_bytes <= 0:
    raise SystemExit("Carrier runtime image bundle is empty.")
if actual_bytes != expected_bytes:
    raise SystemExit(
        "Carrier runtime image bundle size mismatch: "
        f"expected {expected_bytes}, got {actual_bytes}"
    )
print(f"{actual_bytes} {digest.hexdigest()}")
' "${expected_bundle_bytes}"
)"

actual_bundle_bytes="${bundle_verification%% *}"
actual_sha256="${bundle_verification#* }"
expected_sha256="$(
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["image_archive_sha256"])' \
        "${manifest_path}"
)"
if [ "${actual_sha256}" != "${expected_sha256}" ]; then
    fail "Carrier runtime image bundle checksum mismatch: expected ${expected_sha256}, got ${actual_sha256}"
fi
echo "Verified carrier runtime image bundle: ${actual_bundle_bytes} bytes, sha256=${actual_sha256}"

mapfile -t required_images < "${required_images_file}"
expected_ids="$(<"${expected_ids_file}")"

# Inputs: manifest references. Output: aligned full image fingerprints from a single Docker invocation.
runtime_ids() {
    python3 -I -B "${identity_tool}" "${required_images[@]}"
}

# Only a content-bound inventory can establish that a previous load is current.
# Still verify the pinned carrier and archive above, even on a warm installation.
if [[ -n "${expected_ids}" ]] && local_ids="$(runtime_ids 2>/dev/null)" \
    && [[ "${local_ids}" == "${expected_ids}" ]]; then
    echo "Verified all runtime image fingerprints; no reload needed."
    exit 0
fi

docker_root_dir="$(docker info -f '{{.DockerRootDir}}')"
[ -n "${docker_root_dir}" ] || fail "docker root directory could not be discovered."
[ -d "${docker_root_dir}" ] || fail "docker root directory does not exist: ${docker_root_dir}"
docker_available_kb="$(df -Pk "${docker_root_dir}" | awk 'NR == 2 { print $4 }')"
docker_required_kb="$(((expected_uncompressed_bytes + 1023) / 1024))"
if [ "${docker_available_kb}" -lt "${docker_required_kb}" ]; then
    fail "Not enough free space under docker root ${docker_root_dir}. Need at least ${docker_required_kb} KiB for docker load; available ${docker_available_kb} KiB."
fi

echo "Loading runtime images from verified carrier bundle..."
if ! stream_carrier_bundle | docker load; then
    fail "docker load failed while importing the verified carrier runtime image bundle."
fi
loaded_ids="$(runtime_ids)" || fail "A required runtime image is missing after import."
if [[ -n "${expected_ids}" && "${loaded_ids}" != "${expected_ids}" ]]; then
    fail "Loaded image fingerprints do not match the verified carrier manifest."
fi
printf 'Verified runtime image: %s\n' "${required_images[@]}"

echo "Prebuilt runtime image load completed."
