# Admin Tools Plugin Guide (`omeroweb_admin_tools`)

## Purpose

The admin tools plugin exposes operational interfaces for log exploration, system resource visibility, storage analytics, and server diagnostics within OMERO.web. Access is restricted to OMERO root users.

## Main capabilities

- Log query via Loki (LogQL) with container filtering and internal log file browsing.
- Log API requests accept only known Compose log-source keys and safe internal
  log basenames before any LogQL is built.
- Log retrieval is optimized for large log volumes: the UI applies text/severity filters locally after load, auto-refresh uses incremental fetches, repeated identical requests are served from process-local RAM cache, and internal log file selections are batched with bounded split retries so a slow multi-file query does not silently drop a source.
- Log severity normalization maps mixed Loki/source labels (including missing/`unknown`) to canonical severities (`debug`, `info`, `warn`, `error`, `fatal`) using stream labels plus message-pattern inference, with traceback-continuation and RedisBloom `bf-error-rate` lines treated as non-error noise.
- Grafana dashboards and Prometheus queries proxied through OMERO.web.
- Resource monitoring with separate scrape, endpoint and container signals.
- Storage usage analytics by user and group from OMERO API.
- Quota management tab for group-level quota definitions with CSV import/template export and enforcement reconciliation logs.
- Server and database diagnostic scripts (platform end-to-end health checks).
- Root-only access enforcement on all endpoints.
- Direct SQL checks from OMERO.web. Container inspection is optional.

## Key routes

| Route                                                               | Method   | Purpose                                                   |
| ------------------------------------------------------------------- | -------- | --------------------------------------------------------- |
| `/omeroweb_admin_tools/`                                            | GET      | Main admin dashboard                                      |
| `/omeroweb_admin_tools/root-status/`                                | GET      | Check root user status                                    |
| `/omeroweb_admin_tools/logs/`                                       | GET      | Log exploration UI                                        |
| `/omeroweb_admin_tools/logs/data/`                                  | GET      | Fetch log entries from Loki                               |
| `/omeroweb_admin_tools/logs/internal-labels/`                       | GET      | List internal log file labels                             |
| `/omeroweb_admin_tools/resource-monitoring/`                        | GET      | Resource monitoring UI                                    |
| `/omeroweb_admin_tools/resource-monitoring/data/`                   | GET      | Fetch container stats and system info                     |
| `/omeroweb_admin_tools/resource-monitoring/grafana-proxy/`          | GET/POST | Redirect to the configured default Grafana dashboard      |
| `/omeroweb_admin_tools/resource-monitoring/grafana-proxy/<path>`    | GET/POST | Proxy to Grafana API                                      |
| `/omeroweb_admin_tools/resource-monitoring/prometheus-proxy/`       | GET      | Redirect to Prometheus targets                            |
| `/omeroweb_admin_tools/resource-monitoring/prometheus-proxy/<path>` | GET      | Proxy to Prometheus API                                   |
| `/omeroweb_admin_tools/storage/`                                    | GET      | Storage analytics UI                                      |
| `/omeroweb_admin_tools/storage/data/`                               | GET      | Fetch storage usage data plus quota reconciliation state  |
| `/omeroweb_admin_tools/storage/quota/data/`                         | GET      | Fetch persisted group quota state and reconciliation logs |
| `/omeroweb_admin_tools/storage/quota/update/`                       | POST     | Update quota values from Quotas tab edits                 |
| `/omeroweb_admin_tools/storage/quota/import/`                       | POST     | Import quota values from CSV (`Group`, `Quota [GB]`)      |
| `/omeroweb_admin_tools/storage/quota/template/`                     | GET      | Download CSV template for quota import                    |
| `/omeroweb_admin_tools/server-database-testing/`                    | GET      | Server diagnostics UI                                     |
| `/omeroweb_admin_tools/server-database-testing/run/`                | POST     | Execute diagnostic scripts                                |
| `/omeroweb_admin_tools/help/`                                       | GET      | Serve plugin help documentation (Markdown)                |

## Code structure

```text
omeroweb_admin_tools/
├── views/
│   ├── index_view.py        # All view functions (logs, monitoring, storage, diagnostics)
│   └── utils.py             # Request utility re-exports
├── services/
│   ├── log_query.py         # Loki LogQL query builder and response parser
│   └── system_diagnostics.py # Platform diagnostic scripts
├── config.py                # LogConfig dataclass, Loki/monitoring endpoint configuration
├── templates/omeroweb_admin_tools/
│   ├── index.html                    # Main dashboard
│   ├── logs.html                     # Log exploration
│   ├── resource_monitoring.html      # Resource signals and dashboard links
│   ├── storage.html                  # Storage analytics
│   └── server_database_testing.html  # Diagnostic scripts
└── static/omeroweb_admin_tools/styles.css
```

## Dependencies

This plugin requires reachable monitoring service endpoints and log-query
controls configured in `env/omeroweb.env`; missing active assignments disable
the log-query backend instead of using code-side defaults:

| Variable                                       | Purpose                                                                                                                                                            | Example                                        |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------- |
| `ADMIN_TOOLS_LOKI_URL`                         | Verified HTTPS Loki base URL for log queries                                                                                                                       | `https://loki:3100`                            |
| `ADMIN_TOOLS_GRAFANA_URL`                      | Verified HTTPS Grafana base URL for dashboard embedding                                                                                                            | `https://grafana:3000`                         |
| `ADMIN_TOOLS_GRAFANA_DASHBOARD_UID`            | Default dashboard UID used by the embedded dashboard and Grafana proxy root redirect                                                                               | `omero-infrastructure`                         |
| `ADMIN_TOOLS_GRAFANA_DASHBOARD_SLUG`           | Default dashboard slug used with `ADMIN_TOOLS_GRAFANA_DASHBOARD_UID`                                                                                               | `server-infrastructure`                        |
| `ADMIN_TOOLS_GRAFANA_PUBLIC_URL`               | Optional browser-facing Grafana base URL; also used as a proxy fallback when the internal URL is unreachable                                                       | unset                                          |
| `ADMIN_TOOLS_PROMETHEUS_URL`                   | Verified HTTPS Prometheus base URL for metric queries                                                                                                              | `https://prometheus:9090`                      |
| `ADMIN_TOOLS_PROMETHEUS_PUBLIC_URL`            | Optional browser-facing Prometheus base URL; also used as a proxy fallback when the internal URL is unreachable                                                    | unset                                          |
| `ADMIN_TOOLS_INTERNAL_SERVICE_SCHEME`          | Optional scheme for generated Grafana/Prometheus URLs; defaults to `https` with managed trust, otherwise legacy `http`. Managed clients reject plaintext.          | unset                                          |
| `ADMIN_TOOLS_TLS_CA_FILE`                      | Read-only CA bundle supplied by Compose. Missing or unreadable configured trust fails closed; HTTPS fallback endpoints must also verify against this bundle.       | Compose-managed                                |
| `ADMIN_TOOLS_DOCKER_SOCKET`                    | Optional Docker API Unix socket used for container stats, compose-state inspection, and Docker diagnostic checks when explicitly mounted                           | `/var/run/docker.sock`                         |
| `ADMIN_TOOLS_DOCKER_SOCKET_REQUIRED`           | Require Docker inspection in the diagnostic bundle; absence fails the check when enabled.                                                                          | `false`                                        |
| `ADMIN_TOOLS_COMPOSE_PROJECT_NAME`             | Override the project used for Docker and cAdvisor lookups. Leave unset for the current Compose project.                                                            | automatic                                      |
| `OMERO_RUNTIME_COMPOSE_PROJECT`                | Resolved project name passed by Compose. This is not a setting to maintain in the web environment.                                                                 | Compose-managed                                |
| `GRAFANA_HOST_PORT`                            | Host port used to synthesize a direct Grafana browser URL when no public URL is configured and the request is not behind a reverse proxy                           | `3000`                                         |
| `PROMETHEUS_HOST_PORT`                         | Host port used to synthesize a direct Prometheus browser URL when no public URL is configured and the request is not behind a reverse proxy                        | `9090`                                         |
| `ADMIN_TOOLS_DIAGNOSTIC_TIMEOUT_SECONDS`       | Timeout used by database and OMERO runtime diagnostic probes                                                                                                       | `3.5`                                          |
| `ADMIN_TOOLS_OMERO_SERVER_HOST`                | OMERO.server host used by server diagnostic probes; falls back to `OMEROHOST`/`CONFIG_omero_host`                                                                  | `omeroserver`                                  |
| `ADMIN_TOOLS_OMERO_BLITZ_PORT`                 | OMERO Blitz port used by server diagnostic probes; falls back to `OMERO_PORT`/`OMERO_CLI_PORT`                                                                     | `4064`                                         |
| `ADMIN_TOOLS_OMERO_SECURE_PORT`                | OMERO secure port used by server diagnostic probes; falls back to `OMERO_SECURE_PORT`                                                                              | `4063`                                         |
| `ADMIN_TOOLS_OMERO_WEB_HOST`                   | OMERO.web host used by server diagnostic probes                                                                                                                    | `omeroweb`                                     |
| `ADMIN_TOOLS_OMERO_WEB_PORT`                   | OMERO.web port used by server diagnostic probes; falls back to `CONFIG_omero_web_application__server_port`                                                         | `4090`                                         |
| `ADMIN_TOOLS_OMERO_WEB_PATH`                   | OMERO.web health path used when `ADMIN_TOOLS_OMERO_WEB_HEALTH_URL` is unset                                                                                        | `/webclient/`                                  |
| `ADMIN_TOOLS_OMERO_WEB_HEALTH_URL`             | Optional full OMERO.web health URL override used by server diagnostic probes                                                                                       | unset                                          |
| `ADMIN_TOOLS_LOG_LOOKBACK_SECONDS`             | Default log query time range                                                                                                                                       | `3600`                                         |
| `ADMIN_TOOLS_LOG_MAX_ENTRIES`                  | Maximum log entries per query                                                                                                                                      | `5000`                                         |
| `ADMIN_TOOLS_LOG_REQUEST_TIMEOUT_SECONDS`      | HTTP timeout for Loki requests                                                                                                                                     | `30`                                           |
| `ADMIN_TOOLS_LOG_CACHE_MAX_MB`                 | Process-local RAM budget for cached log query results                                                                                                              | `1024`                                         |
| `ADMIN_TOOLS_LOG_INTERNAL_FILE_BATCH_SIZE`     | Internal log filenames per Loki batch before adaptive split retries                                                                                                | `12`                                           |
| `ADMIN_TOOLS_LOG_MAX_PARALLEL_QUERIES`         | Maximum concurrent Loki queries per log request                                                                                                                    | `4`                                            |
| `ADMIN_TOOLS_QUOTA_STATE_PATH`                 | JSON state file for persisted quotas and reconciliation logs; the host enforcer reads the same file                                                                | `/OMERO/.admin-tools/group-quotas.json`        |
| `ADMIN_TOOLS_QUOTA_ENFORCER_MARKER_PATH`       | Marker file written when host-side quota enforcement is installed; OMERO.web uses it to report whether enforcement is available                                    | `/OMERO/.admin-tools/quota-enforcer-installed` |
| `ADMIN_TOOLS_MANAGED_GROUP_ROOT`               | Optional override for the ManagedRepository group root; if unset, reconciliation uses absolute `CONFIG_omero_managed_dir` or `${OMERO_DATA_DIR}/ManagedRepository` | unset                                          |
| `ADMIN_TOOLS_MIN_QUOTA_GB`                     | Minimum accepted quota value (GB) used by UI validation, backend validation, and ext4 enforcer script                                                              | `0.10`                                         |
| `ADMIN_TOOLS_DEFAULT_GROUP_QUOTA_GB`           | Default quota value (GB) auto-assigned to newly created OMERO groups when auto mode is enabled                                                                     | `0.10`                                         |
| `ADMIN_TOOLS_AUTO_SET_DEFAULT_GROUP_QUOTA`     | Boolean flag (`true`/`false`) enabling automatic default quota creation for new OMERO groups                                                                       | `false`                                        |
| `ADMIN_TOOLS_QUOTA_RECONCILE_INTERVAL_SECONDS` | Background reconciliation interval for quota enforcement loop                                                                                                      | `60`                                           |
| `ADMIN_TOOLS_QUOTA_PROJECTS_FILE`              | ext4 project-quota mapping file updated by the host enforcer                                                                                                       | `/OMERO/.admin-tools/quota/projects`           |
| `ADMIN_TOOLS_QUOTA_PROJID_FILE`                | ext4 project-name mapping file updated by the host enforcer                                                                                                        | `/OMERO/.admin-tools/quota/projid`             |
| `ADMIN_TOOLS_QUOTA_PROJECT_ID_MIN`             | Minimum project ID used when assigning new group IDs                                                                                                               | `200000`                                       |

The default deployment does not expose a Docker socket to OMERO.web. The
dashboard uses Prometheus, cAdvisor and endpoint probes. Docker inspection is
**skipped** when the optional socket is absent. A required socket that is
missing, an inaccessible socket, or a failed inspection is a **failure**.
A read-only bind mount does not restrict which API methods a socket client
can call. Do not mount the Docker Engine socket to clear a dashboard message.
See [Docker daemon access](https://docs.docker.com/engine/security/).

Server/database diagnostics resolve PostgreSQL connection settings from the
live `omeroweb` runtime environment. OMERO database checks use
`ADMIN_TOOLS_OMERO_DB_*` when set, otherwise the shared OMERO.server values
(`CONFIG_omero_db_host`, `CONFIG_omero_db_user`, `CONFIG_omero_db_name`,
`OMERO_DB_PASS`). Plugin database checks use `ADMIN_TOOLS_PLUGIN_DB_*` when
set, otherwise the plugin runtime values (`OMP_DATA_HOST`, `OMP_DATA_PORT`,
`OMP_DATA_USER`, `OMP_DATA_DB`, `OMP_DATA_PASS`).

The quota compatibility check reads `CONFIG_omero_fs_repo_path` from the shared OMERO.server environment (`env/omeroserver.env`), which is also loaded into the `omeroweb` service in `docker-compose.yml` to keep a single source of truth for the repository template.

ManagedRepository quota enforcement uses an environment-driven group root: `${ADMIN_TOOLS_MANAGED_GROUP_ROOT}` when explicitly set, otherwise `CONFIG_omero_managed_dir` when that server setting is absolute, otherwise the legacy fallback `${OMERO_DATA_DIR}/ManagedRepository`. No fallback scan paths are used.

To prevent quotas from affecting unrelated directories, enforcement is blocked unless the resolved root is an existing directory under `${OMERO_DATA_DIR}`; when this validation fails, quotas stay pending and an explicit error is recorded in quota logs (including detection reason metadata).

Quota reconciliation responses include explicit path-access diagnostics for the managed group root (`managed_group_root_access`) and the resolved enforcer marker file path (`quota_enforcer_marker_path`) so operators can quickly diagnose UID/GID ownership and mode mismatches.

Quota reconciliation and the host enforcer intentionally do **not** create missing ManagedRepository group directories. OMERO.server must create/register those directories first; creating them externally can trigger import failures such as `Directory exists but is not registered`.

Grafana proxy authentication depends on passing session and auth headers
through OMERO.web. The proxy forwards `Authorization`, `Cookie`, and
`X-Grafana-Csrf-Token` request headers, rewrites `Origin` and `Referer` to
match the Grafana backend origin, and preserves `Set-Cookie` responses.
The Grafana proxy is not `@csrf_exempt`: OMERO.web requires an authenticated
root user before proxying, and Django CSRF validation still protects
state-changing proxy requests. Grafana can then validate its own login CSRF
token and cookie after the proxy rewrites origin/referrer headers and forwards
the Grafana CSRF header. Prometheus proxy requests use standard Django CSRF
handling as well. Cookie `Path` attributes are rewritten to
`/omeroweb_admin_tools/resource-monitoring/grafana-proxy/` so Grafana login
sessions continue to work when Grafana is accessed through the plugin proxy
route.
The proxy also rewrites Grafana boot settings (`appSubUrl` and `appUrl`) to the
proxy prefix, preventing top-right **Sign in** redirects from escaping to an
unmapped root route. Grafana root requests (`/`) through the proxy now redirect
users directly to the configured default OMERO dashboard route under the proxy
prefix (for example when users click **Home** or complete **Sign in**).
Grafana Live is disabled in Compose because this authenticated Django proxy is
HTTP-only and does not tunnel WebSockets. Dashboard queries and refreshes use
ordinary proxied HTTP requests, avoiding recurring failed Live handshakes.
Prometheus requests are proxied as standard request/response traffic only; the
proxy root redirects to the Prometheus targets page. If a proxied backend
exposes `/api/v1/notifications/live` as `text/event-stream`, the proxy
intentionally short-circuits that response with `204 No Content` because the
Django proxy does not stream chunked event responses; slow upstream reads return
`504 Gateway Timeout` instead of surfacing a Django `500`.

## Typical admin workflow

1. **Logs:** select the affected service and interval. The viewer merges
   overlapping intervals at nanosecond precision. A stale notice means the
   last refresh failed, not that logging has stopped.
2. **Resource Monitoring:** a successful scrape means Prometheus received a
   response. Check **Endpoint probes** separately. A failed endpoint can sit
   behind a responding exporter. **Observed** means cAdvisor saw the container
   within five minutes; it does not prove readiness. An unavailable or
   ambiguous measurement is shown as `n/a`, not zero.
3. **Storage:** compare group and user totals, then inspect quota limits and
   the reconciliation log. A configured limit is not proof of enforcement.
4. **OMERO.server and database testing:** run the platform bundle to test
   name resolution, connectivity, OMERO.web and a direct SQL query against
   each database. The bundle includes all individual checks. Running it with
   an individual selection does not repeat those checks.

See [Prometheus multi-target exporters](https://prometheus.io/docs/guides/multi-target-exporter/)
and the [Loki query API](https://grafana.com/docs/loki/latest/reference/loki-http-api/)
for the underlying probe and log semantics.

Group quotas require a group directory followed by a user directory. Both
`%group%//%user%/` (recommended) and `%group%/%user%/` (legacy) describe
that layout. Other prefixes disable the Quotas tab and show a warning.

The Quotas tab saves only edited rows. A conflict means another administrator
changed one of those limits. No part of the batch is saved; refresh, compare
and reapply your changes. If a save succeeded but reconciliation failed,
refresh and check the recorded value before repeating the change.

Use the downloaded UTF-8 CSV template (`Group,Quota [GB]`). List each group
once. A blank limit removes an assignment. A malformed row rejects the entire
file. Values use 1,024-based units and support three decimal places. Check
`ADMIN_TOOLS_MIN_QUOTA_GB` in the web settings and the host minimum when
changing this policy. The enforcer uses exact, case-sensitive group names
with ASCII letters, digits, dot, underscore and hyphen, excluding `.` and
`..`. Unsupported names are identified in the table; do not rename a group
directory manually to force a match.

With `ADMIN_TOOLS_AUTO_SET_DEFAULT_GROUP_QUOTA=true`, deleting a known
group's limit restores `ADMIN_TOOLS_DEFAULT_GROUP_QUOTA_GB` on reconciliation.
The host timer reads the resulting state.

Quota state persistence is versioned via a `state_schema_version` field in `group-quotas.json`. The service accepts only supported schema versions and fails loudly on unknown future versions to avoid silently misapplying quotas after upgrades.
Quota edits and reconciliation share a cross-process transaction lock. Writes
use a private temporary file, synchronize it, and atomically replace the state;
there is no in-place write fallback. Failed writes, malformed state, and missing
quota fields produce an explicit error instead of resetting configured quotas.
Fix ownership or permissions before retrying. Preserve a damaged or empty legacy
file for recovery and restore it from a verified backup, or explicitly initialize
a new configuration only after confirming that no existing quotas need recovery.

## Operator checklist

- Validate connectivity to Loki, Prometheus, and Grafana from the omeroweb container.
- Restrict plugin access to authorized admin users (plugin enforces root-only access).
- Review Grafana dashboard provisioning files after monitoring configuration changes.
- Keep query timeouts and entry caps aligned with cluster scale.
- If container diagnostics are required, verify that the configured interface
  responds and that its project label matches the deployment.
- Verify `psycopg2-binary` remains installed in the OMERO.web image after image rebuilds or package updates.

### ext4 project-quota enforcement behavior

OMERO.web quota reconciliation validates the configured ManagedRepository root,
auto-creates default quota entries when configured, records configured and
pending groups in `group-quotas.json`, and reports whether the host enforcer
marker exists. The normal OMERO.web reconciliation path does not invoke
`chattr` or `setquota` directly. The host `omero-quota-enforcer` systemd
path/timer reads `group-quotas.json` and applies ext4 project quotas from the
host namespace.

During host installer updates, `scripts/install-quota-enforcer.sh` verifies
byte-level integrity (`sha256`) of `scripts/omero-quota-enforcer.sh` and
disables/removes the repo-managed quota units, their drop-ins, and their
`.wants`/`.requires` dependency links before rendering and enabling the current
service, timer, and path units from the active installation paths. Unit
rendering and defaults-file value quoting are shared through
`scripts/omero-host-service-lib.sh`, while the installed runtime enforcer
remains a standalone script. The timer schedules from activation as well as
from the last service run, so reinstalling or restarting the timer leaves a
future reconciliation trigger.
The runtime enforcer parses quota JSON once per run and validates both mapping
files before issuing kernel commands. Only direct group directories on the
target filesystem qualify. An existing alias, a conflicting assignment or an
unexpected repository root requires review. Stop the timer and path unit,
compare the configured paths and IDs with the actual filesystem, and resolve
the discrepancy before restarting. Never discard the mapping files to make
an error disappear.
The installer creates `.admin-tools` with mode `0750`, `.admin-tools/quota`
with mode `0700`, and `.admin-tools/group-quotas.json` with mode `0600`.
At runtime, `startup/10-web-bootstrap.sh` assigns the quota state file to the
non-root `omeroweb` runtime user and keeps the parent directory non-world-
writable. The host-side enforcer refuses symlinked or world-writable quota
state and mapping paths before it reads quota JSON, rewrites project mappings,
or invokes `chattr`/`setquota`.

### Applying and retiring limits

The host keeps two indexes: `/OMERO/.admin-tools/quota/projects` maps IDs to
paths and `/OMERO/.admin-tools/quota/projid` maps group names to IDs (paths
shown for the default layout). Keep both and the adjacent `projid.last-id`
counter together when restoring or moving the deployment. The counter keeps
retired IDs out of subsequent assignments.

On upgrade, the first pass initializes the counter from the existing IDs and
refreshes old retag markers. Allow time for this one-time traversal on large
repositories. Each marker records the directory identity. Replacing a
directory, even with one of the same name, triggers a new traversal.

The enforcer sets the project ID, enables inheritance for subdirectories,
and applies the block limit with `setquota -P`. It does not create missing
group directories. Removing a limit clears the directory's project
attributes and the kernel limit before retiring the matching assignment.
If cleanup fails, the mapping remains available for a retry. Check the
enforcer's service journal and the filesystem quota report for the final
result.
