"""Exercise import destination scope, batching, failure recovery and contention."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from omeroweb_import.services.omero import destinations
from omeroweb_import.views import core_functions as core, index_view


@pytest.fixture
def gateway(monkeypatch):
    """Inputs: isolated OMERO doubles. Output: gateway recording query and update calls."""
    om = Mock()
    om.rtypes.rlist.side_effect = list
    monkeypatch.setattr(destinations, "omero", om)
    monkeypatch.setattr(destinations, "rstring", str)
    for model in ("DatasetI", "ProjectI", "ProjectDatasetLinkI"):
        monkeypatch.setattr(destinations, model, Mock())
    conn = Mock()
    conn.getUserId.return_value = 41
    conn.getQueryService.return_value.projection.return_value = []
    return conn


def row(name, dataset_id):
    """Inputs: scalar name and ID. Output: projection fields as OMERO rtypes."""
    return SimpleNamespace(val=name), SimpleNamespace(val=dataset_id)


@pytest.mark.parametrize("parent", [None, 31])
def test_bounded_queries_apply_scope_and_do_not_create_known_names(gateway, parent):
    """Inputs: 2,000 names and repeats. Output: eight scoped calls and no writes."""
    names = [f"field {i}, 'µ'" for i in range(2000)]
    expected = {name: 100 + i for i, name in enumerate(names)}
    projection = gateway.getQueryService().projection
    params = destinations.omero.sys.ParametersI.return_value

    def project(hql, actual, options):
        """Inputs: HQL, parameters and group. Output: one row per requested name."""
        assert options is gateway.SERVICE_OPTS and actual is params
        assert "IN (:names)" in hql and "field" not in hql
        if parent is None:
            assert "d.details.owner.id=:id" in hql and "NOT EXISTS" in hql
        else:
            assert "l.parent.id=:id" in hql and "owner" not in hql
        key, batch = actual.add.call_args.args
        assert key == "names" and 0 < len(batch) <= 256
        return [row(name, expected[name]) for name in reversed(batch)]

    projection.side_effect = project
    assert destinations.resolve_datasets(gateway, names * 2, parent) == expected
    assert params.addId.call_args_list == [call(parent or 41)] * 8
    assert projection.call_count == 8
    gateway.getUpdateService.assert_not_called()


@pytest.mark.parametrize("parent", [None, 7])
def test_lost_save_response_reuses_committed_destination(gateway, parent):
    """Inputs: save followed by timeout. Output: retry finds the single committed ID."""
    save = gateway.getUpdateService().saveAndReturnObject
    query = gateway.getQueryService().projection
    save.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        destinations.resolve_datasets(gateway, ["A"], parent)
    dataset = destinations.DatasetI.return_value
    dataset.setName.assert_called_once_with("A")
    if parent is None:
        save.assert_called_once_with(dataset, gateway.SERVICE_OPTS)
        destinations.ProjectDatasetLinkI.assert_not_called()
    else:
        link = destinations.ProjectDatasetLinkI.return_value
        destinations.ProjectI.assert_called_once_with(parent, False)
        link.setParent.assert_called_once_with(destinations.ProjectI.return_value)
        link.setChild.assert_called_once_with(dataset)
        save.assert_called_once_with(link, gateway.SERVICE_OPTS)
    query.return_value = [row("A", 74), row("A", 74)]
    assert destinations.resolve_datasets(gateway, ["A"], parent) == {"A": 74}
    save.assert_called_once()
    gateway.deleteObjects.assert_not_called()


@pytest.mark.parametrize("parent", [None, 7])
def test_save_uses_dataset_id_not_link_id(gateway, parent):
    """Inputs: distinct link and child IDs. Output: the dataset's own ID."""
    saved = gateway.getUpdateService().saveAndReturnObject.return_value
    saved.getId.return_value.getValue.return_value = 28
    saved.getChild.return_value.getId.return_value.getValue.return_value = 13
    assert destinations.resolve_datasets(gateway, ["A", "A"], parent) == {
        "A": 13 if parent else 28
    }
    gateway.getUpdateService().saveAndReturnObject.assert_called_once()
    saved.getId.return_value.getValue.return_value = 0
    with pytest.raises(ValueError, match="saved dataset"):
        destinations.resolve_datasets(gateway, ["B"], None)


@pytest.mark.parametrize(
    ("names", "parent", "rows"),
    [
        (["A"], -1, []),
        (["A"], 0, []),
        (["B", " "], 1, []),
        (["A"], 1, [row("different", 7)]),
        (["A"], 1, [row("A", None)]),
        (["A"], 1, [row("A", -1)]),
    ],
)
def test_invalid_destination_never_writes(gateway, names, parent, rows):
    """Inputs: malformed scope, name or projection. Output: no write."""
    gateway.getQueryService().projection.return_value = rows
    with pytest.raises(ValueError):
        destinations.resolve_datasets(gateway, names, parent)
    gateway.getUpdateService.assert_not_called()


@pytest.mark.parametrize("failure", ["ambiguous", "offline", "invalid parent"])
def test_failed_plan_does_not_create_fallbacks_or_commit_partial_maps(
    tmp_path, monkeypatch, gateway, failure
):
    """Inputs: second batch failure. Output: unchanged map and restored request group."""
    monkeypatch.setattr(core, "_get_jobs_root", lambda: tmp_path)
    job = {"dataset_map": {"known": 71}, "group_id": 10, "project_id": "31"}
    gateway.SERVICE_OPTS.getOmeroGroup.return_value = "7"
    query = gateway.getQueryService().projection
    if failure == "ambiguous":
        query.side_effect = [[], [row("last", 78), row("last", 88)]]
    elif failure == "offline":
        query.side_effect = [[], TimeoutError]
    else:
        job["project_id"] = "broken"
    plan = None, ["known", *map(str, range(256)), "last"]
    ok, message = core._ensure_planned_datasets(job, plan, gateway)
    assert not ok
    if failure == "ambiguous":
        assert "More than one dataset" in message
    else:
        assert message == core.errors.unable_prepare_import_destination()
    if failure == "invalid parent":
        query.assert_not_called()
    else:
        assert query.call_count == 2
        assert gateway.SERVICE_OPTS.setOmeroGroup.call_args_list == [
            call("10"),
            call("7"),
        ]
    assert job["dataset_map"] == {"known": 71}
    gateway.getUpdateService.assert_not_called()


@pytest.mark.parametrize("parent", [None, 31])
def test_distinct_jobs_cannot_both_create_the_same_destination(
    tmp_path, monkeypatch, gateway, parent
):
    """Inputs: overlapping requests. Output: one save, then reuse under the same lock."""
    monkeypatch.setattr(core, "_get_jobs_root", lambda: tmp_path)
    in_save, second_attempt = Event(), Event()
    lock = core.portalocker.lock
    matches = []

    def observe(fd, flags):
        """Inputs: lock attempt. Output: signal only when a second caller arrives."""
        if in_save.is_set():
            second_attempt.set()
        return lock(fd, flags)

    def save(obj, opts):
        """Inputs: dataset graph and group. Output: commit after both jobs arrive."""
        in_save.set()
        assert second_attempt.wait(5)
        matches.append(row("same", 117))
        saved = Mock()
        saved.getChild.return_value = saved
        saved.getId.return_value.getValue.return_value = 117
        return saved

    monkeypatch.setattr(core.portalocker, "lock", observe)
    gateway.getQueryService().projection.return_value = matches
    gateway.getUpdateService().saveAndReturnObject.side_effect = save
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(core._resolve_destinations, gateway, ["same"], parent)
        assert in_save.wait(5)
        second = pool.submit(core._resolve_destinations, gateway, ["same"], parent)
        assert first.result(10) == second.result(10) == {"same": 117}
    gateway.getUpdateService().saveAndReturnObject.assert_called_once()
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("stage", ["admin", "owner", "join", "save", "success"])
def test_worker_prepares_targets_only_in_an_independent_user_session(
    monkeypatch, tmp_path, gateway, stage
):
    """Inputs: worker session lifecycle. Output: group-scoped save and exact release."""
    monkeypatch.setattr(core, "_get_jobs_root", lambda: tmp_path)
    admin = Mock()
    admin.close.side_effect = RuntimeError
    monkeypatch.setattr(
        core, "_open_admin_connection", lambda *_: None if stage == "admin" else admin
    )
    principal = Mock()
    monkeypatch.setattr(
        core, "omero", SimpleNamespace(sys=SimpleNamespace(Principal=principal))
    )
    sessions = admin.c.sf.getSessionService()
    session = sessions.createSessionWithTimeouts.return_value
    session.getUuid.return_value.getValue.return_value = "independent"
    if stage == "owner":
        sessions.createSessionWithTimeouts.side_effect = RuntimeError
    join = Mock(return_value=None if stage == "join" else gateway)
    monkeypatch.setattr(core, "_open_group_scoped_session_connection", join)
    save = gateway.getUpdateService().saveAndReturnObject
    save.return_value.getChild.return_value.getId.return_value.getValue.return_value = (
        73
    )
    if stage == "save":
        save.side_effect = RuntimeError
    job = dict(
        username="user",
        group_name="test-group",
        group_id=7,
        host="test-host",
        port=4064,
        project_id=9,
    )
    ok, error = core._ensure_planned_datasets(job, (None, ["dataset"]), None)
    if stage == "success":
        assert (ok, error, job["dataset_map"]) == (True, None, {"dataset": 73})
    else:
        assert (ok, error, job["dataset_map"]) == (
            False,
            core.errors.unable_prepare_import_destination(),
            {},
        )
    if stage != "admin":
        principal.assert_called_once_with("user", "test-group", "User")
        admin.close.assert_called_once_with()
    if stage not in ("admin", "owner"):
        join.assert_called_once_with("independent", "test-host", 4064, group_id=7)
        sessions.closeSession.assert_called_once_with(session)
    if stage in ("success", "save"):
        save.assert_called_once()
        gateway.close.assert_called_once_with(hard=False)
    else:
        save.assert_not_called()
        gateway.close.assert_not_called()


@pytest.mark.parametrize(
    "value",
    [
        False,
        True,
        0,
        -2,
        1.5,
        {},
        [],
        "0",
        "1_2",
        "invalid",
        "４",
        object(),
        "9223372036854775808",
    ],
)
def test_bad_parent_cannot_turn_into_root_or_another_project(
    gateway, value, tmp_path, monkeypatch
):
    """Inputs: invalid JSON ID. Output: client error and no OMERO lookup or write."""
    monkeypatch.setattr(core, "_get_jobs_root", lambda: tmp_path)
    project_id, name, response = index_view._resolve_upload_project(gateway, value)
    assert project_id is None and name == "" and response.status_code == 400
    gateway.getObject.assert_not_called()
    job = {"project_id": value}
    ok, message = core._ensure_planned_datasets(job, (None, ["requested"]), gateway)
    assert not ok and message == core.errors.unable_prepare_import_destination()
    gateway.getQueryService.assert_not_called()
    gateway.getUpdateService.assert_not_called()


@pytest.mark.parametrize("value", [17, "17", " 17 "])
def test_numeric_and_text_parent_identifiers_agree(monkeypatch, gateway, value):
    """Inputs: project ID in either JSON form. Output: exactly the selected project."""
    monkeypatch.setattr(index_view, "_current_user_id", lambda conn: 41)
    monkeypatch.setattr(index_view, "_is_owned_by_user", lambda project, user_id: True)
    gateway.getObject.return_value.getName.return_value = "Project"
    assert index_view._resolve_upload_project(gateway, value) == (17, "Project", None)
    gateway.getObject.assert_called_once_with("Project", 17)


@pytest.mark.parametrize("value", [None, "", "  "])
def test_root_selection_does_not_query_a_project(gateway, value):
    """Inputs: explicitly empty selection. Output: root without a project query."""
    assert index_view._resolve_upload_project(gateway, value) == (None, "", None)
    gateway.getObject.assert_not_called()
