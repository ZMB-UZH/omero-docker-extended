"""Run the host enforcer with isolated files and recorded kernel operations only."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/omero-quota-enforcer.sh"
STANDALONE = ROOT / "startup/60-enforce-ext4-project-quota.sh"


class QuotaHost:
    """An isolated mapping store with the same entry points as a Linux install."""

    def __init__(self, base: Path):
        """Inputs: scratch directory. Output: isolated mapping and command paths."""
        self.base = base
        self.store = base / ".admin-tools/quota"
        self.store.mkdir(parents=True, mode=0o700)
        self.root = base / "Managed Repository"
        self.root.mkdir()
        self.state = self.store.parent / "group-quotas.json"
        self.projects = self.store / "projects"
        self.ids = self.store / "projid"
        self.trace = base / "operations"
        helpers = base / "bin"
        helpers.mkdir()
        for name in ("chown", "chattr", "setquota"):
            cmd = helpers / name
            cmd.write_text(
                '#!/bin/sh\nprintf "%s %s\\n" "$0" "$*" >> "$TRACE"\n'
                'if [ -n "$SIMULATED_ERROR" ] && [ "$SIMULATED_ERROR" = "$(basename "$0")" ]; then exit 13; fi\n'
            )
            cmd.chmod(0o700)
        self.env = {
            "PATH": f"{helpers}:{os.environ['PATH']}",
            "OMERO_DATA_DIR": str(base),
            "MANAGED_REPO_ROOT": str(self.root),
            "TRACE": str(self.trace),
            "OMERO_QUOTA_DEFAULTS_FILE": str(base / "no-system-defaults"),
            "SIMULATED_ERROR": "",
            "LOCK_PATH": str(base / "lock"),
        }

    def setup(self, assignments):
        """Inputs: group assignments. Output: fixture directories and both project maps."""
        self.projects.write_text(
            "".join(f"{pid}:{self.root / name}\n" for name, pid in assignments)
        )
        self.ids.write_text("".join(f"{name}:{pid}\n" for name, pid in assignments))
        for name, _ in assignments:
            (self.root / name).mkdir(exist_ok=True)

    def run(self, groups, **extra):
        """Inputs: group set. Output: enforcer result for simulated limits."""
        self.state.write_text(json.dumps({"quotas_gb": dict.fromkeys(groups, 1.125)}))
        self.trace.write_text("")
        return subprocess.run(
            [
                "/bin/bash",
                "-c",
                """
                source "$1"
                require_root() { :; }
                mount_context() { printf 'ext4\\t%s\\tunit-test\\trw,prjquota\\n' "$OMERO_DATA_DIR"; }
                main
            """,
                "quota-test",
                str(SCRIPT),
            ],
            cwd=self.base,
            env={**self.env, **extra},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def limits(self):
        """Inputs: recorded commands. Output: only applied quota limits."""
        return [
            s.split("setquota -P ")[1].split()[:3]
            for s in self.trace.read_text().splitlines()
            if "setquota -P " in s
        ]


@pytest.fixture
def host(tmp_path):
    """Inputs: temporary directory. Output: isolated quota host."""
    return QuotaHost(tmp_path / "test data")


def test_exact_groups_and_unchanged_files(host):
    """Inputs: similar group names. Output: distinct mappings and no unnecessary rewrites."""
    groups = [("03", 200000), ("3", 200001), ("unit.a", 200002), ("unitXa", 200003)]
    host.setup(groups)
    result = host.run(dict(groups))
    assert result.returncode == 0, result.stderr
    assert host.limits() == [[str(pid), "1179648", "1179648"] for _, pid in groups]
    assert host.ids.read_text() == "".join(f"{name}:{pid}\n" for name, pid in groups)
    before = [f.stat().st_mtime_ns for f in (host.ids, host.projects)]
    assert host.run(dict(groups)).returncode == 0
    assert [f.stat().st_mtime_ns for f in (host.ids, host.projects)] == before
    assert host.trace.read_text().count("chattr -p ") == len(groups)


def test_numeric_group_name_is_not_a_project_number(host):
    """Inputs: numeric group. Output: allocated project ID independent of group name."""
    host.setup([("9876543210", 210001)])
    (host.root / "other").mkdir()
    result = host.run(["9876543210", "other"])
    assert result.returncode == 0, result.stderr
    assert host.ids.read_text().splitlines() == ["9876543210:210001", "other:210002"]


def test_stale_cleanup_leaves_sibling_mapping_and_marker_intact(host):
    """Inputs: two prefix-related groups. Output: retiring one preserves the other."""
    host.setup([("g", 220000), ("g_2", 220001)])
    assert host.run(["g", "g_2"]).returncode == 0
    sibling = host.store / ".retag_done_g_2_220001"
    before = sibling.stat().st_mtime_ns
    result = host.run(["g_2"])
    assert result.returncode == 0, result.stderr
    assert host.ids.read_text() == "g_2:220001\n"
    assert host.projects.read_text() == f"220001:{host.root / 'g_2'}\n"
    assert sibling.stat().st_mtime_ns == before
    assert host.limits()[0] == ["220000", "0", "0"]


def test_one_sided_write_recovers_by_exact_path(host):
    """Inputs: interrupted mapping. Output: existing path assignment reused."""
    host.setup([("g1", 201234)])
    host.ids.write_text("")
    run = host.run(["g1"])
    assert run.returncode == 0, run.stderr
    assert host.ids.read_text() == "g1:201234\n"
    host.projects.write_text("")
    assert host.run(["g1"]).returncode == 0
    assert host.projects.read_text() == f"201234:{host.root / 'g1'}\n"


@pytest.mark.parametrize(
    "conflict",
    ["a:1\nb:1\n", "a:1\na:2\n", "a:wrong\n", "a:0\n", "a:4294967296\n", "b:200001\n"],
)
def test_mapping_conflicts_stop_before_kernel_operations(host, conflict):
    """Inputs: conflicting project files. Output: no kernel operations."""
    host.setup([("a", 200001), ("b", 200002)])
    host.ids.write_text(conflict)
    before = host.projects.read_bytes(), host.ids.read_bytes()
    result = host.run(["a", "b"])
    assert result.returncode != 0
    assert not host.limits() and "chattr " not in host.trace.read_text()
    assert before == (host.projects.read_bytes(), host.ids.read_bytes())


def test_failed_retirement_keeps_assignment_for_retry_and_does_not_recycle_id(host):
    """Inputs: failed retirement. Output: same ID retained until retry succeeds."""
    host.setup([("g", 221000)])
    result = host.run([], SIMULATED_ERROR="setquota")
    assert result.returncode != 0
    assert host.ids.read_text() == "g:221000\n"
    assert host.run([]).returncode == 0
    (host.root / "g2").mkdir()
    assert host.run(["g2"]).returncode == 0
    assert host.ids.read_text() == "g2:221001\n"


def test_recreated_directory_is_not_mistaken_for_a_completed_retag(host):
    """Inputs: new directory at old path. Output: previous marker cannot suppress retagging."""
    host.setup([("group", 201234)])
    assert host.run(["group"]).returncode == 0
    (host.root / "group").rename(host.root / "archive")
    (host.root / "group").mkdir()
    nested = host.root / "group" / "new data"
    nested.mkdir()
    (nested / "sample").touch()
    assert host.run(["group"]).returncode == 0
    assert str(nested / "sample") in host.trace.read_text()
    assert host.run(["group"]).returncode == 0
    assert str(nested / "sample") not in host.trace.read_text()


def test_standalone_helper_matches_exact_numeric_names(host):
    """Inputs: numeric aliases. Output: helper distinguishes leading zeroes."""
    host.setup([("03", 200003), ("3", 200004)])
    result = subprocess.run(
        [
            "/bin/bash",
            str(STANDALONE),
            "--group",
            "03",
            "--group-path",
            str(host.root / "03"),
            "--mount-point",
            str(host.base),
            "--quota-gb",
            "1.125",
        ],
        cwd=host.base,
        env={**host.env, "ADMIN_TOOLS_QUOTA_LOCK_PATH": host.env["LOCK_PATH"]},
        text=True,
        capture_output=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert host.limits() == [["200003", "0", "1179648"]]
    assert host.ids.read_text() == "03:200003\n3:200004\n"
