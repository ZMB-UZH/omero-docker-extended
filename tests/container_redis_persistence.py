"""Actual Redis lifecycle tests, invoked explicitly by the container gate."""

from __future__ import annotations

import json
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import time
import uuid

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
# Redis versions shipped with temporary /data storage in published releases.
LEGACY_IMAGES = ("redis:8.6.3-alpine", "redis:8.8.0-alpine", "redis:8.10.1-alpine")


@pytest.fixture
def redis_factory():
    """Inputs: a Linux Docker engine. Output: isolated containers and owned-volume cleanup."""
    docker = shutil.which("docker")
    assert docker, "Container tests require Docker."
    service = yaml.safe_load((ROOT / "docker-compose.yml").read_text())["services"][
        "redis"
    ]
    containers, volumes = [], []

    def command(*args, input=None, timeout=60, binary=False):
        """Inputs: Docker arguments and optional fixture bytes. Output: checked command text."""
        result = subprocess.run(
            [docker, *args],
            input=input,
            text=not binary,
            capture_output=True,
            check=True,
            timeout=timeout,
        )
        return result.stdout if binary else result.stdout.strip()

    def create(*, legacy_image=None, volume=None, start=True):
        """Inputs: storage mode. Output: a new isolated Redis instance without published ports."""
        if legacy_image is None and volume is None:
            volume = "redis-persistence-test-" + uuid.uuid4().hex
            command("volume", "create", volume)
            volumes.append(volume)
        storage = (
            ["--tmpfs", "/data"]
            if legacy_image is not None
            else ["--mount", f"type=volume,source={volume},target=/data"]
        )
        identifier = command(
            "create",
            "--network",
            "none",
            "--memory",
            "128m",
            "--security-opt",
            "no-new-privileges",
            "--mount",
            f"type=bind,source={ROOT / 'docker/redis-healthcheck.sh'},target=/healthcheck.sh,readonly",
            *storage,
            legacy_image or service["image"],
            "redis-server",
            "--save",
            "",
            "--appendonly",
            "no" if legacy_image else "yes",
            "--maxmemory",
            "16mb",
            "--maxmemory-policy",
            "allkeys-lru" if legacy_image else "noeviction",
        )
        containers.append(identifier)
        instance = RedisInstance(command, identifier, volume)
        if start:
            instance.start()
        return instance

    try:
        yield create
    finally:
        for identifier in reversed(containers):
            command("rm", "--force", identifier)
        for volume in reversed(volumes):
            command("volume", "rm", volume)


class RedisInstance:
    """A fixture-owned Redis process; no deployment discovery or live data access."""

    def __init__(self, command, identifier, volume):
        """Inputs: fixture command and owned objects. Output: isolated instance handle."""
        self.command, self.identifier, self.volume = command, identifier, volume

    def cli(self, *args, db=0, input=None):
        """Inputs: Redis arguments and fixture database. Output: parsed native JSON."""
        interactive = ["-i"] if input is not None else []
        text = self.command(
            "exec",
            *interactive,
            self.identifier,
            "redis-cli",
            "--json",
            "-e",
            "-n",
            str(db),
            *args,
            input=input,
        )
        return text if args[0] == "INFO" else json.loads(text)

    def start(self, *, restart=False):
        """Inputs: start or restart. Output: respond to PING before checking AOF or data."""
        if restart:
            self.command("restart", "--time", "30", self.identifier)
        else:
            self.command("start", self.identifier)
        deadline = time.monotonic() + 30
        while True:
            try:
                assert self.cli("PING") == "PONG"
                return
            except subprocess.CalledProcessError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def persistence_ready(self):
        """Inputs: running instance. Output: AOF creation completed successfully."""
        deadline = time.monotonic() + 30
        while True:
            info = self.cli("INFO", "persistence")
            fields = dict(
                line.split(":", 1) for line in info.splitlines() if ":" in line
            )
            if (
                fields.get("aof_rewrite_in_progress")
                == fields.get("aof_rewrite_scheduled")
                == "0"
            ):
                assert fields["aof_enabled"] == "1"
                assert fields["aof_last_bgrewrite_status"] == "ok"
                assert fields["aof_last_write_status"] == "ok"
                return
            assert time.monotonic() < deadline, "AOF rewrite did not finish."
            time.sleep(0.1)

    def health(self):
        """Inputs: running instance. Output: execution of the exact mounted product health check."""
        return self.command("exec", self.identifier, "sh", "/healthcheck.sh")

    def snapshot(self):
        """Inputs: deterministic fixture databases. Output: values and absolute expirations."""
        return {
            (db, key): (
                self.cli("GET", key, db=db),
                self.cli("PEXPIRETIME", key, db=db),
            )
            for db in (0, 1, 2)
            for key in self.cli("KEYS", "fixture:*", db=db)
        }


def seed(instance):
    """Inputs: isolated instance. Output: expiring and durable fixtures in three databases."""
    for db in (0, 1, 2):
        assert (
            instance.cli(
                "SET",
                "fixture:session",
                f"original-session-{db}",
                "PX",
                "3600000",
                db=db,
            )
            == "OK"
        )
        assert instance.cli("SET", "fixture:work", f"queued-work-{db}", db=db) == "OK"
    return instance.snapshot()


@pytest.mark.parametrize("restart", [False, True])
def test_wait_for_redis_after_start_and_restart(monkeypatch, restart):
    """Inputs: one refused connection. Output: lifecycle once, PONG before persistence."""
    calls = []
    replies = iter([None, "PONG"])

    def command(*args, **kwargs):
        """Inputs: fixture command. Output: one cold start then the expected response."""
        calls.append(args)
        if args[0] != "exec":
            return ""
        reply = next(replies)
        if reply is None:
            raise subprocess.CalledProcessError(1, args, stderr="Connection refused")
        return json.dumps(reply)

    monkeypatch.setattr(time, "sleep", lambda _: None)
    RedisInstance(command, "fixture", None).start(restart=restart)
    expected = (
        ("restart", "--time", "30", "fixture") if restart else ("start", "fixture")
    )
    ping = ("exec", "fixture", "redis-cli", "--json", "-e", "-n", "0", "PING")
    assert calls == [expected, ping, ping]


def test_restart_propagates_readiness_failure_at_deadline(monkeypatch):
    """Inputs: unresponsive Redis. Output: the original failure at the startup deadline."""
    times = iter([1.0, 31.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(times))

    def command(*args, **kwargs):
        """Inputs: simulated command. Output: a persistent CLI failure."""
        if args[0] == "exec":
            raise subprocess.CalledProcessError(1, args, stderr="Connection refused")

    with pytest.raises(subprocess.CalledProcessError) as caught:
        RedisInstance(command, "fixture", None).start(restart=True)
    assert caught.value.cmd[-1] == "PING"
    assert caught.value.stderr == "Connection refused"


def test_fresh_instance_survives_restart_replacement_and_memory_pressure(redis_factory):
    """Inputs: actual AOF Redis. Output: original sessions survive lifecycle and denied writes."""
    instance = redis_factory()
    before = seed(instance)
    instance.persistence_ready()
    instance.health()
    instance.start(restart=True)
    instance.persistence_ready()
    assert instance.snapshot() == before
    instance.command("stop", "--time", "30", instance.identifier)
    replacement = redis_factory(volume=instance.volume)
    replacement.persistence_ready()
    assert replacement.snapshot() == before
    for number in range(128):
        try:
            replacement.cli("-x", "SET", f"pressure:{number}", input="x" * 262144)
        except subprocess.CalledProcessError as error:
            assert "OOM" in error.stdout + error.stderr
            break
    else:
        pytest.fail("The isolated memory limit did not reject excess writes.")
    assert replacement.snapshot() == before
    assert "evicted_keys:0" in replacement.cli("INFO", "stats").splitlines()
    replacement.health()


@pytest.mark.parametrize("legacy_image", LEGACY_IMAGES)
def test_legacy_tmpfs_migration_preserves_values_and_absolute_expiry(
    redis_factory, tmp_path, legacy_image
):
    """Inputs: legacy volatile Redis. Output: complete AOF migration without extending session lifetime."""
    legacy = redis_factory(legacy_image=legacy_image)
    before = seed(legacy)
    with pytest.raises(subprocess.CalledProcessError):
        legacy.health()
    assert legacy.cli("CONFIG", "SET", "appendonly", "yes") == "OK"
    assert legacy.cli("CONFIG", "SET", "appendfsync", "always") == "OK"
    assert legacy.cli("CONFIG", "SET", "auto-aof-rewrite-percentage", "0") == "OK"
    legacy.persistence_ready()
    # A stopped container loses its tmpfs. Copy while writes/expiry are paused,
    # with AOF fsynced and no background rewrite able to replace its manifest.
    assert legacy.cli("CLIENT", "PAUSE", "120000", "WRITE") == "OK"
    paused_at = time.monotonic()
    archive = legacy.command(
        "exec", legacy.identifier, "tar", "-C", "/data", "-cf", "-", ".", binary=True
    )
    (tmp_path / "snapshot.tar").write_bytes(archive)
    assert time.monotonic() - paused_at < 60, "Snapshot exceeded its safe pause window."
    with tarfile.open(fileobj=io.BytesIO(archive)) as snapshot:
        assert any(
            member.name.endswith(".manifest") for member in snapshot.getmembers()
        ), "Multipart AOF manifest was not retained."
    replacement = redis_factory(start=False)
    replacement.command(
        "cp", "-", f"{replacement.identifier}:/data", input=archive, binary=True
    )
    replacement.start()
    replacement.persistence_ready()
    replacement.health()
    assert replacement.snapshot() == before

    legacy.command("stop", "--time", "30", legacy.identifier)
    assert replacement.snapshot() == before


@pytest.mark.parametrize(
    ("setting", "value"), [("appendonly", "no"), ("maxmemory-policy", "allkeys-lru")]
)
def test_health_rejects_unsafe_runtime_configuration(redis_factory, setting, value):
    """Inputs: live persistence/eviction regression. Output: unhealthy rather than a false-ready ping."""
    instance = redis_factory()
    instance.persistence_ready()
    instance.health()
    assert instance.cli("CONFIG", "SET", setting, value) == "OK"
    with pytest.raises(subprocess.CalledProcessError):
        instance.health()
