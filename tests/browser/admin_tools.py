"""Browser checks against the real Django admin templates and synthetic service responses."""

import os
from pathlib import Path
from urllib.parse import urlparse

import django
from django.conf import settings
from django.template.loader import render_to_string
from django.urls import path
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "omeroweb_admin_tools"
ORIGIN = "https://test.invalid"
PREFIX = "/lab/admin/"
ENDPOINTS = (
    "index",
    "help",
    "storage_data",
    "storage_quota_data",
    "storage_quota_update",
    "storage_quota_import",
    "storage_quota_template",
    "logs_data",
    "root_status",
    "internal_labels",
    "resource_monitoring_data",
    "server_database_testing_run",
)
urlpatterns = [
    path(
        PREFIX.lstrip("/") + name + "/",
        lambda _: None,
        name="omeroweb_admin_tools_" + name,
    )
    for name in ENDPOINTS
]


def exercise_storage(browser, width):
    """Inputs: actual quota page. Output: incremental, conflict-aware saves and stable edits."""
    page = browser.new_page(
        viewport={"width": width, "height": 900}, device_scale_factor=2
    )
    page.set_default_timeout(4500)
    page.clock.install()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.context.add_cookies(
        [{"name": "csrftoken", "value": "test-token", "url": ORIGIN}]
    )
    values = {"first": 1.125, "second": 7.719}
    saves = []
    reads = []
    blocked = []
    flags = {"queue": False, "fail": False}
    document = render_to_string("omeroweb_admin_tools/storage.html")

    def snapshot():
        """Inputs: current quota values. Output: copy representing a server read."""
        return {
            "quotas_gb": dict(values),
            "quota_enforcement_available": True,
            "min_quota_gb": 0.1,
            "managed_repository": {"is_compatible": True},
            "logs": [],
            "reconciliation_failed": flags["fail"],
        }

    def respond(route):
        """Inputs: browser requests. Output: same-origin fixtures and one held response."""
        request = route.request
        endpoint = urlparse(request.url).path.rstrip("/").split("/")[-1]
        if endpoint == "storage":
            return route.fulfill(content_type="text/html", body=document)
        if endpoint == "styles.css":
            return route.fulfill(path=PLUGIN / "static/omeroweb_admin_tools/styles.css")
        if endpoint == "storage_data":
            reads.append(endpoint)
            return route.fulfill(
                json={
                    "by_group": [
                        {"group": name, "bytes": 2000, "users": ["user"]}
                        for name in values
                    ],
                    "by_user": [{"username": "user", "bytes": 4000}],
                    "totals": {"omero_binary_bytes": 4000},
                    "quotas": snapshot(),
                }
            )
        if endpoint == "storage_quota_data":
            return route.fulfill(json={**snapshot(), "reconcile": snapshot()})
        if endpoint == "storage_quota_update":
            assert request.headers.get("x-csrftoken") == "test-token"
            saves.append(request.post_data_json["updates"])
            if flags["queue"]:
                blocked.append(route)
                return None
            for update in saves[-1]:
                key = update["group"]
                if values[key] != update["expected_quota_gb"]:
                    return route.fulfill(
                        status=409, json={"error": "Changed elsewhere"}
                    )
                values[key] = update["quota_gb"]
            return route.fulfill(json={"quotas_gb": values, "reconcile": snapshot()})
        errors.append("Unexpected request: " + endpoint)
        return route.abort()

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX + "storage/")
    expect(page.locator("#storage_table")).to_contain_text("user")
    dimensions = page.locator("#storage_chart").evaluate(
        "canvas => [canvas.width, canvas.height]"
    )
    assert dimensions == [920, 840], dimensions
    expect(page.locator("#quota_actions")).to_be_hidden()
    page.locator("#view_quotas_btn").click()
    edit = page.locator("#quota_edit_btn")
    cancel = page.locator("#quota_cancel_btn")
    search = page.locator("#search")
    first = page.locator('.storage-quota-input[data-group="first"]')
    second = page.locator('.storage-quota-input[data-group="second"]')
    edit.click()
    expect(first).to_have_value("1.125")
    expect(second).to_have_value("7.719")
    first.fill("1.362")
    search.fill("second")
    expect(first).to_have_count(0)
    before = len(reads)
    page.clock.run_for(31000)
    assert len(reads) == before
    search.clear()
    expect(first).to_have_value("1.362")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("#quota_import_btn")).to_be_disabled()
    first.fill("0.099")
    edit.click()
    assert saves == []
    first.fill("1.362")
    flags["queue"] = True
    with page.expect_request("**/storage_quota_update/"):
        edit.evaluate("button => { button.click(); button.click(); }")
    expect(edit).to_be_disabled()
    expect(first).to_be_disabled()
    assert saves == [
        [{"group": "first", "quota_gb": 1.362, "expected_quota_gb": 1.125}]
    ]
    values["first"] = 1.362
    blocked.pop().fulfill(json={"quotas_gb": values, "reconcile": snapshot()})
    flags["queue"] = False
    expect(first).to_have_count(0)
    expect(page.locator("#storage_table")).to_contain_text("1.362")
    edit.click()
    first.clear()
    values["first"] = 2.001
    edit.click()
    expect(page.locator("#status")).to_contain_text("Changed elsewhere")
    expect(first).to_have_value("")
    cancel.click()
    expect(page.locator("#storage_table")).to_contain_text("2.001")
    edit.click()
    edit.click()
    expect(first).to_have_count(0)
    assert len(saves) == 2
    flags["fail"] = True
    page.locator("#refresh_btn").click()
    expect(edit).to_be_disabled()
    expect(page.locator("#status")).to_contain_text("unavailable")
    assert (
        page.locator("#storage_chart").evaluate(
            "canvas => [canvas.width, canvas.height]"
        )
        == dimensions
    )
    assert not errors, errors
    page.close()


def exercise_logs(browser, width):
    """Inputs: overlapping log intervals. Output: exact order, severity and source limits."""
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(4500)
    page.clock.install(time="2026-01-02T00:00:02Z")
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    document = render_to_string(
        "omeroweb_admin_tools/logs.html",
        {
            "log_config": {"lookback_seconds": 300, "max_entries": 3},
            "log_sources": [
                {"key": name, "label": name, "container": name}
                for name in ("database", "omeroweb")
            ],
        },
    )
    requests = []

    def event(nanos, message, container="omeroweb"):
        """Inputs: timestamp, message and container. Output: synthetic log record."""
        return {
            "container": container,
            "level": "warn",
            "message": message,
            "timestamp": f"2026-01-02T00:00:01.{nanos:09d}+00:00",
        }

    first = event(123456787, "oldest")
    repeated = event(123456788, "processed INFO message")
    latest = event(123456789, "newest")
    database = event(123456780, "connected", "database")
    batches = [
        [first, repeated, latest, database],
        [latest, repeated, repeated],
        [event(223456789, "late arrival"), latest],
        None,
        [event(523456789, "recovered")],
    ]

    def respond(route):
        """Inputs: log page or poll request. Output: document or scripted event batch."""
        endpoint = urlparse(route.request.url).path.rstrip("/").split("/")[-1]
        if endpoint == "logs":
            return route.fulfill(content_type="text/html", body=document)
        if endpoint == "styles.css":
            return route.fulfill(path=PLUGIN / "static/omeroweb_admin_tools/styles.css")
        if endpoint == "root_status":
            return route.fulfill(json={"is_root_user": True})
        if endpoint == "internal_labels":
            return route.fulfill(json={"labels": []})
        if endpoint == "logs_data" and batches:
            requests.append(route.request.url)
            data = batches.pop(0)
            if data is None:
                return route.fulfill(status=502, json={"error": "Service unavailable"})
            return route.fulfill(json={"entries": data})
        errors.append("Unexpected request: " + endpoint)
        return route.abort()

    def poll():
        """Inputs: open page. Output: one completed log refresh."""
        with page.expect_response("**/logs_data/?*"):
            page.clock.fast_forward(10000)
        expect(page.locator("#log_refresh_btn")).to_be_enabled()

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX + "logs/")
    entries = page.locator("#log_table_body .log-message")
    expect(entries).to_have_count(4)
    assert entries.all_text_contents() == [
        "newest",
        "processed INFO message",
        "oldest",
        "connected",
    ]
    expect(page.locator("#log_table_body .log-level-warn")).to_have_count(4)
    poll()
    assert "since=1767311996123000000" in requests[-1]
    assert entries.all_text_contents() == [
        "newest",
        "processed INFO message",
        "processed INFO message",
        "connected",
    ]
    poll()
    assert entries.all_text_contents() == [
        "late arrival",
        "newest",
        "processed INFO message",
        "connected",
    ]
    poll()
    expect(entries).to_have_count(4)
    expect(page.locator("#log_status")).to_contain_text("stale")
    page.locator("#log_level").select_option("warn")
    expect(page.locator("#log_status")).to_contain_text("stale")
    page.locator("#log_refresh_btn").click()
    expect(entries).to_have_text(["recovered"])
    expect(page.locator("#log_status")).not_to_contain_text("stale")
    assert "since=" not in requests[-1]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not batches and not errors, errors
    page.close()


def exercise_monitoring(browser, width):
    """Check that the dashboard never presents scrape success as endpoint health.

    Inputs: browser and dashboard. Output: scrape and probe states checked independently.
    """
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(4500)
    page.clock.install(time="2026-01-02T00:00:02Z")
    page.add_init_script(
        "window.opened = []; window.open = url => window.opened.push(url)"
    )
    errors, requests, pending = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    document = render_to_string("omeroweb_admin_tools/resource_monitoring.html")
    grafana = {"probe": {"ok": True, "status": 200}}
    names = {
        "grafana": "dashboard",
        "database": "database_dashboard",
        "plugin_database": "plugin_database_dashboard",
        "redis": "redis_dashboard",
    }
    for dashboard in names.values():
        grafana[dashboard + "_url"] = "/d/" + dashboard
        grafana[dashboard + "_proxy_url"] = PREFIX + "grafana/" + dashboard
        grafana[dashboard + "_external_url"] = ORIGIN + "/public/" + dashboard
    overview = {
        "available": True,
        "active": 3,
        "up": 3,
        "down": 0,
        "unknown": 0,
        "probes": {"up": 1, "down": 1, "unknown": 1},
        "services": [
            {"service": "db", "health": "healthy", "probe": "down"},
            {"service": "web", "health": "seen"},
            {"service": "tasks", "health": "down", "probe": "up"},
        ],
    }
    payload = {
        "timestamp": "2026-01-02T00:00:01Z",
        "grafana": grafana,
        "prometheus": {
            "targets_overview": overview,
            "targets_proxy_url": PREFIX + "targets",
            "probe": {"ok": True, "status": 200},
        },
        "system_metrics": {"cpu_usage_percent": 0, "memory_usage_percent": None},
        "docker_diagnostics": {"socket_required": False, "socket_exists": False},
    }

    def respond(route):
        """Inputs: monitoring route. Output: page or simulated service results."""
        endpoint = urlparse(route.request.url).path.rstrip("/").split("/")[-1]
        if endpoint == "monitoring":
            return route.fulfill(content_type="text/html", body=document)
        if endpoint == "styles.css":
            return route.fulfill(path=PLUGIN / "static/omeroweb_admin_tools/styles.css")
        if endpoint == "resource_monitoring_data":
            requests.append(route.request.url)
            if len(requests) == 2:
                pending.append(route)
                return None
            return route.fulfill(json=payload)
        errors.append("Unexpected request: " + endpoint)
        return route.abort()

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX + "monitoring/")
    status = page.locator("#status")
    expect(status).to_contain_text("Updated")
    expect(page.locator("#host_cpu")).to_have_text("0.0%")
    expect(page.locator("#host_memory")).to_have_text("n/a")
    expect(page.locator("#targets_up_count")).to_have_text("3 up / 0 down")
    expect(page.locator("#probe_count")).to_have_text("1 up / 1 down / 1 unknown")
    pills = page.locator("#targets_service_health .monitoring-pill")
    expect(pills).to_have_text(
        ["db: healthy, probe down", "web: observed", "tasks: down, probe up"]
    )
    assert "monitoring-pill--down" in pills.first.get_attribute("class")
    assert "monitoring-pill--down" in pills.last.get_attribute("class")
    expect(page.locator("#diagnostics_card")).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for name in names:
        page.locator(f"#open_{name}_btn").click()
    page.locator("#open_prometheus_btn").click()
    assert page.evaluate("opened") == [
        PREFIX + "grafana/" + d for d in names.values()
    ] + [PREFIX + "targets"]
    refresh = page.locator("#monitoring_refresh_btn")
    with page.expect_request("**/resource_monitoring_data/"):
        refresh.click()
    expect(refresh).to_be_disabled()
    page.clock.fast_forward(30000)
    assert len(requests) == 2
    pending[0].fulfill(
        status=502, content_type="text/html", body="Upstream internal details"
    )
    expect(status).to_contain_text("stale")
    expect(status).not_to_contain_text("Upstream")
    expect(pills).to_have_count(3)
    overview.update(available=False, services=[])
    payload["docker_diagnostics"]["socket_required"] = True
    refresh.click()
    expect(page.locator("#targets_count")).to_have_text("n/a")
    expect(page.locator("#probe_count")).to_have_text("n/a")
    expect(page.locator("#diagnostics_card")).to_be_visible()
    expect(status).not_to_contain_text("stale")
    payload["docker_diagnostics"]["socket_required"] = False
    refresh.click()
    expect(page.locator("#diagnostics_card")).to_be_hidden()
    assert len(requests) == 4 and not errors, errors
    page.close()


def exercise_diagnostics(browser, width):
    """Check optional steps, bundle deduplication, request headers and failed retries.

    Inputs: browser and tools page. Output: bundle, skip, retry and header assertions.
    """
    page = browser.new_page(viewport={"width": width, "height": 900})
    page.set_default_timeout(4500)
    page.context.add_cookies(
        [{"name": "csrftoken", "value": "test-token", "url": ORIGIN}]
    )
    errors, requests = [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    script_ids = ["omero_database", "platform_end_to_end"]
    document = render_to_string(
        "omeroweb_admin_tools/server_database_testing.html",
        {
            "diagnostic_scripts": [
                {
                    "script_id": name,
                    "label": "Check <test>",
                    "description": "Check services",
                    "category": "Database",
                }
                for name in script_ids
            ],
        },
    )

    def respond(route):
        """Inputs: diagnostic request. Output: validated response for the selected test."""
        request = route.request
        endpoint = urlparse(request.url).path.rstrip("/").split("/")[-1]
        if endpoint == "diagnostics":
            return route.fulfill(content_type="text/html", body=document)
        if endpoint == "styles.css":
            return route.fulfill(path=PLUGIN / "static/omeroweb_admin_tools/styles.css")
        if endpoint == "server_database_testing_run":
            assert request.headers.get("x-csrftoken") == "test-token"
            requests.append(request.post_data_json["scripts"])
            if len(requests) == 1:
                return route.fulfill(
                    json={
                        "request_id": "synthetic",
                        "results": [
                            {
                                "script_id": script_ids[-1],
                                "status": "pass",
                                "summary": {
                                    "total": 2,
                                    "pass": 1,
                                    "fail": 0,
                                    "warn": 0,
                                    "skipped": 1,
                                },
                                "checks": [
                                    {"label": "Connection", "status": "pass"},
                                    {
                                        "label": "Runtime",
                                        "status": "skipped",
                                        "details": "No socket",
                                    },
                                ],
                            }
                        ],
                    }
                )
            return route.fulfill(status=503, json={"error": "Service not available"})
        errors.append("Unexpected request: " + endpoint)
        return route.abort()

    page.route("**/*", respond)
    page.goto(ORIGIN + PREFIX + "diagnostics/")
    controls = page.locator(".diag-script-checkbox")
    for item in controls.all():
        item.check()
    run = page.locator("#diag_run_btn")
    run.click()
    expect(page.locator("#diag_summary")).to_contain_text("SKIPPED 1")
    assert requests == [[script_ids[-1]]]
    expect(page.locator(".diag-result-header h3")).to_have_text("Check <test>")
    expect(page.locator(".diag-table tbody tr")).to_have_count(2)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.reload()
    expect(controls.first).to_be_checked()
    controls.last.uncheck()
    run.click()
    expect(page.locator("#diag_summary")).to_contain_text("Service not available")
    expect(page.locator(".diag-result-card")).to_have_count(0)
    expect(run).to_be_enabled()
    assert requests[-1] == [script_ids[0]]
    assert not errors, errors
    page.close()


def main():
    """Inputs: installed Django and Chromium. Output: admin browser workflow checks."""
    settings.configure(
        SECRET_KEY=os.urandom(40),
        ALLOWED_HOSTS=["test.invalid"],
        ROOT_URLCONF=__name__,
        STATIC_URL="/lab/static/",
        TEMPLATES=[
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [
                    path / "templates"
                    for path in (PLUGIN, ROOT / "omero_plugin_common")
                ],
            }
        ],
    )
    django.setup()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (1250, 390):
            exercise_storage(browser, width)
            exercise_logs(browser, width)
            exercise_monitoring(browser, width)
            exercise_diagnostics(browser, width)
            print(
                f"Admin storage, logs, monitoring and diagnostics passed at {width}px"
            )
        browser.close()


if __name__ == "__main__":
    main()
