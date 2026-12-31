#!/usr/bin/env bash
set -euo pipefail

# Report failure and exit. Inputs: shell arguments and environment. Output: command status and side effects.
fail() {
    local message="$1"
    echo "ERROR: ${message}" >&2
    exit 1
}

# Resolve the selected JDK before build side effects. Inputs: JAVA_HOME/PATH. Output: validated JDK root.
resolve_java_build_home() {
    local java_home="${JAVA_HOME:-}"
    local javac_bin
    if [[ -z "${java_home}" ]]; then
        javac_bin="$(command -v javac)" || fail "A JDK is required to build ImarisConvertBioformats"
        java_home="$(dirname "$(dirname "$(readlink -f "${javac_bin}")")")"
    fi
    if [[ ! -x "${java_home}/bin/java" || ! -x "${java_home}/bin/javac" \
        || ! -r "${java_home}/include/jni.h" || ! -r "${java_home}/lib/server/libjvm.so" ]]; then
        fail "The selected JAVA_HOME does not contain a complete JDK with JNI support"
    fi
    printf '%s\n' "${java_home}"
}

INSTALL_MODE="verify"
case "${1:-}" in
    verify|--install-build-time)
        INSTALL_MODE="$1"
        ;;
esac
INSTALL_DIR="${IMARISCONVERT_INSTALL_DIR:-/opt/omero/imarisconvert}"
WRAPPER_PATH="${IMARISCONVERT_WRAPPER_PATH:-/usr/local/bin/imarisconvert}"
VERSION_FILE="${INSTALL_DIR}/.version"
TARGET_VERSION="1.0.0"
IMARISCONVERT_REPO_URL="${IMARISCONVERT_REPO_URL:-https://github.com/imaris/ImarisConvertBioformats.git}"
IMARISCONVERT_GIT_REF="${IMARISCONVERT_GIT_REF:-master}"
IMARISCONVERT_GIT_COMMIT="${IMARISCONVERT_GIT_COMMIT:-b363fe927914dfdcf1c7fdbf721e50e8cce67cc3}"
IMARISWRITER_REPO_URL="${IMARISWRITER_REPO_URL:-https://github.com/imaris/ImarisWriter.git}"
IMARISWRITER_GIT_REF="${IMARISWRITER_GIT_REF:-master}"
IMARISWRITER_GIT_COMMIT="${IMARISWRITER_GIT_COMMIT:-b128e6e7d1a147261e9d5caf24ebc6b5c9c63779}"
BIOFORMATS_SUBDIR="bioformats"
BIOFORMATS_JAR_NAME="bioformats_package.jar"
: "${BIOFORMATS_VERSION:?BIOFORMATS_VERSION must be set in env/omeroserver.env}"
: "${BIOFORMATS_SHA256:?BIOFORMATS_SHA256 must be set in env/omeroserver.env}"
case "$BIOFORMATS_VERSION" in
    *[!0-9.]*|0*|.*|*.|*..*|*.*.*.*) fail "Invalid Bio-Formats version" ;;
    *.*.*) ;;
    *) fail "Invalid Bio-Formats version" ;;
esac
if (( ${BIOFORMATS_VERSION%%.*} >= 9 )); then
    # Release assets and Maven packages are separate builds, with different digests.
    BIOFORMATS_ARTIFACT_NAME="$BIOFORMATS_JAR_NAME"
    RELEASE_FILES="https://github.com/ome/bioformats/releases/download/v${BIOFORMATS_VERSION}"
    BIOFORMATS_URL="${RELEASE_FILES}/${BIOFORMATS_ARTIFACT_NAME}"
    BIOFORMATS_SHA256_URL="${RELEASE_FILES}/SHASUMS"
else
    BIOFORMATS_ARTIFACT_NAME="bioformats_package-${BIOFORMATS_VERSION}.jar"
    BIOFORMATS_URL="https://artifacts.openmicroscopy.org/artifactory/maven/ome/bioformats_package/${BIOFORMATS_VERSION}/${BIOFORMATS_ARTIFACT_NAME}"
    BIOFORMATS_SHA256_URL="${BIOFORMATS_URL}.sha256"
fi
BIOFORMATS_MIN_SIZE_BYTES=10000000
BIOFORMATS_JAR="${INSTALL_DIR}/${BIOFORMATS_SUBDIR}/${BIOFORMATS_JAR_NAME}"
BIOFORMATS_CACHE_DIR="${INSTALL_DIR}/artifacts/${BIOFORMATS_SUBDIR}"
BIOFORMATS_CACHE_JAR="${BIOFORMATS_CACHE_DIR}/${BIOFORMATS_JAR_NAME}"
BIOFORMATS_CACHE_SHA256="${BIOFORMATS_CACHE_JAR}.sha256"

# Return whether valid bioformats jar. Inputs: shell arguments and environment. Output: success or failure status.
is_valid_bioformats_jar() {
    local jar_path="$1"
    [[ -s "${jar_path}" ]] && [[ "$(stat -c%s "${jar_path}")" -ge "${BIOFORMATS_MIN_SIZE_BYTES}" ]]
}

# Return whether lowercase sha256 hex. Inputs: shell arguments and environment. Output: success or failure status.
is_lowercase_sha256_hex() {
    local value="${1:-}"

    if [ "${#value}" -ne 64 ]; then
        return 1
    fi

    case "${value}" in
        *[!0-9a-f]*) return 1 ;;
        *) return 0 ;;
    esac
}

# Validate bioformats sha256 pin. Inputs: environment. Output: success or failure status.
validate_bioformats_sha256_pin() {
    if ! is_lowercase_sha256_hex "${BIOFORMATS_SHA256}"; then
        fail "BIOFORMATS_SHA256 must be a 64-character lowercase SHA-256 digest"
    fi
}

# Perform sha256 matches repository pin. Inputs: artifact path. Output: command status.
sha256_matches_pin() {
    local source_path="$1"
    local actual_sha

    actual_sha="$(sha256sum "${source_path}" | awk '{print $1}')"
    [[ "${actual_sha}" = "${BIOFORMATS_SHA256}" ]]
}

# Perform sha256 matches manifest. Inputs: shell arguments and environment. Output: command status and side effects.
sha256_matches_manifest() {
    local source_path="$1"
    local sha_path="$2"
    local expected_sha
    local actual_sha

    if [[ ! -f "${sha_path}" ]]; then
        return 1
    fi

    expected_sha="$(awk '{print tolower($1)}' "${sha_path}")"
    if ! is_lowercase_sha256_hex "${expected_sha}"; then
        return 1
    fi

    actual_sha="$(sha256sum "${source_path}" | awk '{print $1}')"
    [[ "${actual_sha}" = "${expected_sha}" ]]
}

# Return whether valid bioformats cache. Inputs: shell arguments and environment. Output: success or failure status.
is_valid_bioformats_cache() {
    is_valid_bioformats_jar "${BIOFORMATS_CACHE_JAR}" && \
        sha256_matches_pin "${BIOFORMATS_CACHE_JAR}" && \
        sha256_matches_manifest "${BIOFORMATS_CACHE_JAR}" "${BIOFORMATS_CACHE_SHA256}"
}

# Write bioformats sha256. Inputs: shell arguments and environment. Output: command status and side effects.
write_bioformats_sha256() {
    local source_path="$1"
    local sha_path="$2"
    local tmp_path="${sha_path}.tmp"
    local digest
    digest="$(sha256sum "${source_path}" | awk '{print $1}')"
    printf '%s  %s\n' "${digest}" "${BIOFORMATS_JAR_NAME}" > "${tmp_path}"
    chmod 0644 "${tmp_path}"
    mv -f "${tmp_path}" "${sha_path}"
}

# Copy bioformats jar. Inputs: shell arguments and environment. Output: command status and side effects.
copy_bioformats_jar() {
    local source_path="$1"
    local destination_path="$2"
    local file_mode="$3"
    local tmp_path="${destination_path}.tmp"
    local expected_sha
    local actual_sha

    expected_sha="$(sha256sum "${source_path}" | awk '{print $1}')"
    cp -f "${source_path}" "${tmp_path}"
    chmod "${file_mode}" "${tmp_path}"
    actual_sha="$(sha256sum "${tmp_path}" | awk '{print $1}')"
    if [[ "${actual_sha}" != "${expected_sha}" ]]; then
        rm -f "${tmp_path}"
        fail "Integrity verification failed while copying ${source_path} to ${destination_path}"
    fi
    mv -f "${tmp_path}" "${destination_path}"
}

# Inputs: official manifest and configured artifact. Output: exactly one digest.
published_bioformats_sha256() {
    if [[ "$BIOFORMATS_ARTIFACT_NAME" == "$BIOFORMATS_JAR_NAME" ]]; then
        awk -v file="$BIOFORMATS_JAR_NAME" '
            NF == 2 && ($2 == file || $2 == "./" file) { count++; sha=tolower($1) }
            END { if (count != 1) exit 1; print sha }
        ' "$1"
    else
        awk 'NF { count++; sha=tolower($1) } END { if (count != 1) exit 1; print sha }' "$1"
    fi
}

# Inputs: destination in this build's private workspace. Output: a verified JAR.
download_bioformats_jar() {
    local destination="$1" manifest="$1.sha256.remote" staged="$1.download" remote_sha
    local -a fetch=(curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https'
        --retry 5 --retry-delay 3 --connect-timeout 20 --speed-time 30 --speed-limit 1024)
    "${fetch[@]}" --max-time 300 --output "$manifest" "$BIOFORMATS_SHA256_URL" \
        || fail "Failed to download the Bio-Formats checksum manifest"
    if ! remote_sha="$(published_bioformats_sha256 "$manifest")" || ! is_lowercase_sha256_hex "$remote_sha"; then
        fail "Invalid SHA-256 manifest for $BIOFORMATS_ARTIFACT_NAME"
    fi
    [[ "$remote_sha" == "$BIOFORMATS_SHA256" ]] \
        || fail "Published Bio-Formats checksum does not match repository pin for $BIOFORMATS_ARTIFACT_NAME"
    "${fetch[@]}" --max-time 1800 --output "$staged" "$BIOFORMATS_URL" \
        || fail "Failed to download $BIOFORMATS_ARTIFACT_NAME"
    sha256_matches_pin "$staged" || fail "Bio-Formats jar checksum mismatch for $BIOFORMATS_ARTIFACT_NAME"
    mv -f -- "$staged" "$destination"
    rm -f -- "$manifest"
}

# Inputs: directory, upstream, full revision and ref label. Output: detached, verified source.
checkout_imaris_source() {
    local directory="$1" url="$2" commit="$3" label="$4" actual
    if [[ "${#commit}" -ne 40 || "$commit" == *[!0-9a-f]* ]]; then
        fail "Expected a full commit ID for $directory"
    fi
    echo "Fetching $directory at $commit (upstream ref: $label)"
    git init --quiet "$directory"
    git -C "$directory" remote add origin "$url"
    git -C "$directory" fetch --no-tags --depth 1 origin "$commit"
    actual="$(git -C "$directory" rev-parse --verify 'FETCH_HEAD^{commit}')"
    [[ "$actual" == "$commit" ]] || fail "$directory commit mismatch"
    git -C "$directory" checkout --quiet --detach "$actual"
}

# Install imarisconvert wrapper. Inputs: shell arguments and environment. Output: command status and side effects.
install_imarisconvert_wrapper() {
    local escaped_default_install_dir=""
    printf -v escaped_default_install_dir "%q" "${INSTALL_DIR}"

    cat > "${WRAPPER_PATH}" <<SH
#!/usr/bin/env bash
set -euo pipefail
INSTALL_DIR="\${IMARISCONVERT_INSTALL_DIR:-${escaped_default_install_dir}}"
cd "\${INSTALL_DIR}"
exec "\${INSTALL_DIR}/ImarisConvertBioformats" "\$@"
SH
    chmod 0755 "${WRAPPER_PATH}"
}

# Verify imarisconvert installation. Inputs: shell arguments and environment. Output: command status and side effects.
verify_imarisconvert_installation() {
    local installed_version=""

    validate_bioformats_sha256_pin

    if [[ -f "${VERSION_FILE}" ]]; then
        installed_version="$(cat "${VERSION_FILE}")"
    fi

    [[ "${installed_version}" = "${TARGET_VERSION}" ]] \
        || fail "ImarisConvertBioformats version marker is missing or unexpected: expected=${TARGET_VERSION} actual=${installed_version:-missing}"
    [[ -x "${INSTALL_DIR}/ImarisConvertBioformats" ]] \
        || fail "ImarisConvertBioformats binary is missing or not executable: ${INSTALL_DIR}/ImarisConvertBioformats"
    is_valid_bioformats_jar "${BIOFORMATS_JAR}" \
        || fail "Bio-Formats runtime jar is missing or invalid: ${BIOFORMATS_JAR}"
    sha256_matches_pin "${BIOFORMATS_JAR}" \
        || fail "Bio-Formats runtime jar checksum does not match repository pin: ${BIOFORMATS_JAR}"
    is_valid_bioformats_cache \
        || fail "Bio-Formats local artifact cache is missing or invalid: ${BIOFORMATS_CACHE_JAR}"
    [[ -x "${WRAPPER_PATH}" ]] \
        || fail "ImarisConvertBioformats wrapper is missing or not executable: ${WRAPPER_PATH}"

    echo "ImarisConvertBioformats ${TARGET_VERSION} verified (binary + runtime jar + local cache)."
}

# Perform seed bioformats cache from runtime. Inputs: shell arguments and environment. Output: command status and side effects.
seed_bioformats_cache_from_runtime() {
    mkdir -p "${BIOFORMATS_CACHE_DIR}"
    copy_bioformats_jar "${BIOFORMATS_JAR}" "${BIOFORMATS_CACHE_JAR}" 0644
    write_bioformats_sha256 "${BIOFORMATS_CACHE_JAR}" "${BIOFORMATS_CACHE_SHA256}"
}

# Restore runtime jar from cache. Inputs: shell arguments and environment. Output: command status and side effects.
restore_runtime_jar_from_cache() {
    mkdir -p "${INSTALL_DIR}/${BIOFORMATS_SUBDIR}"
    copy_bioformats_jar "${BIOFORMATS_CACHE_JAR}" "${BIOFORMATS_JAR}" 0644
}

case "${INSTALL_MODE}" in
    verify)
        verify_imarisconvert_installation
        exit 0
        ;;
    --install-build-time)
        ;;
esac

validate_bioformats_sha256_pin

if [[ -f "${VERSION_FILE}" ]]; then
    INSTALLED_VERSION="$(cat "${VERSION_FILE}")"
else
    INSTALLED_VERSION=""
fi

if [[ "${INSTALLED_VERSION}" = "${TARGET_VERSION}" && -x "${INSTALL_DIR}/ImarisConvertBioformats" ]]; then
    if ! [[ -x "${WRAPPER_PATH}" ]]; then
        echo "Recreating missing ImarisConvert wrapper..."
        install_imarisconvert_wrapper
    fi

    if is_valid_bioformats_jar "${BIOFORMATS_JAR}" && ! is_valid_bioformats_cache; then
        sha256_matches_pin "${BIOFORMATS_JAR}" \
            || fail "Bio-Formats runtime jar checksum does not match repository pin: ${BIOFORMATS_JAR}"
        echo "Seeding Bio-Formats cache from existing runtime jar..."
        seed_bioformats_cache_from_runtime
    fi

    if ! is_valid_bioformats_jar "${BIOFORMATS_JAR}" && is_valid_bioformats_cache; then
        echo "Restoring Bio-Formats runtime jar from local cache..."
        restore_runtime_jar_from_cache
    fi

    if is_valid_bioformats_jar "${BIOFORMATS_JAR}" && sha256_matches_pin "${BIOFORMATS_JAR}" && is_valid_bioformats_cache; then
        echo "ImarisConvertBioformats ${TARGET_VERSION} already installed (binary + runtime jar + local cache)."
        exit 0
    fi
fi

JAVA_BUILD_HOME="$(resolve_java_build_home)"
echo "Installing ImarisConvertBioformats ${TARGET_VERSION}..."
mkdir -p "${INSTALL_DIR}"

# Treat a configured root as a parent, never as a disposable directory.
build_parent="${IMARISCONVERT_BUILD_ROOT:-${TMPDIR:-/tmp}}"
mkdir -p -- "$build_parent"
BUILD_ROOT="$(mktemp -d -- "$(realpath -- "$build_parent")/imarisconvert.XXXXXXXX")"
trap 'rm -rf -- "$BUILD_ROOT"' EXIT
cd "$BUILD_ROOT"
checkout_imaris_source ImarisConvertBioformats "$IMARISCONVERT_REPO_URL" \
    "$IMARISCONVERT_GIT_COMMIT" "$IMARISCONVERT_GIT_REF"
cd ImarisConvertBioformats

# PATCH: Fix missing #include <limits> in bpUtils.cxx
echo "Patching bpUtils.cxx to add missing #include <limits>..."
sed -i '1i #include <limits>' ImarisConvertBioformats/meta/bpUtils.cxx

# Download bioformats jar
mkdir -p bioformats
download_bioformats_jar "bioformats/bioformats_package.jar"

# Validate Bio-Formats jar before build consumes it.
if ! is_valid_bioformats_jar bioformats/bioformats_package.jar; then
    echo "ERROR: bioformats_package.jar download failed or is invalid" >&2
    ls -lh bioformats/bioformats_package.jar >&2 || true
    fail "Invalid bioformats_package.jar"
fi

cd "$BUILD_ROOT"
checkout_imaris_source ImarisWriter "$IMARISWRITER_REPO_URL" \
    "$IMARISWRITER_GIT_COMMIT" "$IMARISWRITER_GIT_REF"
install -D -m 0644 ImarisConvertBioformats/LICENSE.txt "$INSTALL_DIR/licenses/ImarisConvertBioformats.txt"
install -D -m 0644 ImarisWriter/LICENSE.txt "$INSTALL_DIR/licenses/ImarisWriter.txt"
mv ImarisWriter ImarisConvertBioformats/

# Build
# Upstream builds the writer and reader in sibling directories. Keep both
# inside CMake's build tree so it excludes them from the installed RPATH.
cd "$BUILD_ROOT"

# Find FreeImage library
FREEIMAGE_LIB=$(find /usr/lib64 /usr/lib -name "libfreeimage.so*" -print -quit)
if [[ -z "${FREEIMAGE_LIB}" ]]; then
    fail "FreeImage library not found"
fi
echo "Found FreeImage library: ${FREEIMAGE_LIB}"

PARALLEL_JOBS="${CMAKE_BUILD_PARALLEL_LEVEL:-$(nproc)}"
case "$PARALLEL_JOBS" in
    ""|0*|*[!0-9]*) fail "CMAKE_BUILD_PARALLEL_LEVEL must be a positive integer" ;;
esac
if [[ -z "${CMAKE_BUILD_PARALLEL_LEVEL:-}" && "$PARALLEL_JOBS" -gt 4 ]]; then
    PARALLEL_JOBS=4
fi
NINJA_GENERATOR=()
if command -v ninja >/dev/null 2>&1; then
    NINJA_GENERATOR=(-G Ninja)
fi

CCACHE_LAUNCHER=()
if command -v ccache >/dev/null 2>&1; then
    CCACHE_LAUNCHER=(
        -DCMAKE_C_COMPILER_LAUNCHER=ccache
        -DCMAKE_CXX_COMPILER_LAUNCHER=ccache
    )
fi

if ! cmake -S ImarisConvertBioformats/ImarisConvertBioformats -B . \
    "${NINJA_GENERATOR[@]}" \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_RUNTIME_OUTPUT_DIRECTORY="$BUILD_ROOT/bin" \
    -DCMAKE_INSTALL_RPATH="\$ORIGIN" \
    -DJAVA_HOME="${JAVA_BUILD_HOME}" \
    -DJRE_HOME="${JAVA_BUILD_HOME}" \
    -DFreeImage_ROOT=/usr \
    -DFreeImage_LIBRARIES="${FREEIMAGE_LIB}" \
    "${CCACHE_LAUNCHER[@]}"; then
    fail "CMake configuration failed for ImarisConvertBioformats"
fi

if ! cmake --build . --parallel "${PARALLEL_JOBS}"; then
    fail "Build failed for ImarisConvertBioformats"
fi

if ! cmake --install .; then
    fail "Install step failed for ImarisConvertBioformats"
fi

# Check the installed targets, not the uninstalled binaries next to the sources.
for target in Release/ImarisConvertBioformats Release/*.so*; do
    dynamic="$(readelf --wide --dynamic "$target")"
    if [[ "$dynamic" == *"$BUILD_ROOT/"* ]]; then
        fail "Installed $target still references a temporary build path"
    fi
done
install -m 0755 Release/ImarisConvertBioformats "$INSTALL_DIR/"
install -m 0644 Release/*.so* "$INSTALL_DIR/"

# Install the verified jar and seed the same local repair cache used at startup.
mkdir -p "${INSTALL_DIR}/${BIOFORMATS_SUBDIR}"
copy_bioformats_jar "ImarisConvertBioformats/${BIOFORMATS_SUBDIR}/${BIOFORMATS_JAR_NAME}" "${BIOFORMATS_JAR}" 0644
seed_bioformats_cache_from_runtime

# Create a wrapper instead of a symlink so runtime discovery works reliably
install_imarisconvert_wrapper

# Mark version
echo "${TARGET_VERSION}" > "${VERSION_FILE}"

echo "ImarisConvertBioformats installed successfully!"
