"""Offline checks for public microscopy tables; see the OMP design note."""

import csv
import hashlib
import os
from itertools import batched
from pathlib import Path

import pytest

from omeroweb_omp_plugin.services.metadata_fields import FieldSelection
from omeroweb_omp_plugin.services.parsed_rows import AI_PREVIEW_LIMIT


def verified_table(dataset):
    """Inputs: table name. Output: the offline CSV matching its published checksum."""
    path = Path(os.environ["MICROSCOPY_METADATA_DIR"]) / f"{dataset}.csv"
    checksums = (
        Path(__file__).with_name("SHA256SUMS").read_text(encoding="ascii").splitlines()
    )
    assert len(checksums) == 3
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    assert f"{digest}  {path.name}" in checksums
    return path


@pytest.mark.parametrize(
    ("dataset", "well_column", "channels", "totals"),
    [
        (
            "BBBC021",
            "Image_Metadata_Well_DAPI",
            {"DAPI": "1", "Tubulin": "2", "Actin": "4"},
            (39600, 0, 0),
        ),
        (
            "BBBC022",
            "Image_Metadata_CPD_WELL_POSITION",
            {
                "OrigER": "2",
                "OrigHoechst": "1",
                "OrigMito": "5",
                "OrigPh_golgi": "4",
                "OrigSyto": "3",
            },
            (345600, 340920, 4680),
        ),
    ],
)
def test_public_metadata(dataset, well_column, channels, totals):
    """Inputs: original BBBC image CSVs. Output: well, channel, site and row parity."""
    path = verified_table(dataset)
    count = numeric = nonnumeric = 0
    with path.open(newline="", encoding="utf-8") as stream:
        records = csv.DictReader(stream)
        assert {
            k.removeprefix("Image_FileName_")
            for k in records.fieldnames
            if k.startswith("Image_FileName_")
        } == channels.keys()
        examples = (
            (
                record[f"Image_FileName_{channel}"],
                record[well_column],
                index,
                record.get("Image_Metadata_Site"),
            )
            for record in records
            for channel, index in channels.items()
        )
        for batch in batched(examples, AI_PREVIEW_LIMIT):
            selection = FieldSelection([example[0] for example in batch], "")
            assert selection.unambiguous()
            for row, (name, well, index, site) in zip(
                selection.project(), batch, strict=True
            ):
                count += 1
                fields = dict(zip(row["fields"], row["values"], strict=True))
                assert row["filename"] == name
                assert (fields["Well"], fields["Channel"]) == (well, index)
                if site is None:
                    continue
                if site.isdigit():
                    numeric += 1
                    assert fields["Site"] == site
                else:
                    nonnumeric += 1
    assert (count, numeric, nonnumeric) == totals


def test_jump_pilot_metadata():
    """Inputs: public JUMP load table. Output: per-file parity across every well and site."""
    path = verified_table("jump-pilot")
    wells = set()
    seen = set()
    with path.open(newline="", encoding="utf-8") as stream:
        records = csv.DictReader(stream)
        channels = [k for k in records.fieldnames if k.startswith("URL_")]
        assert len(channels) == 8
        images = (
            (record, channel, record[channel].rsplit("/", 1)[-1])
            for record in records
            for channel in channels
        )
        for batch in batched(images, AI_PREVIEW_LIMIT):
            selection = FieldSelection([name for _, _, name in batch], "")
            assert selection.unambiguous()
            for row, (record, channel, name) in zip(
                selection.project(), batch, strict=True
            ):
                assert row["filename"] == name
                fields = dict(zip(row["fields"], row["values"], strict=True))
                for heading, key in (
                    ("Row", "Row"),
                    ("Column", "Col"),
                    ("Field", "FieldID"),
                    ("Field", "Site"),
                    ("Z plane", "PlaneID"),
                ):
                    assert int(fields[heading]) == int(record[f"Metadata_{key}"])
                # Only the reference acquisition has a channel ID in the table.
                if channel == "URL_OrigDNA":
                    assert fields["Channel"] == record["Metadata_ChannelID"]
                wells.add(record["Metadata_Well"])
                seen.add((record["Metadata_Well"], fields["Field"], fields["Channel"]))
    assert len(wells) == 384
    assert len(seen) == 27_648
