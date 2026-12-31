# Installation Permissions

Authoritative map of ownership, mode bits, and writable-path assumptions during install, update, and bootstrap.

Use this document when investigating:

- permission-denied startup failures,
- ownership drift after `installation/github_pull_project_bash`,
- missing writable directories,
- Docker socket access problems,
- quota metadata write failures,
- monitoring/database bind-mount ownership issues.

## 1. Authority and Flow

The permission model is enforced in layers:

1. `installation/installation_script.sh`
   This is the primary host-side ownership normalizer for bind-mounted paths from `installation_paths.env`.
2. `startup/*.sh`
   These scripts repair runtime-critical writable paths inside containers on every boot.
   For `omeroserver` and `omeroweb`, Compose starts the entrypoint as `root`
   only for these bind-mount repairs; the long-running processes run as their
   application users.
3. `docker/*.Dockerfile`
   Image builds establish ownership and executable bits for image-internal paths, but not host bind mounts.
4. `installation/github_pull_project_bash`
   This preserves runtime files and invokes the installation script. It does not own the final host permission model itself.

The high-risk shared area is `OMERO_TMP_PATH` because both `omeroserver` and `omeroweb` use it. Its correctness depends on subtree-specific ownership, not a single recursive `chown` across the full root.

## 2. Path Model

### `OMERO_TMP_PATH`

Intent:

- temp root is traversable by both OMERO.web and OMERO.server,
- OMERO.web/plugin subtrees are owned by `omero-web`,
- `${OMERO_TMP_PATH}/omero-server` is owned recursively by `omero-server`.

Host-side installer:

- `installation/installation_script.sh`
  - `ensure_omero_tmp_layout()`
  - creates the temp root,
  - sets the temp root owner to `OMERO_WEB_UID:GID`,
  - keeps the root traversable with `u+rwx,go+rx`,
  - recursively re-owns top-level non-server temp subtrees to `OMERO_WEB_UID:GID`,
  - recursively restores `${OMERO_TMP_PATH}/omero-server` to `OMERO_SERVER_UID:GID`,
  - excludes explicitly configured persistent model storage and never follows symlinks during ownership or mode changes,
  - sets `${OMERO_TMP_PATH}/omero-server` and `${OMERO_TMP_PATH}/omero-server/tmp` to `0700`.
- `scripts/install-tmp-cleaner.sh`
  - fully replaces the repo-managed `omero-tmp-cleaner` systemd service and
    timer on every run before enabling the current units,
  - removes stale unit files, unit drop-ins, and `.wants`/`.requires`
    dependency links for those managed units before rendering replacements,
  - renders systemd paths through `scripts/omero-host-service-lib.sh`; the
    installed `/usr/local/sbin/omero-tmp-cleaner` runtime remains standalone,
  - installs a timer that schedules from activation and from the previous
    service run so reinstalling the timer cannot leave it active with no next
    trigger,
  - protects real namespace directories at the temp root and the explicit
    `OLLAMA_DATA_PATH`; unrelated stale root-level files and symlinks remain
    eligible for cleanup,
  - preserves both an explicitly protected directory alias and its resolved
    target; an invalid protection boundary stops cleanup before deletion.

Server bootstrap:

- `startup/10-server-bootstrap.sh`
  - uses `OMERO_CLI_USER` from `env/omeroserver.env`,
  - creates `${OMERO_TMP_PATH}/${OMERO_CLI_USER}/tmp`,
  - sets it writable for runtime use,
  - prepares `runtime*` temp slots,
  - removes stale legacy `omero_${requested_owner}` lock namespaces directly under `${OMERO_TMP_PATH}/${OMERO_CLI_USER}/tmp`,
  - repairs `.lock` ownership in-place if cleanup cannot fully remove stale state,
  - symlinks legacy `/opt/omero/server/omero/tmp` to the selected runtime slot.

Web bootstrap:

- `startup/10-web-bootstrap.sh`
  - manages OMERO.web `var/omero/tmp`,
  - not the shared `${OMERO_TMP_PATH}/omero-server` namespace.

Operational risk:

- repeated reinstall/update flows can corrupt OMERO.server temp ownership if the installer recursively normalizes the whole temp root to the OMERO.web UID.
- stale `omero_omero-server/.../.lock` trees can trigger `PermissionError` on restart if ownership is wrong.

### `OLLAMA_DATA_PATH`

Use persistent storage outside `OMERO_TMP_PATH` for new installations. The tracked
path example defaults to `${OMERO_DATA_PATH}/ollama_data`; Compose never guesses
a host directory. Before upgrading an older deployment, inspect the selected
Ollama container's existing `/root/.ollama` bind mount and retain that exact source
in `installation_paths.env` and its `.env` mirror. Follow the environment backup
and authorization procedure before changing either operator-owned file.

Legacy model directories beneath the temporary root remain supported: installer
permission changes skip that subtree and the generated cleanup service carries
its preservation boundary. A model directory cannot simultaneously be an active
OMERO temporary namespace. Moving model data is a separate, verified operation,
not an automatic side effect of updating the repository.

Manual cleanup can supply repeatable `--preserve-dir` arguments. The installed
service uses `OMERO_TMP_PRESERVE_DIR` for the model path. Keep this setting when
invoking the cleaner outside systemd; direct commands do not read operator env
files implicitly.

### `OMERO_USER_DATA_PATH`

Intent:

- primary OMERO managed repository and server certs are owned by `omero-server`.

Host-side installer:

- `installation/installation_script.sh`
  - `chown_tree_or_die "${OMERO_USER_DATA_PATH}" ... "${OMERO_SERVER_UID}" "${OMERO_SERVER_GID}"`
  - explicitly normalizes `${OMERO_USER_DATA_PATH}/certs` to the same owner.

DropBox external writers:

- OMERO.dropbox watches the server-visible DropBox root below
  `OMERO_USER_DATA_PATH` unless `CONFIG_omero_fs_watchDir` points to a single
  alternative acceptor root.
- External hosts that transfer acquisition data write through the host
  filesystem export or mount; OMERO does not grant extra filesystem write
  permission for them.
- The recurring DropBox user-dir sync creates only
  `<DropBox root>/<omero username>` directories. Ownership and mode come from
  `OMERO_DROPBOX_USER_DIR_OWNER`, `OMERO_DROPBOX_USER_DIR_GROUP`, and
  `OMERO_DROPBOX_USER_DIR_MODE`; empty owner/group values inherit the DropBox
  root UID/GID.
- Directory permissions are applied through opened directory handles without
  following symlinks. Existing payload files and nested directories are not
  traversed or modified; an unchanged directory needs no parent write access.
- For multiple external hosts, keep UID/GID/ACL mapping consistent on the
  shared export. Do not introduce a `<group>/<user>` DropBox convention; that
  layout belongs to `CONFIG_omero_fs_repo_path`, not the DropBox acceptor.

Quota helper:

- The main installer calls [prepare_quota_directories.py](../../tools/prepare_quota_directories.py)
  with the configured data root and detected web GID. It applies the same
  directory policy as web startup: `.admin-tools` is owned by root and the web
  group with mode `1770`; its host-enforcer `quota` subdirectory is root-owned
  with mode `0700`. Descriptor-relative operations reject linked metadata
  directories and leave existing state files and repository payloads unchanged.
- `scripts/install-quota-enforcer.sh`
  - fully replaces the repo-managed `omero-quota-enforcer` service, timer, and
    path units on every run before enabling the current units,
  - removes stale unit files, unit drop-ins, and `.wants`/`.requires`
    dependency links for those managed units before rendering replacements,
  - renders unit paths from the active installation and data paths instead of
    assuming `/opt/omero`,
  - writes `/etc/default/omero-quota-enforcer` values with shell-safe quoting
    so spaces, quotes, `$`, backticks, and backslashes in installation-specific
    paths cannot be reinterpreted when the defaults file is sourced,
  - uses `scripts/omero-host-service-lib.sh` only during installation; the
    installed `omero-quota-enforcer.sh` runtime remains standalone,
  - installs a timer that schedules from activation and from the previous
    service run so reinstalling the timer cannot leave it active with no next
    trigger,
  - creates `${OMERO_DATA_DIR}/.admin-tools/quota`,
  - sets `.admin-tools` to `0750` and `.admin-tools/quota` to `0700`,
  - sets `group-quotas.json` to `0600`; the `omeroweb` container bootstrap
    later assigns runtime ownership without making the state path
    world-writable.

Managed-repository shared-prefix bridge:

- The default template uses `%group%//%user%/`. OMERO creates new group
  prefixes under its system account, including groups added after startup.
  The same physical directories work with the earlier single-slash layout.
  Existing group directory objects keep their recorded owners until the
  configured prefix check below runs. No import renames a directory.
- `startup/10-server-bootstrap.sh`
  - derives the stable shared managed-repository path prefixes that appear
    before `%user%` and before any volatile date/time token,
  - requires `CONFIG_omero_managed_dir` to be an absolute path under `${OMERO_DIR}`,
  - prepares `${OMERO_DIR}`, `${OMERO_DIR}/FullText`, and the configured
    `CONFIG_omero_managed_dir` leaf so they are readable, writable, and
    traversable by `OMERO_CLI_USER` before `omero admin start --foreground`
    runs,
  - repairs only those startup-critical leaf directories when a fresh host bind
    mount created them as root; it does not recursively chown repository
    payloads from inside the container,
  - refuses startup if an unexpected image-local `ManagedRepository` already exists
    under `/opt/omero/server`,
  - builds its normalization plan from deterministic configured seeds
    (`OMERO_INSTALL_GROUP_LIST` plus a static LDAP new-user group when present),
  - treats those configured group seeds as the only authoritative source when
    `%group%` appears in `CONFIG_omero_fs_repo_path`; it does not infer
    normalization targets from arbitrary repository directories on disk,
  - creates missing shared prefixes with `omero fs mkdir --parents`,
  - reassigns those shared prefix directory objects to `root`,
  - repeats the same repair in the background on
    `OMERO_REPO_ROOT_SYNC_INTERVAL_SECONDS`,
  - writes the latest cycle status to
    `${OMERO_SERVER_VAR_PATH}/repo-root-sync.status`.

Managed-repository Zarr staging:

- `omeroweb_import/omero_scripts/Manage_Zarr_ManagedRepository.py`
  - runs on OMERO.server, not in the OMERO.web request process,
  - stages `.zarr` directories only inside
    `${CONFIG_omero_managed_dir}`,
  - reads the managed-repository root and repository template from persisted
    OMERO config (`omero.data.dir`, `omero.managed.dir`,
    `omero.fs.repo.path`) and reads the env-derived shared tmp root from the
    bootstrap-written runtime state file
    `OMERO.server/var/managed-zarr-runtime.env` rather than relying on
    hardcoded paths,
  - keeps upload and conversion work in tmp/shared-transfer space and uses the
    managed repository only for the final persistent native-Zarr handoff,
  - renders the full `CONFIG_omero_fs_repo_path` template and creates or
    deletes only the registered rendered container path plus the staged native-
    Zarr leaf through OMERO's managed-repository API, never with raw
    filesystem `mkdir` or `rmtree`,
  - normalizes the copied tree to repository-safe `0755` directories and
    `0644` files.

Installer readiness gate:

- `installation/installation_script.sh`
  - waits for a successful current-cycle
    `${OMERO_SERVER_VAR_PATH}/repo-root-sync.status`
    before reporting startup success when the repository template contains at
    least one stable shared prefix to normalize.

### `OMERO_SERVER_VAR_PATH`

Intent:

- owned by `omero-server`.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns to `OMERO_SERVER_UID:GID`.
  - also creates `${OMERO_SERVER_VAR_PATH}/tmp`, sets it to server-owned `1777`.

Image build:

- `docker/omero-server.Dockerfile`
  - ensures `/opt/omero/server/OMERO.server/var` is owned by `omero-server`.

### `OMERO_SERVER_LOGS_PATH`

Intent:

- owned by `omero-server`.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns to `OMERO_SERVER_UID:GID`.

### `OMERO_WEB_VAR_PATH`

Intent:

- owned by `omero-web`.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns to `OMERO_WEB_UID:GID`.

Web bootstrap:

- `startup/10-web-bootstrap.sh`
  - creates/repairs web runtime directories,
  - corrects mismatched web runtime ownership without rewriting files already owned by `omero-web`,
  - sets `var` and `var/omero` to `0755`,
  - sets `var/omero/tmp` to `1777`,
  - creates a missing `django_secret_key` privately with mode `0600` and
    publishes it under a directory lock without replacing an existing key,
  - checks the incoming viewer before updating managed assets, skips unchanged
    files, and preserves a real `branding/logo.png` in place,
  - restores a site-local `logo/logo.png` from the image when present,
  - only generates a fallback `branding/logo.png` when the login-logo env
    explicitly targets `/static/branding/logo.png` and no real logo is available.

### `OMERO_WEB_LOGS_PATH` and `OMERO_WEB_SUPERVISOR_LOGS_PATH`

Intent:

- owned by `omero-web`.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns both paths to `OMERO_WEB_UID:GID`.

Image build:

- `docker/omero-web.Dockerfile`
  - ensures `/opt/omero/web/logs` is owned by `omero-web`.

Web bootstrap:

- `startup/10-web-bootstrap.sh`
  - revalidates both mounted log trees after container start,
  - repairs stale file ownership in existing log files,
  - parses `supervisord.conf` and prepares every declared `logfile`, `stdout_logfile`, and `stderr_logfile` target for the runtime user before supervisord drops privileges.

### Upload / plugin temp subtrees

Intent:

- plugin temp folders under `OMERO_TMP_PATH` are owned by `omero-web`.
- the original staged upload tree remains private to `omero-web`,
- any server-readable bridge for Zarr staging must be a separate transient copy,
  not a permission broadening of the main upload tree.

Code path:

- `omero_plugin_common/tmp_utils.py`
  - all plugin temp directories derive from `OMERO_TMP_PATH`.
  - calling packages such as `omeroweb_import` map to host subtrees like `omeroweb-import`.
  - helper calls are expected to stay non-mutating unless the caller explicitly
    asks to create the subtree at the runtime sink. Import-time helper calls
    must not silently create plugin temp directories.

Installer expectation:

- non-server top-level temp/plugin subtrees are normalized to the web UID/GID by `ensure_omero_tmp_layout()`.
- `startup/10-web-bootstrap.sh` also repairs any existing non-server top-level
  plugin subtrees (for example `omeroweb-import/jobs` or
  `omeroweb-import/compat-check`) back to the OMERO.web runtime UID/GID before
  supervisord drops privileges. This prevents older root-context helper calls
  from leaving behind request-breaking ownership drift.

Import-plugin Zarr bridge:

- `omeroweb_import/views/core_functions.py`
  - creates `${OMERO_TMP_PATH}/omeroweb-import/managed-zarr-transfer` as a
    traversal-only handoff root for OMERO.server,
  - creates each per-transfer parent directory with `0711`,
  - normalizes copied Zarr directories to `0755` and files to `0644`,
  - removes the transfer subtree immediately after the server-side staging step,
  - leaves `${OMERO_TMP_PATH}/omeroweb-import/data` and the original `_staged/`
    upload tree under OMERO.web ownership.
- `omeroweb_import/omero_scripts/Manage_Zarr_ManagedRepository.py`
  - keeps the rendered managed-repository template path traversal-only with
    `0711`, so OMERO.web can reach a known staged path without listing sibling
    directories,
  - normalizes the staged managed `.zarr` tree to `0755` directories and
    `0644` files so `omero zarr import` can read it from the separate
    `omero-web` runtime UID,
  - leaves cleanup authority with OMERO.server; OMERO.web still does not gain
    direct write access to the managed repository namespace.

### Database paths

Paths:

- `OMERO_DATABASE_PATH`
- `OMERO_PLUGIN_DATABASE_PATH`

Intent:

- owned by the Postgres runtime user inside the corresponding image.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns both paths to auto-detected database image UIDs/GIDs.

### Monitoring data paths

Paths include:

- Prometheus data,
- Grafana data,
- Loki data,
- node-exporter/path-usage textfile output.

Intent:

- owned by the runtime users inside the monitoring images.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns these paths using detected image UIDs/GIDs such as `PROMETHEUS_UID`, `GRAFANA_UID`, and `LOKI_UID`.

### Installation transcript path

Path:

- `${OMERO_DATA_PATH}/installation_logs`

Intent:

- root-owned archive of the exact visible terminal session from
  `installation/github_pull_project_bash`
  and `installation/installation_script.sh`.

Host-side installer / pull helpers:

- `installation/install_transcript_utils.sh`
  - starts transcript capture before clone/update output begins,
  - finalizes the destination only after `installation_paths.env` resolves
    `OMERO_DATA_PATH`,
  - creates `${OMERO_DATA_PATH}/installation_logs` with mode `0700`,
  - writes transcript files with mode `0600`.

### CrowdSec paths

Paths:

- `CROWDSEC_DB_PATH`
- `CROWDSEC_CONFIG_PATH`

Intent:

- owned by the CrowdSec runtime user when CrowdSec is enabled.

Host-side installer:

- `installation/installation_script.sh`
  - recursively re-owns both paths to `CROWDSEC_UID:GID`.

## 3. Special Runtime Permission Bridges

### Optional Docker socket access from `omeroweb`

Script:

- `startup/10-web-bootstrap.sh`

Behavior:

- when a Docker socket is explicitly mounted, reads the GID of
  `/var/run/docker.sock`,
- creates a matching group if needed,
- adds `omero-web` to that group.

Purpose:

- allows Admin Tools to inspect containers and collect Docker-backed metrics
  without running OMERO.web as root. The default Compose deployment does not
  mount the Docker socket.

### Quota metadata interoperability

Scripts:

- `scripts/install-quota-enforcer.sh`
- `scripts/omero-quota-enforcer.sh`
- `startup/10-web-bootstrap.sh`

Behavior:

- quota state directories must not be world-writable,
- quota state files must not be world-writable,
- quota transaction sidecars use `0600` and must remain owned by the web runtime
  user; do not remove a sidecar while quota writers are running,
- the host enforcer refuses symlinked or world-writable quota control paths
  before it reads quota JSON or rewrites ext4 mapping files.
- quota enforcement parses quota JSON once per run, rewrites mapping files by
  exact group/path matches, and refuses non-regular root-managed mapping files.

The `.admin-tools` directory may be group-writable with the sticky bit after
`startup/10-web-bootstrap.sh` assigns the `omeroweb` runtime group, but it must
not be writable by arbitrary local users or containers.

## 4. Pull / Update Scripts

### `installation/github_pull_project_bash`

Behavior:

- preserve runtime files, `.env_backups/`, and data paths derived from
  `installation_paths.env`,
- protect `installation_paths.env` and runtime env files from overwrite,
- ask the standard installer source-version question before replacement,
- create/update a temporary clone from the selected branch, release tag, or commit,
- execute the installation script afterward,
- save the exact visible terminal session to
  `${OMERO_DATA_PATH}/installation_logs/<script>_<UTC timestamp>.log`
  when the run ends.

Important:

- these scripts do not directly normalize host bind-mount ownership.
- the real permission authority remains `installation/installation_script.sh`.

## 5. Image-Build Ownership Work

Relevant Dockerfiles:

- `docker/omero-server.Dockerfile`
- `docker/omero-web.Dockerfile`
- `docker/omero-celery-worker.Dockerfile`
- `docker/pg-maintenance.Dockerfile`
- `docker/crowdsec.Dockerfile`
- `docker/firewall-bouncer.Dockerfile`
- `docker/path-usage-exporter.Dockerfile`
- `docker/redis-sysctl-init.Dockerfile`

These Dockerfiles mostly:

- `chown` image-internal runtime directories to their service user,
- set scripts to executable (`0555` or `0755`),
- set static files such as branding assets to fixed read-only modes.

Use explicit modes for copied runtime files: `chmod +x` alone can leave a
root-owned script unreadable by its non-root interpreter when the build
checkout has restrictive permissions. Helper scripts use `0555`; the
Python path-usage exporter uses `0444` and is started through its interpreter.
Verify these permissions as the image's configured runtime user.

They do not replace host-side bind-mount normalization.

## 6. Failure Patterns

### Symptom: `PermissionError` on `.lock` under `${OMERO_TMP_PATH}/omero-server/tmp/omero_omero-server/...`

Likely cause:

- stale server temp state under `OMERO_TMP_PATH` is owned by the wrong UID,
- often after repeated reinstall/update cycles that normalized the full temp root incorrectly,
- or after incomplete stale-temp cleanup before server restart.

Relevant files:

- `installation/installation_script.sh`
- `startup/10-server-bootstrap.sh`
- `docs/troubleshooting/common.md`

### Symptom: optional Admin Tools Docker diagnostics cannot inspect Docker

Likely cause:

- Docker diagnostics were explicitly enabled, but `omero-web` is not in the
  Docker socket group matching `/var/run/docker.sock`.

Relevant file:

- `startup/10-web-bootstrap.sh`

### Symptom: quota metadata writes fail intermittently

Likely cause:

- host-side and web-side writers do not agree on `.admin-tools/quota` ownership/modes.

Relevant files:

- `scripts/install-quota-enforcer.sh`
- `startup/10-web-bootstrap.sh`

### Symptom: uploads fail with `No annotate access for parent directory`

Likely cause:

- the shared managed-repository prefix for a group (for example `users_private`)
  already exists in OMERO metadata but is still owned by a different user.
- the recurring repo-root sync has not run successfully yet, or an older
  deployment still has one-shot bootstrap behavior.

Relevant files:

- `startup/10-server-bootstrap.sh`
- `installation/installation_script.sh`
- `${OMERO_SERVER_VAR_PATH}/repo-root-sync.status`

## 7. Audit Checklist

When debugging permission faults, check in this order:

1. Confirm the affected path comes from `installation_paths.env`.
2. Identify the intended runtime user for the owning service.
3. Check whether the path is host bind-mounted or image-internal.
4. Check whether ownership should be normalized by the installer or repaired by a startup script.
5. For OMERO.server startup failures, inspect `${OMERO_DIR}`,
   `${OMERO_DIR}/FullText`, and `CONFIG_omero_managed_dir` as the configured
   `OMERO_CLI_USER`. OMERO marks the repository read-only when it cannot create
   temp files under both `omero.data.dir` and `omero.managed.dir`; if that
   happens, the server then refuses to create or read the full-text index.
6. For `OMERO_TMP_PATH`, inspect subtree ownership separately:
   - root,
   - `omero-server`,
   - `omero-web`,
   - plugin temp subtrees such as `omeroweb-import`,
   - any stale `omero_<user>` lock namespaces.
7. If the fault appeared after `installation/github_pull_project_bash`, review the installation script path normalization logic first.
8. For managed-repository import failures, inspect
   `${OMERO_SERVER_VAR_PATH}/repo-root-sync.status` before assuming the latest
   startup actually normalized the shared prefix.
9. Re-check logs through the Admin Tools/Loki path after repair, not only raw container logs.

## 8. Related Documents

- `deployment/configuration.md`
- `RELIABILITY.md`
- `troubleshooting/common.md`
- `operations/monitoring.md`
- `plugins/admin-tools-plugin.md`
