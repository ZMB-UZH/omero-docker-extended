"""Verify repository selection without contacting a registry or changing a subscription."""

import runpy
import subprocess
from unittest.mock import Mock, call

import pytest

from tools import scout_repository as scout


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Inputs: isolated CLI lookup and process runner. Output: fake responses and exact command lines."""
    docker = str(tmp_path / "docker")
    monkeypatch.setattr(
        scout.shutil, "which", lambda name: docker if name == "docker" else None
    )
    execute = Mock()
    monkeypatch.setattr(scout.subprocess, "run", execute)
    pause = Mock()
    monkeypatch.setattr(scout.time, "sleep", pause)
    return execute, pause, [docker, "scout", "repo"]


def result(text="", code=0, error=""):
    """Inputs: simulated console response. Output: completed CLI process."""
    return subprocess.CompletedProcess([], code, stdout=text, stderr=error)


def test_restored_or_new_release_already_enabled(monkeypatch, client):
    """Inputs: exact match in a nondefault organization. Output: a single filtered read and no enable."""
    execute, pause, prefix = client
    monkeypatch.setenv("DOCKER_REPOSITORY", "lab/data.with-dot")
    execute.return_value = result("REPOSITORY   STATUS\nlab/data.with-dot   enabled\n")
    runpy.run_path(scout.__file__, run_name="__main__")
    execute.assert_called_once_with(
        prefix
        + [
            "list",
            "--org",
            "lab",
            "--only-enabled",
            "--only-registry",
            "hub.docker.com",
        ],
        capture_output=True,
        timeout=60,
        text=True,
        check=False,
    )
    pause.assert_not_called()


def test_similar_names_never_match_and_visibility_can_lag(client):
    """Inputs: near matches and eventual visibility. Output: enable only once, then retry reads."""
    execute, pause, prefix = client
    wrong = result(
        "lab/dataXwith-dot\nlab/data.with-dot-test\notherlab/data.with-dot\n"
    )
    execute.side_effect = [wrong, result(), wrong, wrong, result("lab/data.with-dot")]
    scout.ensure_enabled("lab/data.with-dot")
    commands = [c.args[0] for c in execute.call_args_list]
    assert [cmd[3] for cmd in commands] == ["list", "enable", "list", "list", "list"]
    assert commands[1] == prefix + ["enable", "lab/data.with-dot", "--org", "lab"]
    assert pause.call_args_list == [call(1), call(2)]


def test_repeated_nonmatch_blocks_publication(client):
    """Inputs: activation without confirmation. Output: finite read retries and a blocking error."""
    execute, pause, _ = client
    execute.return_value = result()
    with pytest.raises(SystemExit, match="did not confirm"):
        scout.ensure_enabled("lab/samples")
    assert execute.call_count == 6
    assert pause.call_args_list == [call(1), call(2), call(4)]


def test_failures_do_not_enable_by_default_or_print_raw_cli_messages(
    monkeypatch, client
):
    """Inputs: invalid target, tool failures and plan limit. Output: safe errors and no fallback."""
    execute, _, _ = client
    with pytest.raises(ValueError):
        scout.ensure_enabled("not/a/hub/path")
    execute.assert_not_called()
    execute.side_effect = [
        result(code=2, error="sensitive diagnostic"),
        result(),
        result(code=1, error="Reached the repository limit for your plan"),
    ]
    with pytest.raises(SystemExit, match="list failed") as error:
        scout.ensure_enabled("lab/data")
    assert "sensitive" not in str(error.value)
    assert execute.call_count == 1
    with pytest.raises(SystemExit, match="repository limit"):
        scout.ensure_enabled("lab/data")
    monkeypatch.setattr(scout.shutil, "which", lambda _: None)
    with pytest.raises(SystemExit, match="not found"):
        scout.ensure_enabled("lab/data")
    assert execute.call_count == 3
