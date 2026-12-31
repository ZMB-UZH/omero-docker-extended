"""Exercise plugin persistence against a private, socket-only PostgreSQL cluster."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import shlex
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier

import psycopg2
from psycopg2 import extensions
import pytest

from omeroweb_import.services import data_store as uploads
from omeroweb_omp_plugin.services import data_store as metadata


@pytest.fixture(scope="module")
def database():
    """Never use the host's default server, data directory or login settings.

    Inputs: local PostgreSQL binaries. Output: temporary socket connection settings.
    """
    pg_ctl = shutil.which("pg_ctl")
    if pg_ctl is None and (pg_config := shutil.which("pg_config")):
        bindir = subprocess.check_output([pg_config, "--bindir"], text=True).strip()
        pg_ctl = shutil.which("pg_ctl", path=bindir)
    if not pg_ctl or os.geteuid() == 0:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("A non-root PostgreSQL server installation is required")
        pytest.skip("Needs local PostgreSQL server tools and an unprivileged user")

    with (
        TemporaryDirectory(prefix="omero-pg-") as work,
        pytest.MonkeyPatch.context() as mp,
    ):
        for name in tuple(os.environ):
            if name.startswith("PG"):
                mp.delenv(name)
        data = Path(work) / "data"
        pg = [pg_ctl, "-D", str(data), "-w", "-t", "45"]
        subprocess.run(
            [
                *pg,
                "initdb",
                "-o",
                "--auth-local=peer --auth-host=reject --encoding=UTF8 --no-locale",
            ],
            check=True,
        )
        options = shlex.join(
            [
                "-k",
                work,
                "-c",
                "listen_addresses=",
                "-c",
                "shared_buffers=16MB",
                "-c",
                "jit=off",
            ]
        )
        subprocess.run(
            [*pg, "start", "-l", str(Path(work) / "pg.log"), "-o", options],
            check=True,
        )
        try:
            params = {
                "host": work,
                "port": 5432,
                "dbname": "postgres",
                "connect_timeout": 5,
            }
            conn = psycopg2.connect(**params)
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT current_setting('data_directory'), inet_server_addr()"
                    )
                    assert cur.fetchone() == (str(data), None)
            finally:
                conn.close()
            yield params
        finally:
            subprocess.run([*pg, "stop", "-m", "fast"], check=True)


@pytest.mark.parametrize("plugin", [metadata, uploads])
def test_preferences_restore_only_saved_fields_for_current_user(
    database, monkeypatch, plugin
):
    """Inputs: database and account. Output: typed preferences with no cross-account fields."""
    monkeypatch.setattr(plugin, "_db_params", lambda: [database])
    monkeypatch.setattr(
        plugin,
        "TABLE_NAME_USER_SETTINGS",
        "roundtrip_" + plugin.TABLE_NAME_USER_SETTINGS,
    )
    assert plugin.load_user_settings("fresh") == {}
    assert plugin.load_user_settings("root") == {}
    assert plugin.load_user_settings(None) == {}
    from contextlib import closing

    with closing(psycopg2.connect(**database)) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)", (plugin.TABLE_NAME_USER_SETTINGS,))
        assert cur.fetchone()[0] is None
    data = {
        "uploadBatchFiles": 3,
        "jobBatchSize": 4,
        "showAllProjects": False,
        "defaultVariableNames": ["t", "z"],
        "maxParsedVariables": 10,
        "maxVariableSets": 25,
        "aiDefaults": {
            "regex": {
                "defaultProvider": "local",
                "modelsByProvider": {"local": "local"},
                "ignore": 0,
            }
        },
        "unrelated": "do not render",
    }
    plugin.save_user_settings("first", data)
    plugin.save_user_settings("second", {"showAllProjects": True})
    settings = plugin.load_user_settings("first")
    assert settings["showAllProjects"] is False
    assert "unrelated" not in settings
    if plugin is metadata:
        assert settings["defaultVariableNames"] == ["t", "z"]
        assert settings["aiDefaults"]["regex"] == {
            "defaultProvider": "local",
            "modelsByProvider": {"local": "local"},
        }
        assert "uploadBatchFiles" not in settings
        legacy = {"defaultProvider": "local", "modelsByProvider": {"local": "legacy"}}
        plugin.save_user_settings("legacy", {"aiProviderDefaults": legacy})
        migrated = plugin.load_user_settings("legacy")["aiDefaults"]
        assert migrated == {"regex": legacy, "parse": legacy}
        migrated["regex"]["modelsByProvider"]["local"] = "replacement"
        assert migrated["parse"] == legacy
        assert plugin.load_user_settings("legacy")["aiDefaults"]["regex"] == legacy
    else:
        assert settings == {"uploadBatchFiles": 3, "showAllProjects": False}
    assert plugin.load_user_settings("second") == {"showAllProjects": True}
    assert plugin.load_user_settings("other") == {}
    plugin.save_user_settings(
        "second",
        {"jobBatchSize": True, "uploadBatchFiles": -1, "showAllProjects": "false"},
    )
    assert plugin.load_user_settings("second") == {}
    monkeypatch.setattr(plugin, "_db_params", lambda: [])
    assert plugin.load_user_settings("second") is None


@pytest.mark.parametrize("plugin", [metadata, uploads])
def test_concurrent_first_writes_and_commit_order(database, monkeypatch, plugin):
    """Cold writers must all succeed; later changes cannot invalidate an earlier save.

    Inputs: plugin and private cluster. Output: all writers succeed before the subsequent delete.
    """
    barrier = Barrier(8)

    @contextmanager
    def synchronized():
        """Inputs: test database. Output: connection released with the other writers."""
        conn = psycopg2.connect(**database)
        try:
            barrier.wait(timeout=20)
            yield conn
        finally:
            conn.close()

    def save(i):
        """Inputs: writer index. Output: one settings row with a distinct username."""
        plugin.save_user_settings(str(i), {"value": i})

    monkeypatch.setattr(plugin, "_connect", synchronized)
    with ThreadPoolExecutor(max_workers=barrier.parties) as workers:
        list(workers.map(save, range(barrier.parties)))

    if plugin is metadata:
        contents = "SELECT username, settings FROM omp_user_settings"
        erase = "DELETE FROM omp_user_settings WHERE username = %s"
    else:
        contents = "SELECT username, settings FROM upload_user_settings"
        erase = "DELETE FROM upload_user_settings WHERE username = %s"
    witness = psycopg2.connect(**database)
    witness.autocommit = True
    try:
        with witness.cursor() as other:
            other.execute(contents)
            assert dict(other.fetchall()) == {
                str(i): {"value": i} for i in range(barrier.parties)
            }

            class OrderedCommit(extensions.connection):
                """Make a second writer delete this key immediately after commit."""

                def commit(self):
                    """Inputs: current transaction. Output: committed write followed by an independent delete."""
                    super().commit()
                    other.execute(erase, ("later",))

            conn = psycopg2.connect(**database, connection_factory=OrderedCommit)
            try:
                monkeypatch.setattr(plugin, "_connect", lambda: nullcontext(conn))
                plugin.save_user_settings("later", {"ok": True})
                assert other.rowcount == 1
            finally:
                conn.close()
    finally:
        witness.close()


def test_variable_sets_do_not_require_provider_configuration(database, monkeypatch):
    """First run must work even when no AI provider has ever been configured.

    Inputs: fresh plugin database. Output: variable round-trip before provider setup.
    """
    monkeypatch.setattr(metadata, "_db_params", lambda: [database])
    metadata.save_variable_set("tester", "fields", ["Sample", "Channel"])
    assert metadata.load_variable_set("tester", "fields") == ["Sample", "Channel"]
    metadata.delete_variable_set("tester", "fields")
    assert metadata.list_variable_sets("tester") == []
    assert metadata.list_ai_credentials("tester") == []


def test_repeated_method_settings_preserve_distinct_keys(database, monkeypatch):
    """Inputs: two method keys. Output: independent values scoped to their owner."""
    monkeypatch.setattr(uploads, "_db_params", lambda: [database])
    for key, value in (("x", 1), ("y", 2), ("x", 3)):
        uploads.save_special_method_settings("tester", key, {"n": value})
    assert uploads.load_special_method_settings("tester", "x") == {"n": 3}
    assert uploads.load_special_method_settings("tester", "y") == {"n": 2}
    assert uploads.load_special_method_settings("another", "x") is None
