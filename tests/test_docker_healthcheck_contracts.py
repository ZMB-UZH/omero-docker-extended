from __future__ import annotations

import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


class DockerHealthcheckContractTests(unittest.TestCase):
    """Test cases for docker healthcheck contract tests."""

    @classmethod
    def setUpClass(cls) -> None:
        """Prepare shared fixtures for `DockerHealthcheckContractTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.compose_text = (REPO_ROOT / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        cls.dockerfiles = {
            "omero-server": (
                REPO_ROOT / "docker" / "omero-server.Dockerfile"
            ).read_text(encoding="utf-8"),
            "omero-web": (REPO_ROOT / "docker" / "omero-web.Dockerfile").read_text(
                encoding="utf-8"
            ),
            "omero-celery-worker": (
                REPO_ROOT / "docker" / "omero-celery-worker.Dockerfile"
            ).read_text(encoding="utf-8"),
            "pg-maintenance": (
                REPO_ROOT / "docker" / "pg-maintenance.Dockerfile"
            ).read_text(encoding="utf-8"),
            "crowdsec": (REPO_ROOT / "docker" / "crowdsec.Dockerfile").read_text(
                encoding="utf-8"
            ),
            "firewall-bouncer": (
                REPO_ROOT / "docker" / "firewall-bouncer.Dockerfile"
            ).read_text(encoding="utf-8"),
            "path-usage-exporter": (
                REPO_ROOT / "docker" / "path-usage-exporter.Dockerfile"
            ).read_text(encoding="utf-8"),
            "redis-sysctl-init": (
                REPO_ROOT / "docker" / "redis-sysctl-init.Dockerfile"
            ).read_text(encoding="utf-8"),
        }
        cls.redis_sysctl_script = (
            REPO_ROOT / "docker" / "redis-sysctl-init.sh"
        ).read_text(encoding="utf-8")
        cls.cadvisor_entrypoint = (
            REPO_ROOT / "monitoring" / "cadvisor" / "entrypoint.sh"
        ).read_text(encoding="utf-8")
        cls.smart_disk_monitor = (
            REPO_ROOT / "monitoring" / "prometheus" / "smart_disk_monitor.sh"
        ).read_text(encoding="utf-8")
        cls.installation_script = (
            REPO_ROOT / "installation" / "installation_script.sh"
        ).read_text(encoding="utf-8")
        cls.dot_env_example = (REPO_ROOT / ".env_example").read_text(encoding="utf-8")

    def test_path_exporter_source_is_readable_with_restrictive_checkout_modes(self):
        """Keep non-root startup independent of source checkout permissions.

        Inputs: exporter image recipe. Output: explicit read-only source mode.
        """
        dockerfile = self.dockerfiles["path-usage-exporter"]
        self.assertIn(
            "COPY --chmod=0444 "
            "monitoring/path-usage-exporter/path_usage_exporter.py "
            "/opt/path_usage_exporter.py",
            dockerfile,
        )
        self.assertEqual(self._last_user(dockerfile), "USER omero-path-exporter")

    @staticmethod
    def _last_user(dockerfile_text: str) -> str:
        """Return the last user for `DockerHealthcheckContractTests`.

        Inputs: `dockerfile_text` (str). Output: `str`.
        """
        users = [
            line.strip()
            for line in dockerfile_text.splitlines()
            if line.strip().startswith("USER ")
        ]
        if not users:
            return ""
        return users[-1]

    def test_auxiliary_scripts_have_explicit_runtime_permissions(self):
        """Require readable executable scripts, not only inherited execute bits.

        Inputs: auxiliary image recipes. Output: deterministic non-root modes.
        """
        for name, scripts in (
            ("firewall-bouncer", "/usr/local/bin/custom-entrypoint.sh"),
            ("crowdsec", "/usr/local/bin/custom-entrypoint.sh"),
            (
                "pg-maintenance",
                "/usr/local/bin/pg-maintenance.sh "
                "/usr/local/bin/pg-maintenance-cron-runner",
            ),
            ("pg-maintenance", "/usr/local/bin/entrypoint.sh"),
        ):
            with self.subTest(image=name, scripts=scripts):
                self.assertIn(f"RUN chmod 0555 {scripts}", self.dockerfiles[name])

    @staticmethod
    def _compose_service_text(compose_text: str, service_name: str) -> str:
        """Compose the service text for `DockerHealthcheckContractTests`.

        Inputs: `compose_text` (str), `service_name` (str). Output: `str`.
        """
        compose_lines = compose_text.splitlines(keepends=True)
        service_header = f"  {service_name}:\n"
        service_start = compose_lines.index(service_header)
        service_end = len(compose_lines)
        for index in range(service_start + 1, len(compose_lines)):
            line = compose_lines[index]
            if line.startswith("  ") and not line.startswith("    "):
                service_end = index
                break
        return "".join(compose_lines[service_start:service_end])

    def test_image_level_healthchecks_exist_for_hardened_auxiliary_images(self) -> None:
        """Verify image level healthchecks exist for hardened auxiliary images.

        Inputs: repository fixtures. Output: fails on regressions in image level healthchecks exist for hardened auxiliary images.
        """
        expected_checks = {
            "omero-web": "CONFIG_omero_web_application__server_port",
            "omero-celery-worker": "/opt/venv/bin/python -c 'import celery, omero_imaris_connector, omero_plugin_common' || exit 1",
            "pg-maintenance": "pgrep -x cron >/dev/null || exit 1",
            "crowdsec": "wget --no-verbose --tries=1 --spider http://localhost:8080/health || exit 1",
            "firewall-bouncer": "test -x /usr/local/bin/custom-entrypoint.sh || exit 1",
            "path-usage-exporter": "test -f /textfile/omero_paths.prom || exit 1",
            "redis-sysctl-init": "test -x /usr/local/bin/redis-sysctl-init || exit 1",
        }
        for image_name, snippet in expected_checks.items():
            dockerfile_text = self.dockerfiles[image_name]
            self.assertIn("HEALTHCHECK", dockerfile_text)
            self.assertIn(snippet, dockerfile_text)

    def test_omeroweb_and_compose_share_the_same_runtime_health_probe(self) -> None:
        """Verify omeroweb and compose share the same runtime health probe.

        Inputs: repository fixtures. Output: fails on regressions in omeroweb and compose share the same runtime health probe.
        """
        dockerfile_text = self.dockerfiles["omero-web"]
        self.assertIn("CONFIG_omero_web_application__server_port", dockerfile_text)
        self.assertIn("CONFIG_omero_web_application__server_port", self.compose_text)
        self.assertIn("/webgateway/", dockerfile_text)
        self.assertIn("/webgateway/", self.compose_text)
        self.assertNotIn("http://127.0.0.1:4090/webgateway/", dockerfile_text)
        self.assertNotIn("http://127.0.0.1:4090/webgateway/", self.compose_text)

    def test_crowdsec_and_compose_share_the_same_runtime_health_probe(self) -> None:
        """Verify crowdsec and compose share the same runtime health probe.

        Inputs: repository fixtures. Output: fails on regressions in crowdsec and compose share the same runtime health probe.
        """
        dockerfile_text = self.dockerfiles["crowdsec"]
        probe = "wget --no-verbose --tries=1 --spider http://localhost:8080/health"
        self.assertIn(probe, dockerfile_text)
        self.assertIn(probe, self.compose_text)

    def test_omeroserver_healthcheck_uses_env_driven_helper(self) -> None:
        """Verify omeroserver healthcheck uses env driven helper.

        Inputs: repository fixtures. Output: fails on regressions in omeroserver healthcheck uses env driven helper.
        """
        helper_text = (REPO_ROOT / "startup" / "healthcheck-omeroserver.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("/startup/healthcheck-omeroserver.sh", self.compose_text)
        self.assertIn("OMERO_SERVER_HEALTHCHECK_INTERVAL_SECONDS", self.compose_text)
        self.assertIn("OMERO_SERVER_HEALTHCHECK_TIMEOUT_SECONDS", self.compose_text)
        self.assertIn("OMERO_SERVER_HEALTHCHECK_RETRIES", self.compose_text)
        self.assertIn(
            "OMERO_SERVER_HEALTHCHECK_START_PERIOD_SECONDS", self.compose_text
        )
        self.assertIn("OMERO_CLI_USER is required", helper_text)
        self.assertIn("OMERO_CLI_HOST is required", helper_text)
        self.assertIn("OMERO_CLI_PORT is required", helper_text)
        self.assertIn("OMERO_TMPDIR is required", helper_text)
        self.assertIn("OMERODIR is required", helper_text)
        self.assertNotIn("OMERO_PASSWORD=", helper_text)
        self.assertNotIn("login -u root", helper_text)
        self.assertIn('runuser -p -m -u "${OMERO_CLI_USER}" --', helper_text)
        self.assertIn('export TMPDIR="${OMERO_TMPDIR}"', helper_text)
        self.assertIn('export OMERO_USERDIR="${OMERO_TMPDIR}/userdir"', helper_text)
        self.assertNotIn("OMERO_SESSIONDIR=", helper_text)
        self.assertIn("omero_health.py", helper_text)
        self.assertIn('export USER="${OMERO_CLI_USER}"', helper_text)
        self.assertIn('export LOGNAME="${OMERO_CLI_USER}"', helper_text)
        self.assertIn("could not inspect the server tree", helper_text)
        self.assertIn("unexpected image-local ManagedRepository", helper_text)
        self.assertNotIn('runuser -u "${OMERO_CLI_USER}" -- env', helper_text)
        self.assertNotIn('OMERO_PASSWORD="${OMERO_PASSWORD}"', helper_text)
        self.assertNotIn("-p 4064", helper_text)
        self.assertNotIn("HOME=/tmp", self.compose_text)
        self.assertNotIn("HOME=/tmp", helper_text)
        self.assertNotIn('-w "$$ROOTPASS"', self.compose_text)

    def test_firewall_bouncer_runs_as_non_root_placeholder_image(self) -> None:
        """Verify firewall bouncer runs as non root placeholder image.

        Inputs: repository fixtures. Output: fails on regressions in firewall bouncer runs as non root placeholder image.
        """
        dockerfile_text = self.dockerfiles["firewall-bouncer"]
        self.assertIn("addgroup -S firewallbouncer", dockerfile_text)
        self.assertIn("adduser -S -D -H -G firewallbouncer", dockerfile_text)
        self.assertIn("USER firewallbouncer", dockerfile_text)

    def test_crowdsec_image_defaults_to_named_non_root_user(self) -> None:
        """Verify crowdsec image defaults to named non root user.

        Inputs: repository fixtures. Output: fails on regressions in crowdsec image defaults to named non root user.
        """
        dockerfile_text = self.dockerfiles["crowdsec"]
        self.assertIn("addgroup -S crowdsec-runtime", dockerfile_text)
        self.assertIn("adduser -S -D -H -G crowdsec-runtime", dockerfile_text)
        self.assertIn("USER crowdsec-runtime", dockerfile_text)
        self.assertNotIn("USER root", dockerfile_text)

    def test_pg_maintenance_image_defaults_to_postgres_user(self) -> None:
        """Verify pg maintenance image defaults to postgres user.

        Inputs: repository fixtures. Output: fails on regressions in pg maintenance image defaults to postgres user.
        """
        dockerfile_text = self.dockerfiles["pg-maintenance"]
        self.assertIn(
            "COPY maintenance/postgres/pg-maintenance-cron-runner",
            dockerfile_text,
        )
        self.assertIn("USER postgres", dockerfile_text)
        self.assertNotIn("USER root", dockerfile_text)

    def test_omero_server_image_defaults_to_application_user(self) -> None:
        """Verify OMERO server image defaults to application user.

        Inputs: repository fixtures. Output: fails on regressions in OMERO server image defaults to application user.
        """
        dockerfile_text = self.dockerfiles["omero-server"]
        self.assertEqual("USER omero-server", self._last_user(dockerfile_text))
        entrypoint = (REPO_ROOT / "docker/omero-server-entrypoint.sh").read_text()
        self.assertIn("skipping root startup bootstrap", entrypoint)
        self.assertIn("COPY docker/omero-server-entrypoint.sh", dockerfile_text)
        self.assertIn("admin start --foreground", dockerfile_text)
        self.assertIn(
            'CMD ["/startup/healthcheck-omeroserver.sh", "--image"]', dockerfile_text
        )
        helper = (REPO_ROOT / "startup/healthcheck-omeroserver.sh").read_text()
        self.assertIn('exec "${omero_bin}" admin status', helper)
        self.assertNotIn("admin diagnostics", helper)
        self.assertNotIn("admin diagnostics", dockerfile_text)

    def test_omero_web_image_defaults_to_application_user(self) -> None:
        """Verify OMERO web image defaults to application user.

        Inputs: repository fixtures. Output: fails on regressions in OMERO web image defaults to application user.
        """
        dockerfile_text = self.dockerfiles["omero-web"]
        self.assertEqual("USER omero-web", self._last_user(dockerfile_text))
        self.assertIn("skipping root startup bootstrap", dockerfile_text)
        self.assertIn("runuser -p -m -u omero-web", dockerfile_text)
        self.assertIn("USER=omero-web LOGNAME=omero-web", dockerfile_text)
        self.assertIn('exec \\"\\$@\\"', dockerfile_text)

    def test_root_required_helper_services_are_explicit_compose_handoffs(
        self,
    ) -> None:
        """Verify root required helper services are explicit compose handoffs.

        Inputs: repository fixtures. Output: fails on regressions in root required helper services are explicit compose handoffs.
        """
        root_required_services = (
            "crowdsec",
            "omeroserver",
            "omeroweb",
            "pg-maintenance",
            "redis-sysctl-init",
        )
        for service_name in root_required_services:
            service_text = self._compose_service_text(self.compose_text, service_name)
            self.assertIn("    user: root\n", service_text)

    def test_redis_sysctl_init_image_defaults_to_named_non_root_user(self) -> None:
        """Verify redis sysctl init image defaults to named non root user.

        Inputs: repository fixtures. Output: fails on regressions in redis sysctl init image defaults to named non root user.
        """
        dockerfile_text = self.dockerfiles["redis-sysctl-init"]
        self.assertIn("addgroup -S redis-sysctl", dockerfile_text)
        self.assertIn("adduser -S -D -H -G redis-sysctl", dockerfile_text)
        self.assertIn("USER redis-sysctl", dockerfile_text)
        self.assertNotIn("USER root", dockerfile_text)

    def test_redis_sysctl_init_script_fails_closed_on_sysctl_errors(self) -> None:
        """Confirm redis sysctl init script fails closed on sysctl errors exposes the expected failure.

        Inputs: repository fixtures. Output: fails on regressions in redis sysctl init script fails closed on sysctl errors integration.
        """
        self.assertIn(
            'SYSCTL_KEY="${SYSCTL_KEY:-vm.overcommit_memory}"', self.redis_sysctl_script
        )
        self.assertIn('SYSCTL_VALUE="${SYSCTL_VALUE:-1}"', self.redis_sysctl_script)
        self.assertIn(
            'if [ "${SYSCTL_KEY}" != "vm.overcommit_memory" ]; then',
            self.redis_sysctl_script,
        )
        self.assertIn(
            'sysctl -w "${SYSCTL_KEY}=${SYSCTL_VALUE}"', self.redis_sysctl_script
        )
        self.assertNotIn("|| true", self.redis_sysctl_script)

    def test_redis_runtime_tuning_is_required_env_file_contract(self) -> None:
        """Verify redis runtime tuning is required env file contract.

        Inputs: repository fixtures. Output: fails on regressions in redis runtime tuning is required env file contract.
        """
        service_text = self._compose_service_text(self.compose_text, "redis")
        for variable in (
            "REDIS_SAVE_POLICY",
            "REDIS_APPENDONLY",
            "REDIS_MAXMEMORY",
            "REDIS_MAXMEMORY_POLICY",
        ):
            self.assertIn(f"Set {variable} in .env", service_text)
        self.assertNotIn("${REDIS_SAVE_POLICY:-", service_text)
        self.assertNotIn("${REDIS_APPENDONLY:-", service_text)
        self.assertNotIn("${REDIS_MAXMEMORY:-", service_text)
        self.assertNotIn("${REDIS_MAXMEMORY_POLICY:-", service_text)
        self.assertNotIn("REDIS_DATA_TMPFS_SIZE", service_text)
        self.assertNotIn("tmpfs:", service_text)
        self.assertIn("redis-data:/data:rw", service_text)
        self.assertIn("/usr/local/bin/redis-healthcheck.sh", service_text)

    def test_installer_writes_redis_tuning_from_tracked_dot_env_template(
        self,
    ) -> None:
        """Verify installer writes redis tuning from tracked dot env template.

        Inputs: repository fixtures. Output: fails on regressions in installer writes redis tuning from tracked dot env template.
        """
        self.assertIn("REDIS_SAVE_POLICY=\n", self.dot_env_example)
        self.assertIn("REDIS_APPENDONLY=yes\n", self.dot_env_example)
        self.assertIn("REDIS_MAXMEMORY=512mb\n", self.dot_env_example)
        self.assertIn("REDIS_MAXMEMORY_POLICY=noeviction\n", self.dot_env_example)
        self.assertNotIn("REDIS_DATA_TMPFS_SIZE", self.dot_env_example)
        self.assertIn("PORTAINER_HOST_BIND=0.0.0.0\n", self.dot_env_example)
        self.assertIn(
            'dot_env_template_path="${REPO_ROOT_DIR}/.env_example"',
            self.installation_script,
        )
        self.assertIn(
            "render_compose_dot_env_template_assignments", self.installation_script
        )
        self.assertIn("read_env_assignment_from_file", self.installation_script)
        self.assertIn("${template_assignments}", self.installation_script)
        self.assertNotIn("resolve_compose_dot_env_value", self.installation_script)
        self.assertNotIn(
            "REDIS_SAVE_POLICY=${REDIS_SAVE_POLICY:-", self.installation_script
        )
        self.assertNotIn(
            "REDIS_APPENDONLY=${REDIS_APPENDONLY:-", self.installation_script
        )
        self.assertNotIn(
            "REDIS_MAXMEMORY=${REDIS_MAXMEMORY:-", self.installation_script
        )
        self.assertNotIn(
            "REDIS_MAXMEMORY_POLICY=${REDIS_MAXMEMORY_POLICY:-",
            self.installation_script,
        )
        self.assertNotIn(
            "REDIS_DATA_TMPFS_SIZE=${REDIS_DATA_TMPFS_SIZE:-",
            self.installation_script,
        )

    def test_cadvisor_entrypoint_uses_safe_rootfs_iteration(self) -> None:
        """Verify cadvisor entrypoint uses safe rootfs iteration.

        Inputs: repository fixtures. Output: fails on regressions in cadvisor entrypoint uses safe rootfs iteration.
        """
        self.assertIn("for rootfs_entry in /rootfs/*; do", self.cadvisor_entrypoint)
        self.assertIn("d=${rootfs_entry#/rootfs/}", self.cadvisor_entrypoint)
        self.assertIn('mount --rbind "$rootfs_entry" "/$d"', self.cadvisor_entrypoint)
        self.assertNotIn("ls -1 /rootfs", self.cadvisor_entrypoint)

    def test_cadvisor_runtime_directory_is_not_write_mounted(self) -> None:
        """Verify cAdvisor does not receive write access to host runtime sockets.

        Inputs: repository fixtures. Output: fails on cAdvisor mount regressions.
        """
        service_text = self._compose_service_text(self.compose_text, "cadvisor")

        self.assertIn("- /var/run:/var/run:ro", service_text)
        self.assertNotIn("- /var/run:/var/run:rw", service_text)

    def test_smart_disk_monitor_is_env_driven_and_validates_df_output(self) -> None:
        """Verify smart disk monitor is env driven and validates df output.

        Inputs: repository fixtures. Output: fails on regressions in smart disk monitor is env driven and validates df output.
        """
        self.assertIn("set -eu", self.smart_disk_monitor)
        self.assertIn("SMART_DISK_MONITOR_OUT_FILE", self.smart_disk_monitor)
        self.assertIn("SMART_DISK_MONITOR_INTERVAL_SECONDS", self.smart_disk_monitor)
        self.assertIn("SMART_DISK_MONITOR_OMERO_DATA_PATH", self.smart_disk_monitor)
        self.assertIn('OUT_DIR=$(dirname "$OUT_FILE")', self.smart_disk_monitor)
        self.assertNotIn("OUT_DIR=${OUT_FILE%/*}", self.smart_disk_monitor)
        self.assertIn('df -kP "$target_path"', self.smart_disk_monitor)
        self.assertIn('is_uint "$total_kb"', self.smart_disk_monitor)
        self.assertNotIn("tail -n1", self.smart_disk_monitor)
        self.assertNotIn("awk '{print $2}'", self.smart_disk_monitor)


if __name__ == "__main__":
    unittest.main()
