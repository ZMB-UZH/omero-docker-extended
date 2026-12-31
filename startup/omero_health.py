"""Check server configuration or bundled script discovery in a private, short-lived session."""

import argparse
from collections import defaultdict
from contextlib import closing, contextmanager
import logging
import os
from pathlib import Path
import sys

import omero
from omero.config import ConfigXml


KEY = "omero.managed.dir"


class CheckFailed(Exception):
    """An actionable diagnostic that contains no installation or account details."""


def check_repository() -> None:
    """Inputs: server configuration and environment. Output: fail on path drift or login failure."""
    expected = Path(os.environ["CONFIG_omero_managed_dir"])
    if not expected.is_absolute() or ".." in expected.parts:
        raise CheckFailed("Managed repository path must be absolute")
    path = Path(os.environ["OMERODIR"]) / "etc" / "grid" / "config.xml"
    with closing(ConfigXml(str(path), read_only=True)) as config:
        if Path(config[KEY]) != expected:
            raise CheckFailed(
                "Persisted managed repository does not match configuration"
            )

    with private_session("OMERO.healthcheck") as session:
        if Path(session.getConfigService().getConfigValue(KEY)) != expected:
            raise CheckFailed("Active managed repository does not match configuration")


@contextmanager
def private_session(agent: str):
    """Inputs: probe label. Output: own a server session only during the check."""
    # A CLI login stores a reusable session. Probes must never use the CLI
    # session directory, or join, detach or terminate another client's session.
    client = omero.client(
        host=os.environ["OMERO_CLI_HOST"],
        port=int(os.environ["OMERO_CLI_PORT"]),
    )
    try:
        client.setAgent(agent)
        session = client.createSession("root", os.environ["ROOTPASS"])
        session.closeOnDestroy()
        yield session
    finally:
        client.closeSession()


def check_scripts() -> None:
    """Inputs: installed scripts. Output: verify one exact catalog entry per trusted path."""
    root = Path(os.environ["OMERODIR"]) / "lib" / "scripts"
    local = {
        path.relative_to(root).as_posix(): path
        for path in (root / "omero").rglob("*.py")
        if path.name != "__init__.py" and path.is_file()
    }
    if "omero/figure_scripts/Figure_To_Pdf.py" not in local:
        raise CheckFailed("Missing bundled Figure script; rebuild the server image")

    # OMERO discovers trusted files in lib/scripts. Never upload over an
    # existing entry or infer ownership from a filename in another directory.
    with private_session("OMERO.script-check") as session:
        service = session.getScriptService()
        entries: dict[str, list[int]] = defaultdict(list)
        for script in service.getScripts():
            key = f"{script.path.val.strip('/')}/{script.name.val}"
            if key in local:
                entries[key].append(script.id.val)
        missing = len(local) - len(entries)
        ambiguous = sum(len(ids) != 1 for ids in entries.values())
        if missing or ambiguous:
            raise CheckFailed(
                f"Script discovery incomplete: {missing} missing, {ambiguous} ambiguous"
            )
        for path, ids in entries.items():
            if service.getScriptText(ids[0]) != local[path].read_text(encoding="utf-8"):
                raise CheckFailed("Server script content differs from installed source")
    print(f"Verified {len(local)} trusted scripts by path and content.")


def main() -> int:
    """Inputs: probe environment. Output: a Docker health status without raw diagnostic data."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scripts",
        action="store_true",
        help="Check script discovery instead of repository settings",
    )
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        if args.scripts:
            check_scripts()
        else:
            check_repository()
    except CheckFailed as exc:
        print(f"OMERO: {exc}.", file=sys.stderr)
        return 1
    except Exception as exc:
        # OMERO exceptions may include endpoint, session or credential details.
        print(
            f"OMERO service check failed ({type(exc).__name__}).",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
