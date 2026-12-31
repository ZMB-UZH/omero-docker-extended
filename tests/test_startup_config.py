"""Startup discovery, configuration parsing, and real child-process error boundaries."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "startup" / "50-config.py"


@pytest.fixture
def config(monkeypatch):
    """Inputs: isolated startup variables. Output: the actual importable startup module."""
    for key in tuple(os.environ):
        if key.startswith(("OMERO_", "CONFIG_")) or key in {"OMERODIR", "PYTHON_BIN"}:
            monkeypatch.delenv(key)
    spec = importlib.util.spec_from_file_location("startup_web_config", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("CONFIG_omero_web_apps", "omero.web.apps"),
        ("CONFIG_omero_web_secure__cookies", "omero.web.secure_cookies"),
        ("CONFIG_a_b_c", "a.b.c"),
        ("CONFIG_a__b_c", "a_b.c"),
        ("CONFIG_a_b__c_d", "a.b_c.d"),
    ],
)
def test_property_segments_and_escaped_underscores(config, name, expected):
    """Inputs: conventional and single-letter segments. Output: exact OMERO property names."""
    assert config.config_env_to_property(name) == expected


@pytest.mark.parametrize("variable", ["OMERO_WEB_OMERO_BIN", "OMERO_BIN"])
def test_explicit_cli_takes_precedence(config, monkeypatch, tmp_path, variable):
    """Inputs: custom executable path. Output: unmodified explicit command selection."""
    binary = str(tmp_path / "custom path" / "omero")
    monkeypatch.setenv(variable, binary)
    assert config.resolve_omero_bin() == binary


def test_cli_discovers_natural_version_and_respects_configured_venv(
    config, monkeypatch, tmp_path
):
    """Inputs: multiple real venv layouts. Output: natural latest version or explicit selection."""
    monkeypatch.setattr(config.shutil, "which", lambda _name: None)
    monkeypatch.setenv("OMERO_WEB_ROOT", str(tmp_path))
    for name in ("venv-3.9", "venv-3.12"):
        binary = tmp_path / name / "bin" / "omero"
        binary.parent.mkdir(parents=True)
        binary.touch()
    latest = tmp_path / "venv-3.12" / "bin" / "omero"
    assert Path(config.resolve_omero_bin()) == latest
    monkeypatch.setenv("OMERO_WEB_VENV", "venv-3.9")
    assert Path(config.resolve_omero_bin()) == tmp_path / "venv-3.9" / "bin" / "omero"
    monkeypatch.setenv("OMERO_WEB_VENV", str(tmp_path / "venv-3.12"))
    assert Path(config.resolve_omero_bin()) == latest


def test_cli_path_and_missing_installation(config, monkeypatch, tmp_path):
    """Inputs: PATH result then absent installation. Output: precedence and explicit diagnostics."""
    monkeypatch.setattr(config.shutil, "which", lambda _name: "discovered-cli")
    assert config.resolve_omero_bin() == "discovered-cli"
    monkeypatch.setattr(config.shutil, "which", lambda _name: None)
    with pytest.raises(RuntimeError, match="OMERO_WEB_ROOT is required"):
        config.resolve_omero_bin()
    monkeypatch.setenv("OMERO_WEB_ROOT", "  ")
    with pytest.raises(RuntimeError, match="OMERO_WEB_ROOT is required"):
        config.resolve_omero_bin()
    monkeypatch.setenv("OMERO_WEB_ROOT", str(tmp_path))
    with pytest.raises(RuntimeError, match="Could not resolve an OMERO CLI"):
        config.resolve_omero_bin()


@pytest.mark.parametrize("variable", ["OMERO_WEB_PYTHON_BIN", "PYTHON_BIN"])
def test_python_explicit_selection(config, monkeypatch, variable):
    """Inputs: an explicit interpreter. Output: no fallback to a different venv."""
    monkeypatch.setenv(variable, sys.executable)
    assert config.resolve_python_bin("omero") == sys.executable


@pytest.mark.parametrize("name", ["python3", "python"])
def test_python_prefers_cli_sibling(config, tmp_path, name):
    """Inputs: actual sibling file. Output: interpreter next to the chosen CLI."""
    (tmp_path / name).touch()
    assert config.resolve_python_bin(str(tmp_path / "omero")) == str(tmp_path / name)


@pytest.mark.parametrize("configured", [False, True])
def test_python_venv_fallback_and_absence(config, monkeypatch, tmp_path, configured):
    """Inputs: missing sibling and versioned venv. Output: verified fallback or clear failure."""
    monkeypatch.setenv("OMERO_WEB_ROOT", str(tmp_path))
    if configured:
        monkeypatch.setenv("OMERO_WEB_VENV", "venv-3.12")
    with pytest.raises(RuntimeError, match="Could not resolve a Python binary"):
        config.resolve_python_bin(str(tmp_path / "external" / "omero"))
    binary = tmp_path / "venv-3.12" / "bin" / "python3"
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert config.resolve_python_bin(str(tmp_path / "external" / "omero")) == str(
        binary
    )


@pytest.mark.parametrize("variable", ["OMERO_CONFIG_GLOB", "OMERO_WEB_CONFIG_GLOB"])
def test_config_glob_explicit_and_discovered(config, monkeypatch, tmp_path, variable):
    """Inputs: explicit patterns and actual ancestor layout. Output: exact precedence."""
    monkeypatch.setenv(variable, "chosen/*.omero")
    assert config.resolve_config_glob("omero") == "chosen/*.omero"
    monkeypatch.delenv(variable)
    command = tmp_path / "runtime" / "bin" / "omero"
    assert config.resolve_config_glob(str(command)) == ""
    (tmp_path / "config").mkdir()
    assert config.resolve_config_glob(str(command)) == str(
        tmp_path / "config" / "*.omero"
    )


def test_shared_prefix_is_owned_by_omero_only_for_the_historical_default(config):
    """Inputs: old, new and custom templates. Output: group root is shared, no file moves."""
    key = "CONFIG_omero_fs_repo_path"
    old = "%group%/%user%/%year%-%month%-%day%/%time%"
    new = "%group%//%user%/%year%-%month%-%day%/%time%"
    assert config.normalize_config_value(key, old) == new
    assert config.normalize_config_value(key, new) == new
    assert Path(old) == Path(new)
    for custom in ("%user%/%group%/%time%", "%group%/%user%/%time%", old + "/%group%"):
        assert config.normalize_config_value(key, custom) == custom
    assert config.normalize_config_value("CONFIG_fixture", old) == old
    template = (Path(__file__).parents[1] / "env/omeroserver_example.env").read_text()
    assert f"{key}={new}" in template.splitlines()


@pytest.mark.parametrize("raw", ["", "plain", "[invalid", "[]", '{"keep": 1}'])
def test_unrelated_configuration_bytes_are_preserved(config, raw):
    """Inputs: unrelated scalar/JSON text. Output: byte-identical values without normalization."""
    assert config.normalize_config_value("CONFIG_fixture", raw) == raw


def test_nested_alias_conversion_does_not_change_keys_or_numbers(config, capsys):
    """Inputs: legacy aliases nested with ordinary values. Output: only legacy values change."""
    original = {"omeroweb_upload": ["/omeroweb_upload/", 3, None, True]}
    result = config.normalize_config_value("CONFIG_fixture", json.dumps(original))
    assert json.loads(result) == {
        "omeroweb_upload": ["/omeroweb_import/", 3, None, True]
    }
    assert (
        config.normalize_config_value("CONFIG_fixture", "omeroweb_upload")
        == "omeroweb_import"
    )
    assert "CONFIG_fixture" in capsys.readouterr().err


@pytest.mark.parametrize(
    "raw", ["not-json", "null", "{}", '"module"', "[1]", "[false]"]
)
def test_additional_apps_require_list_of_module_names(config, raw):
    """Inputs: invalid app declarations. Output: rejection before configuration mutation."""
    with pytest.raises(RuntimeError, match="JSON array of app module names"):
        config.parse_additional_apps(raw)


def test_additional_apps_import_in_real_child(config):
    """Inputs: installed standard modules then nonexistent app. Output: actual interpreter result."""
    assert config.parse_additional_apps('["json", "array"]') == ["json", "array"]
    config.validate_additional_apps(sys.executable, [])
    config.validate_additional_apps(sys.executable, ["json", "array"])
    with pytest.raises(subprocess.CalledProcessError):
        config.validate_additional_apps(sys.executable, ["missing_omero_test_app"])


def test_bulk_load_preserves_records_and_uses_one_call(config, monkeypatch):
    """Inputs: Unicode, whitespace, empty and duplicate-looking values. Output: exact CLI records."""
    calls = []
    monkeypatch.setattr(config.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    settings = {f"demo.{i}": f"initial={i}" for i in range(90)}
    settings.update({"demo.a": "  # space", "demo.b": "", "demo.c": "\u03b1=A#B"})
    config.apply_properties("omero", settings)
    ((args, kwargs),) = calls
    assert args == (["omero", "config", "load", "-q"],)
    assert kwargs["input"] == "".join(
        f"{key}={value}\n" for key, value in settings.items()
    ).encode("utf-8")
    assert kwargs["check"] is True


def test_line_sensitive_properties_are_never_reinterpreted(config, monkeypatch):
    """Inputs: CLI continuation and trimming edge cases. Output: lossless ordered operations."""
    calls = []
    monkeypatch.setattr(
        config.subprocess,
        "run",
        lambda cmd, **kw: calls.append((cmd[2:], kw.get("input"))),
    )
    values = {
        "first": "a",
        "note": "a\nb=2",
        "path": "b\\",
        "space": "c ",
        "second": "-",
        "third": "a\rb",
    }
    config.apply_properties("omero", values)
    assert calls == [
        (["load", "-q"], b"first=a\n"),
        (["set", "--", "note", "a\nb=2"], None),
        (["set", "--", "path", "b\\"], None),
        (["set", "--", "space", "c "], None),
        (["load", "-q"], b"second=-\n"),
        (["set", "--", "third", "a\rb"], None),
    ]


@pytest.mark.parametrize("bad", ["", "key=other", "x\nnew", " x", "#comment"])
def test_invalid_property_names_stop_before_any_write(config, monkeypatch, bad):
    """Inputs: malformed final property. Output: rejection before the first CLI write."""
    monkeypatch.setattr(
        config.subprocess, "run", lambda *a, **k: pytest.fail("partial write")
    )
    with pytest.raises(ValueError, match="property name"):
        config.apply_properties(
            "omero", {"first": "plain", "second": "trailing ", bad: "x"}
        )


def test_startup_command_failure_never_prints_configured_secret(tmp_path):
    """Inputs: rejected real CLI command with sensitive argument. Output: redacted failure."""
    sentinel = "fixture-sensitive-value-not-for-diagnostics"
    environment = {
        name: value
        for name, value in os.environ.items()
        if name in {"PATH", "COVERAGE_PROCESS_CONFIG"}
    }
    environment.update(
        {
            "OMERO_BIN": sys.executable,
            "OMERO_WEB_PYTHON_BIN": sys.executable,
            "OMERO_CONFIG_GLOB": str(tmp_path / "absent" / "*.omero"),
            "CONFIG_omero_web_secret__key": sentinel,
        }
    )
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        env=environment,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode != 0
    assert sentinel not in result.stdout + result.stderr
    assert "configuration command failed" in result.stderr


@pytest.mark.parametrize(
    "custom", ["", "https://source.example.org:8443/institution/revision"]
)
def test_deployed_source_link_and_legacy_navigation(
    config, monkeypatch, tmp_path, custom
):
    """Inputs: startup menu and optional mirror. Output: precise, nonduplicated links."""
    build = "https://source.example.org/project/tree/" + "a" * 40
    raw = json.dumps(
        [["Import", "omeroweb_upload_index"], ["Map", {"viewname": "map"}]]
    )
    monkeypatch.setenv("OMERO_BIN", sys.executable)
    monkeypatch.setenv("OMERO_WEB_PYTHON_BIN", sys.executable)
    monkeypatch.setenv("OMERO_CONFIG_GLOB", str(tmp_path / "*.omero"))
    monkeypatch.setenv("CONFIG_omero_web_ui_top__links", raw)
    monkeypatch.setenv("OMERO_BUILD_SOURCE_URL", build)
    monkeypatch.setenv("OMERO_PUBLIC_SOURCE_URL", custom)
    applied = []
    monkeypatch.setattr(
        config, "apply_properties", lambda _, values: applied.append(values)
    )
    assert config.main() == 0
    (changes,) = applied
    (prop,) = changes
    links = changes[prop]
    assert prop == "omero.web.ui.top_links"
    first, second, source = json.loads(links)
    assert first == ["Import", "omeroweb_import_index"]
    assert second == ["Map", {"viewname": "map"}]
    assert source[:2] == ["Source", custom or build]
    assert config.with_source_link(links, build) == links
    localized = json.dumps([["Code source", build]])
    assert config.with_source_link(localized, build) == localized


@pytest.mark.parametrize(
    "url",
    [
        "https://",
        "https://name@source.example.org",
        "https://source.example.org/?value=private",
        "https://source.example.org/#fragment",
        "https://source.example.org:99999",
        "https://source.example.org/line\nbreak",
        "/relative",
    ],
)
def test_source_url_must_be_public_and_well_formed(config, url):
    """Inputs: unsuitable source links. Output: no private URL in diagnostics."""
    with pytest.raises(ValueError, match="public HTTPS") as error:
        config.with_source_link("[]", url)
    assert url not in str(error.value)
    with pytest.raises(ValueError, match="JSON array"):
        config.with_source_link("{}", url)


def test_application_images_keep_notices_and_release_source():
    """Inputs: release recipe and images. Output: license and source handoff contracts."""
    root = SCRIPT.parents[1]
    workflow = (root / ".github/workflows/release-prebuilt-carrier.yml").read_text()
    assert (
        'OMERO_BUILD_SOURCE_URL="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/tree/${GITHUB_SHA}"'
        in workflow
    )
    assert "OMERO_BUILD_SOURCE_URL:" in (root / "docker-compose.yml").read_text()
    for name in ("server", "web", "celery-worker"):
        recipe = (root / "docker" / f"omero-{name}.Dockerfile").read_text()
        notice = "/usr/local/share/licenses/omero-docker-extended/LICENSE"
        assert f"install -D -m 0644 /tmp/PROJECT-LICENSE {notice}" in recipe
        non_root = recipe.rsplit("\nUSER ", 1)[1]
        assert f"test -r {notice}" in non_root
        assert "test -r /usr/local/share/licenses/zeroc-ice/ICE_LICENSE" in non_root
        assert "/usr/share/doc/*" not in recipe
        if name == "web":
            assert 'ENV OMERO_BUILD_SOURCE_URL="${OMERO_BUILD_SOURCE_URL}"' in recipe
        if name == "server":
            assert '-name "testing"' not in recipe
            assert "biop-omero-scripts/LICENSE" in recipe
            assert "omero-figure/LICENSE" in recipe
