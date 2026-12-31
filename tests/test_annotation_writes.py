"""Exercise the server's first-annotation conflict without masking other failures."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock, call, sentinel

import pytest

from omero_plugin_common.annotation_writes import save_namespaced_object


class NamespaceRejected(Exception):
    """Stand in for the exception exported by the generated OMERO bindings."""


COLLISION = (
    "could not execute statement; constraint [namespace_name]; nested exception "
    "is org.hibernate.exception.ConstraintViolationException"
)


@pytest.fixture
def conflict(monkeypatch):
    """Inputs: stub bindings. Output: a confirmed namespace constraint rejection."""
    monkeypatch.setitem(
        sys.modules, "omero", SimpleNamespace(ValidationException=NamespaceRejected)
    )
    exc = NamespaceRejected()
    exc.message = COLLISION
    return exc


def test_replay_one_rolled_back_namespace_insert(conflict):
    """Inputs: rejected then committed save. Output: return only the confirmed result."""
    update = Mock()
    update.saveAndReturnObject.side_effect = [conflict, sentinel.saved]
    assert save_namespaced_object(update, sentinel.link) is sentinel.saved
    assert update.saveAndReturnObject.call_args_list == [call(sentinel.link)] * 2


def test_no_further_replay_after_second_rejection(conflict):
    """Inputs: persistent constraint failure. Output: propagate after one retry."""
    update = Mock()
    update.saveAndReturnObject.side_effect = conflict
    with pytest.raises(NamespaceRejected) as caught:
        save_namespaced_object(update, sentinel.annotation)
    assert caught.value is conflict
    assert update.saveAndReturnObject.call_count == 2


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        (TimeoutError, None),
        (ConnectionError, COLLISION),
        (
            NamespaceRejected,
            COLLISION.replace("namespace_name", "namespace_name_extra"),
        ),
        (NamespaceRejected, COLLISION.replace("namespace_name", "image_pkey")),
        (NamespaceRejected, "constraint [namespace_name]"),
        (NamespaceRejected, b"namespace_name"),
    ],
)
def test_unknown_commit_or_other_error_is_not_replayed(conflict, kind, message):
    """Inputs: ambiguous outcome or unrelated rejection. Output: propagate unmodified."""
    update = Mock()
    error = kind()
    error.message = message
    update.saveAndReturnObject.side_effect = error
    with pytest.raises(kind) as caught:
        save_namespaced_object(update, sentinel.annotation)
    assert caught.value is error
    update.saveAndReturnObject.assert_called_once_with(sentinel.annotation)
