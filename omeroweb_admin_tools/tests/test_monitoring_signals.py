"""Tests for dashboard data from independent metric, scrape, probe and runtime sources."""

import json
from types import SimpleNamespace

import pytest
import requests

from omeroweb_admin_tools.views import index_view as view

BASE = "https://metrics.test:9090/prefix"


def sample(labels, value):
    """Inputs: labels and value. Output: fixed-time vector sample."""
    return {"metric": labels, "value": [1700000000, value]}


def response(data, status=200):
    """Inputs: payload and status. Output: Prometheus response double."""
    return SimpleNamespace(
        status_code=status,
        json=lambda: {"status": "success", "data": data},
    )


def test_host_snapshot_is_finite_and_uses_a_single_instant(monkeypatch):
    """Inputs: labeled endpoint and state. Output: scrape target record."""
    monkeypatch.setenv("ADMIN_TOOLS_TLS_CA_FILE", "/test/ca.pem")
    queries = []
    values = [
        ("memory_usage_percent", "7.125"),
        ("disk_usage_percent", "NaN"),
        ("cpu_usage_percent", "0"),
        ("network_receive_bps", "+Inf"),
        ("something_else", "7"),
        ("network_transmit_bps", "bad"),
    ]

    def get(url, **kwargs):
        """Inputs: host query. Output: checked request and synthetic readings."""
        assert url == BASE + "/api/v1/query"
        assert kwargs["allow_redirects"] is False
        assert kwargs["verify"] == "/test/ca.pem"
        queries.append(kwargs["params"]["query"])
        return response(
            {
                "resultType": "vector",
                "result": [
                    sample({"omero_resource": key}, value) for key, value in values
                ],
            }
        )

    monkeypatch.setattr(view.requests, "get", get)
    metrics = view._collect_system_metrics(BASE)
    assert metrics == dict(
        cpu_usage_percent=0.0,
        memory_usage_percent=7.125,
        disk_usage_percent=None,
        network_receive_bps=None,
        network_transmit_bps=None,
    )
    assert len(queries) == 1
    assert all(queries[0].count(f'"{key}"') == 1 for key in metrics)
    json.dumps(metrics, allow_nan=False)
    values.extend([("cpu_usage_percent", "99"), ("disk_usage_percent", True)])
    assert view._collect_system_metrics(BASE)["cpu_usage_percent"] is None


def target(job, instance, health="up"):
    """Inputs: target and probe fixtures. Output: dashboard with controlled network replies."""
    return {
        "health": health,
        "scrapeUrl": "https://exporter.test:9115/probe?module=test",
        "labels": {"job": job, "instance": instance},
    }


def dashboard(monkeypatch, targets, samples):
    """Inputs: missing, duplicate and invalid samples. Output: one query and finite unambiguous readings."""
    monkeypatch.setattr(
        view,
        "_load_compose_health_data",
        lambda containers: (
            {"plugin_db": True},
            {"plugin_db": {"state": "running", "health": "healthy"}},
        ),
    )
    monkeypatch.setattr(
        view, "_collect_recently_seen_services", lambda url: ["plugin_db", "web"]
    )

    def get(url, **kwargs):
        """Inputs: dashboard query. Output: target or probe response by endpoint."""
        if url == BASE + "/api/v1/targets":
            return response({"activeTargets": targets})
        assert kwargs["params"]["query"] == "probe_success"
        if samples is None:
            raise requests.Timeout()
        return response({"resultType": "vector", "result": samples})

    monkeypatch.setattr(view.requests, "get", get)
    return view._monitoring_targets_overview(BASE, ["worker"], None)


def test_successful_scrapes_do_not_hide_failed_or_missing_endpoints(monkeypatch):
    """Inputs: healthy scrapes. Output: failed and missing endpoint probes stay visible."""
    targets = [
        target("backup", "plugin-db:5432"),
        target("sql", "plugin-db:5432"),
        target("http", "https://web/health"),
        target("http", "https://web/other"),
        target("http", "https://worker/status", "down"),
        target("http", "https://[::1]:9090"),
    ]
    samples = [
        sample(t["labels"], val)
        for t, val in zip(targets, ["0", "1", "1", "NaN", "1", "1"], strict=True)
    ]
    samples += [sample({"job": "unrelated", "instance": "https://web/other"}, "0")]
    result = dashboard(monkeypatch, targets, samples)
    assert (result["up"], result["down"]) == (5, 1)
    assert result["probes"] == {"up": 3, "down": 1, "unknown": 2}
    services = {s["service"]: s for s in result["services"]}
    assert services["plugin_db"]["health"] == "healthy"
    assert services["plugin_db"]["probe"] == "down"
    assert services["web"]["probe"] == services["worker"]["probe"] == "unknown"
    assert services["web"]["health"] == "seen"
    assert dashboard(monkeypatch, targets[::-1], samples[::-1]) == result


@pytest.mark.parametrize(
    "samples", [None, [], [None, {"metric": None}], [sample({}, 0)]]
)
def test_probe_outage_keeps_container_and_scrape_evidence(monkeypatch, samples):
    """Inputs: unavailable probe query. Output: independent container and scrape status preserved."""
    result = dashboard(monkeypatch, [target("sql", "plugin-db:5432")], samples)
    assert result["up"] == 1
    assert result["probes"] == {"up": 0, "down": 0, "unknown": 1}
    assert result["services"][0]["health"] == "healthy"


def test_duplicate_samples_and_invalid_labels_are_not_silently_counted_as_healthy(
    monkeypatch,
):
    """Inputs: ambiguous samples. Output: no fabricated healthy status."""
    sql = target("sql", "plugin-db:5432")
    web = target("http", "https://web/ready")
    malformed = target("http", "https://[invalid")
    samples = [
        sample(sql["labels"], "0"),
        sample(sql["labels"], "1"),
        sample(web["labels"], "1"),
        sample(malformed["labels"], "2"),
        {"metric": {"instance": "other", "job": "tcp"}, "value": []},
        {"metric": "bad"},
        {"metric": {"job": [], "instance": "x"}},
    ]
    result = dashboard(
        monkeypatch,
        [
            sql,
            web,
            malformed,
            {"labels": 0, "scrapeUrl": "https://[invalid"},
            {"scrapeUrl": "/probe"},
            {"labels": {}, "scrapeUrl": "/metrics"},
        ],
        samples,
    )
    assert result["probes"] == {"up": 1, "down": 0, "unknown": 3}
    services = {s["service"]: s for s in result["services"]}
    assert services["web"]["probe"] == "up"
    assert services["plugin_db"]["probe"] == "unknown"


@pytest.mark.parametrize(
    "reply",
    [
        response({"activeTargets": []}, 503),
        response({"activeTargets": None}),
        SimpleNamespace(status_code=200, json=lambda: {"status": "error"}),
        SimpleNamespace(status_code=200, json=lambda: []),
    ],
)
def test_bad_backend_is_unavailable_not_a_successful_empty_cluster(monkeypatch, reply):
    """Inputs: invalid target reply. Output: unavailable rather than empty target count."""
    monkeypatch.setattr(view.requests, "get", lambda *args, **kwargs: reply)
    monkeypatch.setattr(view, "_load_compose_health_data", lambda containers: ({}, {}))
    overview = view._monitoring_targets_overview(BASE, ["web"], None)
    assert overview["available"] is False
    assert not any(v is not None for v in view._collect_system_metrics(BASE).values())


def test_recently_exited_container_is_not_up_and_summary_counts_all_containers():
    """Inputs: mixed Docker states. Output: accurate untruncated counts."""
    result = view._build_target_service_status(
        [], ["db"], ["db"], {}, {"db": {"state": "exited"}}
    )
    assert result[0]["health"] == "down"
    count, samples = view._docker_container_health_summary(
        [{"Status": "Up (healthy)"}] * 26 + [{"Status": "Exited (1)"}],
    )
    assert count == 26 and len(samples) == 15
