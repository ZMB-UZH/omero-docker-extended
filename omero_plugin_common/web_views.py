"""Shared web behavior for personal settings in the import and metadata plugins."""

from functools import wraps
import logging

from django.http import JsonResponse

from .request_utils import current_username, load_request_data
from .settings_store import UserSettingsStoreError

logger = logging.getLogger(__name__)


def require_non_root_user(view):
    """Inputs: OMERO view. Output: adapter for both supported gateway calling conventions."""

    @wraps(view)
    def wrapped(request, *args, conn=None, url=None, **kwargs):
        """Inputs: request, gateway, URL and view arguments. Output: view response or refusal."""
        if args and conn is None:
            conn, args = args[0], args[1:]
        if args and url is None:
            url, args = args[0], args[1:]
        username = str(current_username(request, conn) or "").strip()
        if not username:
            return JsonResponse({"error": "Unable to determine username."}, status=403)
        if username == "root":
            return JsonResponse(
                {"error": "PLEASE LOGIN AS REGULAR USER\nTO USE THIS PLUGIN"},
                status=403,
            )
        return view(request, *args, conn=conn, url=url, **kwargs)

    return wrapped


def save_settings_response(request, username, save, errors, messages):
    """Inputs: owner, request, plugin writer and strings. Output: confirmed settings or error."""
    if request.method != "POST":
        return JsonResponse({"error": errors.method_post_required()}, status=405)
    if not username:
        return JsonResponse(
            {"error": errors.unable_to_determine_username()}, status=400
        )
    try:
        payload = load_request_data(request).get("settings")
        if not isinstance(payload, dict):
            return JsonResponse(
                {"error": errors.invalid_user_settings_payload()}, status=400
            )
        save(username, payload)
    except UserSettingsStoreError:
        logger.error("User settings write failed.")
        return JsonResponse({"error": errors.user_settings_save_failed()}, status=500)
    except Exception as exc:
        logger.error("Cannot save user settings (%s).", type(exc).__name__)
        return JsonResponse({"error": errors.unexpected_error()}, status=500)
    return JsonResponse(
        {
            "success": True,
            "message": messages.user_settings_saved(),
            "settings": payload,
        }
    )
