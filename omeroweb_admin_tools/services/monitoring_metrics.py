"""Translate Prometheus instant vectors into distinct host, scrape and endpoint signals."""

import math
from typing import Any
from urllib.parse import urlsplit


_HOST_EXPRESSIONS = {
    "cpu_usage_percent": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
    "memory_usage_percent": (
        "100 * (1 - (node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes))"
    ),
    "disk_usage_percent": (
        '100 * (1 - (node_filesystem_avail_bytes{fstype!="tmpfs",'
        'mountpoint="/"} / node_filesystem_size_bytes{fstype!="tmpfs",'
        'mountpoint="/"}))'
    ),
    "network_receive_bps": 'sum(rate(node_network_receive_bytes_total{device!="lo"}[5m]))',
    "network_transmit_bps": 'sum(rate(node_network_transmit_bytes_total{device!="lo"}[5m]))',
}

# Give each result its own label before union, including otherwise unlabelled scalars.
HOST_QUERY = " or ".join(
    f'label_replace(({expr}), "omero_resource", "{name}", "job", ".*")'
    for name, expr in _HOST_EXPRESSIONS.items()
)


def _value(sample: dict[str, Any]) -> float | None:
    """Return a finite scalar; missing values must not turn into zeroes or invalid JSON.

    Inputs: Prometheus sample. Output: finite value or None.
    """
    pair = sample.get("value")
    if not isinstance(pair, list) or len(pair) != 2 or isinstance(pair[1], bool):
        return None
    try:
        value = float(pair[1])
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def host_snapshot(samples: list[dict[str, Any]]) -> dict[str, float | None]:
    """Report each configured metric once, without choosing an arbitrary disk or host.

    Inputs: instant-vector samples. Output: one unambiguous reading per metric.
    """
    values: dict[str, float | None] = dict.fromkeys(_HOST_EXPRESSIONS)
    seen: set[str] = set()
    for sample in samples:
        labels = sample.get("metric")
        key = labels.get("omero_resource") if isinstance(labels, dict) else None
        if isinstance(key, str) and key in values:
            values[key] = None if key in seen else _value(sample)
            seen.add(key)
    return values


def _probe_key(labels: object) -> tuple[str, str] | None:
    """Inputs: sample labels. Output: job and instance pair or None."""
    if isinstance(labels, dict):
        job, instance = labels.get("job"), labels.get("instance")
        if isinstance(job, str) and job and isinstance(instance, str) and instance:
            return job, instance
    return None


def _url_part(value: str, *, host: bool) -> str:
    """Inputs: endpoint and selector. Output: host or path, empty on invalid URLs."""
    try:
        if host:
            return urlsplit(value if "://" in value else "//" + value).hostname or ""
        return urlsplit(value).path.rstrip("/")
    except ValueError:
        return ""


def probe_targets(targets: list[dict[str, object]]) -> list[dict[str, object]]:
    """Locate active blackbox scrapes by endpoint, independent of job and network names.

    Inputs: scrape targets. Output: active blackbox endpoints.
    """
    return [
        target
        for target in targets
        if _url_part(str(target.get("scrapeUrl", "")), host=False).endswith("/probe")
    ]


def probe_summary(
    targets: list[dict[str, object]],
    samples: list[dict[str, Any]],
    services: list[dict[str, str]],
) -> dict[str, int]:
    """Attach the worst active probe outcome per service, independent of Docker health.

    Inputs: services, endpoints and results. Output: probe counts and per-service status.
    """
    results: dict[tuple[str, str], float | None] = {}
    for sample in samples:
        key = _probe_key(sample.get("metric"))
        if key:
            results[key] = None if key in results else _value(sample)

    by_name = {service["service"].lower(): service for service in services}
    totals = {"up": 0, "unknown": 0, "down": 0}
    priority = {"up": 1, "unknown": 2, "down": 3}
    for target in targets:
        key = _probe_key(target.get("labels"))
        # A stale success may outlive a failed scrape; it is not evidence of availability.
        value = results.get(key) if key and target.get("health") == "up" else None
        state = "up" if value == 1 else "down" if value == 0 else "unknown"
        totals[state] += 1
        if key:
            host = _url_part(key[1], host=True)
            service = by_name.get(host) or by_name.get(host.replace("-", "_"))
            if service and priority[state] > priority.get(service.get("probe", ""), 0):
                service["probe"] = state
    return totals
