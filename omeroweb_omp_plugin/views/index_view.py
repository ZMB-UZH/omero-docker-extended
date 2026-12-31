from typing import Any

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import format_html_join
from django.views.decorators.csrf import ensure_csrf_cookie
from omeroweb.decorators import login_required
from omero_plugin_common.omero_helpers import (
    _current_user_id,
    _get_owner_username,
    get_owner_id as _get_owner_id,
    owner_ids_match,
)
from omero_plugin_common.logging_utils import sanitize_log_value, sanitized_exc_info
import json
import logging
import re
from ..services.core import (
    get_id,
    get_text,
    collect_images_by_selected_datasets,
    collect_dataset_summaries,
    parse_filename,
)
from ..services.parsing.filename_parser import is_supported_separator_pattern
from ..services.metadata_fields import FieldSelection
from ..services.parsed_rows import (
    AI_PREVIEW_LIMIT,
    MAX_FIELDS,
    InvalidPreview,
    index_rows,
    reviewed_values,
    align_columns,
)
from ..services.ai_assist import (
    AiAssistError,
    generate_ai_regex,
    generate_ai_parsed_values,
)
from ..services.data_store import (
    AiCredentialStoreError,
    get_ai_credential,
    load_user_settings,
)
from ..services.rate_limit import (
    build_rate_limit_message,
    check_major_action_rate_limit,
)
from ..services.filename_utils import suggest_separator_regex
from ..services.ai_providers import list_ai_provider_options
from ..views.utils import current_username, require_non_root_user
from ..strings import errors, messages
from ..constants import (
    CHUNK_SIZE,
    DEFAULT_VARIABLE_NAMES,
    MAX_PARSED_VARIABLES,
    MAX_VARIABLE_SET_ENTRIES,
)

logger = logging.getLogger(__name__)


def _is_owned_by_user(obj, user_id):
    """Inputs: model and explicit user ID. Output: confirmed ownership, never a wildcard."""
    return user_id is not None and owner_ids_match(_get_owner_id(obj), user_id)


def _get_permissions(obj):
    """Return the permissions.

    Inputs: `obj`. Output: `permissions`.
    """
    try:
        details = obj.getDetails()
        permissions = details.getPermissions() if details else None
        if permissions is not None:
            return permissions
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    for attr in ("getPermissions", "permissions"):
        try:
            permissions = getattr(obj, attr)
            permissions = permissions() if callable(permissions) else permissions
        except Exception:
            logger.debug("Failed to get permissions via %s", attr)
            continue
        if permissions is not None:
            return permissions
    return None


def _permissions_flag(permissions, attr):
    """Return the permissions flag.

    Inputs: `permissions`, `attr`. Output: `bool`.
    """
    try:
        flag = getattr(permissions, attr)
    except Exception:
        return False
    if callable(flag):
        try:
            return bool(flag())
        except Exception:
            return False
    return bool(flag)


def _has_read_write_permissions(obj):
    """Return whether read write permissions.

    Inputs: `obj`. Output: bool.
    """
    permissions = _get_permissions(obj)
    if permissions is None:
        return False
    return _permissions_flag(permissions, "isRead") and _permissions_flag(
        permissions, "isWrite"
    )


def _has_read_annotate_permissions(obj):
    """Return whether read annotate permissions.

    Inputs: `obj`. Output: bool.
    """
    permissions = _get_permissions(obj)
    if permissions is None:
        return False
    can_read = _permissions_flag(permissions, "isRead")
    can_write = _permissions_flag(permissions, "isWrite")
    can_annotate = _permissions_flag(permissions, "isAnnotate") or _permissions_flag(
        permissions, "canAnnotate"
    )
    return can_read and can_annotate and not can_write


def _iter_accessible_projects(conn):
    """Iterate over the accessible projects.

    Inputs: `conn` OMERO gateway connection. Output: iterator of yielded items.
    """
    if conn is None:
        return
    current_group = None
    try:
        current_group = conn.SERVICE_OPTS.getOmeroGroup()
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    try:
        conn.SERVICE_OPTS.setOmeroGroup("-1")
        try:
            for proj in conn.getObjects("Project"):
                yield proj
            return
        except Exception as exc:
            logger.warning(
                "Failed to query projects across all groups with SERVICE_OPTS: %s",
                sanitize_log_value(exc),
            )
        try:
            for proj in conn.getObjects("Project", opts={"group": "-1"}):
                yield proj
            return
        except Exception as exc:
            logger.warning(
                "Failed to query projects with opts group=-1: %s",
                sanitize_log_value(exc),
            )
    finally:
        if current_group is not None:
            try:
                conn.SERVICE_OPTS.setOmeroGroup(current_group)
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in index_view.py", exc_info=exc
                )
    try:
        for proj in conn.getObjects("Project"):
            yield proj
        return
    except Exception as exc:
        logger.warning(
            "Failed to query projects in current group: %s", sanitize_log_value(exc)
        )
    try:
        for proj in conn.listProjects():
            yield proj
    except Exception as exc:
        logger.warning("Failed to list projects: %s", sanitize_log_value(exc))
        return


def _iter_member_groups(conn):
    """Iterate over the member groups.

    Inputs: `conn` OMERO gateway connection. Output: `list`.
    """
    if conn is None:
        return []
    try:
        groups = conn.getGroupsMemberOf()
        if groups:
            return list(groups)
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    try:
        user = conn.getUser()
        if user is not None:
            groups = user.getGroups()
            if groups:
                return list(groups)
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    return []


def _group_member_count(conn, group):
    """Return the group member count.

    Inputs: `conn` OMERO gateway connection, `group`. Output: `int`.
    """
    for attr in (
        "getMemberCount",
        "getMembers",
        "getExperimenters",
        "getExperimenterIds",
    ):
        try:
            value = getattr(group, attr)()
        except Exception:
            logger.debug("Failed to get group member count via %s", attr)
            continue
        if value is None:
            continue
        if attr == "getMemberCount":
            try:
                if hasattr(value, "getValue"):
                    value = value.getValue()
                elif hasattr(value, "val"):
                    value = value.val
                return int(value)
            except Exception:
                logger.debug("Failed to convert member count to int for %s", attr)
                continue
        try:
            return len(list(value))
        except Exception:
            logger.debug("Failed to enumerate members via %s", attr)
            continue
    group_id = get_id(group)
    if group_id is None:
        return 0
    try:
        members = list(conn.getObjects("Experimenter", opts={"group": str(group_id)}))
        return len(members)
    except Exception:
        return 0


def _group_has_other_members(conn, group):
    """Return the group has other members.

    Inputs: `conn` OMERO gateway connection, `group`. Output: `bool`.
    """
    count = _group_member_count(conn, group)
    return count > 1


def _group_is_read_write(group):
    """If group has read-write permissions (RWRW-- or similar).

    Inputs: `group`. Output: bool.
    """
    permissions = _get_permissions(group)
    if permissions is None:
        return False
    try:
        perm_str = str(permissions)
        # Group permissions occupy positions 2-3 in strings like "rwrw--"
        # or "rwra--". Match the exact group fragment so read-annotate
        # groups are not misclassified as read-write.
        return perm_str.lower()[2:4] == "rw"
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    # Fallback: try the isGroupRead/isGroupWrite methods if they exist
    try:
        return _permissions_flag(permissions, "isGroupRead") and _permissions_flag(
            permissions, "isGroupWrite"
        )
    except Exception:
        return False


def _group_is_read_annotate(group):
    """If group has read-annotate permissions (RWRA-- or similar).

    Inputs: `group`. Output: bool.
    """
    permissions = _get_permissions(group)
    if permissions is None:
        return False
    try:
        perm_str = str(permissions)
        return perm_str.lower()[2:4] == "ra"
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    # Fallback
    try:
        return (
            _permissions_flag(permissions, "isGroupRead")
            and _permissions_flag(permissions, "isGroupAnnotate")
            and not _permissions_flag(permissions, "isGroupWrite")
        )
    except Exception:
        return False


def _has_collaboration_groups(conn):
    """Return whether collaboration groups.

    Inputs: `conn`. Output: bool.
    """
    for group in _iter_member_groups(conn):
        if not _group_has_other_members(conn, group):
            continue
        if _group_is_read_write(group) or _group_is_read_annotate(group):
            return True
    return False


def _get_object_group(obj):
    """Return object group.

    Inputs: `obj`. Output: `group` or None.
    """
    try:
        details = obj.getDetails()
        if details:
            group = details.getGroup()
            return group
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    return None


def _is_user_in_group(conn, group_id, user_id):
    """Return whether user in group.

    Inputs: `conn`, `group_id`, `user_id`. Output: bool.
    """
    if group_id is None or user_id is None:
        return False
    try:
        for group in _iter_member_groups(conn):
            gid = get_id(group)
            if gid and int(gid) == int(group_id):
                return True
    except Exception as exc:
        logger.debug("Suppressed non-fatal exception in index_view.py", exc_info=exc)
    return False


def _collect_project_payload(conn, user_id):
    """Collect the project payload.

    Inputs: `conn` OMERO gateway connection, `user_id`. Output: `dict`.
    """
    owned_projects = []
    collab_projects = []
    annotate_projects = []
    collab_available = _has_collaboration_groups(conn)
    try:
        for proj in _iter_accessible_projects(conn):
            pid = get_id(proj)
            pname = get_text(proj.getName())
            if pid is None:
                continue
            entry = {"id": str(pid), "name": pname}

            # Check if owned by current user
            if _is_owned_by_user(proj, user_id):
                owned_projects.append(entry)
                continue

            # NOT owned by user - check if it's a collaboration project
            # Get the group this project is in
            proj_group = _get_object_group(proj)
            if proj_group is None:
                continue

            group_id = get_id(proj_group)
            if group_id is None:
                continue

            # Check if we're a member of this project's group
            if not _is_user_in_group(conn, group_id, user_id):
                continue

            # We're in the same group - now check the group's permission level
            owner_name = _get_owner_username(proj) or "Unknown user"

            if _group_is_read_write(proj_group):
                # This is a read-write group, add as collaboration project
                collab_projects.append(
                    {**entry, "owner": owner_name, "access": "read_write"}
                )
            elif _group_is_read_annotate(proj_group):
                # This is a read-annotate group, add as collaboration project
                annotate_projects.append(
                    {**entry, "owner": owner_name, "access": "read_annotate"}
                )
            # else: private or read-only group, skip

    except Exception as exc:
        logger.error(
            "Error listing projects: %s",
            sanitize_log_value(exc),
            exc_info=sanitized_exc_info(exc),
        )
    return {
        "owned": owned_projects,
        "collab": collab_projects,
        "collab_annotate": annotate_projects,
        "collab_available": collab_available,
    }


def _get_accessible_project(conn, project_id, user_id):
    """Return accessible project.

    Inputs: `conn`, `project_id`, `user_id`. Output: tuple.
    """
    if not project_id:
        return None, None
    try:
        project = conn.getObject("Project", int(project_id))
    except Exception:
        project = None
    if project is None:
        return None, None
    if _is_owned_by_user(project, user_id):
        return project, "owned"
    proj_group = _get_object_group(project)
    if proj_group is None:
        return None, None
    group_id = get_id(proj_group)
    if not _is_user_in_group(conn, group_id, user_id):
        return None, None
    if _group_is_read_write(proj_group):
        return project, "read_write"
    if _group_is_read_annotate(proj_group):
        return project, "read_annotate"
    return None, None


def _suggest_separator_regex(filenames):
    """Return the suggest separator regex.

    Inputs: `filenames`. Output: `suggest_separator_regex` result.
    """
    return suggest_separator_regex(filenames)


def _safe_index_messages_json():
    """Return safe index messages JSON.

    Inputs: none. Output: `dumps` result.
    """
    try:
        return json.dumps(messages.index_messages())
    except Exception as exc:
        logger.warning(
            "Unable to build OMP index messages payload: %s",
            sanitize_log_value(exc),
            exc_info=sanitized_exc_info(exc),
        )
        return "{}"


@login_required()
@require_non_root_user
@ensure_csrf_cookie
def index(request, conn=None, _url=None, **kwargs):
    """OMP filename+metadata harverster UI.

    Inputs: `request` Django request, `conn` OMERO gateway connection, `_url`,
    `**kwargs` keyword arguments. Output: `context`.
    """
    projects: dict[str, list[Any]] = {
        "owned": [],
        "read_annotate": [],
        "read_only": [],
    }
    user_id = None

    def build_index_context(extra=None):
        """Build the index context.

        Inputs: `extra`. Output: `context`.
        """
        context = {
            "projects": projects,
            "error_message": "",
            "chunk_size": CHUNK_SIZE,
            "default_variable_names_json": json.dumps(DEFAULT_VARIABLE_NAMES),
            "saved_preferences": load_user_settings(current_username(request, conn)),
            "ai_max_fields": MAX_FIELDS,
            "max_parsed_variables": MAX_PARSED_VARIABLES,
            "max_variable_sets": MAX_VARIABLE_SET_ENTRIES,
            "messages_json": _safe_index_messages_json(),
            "user_id": user_id,
            "ai_provider_options_json": json.dumps(list_ai_provider_options()),
            "project_list_url": reverse("omeroweb_omp_plugin_projects"),
        }
        if extra:
            context.update(extra)
        return context

    try:
        user_id = _current_user_id(conn)

        # A data request checks the selected project directly. Enumerating all
        # memberships here made each AI or dataset request as expensive as login.
        action = request.POST.get("action") if request.method == "POST" else None
        if action not in {"list_datasets", "ai_regex", "ai_parse"}:
            projects = _collect_project_payload(conn, user_id)

        # ----------------------------------------------------
        # LIST DATASETS - NO RATE LIMIT (read-only, just listing)
        # ----------------------------------------------------
        if action == "list_datasets":
            project_id = request.POST.get("project")
            if not project_id:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )

            if user_id is None:
                return JsonResponse(
                    {"error": errors.unable_to_determine_username()}, status=400
                )

            project, project_access = _get_accessible_project(conn, project_id, user_id)
            if project is None:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )

            # NO RATE LIMIT - just listing datasets
            owner_filter = user_id if project_access == "owned" else None
            dataset_rows = collect_dataset_summaries(
                conn, project_id, owner_id=owner_filter
            )
            dataset_rows = sorted(
                dataset_rows,
                key=lambda row: (row.get("name") or "").casefold(),
            )
            return JsonResponse({"datasets": dataset_rows})

        if action == "ai_regex":
            project_id = request.POST.get("project")
            selected_dataset_ids_raw = request.POST.get("selected_datasets", "")
            provider = (request.POST.get("provider") or "local").strip().lower()
            model = (request.POST.get("model") or "").strip()

            if not project_id:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )
            if user_id is None:
                return JsonResponse(
                    {"error": errors.unable_to_determine_username()}, status=400
                )
            project, project_access = _get_accessible_project(conn, project_id, user_id)
            if project is None:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )

            if not selected_dataset_ids_raw.strip():
                return JsonResponse({"error": errors.datasets_required()}, status=400)

            selected_dataset_ids = []
            for ds_id in selected_dataset_ids_raw.split(","):
                ds_id = ds_id.strip()
                if not ds_id:
                    continue
                try:
                    selected_dataset_ids.append(int(ds_id))
                except ValueError:
                    continue

            if not selected_dataset_ids:
                return JsonResponse({"error": errors.datasets_required()}, status=400)

            allowed, remaining = check_major_action_rate_limit(request, conn)
            if not allowed:
                return JsonResponse(
                    {"error": build_rate_limit_message(remaining)},
                    status=429,
                )

            ds_list = collect_images_by_selected_datasets(
                conn,
                project_id,
                selected_dataset_ids,
                limit=200,
                owner_id=user_id if project_access == "owned" else None,
            )

            filenames = []
            for _, images in ds_list:
                for img in images:
                    try:
                        filenames.append(get_text(img.getName()))
                    except Exception:
                        logger.debug("Failed to get image name in regex suggestion")
                        continue

            if not filenames:
                return JsonResponse(
                    {"error": errors.no_filenames_available()}, status=400
                )

            if provider == "local":
                regex = _suggest_separator_regex(filenames)
                return JsonResponse({"regex": regex, "source": "local"})

            username = current_username(request, conn)
            if not username:
                return JsonResponse(
                    {"error": errors.unable_to_determine_username()},
                    status=400,
                )

            try:
                api_key = (get_ai_credential(username, provider) or "").strip()
            except AiCredentialStoreError as e:
                logger.error(
                    "AI provider lookup failed for regex generation: %s",
                    sanitize_log_value(e),
                    exc_info=sanitized_exc_info(e),
                )
                return JsonResponse(
                    {"error": errors.ai_credentials_fetch_failed()}, status=500
                )

            if not api_key:
                return JsonResponse(
                    {"error": errors.ai_api_key_required()},
                    status=400,
                )

            try:
                result = generate_ai_regex(
                    provider, api_key, filenames, model=model or None
                )
            except AiAssistError as e:
                logger.warning("AI regex request rejected: %s", sanitize_log_value(e))
                return JsonResponse(
                    {"error": errors.unable_to_process_filenames()}, status=400
                )
            except Exception as e:
                logger.error(
                    "AI regex provider failure: %s",
                    sanitize_log_value(e),
                    exc_info=sanitized_exc_info(e),
                )
                return JsonResponse(
                    {"error": errors.unable_to_process_filenames()},
                    status=500,
                )

            return JsonResponse(result)

        if action == "ai_parse":
            project_id = request.POST.get("project")
            selected_dataset_ids_raw = request.POST.get("selected_datasets", "")
            provider = (request.POST.get("provider") or "").strip().lower()
            model = (request.POST.get("model") or "").strip()
            custom_instructions = (
                request.POST.get("custom_instructions") or ""
            ).strip()

            if not project_id:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )
            if user_id is None:
                return JsonResponse(
                    {"error": errors.unable_to_determine_username()}, status=400
                )
            project, project_access = _get_accessible_project(conn, project_id, user_id)
            if project is None:
                return JsonResponse(
                    {"error": errors.select_project_first()}, status=400
                )
            if not selected_dataset_ids_raw.strip():
                return JsonResponse({"error": errors.datasets_required()}, status=400)

            selected_dataset_ids = []
            for ds_id in selected_dataset_ids_raw.split(","):
                ds_id = ds_id.strip()
                if not ds_id:
                    continue
                try:
                    selected_dataset_ids.append(int(ds_id))
                except ValueError:
                    continue

            if not selected_dataset_ids:
                return JsonResponse({"error": errors.datasets_required()}, status=400)

            allowed, remaining = check_major_action_rate_limit(request, conn)
            if not allowed:
                return JsonResponse(
                    {"error": build_rate_limit_message(remaining)}, status=429
                )

            ds_list = collect_images_by_selected_datasets(
                conn,
                project_id,
                selected_dataset_ids,
                limit=AI_PREVIEW_LIMIT + 1,
                distinct=True,
                owner_id=user_id if project_access == "owned" else None,
            )
            sources: dict[int, str] = {}
            limited = False
            for _, images in ds_list:
                for img in images:
                    if len(sources) == AI_PREVIEW_LIMIT:
                        limited = True
                        break
                    try:
                        iid = int(get_id(img))
                        name = get_text(img.getName())
                    except Exception:
                        logger.debug("Failed to get image name/id in AI parse")
                        continue
                    if name and name.strip():
                        sources[iid] = name

            if not sources:
                return JsonResponse(
                    {"error": errors.no_filenames_available()}, status=400
                )

            username = current_username(request, conn)
            if not username:
                return JsonResponse(
                    {"error": errors.unable_to_determine_username()}, status=400
                )

            numbers = request.POST.get("column_numbers")
            if numbers is not None and (provider or model or custom_instructions):
                return JsonResponse(
                    {"error": errors.invalid_column_numbers()}, status=400
                )

            api_key = ""
            if numbers is None and provider != "local":
                try:
                    api_key = (get_ai_credential(username, provider) or "").strip()
                except AiCredentialStoreError as e:
                    logger.error(
                        "AI provider lookup failed for AI parse: %s",
                        sanitize_log_value(e),
                        exc_info=sanitized_exc_info(e),
                    )
                    return JsonResponse(
                        {"error": errors.ai_credentials_fetch_failed()}, status=500
                    )

                if not api_key:
                    return JsonResponse(
                        {"error": errors.ai_api_key_required()}, status=400
                    )

            try:
                if numbers is None:
                    result = generate_ai_parsed_values(
                        provider,
                        api_key,
                        list(sources.values()),
                        model=model if provider != "local" and model else None,
                        custom_instructions=custom_instructions,
                    )
                else:
                    try:
                        selection = FieldSelection(list(sources.values()), "")
                    except ValueError:
                        raise AiAssistError(
                            errors.unsupported_filename_layout()
                        ) from None
                    try:
                        rows = selection.by_number(numbers)
                    except ValueError:
                        return JsonResponse(
                            {"error": errors.invalid_column_numbers()}, status=400
                        )
                    result = {"rows": rows, "source": "layout"}
            except AiAssistError as e:
                safe_reasons = (
                    errors.unsupported_filename_layout(),
                    errors.no_matching_fields(),
                    errors.local_model_configuration_invalid(),
                    errors.provider_unreachable(),
                    errors.provider_response_invalid_format(),
                    errors.provider_response_empty(),
                )
                reason = next(
                    (message for message in safe_reasons if message == str(e)),
                    errors.unable_to_process_filenames(),
                )
                return JsonResponse({"error": reason}, status=400)
            except Exception as e:
                logger.error(
                    "AI parse provider failure: %s",
                    sanitize_log_value(e),
                    exc_info=sanitized_exc_info(e),
                )
                return JsonResponse(
                    {"error": errors.unable_to_process_filenames()}, status=500
                )

            rows = result["rows"]
            if len(rows) != len(sources):
                return JsonResponse(
                    {"error": errors.invalid_ai_parsing_data()}, status=400
                )
            rows_with_ids = []
            for (iid, name), row in zip(sources.items(), rows):
                if row["filename"] != name:
                    return JsonResponse(
                        {"error": errors.invalid_ai_parsing_data()}, status=400
                    )
                rows_with_ids.append({"img_id": iid, **row})

            return JsonResponse(
                {"rows": rows_with_ids, "source": result["source"], "limited": limited}
            )

        # ----------------------------------------------------
        # PREVIEW MODE - WITH RATE LIMIT (major action)
        # ----------------------------------------------------
        if request.method == "POST" and action != "save_job":
            project_id = request.POST.get("project")
            raw_seps = request.POST.get("separator", "_")
            separator_mode = request.POST.get("separator_mode", "chars")
            selected_dataset_ids_raw = request.POST.get("selected_datasets", "")

            # READ USER SETTINGS FROM REQUEST
            user_chunk_size = request.POST.get("user_chunk_size")
            user_max_parsed = request.POST.get("user_max_parsed")
            user_max_sets = request.POST.get("user_max_sets")

            # Parse with fallback to constants
            try:
                chunk_size = int(user_chunk_size) if user_chunk_size else CHUNK_SIZE
            except (ValueError, TypeError):
                chunk_size = CHUNK_SIZE

            try:
                max_parsed = (
                    int(user_max_parsed) if user_max_parsed else MAX_PARSED_VARIABLES
                )
            except (ValueError, TypeError):
                max_parsed = MAX_PARSED_VARIABLES

            max_parsed = (
                min(MAX_FIELDS, max_parsed) if max_parsed > 0 else MAX_PARSED_VARIABLES
            )
            try:
                max_sets = (
                    int(user_max_sets) if user_max_sets else MAX_VARIABLE_SET_ENTRIES
                )
            except (ValueError, TypeError):
                max_sets = MAX_VARIABLE_SET_ENTRIES

            if not project_id:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.select_project_first(),
                        }
                    ),
                )
            if user_id is None:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.unable_to_determine_username(),
                        }
                    ),
                )

            project, project_access = _get_accessible_project(conn, project_id, user_id)
            if project is None:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.select_project_first(),
                        }
                    ),
                )

            if separator_mode != "ai_parse" and (not raw_seps or not raw_seps.strip()):
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.filename_input_empty(),
                        }
                    ),
                )

            if not selected_dataset_ids_raw.strip():
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.datasets_required(),
                        }
                    ),
                )

            project_label = f"{get_text(project.getName())} (ID {project_id})"

            ai_parsed_map = None
            headings: list[str] = []
            positions: dict[str, list[int]] = {}
            sep_pattern = None

            if separator_mode == "ai_parse":
                raw_ai_parsed = (request.POST.get("ai_parsed_json") or "").strip()

                if not raw_ai_parsed:
                    return render(
                        request,
                        "omeroweb_omp_plugin/index.html",
                        build_index_context(
                            {"error_message": errors.ai_parsing_data_missing()}
                        ),
                    )

                try:
                    ai_parsed_map = index_rows(json.loads(raw_ai_parsed))
                except (json.JSONDecodeError, InvalidPreview):
                    return render(
                        request,
                        "omeroweb_omp_plugin/index.html",
                        build_index_context(
                            {"error_message": errors.invalid_ai_parsing_data()}
                        ),
                    )

                headings, positions = align_columns(ai_parsed_map)
                if len(headings) > max_parsed:
                    return render(
                        request,
                        "omeroweb_omp_plugin/index.html",
                        build_index_context(
                            {
                                "error_message": errors.review_exceeds_column_limit(
                                    len(headings), max_parsed
                                )
                            }
                        ),
                    )

            elif separator_mode in ("regex", "ai_regex"):
                sep_pattern = raw_seps

                if not is_supported_separator_pattern(sep_pattern):
                    logger.warning(
                        "Rejected invalid regex pattern.",
                    )
                    return render(
                        request,
                        "omeroweb_omp_plugin/index.html",
                        build_index_context(
                            {"error_message": errors.invalid_regex_pattern()}
                        ),
                    )

            else:
                # character-based separators
                sep_pattern = f"(?:{'|'.join(re.escape(c) for c in raw_seps)})+"

            selected_dataset_ids = []
            if selected_dataset_ids_raw:
                for ds_id in selected_dataset_ids_raw.split(","):
                    ds_id = ds_id.strip()
                    if not ds_id:
                        continue
                    try:
                        selected_dataset_ids.append(int(ds_id))
                    except ValueError:
                        continue

            if not selected_dataset_ids:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.datasets_required(),
                        }
                    ),
                )

            # RATE LIMIT - preview is a major action (loads lots of data)
            allowed, remaining = check_major_action_rate_limit(request, conn)
            if not allowed:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": build_rate_limit_message(remaining),
                        }
                    ),
                )

            ds_list = collect_images_by_selected_datasets(
                conn,
                project_id,
                selected_dataset_ids,
                limit=AI_PREVIEW_LIMIT if ai_parsed_map is not None else 50,
                distinct=ai_parsed_map is not None,
                owner_id=user_id if project_access == "owned" else None,
            )

            total_images = sum(len(images) for _, images in ds_list)
            if total_images == 0:
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {
                            "error_message": errors.no_data_to_process(),
                        }
                    ),
                )

            preview_rows = []
            reviewed: dict[int, dict] = {}
            max_vars = max_vars_uncapped = len(headings)

            for ds, images in ds_list:
                ds_name = get_text(ds.getName())
                ds_id = get_id(ds)
                ds_label = f"{ds_name} [{ds_id}]"

                for img in images:
                    try:
                        iid = int(get_id(img))
                        fname = get_text(img.getName())
                        if separator_mode == "ai_parse" and ai_parsed_map is not None:
                            if iid in reviewed:
                                continue
                            parts = reviewed_values(ai_parsed_map, iid, fname)
                            slots = positions[str(iid)]
                            reviewed[iid] = {
                                "img_id": iid,
                                "filename": fname,
                                "values": parts,
                            }
                            if slots != list(range(len(parts))):
                                reviewed[iid]["positions"] = slots
                            pairs = sorted(zip(slots, parts, strict=True))
                        else:
                            parts = parse_filename(fname, sep_pattern)
                            max_vars_uncapped = max(max_vars_uncapped, len(parts))
                            parts_capped = parts[:max_parsed]
                            max_vars = max(max_vars, len(parts_capped))
                            pairs = list(enumerate(parts_capped))

                        vars_dict = {f"Var{i + 1}": part for i, part in pairs}
                        preview_rows.append((ds_label, iid, fname, vars_dict))
                    except InvalidPreview:
                        return render(
                            request,
                            "omeroweb_omp_plugin/index.html",
                            build_index_context(
                                {"error_message": errors.invalid_ai_parsing_data()}
                            ),
                        )
                    except Exception:
                        logger.debug("Failed to parse filename for preview row")
                        continue

            if ai_parsed_map is not None and len(reviewed) != len(ai_parsed_map):
                return render(
                    request,
                    "omeroweb_omp_plugin/index.html",
                    build_index_context(
                        {"error_message": errors.invalid_ai_parsing_data()}
                    ),
                )

            if max_vars == 0:
                max_vars = 1

            # Check if any filenames exceeded the limit
            vars_limit_exceeded = max_vars_uncapped > max_parsed
            preview_rows.sort(
                key=lambda row: (row[0] or "").casefold(),
            )

            preview_rows_payload = []
            for ds_label, img_id, fname, vars_dict in preview_rows:
                kv_display = format_html_join(
                    " | ",
                    "{}='{}'",
                    ((k[3:], v) for k, v in vars_dict.items()),
                )
                preview_rows_payload.append(
                    {
                        "ds_label": ds_label,
                        "img_id": img_id,
                        "filename": fname,
                        "vars_display": kv_display,
                    }
                )

            context = {
                "project_label": project_label,
                "separator_mode": separator_mode,
                "raw_seps": raw_seps,
                "preview_count": len(preview_rows_payload),
                "preview_rows": preview_rows_payload,
                "reviewed_rows": list(reviewed.values()),
                "reviewed_headings": headings,
                "max_vars": max_vars,
                "var_range": range(1, max_vars + 1),
                "project_id": project_id,
                "default_vars_json": json.dumps(DEFAULT_VARIABLE_NAMES),
                "saved_preferences": load_user_settings(
                    current_username(request, conn)
                ),
                "max_parsed_variables": max_parsed,
                "vars_limit_exceeded": vars_limit_exceeded,
                "max_vars_uncapped": max_vars_uncapped,
                "chunk_size": chunk_size,
                "max_variable_sets": max_sets,
                "messages_json": json.dumps(
                    messages.build_message_payload(messages.PREVIEW_MESSAGE_NAMES)
                ),
                "user_id": user_id,
            }

            return render(
                request,
                "omeroweb_omp_plugin/preview.html",
                context,
            )

        # ----------------------------------------------------
        # LANDING PAGE
        # ----------------------------------------------------
        return render(
            request,
            "omeroweb_omp_plugin/index.html",
            build_index_context(),
        )

    except Exception as e:
        logger.error(
            "Unhandled error in index(): %s",
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return render(
            request,
            "omeroweb_omp_plugin/index.html",
            build_index_context({"error_message": errors.unexpected_error()}),
            status=500,
        )


@login_required()
@require_non_root_user
def list_projects(request, conn=None, _url=None, **kwargs):
    """Return list projects.

    Inputs: `request`, `conn`, `_url`, `**kwargs`. Output: `JsonResponse` result.
    """
    user_id = _current_user_id(conn)
    payload = _collect_project_payload(conn, user_id)
    return JsonResponse(payload)


@login_required()
def root_status(request, conn=None, _url=None, **kwargs):
    """Return the root status.

    Inputs: `request` Django request, `conn` OMERO gateway connection, `_url`,
    `**kwargs` keyword arguments. Output: Django `JsonResponse`.
    """
    username = current_username(request, conn)
    return JsonResponse({"is_root_user": username == "root"})
