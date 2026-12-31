"""Compatibility and failure boundaries for the release image stream."""

import gzip
import io
import json
import runpy
import sys
from unittest.mock import MagicMock

import pytest

from tools import runtime_image_identity as identity
from tools import write_prebuilt_runtime_archive as writer


def image_fixture():
    """Inputs: none. Output: synthetic inspection with two ordered layers."""
    return {
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {"User": "900", "Cmd": ["serve"]},
        "RootFS": {"Layers": ["sha256:" + digit * 64 for digit in "ab"]},
    }


def test_fingerprint_tracks_runtime_but_ignores_local_daemon_metadata():
    """Inputs: engine-specific metadata. Output: compare config and ordered diff IDs."""
    base = image_fixture()
    expected = identity.runtime_fingerprint(base)
    assert (
        identity.runtime_fingerprint(
            {
                **base,
                "Id": "engine-specific",
                "Descriptor": {"digest": "index"},
                "Size": 610,
                "Config": {"Cmd": ["serve"], "User": "900"},
            }
        )
        == expected
    )
    for changed in [
        {"Os": "different"},
        {"Architecture": "arm64"},
        {"Variant": "v8"},
        {"OsVersion": "alternate"},
        {"Config": {"User": "0", "Cmd": ["serve"]}},
        {"RootFS": {"Layers": base["RootFS"]["Layers"][::-1]}},
    ]:
        assert identity.runtime_fingerprint({**base, **changed}) != expected
    for bad in [
        {"Os": ""},
        {"Architecture": None},
        {"Config": None},
        {"RootFS": {}},
        {"RootFS": {"Layers": ["sha256:a"]}},
        {"RootFS": {"Layers": []}},
    ]:
        with pytest.raises(ValueError, match="Incomplete"):
            identity.runtime_fingerprint({**base, **bad})


def test_bind_every_reference_in_order(monkeypatch, capsys):
    """Inputs: Docker inspection across a tag change. Output: reject drift during export."""
    images = ["lab:1", "localhost:5000/lab:2"]
    first = image_fixture()
    second = {**first, "Config": {"User": "different"}}
    inspect = MagicMock(return_value=f"{json.dumps(first)}\n{json.dumps(second)}\n")
    monkeypatch.setattr(identity.shutil, "which", lambda tool: f"/bin/{tool}")
    monkeypatch.setattr(identity.subprocess, "check_output", inspect)
    baseline = identity.runtime_inventory(images)
    assert baseline == dict(
        zip(images, map(identity.runtime_fingerprint, [first, second]), strict=True)
    )
    inspect.assert_called_once_with(
        ["/bin/docker", "image", "inspect", "--format", "{{json .}}", "--", *images],
        text=True,
    )
    assert identity.main(images) == 0
    assert capsys.readouterr().out.splitlines() == list(baseline.values())
    assert identity.runtime_inventory(images, expected=baseline) == baseline
    inspect.return_value = f"{json.dumps(second)}\n{json.dumps(first)}"
    with pytest.raises(RuntimeError, match="changed"):
        identity.runtime_inventory(images, expected=baseline)
    inspect.return_value = "private metadata"
    assert identity.main(images) == 1
    assert "private" not in capsys.readouterr().err
    monkeypatch.setattr(identity.shutil, "which", lambda tool: None)
    with pytest.raises(RuntimeError, match="not found"):
        identity.runtime_inventory(images)


def test_partial_or_malformed_image_inventory_is_not_packaged():
    """Inputs: ambiguous inventories. Output: reject before writing the manifest."""
    output = MagicMock()
    for images in [[], ["a:1", "a:1"]]:
        with pytest.raises(ValueError, match="unique"):
            identity.runtime_inventory(images, output=output)
    output.assert_not_called()
    full = json.dumps(image_fixture())
    for invalid in ["", "null", full + "\n" + full]:
        output.return_value = invalid
        with pytest.raises(RuntimeError, match="Unexpected"):
            identity.runtime_inventory(["a:1"], output=output)


def test_runtime_inventory_command_prints_only_fingerprints(monkeypatch, capsys):
    """Inputs: CLI process and inspection. Output: only one stable fingerprint per reference."""
    info = image_fixture()
    monkeypatch.setattr(sys, "argv", [identity.__file__, "lab:1"])
    monkeypatch.setattr(identity.shutil, "which", lambda tool: f"/bin/{tool}")
    monkeypatch.setattr(
        identity.subprocess, "check_output", lambda *a, **k: json.dumps(info)
    )
    with pytest.raises(SystemExit) as result:
        runpy.run_path(identity.__file__, run_name="__main__")
    assert result.value.code == 0
    assert capsys.readouterr().out.splitlines() == [identity.runtime_fingerprint(info)]


def export(tmp_path, payload):
    """Inputs: temporary workspace and source bytes. Output: complete archive and count."""
    archive = tmp_path / "bundle.tar.gz"
    count = tmp_path / "count"
    actual = writer.write_archive(
        input_stream=io.BytesIO(payload),
        archive_path=archive,
        raw_bytes_path=count,
        parallel=True,
    )
    assert actual == len(payload)
    assert count.read_text() == f"{actual}\n"
    assert gzip.decompress(archive.read_bytes()) == payload
    assert sorted(tmp_path.iterdir()) == [archive, count]
    return archive.read_bytes()


def test_no_external_compressor(tmp_path, monkeypatch, capsys):
    """Inputs: machine without pigz. Output: deterministic, compatible gzip without the tool."""
    monkeypatch.setattr(writer.shutil, "which", lambda name: None)
    a = export(tmp_path, b"")
    assert a == export(tmp_path, b"")
    assert "using Python gzip" in capsys.readouterr().err


def test_checked_parallel_compressor(tmp_path, monkeypatch):
    """Inputs: recording process, two blocks, inherited options. Output: no implicit gzip overrides."""
    fixture = tmp_path / "pigz"
    fixture.write_text(
        f"#!{sys.executable}\n"
        "import gzip, os, sys\n"
        "assert sys.argv[1:] == ['-n', '-p', '2', '-4', '-c']\n"
        "assert 'GZIP' not in os.environ and 'PIGZ' not in os.environ\n"
        "sys.stdout.buffer.write(gzip.compress(sys.stdin.buffer.read(),mtime=0))\n"
    )
    fixture.chmod(0o700)
    monkeypatch.setenv("GZIP", "--invalid")
    monkeypatch.setenv("PIGZ", "--invalid")
    monkeypatch.setattr(writer.shutil, "which", {"pigz": str(fixture)}.get)
    payload = bytes(range(251)) * 6000
    dist = tmp_path / "dist"
    assert export(dist, payload) == export(dist, payload)


@pytest.mark.parametrize("case", ["exit-status", "no-input", "broken-pipe"])
def test_failed_compression_preserves_existing_outputs(tmp_path, monkeypatch, case):
    """Inputs: compressor failure. Output: preserve preceding archive, count and unrelated work."""
    archive = tmp_path / "bundle.tar.gz"
    count = tmp_path / "count"
    unrelated = tmp_path / ".count.tmp"
    for path in (archive, count, unrelated):
        path.write_bytes(b"keep")
    process = MagicMock()
    process.stdin = None if case == "no-input" else MagicMock()
    if case == "broken-pipe":
        process.stdin.__enter__.return_value.write.side_effect = BrokenPipeError()
    process.wait.return_value = 19
    mock = MagicMock()
    mock.return_value.__enter__.return_value = process
    monkeypatch.setattr(writer.shutil, "which", lambda _: "pigz")
    monkeypatch.setattr(writer.subprocess, "Popen", mock)
    with pytest.raises(BrokenPipeError if case == "broken-pipe" else RuntimeError):
        export(tmp_path, b"unfinished")
    assert set(tmp_path.iterdir()) == {archive, count, unrelated}
    assert all(path.read_bytes() == b"keep" for path in tmp_path.iterdir())
    mock.return_value.__exit__.assert_called_once()


def test_identical_target_rejected(tmp_path):
    """Inputs: one target for both outputs. Output: fail before consuming the stream."""
    data = io.BytesIO(b"payload")
    target = tmp_path / "archive"
    with pytest.raises(ValueError, match="different paths"):
        writer.write_archive(
            input_stream=data, archive_path=target, raw_bytes_path=target
        )
    assert data.tell() == 0
    assert not target.exists()
