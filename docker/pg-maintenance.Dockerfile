# Shared PostgreSQL runtime and maintenance images.

FROM postgres:16.16@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084 AS postgres-base

SHELL ["/bin/bash", "-o", "pipefail", "-c"]
LABEL org.opencontainers.image.version="16.16"

# The distribution, client and entrypoint are one upstream build. Verify
# them without installing a second copy from a moving APT repository.
RUN set -euo pipefail; \
    test "${PG_VERSION}" = "16.16-1.pgdg13+1"; \
    for package in postgresql-16 postgresql-client-16; do \
        test "$(dpkg-query -W -f='${Version}' "${package}")" = "${PG_VERSION}"; \
    done; \
    gosu postgres postgres --version; \
    test -x /usr/local/bin/docker-entrypoint.sh; \
    apt-get check; \
    test -z "$(dpkg --audit)"

FROM postgres-base AS maintenance

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Optional: enable OS package security updates at build time
# ----------------------------------------------------------
ARG APPLY_SECURITY_HARDENING=0

# Install cron
# ------------
RUN set -euo pipefail; \
    apt-get update; \
    require_apt_version() { \
        local package="$1"; \
        local version=""; \
        version="$(apt-cache madison "${package}" | awk 'NR==1 {print $3}')"; \
        if [ -z "${version}" ]; then \
            echo "ERROR: Failed to resolve apt version for ${package}" >&2; \
            exit 1; \
        fi; \
        printf '%s' "${version}"; \
    }; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        "cron=$(require_apt_version cron)"; \
    if [ "${APPLY_SECURITY_HARDENING}" = "1" ]; then \
        echo "Applying optional security updates (APPLY_SECURITY_HARDENING=1)..."; \
        database_packages=(postgresql-16 postgresql-client-16 postgresql-client-common postgresql-common); \
        apt-mark hold "${database_packages[@]}"; \
        DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends; \
        apt-mark unhold "${database_packages[@]}"; \
    fi; \
    apt-get check; \
    test -z "$(dpkg --audit)"; \
    rm -rf /var/lib/apt/lists/*

# Copy the maintenance script and cron schedule
# ---------------------------------------------
COPY maintenance/postgres/pg-maintenance.sh    /usr/local/bin/pg-maintenance.sh
COPY maintenance/postgres/pg-maintenance-cron-runner /usr/local/bin/pg-maintenance-cron-runner
COPY maintenance/postgres/pg-maintenance-cron  /etc/cron.d/pg-maintenance

# Make script executable, set correct cron permissions, create log file
# ---------------------------------------------------------------------
RUN chmod 0555 /usr/local/bin/pg-maintenance.sh /usr/local/bin/pg-maintenance-cron-runner && \
    chmod 0644 /etc/cron.d/pg-maintenance && \
    touch /var/log/pg-maintenance.log

# Entrypoint: inject runtime env vars into the cron environment,
# then start cron in the foreground while tailing the log
# -------------------------------------------------------
COPY maintenance/postgres/pg-maintenance-entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0555 /usr/local/bin/entrypoint.sh

HEALTHCHECK --interval=10s --timeout=10s --start-period=10s --retries=30 \
    CMD pgrep -x cron >/dev/null || exit 1

USER postgres

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
