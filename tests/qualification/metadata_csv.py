"""Offline checks for public microscopy tables; see the OMP design note."""

import csv
import hashlib
import os
from itertools import batched
from pathlib import Path

import pytest

from omeroweb_omp_plugin.services.metadata_fields import FieldSelection
from omeroweb_omp_plugin.services.parsed_rows import AI_PREVIEW_LIMIT


def verified_table(dataset, digest):
    """Inputs: table name and checksum. Output: the exact offline CSV path."""
    path = Path(os.environ["MICROSCOPY_METADATA_DIR"]) / f"{dataset}.csv"
    with path.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == digest
    return path


@pytest.mark.parametrize(
    ("dataset", "digest", "well_column", "channels", "totals"),
    [
        (
            "BBBC021",
            "7fd8a9363970548736a03eba3e14bd2b737c967f0e0fdf436bc91004676f50e7",
            "Image_Metadata_Well_DAPI",
            {"DAPI": "1", "Tubulin": "2", "Actin": "4"},
            (39600, 0, 0),
        ),
        (
            "BBBC022",
            "2666ae70ab8c076f34cc81d22ddd67a92969a097c058dd19d6be345f14ad5cda",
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
def test_public_metadata(dataset, digest, well_column, channels, totals):
    """Inputs: original BBBC image CSVs. Output: well, channel, site and row parity."""
    path = verified_table(dataset, digest)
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
    path = verified_table(
        "jump-pilot", "048c03883942bb2c4641daab65a257f16b0c7e084a6461f61a3585c76ef86d7b"
    )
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
