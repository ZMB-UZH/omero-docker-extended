# Filename parsing: field selection and evaluation

The model chooses **columns**, not scientific values. A normal parser keeps
the original strings, including signs, units and leading zeros. Every
suggestion is reviewable; neither a field label nor an apparently correct
preview establishes scientific meaning.

## How it works

1. Read up to 200 distinct images. Strip recognized extensions and split
   acquisition indices, named fields and positional tokens. For example,
   `z01-ch03-t001.ome.tif` has three indices, not one value with a suffix.
   For [Harmony exports](https://pmc.ncbi.nlm.nih.gov/articles/PMC13672793/),
   read row, column, field, plane, channel and time indices only when the
   entire pattern matches. Keep FK and FL as literal counters, not measurements.
2. Group identical ordered sets of field keys. Fully labeled layouts
   without special instructions go directly to review. **Column numbers**
   also works locally: `*` shows all fields in each layout. Otherwise
   count from the start or end of each filename. Reject missing or
   repeated positions. Each filename can have up to 15 fields. The
   eight-layout limit applies only when asking a model to select fields.
3. For model-assisted selection, send one example per column in each layout
   and the user's instructions. For mixed layouts, include explicit column
   numbers and ask the model to match headings across layouts. Require a
   boolean for every column. Reject malformed, repeated, invented or missing
   keys. If any layout has no matching fields, show how to refine the
   request instead of accepting a partial batch. Apply choices locally.
   A model cannot supply substitute measurements.
4. Review the included and excluded fields. **Shared fields** changes
   the same named field across layouts without moving values or undoing
   individual corrections. Preview matches named fields by heading and
   original occurrence, and unnamed fields by original position. Removing
   a value leaves a gap. Corrections stay with the image ID and filename.

This is different from **AI-assisted Regex expression**. That mode sends
sample filenames to suggest a separator. Manual mode needs no model. See
[provider setup](../deployment/configuration.md#omp-ai-provider-configuration)
and the [user workflow](../plugins/omp-plugin-workflow.md).

## Local model choice

Weights are not in the application image. The selected model **must be pulled before first use**.
The default is [Ministral 3 3B](https://ollama.com/library/ministral-3:3b).
The tested manifest was
`sha256:f04aa1c738f64e13c625b82ae92504fc0260fa6723b509ed1ece0fa188179b1d`.
Tags can change; record the digest before comparing results. See the
[license review](../reference/licensing.md) for the distinction between
these weights and Qwen2.5 3B.

A CPU-only comparison used one model at a time and the same 30 synthetic
tasks. Each task had to match all requested columns on every row.
These were development cases, not a representative population.

| Model | Exact tasks | Warm median | Reported loaded size |
| --- | ---: | ---: | ---: |
| Qwen3.5 2B, Q8_0 | 28/30 | 2.63 s | 2,259 MiB |
| Ministral 3 3B, Q4_K_M | 28/30 | 1.69 s | 2,792 MiB |

Ministral used more memory and took longer to load cold. It was faster
warm on this workload. Different hardware, quantization, load and prompt
length can reverse that tradeoff. An earlier open-ended prompt performed
poorly for both models and Granite 4.2 3B. Those measurements are not
comparable to constrained selection. The April 2026 investigation used a
different prompt and runtime; its small sample did not establish a minimum
model size or a universal winner. Historical results remain in Git.

## Separating parsing from inference

Use only the original metadata tables. Follow the collections' terms and
citation instructions. Put these files outside the checkout:

- [BBBC021](https://bbbc.broadinstitute.org/BBBC021) and
  [BBBC022](https://bbbc.broadinstitute.org/BBBC022) image metadata as
  `BBBC021.csv` and `BBBC022.csv`.
- [JUMP pilot, plate BR00116991](https://cellpainting-gallery.s3.amazonaws.com/cpg0000-jump-pilot/source_4/workspace/load_data_csv/2020_11_04_CPJUMP1/BR00116991/load_data.csv)
  as `jump-pilot.csv` (see the [Cell Painting Gallery](https://github.com/broadinstitute/cellpainting-gallery)).

Set `MICROSCOPY_METADATA_DIR` to that directory in the Linux test environment:

```bash
checksums="$PWD/tests/qualification/SHA256SUMS"
(cd "$MICROSCOPY_METADATA_DIR" && sha256sum --strict --check "$checksums")
python -m pytest -q tests/qualification/metadata_csv.py
```

The check verifies file hashes and filename bindings without inference,
downloads or writes. For BBBC, it checks wells, numeric site labels and
channel indices against their filename columns, not biological identity.

| Collection | Filenames | Numeric sites compared | Nonnumeric site labels |
| --- | ---: | ---: | ---: |
| BBBC021 | 39,600 | Not supplied | Not applicable |
| BBBC022 | 345,600 | 340,920 | 4,680 |

The 4,680 filenames come from 936 records with five channels. Their
site labels are not numerical ground truth. They remain in the well and
channel checks. Both collections use related naming conventions.

The JUMP table uses a different scheme. The test compares row, column,
field and plane against the acquisition metadata, and the reference
channel against its recorded ID. The other seven channels do not have
individual ID columns. This is a format check, not an estimate of
accuracy on unseen instruments.

A separate local-service trial on 20 additional synthetic tasks initially
matched 16 tasks (100/105 rows). After changes to extension and hyphen
handling and correcting the interpretation of the documented
[CellH5 extension](https://bio-formats.readthedocs.io/en/stable/formats/cellh5.html),
the same cases matched 18 tasks (103/105 rows). This rerun is
not an independent estimate. A missing run and confusion between position
and depth illustrated why review matters. For new instruments, test names
not used during development, compare all columns against acquisition
records and record omissions as well as incorrect inclusions.

The packaged web image matched 19 of the same 20 tasks (104/105 rows)
and all 199 rows in six additional tasks. It still confused position
with depth. In a separate stress test with 13 intentionally absent fields,
the model declined to suggest a value only twice. Instructions that raised
that count to nine also reduced exact matches on reordered fields from
13/16 to 9/16, so the original instructions remain. Treat suggestions as
proposals, not evidence that a field was recorded. When you know the
positions, select columns directly without a model.

On 16 tasks with reordered or abbreviated fields, the original prompt
matched 5 complete tasks (34/64 rows). A compact layout table on the same
inputs matched 11 (49/64). After fixing identifier parsing it matched 13
(57/64). Single layouts retain the original prompt because the compact
form missed additional fields there. A separate set of 15 tasks
with the compact prompt matched 12 (25/31 rows) before a compound-name
fix. These are development results. In particular, a request such as
"first and last" can be misinterpreted. Use **Column numbers** for exact
positions. A field's position alone does not establish its meaning.
