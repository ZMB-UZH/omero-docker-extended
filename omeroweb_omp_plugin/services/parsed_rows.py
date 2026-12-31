"""Bind reviewed filename values to their source images across requests."""

# The browser transfers a single, editable preview; never infer values for
# images outside it. Larger selections are reported explicitly to the user.
AI_PREVIEW_LIMIT = 200
MAX_FIELDS = 15


class InvalidPreview(ValueError):
    """The image selection or the reviewed metadata changed."""


def _column_indices(indices, count, *, allow_manual=False):
    """Inputs: preview slots. Output: unique indices; None denotes a manual value."""
    if not isinstance(indices, list) or len(indices) != count:
        raise InvalidPreview
    seen = set()
    for i in indices:
        if i is None and allow_manual:
            continue
        if type(i) is not int or not 0 <= i < MAX_FIELDS or i in seen:
            raise InvalidPreview
        seen.add(i)
    return indices


def index_rows(rows, *, variable_names=None):
    """Use JSON-stable keys so the mapping survives a job-file round trip.

    Inputs: browser rows and optional final headings. Output: validated rows keyed by image ID.
    """
    if not isinstance(rows, list) or not 1 <= len(rows) <= AI_PREVIEW_LIMIT:
        raise InvalidPreview
    by_id = {}
    for row in rows:
        if not isinstance(row, dict):
            raise InvalidPreview
        image_id = row.get("img_id")
        name = row.get("filename")
        values = row.get("values")
        if (
            type(image_id) is not int
            or not 0 < image_id < 2**53
            or str(image_id) in by_id
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(values, list)
            or not 1 <= len(values) <= MAX_FIELDS
            or any(
                not isinstance(value, str)
                or not value.strip()
                or any(c in value for c in "\x00\r\n")
                for value in values
            )
        ):
            raise InvalidPreview
        fields = row.get("fields")
        if fields is None:
            fields = [""] * len(values)
        if (
            not isinstance(fields, list)
            or len(fields) != len(values)
            or any(
                not isinstance(field, str)
                or len(field) > 80
                or any(c in field for c in "\x00\r\n")
                for field in fields
            )
        ):
            raise InvalidPreview
        item = {"filename": name, "values": values, "fields": fields}
        if "source_columns" in row:
            item["source_columns"] = _column_indices(
                row["source_columns"], len(values), allow_manual=True
            )
        if variable_names is not None:
            positions = _column_indices(
                row.get("positions", list(range(len(values)))), len(values)
            )
            if not isinstance(variable_names, list) or any(
                i >= len(variable_names)
                or not isinstance(variable_names[i], str)
                or not variable_names[i].strip()
                for i in positions
            ):
                raise InvalidPreview
            item["positions"] = positions
        by_id[str(image_id)] = item
    return by_id


def reviewed_values(by_id, image_id, filename):
    """Refuse to silently reparse or annotate a renamed image.

    Inputs: selection, ID and current name. Output: reviewed values unless the image changed.
    """
    row = by_id.get(str(image_id))
    if not row or row["filename"] != filename:
        raise InvalidPreview
    return row["values"]


def align_columns(by_id):
    """Match labeled fields by meaning, not by their position in the first filename.

    Inputs: indexed preview rows. Output: ordered headings and each row's sparse positions.
    """
    headings: list[str] = []
    slots: dict[tuple[int | str | None, int], int] = {}
    positions: dict[str, list[int]] = {}
    for image_id, row in by_id.items():
        seen: dict[int | str | None, int] = {}
        row_slots = []
        fields = row["fields"]
        sources = row.get("source_columns", range(len(fields)))
        for source, label in zip(sources, fields, strict=True):
            title = label.strip()
            # Dropping a value must not renumber later columns. Manual additions
            # share their own sequence, independent of the source filename.
            key = title.casefold() if title else source
            occurrence = seen.get(key, 0)
            seen[key] = occurrence + 1
            if (key, occurrence) not in slots:
                slots[key, occurrence] = len(headings)
                headings.append(title)
            row_slots.append(slots[key, occurrence])
        positions[image_id] = row_slots
    return headings, positions
