# Environment changes during upgrades

Use the templates and environment checks from the release you are installing.
Keep your existing database, managed repository, and temporary storage paths.
Back up the databases, image data, and deployment settings before the upgrade.
Verify that you can restore those backups before proceeding. Keep configuration
backups private: they contain credentials.

## Settings by installed release

### From `1.4.0-main.1` or earlier

- If you used the original managed repository template, no data moves or
  environment edits are needed. At startup, the exact old default gains
  OMERO's `//` marker after `%group%`. New groups no longer depend on which
  member uploads first. Custom templates are preserved. For an existing
  group with ownership errors, follow the
  [shared prefix checks](installation-permissions.md) before resubmitting files.
- Keep your configured time zone. Match `TZ` in the web and server settings,
  and set `CONFIG_omero_web_time__zone` accordingly. The databases and
  scheduled maintenance now follow this value. Check the rendered Compose
  settings before changing any maintenance window.
- OMERO.downloader 0.3.3 now ships in the server image. New installations
  need no downloader settings. Existing installations may keep the original
  `OMERO_DOWNLOADER_VERSION` and `OMERO_DOWNLOADER_SHA256` pair in
  `env/omeroserver.env` or retire both together. The environment check and
  server startup reject incomplete or changed pins. If you customized
  the downloader, review `docker/build-omero-downloader.sh`, rebuild,
  and test your build before removing those pins.
- In `env/omeroserver.env`, review the target template's
  `OMERO_FIGURE_VERSION`, `WEB_TIFFFILE_VERSION`, and the pair
  `BIOFORMATS_VERSION` and `BIOFORMATS_SHA256`. Bio-Formats 9 uses the
  [OME release JAR](https://github.com/ome/bioformats/releases/tag/v9.0.0),
  not the Maven build. Use the same values for any matching settings in the
  project environment. Rebuild both application images. A missing or
  mismatched Figure script now stops server startup. Correct the version
  and rebuild; startup no longer fetches a replacement.
- `REGISTER_OFFICIAL_SCRIPTS=1` verifies OMERO's native discovery after
  startup. Check `var/log/register-official-scripts.log` in the server
  installation for a successful count. Keep locally added scripts in
  your own source tree and include them in your derived image. Do not
  remove a script on the basis of its filename alone.
- For [local metadata suggestions](../deployment/configuration.md#omp-ai-provider-configuration),
  install `ministral-3:3b` before using the new default. If `OMP_OLLAMA_MODEL`
  is set, review the [terms for the selected weights](../reference/licensing.md).
  The template does not fetch models or override your explicit choice.
- If you maintain a fork, set `OMERO_PUBLIC_SOURCE_URL` in `env/omeroweb.env`
  to the corresponding source. Check the Source link in your web menu.
  If you manage top links separately or already have a Source entry,
  update it yourself; startup preserves custom entries.
- After upgrading the PostgreSQL exporter, compare rates over a full new
  scrape window before investigating a one-time jump in large counters.

### Before `1.3.0-main.1`

- **Redis:** These releases used temporary storage by default. Follow the
  [Redis persistence migration](redis-persistence.md) before stopping an old
  Redis container that uses temporary storage. If you already use the target
  project's persistent Redis volume, retain it.
- **`installation_paths.env`:** If `OLLAMA_DATA_PATH` is missing, add it
  between `ALLOY_DATA_PATH` and `PG_MAINTENANCE_DATA_PATH`. Use a persistent
  location and keep the existing paths for other services.
- **`env/omeroweb.env`:** Set `ADMIN_TOOLS_GRAFANA_URL`,
  `ADMIN_TOOLS_LOKI_URL`, and `ADMIN_TOOLS_PROMETHEUS_URL` to the HTTPS
  endpoints in the target template for bundled monitoring. For external
  monitoring, use trusted HTTPS endpoints for your own services.

### `1.0.0-main.1`, `1.0.1-main.1`, and `1.1.0-main.1`

Add `BIOFORMATS2RAW_SHA256` in `env/omeroserver.env` if missing. Use the
checksum for the selected converter version. To adopt a new version from
the target template, update the version and checksum together.

### Additional changes for `1.0.0-main.1`

- **`env/omeroserver.env`:** Review the `BIOFORMATS_*` version/checksum
  pair and the `IMARISCONVERT_*` and `IMARISWRITER_*` repository, ref,
  and commit settings.
- **`env/omeroweb.env`:** Set `CONFIG_omero_web_debug=false`. Review
  `OMERO_WEB_API_SERVER_PUBLIC_HOST` and
  `OMERO_WEB_API_SERVER_HOST_ALLOWLIST` for your existing access routes,
  plus the upload and Zarr limits. `template-check` lists the exact keys
  missing from your installation.

### From `1.3.0-main.1`

Retain the persistent Redis volume. Compare your files with the target
templates and apply only the changes needed for that upgrade.

### Rebuild the web image

The target uses OMERO.web 5.33.4. The published releases covered here use
5.31.1 or newer, so the session-store clearing step for 5.31.0 in the
[upstream upgrade guide](https://github.com/ome/omero-web/blob/v5.33.4/UPGRADING.md)
does not apply. Preserve Redis.

To update Bio-Formats2Raw to 0.14.0, copy `BIOFORMATS2RAW_VERSION` and
`BIOFORMATS2RAW_SHA256` together from [the target example](../../env/omeroserver_example.env)
into `env/omeroserver.env` before rebuilding the web image. Keep the checksum
matched to the version if you retain an older converter.

Set `WEB_TIFFFILE_VERSION=2026.12.12` in `env/omeroserver.env` before
rebuilding to use the updated web export dependency. Keep
`TIFFFILE_VERSION=2026.3.3` for the Python 3.11 server.

The installer generates `.env` from the deployment settings and retains the
supported options from `.env_example`. Do not overwrite an existing `.env`
with the example. Keep `env/omero_secrets.env` on the deployment host and out
of Git and release artifacts.

For a PostgreSQL 16 minor update, follow the
[database upgrade checks](postgres-maintenance.md#updating-postgresql-16)
before replacing either database container.

The server, web and optional Celery images start with
`OPENBLAS_NUM_THREADS=1`. Each Python worker can otherwise create a pool
sized for the whole host, even when the container has a smaller CPU quota.
No environment change is required. For workloads dominated by dense matrix
operations, benchmark a higher value in the affected service's environment
under realistic concurrency. Check CPU use, thread counts and latency
before adopting it.

## Validate before stopping services

Run these checks against the target release's code with your existing
deployment environment files in place:

```bash
python3 tools/env_safety_guard.py check
python3 tools/env_safety_guard.py template-check
python3 tools/env_safety_guard.py runtime-env-check --skip-dot-env
```

Review the reported keys and make only the required changes in the applicable
files. Insert missing keys in the order shown by the target template. If
`template-check` reports a pair of required keys out of order, compare the
assignments with the template and move the existing line with its value intact.
Optional keys do not affect that order. Recheck before proceeding. Preserve
all unrelated settings and let the installer regenerate `.env` during the
update. Before running Compose manually, run
`python3 tools/env_safety_guard.py compose-guard` and
`python3 tools/env_safety_guard.py runtime-env-check`.

After startup, verify the database records, stored images, imports, and
monitoring. Replacing OMERO.server closes its existing login sessions. Users
sign in again even when Redis preserved their browser session records.
