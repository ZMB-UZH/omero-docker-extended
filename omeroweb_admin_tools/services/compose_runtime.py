"""Project-scoped read operations for the optional Compose diagnostics API."""

import json
import os
import socket
from http.client import HTTPConnection, HTTPException
from typing import Any
from urllib.parse import urlencode


def project_name() -> str:
    """Prefer the operator override, then the project resolved by Compose.

    Inputs: project settings. Output: resolved Compose project or empty name.
    """
    return (
        os.environ.get("ADMIN_TOOLS_COMPOSE_PROJECT_NAME", "").strip()
        or os.environ.get("OMERO_RUNTIME_COMPOSE_PROJECT", "").strip()
    )


def socket_path() -> str:
    """Inputs: socket override. Output: configured Docker socket path or default."""
    return (
        os.environ.get("ADMIN_TOOLS_DOCKER_SOCKET", "").strip()
        or "/var/run/docker.sock"
    )


def socket_required() -> bool:
    """Inputs: diagnostic policy. Output: whether missing Docker access is an error."""
    return os.environ.get("ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def socket_optional_and_absent() -> bool:
    """A missing optional socket differs from a configured but inaccessible one.

    Inputs: socket policy and path. Output: whether a missing socket warrants a skip.
    """
    if socket_required():
        return False
    try:
        os.stat(socket_path())
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def inventory_path(service: str = "") -> str:
    """Use label filters, not container names or a fixed deployment directory.

    Inputs: optional service. Output: project-scoped container listing URL.
    """
    labels = []
    if project := project_name():
        labels.append(f"com.docker.compose.project={project}")
    if service:
        labels.append(f"com.docker.compose.service={service}")
    params = {"all": "1"}
    if labels:
        params["filters"] = json.dumps({"label": labels}, separators=(",", ":"))
    return "/containers/json?" + urlencode(params)


class UnixSocketHTTPConnection(HTTPConnection):
    """Docker API client over a local Unix socket."""

    def __init__(self, path: str, timeout: float = 3.0):
        """Inputs: local path and timeout. Output: HTTP client bound to a Unix socket."""
        super().__init__("localhost", timeout=timeout)
        self.unix_socket_path = path

    def connect(self) -> None:
        """Inputs: socket address and timeout. Output: connected local transport."""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_socket_path)


def api_json(path: str, timeout_seconds: float = 4.0) -> tuple[bool, Any, str]:
    """Read an engine response; never include raw response bodies in operator messages.

    Inputs: engine path and timeout. Output: success flag, decoded data and safe error.
    """
    path_to_socket = socket_path()
    if not os.path.exists(path_to_socket):
        return False, None, "Docker socket not found or inaccessible."
    connection = UnixSocketHTTPConnection(path_to_socket, timeout=timeout_seconds)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            return False, None, f"Docker API returned HTTP {response.status}."
        payload = response.read()
        if not payload.strip():
            return False, None, "Docker API returned an empty response."
        return True, json.loads(payload), ""
    except PermissionError:
        return False, None, "Permission denied accessing Docker socket."
    except (OSError, HTTPException):
        return False, None, "Docker API request failed."
    except ValueError:
        return False, None, "Docker API returned invalid JSON."
    finally:
        connection.close()
