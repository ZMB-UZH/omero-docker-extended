# Standalone OMERO Imaris worker. Only the build stage needs a C++ toolchain.
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS python-base

ARG APPLY_SECURITY_HARDENING=1
ENV TZ=UTC \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TMPDIR=/tmp \
    OMERO_TMPDIR=/tmp \
    VENV=/opt/venv

SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN set -euo pipefail; \
    apt-get update; \
    if [[ "$APPLY_SECURITY_HARDENING" == 1 ]]; then \
        apt-get upgrade -y --no-install-recommends; \
    fi; \
    apt-get install -y --no-install-recommends \
        "libedit2=$(apt-cache madison libedit2 | awk 'NR==1 {print $3}')" \
        "libstdc++6=$(apt-cache madison libstdc++6 | awk 'NR==1 {print $3}')" \
        "tzdata=$(apt-cache madison tzdata | awk 'NR==1 {print $3}')"; \
    rm -rf /var/lib/apt/lists/*

FROM python-base AS dependencies
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN set -euo pipefail; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        "curl=$(apt-cache madison curl | awk 'NR==1 {print $3}')" \
        "patch=$(apt-cache madison patch | awk 'NR==1 {print $3}')" \
        "g++=$(apt-cache madison g++ | awk 'NR==1 {print $3}')" \
        "libedit-dev=$(apt-cache madison libedit-dev | awk 'NR==1 {print $3}')" \
        "libbz2-dev=$(apt-cache madison libbz2-dev | awk 'NR==1 {print $3}')" \
        "libssl-dev=$(apt-cache madison libssl-dev | awk 'NR==1 {print $3}')"; \
    rm -rf /var/lib/apt/lists/*

ARG PIP_VERSION=26.3.1
ARG SETUPTOOLS_VERSION=84.2.1
ARG WHEEL_VERSION=0.48.0
ARG CRYPTOGRAPHY_VERSION=51.0.1
ARG URLLIB3_VERSION=2.8.1
ARG CERTIFI_VERSION=2026.11.20
ARG IDNA_VERSION=3.22
ARG REQUESTS_VERSION=2.34.2
ARG JINJA2_VERSION=3.1.6
ARG PILLOW_VERSION=13.0.0
ARG NUMPY_VERSION=2.6.0

COPY docker/install-ice-python.sh /tmp/install-ice-python.sh
RUN set -euo pipefail; \
    python -m venv "$VENV"; \
    "$VENV/bin/python" -m pip install --upgrade \
        "pip==${PIP_VERSION}" "setuptools==${SETUPTOOLS_VERSION}" "wheel==${WHEEL_VERSION}"; \
    /bin/bash /tmp/install-ice-python.sh "$VENV/bin/python"; \
    pins=(); \
    if [[ "$APPLY_SECURITY_HARDENING" == 1 ]]; then \
        pins=("cryptography==${CRYPTOGRAPHY_VERSION}" "certifi==${CERTIFI_VERSION}" \
              "idna==${IDNA_VERSION}" "requests==${REQUESTS_VERSION}" \
              "jinja2==${JINJA2_VERSION}" "urllib3==${URLLIB3_VERSION}"); \
    fi; \
    "$VENV/bin/python" -m pip install \
        "celery==5.7.0" "redis==8.2.1" "omero-py==5.23.0" \
        "pillow==${PILLOW_VERSION}" "numpy==${NUMPY_VERSION}" "${pins[@]}"; \
    "$VENV/bin/python" -m pip check

# User and license setup can run independently of the native build.
FROM python-base AS runtime
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN --network=none --mount=type=bind,source=LICENSE,target=/tmp/PROJECT-LICENSE \
    install -D -m 0644 /tmp/PROJECT-LICENSE /usr/local/share/licenses/omero-docker-extended/LICENSE
RUN set -euo pipefail; \
    groupadd --gid 10001 celery; \
    useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin celery

FROM runtime AS worker
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
COPY --from=dependencies /opt/venv /opt/venv
COPY --from=dependencies /usr/local/share/licenses/zeroc-ice /usr/local/share/licenses/zeroc-ice
COPY omero_imaris_connector /opt/venv/lib/python3.12/site-packages/omero_imaris_connector
COPY omero_plugin_common /opt/venv/lib/python3.12/site-packages/omero_plugin_common
ENV PATH="/opt/venv/bin:${PATH}"
# These applications already run multiple workers. Avoid a CPU-sized BLAS
# pool in each process; operators can override this at container startup.
ENV OPENBLAS_NUM_THREADS=1
USER celery
RUN --network=none test -r /usr/local/share/licenses/omero-docker-extended/LICENSE \
    && test -r /usr/local/share/licenses/zeroc-ice/ICE_LICENSE
RUN --network=none python -c 'import Ice, celery, omero, omero_imaris_connector, omero_plugin_common' \
    && python -m pip check

HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD /opt/venv/bin/python -c 'import celery, omero_imaris_connector, omero_plugin_common' || exit 1
