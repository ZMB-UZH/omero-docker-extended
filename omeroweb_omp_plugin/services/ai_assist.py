import json
import logging
import re
import urllib.parse
from collections import Counter

import requests

from omero_plugin_common.logging_utils import sanitize_url_for_logging
from .filename_utils import (
    build_hyphen_protection_pattern,
    detect_label_value_pairs,
    extract_base_name,
    suggest_separator_regex,
)
from .metadata_fields import FieldSelection, NoMatchingFields
from .ai_providers import API_ROOTS, MODEL_PREFERENCES, provider_headers
from .parsing.filename_parser import is_supported_separator_pattern, parse_filename
from ..constants import (
    COMMON_SEPARATORS,
    OLLAMA_BASE_URL,
    OLLAMA_MODEL,
    OLLAMA_NUM_THREADS,
    OLLAMA_TIMEOUT_SECONDS,
)
from ..strings import errors

logger = logging.getLogger(__name__)


class AiAssistError(Exception):
    """Raised when AI assistance fails."""


def _extract_cohere_response_text(payload):
    """Extract the cohere response text.

    Inputs: `payload` payload. Output: `get` result.
    """
    if not payload:
        return None
    if payload.get("text"):
        return payload.get("text")
    if payload.get("response"):
        return payload.get("response")
    message = payload.get("message") or {}
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks = []
        for item in content:
            if isinstance(item, str):
                chunks.append(item)
            elif isinstance(item, dict) and item.get("type", "text") == "text":
                text = item.get("text")
                if text:
                    chunks.append(text)
        if chunks:
            return "".join(chunks)
    return None


def _suggest_separator_regex(filenames):
    """Return the suggest separator regex.

    Inputs: `filenames`. Output: `suggest_separator_regex` result.
    """
    return suggest_separator_regex(filenames, allowed_separators=COMMON_SEPARATORS)


def _summarize_separators(filenames):
    """Return the summarize separators.

    Inputs: `filenames`. Output: `join` result.
    """
    counts: Counter[str] = Counter()
    for name in filenames:
        base = extract_base_name(name)
        for char in base:
            if char in COMMON_SEPARATORS:
                counts[char] += 1
    if not counts:
        return ""
    top = [char for char, _ in counts.most_common(6)]
    return ", ".join(repr(char) for char in top)


def _separator_candidates(filenames):
    """Return the separator candidates.

    Inputs: `filenames`. Output: ID value.
    """
    counts: Counter[str] = Counter()
    for name in filenames:
        base = extract_base_name(name)
        for char in base:
            if char in COMMON_SEPARATORS:
                counts[char] += 1
    if not counts:
        return []
    top = counts.most_common()
    max_count = top[0][1]
    return [char for char, count in top if count >= max_count * 0.4][:6]


def _build_hyphen_hint(filenames):
    """Build the hyphen hint.

    Inputs: `filenames`. Output: `build_hyphen_protection_pattern` result.
    """
    has_pairs, detected_labels = detect_label_value_pairs(filenames)
    if not has_pairs:
        detected_labels = None
    return build_hyphen_protection_pattern(detected_labels)


def _build_prompt(filenames, strict=False):
    """Build the prompt.

    Inputs: `filenames`, `strict`. Output: build prompt result.
    """
    sample = filenames[:60]
    list_block = "\n".join(f"- {name}" for name in sample)
    separators = _summarize_separators(filenames)
    separator_hint = f"Common separators observed: {separators}\n" if separators else ""
    strict_lines = ""
    if strict:
        candidates = _separator_candidates(filenames)
        if candidates:
            strict_lines += (
                "Use only the following separators when building the regex: "
                f"{', '.join(repr(c) for c in candidates)}.\n"
            )
        if "-" in candidates:
            hyphen_hint = _build_hyphen_hint(filenames)
            strict_lines += (
                "If you need to split on hyphens, prefer this hyphen-safe pattern: "
                f"{hyphen_hint}\n"
            )
    return (
        "You generate a single regex pattern suitable for re.split.\n"
        "The regex must match separators (not tokens) and avoid capturing groups.\n"
        "Prefer a simple character-class or alternation using delimiters that appear.\n"
        "Avoid complex lookarounds unless absolutely required.\n"
        "Do not return a single separator unless it is the only delimiter present.\n"
        "Return only the regex pattern with no explanation or code fences.\n"
        f"{separator_hint}"
        f"{strict_lines}"
        "Filenames:\n"
        f"{list_block}\n"
        "Regex:"
    )


def _clean_regex(text):
    """Clean the regex.

    Inputs: `text`. Output: `strip` result.
    """
    if not text:
        return ""
    cleaned = text.strip()
    fenced = re.search(r"```(?:regex)?\s*([\s\S]+?)```", cleaned, re.IGNORECASE)
    if fenced:
        cleaned = fenced.group(1).strip()
    else:
        inline = re.search(r"`([^`]+)`", cleaned)
        if inline:
            cleaned = inline.group(1).strip()
    if cleaned.lower().startswith("regex:"):
        cleaned = cleaned.split(":", 1)[1].strip()
    lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return ""
    first = lines[0]
    if "regex:" in first.lower():
        first = first.split(":", 1)[1].strip()
    return first.strip().strip("'\"")


def _split_filename_with_regex(regex, filename):
    """Split the filename with regex.

    Inputs: `regex`, `filename`. Output: `tuple`.
    """
    base = extract_base_name(filename)
    parts = [part.strip() for part in parse_filename(filename, regex) if part.strip()]
    return base, parts


def _is_regex_reasonable(regex, filenames):
    """Return whether regex reasonable.

    Inputs: `regex`, `filenames`. Output: bool.
    """
    if not regex or not filenames:
        return False
    if not is_supported_separator_pattern(regex):
        return False

    sample = filenames[:20]
    successful_splits = 0
    token_count = 0
    single_char_tokens = 0

    for filename in sample:
        _, parts = _split_filename_with_regex(regex, filename)
        if not parts:
            continue
        if len(parts) <= 1:
            continue
        successful_splits += 1
        token_count += len(parts)
        single_char_tokens += sum(1 for part in parts if len(part) == 1)

    if not successful_splits:
        return False

    average_tokens = token_count / successful_splits
    single_char_ratio = single_char_tokens / max(token_count, 1)

    return average_tokens <= 8 and single_char_ratio <= 0.7


def _is_regex_too_generic(regex, filenames):
    """Return whether regex too generic.

    Inputs: `regex`, `filenames`. Output: bool.
    """
    if not regex:
        return True
    if not is_supported_separator_pattern(regex):
        return True

    stripped = regex.strip()
    if stripped in {".", ".+", ".*", "\\w", "\\W", "\\d", "\\D"}:
        return True

    sample = filenames[:20]
    overly_split = 0
    total = 0

    for filename in sample:
        _, parts = _split_filename_with_regex(regex, filename)
        if len(parts) <= 1:
            continue
        total += 1
        if len(parts) > 8 or sum(len(part) == 1 for part in parts) >= len(parts) * 0.8:
            overly_split += 1

    return total > 0 and overly_split >= max(1, total // 2)


def _post_json(url, headers, payload, timeout=15):
    """Return the post JSON.

    Inputs: `url` URL, `headers`, `payload` payload, `timeout` timeout seconds. Output:
    `json` result. Raises: AiAssistError when validation or the called operation fails.
    """
    parsed = urllib.parse.urlparse(str(url or ""))
    if parsed.scheme != "https" or not parsed.netloc:
        raise AiAssistError(errors.provider_unreachable())
    # Reconstruct the URL from validated components to prevent any
    # user-influenced path/query segments from altering scheme or host.
    validated_url = urllib.parse.urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            "",  # discard fragment
        )
    )
    data = json.dumps(payload).encode("utf-8")
    safe_url = sanitize_url_for_logging(validated_url)
    try:
        response = requests.post(
            validated_url,
            headers=headers,
            data=data,
            timeout=timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise AiAssistError(errors.provider_http_status(response.status_code))
        result = response.json()
        if not isinstance(result, dict):
            raise AiAssistError(errors.provider_response_invalid_format())
        return result
    except requests.HTTPError as exc:
        retry_after = (
            exc.response.headers.get("Retry-After")
            if exc.response is not None and exc.response.headers is not None
            else None
        )
        status_code = exc.response.status_code if exc.response is not None else 0
        # Provider errors can quote input, instructions or account details.
        logger.warning("AI provider HTTP %s from %s", status_code, safe_url)
        message = errors.provider_http_status(status_code)
        if retry_after:
            message = errors.provider_http_retry_after(message, retry_after)
        raise AiAssistError(message) from None
    except requests.exceptions.JSONDecodeError:
        raise AiAssistError(errors.provider_response_invalid_format()) from None
    except requests.RequestException:
        logger.warning("AI provider connection error for %s", safe_url)
        raise AiAssistError(errors.provider_unreachable()) from None


def _cloud_request(provider, model, prompt, max_tokens, schema=None):
    """Build requests for each provider's supported text-generation API.

    Inputs: provider, model, prompt, budget and optional JSON schema. Output: URL and JSON request.
    """
    root = API_ROOTS[provider]
    user = {"role": "user", "content": prompt}
    named_schema = {"name": "metadata_selection", "schema": schema}
    if provider in ("xai", "perplexity"):
        body = {
            "model": model,
            "input": prompt,
            "store": False,
            "tools": [],
            "max_output_tokens": max(1024, max_tokens),
        }
        if schema is not None:
            if provider == "xai":
                body["text"] = {"format": {"type": "json_schema", **named_schema}}
            else:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": named_schema,
                }
        if provider == "xai" and model.startswith("grok-4.7"):
            body["reasoning"] = {"effort": "low"}
        return root + ("/agent" if provider == "perplexity" else "/responses"), body
    if provider == "gemini":
        reference = urllib.parse.quote(model.removeprefix("models/"), safe="")
        config = {"maxOutputTokens": max(1024, max_tokens)}
        if model.removeprefix("models/").startswith(("gemini-3", "gemini-4")):
            config["thinkingConfig"] = {"thinkingLevel": "LOW"}
        if schema is not None:
            config["responseFormat"] = {
                "text": {"mimeType": "APPLICATION_JSON", "schema": schema}
            }
        return f"{root}/models/{reference}:generateContent", {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
    body = {"model": model, "messages": [user]}
    if provider == "claude":
        body.update(max_tokens=max_tokens, thinking={"type": "disabled"})
        if schema is not None:
            body["output_config"] = {
                "format": {"type": "json_schema", "schema": schema}
            }
        return root + "/messages", body
    if provider == "cohere":
        if schema is not None:
            body["response_format"] = {"type": "json_object", "schema": schema}
        body["max_tokens"] = max_tokens
        if model.startswith("command-a-plus"):
            body["thinking"] = {"type": "disabled"}
        return root + "/v2/chat", body
    if schema is not None:
        # Groq only offers strict schemas on the two hosted GPT-OSS models.
        body["response_format"] = (
            {"type": "json_schema", "json_schema": {**named_schema, "strict": True}}
            if model in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
            else {"type": "json_object"}
        )
    body["max_completion_tokens"] = max_tokens
    if model.startswith("openai/gpt-oss-"):
        body.update(
            reasoning_effort="low",
            include_reasoning=False,
            max_completion_tokens=max(1024, max_tokens),
        )
    return root + "/chat/completions", body


def _cloud_text(provider, response):
    """Return only the final text, not reasoning, citations or tool output.

    Inputs: provider and decoded reply. Output: final answer or an error on truncation.
    """
    try:
        if provider in ("xai", "perplexity"):
            if response.get("status", "completed") != "completed":
                raise AiAssistError(errors.provider_response_invalid_format())
            blocks = (
                part
                for item in response["output"]
                if item.get("type") == "message"
                for part in item["content"]
                if part.get("type") == "output_text"
            )
            content = "".join(part["text"] for part in blocks)
        elif provider == "claude":
            if response.get("stop_reason", "end_turn") not in {
                "end_turn",
                "stop_sequence",
            }:
                raise AiAssistError(errors.provider_response_invalid_format())
            content = "".join(
                part["text"]
                for part in response["content"]
                if part.get("type", "text") == "text"
            )
        elif provider == "gemini":
            candidate = response["candidates"][0]
            if candidate.get("finishReason", "STOP") != "STOP":
                raise AiAssistError(errors.provider_response_invalid_format())
            content = "".join(
                part["text"]
                for part in candidate["content"]["parts"]
                if not part.get("thought")
            )
        elif provider == "cohere":
            if response.get("finish_reason", "COMPLETE") != "COMPLETE":
                raise AiAssistError(errors.provider_response_invalid_format())
            content = _extract_cohere_response_text(response)
        else:
            choice = response["choices"][0]
            if choice.get("finish_reason", "stop") != "stop":
                raise AiAssistError(errors.provider_response_invalid_format())
            content = choice["message"]["content"]
    except (AttributeError, IndexError, KeyError, TypeError):
        raise AiAssistError(errors.provider_response_empty()) from None
    if not isinstance(content, str) or not content.strip():
        raise AiAssistError(errors.provider_response_empty())
    return content.strip()


def _call_ai_provider_raw(
    provider, api_key, prompt, max_tokens, model=None, *, output_schema=None
):
    """Use exactly the provider selected by the operator; never fail over to another.

    Inputs: provider, credentials, prompt and limits. Output: text from the selected model only.
    """
    provider = (provider or "").strip().lower()
    if provider in API_ROOTS:
        url, body = _cloud_request(
            provider,
            model or MODEL_PREFERENCES[provider][0],
            prompt,
            max_tokens,
            output_schema,
        )
        headers = {
            "Content-Type": "application/json",
            **provider_headers(provider, api_key),
        }
        return _cloud_text(provider, _post_json(url, headers, body))

    if provider == "local":
        url = f"{OLLAMA_BASE_URL}/api/generate"
        options = {"temperature": 0.0, "num_predict": max_tokens, "top_p": 0.1}
        if OLLAMA_NUM_THREADS:
            threads = OLLAMA_NUM_THREADS.strip()
            if not re.fullmatch(r"[1-9][0-9]{0,2}", threads) or int(threads) > 512:
                logger.error("OMP_OLLAMA_NUM_THREADS must be an integer from 1 to 512.")
                raise AiAssistError(errors.local_model_configuration_invalid())
            options["num_thread"] = int(threads)
        payload = {
            "model": model or OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": options,
        }
        if output_schema is not None:
            payload["format"] = output_schema
        try:
            response = requests.post(
                url,
                json=payload,
                timeout=OLLAMA_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
            response.raise_for_status()
            if not 200 <= response.status_code < 300:
                raise AiAssistError(errors.provider_http_status(response.status_code))
            data = response.json()
            if (
                not isinstance(data, dict)
                or data.get("done") is False
                or data.get("done_reason", "stop") != "stop"
            ):
                raise AiAssistError(errors.provider_response_invalid_format())
            answer = data.get("response")
            content = answer.strip() if isinstance(answer, str) else ""
            if not content:
                raise AiAssistError(errors.provider_response_empty())
            return content
        except requests.exceptions.JSONDecodeError:
            raise AiAssistError(errors.provider_response_invalid_format()) from None
        except requests.ConnectionError:
            logger.warning("Local AI (Ollama) not reachable")
            raise AiAssistError(errors.provider_unreachable()) from None
        except requests.Timeout:
            logger.warning(
                "Local AI (Ollama) timed out after %ds", OLLAMA_TIMEOUT_SECONDS
            )
            raise AiAssistError(errors.provider_unreachable()) from None
        except requests.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else 0
            logger.warning("Local AI (Ollama) HTTP error %s", status_code)
            raise AiAssistError(errors.provider_http_status(status_code)) from None
        except requests.RequestException:
            raise AiAssistError(errors.provider_unreachable()) from None

    raise AiAssistError(errors.provider_not_supported(provider))


def generate_ai_regex(provider, api_key, filenames, model=None):
    """Generate AI regex.

    Inputs: `provider`, `api_key`, `filenames`, `model`. Output: `dict`. Raises:
    AiAssistError when validation or the called operation fails.
    """
    provider = (provider or "").strip().lower()
    if not provider:
        raise AiAssistError(errors.provider_required())
    if not filenames:
        raise AiAssistError(errors.no_filenames_provided())
    prompt = _build_prompt(filenames)

    content = _call_ai_provider_raw(provider, api_key, prompt, 120, model=model)

    regex = _clean_regex(content)
    if not regex:
        raise AiAssistError(errors.provider_response_no_regex())

    if not _is_regex_reasonable(regex, filenames) or _is_regex_too_generic(
        regex, filenames
    ):
        retry_prompt = _build_prompt(filenames, strict=True)
        retry_content = _call_ai_provider_raw(
            provider, api_key, retry_prompt, 120, model=model
        )
        retry_regex = _clean_regex(retry_content)
        if (
            retry_regex
            and _is_regex_reasonable(retry_regex, filenames)
            and not _is_regex_too_generic(retry_regex, filenames)
        ):
            regex = retry_regex
        else:
            regex = ""

    if not regex or not _is_regex_reasonable(regex, filenames):
        fallback = _suggest_separator_regex(filenames)
        if fallback:
            if fallback != regex:
                logger.warning(
                    "AI regex looked unreliable; using heuristic suggestion."
                )
            return {
                "regex": fallback,
                "source": "fallback",
                "ai_regex": regex,
                "fallback_reason": "ai_regex_unreliable",
            }

    return {"regex": regex, "source": "ai", "ai_regex": regex}


def generate_ai_parsed_values(
    provider, api_key, filenames, model=None, custom_instructions=""
):
    """Infer a selection per layout, then retrieve values from each original name.

    Inputs: names and provider settings. Output: ordered review rows with their source.
    """
    provider = (provider or "").strip().lower()
    if not provider:
        raise AiAssistError(errors.provider_required())
    if not filenames:
        raise AiAssistError(errors.no_filenames_provided())
    if provider != "local" and provider not in API_ROOTS:
        raise AiAssistError(errors.provider_not_supported(provider))
    try:
        selection = FieldSelection(filenames, custom_instructions)
        if selection.unambiguous():
            return {"rows": selection.project(), "source": "layout"}
        prompt = selection.prompt()
    except ValueError:
        raise AiAssistError(errors.unsupported_filename_layout()) from None
    content = _call_ai_provider_raw(
        provider,
        api_key,
        prompt,
        max(
            128,
            sum(
                20 + 12 * len(layout.examples) for layout in selection.layouts.values()
            ),
        ),
        model=model,
        output_schema=selection.schema(),
    )
    try:
        rows = selection.apply(content)
    except NoMatchingFields:
        raise AiAssistError(errors.no_matching_fields()) from None
    except (ValueError, TypeError):
        raise AiAssistError(errors.provider_response_invalid_format()) from None
    return {"rows": rows, "source": "ai"}
