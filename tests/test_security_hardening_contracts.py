import os
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DOCKERFILE = REPO_ROOT / "docker" / "omero-server.Dockerfile"
WEB_DOCKERFILE = REPO_ROOT / "docker" / "omero-web.Dockerfile"
INSTALLATION_SCRIPT = REPO_ROOT / "installation" / "installation_script.sh"
BUILD_DEPENDENCY_CLEANUP = REPO_ROOT / "docker" / "remove-build-dependencies.sh"


class SecurityHardeningContractTests(unittest.TestCase):
    """Test cases for security hardening contract tests."""

    @classmethod
    def setUpClass(cls):
        """Prepare shared fixtures for `SecurityHardeningContractTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.server_dockerfile = SERVER_DOCKERFILE.read_text(encoding="utf-8")
        cls.web_dockerfile = WEB_DOCKERFILE.read_text(encoding="utf-8")
        cls.installation_script = INSTALLATION_SCRIPT.read_text(encoding="utf-8")

    def test_failed_os_package_updates_stop_hardened_builds(self):
        """Execute the package-update boundary with a failing package manager.

        Inputs: actual Dockerfile RUN prefixes. Output: requires fatal failures.
        """
        for name, dockerfile, expected_attempts in (
            ("server", self.server_dockerfile, 3),
            ("web", self.web_dockerfile, 3),
        ):
            with self.subTest(image=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                calls = root / "dnf-calls"
                for command, body in (
                    ("dnf", '#!/bin/sh\nprintf "called\\n" >> "$DNF_CALLS"\nexit 67\n'),
                    ("sleep", "#!/bin/sh\nexit 0\n"),
                ):
                    executable = root / command
                    executable.write_text(body, encoding="utf-8")
                    executable.chmod(0o700)
                hardening = dockerfile.split("# Final security hardening pass", 1)[1]
                mount = "--mount=type=bind,source=docker/dnf-retry.sh,target=/tmp/dnf-retry.sh"
                prefix = hardening.split("RUN " + mount, 1)[1]
                container_script = mount.rsplit("target=", 1)[1]
                self.assertIn(container_script, prefix)
                prefix = prefix.replace(
                    container_script,
                    shlex.quote(str(REPO_ROOT / "docker/dnf-retry.sh")),
                )
                prefix = prefix.split("dnf clean all", 1)[0]
                prefix = prefix.split(
                    'echo "=== Final security hardening: removing unnecessary packages ==="',
                    1,
                )[0]
                result = subprocess.run(
                    [
                        shutil.which("bash") or "/bin/bash",
                        "-c",
                        prefix.replace("\\\n", ""),
                    ],
                    env={
                        **os.environ,
                        "PATH": os.pathsep.join((str(root), os.environ["PATH"])),
                        "DNF_MAX_ATTEMPTS": "3",
                        "DNF_USE_ROCKY_MIRRORLIST": "0",
                        "DNF_CALLS": str(calls),
                        "APPLY_SECURITY_HARDENING": "1",
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(
                    len(calls.read_text(encoding="utf-8").splitlines()),
                    expected_attempts,
                )

    def test_dnf_fallback_is_temporary_and_uses_binary_repositories(self):
        """Inputs: fixture repo and a failed first fetch. Output: HTTPS fallback, no edits."""
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            repos = root / "sources"
            repos.mkdir()
            source = repos / "rocky.repo"
            original = (
                "[baseos]\nmirrorlist=https://mirrors.rockylinux.org/mirrorlist?repo=BaseOS\n"
                "#baseurl=http://dl.rockylinux.org/$contentdir/$releasever/os/\ngpgcheck=1\n"
                "[untouched]\nmirrorlist=https://mirrors.rockylinux.org/mirrorlist\n"
                "[other]\nbaseurl=https://example.invalid/\n"
            )
            source.write_text(original, encoding="utf-8")
            (repos / "third.repo").write_text("[third]\n", encoding="utf-8")
            tool = root / "dnf"
            tool.write_text(
                "#!/bin/sh\n"
                'if [ "$1" = clean ]; then exit 0; fi\n'
                'printf "%s\\n" "$*" >> "$CALLS"\n'
                'for arg in "$@"; do\n'
                '    case "$arg" in --setopt=reposdir=*)\n'
                "        dir=${arg#--setopt=reposdir=}\n"
                '        cat "$dir/rocky.repo" "$dir/third.repo"\n'
                "        exit 0;;\n"
                "    esac\n"
                "done\nexit 1\n",
                encoding="utf-8",
            )
            tool.chmod(0o700)
            script = (REPO_ROOT / "docker/dnf-retry.sh").read_text(encoding="utf-8")
            env = {
                "PATH": os.pathsep.join((work, os.environ["PATH"])),
                "CALLS": str(root / "calls"),
                "TMPDIR": work,
            }
            command = [shutil.which("bash") or "/bin/bash", "-s", "--", "upgrade"]
            result = subprocess.run(
                command,
                input=script.replace("/etc/yum.repos.d", shlex.quote(str(repos))),
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn(
                "baseurl=https://dl.rockylinux.org/$contentdir/$releasever/os/",
                result.stdout,
            )
            self.assertIn("gpgcheck=1", result.stdout)
            self.assertIn(
                "[untouched]\nmirrorlist=https://mirrors.rockylinux.org/mirrorlist",
                result.stdout,
            )
            self.assertIn("[third]", result.stdout)
            calls = (root / "calls").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(calls), 2)
            for args in calls:
                self.assertIn("--disablerepo=*-source", args)
                self.assertIn("--disablerepo=*-debuginfo", args)
                self.assertIn("--setopt=install_weak_deps=False", args)
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            self.assertEqual(
                {p.name for p in root.iterdir()}, {"sources", "dnf", "calls"}
            )
            for key, value in (
                ("DNF_MAX_ATTEMPTS", "0"),
                ("DNF_MAX_ATTEMPTS", "09"),
                ("DNF_MAX_ATTEMPTS", "100"),
                ("DNF_RETRY_SLEEP_SECONDS", "-1"),
                ("DNF_RETRY_SLEEP_SECONDS", "1\n2"),
                ("DNF_RETRY_SLEEP_SECONDS", "10000"),
                ("DNF_USE_ROCKY_MIRRORLIST", "10"),
            ):
                with self.subTest(key=key, value=value):
                    invalid = subprocess.run(
                        command,
                        input=script,
                        env={**env, key: value},
                        text=True,
                        capture_output=True,
                        check=False,
                        timeout=5,
                    )
                    self.assertEqual(invalid.returncode, 2)
            self.assertEqual(
                (root / "calls").read_text(encoding="utf-8").splitlines(), calls
            )

    def test_application_images_enable_final_hardening_by_default(self):
        """Check direct builds remain hardened. Inputs: Dockerfiles. Output: assertions."""
        worker = (REPO_ROOT / "docker/omero-celery-worker.Dockerfile").read_text(
            encoding="utf-8"
        )
        for dockerfile in (self.server_dockerfile, self.web_dockerfile, worker):
            self.assertIn("ARG APPLY_SECURITY_HARDENING=1\n", dockerfile)
            self.assertNotIn("ARG APPLY_SECURITY_HARDENING=0\n", dockerfile)

    def test_curated_python_updates_install_pins_and_fail_closed(self):
        """Execute both final Python hardening stages without the optional flag.

        Inputs: actual image commands and pip failures. Output: enforced pins and checks.
        """
        for name, dockerfile in (
            ("server", self.server_dockerfile),
            ("web", self.web_dockerfile),
        ):
            hardening = dockerfile.split("# Final security hardening pass", 1)[1]
            boundary = hardening.split(
                'echo "Applying curated compatibility-safe Python security updates', 1
            )[1]
            commands = (
                '"${VENV_DIR}/bin/python"'
                + boundary.split('"${VENV_DIR}/bin/python"', 1)[1]
            )
            commands = commands.split('"${VENV_DIR}/bin/python" -m pip check', 1)[0]
            commands += '"${VENV_DIR}/bin/python" -m pip check'
            for install_rc, check_rc in ((67, 0), (0, 68), (0, 0)):
                with (
                    self.subTest(image=name, install_rc=install_rc, check_rc=check_rc),
                    tempfile.TemporaryDirectory() as temporary,
                ):
                    root = Path(temporary)
                    (root / "bin").mkdir()
                    calls = root / "calls"
                    executable = root / "bin" / "python"
                    executable.write_text(
                        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$PIP_CALLS"\n'
                        'if [ "$3" = "install" ]; then exit "$INSTALL_RC"; fi\n'
                        'if [ "$3" = "check" ]; then exit "$CHECK_RC"; fi\n'
                        "exit 99\n",
                        encoding="utf-8",
                    )
                    executable.chmod(0o700)
                    env = {
                        **os.environ,
                        "VENV_DIR": str(root),
                        "PIP_CALLS": str(calls),
                        "INSTALL_RC": str(install_rc),
                        "CHECK_RC": str(check_rc),
                        "APPLY_OMEROWEB_VENV_TOOLING_UPDATES": "0",
                    }
                    env.update(
                        dict(
                            re.findall(
                                r"^ARG ([A-Z0-9_]+_VERSION)=([^\s]+)$",
                                dockerfile,
                                re.M,
                            )
                        )
                    )
                    result = subprocess.run(
                        [
                            shutil.which("bash") or "/bin/bash",
                            "-c",
                            "set -euo pipefail; " + commands.replace("\\\n", ""),
                        ],
                        env=env,
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(
                        result.returncode,
                        install_rc or check_rc,
                        result.stdout + result.stderr,
                    )
                    invocations = calls.read_text(encoding="utf-8").splitlines()
                    installed = " ".join(invocations)
                    for package, variable in (
                        ("pillow", "PILLOW_VERSION"),
                        ("certifi", "CERTIFI_VERSION"),
                    ):
                        self.assertIn(f"{package}=={env[variable]}", installed.split())
                    self.assertEqual("-m pip check" in invocations, install_rc == 0)

    def test_server_curated_updates_include_image_and_serialization_libraries(self):
        """Inputs: final server update stage. Output: pinned codecs and pip validation."""
        hardening = self.server_dockerfile.split("# Final security hardening pass", 1)[
            1
        ]
        for name, package, version in (
            ("PILLOW", "pillow", "13.0.0"),
            ("MSGPACK", "msgpack", "1.2.4"),
        ):
            with self.subTest(package=package):
                self.assertIn(f"ARG {name}_VERSION={version}\n", hardening)
                self.assertIn(f'"{package}==${{{name}_VERSION}}"', hardening)
        self.assertIn('"${VENV_DIR}/bin/python" -m pip check;', hardening)

    def test_build_dependency_cleanup_checks_transactions_and_removal(self):
        """Exercise the real cleanup script against an instrumented RPM boundary.

        Inputs: package inventories and transaction failures. Output: exact-only removal.
        """
        cases = (
            (
                "absent",
                "python3\nansible-core-extra\npython3-setuptools\n"
                "docker-ce-cli\ndocker-compose-plugin\ndocker-buildx-plugin-extra",
                {},
                0,
                False,
            ),
            ("present", "python3\nansible-core\npython3.12-pip", {}, 0, True),
            (
                "native-toolchain",
                "boost-devel\ngcc\ngcc-c++\npython3.11-devel\nmake\nlibgcc\n"
                "libstdc++\nhdf5\nfreeimage\ncmake-extra\ngcc-plugin-devel",
                {},
                0,
                True,
            ),
            (
                "required-compiler",
                "gcc\ngcc-gfortran\npython3.12-devel",
                {"RPM_TEST_RC": "68"},
                68,
                False,
            ),
            (
                "unused-buildx",
                "docker-ce-cli\ndocker-buildx-plugin\ndocker-compose-plugin",
                {},
                0,
                True,
            ),
            (
                "buildx-required",
                "docker-buildx-plugin",
                {"RPM_TEST_RC": "68"},
                68,
                False,
            ),
            (
                "unused-setuptools",
                "python3-setuptools\npython3.11-setuptools\npython3.12-setuptools",
                {},
                0,
                True,
            ),
            (
                "setuptools-required",
                "python3.11-setuptools",
                {"RPM_TEST_RC": "68"},
                68,
                False,
            ),
            ("inventory-failed", "ansible-core", {"RPM_QUERY_RC": "67"}, 67, False),
            ("dependency-required", "ansible-core", {"RPM_TEST_RC": "68"}, 68, False),
            ("remove-failed", "ansible-core", {"RPM_REMOVE_RC": "69"}, 69, True),
            ("remove-ineffective", "ansible-core", {"RPM_KEEP": "1"}, 1, True),
        )
        for name, inventory, overrides, expected_rc, removal_attempted in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                calls = root / "calls"
                removed = root / "removed"
                executable = root / "rpm"
                executable.write_text(
                    "#!/bin/bash\n"
                    'printf "%s\\n" "$*" >> "$RPM_CALLS"\n'
                    'if [[ "$1" == "-qa" ]]; then\n'
                    '  if [[ ! -f "$RPM_REMOVED" || "${RPM_KEEP:-0}" == "1" ]]; then\n'
                    '    printf "%s\\n" "$RPM_INVENTORY"\n'
                    "  else\n"
                    '    printf "python3\\n"\n'
                    "  fi\n"
                    '  exit "${RPM_QUERY_RC:-0}"\n'
                    "fi\n"
                    'if [[ "$2" == "--test" ]]; then exit "${RPM_TEST_RC:-0}"; fi\n'
                    ': > "$RPM_REMOVED"\n'
                    'exit "${RPM_REMOVE_RC:-0}"\n',
                    encoding="utf-8",
                )
                executable.chmod(0o700)
                result = subprocess.run(
                    [
                        shutil.which("bash") or "/bin/bash",
                        str(BUILD_DEPENDENCY_CLEANUP),
                    ],
                    env={
                        **os.environ,
                        "PATH": str(root),
                        "RPM_CALLS": str(calls),
                        "RPM_REMOVED": str(removed),
                        "RPM_INVENTORY": inventory,
                        **overrides,
                    },
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, expected_rc, result.stderr)
                self.assertEqual(removed.exists(), removal_attempted)
                commands = calls.read_text(encoding="utf-8").splitlines()
                expected_removals = {
                    "present": "ansible-core python3.12-pip",
                    "native-toolchain": "boost-devel gcc gcc-c++ make python3.11-devel",
                    "unused-setuptools": "python3.11-setuptools python3.12-setuptools",
                    "unused-buildx": "docker-buildx-plugin",
                }
                if name in expected_removals:
                    packages = expected_removals[name]
                    self.assertEqual(
                        commands[1:3],
                        [
                            f"-e --test -- {packages}",
                            f"-e -- {packages}",
                        ],
                    )
                elif name in {"absent", "inventory-failed"}:
                    self.assertEqual(len(commands), 1)
                elif name == "remove-ineffective":
                    self.assertIn("Build dependency remains installed", result.stderr)

    def test_both_images_remove_build_dependencies_after_application_installation(self):
        """Inputs: image recipes. Output: cleanup runs last with privileged package access."""
        for image, content, user in (
            ("server", self.server_dockerfile, "omero-server"),
            ("web", self.web_dockerfile, "omero-web"),
        ):
            with self.subTest(image=image):
                cleanup = content.index(
                    "RUN /bin/bash /tmp/remove-build-dependencies.sh"
                )
                self.assertGreater(cleanup, content.rindex("pip install"))
                self.assertLess(cleanup, content.rindex(f"USER {user}"))
                self.assertIn("rm -rf /root/.cache/pip", content[cleanup:])
                if image == "web":
                    self.assertIn(
                        "/usr/bin/python3.12 -P -m pip uninstall --yes ansible ansible-core",
                        content[cleanup:],
                    )
                    self.assertIn(
                        "/usr/bin/python3.12 -P -m pip check", content[cleanup:]
                    )

    def test_server_jdbc_update_is_verified_before_installation(self):
        """Inputs: server driver stage. Output: both classpaths share a verified release."""
        stage = self.server_dockerfile.split("ARG POSTGRESQL_JDBC_VERSION=", 1)[1]
        self.assertTrue(stage.startswith("42.7.15\n"))
        self.assertIn(
            "ARG POSTGRESQL_JDBC_SHA256="
            "9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881\n",
            stage,
        )
        self.assertIn('"${#SERVER_DIRS[@]}" -ne 1', stage)
        self.assertLess(stage.index("sha256sum -c -"), stage.index("unzip -p"))
        self.assertLess(stage.index("unzip -p"), stage.index("install -o"))
        self.assertIn(
            'grep -Fx "Implementation-Version: ${POSTGRESQL_JDBC_VERSION}"', stage
        )
        self.assertIn("for subdir in lib/client lib/server", stage)
        self.assertIn('test -f "${SERVER_DIR}/${subdir}/postgresql.jar"', stage)
        self.assertIn('rm -f "${SERVER_DIR}.zip"', stage)

    def test_pdf_text_parser_updates_the_matching_library_pair(self):
        """Inputs: server parser stage. Output: verified matching libraries on both classpaths."""
        stage = self.server_dockerfile.split("ARG PDFBOX_VERSION=", 1)[1]
        self.assertTrue(stage.startswith("2.0.37\n"))
        self.assertIn(
            "ARG PDFBOX_SHA256="
            "fcb04e6dac53f8681108bb66d5ac2ca72987b6c6795b14a8071636fc49a5d703\n",
            stage,
        )
        self.assertIn(
            "ARG FONTBOX_SHA256="
            "992e14d5e903f69517903a1a817040ed7bf1288e768870e0a27bf9090bb34ec3\n",
            stage,
        )
        self.assertIn("for artifact in pdfbox fontbox", stage)
        self.assertIn("for subdir in lib/client lib/server", stage)
        self.assertLess(stage.index("sha256sum -c -"), stage.index("unzip -p"))
        self.assertLess(stage.index("unzip -p"), stage.index("install -o"))
        self.assertIn('test -f "${SERVER_DIR}/${subdir}/${artifact}.jar"', stage)

    def test_locale_data_is_preserved_while_other_hardening_stays_enabled(self):
        """Verify locale data is preserved while other hardening stays enabled.

        Inputs: repository fixtures. Output: fails on regressions in locale data is preserved while other hardening stays enabled.
        """
        self.assertNotIn("langpacks-en", self.server_dockerfile)
        self.assertNotIn("glibc-langpack-en", self.server_dockerfile)
        self.assertNotIn("localedef --list-archive", self.server_dockerfile)
        self.assertNotIn("/usr/share/i18n/locales", self.server_dockerfile)
        self.assertNotIn("langpacks-en", self.web_dockerfile)
        self.assertNotIn("glibc-langpack-en", self.web_dockerfile)
        self.assertIn(
            'echo "=== Final security hardening: OS packages (dnf) ==="; \\',
            self.server_dockerfile,
        )
        self.assertIn(
            'echo "=== Final security hardening: Python packages (pip) ==="; \\',
            self.server_dockerfile,
        )
        self.assertIn(
            'echo "=== Final security hardening: preserving shared libraries ==="; \\',
            self.server_dockerfile,
        )
        self.assertIn(
            "Skipping blanket shared-library stripping because it can corrupt critical runtime libraries.",
            self.server_dockerfile,
        )
        self.assertNotIn("strip --strip-unneeded", self.server_dockerfile)

    def test_security_hardening_prompt_defaults_yes_while_scout_stays_opt_in(self):
        """Verify the security hardening prompt defaults yes while scout stays opt in safety boundary.

        Inputs: repository fixtures. Output: fails on regressions when security hardening prompt defaults yes while scout stays opt in accepts unsafe input.
        """
        self.assertIn(
            'APPLY_SECURITY_HARDENING="${APPLY_SECURITY_HARDENING:-}"',
            self.installation_script,
        )
        self.assertIn(
            'ENABLE_VULNERABILITY_SCAN="${ENABLE_VULNERABILITY_SCAN:-0}"',
            self.installation_script,
        )
        self.assertRegex(
            self.installation_script,
            re.compile(
                r'if \[ -n "\$\{APPLY_SECURITY_HARDENING\}" \]; then\s+'
                r'if ! validate_toggle_config "APPLY_SECURITY_HARDENING" "\$\{APPLY_SECURITY_HARDENING\}"; then\s+'
                r"exit 1\s+"
                r"fi\s+"
                r"fi",
                re.DOTALL,
            ),
        )
        self.assertNotRegex(
            self.installation_script,
            re.compile(
                r'if ! validate_toggle_config "APPLY_SECURITY_HARDENING" "\$\{APPLY_SECURITY_HARDENING\}"; then\s+'
                r"exit 1\s+"
                r"fi\s+"
                r"# Export for the buildx compressed build script",
                re.DOTALL,
            ),
        )
        self.assertNotIn(
            "Security hardening: DISABLED (default)", self.installation_script
        )
        self.assertIn(
            "Interactive installs default this option to enabled; re-run with hardening enabled to reduce vulnerabilities.",
            self.installation_script,
        )
        self.assertRegex(
            self.installation_script,
            re.compile(
                r"resolve_security_hardening_choice\(\) \{.*?local prompt_default=\"Y\".*?local default_choice=\"yes\"",
                re.DOTALL,
            ),
        )
        self.assertRegex(
            self.installation_script,
            re.compile(
                r"resolve_vulnerability_scan_choice\(\) \{.*?local prompt_default=\"n\".*?local default_choice=\"no\"",
                re.DOTALL,
            ),
        )
        self.assertRegex(
            self.installation_script,
            re.compile(
                r"resolve_storage_quotas_choice\(\) \{.*?local prompt_default=\"n\".*?local default_choice=\"no\"",
                re.DOTALL,
            ),
        )
        self.assertIn(
            "Enable ext4 project quotas for OMERO user data?",
            self.installation_script,
        )
        self.assertIn("STORAGE_QUOTAS_CHOICE", self.installation_script)
        self.assertNotIn("OMERO_QUOTA_SKIP_COMPOSE=1", self.installation_script)
        self.assertIn("STORAGE_QUOTAS_ENABLEMENT_RAN", self.installation_script)


if __name__ == "__main__":
    unittest.main()
