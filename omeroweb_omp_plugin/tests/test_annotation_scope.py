"""Image selection is not permission to remove every copy of a shared map."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from omeroweb_omp_plugin.constants import HASH_KEY, MAP_NS
from omeroweb_omp_plugin.services import core
from omeroweb_omp_plugin.services.omero import annotation_service as service


class Parameters(dict):
    def add(self, name, value):
        """Inputs: bound variable. Output: recorded value for the projection."""
        self[name] = value


class Graph:
    """A synthetic map shared by an image and a dataset; only links are scoped."""

    def __init__(self):
        """Inputs: none. Output: independent maps, image links and dataset links."""
        self.maps = {7: (1, MAP_NS, [("field", "original")])}
        self.links = {31: (41, 7)}
        self.datasets = {11: 7}
        self.deletes = []
        self.reads = 0
        self.fail_at = None
        self.ignore = set()
        self.SERVICE_OPTS = {"omero.group": "4"}

    def getQueryService(self):
        """Inputs: gateway state. Output: query service using the same scoped data."""
        return self

    def getUpdateService(self):
        """Inputs: gateway state. Output: service double without graph expansion."""
        return self

    def getObject(self, kind, object_id):
        """Inputs: model type and ID. Output: map wrapper for loaded annotations."""
        if kind == "MapAnnotation":
            return SimpleNamespace(getMapValue=lambda: self.maps[object_id][2])
        return None

    def deleteObject(self, link):
        """Inputs: direct update call. Output: matching fixture link detached."""
        self.links.pop(link.getId().getValue())

    def projection(self, statement, params, opts):
        """Inputs: OMERO projection. Output: scoped rows or a transport failure."""
        self.reads += 1
        if self.reads == self.fail_at:
            raise OSError("read interrupted")
        assert opts is self.SERVICE_OPTS
        if "from MapAnnotation a where a.id = :aid" in statement:
            return [[params["aid"]]] if params["aid"] in self.maps else []
        rows = []
        for lid, (iid, aid) in self.links.items():
            if params.get("iid", iid) != iid or params.get("aid", aid) != aid:
                continue
            if statement.startswith(("select distinct a.id", "select a.id ")):
                if "join a.mapValue" in statement and not self.maps[aid][2]:
                    continue
                if "distinct" not in statement or (aid,) not in rows:
                    rows.append((aid,))
            elif "a.mapValue" in statement:
                version, namespace, entries = self.maps[aid]
                for key, value in entries or [(None, None)]:
                    rows.append((lid, aid, version, namespace, key, value))
            else:
                rows.append((lid,))
        return [
            [
                None if value is None else Mock(getValue=Mock(return_value=value))
                for value in row
            ]
            for row in rows
        ]

    def deleteObjects(self, kind, ids, wait):
        """Inputs: deletion request. Output: link-only or global OMERO semantics."""
        assert wait is True
        self.deletes.append((kind, ids))
        for key in ids:
            if key in self.ignore:
                continue
            if kind == "ImageAnnotationLink":
                self.links.pop(key)
            else:
                assert kind == "Annotation"
                self.datasets = {k: v for k, v in self.datasets.items() if v != key}
                self.maps.pop(key)


@pytest.fixture
def graph(monkeypatch):
    """Inputs: isolated OMERO doubles. Output: bound query service and image."""
    monkeypatch.setattr(service, "get_id", lambda obj: obj.id)
    monkeypatch.setattr(service, "ParametersI", Parameters)
    monkeypatch.setattr(service, "rlong", int)
    monkeypatch.setattr(service, "get_hash_secret", lambda: "local-fixture")
    graph = Graph()
    graph.image = SimpleNamespace(
        id=41, listAnnotations=lambda: [SimpleNamespace(id=7, getMapValue=list)]
    )
    return graph


def test_removing_last_image_link_cannot_destroy_a_dataset_map(graph):
    """Inputs: shared annotation. Output: only the selected image link disappears."""
    result = service.delete_existing_annotations(graph, graph, graph.image, [], "all")
    assert graph.datasets == {11: 7}
    assert result == (1, 1, 1)
    assert graph.deletes == [("ImageAnnotationLink", [31])]
    assert graph.links == {}


@pytest.mark.parametrize("concurrent", ["edit", "relink"])
def test_snapshot_does_not_remove_newer_work(graph, concurrent):
    """Inputs: a changed annotation or link. Output: no stale cleanup is applied."""
    snapshot = service.collect_annotation_ids(graph, graph.image, "all")
    if concurrent == "edit":
        graph.maps[7] = (2, MAP_NS, [("field", "updated")])
    else:
        graph.links[32] = graph.links.pop(31)
    result = service.delete_existing_annotations(
        graph, graph, graph.image, [], "all", target_ids=snapshot
    )
    assert result == (0, 0, 1)
    assert not graph.deletes


@pytest.mark.parametrize(
    "change", ["none", "version", "namespace", "value", "duplicate"]
)
def test_nullable_version_tracks_map_contents_without_exposing_them(graph, change):
    """Inputs: unversioned OMERO maps. Output: retain changed content, not row ordering."""
    pairs = [("a", "fixture-private"), ("b", None), ("a", "first")]
    graph.maps[7] = (None, MAP_NS, pairs)
    snapshot = service.collect_annotation_ids(graph, graph.image, "all")
    assert snapshot[31].version is None
    assert "fixture-private" not in repr(snapshot)
    updated = list(reversed(pairs))
    if change == "value":
        updated[-1] = ("a", "changed")
    elif change == "duplicate":
        updated[0] = updated[-1]
    graph.maps[7] = (
        0 if change == "version" else None,
        "other" if change == "namespace" else MAP_NS,
        updated,
    )

    result = service.delete_existing_annotations(
        graph, graph, graph.image, [], "all", target_ids=snapshot
    )

    if change == "none":
        assert result == (1, 3, 1)
        assert not graph.links
    else:
        assert result == (0, 0, 1)
        assert not graph.deletes


def test_concurrent_new_map_is_not_removed(graph):
    """Inputs: replacement and another writer. Output: only pre-save links removed."""
    snapshot = service.collect_annotation_ids(graph, graph.image, "all")
    graph.links.update({32: (41, 8), 33: (42, 7)})
    graph.maps[8] = (1, MAP_NS, [("field", "new")])
    assert service.delete_existing_annotations(
        graph, graph, graph.image, [], "all", target_ids=snapshot
    ) == (1, 1, 1)
    assert graph.deletes == [("ImageAnnotationLink", [31])]
    assert graph.links == {32: (41, 8), 33: (42, 7)}


@pytest.mark.parametrize("column", [0, 1])
def test_incomplete_link_identity_cannot_authorize_removal(graph, column):
    """Inputs: a missing link or annotation ID. Output: fail before selecting any deletion."""
    row = [
        Mock(getValue=Mock(return_value=value))
        for value in (31, 7, None, MAP_NS, "field", "original")
    ]
    row[column] = None
    graph.projection = Mock(return_value=[row])
    with pytest.raises(ValueError, match="missing an identifier"):
        service.collect_annotation_ids(graph, graph.image, "all")
    assert not graph.deletes


@pytest.mark.parametrize("failure", [1, 2])
def test_query_failure_is_not_an_empty_snapshot_or_confirmed_removal(graph, failure):
    """Inputs: an interrupted read. Output: callers cannot report complete success."""
    graph.fail_at = failure
    with pytest.raises(OSError):
        service.delete_existing_annotations(graph, graph, graph.image, [], "all")
    assert len(graph.deletes) == failure - 1
    assert graph.datasets == {11: 7}


def test_plugin_filters_namespace_and_hash_in_one_snapshot(graph):
    """Inputs: marked, blank, duplicate and foreign maps. Output: one valid map removed."""
    data = {"key": "1"}
    items = list(data.items()) + [(HASH_KEY, service.compute_plugin_hash(data))]
    graph.maps.update(
        {
            8: (1, MAP_NS, items),
            9: (1, "other", items),
            10: (1, MAP_NS, []),
            11: (1, MAP_NS, [("key", "0"), *items]),
            12: (1, MAP_NS, [(HASH_KEY, "different")]),
        }
    )
    for aid in graph.maps:
        graph.links[aid + 24] = (41, aid)
    result = service.delete_existing_annotations(
        graph, graph, graph.image, [], "plugin"
    )
    assert result == (1, 2, 1)
    assert graph.deletes == [("ImageAnnotationLink", [32])]
    assert graph.reads == 2


def test_plugin_discovery_reuses_scoped_projection(graph):
    """Inputs: multiple links, mixed ownership. Output: unique IDs from one read."""
    values = {"Well": "B04"}
    pairs = [*values.items(), (HASH_KEY, service.compute_plugin_hash(values))]
    graph.maps.update(
        {
            8: (1, MAP_NS, pairs),
            9: (1, "other", pairs),
            10: (1, MAP_NS, [pairs[0], *pairs]),
            11: (1, MAP_NS, list(reversed(pairs))),
        }
    )
    graph.links.update(
        {32: (41, 11), 33: (41, 8), 34: (41, 8), 35: (41, 9), 36: (41, 10)}
    )
    assert service.find_plugin_annotation_ids(graph, 41) == [8, 11]
    assert graph.reads == 1
    assert service.find_plugin_annotation_ids(graph, 41, allow_legacy=True) == [
        7,
        8,
        11,
    ]
    assert graph.reads == 2
    assert not graph.deletes


def test_loaded_and_projected_annotations_agree_on_ambiguous_values(graph):
    """Inputs: edited maps. Output: only intact plugin fields are recognized."""
    fields = {"Well": "A02"}
    marker = (HASH_KEY, service.compute_plugin_hash(fields))
    pairs = [*fields.items(), marker]

    def recognized(entries, namespace=MAP_NS):
        """Inputs: named values and namespace. Output: plugin recognition."""
        ann = SimpleNamespace(getMapValue=lambda: entries, getNs=lambda: namespace)
        return service.is_plugin_annotation(ann)

    assert recognized(list(reversed(pairs)))
    assert not recognized([pairs[0], *pairs])
    assert not recognized([marker, *pairs])
    assert not recognized(pairs, "other")
    assert not recognized([pairs[0], (HASH_KEY, marker[1] + "\N{MICRO SIGN}")])


def test_map_inventory_includes_empty_maps_and_counts_each_map_once(graph):
    """Inputs: repeated links and an empty map. Output: complete image-local IDs."""
    graph.maps[8] = (1, MAP_NS, [])
    graph.maps[9] = (1, MAP_NS, [("field", "elsewhere")])
    graph.links.update({32: (41, 8), 33: (41, 7), 34: (42, 9)})
    assert sorted(service.find_map_annotation_ids(graph, 41)) == [7, 8]
    assert graph.reads == 1
    assert not graph.deletes


def test_legacy_link_reader_honors_image_scope(graph):
    """Inputs: one map on two images. Output: only the requested parent's links."""
    graph.links[32] = (42, 7)
    assert core.find_annotation_link_ids(graph, 7) == [31, 32]
    assert core.find_annotation_link_ids(graph, 7, image_id=41) == [31]
    assert core.find_annotation_link_ids(graph, 7, image_id=43) == []
    assert not graph.deletes


def test_legacy_ids_cannot_select_another_parent(graph):
    """Inputs: mixed parent IDs. Output: the image scope wins over an explicit list."""
    graph.links[32] = (42, 7)
    assert core.delete_existing_annotations(
        graph, 41, annotation_ids=[7], link_ids=[31, 32]
    ) == (1, 1, 1)
    assert graph.deletes == [("ImageAnnotationLink", [31])]
    assert graph.links == {32: (42, 7)}
    assert graph.datasets == {11: 7}


def test_confirmed_partial_batch_counts_only_complete_maps(graph):
    """Inputs: multiple links per map and a partial result. Output: precise counts."""
    graph.maps[8] = (0, None, [])
    graph.links.update({32: (41, 8), 33: (41, 7)})
    graph.ignore = {33}
    assert service.delete_existing_annotations(
        graph, graph, graph.image, [], "all"
    ) == (1, 0, 2)
    assert graph.deletes == [("ImageAnnotationLink", [31, 32, 33])]
    assert graph.links == {33: (41, 7)}
