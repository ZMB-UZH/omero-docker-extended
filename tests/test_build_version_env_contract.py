"""Regression tests for build-time version env contracts."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml


class BuildVersionEnvContractTests(unittest.TestCase):
    """Test cases for build version env contract tests."""

    FORBIDDEN_FLOATING_IMAGE_TAGS = frozenset(
        {"latest", "stable", "edge", "main", "master", "nightly", "rolling", "current"}
    )

    @classmethod
    def setUpClass(cls) -> None:
        """Prepare shared fixtures for `BuildVersionEnvContractTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.repo_root = Path(__file__).resolve().parents[1]

    def read_text(self, relative_path: str) -> str:
        """Return `BuildVersionEnvContractTests`'s configured text fixture.

        Inputs: `relative_path`. Output: `str`.
        """
        return (self.repo_root / relative_path).read_text(encoding="utf-8")

    def assert_explicit_nonfloating_image_ref(self, image_ref: str) -> None:
        """Verify an image reference is explicit and not a floating alias.

        Inputs: `image_ref` Docker image reference. Output: fails on unpinned or floating tags.
        """
        normalized = image_ref.strip().strip("\"'")
        if normalized == "scratch":
            return
        image_without_digest = normalized.split("@", 1)[0]
        self.assertIn(":", image_without_digest, normalized)
        tag = image_without_digest.rsplit(":", 1)[-1].lower()
        self.assertNotIn(tag, self.FORBIDDEN_FLOATING_IMAGE_TAGS, normalized)

    def test_installation_paths_example_excludes_build_version_pins(self) -> None:
        """Verify installation paths example excludes build version pins.

        Inputs: repository fixtures. Output: fails on regressions in installation paths example excludes build version pins.
        """
        env_text = self.read_text("installation_paths_example.env")
        self.assertNotIn("OMERO_CLI_ZARR_VERSION=", env_text)
        self.assertNotIn("OME_ZARR_PY_VERSION=", env_text)
        self.assertNotIn("BIOFORMATS2RAW_VERSION=", env_text)
        self.assertNotIn("BIOFORMATS2RAW_SHA256=", env_text)
        self.assertNotIn("TIFFFILE_VERSION=", env_text)
        self.assertNotIn("BIOFORMATS_VERSION=", env_text)
        self.assertNotIn("BIOFORMATS_SHA256=", env_text)

    def test_omeroserver_example_defines_native_zarr_build_versions(self) -> None:
        """Verify omeroserver example defines native Zarr build versions.

        Inputs: repository fixtures. Output: fails on regressions in omeroserver example defines native Zarr build versions.
        """
        env_text = self.read_text("env/omeroserver_example.env")
        self.assertIn("OMERO_DROPBOX_VERSION=5.7.0", env_text)
        self.assertIn("OMERO_CLI_HOST=localhost", env_text)
        self.assertIn("OMERO_CLI_PORT=4064", env_text)
        self.assertIn("OMERO_SERVER_HOST_PORT=4064", env_text)
        self.assertIn("OMERO_JOB_SERVICE_HOST=localhost", env_text)
        self.assertIn("OMERO_JOB_SERVICE_PORT=4064", env_text)
        self.assertIn("OMERO_CLI_ZARR_VERSION=0.9.0", env_text)
        self.assertIn("OME_ZARR_PY_VERSION=0.21.0", env_text)
        self.assertIn("BIOFORMATS2RAW_VERSION=0.14.0", env_text)
        self.assertIn(
            "BIOFORMATS2RAW_SHA256=08a8aae58e8e673403d96c54c56ee77c41ef2c706516528f051db00bd1c58c1e",
            env_text,
        )
        self.assertIn(
            "2026.3.3 is the newest compatible release",
            env_text,
        )
        self.assertIn("TIFFFILE_VERSION=2026.3.3", env_text)
        self.assertIn("WEB_TIFFFILE_VERSION=2026.12.12", env_text)
        self.assertIn("BIOFORMATS_VERSION=9.0.0", env_text)
        self.assertIn(
            "BIOFORMATS_SHA256=3bcb9913d433d1afe7c5b4954ab709d2f323f2f605982d30987d017e73a6e4fb",
            env_text,
        )

    def test_compose_requires_build_versions_from_omeroserver_env(self) -> None:
        """Verify compose requires build versions from omeroserver env.

        Inputs: repository fixtures. Output: fails on regressions in compose requires build versions from omeroserver env.
        """
        compose_text = self.read_text("docker-compose.yml")
        self.assertIn(
            'OMERO_DROPBOX_VERSION: "${OMERO_DROPBOX_VERSION:?Set OMERO_DROPBOX_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'OMERO_CLI_ZARR_VERSION: "${OMERO_CLI_ZARR_VERSION:?Set OMERO_CLI_ZARR_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'OME_ZARR_PY_VERSION: "${OME_ZARR_PY_VERSION:?Set OME_ZARR_PY_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'BIOFORMATS2RAW_VERSION: "${BIOFORMATS2RAW_VERSION:?Set BIOFORMATS2RAW_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'BIOFORMATS2RAW_SHA256: "${BIOFORMATS2RAW_SHA256:?Set BIOFORMATS2RAW_SHA256 in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'TIFFFILE_VERSION: "${TIFFFILE_VERSION:?Set TIFFFILE_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'TIFFFILE_VERSION: "${WEB_TIFFFILE_VERSION:-${TIFFFILE_VERSION:?Set TIFFFILE_VERSION in env/omeroserver.env}}"',
            compose_text,
        )
        self.assertIn(
            'BIOFORMATS_VERSION: "${BIOFORMATS_VERSION:?Set BIOFORMATS_VERSION in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            'BIOFORMATS_SHA256: "${BIOFORMATS_SHA256:?Set BIOFORMATS_SHA256 in env/omeroserver.env}"',
            compose_text,
        )
        self.assertIn(
            "${OMERO_SERVER_HOST_PORT:?Set OMERO_SERVER_HOST_PORT in env/omeroserver.env}:${OMERO_CLI_PORT:?Set OMERO_CLI_PORT in env/omeroserver.env}",
            compose_text,
        )

    def test_figure_version_is_shared_by_both_images_and_installer(self) -> None:
        """Keep the web app and export script on the operator-selected release.

        Inputs: Compose, Dockerfiles and installer. Output: shared version contract.
        """
        services = yaml.safe_load(self.read_text("docker-compose.yml"))["services"]
        expression = (
            "${OMERO_FIGURE_VERSION:?Set OMERO_FIGURE_VERSION in env/omeroserver.env}"
        )
        self.assertEqual(
            services["omeroserver"]["build"]["args"]["OME_OMERO_FIGURE_REF"],
            expression,
        )
        self.assertEqual(
            services["omeroweb"]["build"]["args"]["OMERO_FIGURE_VERSION"],
            expression,
        )
        server = self.read_text("docker/omero-server.Dockerfile")
        web = self.read_text("docker/omero-web.Dockerfile")
        self.assertIn("ARG OME_OMERO_FIGURE_REF\n", server)
        self.assertNotIn("ARG OME_OMERO_FIGURE_REF=", server)
        self.assertIn("ARG OMERO_FIGURE_VERSION\n", web)
        self.assertIn('"omero-figure==${OMERO_FIGURE_VERSION}"', web)
        for dockerfile in (server, web):
            self.assertIn(
                "OMERO_FIGURE_VERSION must be provided from env/omeroserver.env",
                dockerfile,
            )
        installer = self.read_text("installation/installation_script.sh")
        self.assertIn(
            "Missing required configuration variable OMERO_FIGURE_VERSION in ${server_env_source}",
            installer,
        )
        self.assertIn("        OMERO_FIGURE_VERSION\n", installer)
        self.assertIn("OMERO_FIGURE_VERSION=${OMERO_FIGURE_VERSION}\n", installer)
        self.assertIn(
            "OMERO_FIGURE_VERSION=9.1.0\n",
            self.read_text("env/omeroserver_example.env"),
        )

    def test_compose_pins_monitoring_and_management_image_versions(self) -> None:
        """Verify compose pins monitoring and management image versions.

        Inputs: repository fixtures. Output: fails on regressions in compose pins monitoring and management image versions.
        """
        compose_text = self.read_text("docker-compose.yml")
        self.assertIn('image: "portainer/portainer-ce:2.45.6-alpine"', compose_text)
        self.assertIn('image: "grafana/alloy:v1.23.0"', compose_text)
        self.assertIn('image: "prom/prometheus:v3.17.0"', compose_text)
        self.assertIn('image: "prom/blackbox-exporter:v0.30.0"', compose_text)
        self.assertIn('image: "prom/node-exporter:v1.13.1"', compose_text)
        self.assertIn(
            'image: "prometheuscommunity/postgres-exporter:v0.21.1"',
            compose_text,
        )
        self.assertIn('image: "oliver006/redis_exporter:v1.101.1-alpine"', compose_text)
        self.assertIn('image: "redis:8.12.2-alpine"', compose_text)
        self.assertIn('image: "ghcr.io/google/cadvisor:0.62.0"', compose_text)
        self.assertIn('image: "grafana/loki:3.7.11"', compose_text)
        self.assertIn('image: "grafana/grafana:13.4.1"', compose_text)
        self.assertIn('image: "ollama/ollama:0.40.26"', compose_text)
        self.assertNotIn("portainer/portainer-ce:2.39.0-alpine", compose_text)
        self.assertNotIn("grafana/alloy:v1.17.1", compose_text)
        self.assertNotIn("prom/prometheus:v3.12.0", compose_text)
        self.assertNotIn("prom/node-exporter:v1.11.1", compose_text)
        self.assertNotIn("prometheuscommunity/postgres-exporter:v0.19.1", compose_text)
        self.assertNotIn("oliver006/redis_exporter:v1.86.0-alpine", compose_text)
        self.assertNotIn("redis:8.6.4-alpine", compose_text)
        self.assertNotIn("ghcr.io/google/cadvisor:0.60.3", compose_text)
        self.assertNotIn("grafana/loki:3.6.7", compose_text)
        self.assertNotIn("grafana/grafana:13.1.0", compose_text)
        self.assertNotIn("ollama/ollama:0.32.2", compose_text)

    def test_portainer_management_surface_is_https_only_and_hardened(self) -> None:
        """Verify Portainer is default-on, HTTPS-only, and container-hardened.

        Inputs: repository fixtures. Output: fails on regressions in Portainer
        exposure, Docker socket access, or hardened runtime options.
        """

        compose_text = self.read_text("docker-compose.yml")
        portainer_service = compose_text.split("\n  portainer:\n", 1)[1].split(
            "\n  loki:\n", 1
        )[0]
        prometheus_text = self.read_text("monitoring/prometheus/prometheus.yml")
        dot_env_text = self.read_text(".env_example")

        self.assertNotIn("profiles:", portainer_service)
        self.assertIn(
            '- "${PORTAINER_HOST_BIND:-0.0.0.0}:9443:9443"',
            portainer_service,
        )
        self.assertNotIn(":9000", portainer_service)
        self.assertIn("--http-disabled", portainer_service)
        self.assertIn("--bind-https=:9443", portainer_service)
        self.assertIn("--tunnel-addr=127.0.0.1", portainer_service)
        self.assertIn("--csp", portainer_service)
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock:ro", portainer_service)
        self.assertIn("read_only: true", portainer_service)
        self.assertIn("init: true", portainer_service)
        self.assertIn("- /tmp:size=64m,mode=1777", portainer_service)
        self.assertIn("cap_drop:", portainer_service)
        self.assertIn("- ALL", portainer_service)
        self.assertIn("no-new-privileges:true", portainer_service)
        self.assertIn(
            '["CMD", "/bin/busybox", "nc", "-z", "-w", "2", "127.0.0.1", "9443"]',
            portainer_service,
        )
        self.assertNotIn("https://localhost:9443", portainer_service)
        self.assertIn("PORTAINER_HOST_BIND=0.0.0.0", dot_env_text)
        self.assertIn(
            "https://portainer:9443/api/system/status",
            prometheus_text,
        )
        self.assertNotIn("portainer:9000/api/system/status", prometheus_text)

    def test_alloy_persists_runtime_positions(self) -> None:
        """Verify alloy persists runtime positions.

        Inputs: repository fixtures. Output: fails on regressions in alloy persists runtime positions.
        """
        compose_text = self.read_text("docker-compose.yml")
        alloy_service = compose_text.split("\n  alloy:\n", 1)[1].split(
            "\n  prometheus:\n", 1
        )[0]
        self.assertIn("--disable-reporting", alloy_service)
        self.assertIn("--storage.path=/data-alloy", compose_text)
        self.assertIn(
            "${ALLOY_DATA_PATH:?Set ALLOY_DATA_PATH (run installation/installation_script.sh)}:/data-alloy:rw",
            alloy_service,
        )
        self.assertIn(
            "${OMERO_SERVER_LOGS_PATH:?Set OMERO_SERVER_LOGS_PATH (run installation/installation_script.sh)}:/logs/omeroserver:ro",
            alloy_service,
        )
        self.assertIn(
            "${OMERO_WEB_LOGS_PATH:?Set OMERO_WEB_LOGS_PATH (run installation/installation_script.sh)}:/logs/omeroweb:ro",
            alloy_service,
        )
        self.assertIn(
            "${OMERO_WEB_SUPERVISOR_LOGS_PATH:?Set OMERO_WEB_SUPERVISOR_LOGS_PATH (run installation/installation_script.sh)}:/logs/omeroweb-supervisor:ro",
            alloy_service,
        )
        self.assertNotIn(
            "${OMERO_SERVER_LOGS_PATH:?Set OMERO_SERVER_LOGS_PATH (run installation/installation_script.sh)}:/opt/omero/server/OMERO.server/var/log:ro",
            alloy_service,
        )

    def test_installation_script_manages_alloy_data_path_contract(self) -> None:
        """Verify the installation script manages alloy data path contract execution contract.

        Inputs: repository fixtures. Output: fails on regressions when installation script manages alloy data path contract accepts unsafe input.
        """
        script_text = self.read_text("installation/installation_script.sh")
        self.assertIn('ALLOY_DATA_PATH="${OMERO_DATA_PATH%/}/alloy_data"', script_text)
        self.assertIn(
            'ALLOY_IMAGE="$(resolve_service_image_from_compose_or_die "${COMPOSE_FILE}" "alloy")',
            script_text,
        )
        self.assertIn(
            'ALLOY_UID="$(discover_container_default_id_or_die "${ALLOY_IMAGE}" "-u")',
            script_text,
        )
        self.assertIn(
            'chown_tree_or_die "${ALLOY_DATA_PATH}" "Alloy data directory" "${ALLOY_UID}" "${ALLOY_GID}"',
            script_text,
        )

    def test_installation_script_manages_portainer_data_path_contract(self) -> None:
        """Verify installer prepares Portainer data with image runtime ownership.

        Inputs: repository fixtures. Output: fails on regressions in Portainer
        UID/GID discovery or data-directory ownership preparation.
        """

        script_text = self.read_text("installation/installation_script.sh")
        self.assertIn('PORTAINER_UID="${PORTAINER_UID:-}"', script_text)
        self.assertIn('PORTAINER_GID="${PORTAINER_GID:-}"', script_text)
        self.assertIn('PORTAINER_IMAGE="${PORTAINER_IMAGE:-}"', script_text)
        self.assertIn(
            'PORTAINER_IMAGE="$(resolve_service_image_from_compose_or_die "${COMPOSE_FILE}" "portainer")',
            script_text,
        )
        self.assertIn(
            'PORTAINER_UID="$(discover_container_default_id_or_die "${PORTAINER_IMAGE}" "-u")',
            script_text,
        )
        self.assertIn(
            'PORTAINER_GID="$(discover_container_default_id_or_die "${PORTAINER_IMAGE}" "-g")',
            script_text,
        )
        self.assertIn(
            'chown_tree_or_die "${PORTAINER_DATA_PATH}" "Portainer data directory" "${PORTAINER_UID}" "${PORTAINER_GID}"',
            script_text,
        )

    def test_zarr_reader_artifacts_match_and_verify_before_installation(self) -> None:
        """Require identical, checksum-verified Zarr readers in both images.

        Inputs: Dockerfiles and the example version contract. Output: rejects
        divergent pins or downloads installed without integrity verification.
        """
        pins = []
        for service, directory in (
            ("server", "/tmp"),  # nosec B108 -- Dockerfile text fixture; no I/O at this path.
            ("web", "/opt/omero/web/zarr-jar-upgrade"),
        ):
            text = self.read_text(f"docker/omero-{service}.Dockerfile")
            args = dict(re.findall(r"^ARG (\w+)=(\S+)$", text, re.M))
            urls = dict(
                re.findall(r'^\s*(OMEZARR_URL|JZARR_URL)="([^"]+)";', text, re.M)
            )
            self.assertEqual(
                urls,
                {
                    "OMEZARR_URL": (
                        "https://maven.scijava.org/content/groups/public/ome/OMEZarrReader/"
                        "${OMEZARR_READER_VERSION}/OMEZarrReader-${OMEZARR_READER_VERSION}.jar"
                    ),
                    "JZARR_URL": (
                        "https://repo1.maven.org/maven2/dev/zarr/jzarr/"
                        "${JZARR_VERSION}/jzarr-${JZARR_VERSION}.jar"
                    ),
                },
            )
            pins.append(
                {
                    key: args[key]
                    for key in (
                        "OMEZARR_READER_VERSION",
                        "OMEZARR_READER_SHA256",
                        "JZARR_VERSION",
                        "JZARR_SHA256",
                    )
                }
            )
            for artifact, checksum in (
                ("OMEZarrReader.jar", "OMEZARR_READER_SHA256"),
                ("jzarr.jar", "JZARR_SHA256"),
            ):
                with self.subTest(service=service, artifact=artifact):
                    self.assertRegex(args[checksum], r"^[a-f0-9]{64}$")
                    download = f"curl -fsSL -o {directory}/{artifact}"
                    verify = (
                        f"printf '%s  %s\\n' \"${{{checksum}}}\" "
                        f"{directory}/{artifact} | sha256sum -c -;"
                    )
                    self.assertIn(download, text)
                    self.assertIn(verify, text)
                    self.assertLess(text.index(download), text.index(verify))
        self.assertEqual(pins[0], pins[1])
        self.assertIn(
            f"JZARR_VERSION={pins[0]['JZARR_VERSION']}\n",
            self.read_text("env/omeroserver_example.env"),
        )

    def test_compose_images_are_explicitly_tagged_and_never_floating(self) -> None:
        """Verify compose images are explicitly tagged and never floating.

        Inputs: repository fixtures. Output: fails on regressions in compose images are explicitly tagged and never floating.
        """
        compose_text = self.read_text("docker-compose.yml")
        image_refs = re.findall(r"^\s*image:\s*[\"']?([^\"'\n#]+)", compose_text, re.M)

        self.assertTrue(image_refs)
        for image_ref in image_refs:
            self.assert_explicit_nonfloating_image_ref(image_ref)

    def test_dockerfile_bases_are_explicitly_tagged_and_never_floating(self) -> None:
        """Verify Dockerfile bases are explicitly tagged and never floating.

        Inputs: repository fixtures. Output: fails on regressions in Dockerfile base image pinning.
        """
        for dockerfile_path in sorted((self.repo_root / "docker").glob("*.Dockerfile")):
            dockerfile_text = dockerfile_path.read_text(encoding="utf-8")
            from_directives = re.findall(
                r"^[ \t]*FROM[ \t]+([^\s#]+)(?:[ \t]+AS[ \t]+([^\s#]+))?",
                dockerfile_text,
                re.M | re.I,
            )
            self.assertTrue(from_directives, str(dockerfile_path))
            local_stages: set[str] = set()
            for image_ref, stage in from_directives:
                with self.subTest(dockerfile=dockerfile_path.name, image_ref=image_ref):
                    if image_ref.casefold() not in local_stages:
                        self.assert_explicit_nonfloating_image_ref(image_ref)
                if stage:
                    local_stages.add(stage.casefold())

    def test_workflow_container_images_are_explicitly_tagged_and_never_floating(
        self,
    ) -> None:
        """Verify workflow container images are explicitly tagged and never floating.

        Inputs: repository fixtures. Output: fails on regressions in workflow container pinning.
        """
        for workflow_path in sorted(
            (self.repo_root / ".github" / "workflows").glob("*")
        ):
            if workflow_path.suffix not in {".yml", ".yaml"}:
                continue
            workflow_text = workflow_path.read_text(encoding="utf-8")
            image_refs = re.findall(r"^\s*image:\s*([^\s#]+)", workflow_text, re.M)
            for image_ref in image_refs:
                with self.subTest(workflow=workflow_path.name, image_ref=image_ref):
                    self.assert_explicit_nonfloating_image_ref(image_ref)

    def test_alpine_325_base_images_use_current_verified_digest(self) -> None:
        """Verify Alpine 3.25 base images use current verified digest.

        Inputs: repository fixtures. Output: fails on regressions in Alpine 3.25 base images use current verified digest.
        """
        expected_from = (
            "FROM alpine:3.25.1@"
            "sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e"
        )
        for relative_path in (
            "docker/firewall-bouncer.Dockerfile",
            "docker/internal-tls.Dockerfile",
            "docker/path-usage-exporter.Dockerfile",
            "docker/redis-sysctl-init.Dockerfile",
        ):
            with self.subTest(relative_path=relative_path):
                dockerfile_text = self.read_text(relative_path)
                self.assertIn(expected_from, dockerfile_text)
                self.assertNotIn(
                    "sha256:5b10f432ef3da1b8d4c7eb6c487f2f5a8f096bc91145e68878dd4a5019afde11",
                    dockerfile_text,
                )

    def test_worker_build_keeps_native_compilers_out_of_runtime(self) -> None:
        """Inputs: worker recipe. Output: pinned Python, isolated native build and runtime probe."""
        worker = self.read_text("docker/omero-celery-worker.Dockerfile")
        self.assertIn(
            "FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS python-base",
            worker,
        )
        base, rest = worker.split("FROM python-base AS dependencies")
        build, rest = rest.split("FROM python-base AS runtime")
        runtime, final = rest.split("FROM runtime AS worker")
        for stage in (base, build, runtime, final):
            self.assertIn(
                'SHELL ["/bin/bash", "-o", "pipefail", "-c"]', stage.split("RUN ", 1)[0]
            )
        self.assertIn(
            "COPY docker/install-ice-python.sh /tmp/install-ice-python.sh", build
        )
        self.assertIn('/bin/bash /tmp/install-ice-python.sh "$VENV/bin/python"', build)
        self.assertIn("ARG NUMPY_VERSION=2.6.0", build)
        for package in ("omero_imaris_connector", "omero_plugin_common"):
            self.assertIn(
                f"COPY {package} /opt/venv/lib/python3.12/site-packages/{package}",
                final,
            )
        for package in ("libssl-dev", "libedit-dev", "libbz2-dev", "g++"):
            self.assertIn(f'"{package}=', build)
            self.assertNotIn(f'"{package}=', base + runtime + final)
        self.assertIn("useradd --uid 10001 --gid 10001", runtime)
        self.assertIn(
            "/usr/local/share/licenses/omero-docker-extended/LICENSE", runtime
        )
        self.assertNotIn("COPY --from=dependencies", runtime)
        self.assertNotIn("add-apt-repository", worker)
        self.assertIn("COPY --from=dependencies /opt/venv /opt/venv", final)
        runtime_user = final.rsplit("\nUSER ", 1)[1]
        self.assertTrue(runtime_user.startswith("celery\n"))
        self.assertIn("RUN --network=none python -c 'import Ice", runtime_user)

    def test_postgres_shared_stage_pins_verified_base_and_packages(self) -> None:
        """Verify the PostgreSQL runtime and maintenance builds share validated inputs.

        Inputs: repository Dockerfile. Output: fails on base or package drift.
        """

        dockerfile_text = self.read_text("docker/pg-maintenance.Dockerfile")
        self.assertIn(
            "FROM postgres:16.16@"
            "sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084"
            " AS postgres-base\n",
            dockerfile_text,
        )
        runtime, _, maintenance = dockerfile_text.partition(
            "\nFROM postgres-base AS maintenance\n"
        )
        self.assertTrue(maintenance)
        self.assertNotIn("apt-get install", runtime)
        for check in (
            'test "${PG_VERSION}" = "16.16-1.pgdg13+1"',
            "for package in postgresql-16 postgresql-client-16;",
            "dpkg-query -W",
            "gosu postgres postgres --version",
            "test -x /usr/local/bin/docker-entrypoint.sh",
            "dpkg --audit",
        ):
            with self.subTest(check=check):
                self.assertIn(check, runtime)

    def test_postgres_runtime_images_match_maintenance_version(self) -> None:
        """Verify both databases build the same stage without tag collisions.

        Inputs: parsed Compose model. Output: verifies the three build targets.
        """

        services = yaml.safe_load(self.read_text("docker-compose.yml"))["services"]
        recipe = {
            "context": ".",
            "dockerfile": "docker/pg-maintenance.Dockerfile",
        }
        for service, image in (
            ("database", "omero-postgres:16.16"),
            ("database_plugin", "omero-postgres-plugin:16.16"),
        ):
            with self.subTest(service=service):
                self.assertEqual(services[service]["image"], image)
                self.assertEqual(
                    services[service]["build"], {**recipe, "target": "postgres-base"}
                )
        self.assertEqual(
            services["pg-maintenance"]["build"], {**recipe, "target": "maintenance"}
        )

    def test_web_lock_and_source_patches_match_the_base_release(self) -> None:
        """Require the exact package release and patch after all pip installs.

        Inputs: pinned web Dockerfile and runtime requirements. Output: fails
        if the base release, runtime lock, or patch order diverges.
        """
        dockerfile = self.read_text("docker/omero-web.Dockerfile")
        base = next(
            line
            for line in dockerfile.splitlines()
            if line.startswith("FROM openmicroscopy/omero-web-standalone:")
        )
        release = base.split(":", 1)[1].split("@", 1)[0].split("-", 1)[0]
        for suffix in ("in", "txt"):
            with self.subTest(suffix=suffix):
                requirements = self.read_text(
                    f"docker/runtime/web/requirements.{suffix}"
                )
                self.assertEqual(
                    [
                        line
                        for line in requirements.splitlines()
                        if line.startswith("omero-web==")
                    ],
                    [f"omero-web=={release}"],
                )

        capture = dockerfile.index("> /opt/setup/.omero-web-base-version")
        verify = dockerfile.index(
            '[[ "${INSTALLED_WEB_VERSION}" != "${BASE_WEB_VERSION}" ]]'
        )
        self.assertLess(capture, dockerfile.index(" -m pip install "))
        self.assertLess(dockerfile.rindex(" -m pip install "), verify)
        for adapter in ("api_servers", "logo_context", "webgateway"):
            with self.subTest(adapter=adapter):
                self.assertLess(
                    verify,
                    dockerfile.index(f'/bin/python" /tmp/patch_omeroweb_{adapter}.py'),
                )
        self.assertLess(verify, dockerfile.index("# Patch omero-py TempFileManager"))

    def test_omero_base_images_use_current_verified_digests(self) -> None:
        """Verify OMERO base images use current verified digests.

        Inputs: repository fixtures. Output: fails on regressions in OMERO base image pins.
        """
        expected_from_by_path = {
            "docker/omero-server.Dockerfile": (
                "FROM openmicroscopy/omero-server:5.6.18-1@"
                "sha256:e9e06e654cac68836fe772286ef6f73e009dc615894ba321653852bf62f7f0ad"
            ),
            "docker/omero-web.Dockerfile": (
                "FROM openmicroscopy/omero-web-standalone:5.33.4@"
                "sha256:734fa8fdb9861ce17ee78289e513e01280a95cf4b123b829a116d285798ab86a"
            ),
        }
        for relative_path, expected_from in expected_from_by_path.items():
            with self.subTest(relative_path=relative_path):
                dockerfile_text = self.read_text(relative_path)
                self.assertIn(expected_from, dockerfile_text)
        self.assertIn(
            expected_from_by_path["docker/omero-server.Dockerfile"]
            + " AS omero-client",
            self.read_text("docker/omero-web.Dockerfile"),
        )

    def test_omero_python_api_pin_matches_updated_server_stack(self) -> None:
        """Verify OMERO Python API pins match the updated OMERO server stack.

        Inputs: repository fixtures. Output: fails on stale omero-py pins.
        """
        expected_pin = '"omero-py==5.23.0"'
        web_dockerfile_text = self.read_text("docker/omero-web.Dockerfile")
        worker_dockerfile_text = self.read_text("docker/omero-celery-worker.Dockerfile")
        server_dockerfile_text = self.read_text("docker/omero-server.Dockerfile")

        self.assertIn(expected_pin, web_dockerfile_text)
        self.assertIn(
            expected_pin,
            worker_dockerfile_text,
        )
        self.assertIn(expected_pin, server_dockerfile_text)
        for package_pin in (
            "django==5.2.20",
            "matplotlib==3.11.2",
            "pytest==9.2.0",
            "portalocker==4.5.0",
            "psycopg2-binary==2.9.13",
            "celery==5.7.0",
            "redis==8.2.1",
            "django-redis==7.0.0",
            "omero-fpbioimage==0.4.1",
            "omero-gallery==3.4.3",
            "omero-parade==0.2.4",
            "omero-web-zarr==0.1.1",
        ):
            with self.subTest(package_pin=package_pin):
                self.assertIn(package_pin, web_dockerfile_text)
        self.assertIn('"redis==8.2.1"', worker_dockerfile_text)
        self.assertIn("pytest==9.2.0", server_dockerfile_text)
        self.assertNotIn("redis==5.0.8", web_dockerfile_text)
        self.assertNotIn("redis==5.0.8", worker_dockerfile_text)
        self.assertNotIn("pytest==7.4.4", server_dockerfile_text)
        self.assertNotIn("django-redis>=", web_dockerfile_text)

    def test_omero_image_direct_python_dependencies_are_exactly_pinned(self) -> None:
        """Verify direct image dependencies cannot resolve to changing versions.

        Inputs: repository fixtures. Output: verifies exact package and temporary
        directory defaults in every OMERO application image.
        """
        server_text = self.read_text("docker/omero-server.Dockerfile")
        web_text = self.read_text("docker/omero-web.Dockerfile")
        worker_text = self.read_text("docker/omero-celery-worker.Dockerfile")

        common_version_args = (
            "ARG PIP_VERSION=26.3.1",
            "ARG SETUPTOOLS_VERSION=84.2.1",
            "ARG WHEEL_VERSION=0.48.0",
            "ARG CRYPTOGRAPHY_VERSION=51.0.1",
            "ARG URLLIB3_VERSION=2.8.1",
            "ARG CERTIFI_VERSION=2026.11.20",
            "ARG IDNA_VERSION=3.22",
            "ARG REQUESTS_VERSION=2.34.2",
            "ARG JINJA2_VERSION=3.1.6",
        )
        for dockerfile_text in (server_text, web_text, worker_text):
            for version_arg in common_version_args:
                with self.subTest(version_arg=version_arg):
                    self.assertIn(version_arg, dockerfile_text)
            self.assertIn("TMPDIR=/tmp", dockerfile_text)
            self.assertIn("OMERO_TMPDIR=/tmp", dockerfile_text)

        for version_arg in (
            "ARG PYOPENSSL_VERSION=26.5.1",
            "ARG REPORTLAB_VERSION=5.2.0",
            "ARG MARKDOWN_VERSION=3.11",
            "ARG OMERO_CLI_RENDER_VERSION=0.8.1",
            "ARG OMERO_METADATA_VERSION=0.14.0",
            "ARG OMERO_CLI_DUPLICATE_VERSION=0.4.0",
            "ARG OMERO_RDF_VERSION=0.7.2",
        ):
            with self.subTest(version_arg=version_arg):
                self.assertIn(version_arg, server_text)

        self.assertIn("ARG PYOPENSSL_VERSION=26.5.1", web_text)
        self.assertNotRegex(
            "\n".join((server_text, web_text, worker_text)),
            r"(?m)^\s+(pip|setuptools|wheel|cryptography|urllib3|certifi|idna|requests|jinja2)(?:\s+\\)?$",
        )
        self.assertNotRegex(
            server_text,
            r"(?m)^\s+(reportlab|markdown|omero-cli-render|omero-metadata|omero-cli-duplicate|omero-rdf)(?:\s+\\|;)?$",
        )

    def test_omeroserver_dockerfile_fails_closed_without_dropbox_version(self) -> None:
        """Confirm omeroserver dockerfile fails closed without dropbox version exposes the expected failure.

        Inputs: repository fixtures. Output: fails on regressions in omeroserver dockerfile fails closed without dropbox version.
        """
        dockerfile_text = self.read_text("docker/omero-server.Dockerfile")
        self.assertIn("ARG OMERO_DROPBOX_VERSION\n", dockerfile_text)
        self.assertIn("ARG TIFFFILE_VERSION\n", dockerfile_text)
        self.assertIn("ARG BIOFORMATS_SHA256\n", dockerfile_text)
        self.assertNotIn("ARG OMERO_DROPBOX_VERSION=", dockerfile_text)
        self.assertNotIn("ARG TIFFFILE_VERSION=", dockerfile_text)
        self.assertNotIn("ARG BIOFORMATS_SHA256=", dockerfile_text)
        self.assertIn(
            "OMERO_DROPBOX_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "TIFFFILE_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "BIOFORMATS_SHA256 must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn('"omero-dropbox==${OMERO_DROPBOX_VERSION}"', dockerfile_text)
        self.assertIn('"tifffile==${TIFFFILE_VERSION}"', dockerfile_text)
        self.assertIn(
            '"${VENV_DIR}/bin/python" -c "import fsDropBox, fsMonitorServer"',
            dockerfile_text,
        )

    def test_omeroweb_dockerfile_fails_closed_without_version_args(self) -> None:
        """Confirm omeroweb dockerfile fails closed without version args exposes the expected failure.

        Inputs: repository fixtures. Output: fails on regressions in omeroweb dockerfile fails closed without version args.
        """
        dockerfile_text = self.read_text("docker/omero-web.Dockerfile")
        self.assertIn("ARG OMERO_CLI_ZARR_VERSION\n", dockerfile_text)
        self.assertIn("ARG OME_ZARR_PY_VERSION\n", dockerfile_text)
        self.assertIn("ARG BIOFORMATS2RAW_VERSION\n", dockerfile_text)
        self.assertIn("ARG BIOFORMATS2RAW_SHA256\n", dockerfile_text)
        self.assertIn("ARG TIFFFILE_VERSION\n", dockerfile_text)
        self.assertNotIn("ARG OMERO_CLI_ZARR_VERSION=", dockerfile_text)
        self.assertNotIn("ARG OME_ZARR_PY_VERSION=", dockerfile_text)
        self.assertNotIn("ARG BIOFORMATS2RAW_VERSION=", dockerfile_text)
        self.assertNotIn("ARG BIOFORMATS2RAW_SHA256=", dockerfile_text)
        self.assertNotIn("ARG TIFFFILE_VERSION=", dockerfile_text)
        self.assertIn(
            "OMERO_CLI_ZARR_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "OME_ZARR_PY_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "BIOFORMATS2RAW_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "BIOFORMATS2RAW_SHA256 must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn(
            "TIFFFILE_VERSION must be provided from env/omeroserver.env",
            dockerfile_text,
        )
        self.assertIn('"tifffile==${TIFFFILE_VERSION}"', dockerfile_text)

    def test_omeroweb_uses_isolated_supported_bioformats2raw_java(self) -> None:
        """Verify bioformats2raw runs on Java 17 without changing the image-wide Java default.

        Inputs: Dockerfile and launcher fixtures. Output: fails on converter runtime regressions.
        """
        dockerfile_text = self.read_text("docker/omero-web.Dockerfile")
        launcher_text = self.read_text("docker/bioformats2raw-launcher.sh")

        self.assertIn("java-17-openjdk-headless", dockerfile_text)
        self.assertIn(
            'BASE_JAVA="$(readlink -e "$(command -v java)")"',
            dockerfile_text,
        )
        self.assertIn('alternatives --set java "${BASE_JAVA}"', dockerfile_text)
        self.assertIn(
            "java -version 2>&1 | grep -F '1.8.0' >/dev/null",
            dockerfile_text,
        )
        self.assertIn(
            "COPY docker/bioformats2raw-launcher.sh /tmp/bioformats2raw-launcher.sh",
            dockerfile_text,
        )
        self.assertIn(
            "install -o root -g root -m 0755 /tmp/bioformats2raw-launcher.sh "
            "/usr/local/bin/bioformats2raw",
            dockerfile_text,
        )
        self.assertNotIn("ENV JAVA_HOME=", dockerfile_text)
        self.assertIn('readonly java_home="/usr/lib/jvm/jre-17-openjdk"', launcher_text)
        self.assertIn('export JAVA_HOME="${java_home}"', launcher_text)
        self.assertIn('exec "${converter}" "$@"', launcher_text)

    def test_server_startup_edits_reuse_verified_native_layers(self) -> None:
        """Inputs: server Dockerfile. Output: conversion built before use and runtime scripts copied last."""
        build = self.read_text("docker/omero-server.Dockerfile")
        self.assertLess(
            build.index("COPY --chmod=0555 startup/51-install-imarisconvert.sh"),
            build.index("/startup/51-install-imarisconvert.sh --install-build-time"),
        )
        final = build.index("/bin/bash /tmp/remove-build-dependencies.sh")
        for path in (
            "10-server-bootstrap.sh",
            "50-config.py",
            "50-install-omero-downloader.sh",
            "60-database.py",
            "healthcheck-omeroserver.sh",
            "omero_health.py",
        ):
            with self.subTest(path=path):
                self.assertGreater(build.index(f"startup/{path} "), final)
        self.assertGreater(build.index("COPY docker/omero-server-entrypoint.sh"), final)
        self.assertNotRegex(
            build, r"\\\n\s*\n", "empty continuation absorbs the next instruction"
        )
        self.assertIn(
            "RUN --network=none /startup/50-install-omero-downloader.sh", build
        )

    def test_web_dependency_layers_survive_plugin_changes(self) -> None:
        """Inputs: web build steps. Output: plugin edits reuse native dependencies."""
        build = self.read_text("docker/omero-web.Dockerfile")
        inputs = (
            "omeroweb_omp_plugin",
            "omeroweb_import",
            "omeroweb_tools",
            "omeroweb_admin_tools",
            "omero_imaris_connector",
            "omero_plugin_common",
            "omero_web_zarr",
            "docs/help",
            "third_party",
        )
        first = min(build.index(f"COPY {source} ") for source in inputs)
        last = max(build.index(f"COPY {source} ") for source in inputs)
        for boundary in (
            "--requirement /tmp/requirements-runtime-web.txt",
            "--profile client-plugin",
            "/bin/bash /tmp/install-ice-python.sh",
            "/bin/bash /tmp/remove-build-dependencies.sh",
        ):
            with self.subTest(boundary=boundary):
                self.assertLess(build.index(boundary), first)
        self.assertLess(last, build.index("omero web syncmedia"))
        self.assertNotIn("source=.,", build[:first])
        self.assertNotIn("COPY . ", build[:first])
        self.assertNotRegex(
            build, r"\\\n\s*\n", "empty continuation absorbs the next instruction"
        )

    def test_omeroweb_dockerfile_installs_single_pinned_vizarr_build(self) -> None:
        """Verify omeroweb dockerfile installs single pinned Vizarr build.

        Inputs: repository fixtures. Output: fails on regressions in Vizarr static install guard.
        """
        dockerfile_text = self.read_text("docker/omero-web.Dockerfile")

        self.assertIn("COPY third_party /tmp/third_party", dockerfile_text)
        self.assertIn("find /tmp/third_party -mindepth 1 -maxdepth 1", dockerfile_text)
        self.assertIn("Expected exactly one vendored Vizarr build", dockerfile_text)
        self.assertIn("^[0-9a-f]{40}$", dockerfile_text)
        self.assertIn(
            "Vendored Vizarr build must not contain source maps", dockerfile_text
        )
        self.assertIn(
            '"/tmp/omero_web_zarr/static/omero_web_zarr/vendor/vizarr/${VIZARR_COMMIT}"',
            dockerfile_text,
        )
        snapshot = dockerfile_text.split("omero web syncmedia", 1)[1]
        self.assertIn("for plugin in omero_web_zarr ", snapshot)
        self.assertIn('src="$SITE_PACKAGES/$plugin/static/$plugin"', snapshot)
        self.assertIn('dst="$STATIC_ROOT/$plugin"', snapshot)
        self.assertIn('--chown=omero-web:omero-web -- "$src/" "$dst/"', snapshot)
        self.assertLess(
            snapshot.index(' -- "$src/" "$dst/"'),
            snapshot.index(' -- "$STATIC_ROOT/" "$STATIC_BACKUP/"'),
        )

    def test_installation_script_generated_dot_env_includes_server_env_file(
        self,
    ) -> None:
        """Verify the installation script generated dot env includes server env file execution contract.

        Inputs: repository fixtures. Output: fails on regressions in installation script generated dot env includes server env file integration.
        """
        script_text = self.read_text("installation/installation_script.sh")
        self.assertIn(
            "COMPOSE_ENV_FILES=installation_paths.env,env/omero_secrets.env,env/omeroserver.env,env/omeroweb.env,env/omero-celery.env,env/grafana.env",
            script_text,
        )
        self.assertIn("COMPOSE_PROJECT_NAME=${OMERO_COMPOSE_PROJECT_NAME}", script_text)
        self.assertIn("OMERO_DROPBOX_VERSION=${OMERO_DROPBOX_VERSION}", script_text)
        self.assertIn("OMERO_CLI_ZARR_VERSION=${OMERO_CLI_ZARR_VERSION}", script_text)
        self.assertIn("OME_ZARR_PY_VERSION=${OME_ZARR_PY_VERSION}", script_text)
        self.assertIn("BIOFORMATS2RAW_VERSION=${BIOFORMATS2RAW_VERSION}", script_text)
        self.assertIn("BIOFORMATS2RAW_SHA256=${BIOFORMATS2RAW_SHA256}", script_text)
        self.assertIn("TIFFFILE_VERSION=${TIFFFILE_VERSION}", script_text)
        self.assertIn(
            "WEB_TIFFFILE_VERSION=${WEB_TIFFFILE_VERSION:-${TIFFFILE_VERSION}}",
            script_text,
        )
        self.assertIn("BIOFORMATS_VERSION=${BIOFORMATS_VERSION}", script_text)
        self.assertIn("BIOFORMATS_SHA256=${BIOFORMATS_SHA256}", script_text)
        self.assertIn("OMERO_SERVER_HOST_PORT=${OMERO_SERVER_HOST_PORT}", script_text)
        self.assertIn("OMERO_CLI_HOST=${OMERO_CLI_HOST}", script_text)
        self.assertIn("OMERO_CLI_PORT=${OMERO_CLI_PORT}", script_text)
        self.assertIn('OMERO_WEB_HOST_PORT="${OMERO_WEB_HOST_PORT:-}"', script_text)
        self.assertIn(
            'CONFIG_omero_web_application__server_port="${CONFIG_omero_web_application__server_port:-}"',
            script_text,
        )
        self.assertIn("OMERO_WEB_HOST_PORT=${OMERO_WEB_HOST_PORT}", script_text)
        self.assertIn(
            "CONFIG_omero_web_application__server_port=${CONFIG_omero_web_application__server_port}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable OMERO_CLI_ZARR_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable OMERO_DROPBOX_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable OME_ZARR_PY_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable BIOFORMATS2RAW_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable BIOFORMATS2RAW_SHA256 in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable TIFFFILE_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable BIOFORMATS_VERSION in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            "Missing required configuration variable BIOFORMATS_SHA256 in ${server_env_source}",
            script_text,
        )
        self.assertIn(
            'validate_tcp_port_config "OMERO_WEB_HOST_PORT"',
            script_text,
        )
        self.assertIn(
            'validate_tcp_port_config "CONFIG_omero_web_application__server_port"',
            script_text,
        )
        self.assertIn(
            'validate_tcp_port_config "OMERO_SERVER_HOST_PORT"',
            script_text,
        )
        self.assertIn(
            'validate_tcp_port_config "OMERO_CLI_PORT"',
            script_text,
        )
        self.assertIn('case "${variable_value}" in', script_text)
        self.assertNotIn('[[ "${variable_value}" =~ ^[0-9]+$ ]]', script_text)


if __name__ == "__main__":
    unittest.main()
