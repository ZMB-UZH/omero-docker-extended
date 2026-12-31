"""Persist namespaced OMERO annotations under concurrent first use."""


def save_namespaced_object(update, obj):
    """Inputs: OMERO update service and annotation or link. Output: confirmed saved object."""
    try:
        return update.saveAndReturnObject(obj)
    except Exception as exc:
        # OMERO's add_to_namespace trigger checks, then inserts. When two
        # first writers race, one INSERT rolls back the entire service call.
        # Never replay a timeout, lost response or a different constraint.
        message = getattr(exc, "message", None)
        if (
            not isinstance(message, str)
            or "constraint [namespace_name]" not in message
            or "ConstraintViolationException" not in message
        ):
            raise
        from omero import ValidationException

        if not isinstance(exc, ValidationException):
            raise

    return update.saveAndReturnObject(obj)
