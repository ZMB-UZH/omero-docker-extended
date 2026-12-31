# OMP Plugin Workflow

This document describes the end-to-end control flow for `omeroweb_omp_plugin`, covering filename parsing, AI-assisted regex generation, metadata annotation, and annotation deletion.

## Workflow diagram

```mermaid
flowchart TD
    A[User opens plugin at /omeroweb_omp_plugin/] --> B[Select project and dataset]
    B --> C[Plugin loads image filenames from OMERO]

    C --> D{Configure parser}
    D --> D1[Manual: choose separator characters]
    D --> D2[Regex: provide custom regex pattern]
    D --> D3[AI: send filenames to AI provider for regex suggestion]
    D --> D4[Filename parsing: review and transfer fields per image]

    D1 --> E[Run preview parsing on filenames]
    D2 --> E
    D3 --> E
    D4 --> E

    E --> F{Preview looks correct?}
    F -->|No| D
    F -->|Yes| G[Optionally save variable set for reuse]

    G --> H{Choose action}
    H --> H1[Start metadata write job]
    H --> H2[Start acquisition metadata job]
    H --> H3[Start delete-all job]
    H --> H4[Start delete plugin-only job]

    H1 --> I[Rate limit check]
    H2 --> I
    H3 --> J[Password validation + rate limit check]
    H4 --> J

    I --> K[Create job with UUID, persist to JSON]
    J --> K

    K --> L[Client polls /progress/job_id/]
    L --> M[Server processes batch of images]

    M --> N{Job type?}
    N -->|write| O[Parse with separators or use reviewed values by image ID]
    N -->|acq| P[Extract acquisition metadata from image]
    N -->|del_all| Q[Delete ALL MapAnnotations from image]
    N -->|del_plugin| R[Delete only plugin-owned MapAnnotations via hash check]

    O --> S[Optionally delete existing annotations per delete_mode]
    S --> T[Create MapAnnotation with plugin hash]
    P --> T
    T --> U[Link annotation to image via OMERO update service]

    Q --> V[Batch delete via OMERO API]
    R --> V

    U --> W[Advance job index, save progress]
    V --> W
    W --> X{More images in batch?}
    X -->|Yes| M
    X -->|No| Y{Job complete?}
    Y -->|No| L
    Y -->|Yes| Z[Return finished status with log summary]
```

## Phase-by-phase description

### 1. Project and image selection

- User selects a project; datasets and image filenames load via OMERO gateway.
- Optionally, the user selects specific images instead of processing all images in the project.
- Root users are blocked from plugin actions.

### 2. Parser configuration

Choose how to turn filenames into columns:

- **Character mode** (`chars`): the user picks one or more separator characters (e.g. `_`, `-`, `.`). The plugin escapes them and builds a character-class regex.
- **Regex mode** (`regex`): the user provides a custom regex pattern directly. The plugin validates it against an unsafe-pattern denylist (no backreferences, no unbounded quantifiers) and compiles it before use.
- **AI regex mode** (`ai_regex`): the plugin sends sample filenames to a configured AI provider (Local/Ollama, Groq, Gemini, Claude, Perplexity, xAI, or Cohere) and receives a suggested regex. The suggestion is validated the same way as manual regex before use.
- **AI-assisted filename parsing** (`ai_parse`): In **Automatic** mode, fully labeled filenames go straight to review.
  For ambiguous names or **Custom instructions**, the model suggests fields to keep.
  The eight-layout limit applies only to model requests. Check the original values and omissions before transferring the selection.
- **Column numbers (no AI)**: Use `*` for all fields or enter positions such as `1, -1` for the first and last.
  For `well_A01_ch_FITC_z_003.tif`, that selects `A01` and `003`. Each position must exist and be distinct in every filename.
  Fields stay in filename order. No provider, API key or model is needed.

### 3. Preview and variable naming

- Use **Shared fields** to change a named column across layouts. A dash marks a partial selection. Unnamed positions, added values, and repeated headings such as **Channel 2** stay independent. A change that would leave an image empty is disabled.
- The default is 10 variables, adjustable up to 15. Named fields align across layouts. Repeated headings are numbered in original order, so removing the first channel leaves the second as **Channel 2**. Unnamed values keep their original column positions. Missing values stay blank; a review that needs too many columns is rejected rather than truncated.
- For AI-assisted filename parsing, select at most 200 distinct images. The server verifies each transferred image ID and filename, so two images with identical names can have different corrections. If the selection or names change, regenerate the preview.
- REMBI-aligned default variable names and scientific nomenclature-aware hyphen protection preserve domain terms like `5-HT` and `Z-stack`.

### 4. Variable set persistence

- Variable sets can be saved, loaded, and deleted per user (up to 10 sets per user).
- Storage is PostgreSQL-backed via `database_plugin` on port 5433.

### 5. Job creation and rate limiting

- Every major action (write, acquisition, delete-all, delete-plugin) creates a background job with a UUID.
- Per-user rate limiting enforces a maximum of 6 major actions per 60 seconds; violations return HTTP 429 with a cooldown message.
- Delete operations (delete-all, delete-plugin) additionally require the user's OMERO password for confirmation, validated via a transient OMERO session.

### 6. Chunked job execution

- The client polls `/progress/<str:job_id>/` repeatedly.
- Each poll processes a configurable batch of images (default chunk size: 5, user-adjustable 1–100).
- A portalocker file lock prevents concurrent poll requests from processing the same batch.
- After acquiring the lock, the poll reloads job state and rechecks ownership before processing a batch.
- Job state (index, totals, logs) is persisted to JSON between polls.

### 7. Annotation creation

- For write jobs, map parsed segments or the reviewed fields to variable names. Recheck the image name for reviewed values; do not infer a replacement by filename. The target is a `MapAnnotation` in the `openmicroscopy.org/omero/client/mapAnnotation` namespace.
- Replacement writes snapshot the selected old annotations, confirm the new annotation was saved, and only then remove the snapshot's image links. Failed writes preserve existing metadata; concurrent new annotations are outside that snapshot. Incomplete old-annotation cleanup is reported without removing the replacement.
- A snapshot records the image, link, annotation and version. If a link is
  replaced or the annotation changes before the second read, cleanup skips
  that map and reports an incomplete replacement.
- Each annotation includes a plugin ownership hash (`omp_hash` key with `omphash_v1:` prefix) computed from the annotation content using an optional HMAC secret (`FMP_HASH_SECRET`).
- Duplicate variable names are auto-suffixed (e.g. `Var1`, `Var1_2`).
- The reserved `omp_hash` marker is never used for user metadata; colliding
  variable names are suffixed before the marker is added, and progress logs
  report visible entries separately from the `+1` plugin marker.
- Acquisition jobs store oversized metadata values in a text FileAnnotation and
  write a MapAnnotation marker only after that storage succeeds; failed storage
  is marked as not stored instead of claiming a missing attachment exists.

### 8. Annotation deletion

- **Delete all** removes the selected images' links to map annotations.
- **Delete plugin annotations** requires the plugin namespace and a valid
  marker. It skips unmarked maps and maps with ambiguous duplicate keys.
- Both the progress loop and the direct endpoints use OMERO's graph service.
  The request targets image links, never the annotation itself. OMERO decides
  whether an unlinked map is an orphan. Other images and datasets may still
  use it.
- Confirmation checks the original link IDs, not every annotation on the
  image. A failed read is not evidence that a link disappeared. The direct
  endpoints set `ok` to false for incomplete operations; inspect `errors`
  and the confirmed counts before retrying.

## Design rules

- Annotations are always created as a single `MapAnnotation` per image per job execution, not one annotation per variable.
- Plugin hash verification prevents accidental deletion of annotations created by other tools; hashless legacy handling is explicit maintenance-only behavior.
- Rate limiting applies uniformly to all major actions regardless of job type.
- Regex patterns are validated and compiled before use; unsafe patterns are rejected at the request boundary.
- Job ownership is enforced: only the user who created a job can poll its progress.

## Failure boundaries

- **AI provider failure**: the plugin falls back to manual separator configuration; AI errors do not prevent manual workflow.
- **Rate limit exceeded**: HTTP 429 with cooldown timer; no job is created.
- **Password validation failure**: delete operations abort before any annotations are modified.
- **Partial batch failure**: individual image errors are logged per-image; the job continues processing remaining images.
- **Lock contention**: concurrent poll requests return the last-known progress without processing; no data corruption.

## Related docs

- `omp-plugin.md`
- `import-plugin.md`
