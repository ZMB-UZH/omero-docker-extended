# Import Plugin Workflow

This document describes the end-to-end control flow for `omeroweb_import`, with emphasis on the native OME-Zarr path introduced for directory-backed imports that Bio-Formats cannot import directly.

## Workflow diagram

Job records are committed by atomic replacement under a separate per-job lock,
so readers never need to consume partially written JSON. The compatibility
storage API uses the same write strategy: failed serialization or pre-commit
I/O preserves the previous record. A directory-sync failure after replacement
is reported to the caller without replaying an already committed mutation.

```mermaid
flowchart TD
    A[Browser selects files or folders] --> B[OMERO.web Import plugin creates job and staged upload tree]
    B --> C[Chunked upload writes files under OMERO_TMP_PATH]
    C --> D[Background planner builds logical import units]

    D --> E{Bio-Formats dry-run says compatible?}
    E -->|Yes| F[Stay on standard OMERO import path]
    E -->|No| G[Parse candidate .zarr with ome-zarr runtime]

    G --> H{Supported native image layout?}
    H -->|No| I[Reject with explicit unsupported-layout error]
    H -->|Yes| J[Persist native-Zarr routing decision in logical import unit]

    F --> K[Run omero import with grouped-package plan]
    J --> L[Create disposable server-readable handoff copy]
    L --> M{Image arrays use unsupported Blosc for current OMERO render stack?}
    M -->|No| N[Keep native layout intact]
    M -->|Yes| O[Rewrite image-array chunks to gzip on disposable copy only]
    N --> P[Stage disposable copy into OMERO managed repository]
    O --> P
    P --> Q[Run omero zarr import against managed-repository store]

    K --> R[Collect created OMERO object IDs]
    Q --> R
    R --> S[Reopen created Images via externalInfo.lsid]
    S --> T[Finalize PhysicalSizeX/Y/Z from source metadata]
    T --> U[Exercise thumbnail/render validation]
    U --> V{Validation succeeded?}
    V -->|Yes| W[Mark job success and clean staged upload]
    V -->|No| X[Mark import failed and retain artifacts for deferred cleanup]
```

## Phase-by-phase description

### 1. Upload and staging

- The browser uploads files into a job-specific staged tree under `OMERO_TMP_PATH`.
- Directory structure is preserved. The plugin does not flatten directory-backed formats.
- Upload handling is request-safe: the heavy format planning is deferred so the final upload request does not block on a long dry-run scan.
- Top-level/base-path files are grouped into a generated
  `Orphaned_images_base_path_import_<suffix>` Dataset.
- Folder paths are translated into Dataset names from the relative upload path;
  nested folders use backslashes, such as `folderA\subfolderB`.
- A project upload can reuse a Dataset only inside the selected Project.
  Without a Project, only the user's unlinked Datasets qualify. If several
  Datasets in the same scope share a requested name, the job reports a
  conflict instead of choosing one. The plugin creates a new project Dataset
  and its link together. A failed link cannot leave a new unlinked Dataset.
- External clients can drive the same lifecycle without the browser UI. When a
  client starts the job with `dataset_name_override` and no `project_id`, the
  import target becomes one OMERO-root Dataset named by that override.
- The XT connector uses Tk's built-in directory chooser for that external-client
  path, so the selection step stays compatible with older Windows shells
  instead of depending on Explorer-specific automation.

### 2. Logical import planning

- The planner groups the complete upload once. It saves the destinations
  before checking compatibility in batches, so a later batch cannot erase
  earlier targets. A live worker owns a per-job planning lock. If it exits,
  the next status request can resume outstanding checks.
- During review, the server saves a valid, nonempty selection before it
  removes any staged files. If removal is interrupted, the next poll can
  finish that selection. No import starts until removal succeeds.
- Planning and execution have different recovery rules. An interrupted
  execution may have created images. It must be reconciled, not replayed.
- `dataset_name_override` short-circuits the normal path-derived dataset naming
  logic so all uploaded entries land in the explicitly requested Dataset.
- The request path should prepare missing Dataset targets when possible, but the
  import worker can also create them later through an independent admin-created
  user session if planning finished after the upload response returned. When a
  Project was selected, both paths must create or reuse Datasets only inside that
  selected Project.

### 3. Route decision

- If Bio-Formats says the input is compatible, the plugin stays on the standard `omero import` path.
- If Bio-Formats rejects a candidate `.zarr`, the plugin parses it with the installed upstream `ome-zarr` runtime.
- The plugin routes to the native Zarr path only when the parsed store matches a layout the installed `omero-cli-zarr` runtime can actually import safely.

### 4. Managed-repository handoff for native Zarr

- The browser-staged tree is not imported in place.
- OMERO.web prepares a disposable server-readable tmp/shared-transfer copy, and any conversion or normalization work stays on that disposable copy.
- Only the final persistent handoff is staged into the managed repository through a server-side helper.
- This keeps the original staged upload private to `omero-web` and ensures the imported `externalInfo.lsid` points at a durable OMERO-managed store.

### 5. Disposable normalization

- The plugin does not flatten or rewrite supported OME-Zarr structure wholesale.
- It only rewrites image-array chunks when the current OMERO render stack cannot consume the array compressor reliably.
- Non-image metadata groups, tables, and layout structure remain intact.
- The rewrite applies only to the disposable native-import copy, never to the user's original upload tree.

### 6. Native import

- The managed-repository handoff copy is imported with `omero zarr import`.
- The logical image or grouped-series naming is preserved through the import plan instead of patched afterward.

### 7. Metadata finalization

- After import, the plugin resolves each created image back to its backing Zarr store through `externalInfo.lsid`.
- It reads canonical source metadata, composes dataset-level and multiscale-level NGFF scale transforms, and persists physical pixel sizes on the OMERO `Pixels` object.
- Unit normalization is applied before persistence so shorthand NGFF units such as `nm` and `µm` are stored in OMERO-compatible form.

### 8. Post-import validation

- Import success is not inferred solely from the CLI exit code.
- The plugin resolves created image IDs through the OMERO API using the exact staged store identity, then exercises thumbnail/render behavior before reporting success. A supplied store identity never falls back to an image-name match.
- If validation fails, the job is reported as failed even if the transaction created OMERO objects.

## Design rules

- Use Bio-Formats dry-run output as the grouping authority for all formats.
- Use `ome-zarr` parsing for native Zarr routing decisions instead of filename guesses.
- Preserve supported OME-Zarr layout semantics.
- Mutate only the disposable native-import copy when the current runtime requires it.
- Never route non-Zarr imports through the native Zarr branch.
- Keep timeouts environment-driven.
- Upload requests and import workers hold a shared lease on their tmp namespace. The periodic cleaner skips a busy namespace and rechecks it on a later run; other idle namespaces remain eligible for normal age-based cleanup.
- Never reopen the live browser OMERO.web session in background import work.
- Never assume `job-service.suConn()` can safely impersonate the importing user for Dataset creation or file-attachment follow-up work.

## Failure boundaries

- **Upload failure**: staged files remain for retry or cleanup.
- **Unsupported Zarr layout**: explicit validation failure, no silent fallback guessing.
- **Managed-repository handoff failure**: import aborts before `omero zarr import`.
- **Metadata finalization failure**: import is treated as failed because created images are incomplete.
- **Render/thumbnail validation failure**: import is treated as failed because the created object is not operational in OMERO.web.
- **Uncertain native import**: after the persistent handoff, failures retain the managed store and any created objects. The job requests administrator reconciliation rather than automatic rollback or retry.
  Check the server-side import result and store references before deciding whether to complete, repair, or remove those objects; a CLI timeout or an empty query alone is not proof that server processing stopped.

## Related docs

- `import-plugin.md`
- `omero-web-zarr-plugin.md`
- `omero-web-zarr-workflow.md`
