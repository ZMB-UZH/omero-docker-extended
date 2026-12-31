"""Real timestamp, cache and response-boundary cases for the log viewer."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import RequestFactory

from omeroweb_admin_tools.config import LogConfig
from omeroweb_admin_tools.services import log_query as logs
from omeroweb_admin_tools.views import index_view as views


@pytest.fixture
def config():
    """Inputs: none. Output: synthetic Loki settings."""
    return LogConfig(
        loki_url="https://logs.invalid",
        timeout_seconds=1,
        lookback_seconds=60,
        max_entries=100,
        cache_max_bytes=16384,
        internal_file_batch_size=16,
        max_parallel_queries=2,
    )


def test_adjacent_entries_keep_nanoseconds():
    """Inputs: events on both sides of a second. Output: stable order and lossless cursors."""
    stamps = [1710000000999999999, 1710000001000000000, 1710000001000000001]
    result = logs._parse_entries_from_payload(
        {
            "data": {
                "result": [
                    {
                        "stream": {"level": "warn"},
                        "values": [[str(ns), "repeat"] for ns in stamps],
                    }
                ]
            }
        }
    )
    ordered = logs._cap_entries_per_container(result, 10)
    assert [views._parse_since_ns(e.timestamp) for e in ordered] == stamps[::-1]
    assert views._parse_since_ns("1970-01-01T01:00:00.123456789+01:00") == 123456789
    assert views._parse_since_ns("1969-12-31T23:59:59.999999999Z") == -1


def test_optional_structured_metadata_is_not_part_of_the_message():
    """Inputs: Loki records with an extra metadata object. Output: message and level only."""
    data = {
        "resultType": "streams",
        "result": [
            {
                "stream": {"level": "error"},
                "values": [
                    [
                        "1710000000000000123",
                        "worker received INFO",
                        {"trace_id": "extra"},
                    ],
                ],
            }
        ],
    }
    entries = logs._parse_entries_from_payload({"status": "success", "data": data})
    assert len(entries) == 1
    assert entries[0].level == "error"
    assert "extra" not in json.dumps(logs.serialize_entries(entries))


@pytest.mark.parametrize(
    "response",
    [
        {"status": "error", "error": "details not for display"},
        {"data": {"resultType": "matrix", "result": []}},
        {"data": {"result": "not a list"}},
        {"data": {"result": [{"values": [["123", "message", True]]}]}},
        {"data": {"result": [{"values": [["123"]]}]}},
        {"data": {"result": [{"values": [["123", 123]]}]}},
    ],
)
def test_bad_stream_is_not_presented_as_empty_success(response):
    """Inputs: incomplete response. Output: controlled query failure."""
    with pytest.raises(RuntimeError, match="Loki"):
        logs._parse_entries_from_payload(response)


def test_failed_estimate_releases_the_single_flight_key():
    """Inputs: failed cache sizing. Output: a later reader can retry rather than waiting."""

    def measure(value):
        """Inputs: measurement key. Output: first measurement fails in isolation."""
        if value == "first":
            raise ValueError("unmeasurable")
        return len(value)

    cache = logs._InMemoryTTLCache(10, 4, 4096, measure)
    with pytest.raises(ValueError, match="unmeasurable"):
        cache.get_or_load("sample", lambda: "first")
    assert not cache._inflight
    assert cache.get_or_load("sample", lambda: "second") == "second"


def test_multibyte_entries_cost_more_cache_memory():
    """Inputs: equal-length messages. Output: cache budgets reflect actual string sizes."""

    def size(message):
        """Inputs: message text. Output: estimated single-entry byte count."""
        return logs._estimate_log_entries_size(
            (logs.LogEntry("date", "service", "info", message),)
        )

    assert size("測" * 1000) > size("X" * 1000)


def test_time_window_and_cursor_are_exact(monkeypatch, config):
    """Inputs: nanosecond time and exclusive cursor. Output: exact boundaries, no inverted interval."""
    now = 1710000000000000123
    requests = []

    def request(url, **kwargs):
        """Inputs: Loki endpoint. Output: captured interval parameters and response."""
        requests.append(parse_qs(urlsplit(url).query))
        return SimpleNamespace(status_code=200, content=b'{"data":{"result":[]}}')

    monkeypatch.setattr(logs.requests, "get", request)
    monkeypatch.setattr(logs.time, "time_ns", lambda: now)
    logs._execute_loki_query(config, "query", 8, 2)
    logs._execute_loki_query(config, "query", 8, 2, now - 7)
    assert logs._execute_loki_query(config, "query", 8, 2, now)["data"]["result"] == []
    assert len(requests) == 2
    assert requests[0]["start"] == [str(now - 8_000_000_000)]
    assert requests[0]["end"] == [str(now)]
    assert requests[1]["start"] == [str(now - 6)]


def test_duplicate_selections_query_each_service_once():
    """Inputs: repeated checkboxes. Output: canonical service order without duplicate fanout."""
    request = RequestFactory().get(
        "/", {"container": ["omeroserver", "omeroserver", "omeroweb"]}
    )
    assert views._log_containers_from_request(request) == ["omeroserver", "omeroweb"]


@pytest.mark.parametrize(
    "stream",
    [
        {"stream": {"level": None}, "values": []},
        {"stream": {}, "values": None},
        {"stream": {}, "values": [["unknown", "entry"]]},
    ],
)
def test_incomplete_stream_returns_controlled_error(monkeypatch, stream, config):
    """Inputs: actual endpoint and malformed backend. Output: sanitized gateway error."""
    from omeroweb_admin_tools.views import utils

    request = RequestFactory().get("/", {"container": ["omeroserver"]})
    monkeypatch.setattr(views, "optional_log_config", lambda: config)
    monkeypatch.setattr(utils, "current_username", lambda *args: "root")
    monkeypatch.setattr(views, "_require_root_user", lambda *args: None)
    monkeypatch.setattr(
        logs, "_execute_loki_query", lambda *a, **k: {"data": {"result": [stream]}}
    )
    response = views.logs_data(request, conn=None)
    assert response.status_code == 502
    assert json.loads(response.content) == {"error": "Failed to fetch logs."}
