FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e

# Optional: enable OS package security updates at build time
# ----------------------------------------------------------
ARG APPLY_SECURITY_HARDENING=0
RUN set -eu; \
    if [ "${APPLY_SECURITY_HARDENING}" = "1" ]; then \
        echo "Applying optional security updates (APPLY_SECURITY_HARDENING=1)..."; \
        apk upgrade --no-cache; \
    fi

COPY docker/redis-sysctl-init.sh /usr/local/bin/redis-sysctl-init
RUN addgroup -S redis-sysctl && \
    adduser -S -D -H -G redis-sysctl -s /sbin/nologin redis-sysctl && \
    chmod 0555 /usr/local/bin/redis-sysctl-init

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=1 \
    CMD test -x /usr/local/bin/redis-sysctl-init || exit 1

USER redis-sysctl

ENTRYPOINT ["/usr/local/bin/redis-sysctl-init"]
