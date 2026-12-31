from __future__ import annotations

import builtins
import importlib.util
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from omeroweb_omp_plugin.constants import HASH_KEY, MAP_NS
from omeroweb_omp_plugin.services import rate_limit
from omeroweb_omp_plugin.services.omero import annotation_service


def test_missing_optional_dummy_cache_type_keeps_configured_cache(monkeypatch):
    """Inputs: unavailable dummy-backend type. Output: configured cache is still used, not cleared."""
    original_import = builtins.__import__

    def import_without_dummy(name, *args, **kwargs):
        """Inputs: import request. Output: only the optional dummy type is unavailable."""
        if name == "django.core.cache.backends.dummy":
            raise ImportError("dummy backend unavailable")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", import_without_dummy)
    spec = importlib.util.spec_from_file_location(
        "omeroweb_omp_plugin.services.rate_limit_without_dummy", rate_limit.__file__
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.DummyCache is None
    assert not module._is_dummy_cache()
    module.cache = SimpleNamespace(get=lambda key: {"existing": 7}[key])
    assert module._cache_get("existing") == 7


@pytest.mark.parametrize(
    ("responses", "delete_failure", "confirmed"),
    [
        ([], True, False),
        (OSError("verification failed"), False, False),
        ([31], False, False),
        ([31, 32], False, False),
        ([32], False, True),
        ([], False, True),
    ],
)
def test_annotation_cleanup_never_claims_unverified_deletions(
    monkeypatch, responses, delete_failure, confirmed
):
    """Inputs: server failure, stale or new links. Output: confirmed links only."""
    monkeypatch.setattr(annotation_service, "ParametersI", _Params)
    monkeypatch.setattr(annotation_service, "rlong", int)
    monkeypatch.setattr(annotation_service, "get_id", lambda obj: obj.id)
    snapshot = [
        [_Value(v) for v in (31, 17, 0, "test", name, value)]
        for name, value in (("a", "1"), ("b", "2"))
    ]
    reply = (
        responses
        if isinstance(responses, Exception)
        else [[_Value(lid)] for lid in responses]
    )
    projection = Mock(side_effect=[snapshot, reply])
    delete = Mock(side_effect=OSError("OMERO failure") if delete_failure else None)
    conn = SimpleNamespace(
        getQueryService=lambda: SimpleNamespace(projection=projection),
        deleteObjects=delete,
    )
    args = (conn, None, SimpleNamespace(id=41), [], "all")
    if delete_failure or isinstance(responses, Exception):
        with pytest.raises(OSError):
            annotation_service.delete_existing_annotations(*args, target_ids={17})
    else:
        result = annotation_service.delete_existing_annotations(*args, target_ids={17})
        assert result == ((1, 2, 1) if confirmed else (0, 0, 1))
    delete.assert_called_once_with("ImageAnnotationLink", [31], wait=True)
    for call in projection.call_args_list:
        assert "l.parent.id = :iid" in call.args[0]
        assert call.args[1].values == {"iid": 41}


def test_missing_ownership_secret_fails_closed(monkeypatch):
    """Inputs: absent private secrets. Output: rejection instead of a forgeable public digest."""
    monkeypatch.setattr(annotation_service, "get_hash_secret", lambda: "")
    monkeypatch.setattr(annotation_service.settings, "SECRET_KEY", "")
    with pytest.raises(RuntimeError, match="Missing non-empty"):
        annotation_service._effective_hash_secret()


def test_unconfigured_settings_cannot_supply_an_ownership_secret(monkeypatch):
    """Inputs: settings without SECRET_KEY. Output: explicit failure, never unsigned hashing."""
    monkeypatch.setattr(annotation_service, "get_hash_secret", lambda: None)
    monkeypatch.setattr(annotation_service, "settings", SimpleNamespace())
    with pytest.raises(RuntimeError, match="Missing non-empty"):
        annotation_service._effective_hash_secret()


def test_replacement_snapshot_rejects_unknown_modes_before_reading_metadata():
    """Inputs: invalid replacement mode. Output: rejects it without touching an image."""
    with pytest.raises(ValueError, match="Unsupported annotation replacement mode"):
        annotation_service.collect_annotation_ids(None, None, "unrecognized")


class _Value:
    """Test double for value behavior in this module."""

    def __init__(self, value):
        """Create `_Value` with `value`.

        Inputs: `value`. Output: None.
        """
        self.val = value

    def getValue(self):
        """Return `_Value`'s fake OMERO value.

        Inputs: none. Output: `self.val`.
        """
        return self.val


class _BadValue:
    """Test double for bad value behavior in this module."""

    def __init__(self, value):
        """Create `_BadValue` with `value`.

        Inputs: `value`. Output: None.
        """
        self.val = value

    @staticmethod
    def getValue():
        """Return `_BadValue`'s fake OMERO value.

        Inputs: caller provides no extra arguments. Output: returns the fake value described above.
        """
        raise RuntimeError("bad wrapped value")


class _Params:
    """Test double for params behavior in this module."""

    def __init__(self):
        """Create `_Params` with its default state.

        Inputs: constructor receives no public arguments. Output: initializes fake state.
        """
        self.values = {}

    def add(self, key, value):
        """Add the add for `_Params`.

        Inputs: `key` lookup key, `value` input value. Output: None.
        """
        self.values[key] = value


def test_annotation_service_covers_wrapped_values_and_query_failures(monkeypatch):
    """Verify annotation service covers wrapped values and query failures.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in annotation service covers wrapped values and query failures.
    AssertionError, RuntimeError when validation or the called operation fails.
    """
    monkeypatch.setattr(
        annotation_service,
        "get_optional_env",
        lambda name, env_file=None: "shared-hash-value",
    )
    assert annotation_service.get_hash_secret() == "shared-hash-value"

    monkeypatch.setattr(annotation_service, "ParametersI", _Params)
    monkeypatch.setattr(annotation_service, "rlong", lambda value: value)
    monkeypatch.setattr(annotation_service, "rstring", lambda value: value)
    monkeypatch.setattr(annotation_service, "get_hash_secret", lambda: "")

    mapping = {"alpha": "1"}
    mapping[HASH_KEY] = annotation_service.compute_plugin_hash(mapping)

    class _NamedValue:
        """Test double for named value behavior in this module."""

        def __init__(self, name, value):
            """Create `_NamedValue` with `name` and `value`.

            Inputs: `name`, `value`. Output: None.
            """
            self.name = name
            self.value = value

    wrapped_ann = SimpleNamespace(
        getMapValue=lambda: [
            _NamedValue(_BadValue("alpha"), _BadValue("1")),
            _NamedValue(_BadValue(HASH_KEY), _BadValue(mapping[HASH_KEY])),
        ]
    )
    assert annotation_service.is_plugin_annotation(wrapped_ann) is True

    class _LookupFailureQS:
        """Test double for lookup failure qs behavior in this module."""

        @staticmethod
        def projection(hql, params, service_opts=None):
            """Record the projection call on `_LookupFailureQS` for later assertions.

            Inputs: `hql`, `params` SQL parameters, `service_opts`. Output: None.
            Raises: RuntimeError when validation or the called operation fails.
            """
            raise RuntimeError("query failed")

    qs_backed_ann = SimpleNamespace(
        getMapValue=lambda: [],
        getId=lambda: (_ for _ in ()).throw(RuntimeError("missing id wrapper")),
        id=5,
    )
    assert (
        annotation_service.is_plugin_annotation(
            qs_backed_ann,
            qs=_LookupFailureQS(),
        )
        is False
    )

    class _UnreadableMapValue:
        """Test double for unreadable map value behavior in this module."""

        @staticmethod
        def getValue():
            """Return `_UnreadableMapValue`'s fake OMERO value.

            Inputs: caller provides no extra arguments. Output: returns the fake value described above.
            """
            raise RuntimeError("map wrapper unavailable")

        def __iter__(self):
            """Return an iterator for the instance.

            Inputs: caller provides no extra arguments. Output: returns the fake value described above.
            """
            raise RuntimeError("cannot iterate wrapped values")

    unreadable_ann = SimpleNamespace(getMapValue=_UnreadableMapValue)
    assert annotation_service.is_plugin_annotation(unreadable_ann) is False

    class _QueryService:
        """Test double for query service behavior in this module."""

        @staticmethod
        def projection(hql, params, service_opts=None):
            """Return the projection for `_QueryService`.

            Inputs: `hql`, `params` SQL parameters, `service_opts`. Output: `list`.
            Raises: AssertionError, RuntimeError when validation or external operations
            fail.
            """
            assert params.values == {"iid": 7, "ns": MAP_NS}
            assert "a.version" in hql and "a.ns = :ns" in hql
            return [
                tuple(_Value(v) for v in (13, 1, 0, MAP_NS, name, value))
                for name, value in mapping.items()
            ]

    conn = SimpleNamespace(SERVICE_OPTS=object(), getQueryService=_QueryService)
    assert annotation_service.find_plugin_annotation_ids(
        conn,
        7,
        allow_legacy=False,
    ) == [1]

    broken_conn = SimpleNamespace(
        SERVICE_OPTS=object(),
        getQueryService=lambda: (_ for _ in ()).throw(RuntimeError("qs boom")),
    )
    assert annotation_service.find_plugin_annotation_ids(broken_conn, 7) == []

    raising_query_service = SimpleNamespace(
        projection=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    conn_with_raising_qs = SimpleNamespace(
        SERVICE_OPTS=object(),
        getQueryService=lambda: raising_query_service,
    )
    assert annotation_service.find_annotation_link_ids(conn_with_raising_qs, 9) == []
    assert annotation_service.find_map_annotation_ids(conn_with_raising_qs, 9) == []


@pytest.mark.parametrize(
    "bad_rows",
    [None, [[]], [[None] * 6], [[_BadValue(None)] * 6], [[_Value(2)]]],
)
def test_invalid_snapshot_stops_before_deletion(monkeypatch, bad_rows):
    """Inputs: missing, malformed or unreadable rows. Output: no write attempted."""
    monkeypatch.setattr(annotation_service, "ParametersI", _Params)
    monkeypatch.setattr(annotation_service, "rlong", int)
    monkeypatch.setattr(annotation_service, "get_id", lambda obj: obj.id)
    conn = Mock()
    conn.getQueryService.return_value.projection.return_value = bad_rows
    with pytest.raises((TypeError, ValueError, RuntimeError)):
        annotation_service.delete_existing_annotations(
            conn, None, SimpleNamespace(id=41), [], "all"
        )
    conn.deleteObjects.assert_not_called()


def test_annotation_cleanup_accepts_confirmed_link_delete_cascade(monkeypatch):
    """Inputs: a missing map after link deletion. Output: no second removal."""
    monkeypatch.setattr(annotation_service, "ParametersI", _Params)
    monkeypatch.setattr(annotation_service, "rlong", int)
    monkeypatch.setattr(annotation_service, "get_id", lambda obj: obj.id)
    conn = Mock()
    rows = [[_Value(31), _Value(17), _Value(1), None, None, None]]
    conn.getQueryService.return_value.projection.side_effect = [rows, []]
    result = annotation_service.delete_existing_annotations(
        conn, None, SimpleNamespace(id=41), [], "all", target_ids={17, 18}
    )
    assert result == (1, 0, 2)
    conn.deleteObjects.assert_called_once_with("ImageAnnotationLink", [31], wait=True)
    conn.getObject.assert_not_called()


def test_rate_limit_covers_dummy_cache_cleanup_and_blocked_state(monkeypatch):
    """Check rate limit covers dummy cache cleanup and blocked state cleanup behavior.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in rate limit covers dummy cache cleanup and blocked state.
    AssertionError when validation or the called operation fails.
    """
    current_time = [100.0]
    monkeypatch.setattr(rate_limit.time, "time", lambda: current_time[0])

    cache = rate_limit.InMemoryCache()
    cache._cleanup_interval = 10
    cache.set("expired", "value", timeout=1)
    current_time[0] = 120.0
    assert cache.get("missing") is None
    assert "expired" not in cache._store

    class _DummyCache:
        """Test double for dummy cache."""

        def __init__(self):
            """Create `_DummyCache` with its default state.

            Inputs: constructor receives no public arguments. Output: initializes fake state.
            """
            self.deleted = []

        @staticmethod
        def get(key):
            """Return the requested value.

            Inputs: `key`. Output: dict.
            """
            return {"actions": "bad", "blocked_until": "bad"}

        @staticmethod
        def set(key, value, timeout=None):
            """Store the provided value.

            Inputs: `key` lookup key, `value` input value, `timeout` timeout seconds.
            Output: None. Raises: AssertionError when validation or external operations
            fail.
            """
            raise AssertionError(
                "django dummy cache backend should not be used directly"
            )

        def delete(self, key):
            """Delete the delete for `_DummyCache`.

            Inputs: `key` lookup key. Output: None.
            """
            self.deleted.append(key)

    dummy_cache = _DummyCache()
    memory_calls = []
    monkeypatch.setattr(rate_limit, "DummyCache", _DummyCache)
    monkeypatch.setattr(rate_limit, "cache", dummy_cache)
    monkeypatch.setattr(rate_limit._memory_cache, "get", lambda key: {"memory": key})
    monkeypatch.setattr(
        rate_limit._memory_cache,
        "set",
        lambda key, value, timeout=None: (
            memory_calls.append((key, value, timeout)) or True
        ),
    )
    monkeypatch.setattr(
        rate_limit._memory_cache,
        "delete",
        lambda key: memory_calls.append(("delete", key)) or True,
    )

    assert rate_limit._is_dummy_cache() is True
    assert rate_limit._cache_get("alpha") == {"memory": "alpha"}
    assert rate_limit._cache_set("alpha", {"value": 1}, timeout=5) is True
    assert rate_limit._cache_delete("alpha") is True
    assert memory_calls == [
        ("alpha", {"value": 1}, 5),
        ("delete", "alpha"),
    ]

    state = {}

    def _cache_get(_key):
        """Cache the get.

        Inputs: `_key`. Output: `dict`.
        """
        return {"actions": "bad", "blocked_until": 150.0}

    def _cache_set(key, value, timeout):
        """Cache the set.

        Inputs: `key` lookup key, `value` input value, `timeout` timeout seconds.
        Output: `bool`.
        """
        state["value"] = value
        state["timeout"] = timeout
        return True

    monkeypatch.setattr(rate_limit, "_cache_get", _cache_get)
    monkeypatch.setattr(rate_limit, "_cache_set", _cache_set)
    request = SimpleNamespace(
        META={"REMOTE_ADDR": ""},
        user=SimpleNamespace(is_authenticated=False),
    )

    blocked, remaining = rate_limit.check_major_action_rate_limit(request)
    assert blocked is False
    assert remaining == 30.0
    assert state["value"] == {"actions": [], "blocked_until": 150.0}
    assert state["timeout"] == rate_limit._cache_timeout_seconds()


def test_rate_limit_non_dummy_cache_and_delete_miss_paths(monkeypatch):
    """Check rate limit non dummy cache and delete miss paths cleanup behavior.

    Inputs: pytest provides `monkeypatch`. Output: fails on regressions in rate limit non dummy cache and delete miss paths.
    """
    current_time = [10.0]
    monkeypatch.setattr(rate_limit.time, "time", lambda: current_time[0])

    cache = rate_limit.InMemoryCache()
    deleted = cache.delete("missing")
    assert deleted is False

    backend_calls = []

    class _CacheBackend:
        """Test double for cache backend behavior in this module."""

        @staticmethod
        def get(key):
            """Return the requested value.

            Inputs: `key`. Output: dict.
            """
            backend_calls.append(("get", key))
            return {"cached": key}

        @staticmethod
        def set(key, value, timeout=None):
            """Store the provided value.

            Inputs: `key`, `value`, `timeout`. Output: None.
            """
            backend_calls.append(("set", key, value, timeout))

        @staticmethod
        def delete(key):
            """Delete the delete for `_CacheBackend`.

            Inputs: `key` lookup key. Output: None.
            """
            backend_calls.append(("delete", key))

    monkeypatch.setattr(rate_limit, "DummyCache", type("_OtherDummyCache", (), {}))
    monkeypatch.setattr(rate_limit, "cache", _CacheBackend())

    assert rate_limit._is_dummy_cache() is False
    assert rate_limit._cache_get("beta") == {"cached": "beta"}
    assert rate_limit._cache_set("beta", {"value": 2}, timeout=7) is True
    assert rate_limit._cache_delete("beta") is True

    monkeypatch.setattr(
        rate_limit,
        "_cache_get",
        lambda _key: {"actions": [], "blocked_until": "bad"},
    )
    monkeypatch.setattr(rate_limit, "_cache_set", lambda *args, **kwargs: True)
    request = SimpleNamespace(
        META={"REMOTE_ADDR": "127.0.0.1"},
        user=SimpleNamespace(is_authenticated=False),
    )
    allowed, remaining = rate_limit.check_major_action_rate_limit(request)
    assert allowed is True
    assert remaining is None

    assert backend_calls == [
        ("get", "beta"),
        ("set", "beta", {"value": 2}, 7),
        ("delete", "beta"),
    ]
