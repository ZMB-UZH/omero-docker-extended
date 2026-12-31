"""Resolve import destinations within one OMERO group, without guessing by name."""

import omero
from omero.model import DatasetI, ProjectDatasetLinkI, ProjectI
from omero.rtypes import rstring

_BATCH_SIZE = 256
_PROJECT_DATASETS = (
    "SELECT l.child.name, l.child.id FROM ProjectDatasetLink l "
    "WHERE l.parent.id=:id AND l.child.name IN (:names)"
)
_ROOT_DATASETS = (
    "SELECT d.name, d.id FROM Dataset d "
    "WHERE d.details.owner.id=:id AND d.name IN (:names) "
    "AND NOT EXISTS (SELECT l.id FROM ProjectDatasetLink l WHERE l.child.id=d.id)"
)


class AmbiguousDataset(ValueError):
    """More than one dataset has the requested name in the selected destination."""


def parse_project_id(value: object) -> int | None:
    """Inputs: form, JSON or persisted project ID. Output: positive OMERO ID or root."""
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if not value.isascii() or not value.isdecimal():
            raise ValueError("Invalid project ID")
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("Invalid project ID")
    return value


def existing_datasets(conn, names: list[str], project_id: int | None) -> dict[str, int]:
    """Inputs: scoped gateway, names and parent. Output: unique matching IDs by name."""
    scope = conn.getUserId() if project_id is None else project_id
    hql = _ROOT_DATASETS if project_id is None else _PROJECT_DATASETS
    if type(scope) is not int or scope < 0 or project_id == 0:
        raise ValueError("Invalid dataset scope")
    result: dict[str, int] = {}
    query = conn.getQueryService()
    for start in range(0, len(names), _BATCH_SIZE):
        batch = names[start : start + _BATCH_SIZE]
        params = omero.sys.ParametersI()
        params.addId(scope)
        params.add("names", omero.rtypes.rlist([rstring(name) for name in batch]))
        for label, identifier in query.projection(hql, params, conn.SERVICE_OPTS):
            name, dataset_id = label.val, identifier.val
            if name not in batch or type(dataset_id) is not int or dataset_id <= 0:
                raise ValueError("Invalid dataset query result")
            if result.setdefault(name, dataset_id) != dataset_id:
                raise AmbiguousDataset
    return result


def resolve_datasets(conn, names: list[str], project_id: int | None) -> dict[str, int]:
    """Inputs: scoped gateway, names and parent. Output: existing or newly saved IDs."""
    unique = list(dict.fromkeys(names))
    if not all(isinstance(name, str) and name.strip() for name in unique):
        raise ValueError("Invalid dataset name")
    resolved = existing_datasets(conn, unique, project_id)
    for name in unique:
        if name in resolved:
            continue
        dataset = DatasetI()
        dataset.setName(rstring(name))
        update = conn.getUpdateService()
        if project_id is None:
            saved = update.saveAndReturnObject(dataset, conn.SERVICE_OPTS)
        else:
            # One server transaction: a rejected link cannot leave an orphan.
            link = ProjectDatasetLinkI()
            link.setParent(ProjectI(project_id, False))
            link.setChild(dataset)
            saved = update.saveAndReturnObject(link, conn.SERVICE_OPTS).getChild()
        dataset_id = saved.getId().getValue()
        if type(dataset_id) is not int or dataset_id <= 0:
            raise ValueError("Invalid saved dataset ID")
        resolved[name] = dataset_id
    return resolved
