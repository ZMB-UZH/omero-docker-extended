"""Storage and session lifecycle checks for the OMERO.server readiness probe."""

import logging
import os
from pathlib import Path
import runpy
import secrets
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "startup" / "omero_health.py"


def _probe_command():
    """Inputs: platform executable path. Output: resolved shell and actual probe."""
    bash = shutil.which("bash", path=os.defpath)
    assert bash is not None
    return [bash, str(SCRIPT.with_name("healthcheck-omeroserver.sh"))]


@pytest.mark.parametrize("exit_code", [0, 3])
def test_standalone_health_reports_service_status(tmp_path, exit_code):
    """Inputs: CLI status and diagnostic behavior. Output: only a ready node passes."""
    cli = tmp_path / "omero"
    cli.write_text(
        f'#!/bin/sh\n[ "$*" = "admin status" ] || exit 91\nexit {exit_code}\n',
        encoding="utf-8",
    )
    cli.chmod(0o700)
    env = {"PATH": os.defpath, "OMERODIR": str(tmp_path), "OMERO_BIN": str(cli)}
    command = _probe_command()
    direct = subprocess.run(
        [*command, "--image"], env=env, capture_output=True, check=False, timeout=10
    )
    if os.geteuid() == 0:
        assert direct.returncode != 0 and b"ROOTPASS is required" in direct.stderr
    else:
        assert direct.returncode == exit_code, direct.stderr
    managed = subprocess.run(
        command, env=env, capture_output=True, check=False, timeout=10
    )
    assert managed.returncode != 0 and b"ROOTPASS is required" in managed.stderr


@pytest.mark.parametrize(
    "port", ["0", "99999", "123456789012345678901", "test", "1 + 1"]
)
def test_managed_health_rejects_bad_port(tmp_path, port):
    """Inputs: invalid ports. Output: reject before invoking the CLI or reading config."""
    env = {
        "PATH": os.defpath,
        "OMERODIR": str(tmp_path),
        "CONFIG_omero_managed_dir": str(tmp_path),
        "OMERO_TMPDIR": str(tmp_path),
        "OMERO_CLI_USER": "unused",
        "OMERO_CLI_HOST": "localhost",
        "OMERO_CLI_PORT": port,
        "ROOTPASS": "unused",
    }
    probe = subprocess.run(
        _probe_command(),
        env=env,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert probe.returncode == 1 and b"OMERO_CLI_PORT must be" in probe.stderr
    assert b"unused" not in probe.stderr


@pytest.mark.parametrize(
    ("case", "diagnostic"),
    [
        ("ok", ""),
        ("relative", "absolute"),
        ("traversal", "absolute"),
        ("persisted", "Persisted"),
        ("active", "Active"),
        ("login", "OSError"),
        ("runtime", "TimeoutError"),
        ("missing", "KeyError"),
        ("close", "ConnectionError"),
    ],
)
def test_probe_lifetime(case, diagnostic, monkeypatch, tmp_path, capsys):
    """Inputs: independent storage and transport errors. Output: fail closed with private cleanup."""
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    expected = str(tmp_path / "data")
    other = str(tmp_path / "elsewhere")
    secret = secrets.token_urlsafe(24)
    monkeypatch.setenv(
        "CONFIG_omero_managed_dir",
        {
            "relative": "data",
            "traversal": f"{expected}/../other",
        }.get(case, expected + "/"),
    )
    monkeypatch.setenv("OMERODIR", str(tmp_path))
    monkeypatch.setenv("OMERO_CLI_HOST", "test.invalid")
    monkeypatch.setenv("OMERO_CLI_PORT", "10003")
    monkeypatch.setenv("ROOTPASS", secret)
    monkeypatch.setattr(logging, "disable", Mock())
    persisted = Mock()
    persisted.__getitem__ = Mock(
        return_value=other if case == "persisted" else expected
    )
    if case == "missing":
        persisted.__getitem__.side_effect = KeyError(secret)
    reader = Mock(return_value=persisted)
    factory = Mock()
    client = factory.return_value
    session = client.createSession.return_value
    current = session.getConfigService.return_value.getConfigValue
    current.return_value = other if case == "active" else expected
    if case == "login":
        client.createSession.side_effect = OSError(secret)
    elif case == "runtime":
        current.side_effect = TimeoutError(secret)
    elif case == "close":
        client.closeSession.side_effect = ConnectionError(secret)
    monkeypatch.setitem(sys.modules, "omero", SimpleNamespace(client=factory))
    monkeypatch.setitem(sys.modules, "omero.config", SimpleNamespace(ConfigXml=reader))

    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert result.value.code == int(bool(diagnostic))
    out, err = capsys.readouterr()
    assert secret not in out + err
    assert str(tmp_path) not in out + err
    assert diagnostic in err
    if case in {"relative", "traversal"}:
        reader.assert_not_called()
    else:
        reader.assert_called_once_with(
            str(tmp_path / "etc" / "grid" / "config.xml"), read_only=True
        )
        persisted.close.assert_called_once_with()
    if case in {"relative", "traversal", "persisted", "missing"}:
        factory.assert_not_called()
        return
    factory.assert_called_once_with(host="test.invalid", port=10003)
    expected_calls = [
        call.setAgent("OMERO.healthcheck"),
        call.createSession("root", secret),
    ]
    if case != "login":
        expected_calls.extend(
            [
                call.createSession().closeOnDestroy(),
                call.createSession().getConfigService(),
                call.createSession()
                .getConfigService()
                .getConfigValue("omero.managed.dir"),
            ]
        )
    assert client.mock_calls == [*expected_calls, call.closeSession()]


@pytest.mark.parametrize(
    ("case", "diagnostic"),
    [
        ("ok", "Verified 2 trusted scripts"),
        ("changed", "content differs"),
        ("duplicate", "1 ambiguous"),
        ("other-folder", "1 missing"),
        ("empty", "Missing bundled Figure"),
        ("catalog", "ConnectionError"),
    ],
)
def test_trusted_scripts(case, diagnostic, monkeypatch, tmp_path, capsys):
    """Inputs: trusted paths and a catalog collision. Output: verify only; never modify scripts."""
    root = tmp_path / "lib" / "scripts"
    folder = root / "omero" / "figure_scripts"
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("package marker")
    if case != "empty":
        (folder / "Figure_To_Pdf.py").write_text("export")
    (folder / "Tool.py").write_text("tool")
    (folder / "Folder.py").mkdir()
    outside = "/operator/private/"
    inside = "omero/figure_scripts/"

    def record(number, path, name):
        """Inputs: catalog fields. Output: an OMERO OriginalFile-shaped result."""
        return SimpleNamespace(
            id=SimpleNamespace(val=number),
            path=SimpleNamespace(val=path),
            name=SimpleNamespace(val=name),
        )

    records = [
        record(11, "/" + inside, "Figure_To_Pdf.py"),
        record(12, outside, "Tool.py"),
        record(13, inside.rstrip("/"), "Tool.py"),
    ]
    if case == "duplicate":
        records.append(record(14, inside, "Tool.py"))
    elif case == "other-folder":
        records.pop()
    secret = secrets.token_urlsafe(24)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--scripts"])
    monkeypatch.setenv("OMERODIR", str(tmp_path))
    monkeypatch.setenv("OMERO_CLI_HOST", "test.invalid")
    monkeypatch.setenv("OMERO_CLI_PORT", "10003")
    monkeypatch.setenv("ROOTPASS", secret)
    monkeypatch.setattr(logging, "disable", Mock())
    factory = Mock()
    client = factory.return_value
    session = client.createSession.return_value
    service = session.getScriptService.return_value
    service.getScripts.return_value = records
    if case == "catalog":
        service.getScripts.side_effect = ConnectionError(secret)
    service.getScriptText.side_effect = {
        11: "export",
        13: secret if case == "changed" else "tool",
    }.__getitem__
    monkeypatch.setitem(sys.modules, "omero", SimpleNamespace(client=factory))
    monkeypatch.setitem(sys.modules, "omero.config", SimpleNamespace(ConfigXml=Mock()))

    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert result.value.code == int(case != "ok")
    out, err = capsys.readouterr()
    assert diagnostic in out + err
    assert secret not in out + err
    assert outside not in out + err
    if case == "empty":
        factory.assert_not_called()
        return
    client.closeSession.assert_called_once_with()
    session.closeOnDestroy.assert_called_once_with()
    expected = [call.getScripts()]
    if case in {"ok", "changed"}:
        expected.extend([call.getScriptText(11), call.getScriptText(13)])
    assert service.mock_calls == expected
    assert not session.deleteObjects.called
