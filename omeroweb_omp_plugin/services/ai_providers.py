"""Model discovery and generation share the same service identities and defaults."""

API_ROOTS = {
    "groq": "https://api.groq.com/openai/v1",
    "xai": "https://api.grok.com/v1",
    "perplexity": "https://api.perplexity.ai/v1",
    "claude": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "cohere": "https://api.cohere.com",
}

MODEL_PREFERENCES = {
    "groq": ("openai/gpt-oss-20b", "llama-3.1-8b-instant", "llama-3.3-70b-versatile"),
    "gemini": ("gemini-3.8-flash", "gemini-3.5-flash-lite"),
    "claude": ("claude-haiku-5-5", "claude-sonnet-5-6"),
    "perplexity": ("google/gemini-3.8-flash",),
    "xai": ("grok-4.7",),
    "cohere": ("command-a-plus-05-2026", "command-a-03-2025"),
}


def provider_headers(provider, key):
    """Keep authentication in headers, never in the request URL.

    Inputs: provider and key. Output: provider-specific authentication headers.
    """
    if provider == "claude":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    if provider == "gemini":
        return {"x-goog-api-key": key}
    headers = {"Authorization": f"Bearer {key}"}
    if provider == "groq":
        headers["User-Agent"] = "omero-omp-plugin"
    return headers


AI_PROVIDER_OPTIONS = [
    {"value": "local", "label": "Local"},
    {"value": "groq", "label": "Groq"},
    {"value": "gemini", "label": "Gemini"},
    {"value": "claude", "label": "Claude"},
    {"value": "perplexity", "label": "Perplexity"},
    {"value": "xai", "label": "xAI"},
    {"value": "cohere", "label": "Cohere"},
]


def list_ai_provider_options():
    """Return list ai provider options.

    Inputs: none. Output: `list` result.
    """
    return [option.copy() for option in AI_PROVIDER_OPTIONS]
