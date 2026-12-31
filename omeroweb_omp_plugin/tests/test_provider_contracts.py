"""Provider-specific HTTP contracts using only synthetic inputs and replies."""

import json

import pytest
import requests

from omeroweb_omp_plugin.services import ai_assist as ai
from omeroweb_omp_plugin.services.ai_providers import API_ROOTS, MODEL_PREFERENCES
from omeroweb_omp_plugin.views import ai_credentials_view as credentials


def response(payload, status=200):
    """Inputs: synthetic body and status. Output: a requests response with JSON content."""
    reply = requests.Response()
    reply.status_code = status
    reply._content = json.dumps(payload).encode()
    return reply


@pytest.mark.parametrize(
    "configured, expected", [(None, None), (" 4 ", 4), ("1", 1), ("512", 512)]
)
def test_local_threads_are_optional_and_belong_to_the_runner(
    monkeypatch, configured, expected
):
    """Inputs: operator's CPU allocation. Output: matching option or Ollama's own default."""
    calls = []
    monkeypatch.setattr(ai, "OLLAMA_NUM_THREADS", configured)

    def send(url, **kwargs):
        """Inputs: generate request. Output: record the JSON options sent by the plugin."""
        calls.append(kwargs["json"]["options"])
        return response({"done": True, "response": "ok"})

    monkeypatch.setattr(requests, "post", send)
    assert ai._call_ai_provider_raw("local", "", "parse", 123) == "ok"
    assert len(calls) == 1
    assert calls[0]["num_predict"] == 123
    if expected is None:
        assert "num_thread" not in calls[0]
    else:
        assert calls[0]["num_thread"] == expected


@pytest.mark.parametrize("invalid", ["-1", "0", "1.5", "junk", "513", "9" * 5000])
def test_bad_runner_quota_stops_only_local_generation(monkeypatch, invalid):
    """Inputs: invalid override. Output: reject before sending a request; preserve local parsing."""
    monkeypatch.setattr(ai, "OLLAMA_NUM_THREADS", invalid)
    monkeypatch.setattr(
        requests, "post", lambda *_a, **_kw: pytest.fail("unexpected request")
    )
    with pytest.raises(ai.AiAssistError, match="Local AI is not configured"):
        ai._call_ai_provider_raw("local", "", "parse", 123)
    assert (
        ai.generate_ai_parsed_values("local", "", ["well_A01.tif"])["source"]
        == "layout"
    )


def test_ollama_schema_binds_answers_to_visible_columns(monkeypatch):
    """Inputs: local provider and a filtered layout. Output: exact boolean schema, grounded values."""
    calls = []

    def post(url, **options):
        """Inputs: local inference kwargs. Output: a constrained JSON selection."""
        body = options["json"]
        schema = body["format"]["properties"]["p1"]
        assert not schema["additionalProperties"]
        assert set(schema["required"]) == {"well", "ch"}
        assert all(
            field["type"] == "boolean" for field in schema["properties"].values()
        )
        assert not body["think"] and not body["stream"]
        calls.append(url)
        return response({"done": True, "response": '{"p1":{"well":false,"ch":true}}'})

    monkeypatch.setattr(requests, "post", post)
    names = ["well_A01_ch_FITC.tif", "well_B03_ch_CD45.tif"]
    parsed = ai.generate_ai_parsed_values(
        "local", "", names, custom_instructions="Keep only channel"
    )
    assert [row["values"] for row in parsed["rows"]] == [["FITC"], ["CD45"]]
    with pytest.raises(ai.AiAssistError):
        ai.generate_ai_parsed_values("unknown", "", names)
    assert len(calls) == 1


@pytest.mark.parametrize("provider", sorted(API_ROOTS))
def test_text_provider_uses_final_answer_and_preserves_selection(monkeypatch, provider):
    """Inputs: service name and local transport. Output: one request and two correctly filtered rows."""
    answer = '{"p1":{"well":false,"ch":true}}'
    thought = {"type": "thinking", "text": "not the answer"}
    message = {"type": "text", "text": answer}
    credential = "synthetic input"
    calls = []

    def post(url, *, headers, data, timeout, allow_redirects):
        """Inputs: outgoing request. Output: provider-native reply after checking its contract."""
        calls.append(url)
        assert not allow_redirects
        assert timeout > 0
        assert credential not in url and credential.encode() not in data
        assert any(credential in h for h in headers.values())
        body = json.loads(data)
        model = MODEL_PREFERENCES[provider][0]
        schema = ai.FieldSelection(["well_A01_ch_FITC.tif"], "").schema()
        named = {"name": "metadata_selection", "schema": schema}
        if provider == "gemini":
            assert headers["x-goog-api-key"] == credential
            assert url.endswith(f"/models/{model}:generateContent")
            config = body["generationConfig"]
            assert config["responseFormat"] == {
                "text": {"mimeType": "APPLICATION_JSON", "schema": schema}
            }
            assert config["thinkingConfig"]["thinkingLevel"] == "LOW"
            return response(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"thought": True, "text": "not the answer"},
                                    message,
                                ]
                            }
                        }
                    ]
                }
            )
        assert model == body["model"]
        if provider in ("xai", "perplexity"):
            endpoint = "agent" if provider == "perplexity" else "responses"
            assert url == API_ROOTS[provider] + "/" + endpoint
            assert not body["store"] and not body["tools"]
            if provider == "xai":
                assert body["text"]["format"] == {"type": "json_schema", **named}
            else:
                assert body["response_format"] == {
                    "type": "json_schema",
                    "json_schema": named,
                }
            assert "JSON" in body["input"]
            return response(
                {
                    "status": "completed",
                    "output": [
                        {"type": "reasoning"},
                        {
                            "type": "message",
                            "content": [
                                {"type": "citation"},
                                {"type": "output_text", "text": answer},
                            ],
                        },
                    ],
                }
            )
        if provider == "claude":
            assert url.endswith("/messages")
            assert headers["x-api-key"] == credential
            assert "temperature" not in body
            assert body["thinking"]["type"] == "disabled"
            assert body["output_config"]["format"] == {
                "type": "json_schema",
                "schema": schema,
            }
            return response({"stop_reason": "end_turn", "content": [thought, message]})
        if provider == "cohere":
            assert body["response_format"] == {"type": "json_object", "schema": schema}
            assert url.endswith("/v2/chat")
            assert body["thinking"]["type"] == "disabled"
            return response(
                {
                    "finish_reason": "COMPLETE",
                    "message": {"content": [thought, message]},
                }
            )
        assert url.endswith("/chat/completions") and body["include_reasoning"] is False
        assert body["response_format"] == {
            "type": "json_schema",
            "json_schema": {**named, "strict": True},
        }
        return response(
            {"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}
        )

    monkeypatch.setattr(requests, "post", post)
    result = ai.generate_ai_parsed_values(
        provider,
        credential,
        ["well_A01_ch_FITC.tif", "well_B03_ch_CD45.tif"],
        custom_instructions="Keep only the channel.",
    )
    assert len(calls) == 1
    assert [row["values"] for row in result["rows"]] == [["FITC"], ["CD45"]]


@pytest.mark.parametrize("provider", sorted(API_ROOTS))
def test_regex_requests_do_not_require_field_decisions(provider):
    """Inputs: regex prompt for each endpoint. Output: plain text, never a metadata schema."""
    _, body = ai._cloud_request(provider, MODEL_PREFERENCES[provider][0], "regex", 128)
    assert not body.keys() & {"text", "response_format", "output_config"}
    assert "responseFormat" not in body.get("generationConfig", {})


def test_groq_strict_mode_requires_a_compatible_model():
    """Inputs: alternative catalog models. Output: supported format per model."""
    schema = ai.FieldSelection(["well_A01_ch_FITC.tif"], "").schema()
    _, body = ai._cloud_request("groq", "llama-3.3-70b-versatile", "JSON", 256, schema)
    assert body["response_format"] == {"type": "json_object"}
    _, body = ai._cloud_request("groq", "openai/gpt-oss-120b", "JSON", 256, schema)
    assert body["response_format"]["json_schema"]["strict"]


@pytest.mark.parametrize(
    ("provider", "payload"),
    [
        ("claude", {"stop_reason": "max_tokens"}),
        ("xai", {"status": "incomplete"}),
        ("perplexity", {"output": [{"type": "reasoning"}]}),
        ("gemini", {"candidates": [{"finishReason": "MAX_TOKENS"}]}),
        ("cohere", {"finish_reason": "MAX_TOKENS"}),
        ("groq", {"choices": [{"finish_reason": "length"}]}),
    ],
)
def test_truncated_cloud_output_is_never_used(provider, payload):
    """Inputs: incomplete provider reply. Output: no partial metadata accepted."""
    with pytest.raises(ai.AiAssistError):
        ai._cloud_text(provider, payload)


@pytest.mark.parametrize("provider", ["local", "groq"])
@pytest.mark.parametrize(
    "failure", ["redirect", "incomplete", "nonobject", "malformed", "connection"]
)
def test_failed_calls_never_try_a_second_provider(monkeypatch, provider, failure):
    """Inputs: simulated transport failure. Output: error and no fallback request."""
    calls = []

    def post(url, **options):
        """Inputs: single request. Output: failure of the specified transport or response type."""
        calls.append(url)
        assert not options["allow_redirects"]
        if failure == "connection":
            raise requests.RequestException()
        if failure == "malformed":
            bad = response(None)
            bad._content = b"not-json"
            return bad
        if failure == "nonobject":
            return response([])
        if failure == "redirect":
            return response({"response": "ignore"}, status=307)
        return response({"done": False, "response": "partial"})

    monkeypatch.setattr(requests, "post", post)
    with pytest.raises(ai.AiAssistError):
        ai._call_ai_provider_raw(provider, "", "test", 120)
    assert len(calls) == 1


def test_catalog_requires_active_text_generation_entries():
    """Inputs: mixed catalog entries. Output: only active text generation models eligible."""
    assert not credentials._parse_openai_style_models({"data": 3})
    assert not credentials._parse_anthropic_models(
        {"data": [None, {"active": False, "id": "test"}]}
    )
    assert not credentials._parse_gemini_models(
        {
            "models": [
                {"name": "models/test", "supportedGenerationMethods": True},
                {
                    "name": "models/other",
                    "supportedGenerationMethods": ["embedContent"],
                },
            ]
        }
    )
    assert not credentials._parse_cohere_models({"models": "invalid", "data": [None]})
    assert ai._cloud_request("xai", "other", "hello", 20)[1].get("reasoning") is None
    assert (
        ai._cloud_request("cohere", "command-a", "hello", 20)[1].get("thinking") is None
    )
