import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DOCKERFILE = REPO_ROOT / "docker" / "omero-server.Dockerfile"
SERVER_BOOTSTRAP = REPO_ROOT / "startup" / "10-server-bootstrap.sh"
BASH_BIN = shutil.which("bash") or "/bin/bash"
GIT_BIN = shutil.which("git") or "/usr/bin/git"


def _script_fetch_commands(source: str) -> str:
    """Inputs: repository Dockerfile. Output: its actual dependency-fetch commands."""
    prefix = f"{source}_OMERO_SCRIPTS"
    section = SERVER_DOCKERFILE.read_text(encoding="utf-8").split(
        f"ARG {prefix}_REPO=", 1
    )[1]
    end = 'if [[ ! -d "${OME_SOURCE}/omero" ]]' if source == "OME" else "SCRIPT_SRC="
    commands = section.split("RUN ", 1)[1].split(end, 1)[0]
    assert f'{source}_SOURCE="$(mktemp -d)"' in commands
    return commands.replace("\\\n", "")


def _git(arguments, directory):
    """Inputs: Git arguments and fixture directory. Output: checked command stdout."""
    return subprocess.check_output(
        [
            GIT_BIN,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            *arguments,
        ],
        cwd=directory,
        text=True,
    ).strip()


@pytest.fixture
def advanced_upstream(tmp_path):
    """Inputs: pytest temporary directory. Output: a real branch beyond its pinned commit."""
    source = tmp_path / "upstream"
    source.mkdir()
    _git(["init", "--initial-branch=main"], source)
    fixture = source / "fixture.txt"
    fixture.write_text("reviewed content\n", encoding="utf-8")
    (source / "LICENSE").write_text("licensing fixture\n", encoding="utf-8")
    _git(["add", "fixture.txt", "LICENSE"], source)
    _git(["commit", "-m", "Reviewed fixture"], source)
    pinned = _git(["rev-parse", "HEAD"], source)
    fixture.write_text("new unreviewed content\n", encoding="utf-8")
    _git(["commit", "-am", "Advance fixture branch"], source)
    return source, pinned


@pytest.mark.parametrize("vendor", ["OME", "BIOP"])
def test_script_fetch_preserves_pin_after_upstream_branch_advances(
    tmp_path, advanced_upstream, vendor
):
    """Inputs: a real advanced upstream. Output: exact pinned content, without branch fallback."""
    source, pinned = advanced_upstream
    commands = (
        _script_fetch_commands(vendor).replace(
            "/usr/local/share/licenses", '"$TMPDIR"/licenses'
        )
        + f'\n git -C "${{{vendor}_SOURCE}}" show HEAD:fixture.txt\n'
    )
    result = subprocess.run(
        [BASH_BIN, "-c", commands],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            f"{vendor}_OMERO_SCRIPTS_REPO": source.as_uri(),
            f"{vendor}_OMERO_SCRIPTS_COMMIT": pinned,
            f"{vendor}_OMERO_SCRIPTS_REF": "nonexistent-reference",
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("reviewed content\n")
    if vendor == "BIOP":
        notice = tmp_path / "licenses" / "biop-omero-scripts" / "LICENSE"
        assert notice.read_bytes() == (source / "LICENSE").read_bytes()
    assert "new unreviewed content" not in result.stdout


@pytest.mark.parametrize("pin", ["", "main", "--upload-pack=invalid", "a" * 40])
@pytest.mark.parametrize("vendor", ["OME", "BIOP"])
def test_script_fetch_rejects_invalid_or_missing_pin(
    tmp_path, advanced_upstream, pin, vendor
):
    """Inputs: invalid or absent commit. Output: closed failure without fetching a branch."""
    source, _ = advanced_upstream
    result = subprocess.run(
        [
            BASH_BIN,
            "-c",
            _script_fetch_commands(vendor).replace(
                "/usr/local/share/licenses", '"$TMPDIR"/licenses'
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            f"{vendor}_OMERO_SCRIPTS_REPO": source.as_uri(),
            f"{vendor}_OMERO_SCRIPTS_COMMIT": pin,
            f"{vendor}_OMERO_SCRIPTS_REF": "main",
        },
    )
    assert result.returncode != 0
    assert not any(path.name == "fixture.txt" for path in tmp_path.glob("tmp.*/**/*"))


class ServerFigureScriptRegressionTests(unittest.TestCase):
    """Test cases for server figure script regression tests."""

    @classmethod
    def setUpClass(cls):
        """Prepare shared fixtures for `ServerFigureScriptRegressionTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.dockerfile = SERVER_DOCKERFILE.read_text(encoding="utf-8")
        cls.bootstrap = SERVER_BOOTSTRAP.read_text(encoding="utf-8")

    def test_server_image_bundles_figure_to_pdf_script(self):
        """Verify the server image bundles figure to pdf script execution contract.

        Inputs: repository fixtures. Output: fails on regressions in server image bundles figure to pdf script integration.
        """
        self.assertIn(
            'ARG OME_OMERO_FIGURE_REPO="https://github.com/ome/omero-figure.git"',
            self.dockerfile,
        )
        self.assertIn("ARG OME_OMERO_FIGURE_REF\n", self.dockerfile)
        self.assertIn(
            "/opt/omero/server/OMERO.server/lib/scripts/omero/figure_scripts/Figure_To_Pdf.py",
            self.dockerfile,
        )

    def test_biop_script_source_is_immutable_and_current(self):
        """Verify the installed BIOP script uses the reviewed source commit.

        Inputs: repository fixtures. Output: fails on a mutable or stale source pin.
        """
        biop_commit = "c0a8141a3afef0658023b95a7faf10aa5f8618b0"  # DevSkim: ignore DS173237 -- public BIOP source commit, not a credential
        self.assertIn(f"ARG BIOP_OMERO_SCRIPTS_COMMIT={biop_commit}", self.dockerfile)
        self.assertIn(
            'if [[ "${actual_commit}" != "${BIOP_OMERO_SCRIPTS_COMMIT}" ]]',
            self.dockerfile,
        )

    def test_bootstrap_requires_figure_version_env_var(self):
        """Verify bootstrap requires figure version env var.

        Inputs: repository fixtures. Output: fails on regressions in bootstrap requires figure version env var.
        """
        self.assertIn(
            'echo "ERROR: OMERO_FIGURE_VERSION must be set in env/omeroserver.env and must not be empty." >&2',
            self.bootstrap,
        )
        self.assertNotIn('figure_version="7.3.0"', self.bootstrap)

    def test_bootstrap_checks_bundle_before_native_discovery(self):
        """Inputs: startup flow. Output: verify the bundle before checking the script service."""
        self.assertRegex(
            self.bootstrap,
            re.compile(
                r"configure_script_python\n"
                r"\s*configure_ims_export_runtime_paths\n"
                r"\s*configure_import_runtime_paths\n"
                r"\s*ensure_certificate_sans\n"
                r"\s*cleanup_stale_repository_lock_files\n"
                r"\s*cleanup_rendering_caches\n"
                r"\s*toggle_zarr_pixel_buffer_plugin\n"
                r"\s*verify_figure_script\n"
                r"\s*schedule_script_check\n",
                re.DOTALL,
            ),
        )


@pytest.mark.parametrize(
    ("requested", "payload", "ok"),
    [
        ("9.1.0", 'VERSION = "9.1.0"', True),
        ("v9.1.0", "__version__='9.1.0'", True),
        ("", 'VERSION = "9.1.0"', False),
        ("9.1.0", 'VERSION = "9.0.0"', False),
        ("9.1.0", None, False),
        ("9.1.0", 'print("VERSION = 9.1.0")', False),
    ],
)
def test_bootstrap_verifies_figure_offline(tmp_path, requested, payload, ok):
    """Inputs: image script and requested version. Output: reject drift without writes or downloads."""
    source = SERVER_BOOTSTRAP.read_text(encoding="utf-8")
    start = source.index("verify_figure_script() {")
    end = source.index("\n}", start) + 2
    script = tmp_path / "lib/scripts/omero/figure_scripts/Figure_To_Pdf.py"
    if payload is not None:
        script.parent.mkdir(parents=True)
        script.write_text(payload)
    commands = [
        "set -eu -o pipefail",
        "log() { :; }",
        "git() { exit 90; }",
        "curl() { exit 91; }",
        source[start:end],
        "verify_figure_script",
    ]
    result = subprocess.run(
        [BASH_BIN, "-c", "\n".join(commands)],
        env={"SERVER_HOME": str(tmp_path), "OMERO_FIGURE_VERSION": requested},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == int(not ok), result.stderr
    if not ok:
        assert "OMERO_FIGURE_VERSION" in result.stderr
    assert (script.read_text() if script.exists() else None) == payload


if __name__ == "__main__":
    unittest.main()
