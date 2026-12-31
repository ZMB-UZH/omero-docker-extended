import json
import logging
import time
import urllib.parse
from functools import partial
from typing import Any

import requests

from django.http import JsonResponse
from omeroweb.decorators import login_required
from omero_plugin_common.logging_utils import sanitize_log_value, sanitized_exc_info

from ..services.ai_providers import API_ROOTS, MODEL_PREFERENCES, provider_headers
from ..services.data_store import (
    AiCredentialStoreError,
    get_ai_credential,
    list_ai_credentials,
    save_ai_credentials,
)
from ..views.utils import current_username, load_request_data, require_non_root_user
from ..strings import errors, messages


logger = logging.getLogger(__name__)


_OPENAI_STYLE_PROVIDERS = {"groq", "xai", "perplexity"}

_MODEL_ENDPOINTS: dict[str, dict[str, Any]] = {
    provider: {
        "url": root
        + ("/v1/models?endpoint=chat" if provider == "cohere" else "/models"),
        "headers": partial(provider_headers, provider),
    }
    for provider, root in API_ROOTS.items()
}

_MODEL_PAGES = {
    # Page size parameter, next request parameter, cursor field in the response.
    "claude": ("limit", "after_id", "last_id"),
    "cohere": ("page_size", "page_token", "next_page_token"),
    "gemini": ("pageSize", "pageToken", "nextPageToken"),
}


_PROVIDER_TESTS = _MODEL_ENDPOINTS


def _validated_provider_url(url):
    """Return the validated provider URL.

    Inputs: `url` URL. Output: `urlunparse` result. Raises: ValueError when validation or the
    called operation fails.
    """
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Invalid provider URL")
    return urllib.parse.urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            "",
        )
    )


def _with_xai_credit_guidance(provider, status, message):
    """Return the with xai credit guidance.

    Inputs: `provider`, `status` status, `message`. Output: `message`.
    """
    if provider == "xai" and int(status or 0) == 403:
        return f"{message} xAI accounts need paid credits to access the API."
    return message


def _perform_connection_test(provider, api_key):
    """Return the perform connection test.

    Inputs: `provider`, `api_key`. Output: `tuple`.
    """
    provider = (provider or "").strip().lower()
    api_key = (api_key or "").strip()
    if not provider or not api_key:
        return False, errors.provider_and_key_required()

    config = _PROVIDER_TESTS.get(provider)
    if not config:
        return False, errors.connection_test_not_supported(provider)

    url = config["url"]
    headers = config["headers"](api_key)
    method = config.get("method", "GET")
    payload = config.get("payload")
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    try:
        response = requests.request(
            method=method,
            url=_validated_provider_url(url),
            headers=headers,
            data=data,
            timeout=8,
            allow_redirects=False,
        )
        status = int(response.status_code)
        if 200 <= status < 300:
            return True, errors.connection_test_passed()
        return (
            False,
            _with_xai_credit_guidance(
                provider,
                status,
                errors.connection_test_failed_status(status),
            ),
        )
    except requests.RequestException as exc:
        status = exc.response.status_code if exc.response is not None else 0
        message = (
            errors.connection_test_failed_status(status)
            if status
            else errors.connection_test_failed()
        )
        logger.warning("Model-list check failed for %s (HTTP %s)", provider, status)
        return False, _with_xai_credit_guidance(provider, status, message)
    except ValueError:
        return False, errors.connection_test_failed()


def _select_default_model(provider, model_ids):
    """Select the default model.

    Inputs: `provider`, `model_ids`. Output: select default model result.
    """
    preferences = MODEL_PREFERENCES.get(provider, ())
    for preferred in preferences:
        if preferred in model_ids:
            return preferred
    return model_ids[0] if model_ids else None


def _catalog_items(payload, key):
    """Treat malformed catalogs and disabled models as unavailable.

    Inputs: catalog and collection key. Output: enabled model records only.
    """
    items = payload.get(key)
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("active") is not False:
                yield item


def _credential_fields(request):
    """Inputs: request fields. Output: normalized provider and trimmed key."""
    data = load_request_data(request)
    provider = data.get("provider")
    api_key = data.get("api_key")
    return (
        provider.strip().lower() if isinstance(provider, str) else "",
        api_key.strip() if isinstance(api_key, str) else "",
    )


def _parse_openai_style_models(payload):
    """Parse and validate the openai style models input.

    Inputs: `payload` payload. Output: `models`.
    """
    models = []
    for item in _catalog_items(payload, "data"):
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        models.append(
            {
                "id": model_id,
                "context_length": item.get("context_length"),
            }
        )
    return models


def _parse_anthropic_models(payload):
    """Parse and validate the anthropic models input.

    Inputs: `payload` payload. Output: `models`.
    """
    models = []
    for item in _catalog_items(payload, "data"):
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        models.append({"id": model_id})
    return models


def _parse_gemini_models(payload):
    """Parse and validate the gemini models input.

    Inputs: `payload` payload. Output: `models`.
    """
    models = []
    for item in _catalog_items(payload, "models"):
        name = item.get("name")
        if not isinstance(name, str) or not name:
            continue
        methods = item.get("supportedGenerationMethods")
        if methods is not None and (
            not isinstance(methods, list) or "generateContent" not in methods
        ):
            continue
        model_id = name.split("/", 1)[-1]
        models.append(
            {
                "id": model_id,
                "display_name": item.get("displayName"),
                "input_token_limit": item.get("inputTokenLimit"),
                "output_token_limit": item.get("outputTokenLimit"),
            }
        )
    return models


def _parse_cohere_models(payload):
    """Parse and validate the cohere models input.

    Inputs: `payload` payload. Output: `models`.
    """
    models = []
    for item in _catalog_items(payload, "models"):
        model_id = item.get("name") or item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        models.append(
            {
                "id": model_id,
                "context_length": item.get("context_length"),
            }
        )
    for item in _catalog_items(payload, "data"):
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        models.append({"id": model_id})
    return models


@login_required()
@require_non_root_user
def list_credentials(request, conn=None, _url=None, **kwargs):
    """Return list credentials.

    Inputs: `request`, `conn`, `_url`, `**kwargs`. Output: `JsonResponse` result.
    """
    if request.method != "GET":
        return JsonResponse({"error": errors.method_get_required()}, status=405)

    username = current_username(request, conn)
    if not username:
        return JsonResponse(
            {"error": errors.unable_to_determine_username()}, status=400
        )

    try:
        providers = list_ai_credentials(username)
        return JsonResponse({"providers": providers})
    except AiCredentialStoreError as exc:
        logger.error(
            "AI credential store failure while listing credentials.",
            exc_info=sanitized_exc_info(exc),
        )
        return JsonResponse({"error": errors.ai_credentials_fetch_failed()}, status=500)
    except Exception as e:
        logger.error(
            "Unexpected error listing AI providers: %s",
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return JsonResponse({"error": errors.unexpected_error()}, status=500)


@login_required()
@require_non_root_user
def test_credentials(request, conn=None, _url=None, **kwargs):
    """Assert credentials.

    Inputs: `request` Django request, `conn` OMERO gateway connection, `_url`,
    `**kwargs` keyword arguments. Output: Django `JsonResponse`.
    """
    if request.method != "POST":
        return JsonResponse({"error": errors.method_post_required()}, status=405)

    try:
        provider, api_key = _credential_fields(request)
        if not provider:
            return JsonResponse(
                {"error": errors.provider_and_key_required()}, status=400
            )
        if not api_key:
            username = current_username(request, conn)
            if username:
                api_key = (get_ai_credential(username, provider) or "").strip()
        if not api_key:
            return JsonResponse({"error": errors.api_key_empty()}, status=400)

        ok, message = _perform_connection_test(provider, api_key)
        if not ok:
            return JsonResponse({"error": message}, status=400)
        return JsonResponse({"message": message})
    except Exception as e:
        logger.error(
            "Unexpected error testing AI provider: %s",
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return JsonResponse({"error": errors.unexpected_error()}, status=500)


@login_required()
@require_non_root_user
def save_credentials(request, conn=None, _url=None, **kwargs):
    """Save the credentials.

    Inputs: `request` Django request, `conn` OMERO gateway connection, `_url`,
    `**kwargs` keyword arguments. Output: Django `JsonResponse`.
    """
    if request.method != "POST":
        return JsonResponse({"error": errors.method_post_required()}, status=405)

    username = current_username(request, conn)
    if not username:
        return JsonResponse(
            {"error": errors.unable_to_determine_username()}, status=400
        )

    try:
        provider, api_key = _credential_fields(request)

        ok, message = _perform_connection_test(provider, api_key)
        if not ok:
            return JsonResponse({"error": message}, status=400)
        save_ai_credentials(username, provider, api_key)
        return JsonResponse({"message": messages.api_key_saved_status()})
    except AiCredentialStoreError as exc:
        logger.error(
            "AI credential store failure while saving credentials.",
            exc_info=sanitized_exc_info(exc),
        )
        return JsonResponse({"error": errors.ai_credentials_save_failed()}, status=500)
    except Exception as e:
        logger.error(
            "Unexpected error saving AI provider config: %s",
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return JsonResponse({"error": errors.unexpected_error()}, status=500)


def _catalog_page(provider, payload):
    """Inputs: provider and one response. Output: selectable models from that page."""
    if provider in _OPENAI_STYLE_PROVIDERS:
        return _parse_openai_style_models(payload)
    if provider == "claude":
        return _parse_anthropic_models(payload)
    if provider == "gemini":
        return _parse_gemini_models(payload)
    if provider == "cohere":
        return _parse_cohere_models(payload)
    return []


def _model_catalog(provider, url, headers):
    """Fetch complete catalogs without following URLs supplied by a response.

    Inputs: provider, catalog endpoint and headers. Output: model records or an HTTP error.
    """
    endpoint = _validated_provider_url(url)
    paging = _MODEL_PAGES.get(provider)
    params: dict[str, int | str] = {paging[0]: 1000} if paging else {}
    deadline = time.monotonic() + 8
    seen: set[str] = set()
    models = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or len(seen) >= 4:
            return [], 502
        response = requests.request(
            method="GET",
            url=endpoint,
            params=params.copy(),
            headers=headers,
            timeout=remaining,
            allow_redirects=False,
        )
        status = int(response.status_code)
        if not 200 <= status < 300:
            return [], status
        payload = response.json()
        if not isinstance(payload, dict):
            return [], 502
        models.extend(_catalog_page(provider, payload))
        if not paging or (provider == "claude" and not payload.get("has_more")):
            return models, None
        cursor = payload.get(paging[2])
        if provider != "claude" and cursor in ("", None):
            return models, None
        if not isinstance(cursor, str) or not cursor.strip() or cursor in seen:
            return [], 502
        seen.add(cursor)
        params[paging[1]] = cursor


@login_required()
@require_non_root_user
def list_models(request, conn=None, _url=None, **kwargs):
    """Return list models.

    Inputs: `request`, `conn`, `_url`, `**kwargs`. Output: `JsonResponse` result.
    """
    if request.method != "GET":
        return JsonResponse({"error": errors.method_get_required()}, status=405)

    provider = (request.GET.get("provider") or "").strip().lower()
    if not provider:
        return JsonResponse(
            {"models": [], "default_model": None, "supports_models": False}
        )

    username = current_username(request, conn)
    if not username:
        return JsonResponse(
            {"error": errors.unable_to_determine_username()}, status=400
        )

    try:
        api_key = (get_ai_credential(username, provider) or "").strip()
    except AiCredentialStoreError as exc:
        logger.error(
            "AI credential store failure while listing models.",
            exc_info=sanitized_exc_info(exc),
        )
        return JsonResponse({"error": errors.ai_credentials_fetch_failed()}, status=500)

    if not api_key:
        return JsonResponse({"error": errors.ai_api_key_required()}, status=400)

    config = _MODEL_ENDPOINTS.get(provider)
    if not config:
        return JsonResponse(
            {"models": [], "default_model": None, "supports_models": False}
        )

    url = config["url"]
    headers = config["headers"](api_key)
    try:
        models, status = _model_catalog(provider, url, headers)
        if status == 502:
            return JsonResponse({"error": errors.unexpected_error()}, status=502)
        if status is not None:
            message = _with_xai_credit_guidance(
                provider,
                status,
                errors.provider_http_status(status),
            )
            return JsonResponse({"error": message}, status=400)
    except requests.HTTPError as e:
        status = int(e.response.status_code) if e.response is not None else 0
        message = _with_xai_credit_guidance(
            provider,
            status,
            errors.provider_http_status(status),
        )
        return JsonResponse({"error": message}, status=400)
    except requests.RequestException as e:
        response_status = int(
            getattr(getattr(e, "response", None), "status_code", 0) or 0
        )
        if response_status > 0:
            message = _with_xai_credit_guidance(
                provider,
                response_status,
                errors.provider_http_status(response_status),
            )
            return JsonResponse({"error": message}, status=400)
        logger.error(
            "Unexpected error fetching models for %s: %s",
            sanitize_log_value(provider),
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return JsonResponse({"error": errors.unexpected_error()}, status=500)
    except ValueError:
        return JsonResponse({"error": errors.unexpected_error()}, status=500)
    except Exception as e:
        logger.error(
            "Unexpected error fetching models for %s: %s",
            sanitize_log_value(provider),
            sanitize_log_value(e),
            exc_info=sanitized_exc_info(e),
        )
        return JsonResponse({"error": errors.unexpected_error()}, status=500)

    # Catalogs can mix text generation with embeddings, speech and media models.
    unsupported = (
        "embed",
        "whisper",
        "transcribe",
        "audio",
        "image",
        "tts",
        "rerank",
        "moderation",
        "video",
    )
    catalog = {
        model["id"]: model
        for model in models
        if model["id"].strip()
        and not any(marker in model["id"].lower() for marker in unsupported)
    }
    models = sorted(catalog.values(), key=lambda model: model["id"].casefold())
    model_ids = [model["id"] for model in models]
    default_model = _select_default_model(provider, model_ids)

    if not models:
        return JsonResponse(
            {"models": [], "default_model": None, "supports_models": False}
        )

    return JsonResponse(
        {"models": models, "default_model": default_model, "supports_models": True}
    )
