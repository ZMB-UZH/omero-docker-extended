"""Exercise the actual installer with a recording, data-only Docker fixture."""

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tools.runtime_image_identity import runtime_fingerprint

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "installation" / "load_prebuilt_carrier.sh"
CID = "1" * 64
REFS = ["server:custom", "db:16.16"]
IDS = [
    runtime_fingerprint(
        {
            "Architecture": "amd64",
            "Os": "linux",
            "Config": {"User": digit},
            "RootFS": {"Layers": ["sha256:" + digit * 64]},
        }
    )
    for digit in "23"
]


DOCKER = r"""
import io, json, os, shutil, sys, tarfile
from pathlib import Path
root = Path(__file__).parent
command = sys.argv[1:]
with (root / "log").open("a") as out:
    print(json.dumps(command), file=out)
fault = os.environ["MODE"]
identity = "1"*64
if command[0] == "pull":
    pass
elif command[0] == "create":
    if fault == "exists":
        print(identity)
        sys.exit(1)
    print("truncated" if fault == "bad-create" else identity)
elif command[0] == "cp" and "manifest.json" in command[1]:
    shutil.copyfile(root / "manifest", command[-1])
elif command[0] == "cp":
    data = (root / "bundle").read_bytes()
    if fault == "short":
        data = data[:-1]
    if fault == "changed":
        data = data[::-1]
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tf:
        item = tarfile.TarInfo("runtime-images.tar.gz")
        item.size = len(data)
        tf.addfile(item, io.BytesIO(data))
elif command[0] == "info":
    print(root)
elif command[:2] == ["image", "inspect"]:
    if any("RepoDigests" in part for part in command):
        print("example/carrier@" + os.environ["PREBUILT_IMAGE_DIGEST"])
    elif fault in ("match","stale") or (root / "loaded").exists():
        for i, ref in enumerate(["server:custom", "db:16.16"]):
            if ref in command:
                digit = str(i+2)
                differs = fault == "wrong-load" or (
                    fault == "stale" and i and not (root / "loaded").exists()
                )
                print(json.dumps({
                    "Os":"linux", "Architecture":"amd64",
                    "Config":{"User":"0" if differs else digit},
                    "RootFS":{"Layers":["sha256:"+digit*64]}
                }))
    else:
        sys.exit(1)
elif command[0] == "load":
    assert sys.stdin.buffer.read() == (root / "bundle").read_bytes()
    if fault == "load":
        sys.exit(1)
    (root / "loaded").touch()
elif command[0] != "rm":
    sys.exit(2)
"""


def load(tmp_path, mode):
    """Inputs: cold, warm or interrupted installation. Output: status and complete Docker log."""
    binary = tmp_path / "docker"
    binary.write_text(f"#!{sys.executable}\n" + DOCKER)
    binary.chmod(0o700)
    data = gzip.compress(b"qualified test bundle", mtime=0)
    (tmp_path / "bundle").write_bytes(data)
    manifest = {
        "schema_version": 1,
        "release": "3.4.0-main.1",
        "required_images": REFS,
        "image_archive_sha256": hashlib.sha256(data).hexdigest(),
        "runtime_images_archive": "runtime-images.tar.gz",
        "runtime_images_archive_bytes": len(data),
        "runtime_images_uncompressed_bytes": 2048,
    }
    if mode != "legacy":
        manifest["runtime_fingerprints_v1"] = dict(zip(REFS, IDS, strict=True))
    if mode == "incomplete":
        manifest["runtime_fingerprints_v1"].pop(REFS[0])
    if mode == "invalid":
        manifest["runtime_fingerprints_v1"][REFS[1]] = "short"
    if mode == "duplicate":
        manifest["required_images"] = [*REFS, REFS[0]]
    if mode == "unversioned":
        manifest["required_images"] = ["server"]
    if mode == "boolean":
        manifest["runtime_images_uncompressed_bytes"] = True
    if mode == "overflow":
        manifest["runtime_images_uncompressed_bytes"] = 2**64
    (tmp_path / "manifest").write_text(json.dumps(manifest))
    bash = shutil.which("bash", path=os.defpath)
    assert bash
    result = subprocess.run(
        [bash, str(SCRIPT)],
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "MODE": mode,
            "PREBUILT_IMAGE_DIGEST": "sha256:" + "d" * 64,
            "PREBUILT_IMAGE_REPOSITORY": "example/carrier",
            "PREBUILT_IMAGE_RELEASE": manifest["release"],
            "OMERO_TMP_PATH": str(tmp_path),
        },
        check=False,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert not list(tmp_path.glob("prebuilt-carrier.*"))
    return result, [
        json.loads(row) for row in (tmp_path / "log").read_text().splitlines()
    ]


@pytest.mark.parametrize("mode", ["exists", "bad-create"])
def test_failed_create_never_removes_an_existing_container(tmp_path, mode):
    """Inputs: rejected creation or malformed receipt. Output: no cleanup by guessed name."""
    result, calls = load(tmp_path, mode)
    assert result.returncode
    assert not any(cmd[0] in {"rm", "cp", "load"} for cmd in calls)


@pytest.mark.parametrize("mode", ["legacy", "fresh", "match", "stale"])
def test_only_identical_runtime_images_can_skip_load(tmp_path, mode):
    """Inputs: old and content-bound inventories. Output: verify bundle then load only if needed."""
    result, calls = load(tmp_path, mode)
    assert result.returncode == 0, result.stderr
    assert sum(cmd[0] == "load" for cmd in calls) == int(mode != "match")
    assert sum(cmd[0] == "cp" and cmd[-1] == "-" for cmd in calls) == (
        1 if mode == "match" else 2
    )
    assert [cmd for cmd in calls if cmd[0] == "rm"] == [["rm", "--", CID]]
    assert all(cmd[1].startswith(CID + ":") for cmd in calls if cmd[0] == "cp")
    assert any(cmd[:2] == ["image", "inspect"] and cmd[-2:] == REFS for cmd in calls)


@pytest.mark.parametrize(
    "mode",
    [
        "short",
        "changed",
        "load",
        "wrong-load",
        "incomplete",
        "invalid",
        "duplicate",
        "unversioned",
        "boolean",
        "overflow",
    ],
)
def test_bad_carrier_or_wrong_loaded_image_cannot_report_success(tmp_path, mode):
    """Inputs: invalid metadata, bytes, or Docker result. Output: no premature import or success."""
    result, calls = load(tmp_path, mode)
    assert result.returncode != 0
    assert sum(cmd[0] == "load" for cmd in calls) == int(mode in {"load", "wrong-load"})
    assert [cmd for cmd in calls if cmd[0] == "rm"] == [["rm", "--", CID]]
