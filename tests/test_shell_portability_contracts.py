"""Shell portability and boundary contracts."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


BASH_BIN = "/bin/bash"


class ShellPortabilityContractTests(unittest.TestCase):
    """Test cases for shell portability contract tests."""

    @classmethod
    def setUpClass(cls) -> None:
        """Prepare shared fixtures for `ShellPortabilityContractTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.repo_root = Path(__file__).resolve().parents[1]

    def test_pixel_reader_build_validates_all_source_identifiers(self) -> None:
        """Inputs: version and digest tuples. Output: only valid inputs reach Git."""
        script = self.repo_root / "docker" / "build-zarr-reader.sh"
        with tempfile.TemporaryDirectory() as work:
            git = Path(work) / "git"
            git.write_text("#!/bin/sh\nexit 42\n", encoding="utf-8")
            git.chmod(0o700)
            env = {"PATH": os.pathsep.join((work, os.environ["PATH"])), "TMPDIR": work}
            commit, digest = "a" * 40, "0" * 64
            for version, revision, sha, expected in (
                ("0.10.2", commit, digest, 42),
                ("1.2", commit, digest, 2),
                ("1.2.3\n", commit, digest, 2),
                ("1.2.3", commit[:-1], digest, 2),
                ("1.2.3", "g" * 40, digest, 2),
                ("1.2.3", commit, digest + "a", 2),
                ("1.2.3", commit, "." * 64, 2),
            ):
                with self.subTest(version=version, revision=revision, sha=sha):
                    result = subprocess.run(
                        [BASH_BIN, script, work, work, version, revision, sha],
                        env=env,
                        check=False,
                        capture_output=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, expected)
            self.assertEqual(list(Path(work).iterdir()), [git])

    def test_tracked_shell_scripts_avoid_bash_regex_operator(self) -> None:
        """Verify tracked shell scripts avoid bash regex operator.

        Inputs: repository fixtures. Output: fails on regressions in tracked shell scripts avoid bash regex operator.
        """
        git_path = shutil.which("git")
        self.assertIsNotNone(git_path)
        result = subprocess.run(
            [
                git_path,
                "ls-files",
                "*.sh",
                "*.bash",
                "installation/github_pull_project_bash",
                "helper_scripts_debian/*",
            ],
            cwd=self.repo_root,
            check=False,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        regex_operator = re.compile(r"\[\[[^\n\]]*=~|=~")
        offenders: dict[str, list[str]] = {}
        for relative_path in result.stdout.splitlines():
            path = self.repo_root / relative_path
            if not path.is_file():
                continue
            matches = [
                f"{line_number}: {line.strip()}"
                for line_number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(),
                    start=1,
                )
                if regex_operator.search(line)
            ]
            if matches:
                offenders[relative_path] = matches

        self.assertFalse(offenders, msg=f"Bash regex operator remains: {offenders}")

    def test_tracked_shell_scripts_avoid_posix_single_bracket_double_equals(
        self,
    ) -> None:
        """Verify tracked shell scripts avoid POSIX `[ ... == ... ]` comparisons.

        Inputs: repository fixtures. Output: fails when tracked shell scripts use `==`
        inside POSIX single-bracket tests.
        """
        git_path = shutil.which("git")
        self.assertIsNotNone(git_path)
        result = subprocess.run(
            [
                git_path,
                "ls-files",
                "*.sh",
                "*.bash",
                "installation/github_pull_project_bash",
                "helper_scripts_debian/*",
            ],
            cwd=self.repo_root,
            check=False,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        single_bracket_double_equals = re.compile(r"(?<!\[)\[\s+[^\]\n]*==[^\]\n]*\]")
        offenders: dict[str, list[str]] = {}
        for relative_path in result.stdout.splitlines():
            path = self.repo_root / relative_path
            if not path.is_file():
                continue
            matches = [
                f"{line_number}: {line.strip()}"
                for line_number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(),
                    start=1,
                )
                if single_bracket_double_equals.search(line)
            ]
            if matches:
                offenders[relative_path] = matches

        self.assertFalse(
            offenders,
            msg=f"POSIX single-bracket tests still use ==: {offenders}",
        )

    def test_deepsource_shell_reported_scripts_declare_bash_mode(self) -> None:
        """Confirm analyzer-targeted scripts keep an explicit Bash contract.

        Inputs: repository fixtures. Output: asserts scanner-reported Bash scripts keep
        their explicit shell analyzer directive.
        """
        reported_paths = (
            "scripts/enable-storage-quotas.sh",
            "startup/10-web-bootstrap.sh",
            "installation/installation_script.sh",
            "startup/60-default-web-config.sh",
            "startup/40-start-tools-celery-worker.sh",
            "startup/40-start-imaris-celery-worker.sh",
        )
        for relative_path in reported_paths:
            with self.subTest(relative_path=relative_path):
                lines = (
                    (self.repo_root / relative_path)
                    .read_text(encoding="utf-8")
                    .splitlines()
                )
                self.assertGreaterEqual(len(lines), 2)
                self.assertEqual("# shellcheck shell=bash", lines[1])

    def test_ext4_quota_enforcer_matches_group_names_literally(self) -> None:
        """Verify ext4 quota enforcer matches group names literally.

        Inputs: repository fixtures. Output: fails on regressions in ext4 quota enforcer matches group names literally.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            fake_bin = temp_path / "bin"
            fake_bin.mkdir()
            self._write_fake_command(fake_bin / "chattr")
            self._write_fake_command(fake_bin / "setquota")
            self._write_fake_command(fake_bin / "chown")

            mount_path = temp_path / "mount"
            group_path = mount_path / "team.a"
            group_path.mkdir(parents=True)
            projects_file = temp_path / "quota" / "projects"
            projid_file = temp_path / "quota" / "projid"
            projects_file.parent.mkdir()
            projects_file.write_text("", encoding="utf-8")
            projid_file.write_text("teamxa:210000\n", encoding="utf-8")

            env = os.environ.copy()
            env.update(
                {
                    "PATH": f"{fake_bin}:{env.get('PATH', '')}",
                    "ADMIN_TOOLS_QUOTA_PROJECTS_FILE": str(projects_file),
                    "ADMIN_TOOLS_QUOTA_PROJID_FILE": str(projid_file),
                    "ADMIN_TOOLS_QUOTA_LOCK_PATH": str(temp_path / "quota.lock"),
                    "ADMIN_TOOLS_QUOTA_PROJECT_ID_MIN": "200000",
                }
            )

            result = subprocess.run(
                [
                    BASH_BIN,
                    str(self.repo_root / "startup/60-enforce-ext4-project-quota.sh"),
                    "--group",
                    "team.a",
                    "--group-path",
                    str(group_path),
                    "--quota-gb",
                    "1",
                    "--mount-point",
                    str(mount_path),
                ],
                cwd=self.repo_root,
                env=env,
                check=False,
                text=True,
                capture_output=True,
            )

            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertEqual(
                projid_file.read_text(encoding="utf-8").splitlines(),
                ["teamxa:210000", "team.a:210001"],
            )
            self.assertEqual(
                projects_file.read_text(encoding="utf-8").strip(),
                f"210001:{group_path}",
            )

    @staticmethod
    def _write_fake_command(path: Path) -> None:
        """Write the fake command for `ShellPortabilityContractTests`.

        Inputs: `path` (Path) path. Output: None.
        """
        path.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env bash
                exit 0
                """
            ),
            encoding="utf-8",
        )
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
