"""Filename parsing logic."""

import re
from functools import lru_cache

from ..filename_utils import DIGIT_BOUNDARY, SCIENTIFIC_HYPHEN, extract_base_name

_UNSAFE_SEPARATOR_REGEX_RE = re.compile(r"(\(\?(?!:)|\\[1-9]|\{\d|\*\+|\+\+)")


def _parse_separator_fragment(separator_fragment):
    """Parse and validate the separator fragment input.

    Inputs: `separator_fragment`. Output: `tuple`. Raises: ValueError when validation or
    external operations fail.
    """
    if separator_fragment == r"\s":
        return "", True
    if separator_fragment.startswith("\\"):
        if len(separator_fragment) != 2:
            raise ValueError("Invalid separator regex.")
        return separator_fragment[1], False
    if len(separator_fragment) != 1 or separator_fragment in "()[]{}?*+|.^$":
        raise ValueError("Invalid separator regex.")
    return separator_fragment, False


def _extract_separator_fragments(pattern):
    """Extract the separator fragments.

    Inputs: `pattern`. Output: `tuple`. Raises: ValueError for the exercised failure path.
    """
    if (
        not isinstance(pattern, str)
        or not pattern
        or len(pattern) > 128
        or _UNSAFE_SEPARATOR_REGEX_RE.search(pattern)
    ):
        raise ValueError("Invalid separator regex.")

    fragments = []
    match_whitespace = False
    length = len(pattern)
    index = 0

    while index < length:
        fragment_values = None
        char = pattern[index]

        if pattern.startswith("(?:", index):
            end = pattern.find(")", index + 3)
            if end == -1:
                raise ValueError("Invalid separator regex.")
            group_body = pattern[index + 3 : end]
            if not group_body:
                raise ValueError("Invalid separator regex.")
            fragment_values = []
            for group_fragment in group_body.split("|"):
                if not group_fragment:
                    raise ValueError("Invalid separator regex.")
                parsed_group_fragment, group_whitespace = _parse_separator_fragment(
                    group_fragment
                )
                if group_whitespace:
                    match_whitespace = True
                    continue
                fragment_values.append(parsed_group_fragment)
            index = end + 1
        elif char == "[":
            end = pattern.find("]", index + 1)
            if end == -1:
                raise ValueError("Invalid separator regex.")
            class_body = pattern[index + 1 : end]
            if not class_body or class_body.startswith("^"):
                raise ValueError("Invalid separator regex.")
            fragment_values = []
            class_index = 0
            while class_index < len(class_body):
                class_char = class_body[class_index]
                if class_char == "\\":
                    if class_index + 1 >= len(class_body):
                        raise ValueError("Invalid separator regex.")
                    escaped = class_body[class_index + 1]
                    if escaped == "s":
                        match_whitespace = True
                    else:
                        fragment_values.append(escaped)
                    class_index += 2
                    continue
                fragment_values.append(class_char)
                class_index += 1
            index = end + 1
        else:
            parsed_fragment, fragment_whitespace = _parse_separator_fragment(char)
            fragment_values = [] if fragment_whitespace else [parsed_fragment]
            match_whitespace = match_whitespace or fragment_whitespace
            index += 1

        if index < length and pattern[index] == "+":
            index += 1

        fragments.extend(fragment_values)

    normalized_fragments = []
    seen = set()
    for fragment in fragments:
        if not fragment or fragment in seen:
            continue
        seen.add(fragment)
        normalized_fragments.append(fragment)
    return tuple(normalized_fragments), match_whitespace


def _split_on_separator_fragments(value, fragments, match_whitespace):
    """Collapse adjacent separators, longest first, with no dynamic regex.

    Inputs: name, literal separators and whitespace mode. Output: nonempty parts.
    """
    singles = {token for token in fragments if len(token) == 1}
    ordered = sorted(
        (token for token in fragments if len(token) > 1), key=len, reverse=True
    )
    parts = []
    start = index = 0
    while index < len(value):
        size = 0
        for token in ordered:
            if value.startswith(token, index):
                size = len(token)
                break
        if not size and (
            value[index] in singles or (match_whitespace and value[index].isspace())
        ):
            size = 1
        if not size:
            index += 1
            continue
        if start < index:
            parts.append(value[start:index])
        index += size
        start = index
    if start < index:
        parts.append(value[start:])
    return parts


@lru_cache(maxsize=128)
def _separator_plan(pattern):
    """Recognize only the built-in presets and the existing literal grammar.

    Inputs: separator preset. Output: trusted split operations or no supported plan.
    """
    if pattern == DIGIT_BOUNDARY.pattern:
        return DIGIT_BOUNDARY, (), False, ()
    if (
        len(pattern) <= len(SCIENTIFIC_HYPHEN.pattern) + 128
        and pattern.startswith("(?:")
        and pattern.endswith(")+")
    ):
        prefix, scientific, suffix = pattern[3:-2].partition(SCIENTIFIC_HYPHEN.pattern)
        if scientific:
            labels: tuple[str, ...] = ()
            if prefix:
                match = re.fullmatch(
                    r"\(\?:\^\|-\)\(\?:([a-z]{2,3}(?:\|[a-z]{2,3}){0,15})\)-\|", prefix
                )
                if not match:
                    raise ValueError("Invalid separator regex.")
                labels = tuple(match.group(1).split("|"))
            if suffix and not suffix.startswith("|"):
                raise ValueError("Invalid separator regex.")
            fragments, spaces = (
                _extract_separator_fragments(f"(?:{suffix[1:]})+")
                if suffix
                else ((), False)
            )
            return SCIENTIFIC_HYPHEN, fragments, spaces, labels
    fragments, spaces = _extract_separator_fragments(pattern)
    return None, fragments, spaces, ()


def is_supported_separator_pattern(sep_pattern):
    """Return whether the same parser can apply this pattern.

    Inputs: pattern text. Output: whether preview and save can both interpret it.
    """
    if not isinstance(sep_pattern, str):
        return False
    try:
        _separator_plan(sep_pattern)
    except ValueError:
        return False
    return True


def parse_filename(filename, sep_pattern):
    """Split a filename using literal delimiters or trusted built-in presets.

    Inputs: image name and preset. Output: ordered values from the supported grammar.
    """
    if not isinstance(sep_pattern, str):
        raise ValueError("Invalid separator regex.")
    preset, fragments, spaces, labels = _separator_plan(sep_pattern)
    base_name = extract_base_name(filename)
    chunks = (
        _split_on_separator_fragments(base_name, fragments, spaces)
        if fragments or spaces
        else [base_name]
    )
    if preset is None:
        return chunks
    parts = []
    for chunk in chunks:
        tokens = preset.split(chunk)
        for i, token in enumerate(tokens):
            if token and (token not in labels or i == len(tokens) - 1):
                parts.append(token)
    return parts
