"""Confirm Docker Hub analysis for the exact release or restore destination."""

from __future__ import annotations

import os
import shutil
import subprocess
import time

from tools.prebuilt_release_metadata import validate_docker_repository


def _scout(docker: str, *args: str) -> str:
    """Inputs: Docker executable and CLI arguments. Output: checked stdout or an actionable error."""
    result = subprocess.run(
        [docker, "scout", "repo", *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        # Keep raw organization listings and authentication details out of job logs.
        if (
            "reached the repository limit for your plan"
            in (result.stdout + result.stderr).lower()
        ):
            raise SystemExit(
                "Docker Scout repository limit reached. Review the namespace's plan "
                "and enabled repositories before retrying."
            )
        raise SystemExit(
            f"Docker Scout repo {args[0]} failed (exit {result.returncode})."
        )
    return result.stdout


def ensure_enabled(repository: str) -> None:
    """Inputs: a Docker Hub namespace/repository. Output: success only after exact readback."""
    repository = validate_docker_repository(repository)
    namespace = repository.split("/", 1)[0]
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI not found.")
    # --filter is a regular expression. Compare complete, literal repository
    # tokens in Hub results, independently of CLI substring matching.
    query = (
        "list",
        "--org",
        namespace,
        "--only-enabled",
        "--only-registry",
        "hub.docker.com",
    )
    if repository in _scout(docker, *query).split():
        return

    _scout(docker, "enable", repository, "--org", namespace)
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        if repository in _scout(docker, *query).split():
            return
    raise SystemExit(
        "Docker Scout did not confirm analysis for the exact Docker Hub repository."
    )


if __name__ == "__main__":
    ensure_enabled(os.environ["DOCKER_REPOSITORY"])
