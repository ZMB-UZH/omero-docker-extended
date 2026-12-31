"""Portable runtime fingerprints for classic and containerd Docker stores."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from typing import Callable, Sequence


def runtime_fingerprint(info: dict) -> str:
    """Inputs: Docker image inspection. Output: platform, launch settings and layer fingerprint."""
    # Docker's .Id may identify a config, manifest or multi-platform index.
    # Layer diff IDs always identify the uncompressed filesystem in order.
    layers = (info.get("RootFS") or {}).get("Layers")
    config = info.get("Config")
    if (
        not isinstance(layers, list)
        or not layers
        or not all(
            isinstance(d, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", d)
            for d in layers
        )
        or not isinstance(config, dict)
        or not info.get("Os")
        or not info.get("Architecture")
    ):
        raise ValueError("Incomplete Docker runtime image metadata.")
    payload = {
        "os": info["Os"],
        "arch": info["Architecture"],
        "variant": info.get("Variant") or "",
        "os_version": info.get("OsVersion") or "",
        "config": config,
        "layers": layers,
    }
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return "sha256:" + hashlib.sha256(encoded.encode("ascii")).hexdigest()


def runtime_inventory(
    references: Sequence[str],
    *,
    output: Callable[[list[str]], str] | None = None,
    expected: dict[str, str] | None = None,
) -> dict[str, str]:
    """Inputs: ordered Docker references and optional snapshot. Output: checked fingerprints."""
    if not references or len(set(references)) != len(references):
        raise ValueError("A nonempty, unique image list is required.")
    args = ["docker", "image", "inspect", "--format", "{{json .}}", "--", *references]
    if output is None:
        executable = shutil.which("docker")
        if not executable:
            raise RuntimeError("Docker CLI not found.")
        args[0] = executable
        data = subprocess.check_output(args, text=True)
    else:
        data = output(args)
    rows = data.split("\n")
    inspections = [json.loads(row) for row in rows if row.strip()]
    if len(inspections) != len(references) or not all(
        isinstance(row, dict) for row in inspections
    ):
        raise RuntimeError("Unexpected Docker image inventory.")
    current = {
        ref: runtime_fingerprint(row)
        for ref, row in zip(references, inspections, strict=True)
    }
    if expected is not None and current != expected:
        raise RuntimeError("Runtime images changed during packaging.")
    return current


def main(args: Sequence[str]) -> int:
    """Inputs: image references. Output: fingerprints only; never print inspection data."""
    try:
        fingerprints = runtime_inventory(args)
    except (ValueError, RuntimeError, subprocess.SubprocessError, OSError):
        print("Cannot verify Docker runtime images.", file=sys.stderr)
        return 1
    print("\n".join(fingerprints.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
