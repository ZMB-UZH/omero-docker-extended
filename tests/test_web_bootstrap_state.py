"""Exercise web startup against disposable runtime directories."""

import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / "startup/10-web-bootstrap.sh").read_text(encoding="utf-8")
BASH = shutil.which("bash") or "/bin/bash"
LAYOUT = SCRIPT.split("\nensure_web_var_layout\n", 1)[0].replace(
    "\nensure_runtime_identity\n", "\nruntime_user_exists() { return 1; }\n"
)
KEY = "django_secret_key"


def _layout(root, generator):
    """Inputs: runtime root and test generator. Output: bootstrap command."""
    return [
        BASH,
        "-c",
        LAYOUT
        + f"\nopenssl() {{ {generator}; }}\n"
        + 'OMERO_WEB_VAR_DIR="$1"\numask 022\nensure_web_var_layout\n'
        + '[[ "$(umask)" = 0022 ]]\n',
        "fixture",
        str(root),
    ]


def test_failed_initialization_can_retry_without_publishing_a_partial_file(tmp_path):
    """Inputs: failed and successful writers. Output: one complete, stable file."""
    path = tmp_path / KEY
    first = subprocess.run(_layout(tmp_path, "printf partial; return 3"), check=False)
    assert first.returncode != 0
    assert not list(tmp_path.glob("*" + KEY + "*"))
    subprocess.run(_layout(tmp_path, "printf complete"), check=True)
    assert path.read_text() == "complete"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    inode = path.stat().st_ino
    subprocess.run(_layout(tmp_path, "return 4"), check=True)
    assert path.stat().st_ino == inode
    assert path.read_text() == "complete"


def test_layout_preserves_metadata_of_correctly_owned_files(tmp_path):
    """Inputs: correctly owned assets. Output: unchanged file metadata."""
    asset = _assets(tmp_path)
    before = asset.stat().st_ctime_ns
    script = (
        LAYOUT
        + """
runtime_user_exists() { return 0; }
runtime_user="$(id -un)"
runtime_group="$(id -gn)"
runuser() { shift 3; "$@"; }
ensure_runtime_directory "$1" fixture
"""
    )
    subprocess.run([BASH, "-c", script, "fixture", tmp_path], check=True)
    assert asset.stat().st_ctime_ns == before


def test_empty_existing_state_stops_startup_without_rotation(tmp_path):
    """Inputs: empty existing state. Output: startup stops without replacing it."""
    key = tmp_path / KEY
    key.touch()
    before = key.stat().st_ino
    result = subprocess.run(_layout(tmp_path, "printf unexpected"), check=False)
    assert result.returncode != 0
    assert key.stat().st_ino == before and not key.stat().st_size


def test_competing_initializers_preserve_first_complete_file(tmp_path):
    """Inputs: overlapping initializers. Output: the first complete result wins."""
    delayed = _layout(
        tmp_path,
        'printf part; touch "$OMERO_WEB_VAR_DIR/started"; read -r _; printf end',
    )
    path = tmp_path / KEY
    with subprocess.Popen(delayed, stdin=subprocess.PIPE, text=True) as process:
        try:
            until = time.monotonic() + 10
            while not (tmp_path / "started").exists():
                assert process.poll() is None and time.monotonic() < until
                time.sleep(0.01)
            assert not path.exists()
            subprocess.run(_layout(tmp_path, "printf ready"), check=True, timeout=10)
            assert path.read_text() == "ready"
        finally:
            process.communicate("\n", timeout=10)
    assert process.returncode == 0
    assert path.read_text() == "ready"
    assert list(tmp_path.glob("*" + KEY + "*")) == [path]


def _assets(base):
    """Inputs: image root. Output: entry point of a minimal valid viewer."""
    entry = base / "omero_web_zarr" / "openwith.js"
    version = entry.parent / "vendor" / "vizarr" / "current"
    version.mkdir(parents=True)
    (version / "index.html").write_text("vizarr")
    entry.write_text("current")
    return entry


def _sync(root, *, logo=False, fail=False):
    """Inputs: test tree, branding switch and failure mode. Output: sync result."""
    block = SCRIPT[SCRIPT.index("repair_branding_logo_permissions()") :]
    block = block.split("\nsync_static_assets\n", 1)[0]
    for key, path in {
        "/opt/omero/web/static_backup": root / "image",
        "/opt/omero/tools/write_branding_logo_fallback.py": ROOT
        / "tools/write_branding_logo_fallback.py",
        "/opt/omero/logo/logo.png": root / "local.png",
    }.items():
        block = block.replace(key, str(path))
    setup = (
        "set -euo pipefail\nruntime_user=fixture-no-account\n"
        "runtime_group=$runtime_user\nruntime_user_exists() { return 1; }\n"
    )
    if fail:
        setup += "rsync() { return 21; }\ncp() { return 21; }\n"
    return subprocess.run(
        [BASH, "-c", setup + block + "\nsync_static_assets\n"],
        env={
            "PATH": os.environ["PATH"],
            "TMPDIR": str(root),
            "OMERO_WEB_VAR_DIR": str(root / "runtime"),
            "CONFIG_omero_web_login__logo": "/static/branding/logo.png" if logo else "",
        },
        check=False,
        text=True,
        capture_output=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "problem", ["missing", "ambiguous", "empty", "transfer", "link"]
)
def test_failed_asset_update_preserves_installed_files(tmp_path, problem):
    """Inputs: failed transfer or invalid assets. Output: prior tree intact."""
    target = tmp_path / "runtime/static"
    real = tmp_path / "separate" if problem == "link" else target
    previous = _assets(real)
    previous.write_text("deployed")
    logo = real / "branding/logo.png"
    logo.parent.mkdir()
    logo.write_bytes(b"custom logo")
    source = _assets(tmp_path / "image")
    if problem == "missing":
        source.unlink()
    elif problem == "empty":
        (source.parent / "vendor/vizarr/current/index.html").write_bytes(b"")
    elif problem == "ambiguous":
        other = source.parent / "vendor/vizarr/other"
        other.mkdir()
        (other / "index.html").touch()
    elif problem == "link":
        target.parent.mkdir()
        target.symlink_to(real)
    result = _sync(tmp_path, fail=problem == "transfer")
    assert result.returncode != 0
    assert previous.read_text() == "deployed"
    assert logo.read_bytes() == b"custom logo"


def test_static_updates_keep_custom_branding_and_skip_unchanged_files(tmp_path):
    """Inputs: stale assets and a custom logo. Output: only changed files replaced."""
    target = tmp_path / "runtime/static"
    entry = _assets(target)
    source = _assets(tmp_path / "image")
    entry.write_text("earlier")
    os.utime(entry, ns=(source.stat().st_atime_ns, source.stat().st_mtime_ns))
    retired = entry.parent / "vendor/vizarr/previous"
    retired.mkdir()
    (retired / "index.html").touch()
    logo = target / "branding/logo.png"
    logo.parent.mkdir()
    logo.write_bytes(b"operator logo")
    marker = logo.with_name(".generated-logo-fallback")
    marker.touch()
    (tmp_path / "local.png").write_bytes(b"alternative")
    inode = logo.stat().st_ino
    changes = []
    for _ in range(2):
        result = _sync(tmp_path, logo=True)
        assert result.returncode == 0, result.stderr
        assert entry.read_text() == "current" and not retired.exists()
        assert logo.read_bytes() == b"operator logo" and logo.stat().st_ino == inode
        assert not marker.exists()
        changes.append(entry.stat().st_ctime_ns)
    assert changes[0] == changes[1]


def test_generated_fallback_yields_to_new_local_logo(tmp_path):
    """Inputs: absent then local logo. Output: real logo displaces fallback."""
    _assets(tmp_path / "image")
    destination = tmp_path / "runtime/static"
    destination.mkdir(parents=True)
    logo = destination / "branding/logo.png"
    marker = logo.with_name(".generated-logo-fallback")
    assert _sync(tmp_path).returncode == 0
    assert not logo.exists()
    assert _sync(tmp_path, logo=True).returncode == 0
    assert marker.is_file() and logo.read_bytes().startswith(b"\x89PNG")
    (tmp_path / "local.png").write_bytes(b"local logo")
    assert _sync(tmp_path, logo=True).returncode == 0
    assert logo.read_bytes() == b"local logo" and not marker.exists()
