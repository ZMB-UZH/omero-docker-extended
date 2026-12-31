"""OMERO annotation services for managing MapAnnotations."""

import json
import logging
import hashlib
import hmac
from collections import Counter
from dataclasses import dataclass, field

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from omero_plugin_common.env_utils import ENV_FILE_OMEROWEB, get_optional_env
from omero.rtypes import rstring, rlong
from omero.sys import ParametersI

from ...constants import (
    MAP_NS,
    HASH_KEY,
    HASH_PREFIX,
    PLUGIN_ID,
    HASH_HMAC_KEY_ENV,
)
from ...utils.omero_helpers import get_id

logger = logging.getLogger(__name__)


def get_hash_secret():
    """Return secret used to compute/verify plugin hash marker.

    Inputs: none. Output: secret from env or Django settings.
    """
    return get_optional_env(HASH_HMAC_KEY_ENV, env_file=ENV_FILE_OMEROWEB) or str(
        getattr(settings, "SECRET_KEY", "") or ""
    )


def _effective_hash_secret():
    """Return the non-empty secret used for ownership-marker HMAC.

    Inputs: none. Output: secret string. Raises RuntimeError if no private secret exists.
    """
    missing_secret = (
        f"Missing non-empty {HASH_HMAC_KEY_ENV} or Django SECRET_KEY for "
        "OMP annotation ownership hashing."
    )
    try:
        secret = str(get_hash_secret() or getattr(settings, "SECRET_KEY", "") or "")
    except ImproperlyConfigured as exc:
        # Django rejects an empty SECRET_KEY before returning its value.
        raise RuntimeError(missing_secret) from exc
    if secret:
        return secret
    raise RuntimeError(missing_secret)


def canonicalize_mapping(mapping):
    """Return deterministic JSON payload for hashing.

    Inputs: `mapping`. Output: `json.dumps` result.

    HASH_KEY itself is excluded to avoid recursion.
    """
    data = {}
    for k, v in (mapping or {}).items():
        if k == HASH_KEY:
            continue
        data[str(k)] = "" if v is None else str(v)

    payload = {
        "plugin": PLUGIN_ID,
        "version": "1",
        "data": data,
    }

    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


def compute_plugin_hash(mapping):
    """Compute the value stored under HASH_KEY.

    Inputs: `mapping`. Output: `f'{HASH_PREFIX}{digest}'`.
    """
    payload = canonicalize_mapping(mapping)
    secret = _effective_hash_secret()
    digest = hmac.new(
        secret.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    return f"{HASH_PREFIX}{digest}"


def is_plugin_annotation(map_ann_obj, qs=None, service_opts=None):
    """Return True if MapAnnotation was created by this plugin.

    Inputs: `map_ann_obj`, `qs`, `service_opts`. Output: `compare_digest` result.
    """

    def _unwrap(val):
        """Return the unwrap.

        Inputs: `val`. Output: `val`.
        """
        if callable(getattr(val, "getValue", None)):
            try:
                return val.getValue()
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in annotation_service.py",
                    exc_info=exc,
                )
        # Some OMERO rtypes expose `.val` instead of `.getValue()`
        val = getattr(val, "val", val)
        return val

    def _extract_pair(nv):
        """Return (name, value) tuple from a NamedValue or (name, value) pair.

        Inputs: `nv`. Output: tuple or None.
        """
        # NamedValue-like object
        name = getattr(nv, "name", None)
        if name is None and callable(getattr(nv, "getName", None)):
            try:
                name = nv.getName()
            except Exception:
                name = None
        name = _unwrap(name)

        value = getattr(nv, "value", None)
        if value is None and callable(getattr(nv, "getValue", None)):
            try:
                value = nv.getValue()
            except Exception:
                value = None
        value = _unwrap(value)

        # Tuple/list fallback
        if name is None and isinstance(nv, (list, tuple)) and len(nv) == 2:
            name, value = nv
            name = _unwrap(name)
            value = _unwrap(value)

        if name is None:
            return None

        return str(name), "" if value is None else str(value)

    def _load_pairs_from_qs(aid):
        """Load the pairs from qs.

        Inputs: `aid`. Output: `list`.
        """
        if qs is None or aid is None:
            return []

        try:
            params = ParametersI()
            params.add("aid", rlong(int(aid)))
            hql_kv = (
                "select mv.name, mv.value "
                "from MapAnnotation a "
                "join a.mapValue mv "
                "where a.id = :aid"
            )
            rows = qs.projection(hql_kv, params, service_opts) or []
            return [tuple(rr[:2]) for rr in rows if rr]
        except Exception:
            return []

    pairs = []

    try:
        mv = map_ann_obj.getMapValue() or []
        if hasattr(mv, "getValue"):
            try:
                mv = mv.getValue()
            except Exception as exc:
                logger.debug(
                    "Suppressed non-fatal exception in annotation_service.py",
                    exc_info=exc,
                )

        if not mv:
            aid = None
            try:
                gid = map_ann_obj.getId()
                aid = gid.getValue() if hasattr(gid, "getValue") else gid
            except Exception:
                aid = getattr(map_ann_obj, "id", None)

            mv = _load_pairs_from_qs(aid)

        for nv in mv:
            pair = _extract_pair(nv)
            if pair:
                pairs.append(pair)
        # Some older wrappers expose only the values, not the namespace.
        get_ns = getattr(map_ann_obj, "getNs", None)
        namespace = _unwrap(get_ns()) if callable(get_ns) else MAP_NS
    except Exception:
        return False

    return _matches_plugin(namespace, pairs, allow_legacy=False)


def find_plugin_annotation_ids(conn, image_id, allow_legacy=False):
    """Return unique plugin-owned IDs for a partial-write diagnostic.

    Inputs: gateway, image ID, legacy opt-in. Output: confirmed IDs, or an
    empty list if unavailable. Writes use the strict snapshot directly.
    """
    try:
        iid = int(image_id)
    except (TypeError, ValueError, OverflowError):
        return []
    try:
        matches = _image_maps(conn, iid, "plugin", allow_legacy=allow_legacy)
    except Exception as exc:
        logger.warning(
            "Cannot list remaining annotations for image %s: %s",
            iid,
            type(exc).__name__,
        )
        return []
    return sorted({entry.annotation_id for entry in matches.values()})


def find_annotation_link_ids(conn, annotation_id, image_id=None):
    """Return ImageAnnotationLink IDs for an annotation and optional image.

    Inputs: `conn` OMERO gateway connection, `annotation_id`, optional `image_id`.
    Output: ID value list.
    """
    try:
        aid = int(annotation_id)
    except Exception:
        return []
    try:
        iid = None if image_id is None else int(image_id)
    except Exception:
        return []

    try:
        qs = conn.getQueryService()
        service_opts = getattr(conn, "SERVICE_OPTS", None)

        params = ParametersI()
        params.add("aid", rlong(aid))
        if iid is not None:
            params.add("iid", rlong(iid))

        if iid is None:
            hql = "select l.id from ImageAnnotationLink l where l.child.id = :aid"
        else:
            hql = (
                "select l.id from ImageAnnotationLink l "
                "where l.child.id = :aid and l.parent.id = :iid"
            )

        rows = qs.projection(hql, params, service_opts) or []
        return [r[0].getValue() for r in rows if r and r[0]]
    except Exception as e:
        logger.exception("Error locating annotation links for %s: %s", annotation_id, e)
        return []


def find_map_annotation_ids(conn, image_id):
    """List linked map IDs without expanding or excluding empty field lists.

    Inputs: gateway and image ID. Output: unique map IDs, if available.
    """
    try:
        iid = int(image_id)
    except (TypeError, ValueError, OverflowError):
        return []

    try:
        qs = conn.getQueryService()
        service_opts = getattr(conn, "SERVICE_OPTS", None)

        params = ParametersI()
        params.add("iid", rlong(iid))

        hql_ids = (
            "select distinct a.id from ImageAnnotationLink l, MapAnnotation a "
            "where l.child.id = a.id and l.parent.id = :iid"
        )

        rows = qs.projection(hql_ids, params, service_opts) or []
        return [r[0].getValue() for r in rows if r and r[0]]
    except Exception as exc:
        logger.warning(
            "Cannot list map annotations for image %s: %s", iid, type(exc).__name__
        )
        return []


@dataclass(frozen=True, slots=True)
class _ImageMap:
    """An image link and its exact map state. Unversioned maps are valid in OMERO."""

    image_id: int
    annotation_id: int
    version: int | None
    pairs: int
    namespace: str | None = field(repr=False)
    contents: frozenset[tuple[tuple[str, str | None], int]] = field(repr=False)


def _matches_plugin(namespace, pairs, allow_legacy):
    """Inputs: map namespace and fields. Output: whether this plugin owns the map."""
    if namespace != MAP_NS:
        return False
    mapping = dict(pairs)
    # A dict would otherwise discard duplicate keys, including duplicate markers.
    if len(mapping) != len(pairs):
        return False
    marker = mapping.get(HASH_KEY)
    if not marker:
        return allow_legacy
    if not isinstance(marker, str) or not marker.startswith(HASH_PREFIX):
        return False
    return hmac.compare_digest(marker.encode(), compute_plugin_hash(mapping).encode())


def _image_maps(conn, image_id, mode, *, allow_legacy=False):
    """Load every candidate in one projection; a failed read must stop the write.

    Inputs: gateway, image ID and selection mode. Output: versioned maps keyed by link.
    """
    if mode == "keep":
        return {}
    if mode not in {"all", "plugin"}:
        raise ValueError("Unsupported annotation replacement mode.")
    iid = int(image_id)
    params = ParametersI()
    params.add("iid", rlong(iid))
    statement = (
        "select l.id, a.id, a.version, a.ns, mv.name, mv.value "
        "from ImageAnnotationLink l, MapAnnotation a left join a.mapValue mv "
        "where l.child.id = a.id and l.parent.id = :iid"
    )
    if mode == "plugin":
        statement += " and a.ns = :ns"
        params.add("ns", rstring(str(MAP_NS)))
    rows = conn.getQueryService().projection(
        statement,
        params,
        getattr(conn, "SERVICE_OPTS", None),
    )
    fields: dict[
        tuple[int, int, int | None, str | None], list[tuple[str, str | None]]
    ] = {}
    for row in rows:
        lid, aid, version, ns, key, value = (
            item.getValue() if item is not None else None for item in row
        )
        if lid is None or aid is None:
            raise ValueError("Annotation link response is missing an identifier.")
        pairs = fields.setdefault((lid, aid, version, ns), [])
        if key is not None:
            pairs.append((key, value))
    return {
        # The projection has no guaranteed row order. Keep duplicates but do not
        # put metadata values into diagnostic representations of the snapshot.
        int(lid): _ImageMap(
            iid,
            int(aid),
            int(version) if version is not None else None,
            len(pairs),
            ns,
            frozenset(Counter(pairs).items()),
        )
        for (lid, aid, version, ns), pairs in fields.items()
        if mode == "all" or _matches_plugin(ns, pairs, allow_legacy)
    }


def collect_annotation_ids(conn, img, mode):
    """Inputs: image and replacement mode. Output: exact pre-save link snapshot."""
    return _image_maps(conn, get_id(img), mode)


def _unlink_maps(conn, image_id, selected):
    """Let OMERO apply its orphan rules, including links on non-image parents.

    Inputs: scoped image links. Output: confirmed sets, pairs and link count.
    """
    if not selected:
        return 0, 0, 0
    # Delete2 checks every annotation parent. Deleting the annotation itself
    # after checking only image links could remove a dataset's metadata too.
    conn.deleteObjects("ImageAnnotationLink", sorted(selected), wait=True)
    params = ParametersI()
    params.add("iid", rlong(int(image_id)))
    rows = conn.getQueryService().projection(
        "select l.id from ImageAnnotationLink l where l.parent.id = :iid",
        params,
        getattr(conn, "SERVICE_OPTS", None),
    )
    remaining = {int(row[0].getValue()) for row in rows}
    pairs = {entry.annotation_id: entry.pairs for entry in selected.values()}
    for lid in remaining.intersection(selected):
        pairs.pop(selected[lid].annotation_id, None)
    return len(pairs), sum(pairs.values()), len(selected.keys() - remaining)


def delete_existing_annotations(
    conn, _update, img, var_names, mode, *, target_ids=None
):
    """Inputs: image and optional snapshot. Output: confirmed maps, pairs and targets."""
    _ = var_names
    if mode == "keep":
        return 0, 0, 0
    iid = get_id(img)
    current = _image_maps(conn, iid, mode)
    if target_ids is None:
        selected = current
        attempted = {entry.annotation_id for entry in current.values()}
    elif isinstance(target_ids, dict):
        attempted = {entry.annotation_id for entry in target_ids.values()}
        changed = {
            entry.annotation_id
            for lid, entry in target_ids.items()
            if current.get(lid) != entry
        }
        selected = {
            lid: entry
            for lid, entry in target_ids.items()
            if entry.annotation_id not in changed
        }
    else:
        # Older callers supplied annotation IDs instead of versioned snapshots.
        attempted = set(target_ids)
        selected = {
            lid: entry
            for lid, entry in current.items()
            if entry.annotation_id in attempted
        }
    deleted, pairs, _ = _unlink_maps(conn, iid, selected)
    return deleted, pairs, len(attempted)


def unlink_annotation_ids(conn, image_id, annotation_ids, link_ids, allow_legacy):
    """Inputs: legacy ID filters. Output: confirmed sets, links and requested sets."""
    mode = "plugin" if annotation_ids is None else "all"
    current = _image_maps(conn, image_id, mode, allow_legacy=allow_legacy)
    targets = (
        {entry.annotation_id for entry in current.values()}
        if annotation_ids is None
        else set(annotation_ids)
    )
    allowed = None if link_ids is None else set(link_ids)
    selected = {
        lid: entry
        for lid, entry in current.items()
        if entry.annotation_id in targets and (allowed is None or lid in allowed)
    }
    deleted, _, links = _unlink_maps(conn, image_id, selected)
    return deleted, links, len(targets)
