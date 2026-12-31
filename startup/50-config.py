#!/usr/bin/env python3
"""Apply OMERO config files and CONFIG_ environment overrides."""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

LEGACY_CONFIG_ALIASES = {
    "omeroweb_upload": "omeroweb_import",
    "omeroweb_upload_index": "omeroweb_import_index",
    "/omeroweb_upload/": "/omeroweb_import/",
}


def version_sort_key(path: Path) -> tuple[tuple[int, int | str], ...]:
    """Return a natural sort key for versioned paths.

    Inputs: `path`. Output: tuple key.
    """
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.split(r"(\d+)", str(path))
        if part
    )


def resolve_omeroweb_root() -> Path:
    """Resolve the OMERO.web root from the environment contract.

    Inputs: none. Output: `Path`. Raises: RuntimeError when the contract is
    missing.
    """
    raw_root = os.environ.get("OMERO_WEB_ROOT")
    if not raw_root or raw_root.strip() == "":
        raise RuntimeError(
            "OMERO_WEB_ROOT is required for OMERO.web startup path discovery"
        )
    return Path(raw_root)


def resolve_venv_root(web_root: Path, configured_venv: str) -> Path:
    """Resolve a configured OMERO.web virtualenv root.

    Inputs: `web_root`, `configured_venv`. Output: `Path`.
    """
    venv_root = Path(configured_venv)
    return venv_root if venv_root.is_absolute() else web_root / venv_root


def resolve_omero_bin() -> str:
    """Resolve the OMERO bin.

    Inputs: none. Output: `str`. Raises: RuntimeError for the exercised failure path.
    """
    explicit = os.environ.get("OMERO_WEB_OMERO_BIN") or os.environ.get("OMERO_BIN")
    if explicit:
        return explicit

    from_path = shutil.which("omero")
    if from_path:
        return from_path

    configured_venv = os.environ.get("OMERO_WEB_VENV")
    web_root = resolve_omeroweb_root()
    candidates: list[Path] = []
    if configured_venv:
        candidates.append(
            resolve_venv_root(web_root, configured_venv) / "bin" / "omero"
        )
    candidates.extend(
        sorted(
            web_root.glob("venv*/bin/omero"),
            key=version_sort_key,
            reverse=True,
        )
    )

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise RuntimeError("Could not resolve an OMERO CLI binary for OMERO.web startup")


def resolve_python_bin(omero_bin: str) -> str:
    """Resolve the python bin.

    Inputs: `omero_bin` (str). Output: `str`. Raises: RuntimeError when validation or
    external operations fail.
    """
    explicit = os.environ.get("OMERO_WEB_PYTHON_BIN") or os.environ.get("PYTHON_BIN")
    if explicit:
        return explicit

    omero_path = Path(omero_bin)
    for candidate_name in ("python3", "python"):
        candidate = omero_path.with_name(candidate_name)
        if candidate.is_file():
            return str(candidate)

    configured_venv = os.environ.get("OMERO_WEB_VENV")
    web_root = resolve_omeroweb_root()
    candidates: list[Path] = []
    if configured_venv:
        venv_root = resolve_venv_root(web_root, configured_venv) / "bin"
        candidates.extend([venv_root / "python3", venv_root / "python"])
    for venv_root in sorted(
        web_root.glob("venv*/bin"),
        key=version_sort_key,
        reverse=True,
    ):
        candidates.extend([venv_root / "python3", venv_root / "python"])

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise RuntimeError(
        "Could not resolve a Python binary next to the OMERO CLI for startup validation"
    )


def resolve_config_glob(omero_bin: str) -> str:
    """Resolve the config glob.

    Inputs: `omero_bin` (str). Output: `str`.
    """
    explicit = os.environ.get("OMERO_CONFIG_GLOB") or os.environ.get(
        "OMERO_WEB_CONFIG_GLOB"
    )
    if explicit:
        return explicit

    for ancestor in Path(omero_bin).resolve().parents:
        config_dir = ancestor / "config"
        if config_dir.is_dir():
            return str(config_dir / "*.omero")

    return ""


def config_env_to_property(env_name: str) -> str:
    """Convert an environment variable name into an OMERO config property.

    Inputs: `env_name`. Output: `str`.
    """
    prop = env_name[7:]
    prop = re.sub(r"(?<=[^_])_(?=[^_])", ".", prop)
    prop = re.sub(r"__", "_", prop)
    return prop


def run_omero_command(omero_bin: str, *args: str, records: bytes | None = None) -> None:
    """Inputs: CLI path, arguments and optional UTF-8 data. Output: success or a redacted error."""
    # The CLI can echo property values in diagnostics. Preserve the exit
    # status without passing those messages on to container logs.
    configuring = args[0] == "config"
    try:
        subprocess.run(
            [omero_bin, *args],
            input=records,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"}
            if records is not None
            else None,
            stdout=subprocess.DEVNULL if configuring else None,
            stderr=subprocess.DEVNULL if configuring else None,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            f"OMERO configuration command failed (exit status {exc.returncode})."
        ) from None


def apply_properties(omero_bin: str, values: dict[str, str]) -> None:
    """Inputs: ordered OMERO properties. Output: CLI updates preserving each value exactly."""
    # Match the OMERO CLI property grammar before writing any part of the batch.
    if any(not re.fullmatch(r"[A-Za-z0-9._-]+", key) for key in values):
        raise ValueError("Invalid OMERO property name in CONFIG_ settings.")

    batch: list[str] = []

    def flush() -> None:
        """Inputs: pending key/value lines. Output: one checked, overriding config update."""
        if batch:
            run_omero_command(
                omero_bin,
                "config",
                "load",
                "-q",
                records="".join(batch).encode("utf-8"),
            )
            batch.clear()

    for name, value in values.items():
        # config load strips the line and treats a final backslash as a
        # continuation. Keep such values out of the line-oriented parser.
        if (
            "\n" in value
            or "\r" in value
            or value.endswith("\\")
            or value.rstrip() != value
        ):
            flush()
            run_omero_command(omero_bin, "config", "set", "--", name, value)
        else:
            batch.append(f"{name}={value}\n")
    flush()


def _normalize_aliases(value: object) -> object:
    """Normalize the aliases.

    Inputs: `value` (object) input value. Output: `object`.
    """
    if isinstance(value, str):
        return LEGACY_CONFIG_ALIASES.get(value, value)
    if isinstance(value, list):
        return [_normalize_aliases(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize_aliases(item) for key, item in value.items()}
    return value


def with_source_link(raw_links: str, url: str) -> str:
    """Preserve custom menus and append a link to the deployed source.

    Inputs: top-link JSON and a public HTTPS URL. Output: serialized OMERO links.
    """
    links = json.loads(raw_links)
    if not isinstance(links, list):
        raise ValueError("OMERO.web top links must be a JSON array")
    for item in links:
        if (
            isinstance(item, list)
            and len(item) >= 2
            and (
                item[1] == url
                or str(item[0]).strip().casefold() in {"source", "source code"}
            )
        ):
            return raw_links
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.username is None
            and parts.port != 0
            and not parts.query
            and not parts.fragment
            and not re.search(r'[\s\x00-\x1f\x7f<>"\\]', url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "Expected a public HTTPS source URL without credentials or parameters"
        )
    links.append(
        [
            "Source",
            url,
            {"title": "Source code for this deployment", "target": "_blank"},
        ]
    )
    return json.dumps(links, separators=(",", ":"))


def normalize_config_value(env_name: str, raw_value: str) -> str:
    """Normalize the config value.

    Inputs: `env_name` (str), `raw_value` (str) raw value. Output: `str`.
    """
    # The original default allowed the first importer to own a new group's
    # parent. The OMERO template delimiter changes ownership, not the disk path.
    if env_name == "CONFIG_omero_fs_repo_path" and raw_value == (
        "%group%/%user%/%year%-%month%-%day%/%time%"
    ):
        return "%group%//%user%/%year%-%month%-%day%/%time%"

    normalized_scalar = LEGACY_CONFIG_ALIASES.get(raw_value)
    if normalized_scalar is not None:
        return normalized_scalar

    stripped = raw_value.strip()
    if not stripped or stripped[0] not in "[{":
        return raw_value

    try:
        decoded = json.loads(raw_value)
    except json.JSONDecodeError:
        return raw_value

    normalized = _normalize_aliases(decoded)
    if normalized == decoded:
        return raw_value

    print(
        f"[50-config.py] Normalized legacy aliases in {env_name}",
        file=sys.stderr,
    )
    return json.dumps(normalized, separators=(",", ":"))


def parse_additional_apps(raw_value: str) -> list[str]:
    """Parse and validate the additional apps input.

    Inputs: `raw_value` (str) raw value. Output: `list[str]`. Raises: RuntimeError when
    validation or the called operation fails.
    """
    try:
        parsed = json.loads(raw_value)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "CONFIG_omero_web_apps must be a JSON array of app module names"
        ) from exc

    if not isinstance(parsed, list) or not all(
        isinstance(item, str) for item in parsed
    ):
        raise RuntimeError(
            "CONFIG_omero_web_apps must be a JSON array of app module names"
        )

    return parsed


def validate_additional_apps(python_bin: str, app_modules: list[str]) -> None:
    """Validate the additional apps.

    Inputs: `python_bin` (str), `app_modules` (list[str]). Output: None.
    """
    if not app_modules:
        return

    validation_script = """
import importlib
import sys

missing = []
for module_name in sys.argv[1:]:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name == module_name:
            missing.append(module_name)
        else:
            raise

if missing:
    sys.stderr.write(
        "Missing OMERO.web app modules referenced by CONFIG_omero_web_apps: "
        + ", ".join(missing)
        + "\\n"
    )
    sys.exit(1)
"""
    subprocess.run([python_bin, "-c", validation_script, *app_modules], check=True)


def main() -> int:
    """Run the `startup.50-config` command entrypoint.

    Inputs: none. Output: `int`.
    """
    omero_bin = resolve_omero_bin()
    python_bin = resolve_python_bin(omero_bin)
    config_glob = resolve_config_glob(omero_bin)

    normalized_config: dict[str, str] = {}
    for key in sorted(os.environ):
        if not key.startswith("CONFIG_"):
            continue
        normalized_config[key] = normalize_config_value(key, os.environ[key])

    menu = "CONFIG_omero_web_ui_top__links"
    source_url = os.environ.get("OMERO_PUBLIC_SOURCE_URL") or os.environ.get(
        "OMERO_BUILD_SOURCE_URL"
    )
    if source_url and normalized_config.get(menu):
        normalized_config[menu] = with_source_link(normalized_config[menu], source_url)

    additional_apps = normalized_config.get("CONFIG_omero_web_apps")
    if additional_apps is not None:
        validate_additional_apps(python_bin, parse_additional_apps(additional_apps))

    if config_glob and glob.glob(config_glob):
        run_omero_command(omero_bin, "load", "--glob", config_glob)

    apply_properties(
        omero_bin,
        {
            config_env_to_property(key): value
            for key, value in normalized_config.items()
        },
    )

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # pragma: no cover - exercised via subprocess
        print(f"[50-config.py] ERROR: {exc}", file=sys.stderr)
        raise
