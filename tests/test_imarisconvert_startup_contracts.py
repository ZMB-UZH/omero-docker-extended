from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "startup" / "51-install-imarisconvert.sh"
BASH_BIN = shutil.which("bash") or "/bin/bash"
SHA256SUM_BIN = shutil.which("sha256sum") or "/usr/bin/sha256sum"


def _prepare_java_home(tmp_path: Path) -> Path:
    """Create a JDK layout for shell boundary checks.

    Inputs: `tmp_path` temporary directory. Output: fake JDK root.
    """
    java_home = tmp_path / "selected jdk"
    for name in ("java", "javac"):
        executable = java_home / "bin" / name
        executable.parent.mkdir(parents=True, exist_ok=True)
        _write_executable(executable)
    for relative in ("include/jni.h", "lib/server/libjvm.so"):
        target = java_home / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture", encoding="utf-8")
    return java_home


def _resolve_java_home(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the actual shell resolver without installer side effects.

    Inputs: `env` process environment. Output: resolver process result.
    """
    functions = SCRIPT_PATH.read_text(encoding="utf-8").split(
        'INSTALL_MODE="verify"', 1
    )[0]
    return subprocess.run(
        [BASH_BIN, "-c", functions + "\nresolve_java_build_home\n"],
        check=False,
        env=env,
        text=True,
        capture_output=True,
    )


def test_imaris_build_honors_explicit_java_home_with_spaces(tmp_path):
    """Keep explicit JDK selection independent of distribution paths.

    Inputs: `tmp_path` temporary directory. Output: fails on JDK path changes.
    """
    java_home = _prepare_java_home(tmp_path)
    result = _resolve_java_home({**os.environ, "JAVA_HOME": str(java_home)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(java_home)


def test_imaris_build_discovers_jdk_from_symlinked_compiler(tmp_path):
    """Resolve the compiler target instead of assuming vendor directories.

    Inputs: `tmp_path` temporary directory. Output: fails on discovery regressions.
    """
    java_home = _prepare_java_home(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "javac").symlink_to(java_home / "bin" / "javac")
    result = _resolve_java_home(
        {
            **os.environ,
            "JAVA_HOME": "",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        }
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(java_home)


@pytest.mark.parametrize(
    "missing", ["bin/java", "bin/javac", "include/jni.h", "lib/server/libjvm.so"]
)
def test_imaris_build_rejects_incomplete_explicit_jdk(tmp_path, missing):
    """Do not fall back silently from an invalid explicit JDK selection.

    Inputs: temporary directory and missing component. Output: requires failure.
    """
    java_home = _prepare_java_home(tmp_path)
    (java_home / missing).unlink()
    result = _resolve_java_home({**os.environ, "JAVA_HOME": str(java_home)})
    assert result.returncode != 0
    assert "complete JDK with JNI support" in result.stderr


def test_imaris_build_reports_missing_compiler(tmp_path):
    """Fail before build side effects when no JDK can be selected.

    Inputs: `tmp_path` empty executable search directory. Output: requires failure.
    """
    result = _resolve_java_home({**os.environ, "JAVA_HOME": "", "PATH": str(tmp_path)})
    assert result.returncode != 0
    assert "A JDK is required" in result.stderr


def test_imaris_cmake_uses_selected_jdk_for_java_and_jni():
    """Keep CMake and the maintained server runtime on the same JDK.

    Inputs: tracked build recipes. Output: fails on provider-specific paths.
    """
    script = SCRIPT_PATH.read_text(encoding="utf-8")
    assert '-DJAVA_HOME="${JAVA_BUILD_HOME}"' in script
    assert '-DJRE_HOME="${JAVA_BUILD_HOME}"' in script
    assert "/usr/lib/jvm/java-11-openjdk" not in script
    assert script.index('JAVA_BUILD_HOME="$(resolve_java_build_home)"') < script.index(
        'BUILD_ROOT="$(mktemp -d'
    )
    dockerfile = (REPO_ROOT / "docker" / "omero-server.Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "ENV JAVA_HOME=/opt/java/openjdk" in dockerfile
    assert (
        'ln -sfn /etc/pki/java/cacerts "${JAVA_HOME}/lib/security/cacerts"'
        in dockerfile
    )
    assert "--setopt=clean_requirements_on_remove=False" in dockerfile
    assert dockerfile.index('"${TEMURIN_JDK_SHA256}"') < dockerfile.index(
        'tar --extract --gzip --file "${archive}"'
    )


def _write_executable(path: Path, content: str = "#!/bin/sh\nexit 0\n") -> None:
    """Write the executable.

    Inputs: `path` (Path) path, `content` (str). Output: None.
    """
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _write_large_jar(path: Path) -> None:
    """Write the large jar.

    Inputs: `path` (Path) path. Output: None.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(10_000_000)


def _write_sha256_manifest(jar_path: Path) -> None:
    """Write the sha256 manifest.

    Inputs: `jar_path` (Path). Output: None.
    """
    digest = subprocess.check_output(
        [SHA256SUM_BIN, str(jar_path)],
        text=True,
    ).split()[0]
    jar_path.with_suffix(jar_path.suffix + ".sha256").write_text(
        f"{digest}  bioformats_package.jar\n",
        encoding="utf-8",
    )


def _prepare_valid_install(tmp_path: Path) -> tuple[Path, Path]:
    """Prepare the valid install.

    Inputs: `tmp_path` (Path) temporary path fixture. Output: `tuple[Path, Path]`.
    """
    install_dir = tmp_path / "imarisconvert"
    wrapper_path = tmp_path / "bin" / "imarisconvert"
    wrapper_path.parent.mkdir(parents=True)
    install_dir.mkdir()

    (install_dir / ".version").write_text("1.0.0\n", encoding="utf-8")
    _write_executable(install_dir / "ImarisConvertBioformats")
    runtime_jar = install_dir / "bioformats" / "bioformats_package.jar"
    cache_jar = install_dir / "artifacts" / "bioformats" / "bioformats_package.jar"
    _write_large_jar(runtime_jar)
    cache_jar.parent.mkdir(parents=True)
    cache_jar.write_bytes(runtime_jar.read_bytes())
    _write_sha256_manifest(cache_jar)
    _write_executable(wrapper_path)
    return install_dir, wrapper_path


def _script_env(install_dir: Path, wrapper_path: Path) -> dict[str, str]:
    """Return the script environment.

    Inputs: `install_dir` (Path), `wrapper_path` (Path). Output: `dict[str, str]`.
    """
    runtime_jar = install_dir / "bioformats" / "bioformats_package.jar"
    if runtime_jar.is_file():
        bioformats_sha256 = (
            hashlib.sha256(  # DevSkim: ignore DS197836 -- test fixture file digest
                runtime_jar.read_bytes()
            ).hexdigest()
        )
    else:
        bioformats_sha256 = (
            "978093f2a4d0034f9581b19a5acd5a53"  # DevSkim: ignore DS173237 -- fixture digest
            "c56d7b04b703865cd533aa953c92b1c2"  # DevSkim: ignore DS173237 -- fixture digest
        )
    return {
        **os.environ,
        "BIOFORMATS_VERSION": "8.5.0",
        "BIOFORMATS_SHA256": bioformats_sha256,
        "IMARISCONVERT_INSTALL_DIR": str(install_dir),
        "IMARISCONVERT_WRAPPER_PATH": str(wrapper_path),
    }


def test_imarisconvert_startup_default_verifies_existing_install(tmp_path):
    """Verify imarisconvert startup default verifies existing install.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions in imarisconvert startup default verifies existing install.
    """
    install_dir, wrapper_path = _prepare_valid_install(tmp_path)

    result = subprocess.run(
        [BASH_BIN, str(SCRIPT_PATH)],
        check=False,
        env=_script_env(install_dir, wrapper_path),
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "verified" in result.stdout


def test_imarisconvert_startup_ignores_entrypoint_arguments_in_verify_mode(tmp_path):
    """Verify imarisconvert startup ignores entrypoint arguments in verify mode.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions in imarisconvert startup ignores entrypoint arguments in verify mode.
    """
    install_dir, wrapper_path = _prepare_valid_install(tmp_path)

    result = subprocess.run(
        [BASH_BIN, str(SCRIPT_PATH), "/startup/99-run.sh"],
        check=False,
        env=_script_env(install_dir, wrapper_path),
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert "verified" in result.stdout


def test_imarisconvert_startup_fails_fast_when_runtime_artifacts_are_missing(tmp_path):
    """Confirm imarisconvert startup fails fast when runtime artifacts are missing exposes the expected failure.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions in imarisconvert startup fails fast when runtime artifacts are missing.
    """
    install_dir, wrapper_path = _prepare_valid_install(tmp_path)
    (install_dir / "artifacts" / "bioformats" / "bioformats_package.jar").unlink()

    result = subprocess.run(
        [BASH_BIN, str(SCRIPT_PATH)],
        check=False,
        env=_script_env(install_dir, wrapper_path),
        text=True,
        capture_output=True,
    )

    assert result.returncode != 0
    assert "local artifact cache is missing or invalid" in result.stderr


def test_imarisconvert_build_time_mode_repairs_wrapper_and_cache_without_network(
    tmp_path,
):
    """Verify imarisconvert build time mode repairs wrapper and cache without network.

    Inputs: pytest provides `tmp_path`. Output: fails on regressions in imarisconvert build time mode repairs wrapper and cache without network.
    """
    install_dir, wrapper_path = _prepare_valid_install(tmp_path)
    wrapper_path.unlink()
    cache_dir = install_dir / "artifacts" / "bioformats"
    for path in cache_dir.iterdir():
        path.unlink()

    result = subprocess.run(
        [BASH_BIN, str(SCRIPT_PATH), "--install-build-time"],
        check=False,
        env=_script_env(install_dir, wrapper_path),
        text=True,
        capture_output=True,
    )

    assert result.returncode == 0, result.stderr
    assert wrapper_path.exists()
    assert os.access(wrapper_path, os.X_OK)
    assert (cache_dir / "bioformats_package.jar").is_file()
    assert (cache_dir / "bioformats_package.jar.sha256").is_file()


def test_imarisconvert_download_uses_pinned_versioned_artifacts():
    """Verify release assets and pre-9 Maven installs use their own manifests.

    Inputs: repository fixtures. Output: fails on regressions in Bio-Formats
    artifact source or repository-pinned checksum validation.
    """
    script_text = SCRIPT_PATH.read_text(encoding="utf-8")

    assert "downloads.openmicroscopy.org/bio-formats" not in script_text
    assert (
        "https://artifacts.openmicroscopy.org/artifactory/maven/ome/"
        "bioformats_package/${BIOFORMATS_VERSION}/${BIOFORMATS_ARTIFACT_NAME}"
        in script_text
    )
    assert (
        'BIOFORMATS_ARTIFACT_NAME="bioformats_package-${BIOFORMATS_VERSION}.jar"'
        in script_text
    )
    assert (
        ': "${BIOFORMATS_SHA256:?BIOFORMATS_SHA256 must be set in env/omeroserver.env}"'
        in script_text
    )
    assert "sha256_matches_pin" in script_text
    assert 'BIOFORMATS_SHA256_URL="${BIOFORMATS_URL}.sha256"' in script_text
    assert "https://github.com/ome/bioformats/releases/download/v" in script_text
    assert "--proto '=https' --proto-redir '=https'" in script_text
    assert 'BIOFORMATS_SHA256_URL="${RELEASE_FILES}/SHASUMS"' in script_text
    assert "Published Bio-Formats checksum does not match repository pin" in script_text
    assert "Bio-Formats jar checksum mismatch" in script_text


def test_imarisconvert_verify_rejects_unpinned_bioformats_digest(tmp_path):
    """Confirm runtime verification enforces the repository Bio-Formats pin.

    Inputs: pytest provides `tmp_path`. Output: asserts mismatched runtime jars
    are rejected against the repository-controlled Bio-Formats checksum pin.
    """
    install_dir, wrapper_path = _prepare_valid_install(tmp_path)
    env = _script_env(install_dir, wrapper_path)
    env["BIOFORMATS_SHA256"] = "a" * 64

    result = subprocess.run(
        [BASH_BIN, str(SCRIPT_PATH)],
        check=False,
        env=env,
        text=True,
        capture_output=True,
    )

    assert result.returncode != 0
    assert "checksum does not match repository pin" in result.stderr


def test_imariswriter_clone_is_pinned_and_commit_verified():
    """Verify ImarisWriter supply-chain input is pinned and verified.

    Inputs: repository fixtures. Output: fails on mutable dependency regressions.
    """
    script_text = SCRIPT_PATH.read_text(encoding="utf-8")

    assert (
        "IMARISWRITER_GIT_COMMIT="
        '"${IMARISWRITER_GIT_COMMIT:-b128e6e7d1a147261e9d5caf24ebc6b5c9c63779}"'
        in script_text
    )
    assert 'fetch --no-tags --depth 1 origin "$commit"' in script_text
    assert "FETCH_HEAD^{commit}" in script_text
    assert 'checkout --quiet --detach "$actual"' in script_text
    assert "git clone --depth 1 --branch" not in script_text


@pytest.mark.parametrize(
    ("version", "manifest", "success"),
    [
        ("8.5.0", "{sha}", True),
        ("9.0.0", "{sha}  ./bioformats_package.jar\n{sha}  ./other.jar\n", True),
        ("9.0.0", "{sha}  other.jar\n", False),
        (
            "9.0.0",
            "{sha}  bioformats_package.jar\n{sha}  ./bioformats_package.jar",
            False,
        ),
        ("9.0.0", "{wrong}  ./bioformats_package.jar\n", False),
    ],
)
def test_download_checks_the_exact_jar_before_installing(
    tmp_path, version, manifest, success
):
    """Inputs: simulated upstream manifests. Output: only unique matching pins install."""
    script = SCRIPT_PATH.read_text().split('case "$' + '{INSTALL_MODE}" in', 1)[0]
    jar = tmp_path / "source.jar"
    jar.write_bytes(b"synthetic release bytes")
    digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    (tmp_path / "checksums").write_text(manifest.format(sha=digest, wrong="0" * 64))
    script += """
curl() {
    while [[ $1 != --output ]]; do shift; done
    case "$3" in
        */SHASUMS|*.jar.sha256) cp checksums "$2" ;;
        *.jar) cp source.jar "$2" ;;
        *) exit 20 ;;
    esac
}
download_bioformats_jar verified.jar
"""
    result = subprocess.run(
        [BASH_BIN, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "BIOFORMATS_VERSION": version, "BIOFORMATS_SHA256": digest},
        check=False,
        text=True,
        capture_output=True,
    )
    assert (result.returncode == 0) == success, result.stderr
    if success:
        assert (tmp_path / "verified.jar").read_bytes() == jar.read_bytes()
    else:
        assert not (tmp_path / "verified.jar").exists()


def test_imaris_checkout_uses_pinned_tree_and_preserves_build_parent(tmp_path):
    """Inputs: moving local Git fixture. Output: exact pin and isolated failure cleanup."""
    git = shutil.which("git")
    assert git is not None
    remote = tmp_path / "moving upstream"
    subprocess.run([git, "init", "--quiet", "-b", "main", str(remote)], check=True)
    for value in ("reviewed", "later"):
        (remote / "version").write_text(value)
        subprocess.run([git, "add", "version"], cwd=remote, check=True)
        subprocess.run(
            [
                git,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "-qm",
                value,
            ],
            cwd=remote,
            check=True,
        )
    revision = subprocess.check_output(
        [git, "rev-parse", "HEAD^"], cwd=remote, text=True
    ).strip()
    env = {
        **os.environ,
        "IMARISCONVERT_REPO_URL": remote.as_uri(),
        "IMARISCONVERT_GIT_COMMIT": revision,
        "IMARISCONVERT_GIT_REF": "main",
        "BIOFORMATS_VERSION": "9.0.0",
        "BIOFORMATS_SHA256": "0" * 64,
        "IMARISCONVERT_BUILD_ROOT": str(tmp_path / "build root"),
        "IMARISCONVERT_INSTALL_DIR": str(tmp_path / "install"),
        "JAVA_HOME": str(_prepare_java_home(tmp_path)),
    }
    parent = Path(env["IMARISCONVERT_BUILD_ROOT"])
    parent.mkdir()
    marker = parent / "existing"
    marker.write_text("untouched")
    # Stop at checkout so the test cannot download dependencies.
    script = SCRIPT_PATH.read_text().split("# PATCH: Fix missing", 1)[0]
    result = subprocess.run(
        [
            BASH_BIN,
            "-c",
            script + "\ncat version\nexit 25\n",
            "fixture",
            "--install-build-time",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 25, result.stderr
    assert result.stdout.endswith("reviewed")
    assert list(parent.iterdir()) == [marker]
    assert marker.read_text() == "untouched"


@pytest.mark.parametrize(
    "stale_target", [None, "ImarisConvertBioformats", "bpWriterFixture"]
)
def test_imaris_install_resolves_sibling_libraries_after_relocation(
    tmp_path, stale_target
):
    """Build the upstream directory layout and run it without the build tree.

    Inputs: two small native targets. Output: relocated binary loads its own library.
    """
    build = tmp_path / "build directory"
    checkout = build / "ImarisConvertBioformats"
    writer = checkout / "ImarisWriter"
    converter = checkout / "ImarisConvertBioformats"
    install = tmp_path / "installed"
    for directory in (writer, converter, install):
        directory.mkdir(parents=True)
    (writer / "writer.c").write_text("int writer(void) { return 42; }\n")
    (writer / "CMakeLists.txt").write_text(
        "add_library(bpWriterFixture SHARED writer.c)\n"
    )
    (converter / "main.c").write_text(
        "extern int writer(void);\nint main(void) { return writer() != 42; }\n"
    )
    (converter / "CMakeLists.txt").write_text(
        """cmake_minimum_required(VERSION 3.10)
project(ConverterFixture C)
set(CMAKE_INSTALL_RPATH_USE_LINK_PATH TRUE)
get_filename_component(parent "${CMAKE_CURRENT_SOURCE_DIR}" DIRECTORY)
add_subdirectory("${parent}/ImarisWriter" "${parent}/ImarisWriter/build")
add_executable(ImarisConvertBioformats main.c)
target_link_libraries(ImarisConvertBioformats PRIVATE bpWriterFixture)
install(TARGETS ImarisConvertBioformats bpWriterFixture
        DESTINATION "${CMAKE_BINARY_DIR}/Release")
"""
    )
    if stale_target:
        with (converter / "CMakeLists.txt").open("a") as cmake:
            cmake.write(
                f"set_property(TARGET {stale_target} PROPERTY INSTALL_RPATH "
                '"${CMAKE_BINARY_DIR}/stale")\n'
            )
    wrapper = tmp_path / "imarisconvert"
    _write_large_jar(checkout / "bioformats" / "bioformats_package.jar")
    script = SCRIPT_PATH.read_text()
    # The fixture has no dependency on FreeImage or JNI.
    result = subprocess.run(
        [
            BASH_BIN,
            "-c",
            script.split('case "${INSTALL_MODE}" in', 1)[0]
            + "find() { echo unused; }\n"
            + script.split("# Build\n", 1)[1],
        ],
        cwd=build,
        env={
            **_script_env(install, wrapper),
            "BUILD_ROOT": str(build),
            "JAVA_BUILD_HOME": str(_prepare_java_home(tmp_path)),
            "CMAKE_BUILD_PARALLEL_LEVEL": "1",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    if stale_target:
        assert result.returncode == 1
        assert "temporary build path" in result.stderr
        assert not list(install.iterdir())
        return
    assert result.returncode == 0, result.stderr
    binary = install / "ImarisConvertBioformats"
    readelf = shutil.which("readelf")
    assert readelf is not None, "Install binutils for the native converter fixture"
    dynamic = subprocess.check_output([readelf, "-d", binary], text=True)
    assert str(build) not in dynamic
    assert "$ORIGIN" in dynamic
    build.rename(tmp_path / "retired")
    moved = install.rename(tmp_path / "moved")
    subprocess.run([moved / binary.name], cwd=tmp_path, env={}, check=True)
    subprocess.run(
        [BASH_BIN, SCRIPT_PATH, "verify"],
        env=_script_env(moved, wrapper),
        check=True,
    )
