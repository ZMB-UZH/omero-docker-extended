"""
OMERO helper utilities.

Common functions for extracting data from OMERO objects.
"""

import logging

from .logging_utils import sanitize_log_value

logger = logging.getLogger(__name__)


def _value_or_raw(value):
    """Return an OMERO wrapper value when present, otherwise the raw object.

    Inputs: `value` input value. Output: value or raw result.
    """
    return value.getValue() if hasattr(value, "getValue") else value


def _call_or_none(obj, method_name: str):
    """Call an optional zero-argument accessor and return None when absent.

    Inputs: `obj`, `method_name` (str). Output: `method` result.
    """
    method = getattr(obj, method_name, None)
    if not callable(method):
        return None
    try:
        return method()
    except Exception:
        return None


def _owner_candidates(obj):
    """Look up a second owner only if the caller needs a fallback.

    Inputs: gateway model. Output: distinct owners in order of preference.
    """
    details = _call_or_none(obj, "getDetails")
    details_owner = _call_or_none(details, "getOwner") if details is not None else None
    if details_owner is not None:
        yield details_owner
    method_owner = _call_or_none(obj, "getOwner")
    if method_owner is not None and method_owner is not details_owner:
        yield method_owner


def _owner_from_details_or_method(obj):
    """Return the owner from details or method.

    Inputs: `obj`. Output: `next` result.
    """
    return next(_owner_candidates(obj), None)


def _safe_debug(message: str, *values) -> None:
    """Return safe debug.

    Inputs: `message`, `*values`. Output: None.
    """
    logger.debug(message, *(sanitize_log_value(value) for value in values))


def get_text(value_obj):
    """Extract text value from OMERO rtype objects.

    Inputs: `value_obj`. Output: text string.
    """
    try:
        return (
            _value_or_raw(value_obj)
            if hasattr(value_obj, "getValue")
            else value_obj.val
        )
    except Exception:
        return str(value_obj)


def get_id(obj):
    """Extract ID from OMERO object.

    Inputs: `obj`. Output: `_value_or_raw` result.
    """
    try:
        model_obj = getattr(obj, "_obj", None)
        if model_obj is not None:
            return model_obj.id.val
    except Exception as exc:
        _safe_debug("Falling back to getId() after internal ID lookup failed: %s", exc)
    try:
        return _value_or_raw(obj.getId())
    except Exception:
        return None


def get_owner_id(obj):
    """Extract owner ID from OMERO object.

    Inputs: `obj`. Output: `_value_or_raw` result or None.
    """
    if obj is None:
        return None
    for owner in _owner_candidates(obj):
        try:
            return _value_or_raw(owner.getId())
        except Exception as exc:
            _safe_debug("Failed to resolve owner ID: %s", exc)
    return None


def gateway_endpoint(conn, settings):
    """Inputs: gateway and Django settings. Output: OMERO host and optional numeric port."""
    host = (
        getattr(conn, "host", None)
        or getattr(conn, "_host", None)
        or getattr(settings, "OMERO_HOST", None)
    )
    port = (
        getattr(conn, "port", None)
        or getattr(conn, "_port", None)
        or getattr(settings, "OMERO_PORT", None)
    )
    try:
        return host, int(port) if port is not None else None
    except (TypeError, ValueError):
        return host, None


def is_owned_by_user(obj, owner_id):
    """Inputs: model and optional filter. Output: match, or True for an omitted filter."""
    return owner_id is None or owner_ids_match(get_owner_id(obj), owner_id)


def owner_ids_match(obj_owner_id, owner_id):
    """Inputs: two resolved IDs. Output: strict match, never a missing or invalid ID."""
    if obj_owner_id is None or owner_id is None:
        return False
    try:
        return int(obj_owner_id) == int(owner_id)
    except Exception:
        return False


def _current_user_id(conn):
    """Return current user ID.

    Inputs: `conn`. Output: `_value_or_raw` result or None.
    """
    try:
        user = conn.getUser()
        if user is not None:
            return _value_or_raw(user.getId())
    except Exception:
        return None
    return None


def _get_owner_username(obj):
    """Return owner username.

    Inputs: `obj`. Output: `str`.
    """
    if obj is None:
        return ""
    for owner in _owner_candidates(obj):
        for attr in ("getOmeName", "getName", "getFirstName"):
            try:
                value = getattr(owner, attr, None)
                value = value() if callable(value) else value
                if value is not None and (text := get_text(value)):
                    return text
            except Exception as exc:
                _safe_debug("Failed to get owner name via %s: %s", attr, exc)
                continue
        owner_id = get_id(owner)
        if owner_id is not None:
            return str(getattr(owner_id, "val", owner_id))
    return ""


def _has_read_write_permissions(obj):
    """Return whether read write permissions.

    Inputs: `obj`. Output: `bool`.
    """
    if obj is None:
        return False
    for attr in ("canEdit", "canWrite"):
        checker = getattr(obj, attr, None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception as exc:
                _safe_debug("Permission check via %s failed: %s", attr, exc)
                continue
    try:
        details = obj.getDetails()
        permissions = details.getPermissions() if details else None
        if permissions:
            return bool(permissions.isRead() and permissions.isWrite())
    except Exception:
        return False
    return False
