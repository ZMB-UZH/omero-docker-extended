"""Build-time storage policy for the server and web images."""

from pathlib import Path
import subprocess
import sys

import pytest

from docker.patch_omero_tempdir import restrict_tempdir

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docker" / "patch_omero_tempdir.py"
SOURCE = """class Manager:
    def tmpdir(self, custom_tmpdir):
        path = str
        targets = []
        if custom_tmpdir:
            targets.append(path(custom_tmpdir))
        targets.append(get_omero_userdir() / "tmp")
        targets.append(path(tempfile.gettempdir()) / "omero" / "tmp")

        # Handles existing files named tmp
        return targets
"""


def test_configured_storage_is_the_only_candidate(tmp_path):
    """Inputs: upstream target selection. Output: no silent write to home or system temp."""
    module = tmp_path / "temp_files.py"
    module.write_text(SOURCE, encoding="utf-8")
    subprocess.run([sys.executable, str(SCRIPT), str(module)], check=True)
    state = module.stat()
    restrict_tempdir(module)
    assert module.stat().st_mtime_ns == state.st_mtime_ns
    check = (
        "from temp_files import Manager; "
        "assert Manager().tmpdir(None) == []; "
        "assert Manager().tmpdir('configured') == ['configured']"
    )
    subprocess.run([sys.executable, "-B", "-c", check], cwd=tmp_path, check=True)


@pytest.mark.parametrize(
    "source",
    [
        SOURCE.replace("get_omero_userdir()", "get_default_dir()"),
        SOURCE.replace("return targets", "targets.append(other)"),
        SOURCE.replace("if custom_tmpdir:", "if True:"),
        SOURCE + SOURCE,
        SOURCE + "broken =\n",
    ],
)
def test_unrecognized_source_is_not_partially_rewritten(tmp_path, source):
    """Inputs: changed upstream storage logic or syntax. Output: fail before writing."""
    module = tmp_path / "temp_files.py"
    module.write_text(source, encoding="utf-8")
    with pytest.raises((RuntimeError, SyntaxError)):
        restrict_tempdir(module)
    assert module.read_text(encoding="utf-8") == source


def test_runtime_patches_follow_dependency_installation():
    """Inputs: application Dockerfiles. Output: no subsequent pip install can undo a patch."""
    for role in ("server", "web"):
        build = (ROOT / "docker" / f"omero-{role}.Dockerfile").read_text(
            encoding="utf-8"
        )
        assert build.rindex(" -m pip install ") < build.index(SCRIPT.name)
        if role == "server":
            end = build.index("docker/remove-build-dependencies.sh")
            for component in (
                "patch_omero_processor_env.py",
                "omero_imaris_connector/omero_scripts/",
                "omeroweb_import/omero_scripts/",
                "omero_plugin_common",
            ):
                assert end < build.index(component)
