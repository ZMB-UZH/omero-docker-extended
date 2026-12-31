"""Operational behavior for socket-free, multi-project and externally routed installs."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from omeroweb_admin_tools.services import compose_runtime as runtime
from omeroweb_admin_tools.services import system_diagnostics as diag
from omeroweb_admin_tools.views import index_view as view


def test_socket_optional_missing_required_and_broken(monkeypatch, tmp_path):
    """Inputs: socket and policy variants. Output: optional absence distinguished from required failure."""
    path = tmp_path / "engine.sock"
    monkeypatch.setenv("ADMIN_TOOLS_DOCKER_SOCKET", str(path))
    monkeypatch.delenv("ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED", raising=False)
    args = ("runtime", "Runtime", "server")
    assert diag._compose_ps_health(*args).status == "skipped"
    monkeypatch.setenv("ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED", "on")
    assert diag._compose_ps_health(*args).status == "fail"
    monkeypatch.setenv("ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED", "no")
    path.touch()
    assert diag._compose_ps_health(*args).status == "fail"
    monkeypatch.setenv("ADMIN_TOOLS_DOCKER_SOCKET", str(path / "non-directory"))
    assert not runtime.socket_optional_and_absent()
    assert diag._compose_ps_health(*args).status == "fail"


def test_project_filters_use_resolved_name_unless_overridden(monkeypatch):
    """Inputs: two project settings. Output: explicit scope takes precedence."""
    queries = []
    monkeypatch.setattr(
        view, "_prometheus_vector", lambda base, query: queries.append(query) or []
    )
    monkeypatch.setenv("OMERO_RUNTIME_COMPOSE_PROJECT", "facility-a")
    monkeypatch.delenv("ADMIN_TOOLS_COMPOSE_PROJECT_NAME", raising=False)
    assert runtime.project_name() == "facility-a"
    view._collect_recently_seen_services("https://metrics.test")
    assert len(queries) == 1
    assert 'container_label_com_docker_compose_project="facility-a"' in queries[0]
    monkeypatch.setenv("ADMIN_TOOLS_COMPOSE_PROJECT_NAME", "other_b")
    view._collect_recently_seen_services("https://metrics.test")
    assert len(queries) == 2
    assert 'container_label_com_docker_compose_project="other_b"' in queries[1]
    path = urlsplit(runtime.inventory_path("db"))
    assert json.loads(parse_qs(path.query)["filters"][0]) == {
        "label": [
            "com.docker.compose.project=other_b",
            "com.docker.compose.service=db",
        ],
    }
    monkeypatch.delenv("OMERO_RUNTIME_COMPOSE_PROJECT")
    monkeypatch.delenv("ADMIN_TOOLS_COMPOSE_PROJECT_NAME")
    assert runtime.inventory_path() == "/containers/json?all=1"
    monkeypatch.setattr(
        diag,
        "_docker_api_json",
        lambda url: (
            True,
            [{"Labels": {"com.docker.compose.project": s}} for s in ("one", "two")],
            "",
        ),
    )
    assert "Multiple Compose projects" in diag._inspect_docker_service_runtime("db")[1]


@pytest.mark.parametrize(
    ("state", "health", "expected"),
    [
        ("running", "starting", "warn"),
        ("running", "none", "warn"),
        ("running", "unhealthy", "fail"),
        ("exited", "healthy", "fail"),
    ],
)
def test_container_health_is_not_inferred_from_process_state(
    monkeypatch, state, health, expected
):
    """Inputs: state and health combinations. Output: running alone cannot imply health."""
    monkeypatch.setenv("ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED", "true")
    monkeypatch.setattr(
        diag,
        "_inspect_docker_service_runtime",
        lambda key: (
            {
                "state": state,
                "health": health,
                "container_id": "id",
                "container_name": key,
            },
            "",
        ),
    )
    assert diag._compose_ps_health("x", "db", "db").status == expected


def test_web_override_does_not_depend_on_unused_settings_and_ipv6_works(monkeypatch):
    """Inputs: custom URLs. Output: overrides and IPv6 resolve independently."""
    for name in (
        "ADMIN_TOOLS_OMERO_WEB_HOST",
        "ADMIN_TOOLS_OMERO_WEB_PORT",
        "ADMIN_TOOLS_OMERO_WEB_PATH",
        "CONFIG_omero_web_application__server_port",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMEROHOST", "server")
    monkeypatch.setenv("ADMIN_TOOLS_OMERO_BLITZ_PORT", "1001")
    monkeypatch.setenv("ADMIN_TOOLS_OMERO_SECURE_PORT", "1002")
    monkeypatch.setenv(
        "ADMIN_TOOLS_OMERO_WEB_HEALTH_URL", "https://web.test/check?tag=private"
    )
    urls = []
    monkeypatch.setattr(
        diag.requests,
        "get",
        lambda url, **kw: urls.append(url) or SimpleNamespace(status_code=200),
    )
    monkeypatch.setattr(diag, "_tcp_connect", lambda *args: None)
    monkeypatch.setattr(diag, "_resolve_hostname", lambda *args: None)
    monkeypatch.setattr(diag, "_compose_ps_health", lambda *args: None)
    check = diag._run_omero_server_core()[3]
    assert check.status == "pass" and check.details == "https://web.test/check"
    assert urls == ["https://web.test/check?tag=private"]
    urls.clear()
    monkeypatch.delenv("ADMIN_TOOLS_OMERO_WEB_HEALTH_URL")
    monkeypatch.setenv("ADMIN_TOOLS_OMERO_WEB_HOST", "::1")
    monkeypatch.setenv("ADMIN_TOOLS_OMERO_WEB_PORT", "3344")
    monkeypatch.setenv("ADMIN_TOOLS_OMERO_WEB_PATH", "ready")
    assert diag._run_omero_server_core()[3].status == "pass"
    assert len(urls) == 1
    target = urlsplit(urls[0])
    assert (target.scheme, target.hostname, target.port) == ("http", "::1", 3344)
    assert target.path == "/ready" and not target.query and not target.fragment
    for url in ("https://[broken", "https://wrong:bad", "https://test:0"):
        assert diag._http_probe("http", "web", url, 1).status == "fail"


def test_bundle_avoids_duplicate_probes_and_preserves_skips(monkeypatch):
    """Inputs: shared probes and skipped checks. Output: no duplicated requests or inflated passes."""

    def parse(ids):
        """Inputs: script IDs. Output: selection decoded from a JSON body."""
        return view._diagnostic_script_ids_from_request(
            SimpleNamespace(body=json.dumps({"scripts": ids}).encode())
        )

    assert parse(["omero_database", "omero_database"]) == (["omero_database"], None)
    assert parse(["omero_database", "platform_end_to_end", "omero_server_core"]) == (
        ["platform_end_to_end"],
        None,
    )
    assert parse([None])[1].status_code == 400
    monkeypatch.setattr(
        diag,
        "_run_omero_server_core",
        lambda: [
            diag.DiagnosticCheckResult("http", "Test", "pass", 3, "Ready", ""),
            diag.DiagnosticCheckResult(
                "docker", "Test", "skipped", 0, "Not configured", ""
            ),
        ],
    )
    report = diag.run_diagnostic_script("omero_server_core")
    summary = report["summary"]
    assert set(summary) == {"pass", "fail", "warn", "skipped", "total"}
    assert summary["total"] == 2
    assert summary["pass"] == summary["skipped"] == 1
    assert summary["fail"] == summary["warn"] == 0


@pytest.mark.parametrize("value", ["nan", "0", "-1", "inf"])
def test_invalid_timeout_is_never_passed_to_network_clients(monkeypatch, value):
    """Inputs: invalid timeouts. Output: clients receive only bounded delays."""
    monkeypatch.setenv("ADMIN_TOOLS_DIAGNOSTIC_TIMEOUT_SECONDS", value)
    assert diag._to_float_env("ADMIN_TOOLS_DIAGNOSTIC_TIMEOUT_SECONDS", 3.5) == 3.5
