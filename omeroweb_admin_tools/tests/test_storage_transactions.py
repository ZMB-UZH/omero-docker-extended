"""State, request, and gateway contracts for storage administration."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from django.test import RequestFactory

from omeroweb_admin_tools.services import storage_quotas as quotas
from omeroweb_admin_tools.views import index_view as views
from omeroweb_admin_tools.views import utils


@pytest.fixture
def state(tmp_path, monkeypatch):
    """Inputs: private paths and synthetic groups. Output: initialized quota state."""
    path = tmp_path / "state.json"
    root = tmp_path / "ManagedRepository"
    for group in ("first", "second"):
        (root / group).mkdir(parents=True)
    monkeypatch.setenv(quotas.MIN_GROUP_QUOTA_ENV, "0.100")
    monkeypatch.setenv(quotas.DEFAULT_GROUP_QUOTA_ENV, "0.250")
    monkeypatch.setenv(quotas.AUTO_GROUP_QUOTA_ENV, "false")
    monkeypatch.setenv("CONFIG_omero_fs_repo_path", "%group%/%user%/%time%")
    monkeypatch.setenv("OMERO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_TOOLS_MANAGED_GROUP_ROOT", str(root))
    monkeypatch.setenv("ADMIN_TOOLS_QUOTA_STATE_PATH", str(path))
    monkeypatch.setattr(quotas, "is_quota_enforcement_available", lambda: True)
    monkeypatch.setattr(utils, "current_username", lambda *args: "root")
    monkeypatch.setattr(views, "_require_root_user", lambda *args: None)
    quotas.upsert_quotas([("first", 1.125), ("second", 7.719)])
    return path


def _save(*updates):
    """Inputs: edited groups. Output: real quota endpoint response."""
    request = RequestFactory().post(
        "/", data={"updates": list(updates)}, content_type="application/json"
    )
    return views.storage_quota_update(request, conn=None)


@pytest.mark.parametrize(
    "invalid",
    [
        {"group": "first"},
        {"group": 1, "quota_gb": 4.5},
        {"group": "first", "quota_gb": False},
        {"group": "first", "quota_gb": 0.099},
        {"group": "first", "quota_gb": "not a number"},
        {"group": "first", "quota_gb": 10**400},
        {"group": "first", "quota_gb": 1e30},
        {"group": "first", "quota_gb": 3, "expected_quota_gb": True},
        {"group": "second", "quota_gb": 9},
    ],
)
def test_incomplete_or_duplicate_update_rejected_atomically(state, invalid):
    """Inputs: a good edit before a malformed one. Output: no partial result or deletion."""
    before = state.read_bytes()
    response = _save({"group": "second", "quota_gb": 7}, invalid)
    assert response.status_code == 400
    assert state.read_bytes() == before


def test_competing_edits_cannot_overwrite_one_another(state):
    """Inputs: two clients with one snapshot. Output: one winner and one conflict."""
    ready = Barrier(2)

    def save(value):
        """Inputs: competing quota value. Output: status of a synchronized save."""
        ready.wait(timeout=10)
        response = _save(
            {"group": "first", "quota_gb": value, "expected_quota_gb": 1.125}
        )
        return response.status_code, value

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(save, (9.119, 8.561)))
    assert [code for code, _ in results] == [200, 409]
    saved = {"first": results[0][1], "second": 7.719}
    assert quotas.get_state()["quotas_gb"] == saved
    conflict = _save(
        {"group": "second", "quota_gb": 99, "expected_quota_gb": 7.719},
        {"group": "first", "quota_gb": None, "expected_quota_gb": 1.125},
    )
    assert conflict.status_code == 409
    assert quotas.get_state()["quotas_gb"] == saved
    assert (
        _save(
            {"group": "second", "quota_gb": None, "expected_quota_gb": 7.719}
        ).status_code
        == 200
    )
    assert (
        _save(
            {"group": "second", "quota_gb": 1.001, "expected_quota_gb": None}
        ).status_code
        == 200
    )
    assert quotas.get_state()["quotas_gb"] == {"first": saved["first"], "second": 1.001}


@pytest.mark.parametrize(
    "csv_text",
    [
        "first,4\nsecond,5\n",
        "Quota [GB],Group\n2,3\n",
        "Group,Quota [GB]\nfirst,1,125\n",
        "Group,Quota [GB]\nfirst,2.25\n first,3\n",
        'Group,Quota [GB]\nfirst,"2.5',
    ],
)
def test_bad_csv_does_not_change_limits(state, csv_text):
    """Inputs: ambiguous import. Output: byte-identical persisted configuration."""
    before = state.read_bytes()
    with pytest.raises(quotas.QuotaError):
        quotas.import_quotas_csv(csv_text)
    assert state.read_bytes() == before


def test_reconcile_avoids_unchanged_writes(state, monkeypatch):
    """Inputs: two identical refreshes. Output: one state replacement, including BOM CSV support."""
    quotas.import_quotas_csv("\ufeffGroup,Quota [GB]\r\nfirst,1.321\r\n")
    first = quotas.reconcile_quotas(["first", "second"])
    assert first["quotas_gb"] == {"first": 1.321, "second": 7.719}
    monkeypatch.setattr(
        quotas, "_write_state", lambda *_: pytest.fail("unnecessary state rewrite")
    )
    assert quotas.reconcile_quotas(["second", "first"]) == first


def test_new_defaults_are_in_returned_snapshot(state, monkeypatch):
    """Inputs: one newly detected group. Output: one consistent authoritative response."""
    monkeypatch.setenv(quotas.AUTO_GROUP_QUOTA_ENV, "true")
    monkeypatch.setattr(views, "_list_omero_group_names", lambda conn: ["new"])
    response = views.storage_quota_data(RequestFactory().get("/"), conn=None)
    data = json.loads(response.content)
    assert (
        data["quotas_gb"]
        == data["reconcile"]["quotas_gb"]
        == quotas.get_state()["quotas_gb"]
    )
    assert data["quotas_gb"]["new"] == 0.25
    assert data["logs"] == data["reconcile"]["logs"]
    result = json.loads(_save({"group": "new", "quota_gb": None}).content)
    assert result["quotas_gb"]["new"] == result["reconcile"]["quotas_gb"]["new"] == 0.25


def test_malformed_state_entries_are_not_reported_as_configured(state):
    """Inputs: legacy null and text limits. Output: visible errors, no crash or invented usage."""
    obj = json.loads(state.read_text())
    obj["quotas_gb"] = {"first": None, "second": "unknown"}
    state.write_text(json.dumps(obj))
    result = quotas.reconcile_quotas([])
    assert result["applied_groups"] == []
    assert len([item for item in result["logs"] if item["level"] == "error"]) == 2


class _Options(dict):
    def setOmeroGroup(self, group):
        """Inputs: group selector. Output: updated request options."""
        self["omero.group"] = str(group)


def test_one_query_for_all_memberships_and_no_group_switch():
    """Inputs: a large synthetic directory. Output: exact membership and request isolation."""
    count = 2000
    users = [SimpleNamespace(id=n, omeName=f"account{n}") for n in range(count)]
    groups = [SimpleNamespace(id=n, name=f"group{n}") for n in range(10)]
    calls = []
    service_opts = _Options({"omero.group": "4", "other": "retained"})

    def query(statement, params, opts):
        """Inputs: projection and context. Output: bulk memberships under all-groups scope."""
        calls.append("projection")
        assert opts == {"omero.group": "-1", "other": "retained"}
        if "OriginalFile" in statement:
            return [(1, "account1", 1, "group1", 45)]
        assert "GroupExperimenterMap" in statement
        return [(user.omeName, groups[user.id % 10].name) for user in users]

    def by_group(index):
        """Inputs: group index. Output: members from the simulated directory."""
        calls.append("by group")
        return users[index::10]

    def by_user(index):
        """Inputs: user index. Output: group membership for that account."""
        calls.append("by user")
        return [groups[index % 10]]

    admin = SimpleNamespace(
        lookupExperimenters=lambda: users,
        lookupGroups=lambda: groups,
        containedGroups=by_user,
        containedExperimenters=by_group,
    )
    conn = SimpleNamespace(
        getAdminService=lambda: admin,
        SERVICE_OPTS=service_opts,
        getQueryService=lambda: SimpleNamespace(projection=query),
    )
    data = views._query_storage_distribution(conn)
    assert data["total_size"] == 45
    assert data["groups_by_user"] == {
        u.omeName: {groups[u.id % 10].name} for u in users
    }
    assert data["users_by_group"] == {
        g.name: {u.omeName for u in users[g.id :: 10]} for g in groups
    }
    assert calls == ["projection", "projection"]
    assert service_opts["omero.group"] == "4"


@pytest.mark.parametrize("name", [".", "..", "mis/typed", "line\nbreak", None])
def test_invalid_group_does_not_change_storage(state, name):
    """Inputs: invalid identifier. Output: no quota state update."""
    before = state.read_bytes()
    with pytest.raises(quotas.InvalidQuota):
        quotas.upsert_quotas([(name, 2)])
    assert state.read_bytes() == before


def test_unmapped_directory_is_not_treated_as_enforced(state):
    """Inputs: accepted OMERO name outside the enforcer format. Output: pending, not applied."""
    name = "group with spaces"
    (state.parent / "ManagedRepository" / name).mkdir()
    quotas.upsert_quotas([(name, 5)])
    result = quotas.reconcile_quotas([name])
    assert result["pending_groups"] == [name]
    assert name not in result["applied_groups"]


def test_committed_save_and_unavailable_reconciliation_are_distinct(state, monkeypatch):
    """Inputs: error after a committed edit. Output: no instruction to repeat the write."""

    def unavailable(groups):
        """Inputs: group list. Output: simulated transient quota failure."""
        raise quotas.QuotaError("temporary failure")

    monkeypatch.setattr(views, "reconcile_quotas", unavailable)
    response = _save({"group": "first", "quota_gb": 1.257, "expected_quota_gb": 1.125})
    assert response.status_code == 200
    payload = json.loads(response.content)
    assert payload["reconcile"]["reconciliation_failed"] is True
    assert payload["quotas_gb"]["first"] == 1.257
    result = json.loads(
        views.storage_quota_data(RequestFactory().get("/"), conn=None).content
    )
    assert result["reconcile"]["reconciliation_failed"] is True
    assert result["quotas_gb"] == payload["quotas_gb"]


def test_legacy_numeric_quota_string_and_changed_state(state):
    """Inputs: legacy quota text. Output: numeric comparison against current value."""
    saved = json.loads(state.read_text())
    saved["quotas_gb"]["first"] = "1.125"
    state.write_text(json.dumps(saved))
    update = {"group": "first", "quota_gb": 2.5, "expected_quota_gb": 1.125}
    assert _save(update).status_code == 200
    assert _save(update).status_code == 409
    saved["quotas_gb"]["first"] = "invalid"
    state.write_text(json.dumps(saved))
    assert _save(update).status_code == 409
    assert json.loads(state.read_text()) == saved


def test_bad_directory_names_do_not_cancel_other_group_defaults(state, monkeypatch):
    """Inputs: mixed directory names. Output: valid groups still get defaults."""
    monkeypatch.setenv(quotas.AUTO_GROUP_QUOTA_ENV, "true")
    result = quotas.reconcile_quotas(
        ["first ", "alias/name", "new", ".", "group with spaces"]
    )
    assert result["unsupported_groups"] == [
        ".",
        "alias/name",
        "first ",
        "group with spaces",
    ]
    assert result["quotas_gb"] == {"first": 1.125, "second": 7.719, "new": 0.25}
    assert result["pending_groups"] == ["new"]


def test_group_directory_alias_is_not_an_enforced_directory(state):
    """Inputs: group alias. Output: no limit reported for an unenforced path."""
    managed = state.parent / "ManagedRepository"
    (managed / "alias").symlink_to(managed / "first", target_is_directory=True)
    quotas.upsert_quotas([("alias", 5)])
    result = quotas.reconcile_quotas([])
    assert result["pending_groups"] == ["alias"]
    assert result["available_groups"] == ["first", "second"]


def test_quota_ranges_and_mounts_with_escaped_spaces(state, monkeypatch):
    """Inputs: escaped mounts and quota bounds. Output: correct mount and legal limits."""
    from pathlib import Path

    monkeypatch.setenv(quotas.MIN_GROUP_QUOTA_ENV, "1e25")
    with pytest.raises(quotas.QuotaError, match="range"):
        quotas.min_quota_gb()
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *a, **k: "root / tmpfs rw\nvolume /data\\040set ext4 rw\n",
    )
    info = quotas.detect_filesystem(Path("/data set/group"))
    assert (info.fs_type, info.mount_point) == ("ext4", "/data set")
