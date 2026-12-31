import logging

import omero
from django.conf import settings
from omero_plugin_common.web_views import require_non_root_user

from omero_plugin_common.env_utils import ENV_FILE_OMEROWEB, get_env
from omero_plugin_common.logging_utils import sanitize_log_value

from ..strings import errors
from omero_plugin_common.request_utils import (
    current_username as _current_username,
    load_request_data as _load_request_data,
    parse_json_body,
)

__all__ = [
    "current_username",
    "load_json_body",
    "load_request_data",
    "require_non_root_user",
    "resolve_omero_host_port",
    "validate_user_password",
]

logger = logging.getLogger(__name__)


def current_username(request, conn):
    """Return current username.

    Inputs: `request`, `conn`. Output: `_current_username` result.
    """
    return _current_username(request, conn)


def load_request_data(request):
    """Return load request data.

    Inputs: `request`. Output: `_load_request_data` result.
    """
    return _load_request_data(request)


def load_json_body(request):
    """Return load JSON body.

    Inputs: `request`. Output: tuple.
    """
    payload, error = parse_json_body(request)
    if error:
        return None, errors.invalid_json_body()
    return payload, None


def resolve_omero_host_port(conn):
    """Resolve the OMERO host port.

    Inputs: `conn` OMERO gateway connection. Output: `tuple`.
    """
    host = getattr(conn, "host", None) or getattr(conn, "_host", None)
    port = getattr(conn, "port", None) or getattr(conn, "_port", None)

    if not host:
        host = getattr(settings, "OMERO_HOST", None) or get_env(
            "OMEROHOST",
            env_file=ENV_FILE_OMEROWEB,
        )
    if not port:
        port = getattr(settings, "OMERO_PORT", None) or get_env(
            "OMERO_PORT",
            env_file=ENV_FILE_OMEROWEB,
        )

    if port is not None:
        try:
            port = int(port)
        except (TypeError, ValueError):
            port = None

    return host, port


def validate_user_password(conn, password):
    """Re-authenticate the current user without exposing the password to a shell.

    Inputs: `conn`, `password`. Output: tuple.
    """
    if not password:
        return False, errors.missing_password()

    username = current_username(None, conn)
    host, port = resolve_omero_host_port(conn)
    if not username or not host or not port:
        logger.error(
            "Unable to resolve OMERO connection details for re-authentication "
            "(username=%s, host=%s, port=%s).",
            sanitize_log_value(username),
            sanitize_log_value(host),
            sanitize_log_value(port),
        )
        return False, errors.validation_unavailable()

    client = omero.client(host=host, port=port)
    try:
        client.createSession(username, password)
    except Exception as exc:
        logger.warning(
            "Re-authentication failed for user %s: %s",
            sanitize_log_value(username),
            sanitize_log_value(exc),
        )
        return False, errors.wrong_password()
    finally:
        try:
            client.closeSession()
        except Exception as exc:
            logger.debug("Suppressed non-fatal exception in utils.py", exc_info=exc)

    return True, None
