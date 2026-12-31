"""Scientific filename, model-boundary and edit/transfer regression cases."""

import json
from itertools import permutations, product

import pytest

from omeroweb_omp_plugin.services import ai_assist
from omeroweb_omp_plugin.services.filename_utils import (
    SCIENTIFIC_HYPHEN,
    regex_for_separators,
    suggest_separator_regex,
)
from omeroweb_omp_plugin.services.metadata_fields import FieldSelection
from omeroweb_omp_plugin.services.parsed_rows import (
    InvalidPreview,
    index_rows,
    reviewed_values,
    align_columns,
)
from omeroweb_omp_plugin.services.parsing.filename_parser import (
    is_supported_separator_pattern,
    parse_filename,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("10444-ec-01-sa-01-sc-01-20x.tif", ["10444", "01", "01", "01", "20x"]),
        ("sample_cond_treated_rep_4_ch_GFP.ome.tif", ["treated", "4", "GFP"]),
        ("slide01_region02_z003.tif", ["01", "02", "003"]),
        ("WellA01_ChannelDAPI_Seq0001.nd2", ["A01", "DAPI", "0001"]),
        ("prefix [slide01_region02_z003].ome.tif", ["01", "02", "003"]),
        ("well_A01_stain_CD45_exposure_8ms.ome.tf8", ["A01", "CD45", "8ms"]),
        ("run-01-temp_-18.5_ch-Cy5.ome.zarr", ["01", "-18.5", "Cy5"]),
        ("sample_DMSO-d6_rep_001.ome.tiff", ["DMSO-d6", "001"]),
        ("batch_XX-01-B_well_H08_seq_1.tif", ["XX-01-B", "H08", "1"]),
        ("sample=AB-003_ch=Far-Red.tif", ["AB-003", "Far-Red"]),
        ("sample_Nα-07-temp_-20.5-Z03.ome.tif", ["Nα-07", "-20.5", "03"]),
        ("sample_Sample-R9_site_02.tif", ["Sample-R9", "02"]),
        ("batch_Batch-B17_field_005.nd2", ["Batch-B17", "005"]),
        ("plate=Run-012-A_cond=treated.ome.tif", ["Run-012-A", "treated"]),
        ("sample_cond-treated_rep-04.tiff", ["treated", "04"]),
        ("well-H02-timepoint-01-frame-9.tif", ["H02", "01", "9"]),
        ("slice_0017.ch5", ["0017"]),
        ("sample_cell_line_K-032_passage_5.tif", ["K-032", "5"]),
        ("batch_23_CELL_LINE_Line-B_day_3.lif", ["23", "Line-B", "3"]),
        ("cell line K562-3-B_ch_AF488.ims", ["K562-3-B", "AF488"]),
        ("cell_line_A-44-temperature_-20.5.tif", ["A-44", "-20.5"]),
        ("slide_A-4_ch-AF488-rep-02.tif", ["A-4", "AF488", "02"]),
        ("dose_0,25_stain_anti-GFP.tif", ["0,25", "anti-GFP"]),
        ("field_001_field_002.tif", ["001", "002"]),
        ("sample_T-cell_day-001_ch-CD45.ome.tif", ["T-cell", "001", "CD45"]),
        ("well_A01_exposure_0.005.CH5", ["A01", "0.005"]),
        ("slide_007_site_09.nii.gz", ["007", "09"]),
        ("well_A13_channel_Cy3.qptiff", ["A13", "Cy3"]),
        ("position_11_dose_0.025", ["11", "0.025"]),
    ],
)
def test_known_fields_do_not_require_inference(name, expected, monkeypatch):
    """Inputs: labeled synthetic names. Output: exact source values without provider traffic."""

    def unexpected(*args, **kwargs):
        """Inputs: any provider call. Output: failure if a deterministic case invokes inference."""
        pytest.fail("unnecessary model request")

    monkeypatch.setattr(ai_assist, "_call_ai_provider_raw", unexpected)
    result = ai_assist.generate_ai_parsed_values("local", "", [name])
    assert result["rows"][0]["values"] == expected
    assert result["source"] == "layout"


def test_harmony_indices_are_literal_and_separate_from_measurements():
    """Inputs: different plate sizes and channels. Output: exact index strings."""
    names = [
        "r03c06f02p11-ch1sk23fk2fl1.tiff",
        "R123C456F078P009-CH12SK00101FK93FL70.OME.TIF",
    ]
    result = ai_assist.generate_ai_parsed_values("local", "", names)
    assert result["source"] == "layout"
    assert [row["values"] for row in result["rows"]] == [
        ["03", "06", "02", "11", "1", "23", "2", "1"],
        ["123", "456", "078", "009", "12", "00101", "93", "70"],
    ]
    for row in result["rows"]:
        assert row["fields"] == [
            "Row",
            "Column",
            "Field",
            "Z plane",
            "Channel",
            "Time point",
            "FK",
            "FL",
        ]


@pytest.mark.parametrize(
    "name",
    [
        "prefix_r03c06f02p11-ch1sk23fk2fl1.tiff",
        "r03c06f02p11-ch1sk23fk2fl1-extra.tiff",
        "r03c06f02p11-ch1sk23fk2.tiff",
        "r03c06f02p11-chXsk23fk2fl1.tiff",
    ],
)
def test_nonstandard_names_do_not_acquire_plate_coordinates(name):
    """Inputs: incomplete or extended names. Output: no invented plane or row."""
    fields = FieldSelection([name], "").project()[0]["fields"]
    assert not {"Row", "Column", "Z plane"}.intersection(fields)


def test_mixed_prompt_preserves_positions_and_uses_one_example_per_layout():
    """Inputs: repeated and reordered images. Output: aligned positions with no extra names."""
    selection = FieldSelection(
        ["well_A01_z_003.tif", "well_H09_z_101.tif", "z_42_well_A02.nd2"], "Only depth"
    )
    prompt = selection.prompt()
    examples = json.loads(prompt.split("Layouts: ")[1].split("\nSelection:")[0])
    assert examples == {
        "p1": [[1, "well", "Well", "A01"], [2, "z", "Z plane", "003"]],
        "p2": [[1, "z", "Z plane", "42"], [2, "well", "Well", "A02"]],
    }
    assert "H09" not in prompt
    assert "Only depth" in prompt
    assert selection.schema()["required"] == list(examples)


def test_layout_budget_applies_only_to_inference(monkeypatch):
    """Inputs: one acquisition schema in 24 orders. Output: complete local review."""
    monkeypatch.setattr(
        ai_assist,
        "_call_ai_provider_raw",
        lambda *args, **kwargs: pytest.fail("No model request should be sent"),
    )
    fields = {"Well": "A02", "Channel": "GFP", "Z plane": "002", "Time point": "015"}
    names = [
        "_".join(order) + ".ome.tif"
        for order in permutations(("well_A02", "ch_GFP", "z_002", "tp_015"))
    ]
    selection = FieldSelection(names, "")
    rows = selection.by_number("*")
    assert [row["filename"] for row in rows] == names
    assert ai_assist.generate_ai_parsed_values("local", "", names) == {
        "rows": rows,
        "source": "layout",
    }
    for row, partial in zip(rows, selection.by_number("1,-1"), strict=True):
        assert dict(zip(row["fields"], row["values"], strict=True)) == fields
        assert partial["values"] == [row["values"][0], row["values"][-1]]

    with pytest.raises(ai_assist.AiAssistError):
        ai_assist.generate_ai_parsed_values(
            "local", "", names, custom_instructions="Well only"
        )


def test_numbered_fields_preserve_order_with_different_layouts():
    """Inputs: reordered, repeated and uneven layouts. Output: exact first/last data per image."""
    names = [
        "well_A01_ch_FITC.tif",
        "ch_DAPI_z_002_slide_82.ome.tif",
        "well_A01_ch_FITC.tif",
    ]
    assert [row["values"] for row in FieldSelection(names, "").by_number(" * ")] == [
        ["A01", "FITC"],
        ["DAPI", "002", "82"],
        ["A01", "FITC"],
    ]
    parsed = FieldSelection(names, "").by_number("-1, 1")
    assert [row["filename"] for row in parsed] == names
    assert [row["values"] for row in parsed] == [
        ["A01", "FITC"],
        ["DAPI", "82"],
        ["A01", "FITC"],
    ]
    assert parsed[1]["review"][1] == {
        "label": "Z plane",
        "value": "002",
        "include": False,
    }
    assert [r["values"] for r in FieldSelection(names, "").by_number("2")] == [
        ["FITC"],
        ["002"],
        ["FITC"],
    ]


@pytest.mark.parametrize(
    "numbers",
    [
        "",
        " ",
        "2,",
        "*,1",
        "2,*",
        "**",
        "1,,2",
        "0",
        "-0",
        "1.5",
        "1 2",
        "1,1",
        "1,-2",
        "-3",
        "3",
        "9" * 5000,
    ],
)
def test_numbered_fields_reject_the_entire_batch_when_ambiguous(numbers):
    """Inputs: malformed, overlapping or unavailable positions. Output: no partial result."""
    selection = FieldSelection(
        ["ch_2_z_01_frame_0003.tif", "field_08_well_H10.nd2"], ""
    )
    with pytest.raises(ValueError):
        selection.by_number(numbers)


def test_public_catalog_conventions_preserve_well_site_channel_and_identity():
    """Generated fields follow the well/site/channel layouts of BBBC021 and BBBC022.

    Inputs: generated well, site and channel combinations. Output: unchanged source identity.
    """
    names = []
    expected = []
    for prefix, well, site, channel in product(
        ("", "Plate_17_"), ("A01", "H12"), ("01", "03"), ("1", "4")
    ):
        uid = "00abcdef-1111-2222-3333-444455556666"
        names.append(f"{prefix}{well}_s{site}_w{channel}{uid}.tif")
        expected.append([well, site, channel])
    result = ai_assist.generate_ai_parsed_values("local", "", names)
    assert [row["filename"] for row in result["rows"]] == names
    for row, values in zip(result["rows"], expected, strict=True):
        assert row["fields"][-3:] == ["Well", "Site", "Channel"]
        assert row["values"][-3:] == values


def test_structured_selection_preserves_duplicates_order_and_bounded_prompt(
    monkeypatch,
):
    """One bounded model request covers 200 names without copying model text.

    Inputs: large selection with duplicates. Output: one model call and ordered values.
    """
    calls = []

    def provider(_provider, _key, prompt, _budget, *, model, output_schema):
        """Inputs: selection request. Output: out-of-order decisions for the first layout."""
        calls.append(prompt)
        assert output_schema["required"] == ["p1"]
        assert '"198"' not in prompt
        return '{"p1":{"z":true,"region":false,"slide":true}}'

    names = [f"slide{i:03d}_region01_z008.tif" for i in range(199)]
    names.append(names[0])
    monkeypatch.setattr(ai_assist, "_call_ai_provider_raw", provider)
    result = ai_assist.generate_ai_parsed_values(
        "local", "", names, custom_instructions="Keep only the Z plane and slide."
    )
    assert result["rows"][0]["review"] == [
        {"label": "Slide", "value": "000", "include": True},
        {"label": "Region", "value": "01", "include": False},
        {"label": "Z plane", "value": "008", "include": True},
    ]
    assert len(calls) == 1
    assert result["source"] == "ai"
    assert [row["filename"] for row in result["rows"]] == names
    assert [row["values"] for row in result["rows"]] == [
        [f"{i:03d}", "008"] for i in range(199)
    ] + [["000", "008"]]


def test_uncertain_prefix_and_mixed_layouts_never_replace_observed_values():
    """Inputs: unfamiliar prefixes. Output: no loss of measured fields."""
    names = [
        "confocal-z01-ch01-t001.tif",
        "confocal-z02-ch02-t011.tif",
        "IMG_20231015_cell_line_HeLa_passage_12_mag_63x.tif",
        "mouse_brain_region_hippocampus_slice_04_stain_GFAP.tif",
    ]
    selection = FieldSelection(names, "")
    assert not selection.unambiguous()
    rows = selection.apply(
        '{"p1":{"v1":false,"z":true,"ch":true,"t":true},"p2":{"v1":false,"v2":true,"cell_line":true,"passage":true,"mag":true},"p3":{"v1":false,"v2":false,"region":true,"slice":true,"stain":true}}'
    )
    assert [row["values"] for row in rows] == [
        ["01", "01", "001"],
        ["02", "02", "011"],
        ["20231015", "HeLa", "12", "63x"],
        ["hippocampus", "04", "GFAP"],
    ]


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        ("true", "No fields matched"),
        ("null", "Provider response format was invalid"),
    ],
)
def test_empty_selection_requires_a_valid_reply_for_every_layout(
    monkeypatch, second, expected
):
    """Inputs: one empty layout. Output: actionable feedback, never a partial save."""
    reply = '{"p1":{"ch":false},"p2":{"z":' + second + "}}"
    monkeypatch.setattr(
        ai_assist, "_call_ai_provider_raw", lambda *args, **kwargs: reply
    )
    with pytest.raises(ai_assist.AiAssistError, match=expected):
        ai_assist.generate_ai_parsed_values(
            "local", "", ["ch_GFP.tif", "z_003.tif"], custom_instructions="Z plane only"
        )


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "",
        "null",
        "[]",
        "{}",
        '{"p1":[]}',
        '{"p1":{"ch":0}}',
        '{"p1":{"invented":true}}',
        '{"p1":{"ch":null}}',
        '{"p1":{"ch":true,"ch":false}}',
        '{"p1":{"ch":true},"p1":{"ch":true}}',
        '{"p1":{"ch":true},"p2":{"ch":true}}',
        '{"p1":"ch"}',
    ],
)
def test_incomplete_or_invented_selections_are_rejected(monkeypatch, reply):
    """Inputs: malformed model JSON. Output: a typed rejection instead of invented columns."""
    monkeypatch.setattr(
        ai_assist, "_call_ai_provider_raw", lambda *args, **kwargs: reply
    )
    with pytest.raises(ai_assist.AiAssistError):
        ai_assist.generate_ai_parsed_values(
            "local", "", ["ch_GFP.tif"], custom_instructions="Channel"
        )


@pytest.mark.parametrize(
    "names,rule",
    [
        (["ch_GFP.tif"] * 201, ""),
        (["x.tif"], "x" * 6501),
        (["_".join(["foo"] * 16)], ""),
        (["_".join(["a"] * n) for n in range(1, 10)], ""),
    ],
)
def test_input_limits_never_silently_truncate(names, rule):
    """Inputs: oversize selections. Output: explicit failure rather than a partial result."""
    with pytest.raises(ai_assist.AiAssistError):
        ai_assist.generate_ai_parsed_values(
            "local", "", names, custom_instructions=rule
        )


@pytest.mark.parametrize(
    ("first", "second", "label"),
    [
        ("ch", "channel", "Channel"),
        ("field", "field", "Field"),
        ("position", "pos", "Position"),
        ("seq", "sequence", "Sequence"),
        ("tp", "timepoint", "Time point"),
    ],
)
def test_repeated_headings_survive_omissions_and_extra_fields(first, second, label):
    """Inputs: repeated or synonymous keys. Output: aligned original occurrences."""
    names = [f"{first}_01_{second}_02.tif", f"well_F05_{second}_11_{first}_12.tif"]
    selection = FieldSelection(names, "")
    complete = selection.project()[0]
    edited = selection.by_number("-1")[1]
    expected = [label, f"{label} 2"]
    assert edited["values"] == ["12"]
    assert edited["review"][-1]["label"] == expected[1]
    assert align_columns(
        index_rows([dict(complete, img_id=1), dict(edited, img_id=2)])
    ) == (
        expected,
        {"1": [0, 1], "2": [1]},
    )


def test_sparse_anonymous_fields_keep_their_source_positions():
    """Inputs: one omitted field and manual corrections. Output: aligned observations."""
    original = {
        "img_id": 41,
        "filename": "A01_005.tif",
        "values": ["A01", "005", "control"],
        "source_columns": [0, 1, None],
    }
    edited = {
        "img_id": 42,
        "filename": "A02_013.tif",
        "values": ["013", "treated"],
        "source_columns": [1, None],
    }
    for rows in ([original, edited], [edited, original]):
        headings, positions = align_columns(index_rows(rows))
        assert len(headings) == 3
        assert positions["42"] == positions["41"][1:]
    legacy = {"img_id": 43, "filename": "A03_008.tif", "values": ["A03", "008"]}
    _, slots = align_columns(index_rows([original, legacy]))
    assert slots["43"] == slots["41"][:2]


@pytest.mark.parametrize(
    "columns", [None, "01", [0], [1, 1], [True, 1], [15, 2], [-1, 0], [0, {}]]
)
def test_invalid_source_positions_do_not_relabel_values(columns):
    """Inputs: unusable or repeated source positions. Output: no positional fallback."""
    row = {"img_id": 1, "filename": "A_B.tif", "values": ["A", "B"]}
    with pytest.raises(InvalidPreview):
        index_rows([dict(row, source_columns=columns)])


def test_preview_validation_requires_distinct_bound_rows_and_aligned_headings():
    """Inputs: edited rows. Output: ID checks and distinct positions for different labels."""
    row = {"img_id": 41, "filename": "duplicate.tif", "values": ["007", "1,5"]}
    data = index_rows(
        [
            dict(row, fields=["Well", "Intensity"]),
            dict(row, img_id=42, fields=["Site", "Intensity"]),
        ]
    )
    assert align_columns(data) == (
        ["Well", "Intensity", "Site"],
        {"41": [0, 1], "42": [2, 1]},
    )
    repeated = index_rows(
        [
            dict(row, fields=["Well", "well"]),
            dict(row, img_id=42, fields=["", "Well"]),
        ]
    )
    assert align_columns(repeated) == (
        ["Well", "well", ""],
        {"41": [0, 1], "42": [2, 0]},
    )
    assert reviewed_values(data, 41, "duplicate.tif") == ["007", "1,5"]
    for bad in (
        None,
        {},
        [1],
        [row, row],
        [dict(row, img_id=True)],
        [dict(row, values="raw")],
        [dict(row, values=[""])],
        [dict(row, fields=["Well"])],
        [dict(row, values=["a\nb"])],
    ):
        with pytest.raises(InvalidPreview):
            index_rows(bad)


def test_generated_presets_are_accepted_by_the_save_parser():
    """Inputs: suggested separators. Output: same split rules at preview and save."""
    names = ["experiment-ch-01-pos-02.tif", "experiment-ch-02-pos-03.tif"]
    pattern = suggest_separator_regex(names)
    assert is_supported_separator_pattern(pattern)
    assert parse_filename(names[0], pattern) == ["experiment", "01", "02"]
    mixed = regex_for_separators("-_")
    for term in ("Z-stack", "DMSO-d6", "T-cell", "anti-GFP", "p-value"):
        assert parse_filename(f"{term}_sample-01.tif", mixed) == [term, "sample", "01"]
    boundary = suggest_separator_regex(["A12B"])
    assert parse_filename("A12B", boundary) == ["A", "12", "B"]
    assert not is_supported_separator_pattern(None)
    assert not is_supported_separator_pattern(pattern.replace("ch|pos", ".*"))
    assert not is_supported_separator_pattern(f"(?:{SCIENTIFIC_HYPHEN.pattern}x)+")
