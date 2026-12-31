# Import Plugin Guide (`omeroweb_import`)

## Purpose

The Import plugin manages staged file upload and controlled import into OMERO, including job lifecycle tracking, SEM-EDX spectrum processing, file attachment support, and configurable upload behavior.

Related docs:

- `import-plugin-workflow.md`
- `omero-web-zarr-plugin.md`
- `omero-web-zarr-workflow.md`

## Main capabilities

- Upload session creation and browser-to-server file transfer.
- Automatic chunked transfer for large files so multi-GB uploads do not depend on a single oversized HTTP request.
- Capability-driven external clients can reuse the same chunked upload/import
  contract by calling `/omeroweb_import/start/` with a file manifest and
  `dataset_name_override`. That path imports the selected folder into OMERO
  root as one Dataset named by the override instead of distributing files by
  upload-path heuristics.
- The XT OMERO connector requires Windows 10 or newer before opening its GUI.
  Startup blocks with a command-line/log message when the Windows version cannot
  be verified as supported. Its folder-import flow provides a typed path field
  plus a `Select` button that opens the standard Tk native directory chooser
  (`tkinter.filedialog.askdirectory`) with `mustexist=true`, then uses ordinary
  HTTPS requests. It does not depend on Explorer automation, PowerShell,
  COM-only pickers, or a Windows 11-only shell API.
- OMERO CLI-based import with configurable batching and concurrency.
- Managed images include a verified Java client selected by
  `OMERO_IMPORT_CLIENT_DIR` and an isolated Java 17 runtime selected by
  `OMERO_IMPORT_JAVA_HOME`. Import planning and execution use that same bundle,
  independently of old writable CLI caches. Rebuilding the image updates its
  dependencies; existing uploads and cached operator files are preserved.
  JVM selection sets both `JAVA_HOME` and `PATH` only in the CLI child environment.
  Standalone installations without these settings retain upstream CLI behavior.
  A configured but incomplete bundle or JVM fails before import, rather
  than downloading an unreviewed fallback.
- OMERO CLI import and import preflight checks run with `--depth 15` so directory-backed formats can be scanned deeper than the OMERO CLI default.
- OMERO CLI keepalive hardening for long-running imports via `OMERO_WEB_UPLOAD_CLI_KEEPALIVE_SECONDS` (default `30` seconds).
- Long-running OMERO CLI imports use `OMERO_WEB_UPLOAD_IMPORT_TIMEOUT_SECONDS` with a 24-hour default so very large structured datasets are not aborted by a short plugin-side subprocess timeout.
- NGFF converter subprocesses use `OMERO_WEB_UPLOAD_NGFF_CONVERTER_TIMEOUT_SECONDS` with a 24-hour default so large `bioformats2raw` conversions stay environment-driven instead of relying on a fixed deadline.
- Browser uploads preserve the full relative path tree under `_staged/` so OMERO/Bio-Formats can see real directory-backed formats instead of flattened basenames.
- Browser uploads without an explicit Dataset override route top-level/base-path
  files into a generated `Orphaned_images_base_path_import_<suffix>` Dataset.
- Folder paths are translated into Dataset names from the relative upload path.
  Nested folders use backslashes, such as `folderA\subfolderB`.
- Project selection strictly scopes every created Dataset target to that Project.
  If a target Dataset cannot be found, created, and linked inside the selected
  Project, the import stops before files are imported. Project selection does
  not rename base-path orphan files or folder-derived Dataset names.
- Logical import planning follows OMERO/Bio-Formats dry-run grouping output instead of a format allowlist: package-style directories are imported through the staged package root that OMERO groups, while ordinary folders still import file-by-file.
- After the last file arrives, a background worker groups files into logical
  import units, even if compatibility checks are off. It saves the full plan
  once and checkpoints completed checks. A later request can resume planning
  if that worker exits.
- Status requests prepare missing Datasets under the selected Project and
  merge only destination fields into the current job. A stale browser cannot
  confirm or change the selection of an already running job.
- An upload receipt is not an import receipt. Keep the page open until the
  server accepts the import. The worker then uses an independent OMERO
  session in the original group, so closing the browser does not log the
  worker out.
- Grouped logical-package imports pass the logical upload-root name to OMERO CLI with `-n`, so internal header filenames reported by OMERO/Bio-Formats do not need a post-import OMERO API rename against the user's browser session.
- Grouped-directory cleanup is conservative: the plugin only collapses cleanup to a staged directory root when the OMERO-reported group covers the full uploaded subtree under that root.
- Long checks move to background polling. **Check status** reconnects to an
  existing job after a failed status read. **Stop tracking** removes browser
  tracking only; it does not cancel server work or delete staged files.
- OMERO.web should run Gunicorn with a long request timeout (for example `OMERO_WEB_WSGI_ARGS=... --timeout 7200`) so slow chunk uploads are not killed by the WSGI worker before the browser-side 2-hour upload timeout expires.
- OMERO CLI dry-run scan timeouts are controlled by `OMERO_WEB_UPLOAD_LOCAL_SCAN_TIMEOUT_SECONDS` (default example `7200`) instead of a short hardcoded deadline, so large `.zarr` compatibility/planning scans can finish in the background.
- Automatic detection and skipping of non-importable files is limited to operating-system and filesystem junk (for example `Thumbs.db`, `.DS_Store`, recycle-bin metadata); all other files are handed to OMERO/Bio-Formats unchanged.
- **Native Zarr routing and validation**: Bio-Formats is the default.
  If it cannot recognize a store, an administrator can enable the alternative
  reader with `OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT=true`. The plugin
  then uses `ome-zarr` to check the layout before calling `omero-cli-zarr`.
  It supports OME-NGFF images and `bioformats2raw.layout=3` image stores,
  not plates, wells, sparse series sets or layouts the renderer cannot read.
  Select the complete store, including hidden metadata files and chunks.
- **Pinned native Zarr toolchain**: the `omeroweb` image installs
  `omero-cli-zarr`, `bioformats2raw`, and `ome-zarr` from explicit
  env-driven build args loaded from `env/omeroserver.env`
  (`OMERO_CLI_ZARR_VERSION`, `BIOFORMATS2RAW_VERSION`,
  `OME_ZARR_PY_VERSION`) so native Zarr behavior stays reproducible and
  upgrades remain deliberate. See the [tracked environment example](../../env/omeroserver_example.env)
  for the current pins and converter checksum. This toolchain uses the web
  image's Python 3.12 runtime. OME-Zarr is not installed in the server's
  separate Python 3.11 environment. Web builds may set `WEB_TIFFFILE_VERSION`
  independently; if omitted, they retain the shared `TIFFFILE_VERSION` setting.
  Keep the server's Tifffile pin compatible with Python 3.11.
  Existing installations retain their operator-owned
  version settings; reconcile intended upgrades before rebuilding the images.
- **Zarr pre-flight scan and routing persistence**: a successful Bio-Formats
  match requires no second reader. The worker reuses the recorded route.
  A timeout is not evidence that a different reader can open the store.
- **Native OME-NGFF pass-through with ephemeral normalization**: supported
  native OME-Zarr layouts keep their logical image structure intact for
  `omero zarr import`; the plugin does not flatten multiscales or hardcode
  layout rewrites. The only mutations happen on the disposable server-readable
  copy used for managed-repository handoff: if the referenced image arrays are
  Blosc-compressed, the plugin rewrites those image-array chunks to gzip on
  that copy only, chunk-by-chunk, so the current OMERO render stack can
  generate thumbnails reliably without changing the user's staged source tree
  or touching non-image groups such as tables. Additionally, if the store's
  multiscale pyramid downsamples the z-axis between levels, which is common in
  EM volume converters, the normalization step regenerates pyramid levels with
  XY-only downsampling using ``local_mean``. That matches the approach used by
  ``ome-zarr-py``'s ``Scaler.local_mean`` and napari's dimension-aware
  multiscale level selection. This prevents blurry z-slices in 2D viewers like
  Vizarr that select resolution level based on XY viewport zoom. Full-resolution
  data (level 0) is never modified.
- **Zarr import naming reconciliation**: when importing a `.zarr` directory,
  the plugin always passes a stable logical name to OMERO CLI via `-n` so
  Bio-Formats does not fall back to an internal chunk coordinate. For
  NGFF-converter outputs and native OME-Zarr imports, the plugin then
  reconciles imported image names against the original source filename and
  OME-Zarr multiscale names when that metadata is available, instead of leaving
  generic series paths such as `0/0`.
- **Zarr managed-repository staging**: before `omero zarr import`, the plugin
  stages the directory into the standard OMERO managed repository at
  `${CONFIG_omero_managed_dir}` using the server-side
  `CONFIG_omero_fs_repo_path` template. The deployment contract requires
  `CONFIG_omero_managed_dir` to be an absolute path inside `${OMERO_DATA_DIR}`;
  relative values are rejected so staging cannot drift into the image
  filesystem. The staging step runs through an OMERO script on OMERO.server and
  is launched with an independent admin-backed helper session, so OMERO.web
  does not need direct write permission to the managed repository and Zarr
  imports land in the same repository namespace model as normal imports. The
  script reads OMERO's persisted server config (`omero.data.dir`,
  `omero.managed.dir`, `omero.fs.repo.path`) plus a bootstrap-written runtime
  state file under `OMERO.server/var/managed-zarr-runtime.env` for the
  env-derived shared temp root, instead of relying on hardcoded paths or
  browser session state. OMERO.web first creates a transient server-readable
  copy under `${OMERO_TMP_PATH}/omeroweb-import/managed-zarr-transfer`; upload
  and conversion stay in tmp/shared-transfer space, and the original `_staged/`
  upload tree remains private to `omero-web`. The managed repository is used
  only for the final persistent handoff immediately before `omero zarr import`.
  The OMERO.server helper renders the full configured repository template,
  creates or deletes only the rendered staging container and staged native-Zarr
  leaf through OMERO's managed-repository API instead of raw filesystem
  `mkdir` or `rmtree` calls, keeps the rendered template path traversal-only
  (`0711`), and keeps the staged `.zarr` tree service-readable (`0755`
  directories, `0644` files). That keeps the flow template-driven across old or
  custom repository layouts without giving `omero-web` direct write access or
  leaving behind unregistered managed-repository directories. If the helper
  encounters a rendered managed-repository path that already exists on disk but
  is missing from OMERO's repository metadata, it now fails fast with an
  explicit stale-registration error instead of letting the later `makeDir` call
  collapse into a generic repository exception.
- **Zarr helper startup retries**: if OMERO script processors are temporarily not ready, the managed-repository helper launch retries for `OMERO_WEB_UPLOAD_SCRIPT_START_TIMEOUT_SECONDS` with a sleep interval of `OMERO_WEB_UPLOAD_SCRIPT_START_RETRY_SECONDS` before the import is failed.
- **Native Zarr metadata finalization**: after `omero zarr import`, the plugin
  locates each image through `externalInfo.lsid`, combines the dataset and
  multiscale transforms and saves the calibrated pixel sizes on OMERO's
  `Pixels` object. It also saves a uniform time interval when the time axis
  specifies a supported unit. A frame index alone does not establish elapsed
  time. The plugin reloads the measurements from OMERO before reporting success.
- **Import success validation**: the server gives each import unit its own
  session. The plugin accepts result records from successful `omero import`
  output. If the command fails or omits results, it checks what that session
  created in the target dataset. Names and diagnostic messages are not proof.
  When two members create a group directory at the same time, only the
  specific pre-transfer conflict can be retried, once, after verifying that
  no fileset or image was committed. Unconfirmed uploads remain available
  for the configured retention period.
- **Native Zarr results**: the plugin verifies the created images against
  `Image.details.externalInfo.lsid` using the managed store path, exact match
  for pure NGFF image stores and path-prefix match for
  `bioformats2raw.layout` series imports, finalizes source-derived pixel
  metadata, and finally exercises thumbnail generation before reporting
  success.
- **Post-import web contract**: once a native store-backed image is imported successfully, OMERO.web access to the managed store is handled by `omero_web_zarr`. Raw NGFF routes remain available for validation, while browser-facing preview and Vizarr launch use the preview-safe endpoint contract so slice browsing does not accidentally traverse multiscale levels that downsample non-display axes.
- **Progress bar accuracy**: the orange import progress bar uses the higher of
  two signals, real `/proc/{pid}/io` monitoring and a time-based asymptotic
  estimate, and enforces a high-water mark so the bar never goes backwards: not
  on refresh, not when new files are added, not under any circumstance. On
  browser refresh, progress state is restored from localStorage and bars jump
  instantly to their previous position. The blue bar uses `Math.floor` and caps
  at 99% while any import is still active, only reaching 100% when all jobs
  have completed.
- Job lifecycle: start, upload, import, confirm, prune.
- Job status polling for progress tracking.
- SEM-EDX spectra: attach the original TXT files and optionally create calibrated tables and plots.
- **NGFF converter (bioformats2raw)**: a special import workflow that converts
  uploaded files to OME-NGFF (zarr) format using `bioformats2raw` before
  importing into OMERO. The UI exposes all `bioformats2raw` settings
  (compression, tile size, resolutions, downsampling, workers, nested paths,
  HCS mode, etc.) and supports save/load/restore for user-specific presets
  via the `database_plugin`. The conversion runs server-side after upload
  and before the OMERO import. Conversion uses a private working directory
  per source. Files such as `field.tif` and `field.png` keep independent
  stores. A failed conversion is reported even when other files succeed.
  The importer saves the result before removing staged data.
- File attachment support: link related files (spectra, metadata) to imported images.
- Automatic temp cleanup: immediate deletion after successful import; failed imports retain their staged payload and job status for deferred cleanup after `OMERO_WEB_UPLOAD_FAILED_IMPORT_RETENTION_SECONDS` (default `172800`, 48 hours).
- Upload preferences and method-specific settings are stored separately in
  `database_plugin`. The plugin restores the signed-in user's batch size and
  display options on a new browser. Save or restore defaults to update the
  database. A failed request leaves the previous confirmed values intact.
- Project listing and root status checks.

## Host-side tmp cleaner (automatic)

Temporary artifacts live under `OMERO_TMP_PATH`.

Cleanup is performed by two mechanisms:

- **Immediate**: the upload payload directory for a job is deleted right after a successful import finishes (job JSON remains for UI status).
- **Sweep**: a host-side systemd timer (`omero-tmp-cleaner.timer`) runs periodically and deletes anything under `OMERO_TMP_PATH` older than 24 hours by default. The Import plugin writes deferred-cleanup markers for failed jobs so their payload directory and job JSON are retained for 48 hours unless `OMERO_WEB_UPLOAD_FAILED_IMPORT_RETENTION_SECONDS` overrides that window.

The installer replaces the repo-managed tmp-cleaner service and timer on every
run before enabling the current units, including stale unit drop-ins and
`.wants`/`.requires` dependency links, so old or corrupt unit definitions do
not remain active after updates. Unit rendering is shared through
`scripts/omero-host-service-lib.sh`, while the installed
`/usr/local/sbin/omero-tmp-cleaner` runtime remains standalone. The cleaner
protects namespace directories at the temp root and their `tmp/` subdirectories
but still removes stale root-level files and symlinks when they exceed the
configured age. The timer schedules from activation as well as from the last
service run, so reinstalling or restarting the timer always leaves a future
cleanup trigger.

Useful commands (host):

- `systemctl status omero-tmp-cleaner.timer`
- `journalctl -u omero-tmp-cleaner.service`
- `sudo /usr/local/sbin/omero-tmp-cleaner --tmp-dir "$OMERO_TMP_PATH"`

## Key routes

| Route                                            | Method | Purpose                                                |
| ------------------------------------------------ | ------ | ------------------------------------------------------ |
| `/omeroweb_import/`                              | GET    | Main upload page                                       |
| `/omeroweb_import/projects/`                     | GET    | List accessible projects                               |
| `/omeroweb_import/root-status/`                  | GET    | Check if current user is OMERO root                    |
| `/omeroweb_import/help/`                         | GET    | Serve plugin help documentation (Markdown)             |
| `/omeroweb_import/start/`                        | POST   | Create a new upload session (job)                      |
| `/omeroweb_import/upload/<str:job_id>/`          | POST   | Transfer files to the job directory                    |
| `/omeroweb_import/import/<str:job_id>/`          | POST   | Trigger OMERO CLI import for uploaded files            |
| `/omeroweb_import/confirm/<str:job_id>/`         | POST   | Approve a pending compatibility decision               |
| `/omeroweb_import/prune/<str:job_id>/`           | POST   | Keep selected files during compatibility review        |
| `/omeroweb_import/status/<str:job_id>/`          | POST   | Advance preparation and read current progress          |
| `/omeroweb_import/user-settings/save/`           | POST   | Save user upload preferences                           |
| `/omeroweb_import/special-method-settings/save/` | POST   | Save special method settings (SEM-EDX, NGFF converter) |
| `/omeroweb_import/special-method-settings/load/` | POST   | Load special method settings (SEM-EDX, NGFF converter) |

## Typical user workflow

1. Open upload page at `/omeroweb_import/`.
2. Select target project and dataset (or select a special method from the dropdown).
3. Start the upload. The server stages files in the configured upload directory.
4. Review incompatible files if prompted. Remove unwanted files and continue,
   or explicitly approve the original selection.
5. Keep the page open until the server confirms the import has started.
6. Follow the import log to completion. The SEM-EDX workflow attaches spectra
   to imported images. The NGFF converter runs before OMERO import.

## External client workflow

The same job lifecycle can be driven by external clients such as
`omero_imaris_connector/XTOmeroConnector.py`:

1. `POST /omeroweb_import/start/` with `files`, `compatibility_enabled`, and
   any `dataset_name_override`. Each file needs a unique `relative_path`.
   Send `size` in bytes as a non-negative integer. Zero means an empty file.
   If a legacy client omits the size, the first upload reserves the length
   against the batch limit before any bytes are written. Use JSON booleans
   for flags. Omit `project_id` for root, or send a positive integer or its
   decimal string.
2. Stream each file to the returned `upload_url`. For chunks, send
   `upload_mode=chunked`, `file`, `relative_path`, `chunk_start` (inclusive),
   `chunk_end` (exclusive), `file_size`, and `is_last_chunk`. Include the
   hexadecimal SHA-256 of just this chunk as `chunk_sha256`.
3. After upload, poll `/omeroweb_import/status/<str:job_id>/` using an
   authenticated POST with a CSRF token. Older clients may still use GET.
   A status request can start work, so do not cache it. The explicit
   `/omeroweb_import/import/<str:job_id>/` POST remains available.
4. If `confirmation_required=true`, ask the user. To retain a subset, POST
   a nonempty `keep_paths` list of original paths to `prune/` for this job.
   To accept the current files, POST to `confirm/` for this job.
5. Poll until `done` or `error`. A `ready` job may still need a status request;
   only `import_accepted=true` confirms handoff. If status cannot be read,
   check the same job ID again instead of submitting another upload.

For a retriable start, generate a unique `client_upload_id` (`v2-` followed
by 32 lowercase hexadecimal digits) and resend the same manifest and options.
Retry a chunk with the same offset, total size and bytes. Never restart a
partially transferred file at offset zero with different data as a retry.
A 400 means the input is invalid, 409 means the job or destination conflicts
with the request, and 413 means the batch is too large. Resolve the cause
before retrying. For a server error, check the existing job before sending
more data. Do not retry an entire multipart batch automatically.

When `dataset_name_override` is present and no `project_id` is supplied, the
job imports into OMERO root as a single Dataset with the override value as its
name.

For browser uploads without `dataset_name_override`, folder-derived Dataset
names still come from the relative upload path. Top-level/base-path files use a
generated `Orphaned_images_base_path_import_<suffix>` Dataset, including when a
Project is selected. Project selection strictly scopes those Dataset targets to
the selected Project; imports must not reuse same-name Datasets from OMERO root
or another Project.

## Code structure

```text
omeroweb_import/
├── views/
│   ├── index_view.py                  # Main page, project listing, job lifecycle endpoints
│   ├── core_functions.py              # Job management, import orchestration, SEM-EDX processing
│   ├── user_settings_view.py          # User preference persistence
│   ├── special_method_settings_view.py # SEM-EDX method configuration
│   └── utils.py                       # Request parsing helpers
├── services/
│   ├── compat.py                      # Backward compatibility wrapper
│   ├── data_store.py                  # PostgreSQL persistence (user settings, method settings)
│   ├── jobs/job_storage.py            # Job file I/O with portalocker
│   ├── omero/connection_service.py    # OMERO connection and file attachment
│   ├── omero/dataset_service.py       # Dataset and project management
│   ├── omero/destinations.py          # Scoped lookup and creation of import targets
│   ├── omero/import_service.py        # OMERO CLI import with batching
│   ├── omero/sem_edx_parser.py        # EMSA spectrum parsing, matplotlib visualization, GA labels
│   └── import_management/workflow_service.py  # Upload workflow orchestration
├── constants.py                       # Upload batch size, paths, environment config
├── strings/errors.py                  # All error message functions
├── strings/messages.py                # All user-facing message functions
├── utils/file_helpers.py              # File path resolution, directory creation, sanitization
└── utils/omero_helpers.py             # Backward-compatible OMERO helper exports
```

## SEM-EDX processing

Select the SEM-EDX method, add images and EMSA spectra (`.txt`), and
review the proposed associations before uploading. Switch to manual selection
if two images could match. For ordinary imports, clear the special method;
the browser remembers the last selection.

The original TXT is an image attachment. The three optional outputs are a
table on the parent dataset, a PNG attachment on the image, and a separate
plot image. Plot labels come from the file, not from a chemical analysis.
In the table, `Image` identifies the imported image, `Energy_keV` is the
energy in keV and `Counts` retains the source intensities. The column
description records the declared signal unit.

- `DATATYPE: XY` supplies measured energy and signal pairs. Legacy pairs
  without an energy unit are interpreted as keV.
- `DATATYPE: Y` supplies counts by channel. The file must specify the energy
  unit, a positive `XPERCHAN` and an origin. The first energy is `OFFSET`,
  or `-CHOFFSET * XPERCHAN` when `OFFSET` is absent.
- Check the declared point count and calibration if the table or plot fails.
  Invalid or incomplete declared spectra do not produce partial tables.

A failed requested output marks the job as failed even if the original TXT
was attached. Review saved images and attachments before retrying to avoid
duplicates. Failed uploads remain available for the configured retention
period. Successful jobs remove their temporary payload.

Image lookups and attachments run in independent, group-scoped sessions owned
by the importing user. Reconnection preserves that identity without reusing the
browser session or requiring service-account membership in the target group.
New imports retain their returned image IDs for spectrum attachment targeting,
including repeated filenames and imports into an existing Dataset. Older job
records use unambiguous matches within their selected Dataset (or orphan images
when no Dataset is selected). Missing or ambiguous matches retain the failed job
instead of attaching a spectrum to an unrelated image.

## Operational controls

Configuration values in `env/omeroweb.env`:

| Variable                                           | Purpose                                                                                                                                                                                                                 |
| -------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `OMERO_WEB_UPLOAD_CONCURRENCY`                     | Maximum simultaneous upload jobs                                                                                                                                                                                        |
| `OMERO_WEB_UPLOAD_BATCH_FILES`                     | Default files processed per import batch                                                                                                                                                                                |
| `OMERO_WEB_WSGI_ARGS`                              | Gunicorn arguments for OMERO.web; include a long `--timeout` for slow upload requests (default example: `--timeout 7200`)                                                                                               |
| `OMERO_WEB_UPLOAD_CLI_KEEPALIVE_SECONDS`           | OMERO CLI keepalive interval for long-running imports (default `30`)                                                                                                                                                    |
| `OMERO_WEB_UPLOAD_LOCAL_SCAN_TIMEOUT_SECONDS`      | Timeout for OMERO CLI dry-run compatibility/grouping scans (default `7200`)                                                                                                                                             |
| `OMERO_WEB_UPLOAD_IMPORT_TIMEOUT_SECONDS`          | Per-import subprocess timeout in seconds (default `86400`)                                                                                                                                                              |
| `OMERO_WEB_UPLOAD_NGFF_CONVERTER_TIMEOUT_SECONDS`  | Per-file NGFF converter subprocess timeout in seconds (default `86400`)                                                                                                                                                 |
| `BIOFORMATS2RAW_CLI`                               | Optional runtime path override for the `bioformats2raw` executable used by the NGFF converter; defaults to `/usr/local/bin/bioformats2raw` in the image                                                                 |
| `OMERO_WEB_UPLOAD_SCRIPT_START_TIMEOUT_SECONDS`    | Total retry window when the server-side Zarr helper reports `NoProcessorAvailable`                                                                                                                                      |
| `OMERO_WEB_UPLOAD_SCRIPT_START_RETRY_SECONDS`      | Sleep interval between managed-repository helper launch retries                                                                                                                                                         |
| `OMERO_WEB_UPLOAD_ALTERNATIVE_ZARR_IMPORT`         | Allow the native reader for supported stores that Bio-Formats rejects (default `false`).                                                                                                                                |
| `OMERO_WEB_UPLOAD_NATIVE_ZARR_GZIP_LEVEL`          | Gzip level used when the disposable native-import copy must rewrite Blosc-backed image arrays for render-safe import                                                                                                    |
| `OMERO_WEB_UPLOAD_FAILED_IMPORT_RETENTION_SECONDS` | Failed-job deferred cleanup window (default `172800`)                                                                                                                                                                   |

Upload data, job JSON, compatibility scan state, CLI home, and native-Zarr
transfer state are derived from `OMERO_TMP_PATH` through
`omero_plugin_common.tmp_utils.get_plugin_tmp_dir()`. The active Import plugin
subtree is `${OMERO_TMP_PATH}/omeroweb-import/`, with purpose-specific
subdirectories such as `data/`, `jobs/`, `compat-check/`, and
`managed-zarr-transfer/`. `OMERO_IMPORT_PATH` may still appear in installation
path templates and safety guards as the derived legacy path record, but it is
not a plugin override and should not be used to move Import plugin runtime
state independently from `OMERO_TMP_PATH`.

The import step runs OMERO CLI with `HOME` and `XDG_CACHE_HOME` set under the
resolved Import plugin upload root (`data/.omero-cli-home`) to guarantee
writable cache space for OMERO.java downloads in non-root containers.
The managed-repository helper launch also requires `ROOTPASS` from `env/omero_secrets.env`, because OMERO.web starts that helper through an independent OMERO CLI login instead of reusing any browser session.

Build-time native Zarr version pins live in `env/omeroserver.env` / `env/omeroserver_example.env`:

| Variable                 | Purpose                                                                           |
| ------------------------ | --------------------------------------------------------------------------------- |
| `OMERO_CLI_ZARR_VERSION` | `omero-cli-zarr` runtime version baked into the `omeroweb` image                  |
| `BIOFORMATS2RAW_VERSION` | `bioformats2raw` runtime version baked into the `omeroweb` image                  |
| `OME_ZARR_PY_VERSION`    | `ome-zarr` (`ome-zarr-py`) parser/runtime version baked into the `omeroweb` image |

Zarr managed-repository staging also depends on shared server-side configuration from `installation_paths.env` and `env/omeroserver.env`:

| Variable                    | Purpose                                                                 |
| --------------------------- | ----------------------------------------------------------------------- |
| `OMERO_DATA_DIR`            | In-container OMERO data root that contains the managed repository mount |
| `CONFIG_omero_managed_dir`  | Absolute managed-repository root path inside `OMERO_DATA_DIR`           |
| `CONFIG_omero_fs_repo_path` | OMERO-managed repository path template used for per-user staging        |

## Large-file behavior

- Small files continue to upload as normal multipart requests.
- Files larger than the browser-side request ceiling are sliced into bounded chunks before they are sent to `/omeroweb_import/upload/<str:job_id>/`.
- The upload endpoint validates chunk offsets and file sizes and returns JSON errors for server-side failures, avoiding raw HTML error pages in the UI when possible.
- The final upload request no longer performs grouped dry-run dataset planning inline; that work runs in the background import worker so large structured uploads do not die at the HTTP worker timeout boundary.
- Before the background import starts, the request path pre-creates any missing dataset targets from the persisted logical import-unit plan when available; this keeps background workers off the live browser session while preserving grouped/package routing across formats.
- If request-path dataset preparation is missed or races with grouped import planning, the background worker recreates the missing Dataset targets through an independent user-owned OMERO session. It does not reuse the browser session and it must not rely on `job-service.suConn()` to impersonate the user.
- Only one request or worker at a time can prepare destinations or execute a given import job. Concurrent status requests reuse the destinations already recorded for that job.
- If a worker stops before it records that execution began, the next status request can reclaim the job. If execution may already have written to OMERO, the job reports an interruption instead of repeating the import. Check what arrived in the destination and resubmit only missing inputs. The interruption does not schedule staged inputs for immediate cleanup.
- Finish or verify older in-flight imports before replacing OMERO.web. Jobs started by a version without execution records are not automatically replayed.
- Background compatibility and grouped-import dry-run scans now use the long env-driven `OMERO_WEB_UPLOAD_LOCAL_SCAN_TIMEOUT_SECONDS` limit instead of a fixed 45-second ceiling.
- Upload session creation rejects duplicate normalized relative paths up front so mixed slash styles cannot collide onto the same staged target.
- This reduces exposure to reverse-proxy and app-server request-body limits for large microscopy datasets, but operators should still review any external proxy size and timeout settings used in front of OMERO.web.

## Verify a web image offline

Run from the checkout with `OMERO_WEB_IMAGE` set to the candidate image.
The fixture converts three synthetic inputs, checks the recorded job and
compares every full-resolution pixel. No host files or data volumes are mounted.
This tests conversion, not the subsequent OMERO import.

[Bio-Formats2Raw needs a Java temporary directory](https://github.com/glencoesoftware/bioformats2raw/blob/v0.14.0/README.md#temporary-directory-usage)
that allows it to load native libraries. The test keeps the upload workspace
on a `noexec` mount and gives only the image's web user a separate directory for
the converter. If your deployment restricts `/tmp`, supply a private, approved
directory through `BIOFORMATS2RAW_OPTS` in the web service. Do not change host
mount options or point Java at uploaded files.

```bash
web_uid=$(docker run --rm --network none --read-only \
  --entrypoint /usr/bin/id "${OMERO_WEB_IMAGE:?}" -u)
docker run --rm -i --network none --read-only \
  --tmpfs /tmp:rw,noexec,size=512m \
  --tmpfs "/run/omero-converter:rw,nosuid,nodev,exec,size=96m,mode=0700,uid=${web_uid:?}" \
  -e BIOFORMATS2RAW_OPTS=-Djava.io.tmpdir=/run/omero-converter \
  --env-file env/omeroweb_example.env --env-file env/omero-celery_example.env \
  --entrypoint /opt/omero/web/venv3/bin/python "${OMERO_WEB_IMAGE:?}" -B - \
  < tests/qualification/web_conversion.py
```

## Operator checklist

- Ensure temporary upload paths are writable by the container user.
- Monitor cleanup behavior to avoid stale disk growth (check job directories on tmpfs).
- Validate imports on representative datasets (including SEM-EDX if used).
- Confirm plugin database connectivity for settings persistence.
- Confirm plugin settings are persisted and reloaded correctly across sessions.
- Review OMERO.web logs for import errors or timeout issues.
