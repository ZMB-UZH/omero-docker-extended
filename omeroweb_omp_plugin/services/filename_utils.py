"""Filename parsing utilities with intelligent label-value pair detection."""

import re
from collections import Counter

# Match at the hyphen so lookbehinds examine the scientific prefix.
PROTECTED_HYPHEN_PATTERNS = (
    r"-[A-Za-z]+\d+",  # Chemical: DMSO-d6, 5-HT2A
    r"(?<=\d)-[A-Z]{1,4}(?:\d+)?(?=\W|$)",  # After digit: 5-HT, 20-HETE
    r"(?<=[ZTC])-(?:stack|series|plane|projection)",  # Z-stack, T-series
    r"(?<=x)-(?:objective|oil|water)",  # 20x-objective
    r"(?<=X)-(?:objective|lens)",  # 20X-objective
    r"(?<=m)-(?:laser|channel|filter)",  # 488nm-laser
    r"(?<=[TB])-cell",  # T-cell, B-cell
    r"(?<=[NOHSC])-(?:terminus|terminal|bond|linked)",  # N-terminus, H-bond
    r"(?<=anti)-(?:GFP|RFP|YFP)",  # anti-GFP
    r"(?<=t)-test",  # t-test
    r"(?<=p)-value",  # p-value
)

DIGIT_BOUNDARY = re.compile(r"(?<=\D)(?=\d)|(?<=\d)(?=\D)")
SCIENTIFIC_HYPHEN = re.compile(f"(?!(?:{'|'.join(PROTECTED_HYPHEN_PATTERNS)}))-")


def extract_base_name(filename):
    """Extract the meaningful base name from a filename.

    Inputs: `filename`. Output: name string.
    """
    match = re.search(r"\[(.+?)\]", filename)
    if match:
        return match.group(1)
    sanitized = filename.replace("\t", " ")
    match = re.search(r".*\s+(.+?)\s*$", sanitized)
    if match:
        return match.group(1).rsplit(".", 1)[0]
    return filename.rsplit(".", 1)[0]


def detect_label_value_pairs(filenames):
    """Intelligently detect if filenames contain label-value pair patterns.

    Inputs: `filenames`. Output: tuple.

    Returns:
        tuple: (has_pairs, detected_labels)
            has_pairs: bool - True if >30% of parts are label-value pairs
            detected_labels: set - Set of detected label tokens
    """
    all_pairs: list[tuple[str, str]] = []
    total_parts = 0
    label_counts: Counter[str] = Counter()

    for filename in filenames[:30]:  # Sample first 30 files
        base = extract_base_name(filename)
        parts = base.split("-")
        total_parts += len(parts)

        # Look for alpha-numeric pairs
        i = 0
        while i < len(parts) - 1:
            current = parts[i]
            next_part = parts[i + 1]

            # Check for label-value pattern:
            # - Current is 2-3 lowercase letters
            # - Next is digits
            if (
                current.isalpha()
                and 2 <= len(current) <= 3
                and current.islower()
                and next_part.isdigit()
            ):
                all_pairs.append((current, next_part))
                label_counts[current] += 1
                i += 2
            else:
                i += 1

    # Determine if this is a label-value pattern dataset
    pair_ratio = len(all_pairs) / max(total_parts, 1)
    has_pairs = pair_ratio >= 0.3  # 30% threshold

    # Get labels that appear multiple times (true labels, not random)
    detected_labels = {label for label, count in label_counts.items() if count >= 2}

    return has_pairs, detected_labels


def build_hyphen_protection_pattern(detected_labels=None):
    """Render the scientific split preset. Never compile user-supplied text.

    Inputs: observed labels. Output: a preset in the restricted separator grammar.
    """
    names = sorted(detected_labels or ())
    labels = [name for name in names if re.fullmatch("[a-z]{2,3}", name)][:16]
    prefix = f"(?:^|-)(?:{'|'.join(labels)})-|" if labels else ""
    return prefix + SCIENTIFIC_HYPHEN.pattern


def regex_for_separators(separators, filenames=None):
    """Render a pattern understood by the preview and background job parsers.

    Inputs: delimiters and optional filenames. Output: a parser-compatible split preset.
    """
    tokens = []
    if "-" in separators:
        paired, labels = (
            detect_label_value_pairs(filenames) if filenames else (False, None)
        )
        tokens.append(build_hyphen_protection_pattern(labels if paired else None))
    for char in separators:
        if char != "-" and char not in "|()":
            tokens.append(r"\s" if char.isspace() else re.escape(char))
    if not tokens:
        return DIGIT_BOUNDARY.pattern
    return "(?:" + "|".join(dict.fromkeys(tokens)) + ")+"


def suggest_separator_regex(filenames, allowed_separators=None):
    """Return the suggest separator regex.

    Inputs: `filenames`, `allowed_separators`. Output: `regex_for_separators` result.
    """
    counts: Counter[str] = Counter()
    for name in filenames:
        base = extract_base_name(name)
        for char in base:
            if allowed_separators is None:
                if not char.isalnum():
                    counts[char] += 1
            elif char in allowed_separators:
                counts[char] += 1

    if not counts:
        return regex_for_separators([], filenames=filenames)

    top = counts.most_common()
    max_count = top[0][1]
    candidates = [char for char, count in top if count >= max_count * 0.4]

    return regex_for_separators(candidates[:5], filenames=filenames)
