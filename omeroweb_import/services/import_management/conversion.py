"""Name converted OME-Zarr stores independently of their staging locations."""

from collections import Counter
from pathlib import PurePosixPath


def converted_paths(sources: list[str], component_limit: int) -> list[PurePosixPath]:
    """Inputs: relative input paths, byte limit. Output: unique output names in input order."""
    paths = [PurePosixPath(name) for name in sources]
    preferred = [path.with_suffix(".zarr") for path in paths]
    counts = Counter(preferred)
    # Reserve unambiguous names first: a.tif.zarr could be the natural
    # output of a.tif.czi as well as a disambiguation of a.tif and a.png.
    reserved = {path for path, count in counts.items() if count == 1}
    used: set[PurePosixPath] = set()
    result = []
    for path, default in zip(paths, preferred, strict=True):
        base = path.name if counts[default] > 1 else path.stem
        attempt = 0
        while True:
            suffix = f"-{attempt}.zarr" if attempt else ".zarr"
            budget = component_limit - len(suffix)
            if budget <= 0:
                raise ValueError("Filename limit cannot accommodate an OME-Zarr name.")
            stem = base.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
            candidate = path.with_name((stem or "_") + suffix)
            if candidate not in used and (
                candidate == default or candidate not in reserved
            ):
                break
            attempt += 1
        used.add(candidate)
        result.append(candidate)
    return result
