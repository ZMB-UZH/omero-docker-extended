from django.http import JsonResponse

from omero_plugin_common.request_utils import (
    current_username as _current_username,
    load_request_data as _load_request_data,
    parse_json_body,
)

from omero_plugin_common.web_views import require_non_root_user

__all__ = [
    "current_username",
    "json_error",
    "load_json_body",
    "load_request_data",
    "require_non_root_user",
]


def current_username(request, conn):
    """Return current username.

    Inputs: `request`, `conn`. Output: `_current_username` result.
    """
    return _current_username(request, conn)


def load_json_body(request):
    """Return load JSON body.

    Inputs: `request` Django request. Output: JSON-compatible value.
    """
    payload, _error = parse_json_body(request)
    return payload if payload is not None else {}


def load_request_data(request):
    """Return load request data.

    Inputs: `request`. Output: `_load_request_data` result.
    """
    return _load_request_data(request)


def json_error(message, status=400, extra=None):
    """Return the JSON error.

    Inputs: `message`, `status` status, `extra`. Output: Django `JsonResponse`.
    """
    payload = {"ok": False, "error": message}
    if extra:
        payload.update(extra)
    response = JsonResponse(payload, status=status)
    if status == 405:
        response["Allow"] = "POST"
    return response
