"""Regression checks for repository-level documentation drift."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.agent_instruction_helpers import read_instruction_contract

import yaml


class RepositoryDocumentationRegressionTests(unittest.TestCase):
    """Regression tests for repository documentation contracts."""

    @classmethod
    def setUpClass(cls) -> None:
        """Prepare shared fixtures for `RepositoryDocumentationRegressionTests` checks.

        Inputs: unittest supplies the class. Output: prepares shared fixtures for these checks.
        """
        cls.repo_root = Path(__file__).resolve().parents[1]
        cls.compose_data = yaml.safe_load(
            (cls.repo_root / "docker-compose.yml").read_text(encoding="utf-8")
        )
        cls.services = cls.compose_data["services"]

    def read_text(self, relative_path: str) -> str:
        """Read the text for `RepositoryDocumentationRegressionTests`.

        Inputs: `relative_path` (str). Output: `str`.
        """
        return (self.repo_root / relative_path).read_text(encoding="utf-8")

    def git_files(self, *patterns: str) -> list[str]:
        """Return repository paths that match the supplied git patterns.

        Inputs: `*patterns`. Output: `list[str]`.
        """
        git_path = shutil.which("git")
        self.assertIsNotNone(git_path)
        output = subprocess.check_output(
            [
                git_path,
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                *patterns,
            ],
            cwd=self.repo_root,
            text=True,
        )
        return [line for line in output.splitlines() if line]

    def git_file_count(self, *patterns: str) -> int:
        """Count repository paths that match the supplied git patterns.

        Inputs: `*patterns`. Output: `int`.
        """
        return len(self.git_files(*patterns))

    def literal_assignment(self, relative_path: str, name: str) -> object:
        """Return a literal module-level assignment from a Python file.

        Inputs: `relative_path` (str), `name` (str) name. Output: `object`. Raises:
        AssertionError when validation or the called operation fails.
        """
        module = ast.parse(self.read_text(relative_path))
        for node in module.body:
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == name
            ):
                return ast.literal_eval(node.value)
        raise AssertionError(f"{relative_path} is missing {name}")

    def test_root_security_policy_exists_and_points_to_canonical_docs(self) -> None:
        """Verify the root security policy exists and points to canonical docs safety boundary.

        Inputs: repository fixtures. Output: fails on regressions when root security policy exists and points to canonical docs accepts unsafe input.
        """
        root_security = self.repo_root / "SECURITY.md"
        github_security = self.repo_root / ".github" / "SECURITY.md"
        self.assertTrue(
            root_security.exists(), "Repository root SECURITY.md is missing"
        )
        self.assertTrue(github_security.exists(), ".github/SECURITY.md is missing")
        root_text = root_security.read_text(encoding="utf-8")
        self.assertIn("docs/SECURITY.md", root_text)
        self.assertIn(
            "https://github.com/ZMB-UZH/omero-docker-extended/security/policy",
            root_text,
        )
        self.assertNotIn("security/advisories/new", root_text)
        self.assertIn(
            "https://github.com/ZMB-UZH/omero-docker-extended/blob/main/docs/SECURITY.md",
            github_security.read_text(encoding="utf-8"),
        )
        self.assertTrue((self.repo_root / "docs" / "SECURITY.md").exists())

    def test_csrf_playbook_does_not_offer_an_exception_to_regression_guard(
        self,
    ) -> None:
        """Inputs: CSRF guidance. Output: no exception to the unconditional RG006 rule."""
        playbook = self.read_text(
            "docs/reference/ai-agent-security-prevention-playbook.md"
        )
        section = playbook.split("### 6. Django responses", 1)[1].split("### 7.", 1)[0]
        self.assertIn("RG006 rejects every `csrf_exempt` use", section)
        self.assertIn("does not replace CSRF protection", section)
        self.assertNotIn("unless there is a documented, reviewed reason", section)
        self.assertNotIn("When a CSRF exemption remains necessary", section)

    def test_deployment_docs_require_env_verification_and_trusted_tls(self) -> None:
        """Inputs: deployment guidance. Output: no implicit env or weak TLS advice."""
        readme = self.read_text("README.md")
        self.assertNotIn("always assume the corresponding non-example", readme)
        self.assertIn("verify runtime files", readme)
        self.assertIn("never regenerate or normalize operator-owned values", readme)
        self.assertNotIn("without strong certificate verification", readme)
        configuration = self.read_text("docs/deployment/configuration.md")
        quickstart = self.read_text("docs/deployment/quickstart.md")
        for text in (configuration, quickstart):
            self.assertIn("trusted TLS certificate", text)
            self.assertIn("do not disable certificate verification", text)
            self.assertIn("CONFIG_omero_web_csrf__trusted__origins", text)
        self.assertIn("same Docker network", configuration)
        self.assertIn("published host binding", configuration)

    def test_cleanup_guidance_preserves_deployment_data_and_scopes_evidence(
        self,
    ) -> None:
        """Inputs: cleanup guidance. Output: preserved data and scoped verification."""
        playbook = self.read_text("docs/reference/ai-agent-runtime-playbook.md")
        skill = self.read_text(".agents/skills/verification-loop/SKILL.md")
        self.assertIn("A fresh-install image inventory is not a data reset.", playbook)
        self.assertIn("separate approval for each pre-existing object", playbook)
        self.assertIn(
            "count release tags separately from OCI manifest objects", playbook
        )
        self.assertIn(
            "untagged child referenced by a retained index is not stale", playbook
        )
        self.assertIn(
            "Never use the registry UI's object count as a deletion target", playbook
        )
        self.assertIn("unchanged persistent mounts/configuration", playbook)
        self.assertIn("immutable image ID and build inputs", skill)

    def test_github_community_standard_files_exist(self) -> None:
        """Verify github community standard files exist.

        Inputs: repository fixtures. Output: fails on regressions in github community standard files exist.
        """
        expected_paths = (
            "CODE_OF_CONDUCT.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            ".github/SECURITY.md",
            ".github/ISSUE_TEMPLATE/bug_report.yml",
            ".github/ISSUE_TEMPLATE/feature_request.yml",
            ".github/ISSUE_TEMPLATE/config.yml",
            ".github/pull_request_template.md",
        )
        for relative_path in expected_paths:
            with self.subTest(relative_path=relative_path):
                path = self.repo_root / relative_path
                self.assertTrue(path.is_file(), f"Missing {relative_path}")
                self.assertGreater(
                    len(path.read_text(encoding="utf-8").strip()),
                    0,
                    f"{relative_path} is empty",
                )

        code_of_conduct = self.read_text("CODE_OF_CONDUCT.md")
        contributing = self.read_text("CONTRIBUTING.md")
        issue_config = self.read_text(".github/ISSUE_TEMPLATE/config.yml")
        pr_template = self.read_text(".github/pull_request_template.md")

        self.assertIn("Reporting", code_of_conduct)
        self.assertIn("security/policy", code_of_conduct)
        self.assertNotIn("security/advisories/new", code_of_conduct)
        self.assertIn("tools/run_local_workflow_gates.py", contributing)
        self.assertIn("blank_issues_enabled: false", issue_config)
        self.assertIn("Security vulnerability", issue_config)
        self.assertIn("security/policy", issue_config)
        self.assertNotIn("security/advisories/new", issue_config)
        self.assertIn("## Verification", pr_template)

    def test_admin_download_templates_neutralize_spreadsheet_formulas(self) -> None:
        """Verify admin downloads neutralize spreadsheet formula cells.

        Inputs: repository templates. Output: asserts formula-neutralizing helpers.
        """
        logs_template = self.read_text(
            "omeroweb_admin_tools/templates/omeroweb_admin_tools/logs.html"
        )
        storage_template = self.read_text(
            "omeroweb_admin_tools/templates/omeroweb_admin_tools/storage.html"
        )

        self.assertIn("escapeSpreadsheetCell", logs_template)
        self.assertIn("replace(/[\\t\\r\\n]+/g, ' ')", logs_template)
        self.assertIn("/^[=+\\-@\\t\\r\\n]/.test(text)", logs_template)
        self.assertIn("].map(escapeSpreadsheetCell).join('\\t')", logs_template)

        self.assertIn("function csvCell(value)", storage_template)
        self.assertIn("escapeSpreadsheetCell(value).replace", storage_template)
        self.assertIn("/^[=+\\-@]/.test(text)", storage_template)
        self.assertNotIn("JSON.stringify(row.primary)", storage_template)
        self.assertIn(".map(csvCell).join(',')", storage_template)

    def test_resource_monitoring_service_health_avoids_label_innerhtml(self) -> None:
        """Verify resource monitoring service names are inserted as text.

        Inputs: resource monitoring template. Output: asserts text-only rendering.
        """
        template = self.read_text(
            "omeroweb_admin_tools/templates/omeroweb_admin_tools/resource_monitoring.html"
        )
        function_match = re.search(
            r"function renderServiceHealth\(services\) \{(?P<body>.*?)\n}\n\n",
            template,
            re.DOTALL,
        )
        self.assertIsNotNone(function_match)
        body = function_match.group("body")
        self.assertIn("document.createElement('span')", body)
        self.assertIn("pill.textContent", body)
        self.assertIn("appendChild(pill)", body)
        self.assertNotIn(".innerHTML", body)

    def test_omp_dataset_table_renders_omero_names_as_text(self) -> None:
        """Verify OMP dataset names are inserted as text, not markup.

        Inputs: OMP index template. Output: asserts names are rendered as text.
        """
        template = self.read_text(
            "omeroweb_omp_plugin/templates/omeroweb_omp_plugin/index.html"
        )
        function_match = re.search(
            r"function renderDatasetRows\(datasets, options = \{\}\) \{"
            r"(?P<body>.*?)\n    }\n\n    // Apply Dataset Sort",
            template,
            re.DOTALL,
        )
        self.assertIsNotNone(function_match)
        body = function_match.group("body")
        self.assertIn("document.createElement('input')", body)
        self.assertIn("datasetNameCell.textContent", body)
        self.assertIn(
            "row.append(checkCell, datasetNameCell, datasetIdCell, imageCountCell)",
            body,
        )
        self.assertNotIn("row.innerHTML", body)
        self.assertNotIn("${ds.name", body)

    def test_resource_monitoring_prefers_same_origin_dashboards(self) -> None:
        """Dashboard buttons stay behind the authenticated OMERO.web origin.

        Inputs: repository fixtures. Output: asserts dashboard URL ordering and
        diagnostic copy.
        """
        template = self.read_text(
            "omeroweb_admin_tools/templates/omeroweb_admin_tools/resource_monitoring.html"
        )
        expected_orders = (
            ("dashboard_proxy_url", "dashboard_external_url"),
            ("database_dashboard_proxy_url", "database_dashboard_external_url"),
            (
                "plugin_database_dashboard_proxy_url",
                "plugin_database_dashboard_external_url",
            ),
            ("redis_dashboard_proxy_url", "redis_dashboard_external_url"),
        )
        for proxy_key, external_key in expected_orders:
            with self.subTest(proxy_key=proxy_key):
                self.assertLess(template.index(proxy_key), template.index(external_key))

        self.assertIn("diag?.socket_required === true", template)
        self.assertNotIn("mount the host socket", template)
        self.assertIn("Endpoint probes", template)
        self.assertNotIn("volumes: - /var/run/docker.sock", template)

    def test_publication_contract_preserves_history_and_uses_verified_account(
        self,
    ) -> None:
        """Protect connector defaults without requiring destructive history cleanup.

        Inputs: publication contract. Output: verified-account defaults and
        separate historical migration approval remain mandatory.
        """
        contract = self.read_text("docs/reference/ai-agent-task-contracts.md")
        for required in (
            "authenticated account",
            "effective\n   write permission",
            "Omit author and committer overrides",
            "expected head and no force",
            "Do not rewrite published history",
            "explicit migration scope and verified preservation checks",
            "no CLI/PAT fallback",
        ):
            self.assertIn(required, contract)
        for obsolete in (
            "AI Agent <>",
            "Co-authored-by: AI Agent",
            "git -c user.name=",
        ):
            self.assertNotIn(obsolete, contract)

    def test_readme_repository_layout_paths_exist_and_stay_concise(self) -> None:
        """Verify README repository layout describes real paths compactly.

        Inputs: repository fixtures. Output: fails on missing paths or verbose descriptions.
        """
        readme = self.read_text("README.md")
        match = re.search(
            r"<summary><h2>Repository layout</h2></summary>.*?```text\n"
            r"(?P<layout>.*?)\n```",
            readme,
            re.DOTALL,
        )
        self.assertIsNotNone(match, "README repository layout block is missing")
        layout = match.group("layout")
        stack: dict[int, Path] = {-1: Path(".")}
        listed_paths: list[Path] = []
        errors: list[str] = []

        for line in layout.splitlines():
            if line.strip() == ".":
                continue
            line_match = re.match(
                r"^(?P<prefix>[│ ]*)[├└]── (?P<body>.*?)(?:\s+#\s*(?P<desc>.*))?$",
                line,
            )
            self.assertIsNotNone(line_match, f"Malformed layout line: {line}")
            prefix = line_match.group("prefix")
            body = line_match.group("body").strip()
            description = (line_match.group("desc") or "").strip()
            depth = len(prefix) // 4
            parent = stack.get(depth - 1, Path("."))
            relative = parent / body.rstrip("/")
            if body.endswith("/"):
                stack[depth] = relative
            else:
                stack.pop(depth, None)

            if len(description) > 72:
                errors.append(f"description too long: {line}")
            if "Docker" in description and not description.startswith("Docker"):
                errors.append(
                    f"description has mid-sentence Docker capitalization: {line}"
                )
            if any(marker in body for marker in ("*", "?")):
                matches = sorted(self.repo_root.glob(str(relative)))
                if not matches:
                    errors.append(f"glob has no matches: {relative}")
                continue

            full_path = self.repo_root / relative
            if body.endswith("/"):
                if not full_path.is_dir():
                    errors.append(f"missing directory: {relative}")
            elif not full_path.exists():
                errors.append(f"missing path: {relative}")
            listed_paths.append(relative)

        duplicates = sorted(
            str(path) for path in set(listed_paths) if listed_paths.count(path) > 1
        )
        if duplicates:
            errors.append(f"duplicate layout path(s): {', '.join(duplicates)}")
        self.assertEqual([], errors)

    def test_docs_do_not_imply_multiple_project_maintainers(self) -> None:
        """Verify docs do not imply multiple project maintainers.

        Inputs: repository fixtures. Output: fails on regressions in docs do not imply multiple project maintainers.
        """
        plural_voice_patterns = {
            "plural pronoun": re.compile(
                r"\b(we|we're|we’ve|we've|we’ll|we'll|we’d|we'd|our|ours|"
                r"ourselves|us|let's|lets)\b",
                re.IGNORECASE,
            ),
            "plural maintainer role": re.compile(
                r"\b(maintainers|multi-maintainer|development team|team|"
                r"future developers)\b",
                re.IGNORECASE,
            ),
        }
        upstream_developer_url = re.compile(
            r"https://omero\.readthedocs\.io/.*/developers/"
        )
        mermaid_edge = re.compile(r"^\s*[A-Z][A-Z0-9]*\s*--?>")
        informal_singular = re.compile(
            r"\b(I'm|I’ve|I've|I’ll|I'll|I’d|I'd|me|my|mine|myself)\b|"
            r"(?<![-/])\bI\b(?![/\[])"
        )
        personal_voice_patterns = {
            **plural_voice_patterns,
            "informal singular": informal_singular,
        }
        checked_suffixes = {
            ".json",
            ".md",
            ".mdc",
            ".rst",
            ".txt",
            ".yaml",
            ".yml",
        }
        checked_names = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "README.md"}
        offenders: list[str] = []
        for relative_path in self.git_files():
            path = Path(relative_path)
            if path.parts and path.parts[0] == "third_party":
                continue
            if (
                path.suffix.lower() not in checked_suffixes
                and path.name not in checked_names
            ):
                continue
            text = self.read_text(relative_path)
            for line_number, line in enumerate(text.splitlines(), start=1):
                if upstream_developer_url.search(line):
                    continue
                if mermaid_edge.search(line):
                    continue
                for pattern_name, pattern in personal_voice_patterns.items():
                    if pattern.search(line):
                        offenders.append(
                            f"{relative_path}:{line_number}: {pattern_name}: {line}"
                        )

        self.assertEqual([], offenders)

    def test_code_scanning_runbook_records_current_root_security_state(
        self,
    ) -> None:
        """Verify the code scanning runbook records current root security state safety boundary.

        Inputs: repository fixtures. Output: fails on regressions when code scanning runbook records current root security state accepts unsafe input.
        """
        runbook_text = self.read_text("docs/operations/code-scanning.md")
        normalized_runbook_text = " ".join(runbook_text.split())
        self.assertIn(
            "GitHub reported **3 open alerts on the default branch",
            runbook_text,
        )
        self.assertIn(
            "Last live GitHub code-scanning refresh: **2026-08-22**",
            runbook_text,
        )
        self.assertIn("## Scanner Upgrade Compatibility Gate", runbook_text)
        self.assertIn("tools/sarif_result_guard.py", runbook_text)
        self.assertIn("Hadolint 2.14.0", runbook_text)
        self.assertIn("**3 grouped issues**", runbook_text)
        self.assertIn("**109 issue occurrences**", runbook_text)
        self.assertIn("**0 dependency vulnerability occurrences**", runbook_text)
        expected_scanner_snapshot_commit = "".join(
            (
                "00c9e9c7",
                "390f9181",
                "30cde53e",
                "e2923c56",
                "79de6718",
            )
        )
        self.assertIn(expected_scanner_snapshot_commit, runbook_text)
        self.assertIn("latest_commit_oid", runbook_text)
        self.assertIn(
            "GitHub closed the Trivy `DS002`,",
            runbook_text,
        )
        self.assertIn("CodeQL file-level findings in", runbook_text)
        self.assertIn("transient Semgrep", runbook_text)
        self.assertIn(
            "3 remaining GitHub alerts were repository-level",
            normalized_runbook_text,
        )
        self.assertIn(
            "`MaintainedID` Scorecard alert was no longer open",
            normalized_runbook_text,
        )
        self.assertIn("`SH-3015` shell portability finding", normalized_runbook_text)
        self.assertNotIn("should clear on the next workflow refresh", runbook_text)
        self.assertIn(
            "~~Add a `SECURITY.md` to the repository root.~~ **Done in-tree**",
            runbook_text,
        )

        resolved_text = self.read_text(
            "docs/reference/code-scanning-resolved-findings.md"
        )
        self.assertIn(
            "Live GitHub code scanning showed only repository-level", resolved_text
        )
        self.assertIn("historical 2026-03-31 snapshot", resolved_text)
        self.assertNotIn("remain open", resolved_text)

    def test_docs_match_supervisord_program_topology(self) -> None:
        """Verify docs match supervisord program topology.

        Inputs: repository fixtures. Output: fails on regressions in docs match supervisord program topology.
        """
        supervisord_text = self.read_text("supervisord.conf")
        programs = sorted(re.findall(r"^\[program:([^\]]+)\]", supervisord_text, re.M))
        self.assertEqual(
            [
                "imaris-celery-worker",
                "omero-web",
                "storage-quota-reconcile-loop",
                "tools-celery-worker",
            ],
            programs,
        )

        expected_phrases = {
            "docs/reference/ai-agent-task-contracts.md": "storage-quota reconciliation loop under `supervisord`",
            "ARCHITECTURE.md": "The `omeroweb` container runs four processes via supervisord",
            "docs/RELIABILITY.md": "The `omeroweb` container runs four processes via supervisord",
            "docs/architecture/system-overview.md": "as four supervised processes",
            "docs/references/docker-compose-llms.txt": "storage-quota reconciliation loop via supervisord",
        }
        for relative_path, phrase in expected_phrases.items():
            with self.subTest(relative_path=relative_path):
                self.assertIn(phrase, self.read_text(relative_path))

    def test_docs_planning_uses_default_branch_change_records(self) -> None:
        """Verify docs planning uses default branch change records.

        Inputs: repository fixtures. Output: fails on regressions in docs planning uses default branch change records.
        """
        planning_paths = (
            "docs/PLANS.md",
            "docs/index.md",
            "docs/PRODUCT_SENSE.md",
            "docs/QUALITY_SCORE.md",
            "docs/design-docs/core-beliefs.md",
            "docs/exec-plans/tech-debt-tracker.md",
            "docs/exec-plans/completed/README.md",
        )
        stale_tokens = (
            "single PR",
            "multi-PR",
            "PR-level",
            "pull request description",
            "PR link",
            "reference it in the PR",
            "before merge",
        )
        for relative_path in planning_paths:
            text = self.read_text(relative_path)
            with self.subTest(relative_path=relative_path):
                for token in stale_tokens:
                    self.assertNotIn(token, text)

        for relative_path in (
            "docs/PLANS.md",
            "docs/index.md",
            "docs/PRODUCT_SENSE.md",
            "docs/design-docs/core-beliefs.md",
        ):
            with self.subTest(default_branch_path=relative_path):
                self.assertIn("default-branch", self.read_text(relative_path))

    def test_completed_knowledge_base_plan_is_not_active(self) -> None:
        """Verify completed knowledge base plan is not active.

        Inputs: repository fixtures. Output: fails on regressions in completed knowledge base plan is not active.
        """
        active_plan = (
            self.repo_root / "docs/exec-plans/active/knowledge-base-bootstrap.md"
        )
        completed_plan = (
            self.repo_root / "docs/exec-plans/completed/knowledge-base-bootstrap.md"
        )
        self.assertFalse(active_plan.exists())
        self.assertTrue(completed_plan.exists())
        self.assertIn(
            "completed docs knowledge-base bootstrap outcomes",
            self.read_text("docs/index.md"),
        )
        completed_text = completed_plan.read_text(encoding="utf-8")
        self.assertIn("Status: completed.", completed_text)
        self.assertIn("tools/lint_docs_structure.py", completed_text)

    def test_quality_docs_reflect_current_plugin_test_baseline(self) -> None:
        """Verify quality docs reflect current plugin test baseline.

        Inputs: repository fixtures. Output: fails on regressions in quality docs reflect current plugin test baseline.
        """
        quality_text = self.read_text("docs/QUALITY_SCORE.md")
        tracker_text = self.read_text("docs/exec-plans/tech-debt-tracker.md")
        backlog_text = self.read_text(
            "docs/exec-plans/active/repo-improvements-and-fixes-backlog.md"
        )
        quality_plan_text = self.read_text(
            "docs/exec-plans/active/repo-quality-skills-hooks-actions.md"
        )
        self.assertIn("broad OMP/Import regression suites", quality_text)
        self.assertIn("dynamic deployment/live integration", quality_text)
        self.assertIn("CI validation of the rendered", quality_text)
        self.assertIn("Compose topology", quality_text)
        self.assertNotIn("limited unit test coverage for OMP and Import", quality_text)
        self.assertNotIn("Add unit test coverage for OMP", tracker_text)
        self.assertNotIn("Add unit test coverage for Import", tracker_text)
        self.assertIn("dynamic full-stack startup/live validation", tracker_text)
        self.assertIn("OMP has 19", backlog_text)
        self.assertIn("Import has 37", backlog_text)
        self.assertIn("33,000 test-source lines", backlog_text)
        self.assertIn("`deployment-contracts.yml` validates", backlog_text)
        self.assertNotIn("from .core_functions import *", backlog_text)
        self.assertNotIn("still has many write endpoints", backlog_text)
        self.assertNotIn("CONFIG_omero_web_debug=true", backlog_text)
        self.assertIn("dynamic full-stack startup validation", quality_plan_text)
        self.assertIn("Super-Linter shell/workflow validation", quality_plan_text)

    def test_generated_schema_docs_match_plugin_data_stores(self) -> None:
        """Verify generated schema docs match plugin data stores.

        Inputs: repository fixtures. Output: fails on regressions in generated schema docs match plugin data stores.
        """
        schema_text = self.read_text("docs/generated/db-schema.md")
        self.assertIn("OMP, Import, and Tools enhanced search", schema_text)
        self.assertIn("omeroweb_tools/services/enhanced_search_store.py", schema_text)
        self.assertIn("Enhanced-search sync state", schema_text)
        self.assertNotIn("OMP and Upload", schema_text)

        for relative_path in (
            "omeroweb_omp_plugin/services/data_store.py",
            "omeroweb_import/services/data_store.py",
            "omeroweb_tools/services/enhanced_search_store.py",
        ):
            with self.subTest(relative_path=relative_path):
                self.assertIn(
                    "CREATE TABLE IF NOT EXISTS", self.read_text(relative_path)
                )

    def test_ollama_and_ai_provider_docs_match_code_and_compose(self) -> None:
        """Verify ollama and ai provider docs match code and compose.

        Inputs: repository fixtures. Output: fails on regressions in ollama and ai provider docs match code and compose.
        """
        compose_text = self.read_text("docker-compose.yml")
        provider_options = self.literal_assignment(
            "omeroweb_omp_plugin/services/ai_providers.py",
            "AI_PROVIDER_OPTIONS",
        )
        self.assertIsInstance(provider_options, list)
        provider_labels = [option["label"] for option in provider_options]
        self.assertEqual(
            ["Local", "Groq", "Gemini", "Claude", "Perplexity", "xAI", "Cohere"],
            provider_labels,
        )
        self.assertIn('image: "ollama/ollama:0.40.26"', compose_text)
        self.assertIn(
            '_OLLAMA_PORT = "11434"', self.read_text("omeroweb_omp_plugin/constants.py")
        )

        expected_provider_text = "Local/Ollama, Groq, Gemini, Claude, Perplexity, xAI"
        for relative_path in (
            "README.md",
            "docs/architecture/system-overview.md",
            "docs/deployment/configuration.md",
            "docs/plugins/omp-plugin.md",
            "docs/plugins/omp-plugin-workflow.md",
        ):
            with self.subTest(relative_path=relative_path):
                self.assertIn(expected_provider_text, self.read_text(relative_path))

        expected_ollama_docs = {
            "README.md": "ollama/ollama:0.40.26",
            "docs/architecture/system-overview.md": "### Local AI inference (`ollama`)",
            "docs/reference/service-endpoints.md": "ollama:11434",
            "docs/references/docker-compose-llms.txt": "ollama/ollama:0.40.26",
            "env/omeroweb_example.env": "OMP_OLLAMA_MODEL=ministral-3:3b",
        }
        for relative_path, phrase in expected_ollama_docs.items():
            with self.subTest(ollama_path=relative_path):
                self.assertIn(phrase, self.read_text(relative_path))

        ollama_design = self.read_text(
            "docs/design-docs/ai-filename-parsing-investigation.md"
        )
        self.assertIn("must be pulled before first use", ollama_design)
        self.assertNotIn("auto-pulled on first use", ollama_design)

    def test_readme_service_images_match_compose(self) -> None:
        """Inputs: service table and Compose. Output: complete, current runtime image list."""
        readme = self.read_text("README.md")
        topology = readme.split("<summary><h2>Service topology</h2></summary>", 1)[1]
        rows = re.findall(
            r"^\| `([\w-]+)`[^|\n]*\| ([^|\n]+) \|",
            topology.split("</details>", 1)[0],
            re.MULTILINE,
        )
        self.assertCountEqual(
            [name for name, _ in rows], self.services.keys() - {"redis-sysctl-init"}
        )
        for name, cell in rows:
            with self.subTest(service=name):
                service = self.services[name]
                image = service["image"].split(":-", 1)[-1].removesuffix("}")
                expected = f"`{image}`"
                if "build" in service:
                    expected = f"[{expected}]({service['build']['dockerfile']})"
                self.assertEqual(cell, expected)

    def test_compose_reference_tracks_images_and_redis_storage(self) -> None:
        """Inputs: Compose and agent reference. Output: image and Redis contracts agree."""
        reference = self.read_text("docs/references/docker-compose-llms.txt")
        for name, service in self.services.items():
            image = service.get("image")
            if isinstance(image, str) and "$" not in image:
                with self.subTest(service=name):
                    self.assertIn(image, reference)
        redis = self.services["redis"]
        self.assertIn("redis-data:/data:rw", redis["volumes"])
        self.assertIn("--appendonly", redis["command"])
        self.assertIn("persistent named volume", reference)
        self.assertIn("REDIS_APPENDONLY", reference)
        self.assertIn("REDIS_MAXMEMORY_POLICY", reference)
        self.assertNotIn("in-memory only (no persistence)", reference)
        self.assertNotIn("tmpfs-backed", reference)
        self.assertNotIn("Redis uses tmpfs", reference)

    def test_architecture_storage_descriptions_match_compose(self) -> None:
        """Inputs: architecture and Compose. Output: persistent paths are described correctly."""
        architecture = self.read_text("docs/architecture/system-overview.md")
        redis = architecture.split("### Redis (`redis`)", 1)[1].split(
            "### Local AI inference", 1
        )[0]
        ollama = architecture.split("### Local AI inference", 1)[1].split(
            "### Monitoring stack", 1
        )[0]
        self.assertIn("redis-data:/data:rw", self.services["redis"]["volumes"])
        self.assertIn("persistent `redis-data` named volume", redis)
        self.assertIn("`noeviction`", redis)
        self.assertNotIn("in-memory only", redis)
        self.assertNotIn("backed by tmpfs", redis)
        self.assertIn("required `OLLAMA_DATA_PATH`", ollama)
        self.assertIn("retain the existing model-data mount", ollama)
        self.assertIn("`OMERO_TMP_PATH`", architecture)
        self.assertNotIn("tmpfs for job files", architecture)
        self.assertNotIn("tmpfs job files", architecture)

    def test_portainer_certificate_lifecycle_is_not_conflated_with_internal_tls(
        self,
    ) -> None:
        """Inputs: endpoint documentation. Output: external certificate limits stay explicit."""
        endpoints = self.read_text("docs/reference/service-endpoints.md")
        self.assertIn("separate from the automatically renewed internal TLS", endpoints)
        self.assertIn("without automatic expiry renewal", endpoints)
        self.assertIn("clients to update their trust configuration", endpoints)
        self.assertIn("whose subject alternative names", endpoints)
        security = " ".join(self.read_text("docs/SECURITY.md").split())
        self.assertIn("does not make Docker's API read-only", security)
        self.assertNotIn("only `omeroserver`", security)

    def test_doc_compaction_requires_objective_meaning_preservation(self) -> None:
        """Verify doc compaction requires objective meaning preservation.

        Inputs: repository fixtures. Output: fails on regressions in doc compaction requires objective meaning preservation.
        """
        agents_text = read_instruction_contract(self.repo_root, "AGENTS.md")
        runtime_text = self.read_text("docs/reference/ai-agent-runtime-playbook.md")
        docs_skill_text = self.read_text(
            ".agents/skills/docs-knowledge-maintainer/SKILL.md"
        )

        self.assertIn("preserve every required meaning", agents_text)
        self.assertIn("objective regression checks", agents_text)
        self.assertIn("If a line-count budget must change", runtime_text)
        self.assertIn("explicit phrase or behavior invariants", runtime_text)
        self.assertIn("Less is more", runtime_text)
        self.assertIn("prove full functional parity", agents_text)
        self.assertIn("satisfy every repo rule", agents_text)
        self.assertIn("fewer lines can prove full functional parity", docs_skill_text)
        for adapter_path in (
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            with self.subTest(adapter_path=adapter_path):
                adapter_text = " ".join(
                    read_instruction_contract(self.repo_root, adapter_path).split()
                )
                self.assertIn("fewer lines", adapter_text)
                self.assertRegex(adapter_text, r"(parity|full parity)")
        self.assertIn("compact rewrites", docs_skill_text)
        self.assertIn("dropping required meaning", docs_skill_text)

    def test_agent_verification_is_efficient_without_reducing_quality(self) -> None:
        """Require input-aware test deduplication and one final full matrix.

        Inputs: repository instruction fixtures. Output: verifies efficient
        verification rules retain the final-tree quality gate.
        """
        agents_text = read_instruction_contract(self.repo_root, "AGENTS.md")
        context_skill = self.read_text(".agents/skills/context-budget/SKILL.md")
        verification_skill = self.read_text(".agents/skills/verification-loop/SKILL.md")
        runtime_text = self.read_text("docs/reference/ai-agent-runtime-playbook.md")

        for text in (agents_text, context_skill, verification_skill, runtime_text):
            with self.subTest(surface=text[:40]):
                self.assertIn("verification ledger", text)
                self.assertIn("full", text)
                self.assertIn("final tree", text)
        self.assertIn("do not rerun an unchanged gate", context_skill)
        self.assertIn("Do not repeat a passing command", verification_skill)
        self.assertIn("Parallelize independent read-only gates", runtime_text)
        self.assertIn("Serialize", runtime_text)
        self.assertIn("persistent storage", runtime_text)
        self.assertIn("reuse fresh evidence", agents_text)
        self.assertIn("stable final tree", agents_text)
        for adapter_path in (
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            with self.subTest(adapter_path=adapter_path):
                adapter_text = " ".join(
                    read_instruction_contract(self.repo_root, adapter_path).split()
                )
                self.assertIn("reuse fresh evidence", adapter_text)
                self.assertIn("do not repeat a passing check", adapter_text)

    def test_agent_instructions_close_proven_retry_loops_after_verification(
        self,
    ) -> None:
        """Verify agent instructions close proven retry loops after verification.

        Inputs: repository fixtures. Output: fails on regressions in agent instructions close proven retry loops after verification.
        """
        agents_text = read_instruction_contract(self.repo_root, "AGENTS.md")
        runtime_text = self.read_text("docs/reference/ai-agent-runtime-playbook.md")
        runbook_text = self.read_text("docs/operations/code-scanning.md")
        docs_skill_text = self.read_text(
            ".agents/skills/docs-knowledge-maintainer/SKILL.md"
        )

        self.assertIn("proven avoidable retry/error loop", agents_text)
        self.assertIn("only after the correct workflow is verified", agents_text)
        self.assertIn("repo instruction, runbook, script, or helper", runtime_text)
        self.assertIn("establish the correct workflow end to end", runtime_text)
        self.assertIn("regression coverage", runtime_text)
        self.assertIn("documented scanner command or helper", runbook_text)
        self.assertIn("correct scanner workflow end to end", runbook_text)
        self.assertIn("proven avoidable retry/error loop", docs_skill_text)

        adapter_paths = (
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        )
        for adapter_path in adapter_paths:
            with self.subTest(adapter_path=adapter_path):
                adapter_text = " ".join(
                    read_instruction_contract(self.repo_root, adapter_path).split()
                )
                self.assertIn("proven avoidable retry/error loop", adapter_text)
                self.assertIn("correct workflow", adapter_text)

    def test_codex_security_scan_requires_explicit_user_authorization(
        self,
    ) -> None:
        """Verify Codex Security scan instructions require explicit user authorization.

        Inputs: repository fixtures. Output: fails on regressions in Codex Security scan permission boundaries.
        """
        expected_phrases = (
            "multi-worker vulnerability scanning is on-demand only",
            "pause and clearly ask the user",
            "exact scan target, mode, and worker/subagent use",
            "explicit user approval or the Codex Security UI Start Scan handoff",
            "all edits, commits, pushes, releases, and reconciliation stay in the parent session",
        )
        for relative_path in (
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            text = " ".join(
                read_instruction_contract(self.repo_root, relative_path).split()
            )
            with self.subTest(relative_path=relative_path):
                for phrase in expected_phrases:
                    self.assertIn(phrase, text)

    def test_agent_instructions_require_fresh_code_live_runtime_verification(
        self,
    ) -> None:
        """Verify agent instructions require fresh code live runtime verification.

        Inputs: repository fixtures. Output: fails on regressions in agent instructions require fresh code live runtime verification.
        """
        runtime_text = self.read_text("docs/reference/ai-agent-runtime-playbook.md")
        verifier_text = self.read_text(".agents/skills/omero-runtime-verifier/SKILL.md")
        verification_text = self.read_text(".agents/skills/verification-loop/SKILL.md")

        self.assertIn("fresh-code live verification before commit/push", runtime_text)
        self.assertIn("exact checkout under test", runtime_text)
        self.assertIn("not a reason to skip live verification", runtime_text)
        self.assertIn("preserve unrelated dirty work non-destructively", runtime_text)
        self.assertIn("changed mechanisms end to end", runtime_text)
        self.assertIn("rebuild/inject/restart affected containers", verifier_text)
        self.assertIn("exact checkout before testing", verifier_text)
        self.assertIn("Do not treat stale or dirty live state", verification_text)
        for adapter_path in (
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            with self.subTest(adapter_path=adapter_path):
                adapter_text = " ".join(
                    read_instruction_contract(self.repo_root, adapter_path).split()
                )
                self.assertIn("exact", adapter_text)
                self.assertIn("before commit/push", adapter_text)
                self.assertIn("dirty", adapter_text)
                self.assertIn("rebuild", adapter_text)

    def test_deepsource_repo_file_is_retired_from_agent_routing(self) -> None:
        """Verify deepsource repo file is retired from agent routing.

        Inputs: repository fixtures. Output: fails on regressions in deepsource repo file is retired from agent routing.
        """
        expected_phrase = (
            "Do not search for, create, restore, or edit `.deepsource.toml`"
        )
        expected_runbook_phrase = "Do not look for `.deepsource.toml`"
        self.assertFalse(
            (self.repo_root / ".deepsource.toml").exists(),
            "DeepSource repo-file configuration must remain retired.",
        )
        runbook_text = self.read_text("docs/operations/code-scanning.md")
        normalized_runbook_text = " ".join(runbook_text.split())
        normalized_agents_text = " ".join(
            read_instruction_contract(self.repo_root, "AGENTS.md").split()
        )
        self.assertIn(
            "do not search for, create, restore, or edit",
            normalized_agents_text.lower(),
        )
        self.assertIn("`.deepsource.toml`", normalized_agents_text)
        for adapter_path in (
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            self.assertIn(
                ".deepsource.toml",
                read_instruction_contract(self.repo_root, adapter_path),
            )
        self.assertIn(expected_phrase, normalized_runbook_text)
        self.assertIn(
            "GitHub PAT is not a DeepSource API credential", normalized_runbook_text
        )
        self.assertIn(
            "ask the user for the exact credential immediately",
            normalized_runbook_text,
        )
        self.assertIn("Do not keep retrying", runbook_text)
        self.assertIn("confirm all GitHub workflows are green", runbook_text)
        self.assertIn("compare grouped issues plus issue occurrences", runbook_text)
        self.assertIn("If either count increased", runbook_text)
        self.assertIn("skipped or unavailable, not zero", normalized_runbook_text)
        self.assertIn("subscription", normalized_runbook_text)
        self.assertIn("skipped or unavailable", normalized_runbook_text)
        self.assertIn(
            "continue every other local and GitHub workflow verification step",
            normalized_runbook_text,
        )
        self.assertIn("grouped issues from issue occurrences", normalized_runbook_text)
        self.assertIn("latest_commit_oid", normalized_runbook_text)
        self.assertIn("lagged snapshot", normalized_runbook_text)
        self.assertIn("command -v gh", runbook_text)
        self.assertIn("gh run view <run-id> --log-failed", runbook_text)
        self.assertIn("tools/scanner_inventory.py github-code-scanning", runbook_text)
        self.assertIn("tools/scanner_inventory.py deepsource", runbook_text)
        self.assertIn("tools/scanner_inventory.py deepsource-issues", runbook_text)
        self.assertIn("prompts without echo on a TTY", runbook_text)
        self.assertIn("Never paste PATs into command arguments", runbook_text)
        self.assertIn(
            "read-only scanner inventory, not agent publication", runbook_text
        )
        self.assertIn("official GitHub connector", runbook_text)
        self.assertIn("no CLI/PAT fallback", runbook_text)
        self.assertIn(
            "repository write permission and expected head",
            runbook_text,
        )
        self.assertIn("temp files", runbook_text)
        self.assertIn("newest supported version", runbook_text)
        self.assertIn("do not pin stale dates", runbook_text)
        self.assertNotIn('"X-GitHub-Api-Version": "2022-11-28"', runbook_text)
        self.assertNotIn("Authorization: Bearer $GITHUB_TOKEN", runbook_text)
        self.assertIn('--branch "${default_branch}"', runbook_text)
        scanner_tool_text = self.read_text("tools/scanner_inventory.py")
        self.assertIn("getpass.getpass", scanner_tool_text)
        self.assertIn("https://api.github.com/versions", scanner_tool_text)
        self.assertIn(
            "GitHub versions request returned no supported versions", scanner_tool_text
        )
        self.assertIn('"X-GitHub-Api-Version": api_version', scanner_tool_text)
        self.assertIn("https://api.deepsource.com/graphql/", scanner_tool_text)
        self.assertIn("DeepSource API returned GraphQL errors", scanner_tool_text)
        self.assertIn("issueOccurrences(first: 1)", scanner_tool_text)
        self.assertIn("dependencyVulnerabilityOccurrences(first: 1)", scanner_tool_text)
        self.assertIn("occurrences(first: $occurrenceLimit)", scanner_tool_text)
        git_push_tool_text = self.read_text("tools/git_push_with_pat.py")
        self.assertIn("getpass.getpass", git_push_tool_text)
        self.assertIn("GIT_ASKPASS", git_push_tool_text)
        self.assertIn("GIT_PAT_SOCKET", git_push_tool_text)
        self.assertNotIn("GIT_PAT_FILE", git_push_tool_text)
        self.assertNotIn("write_text(token", git_push_tool_text)
        self.assertIn("credential.https://github.com.helper=", git_push_tool_text)
        self.assertIn("GIT_TERMINAL_PROMPT", git_push_tool_text)
        self.assertIn(
            expected_runbook_phrase,
            self.read_text(".agents/skills/security-finding-triager/SKILL.md"),
        )
        expected_auth_phrase = "ask immediately and pause publication"
        for adapter_path in (
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
        ):
            adapter_text = read_instruction_contract(self.repo_root, adapter_path)
            normalized_adapter_text = " ".join(adapter_text.split())
            self.assertIn(".deepsource.toml", adapter_text)
            self.assertIn("ask immediately", normalized_adapter_text)
            self.assertIn("authenticated account", normalized_adapter_text)
            self.assertIn("no CLI/PAT fallback", normalized_adapter_text)
            self.assertIn("GitHub workflows", normalized_adapter_text)
            self.assertIn("DeepSource", normalized_adapter_text)
            self.assertIn("skipped or unavailable", normalized_adapter_text)
            self.assertIn("subscription", normalized_adapter_text)
            self.assertRegex(
                normalized_adapter_text,
                r"(did not increase|no DeepSource count increase|count increased)",
            )
        self.assertIn(
            expected_auth_phrase, read_instruction_contract(self.repo_root, "CLAUDE.md")
        )
        self.assertIn(
            expected_auth_phrase,
            read_instruction_contract(
                self.repo_root, ".github/copilot-instructions.md"
            ),
        )
        self.assertIn("official GitHub connector", normalized_agents_text)
        self.assertIn("Omit author and committer overrides", normalized_agents_text)
        self.assertIn(
            "GitHub publication requires the official GitHub connector",
            normalized_agents_text,
        )
        self.assertIn(
            "do not retry auth failures or request a PAT to bypass the connector",
            normalized_agents_text,
        )
        self.assertIn(
            "DeepSource counts need explicit credentials", normalized_agents_text
        )
        self.assertIn("subscription", normalized_agents_text)
        self.assertIn("skipped or unavailable", normalized_agents_text)
        self.assertIn("continue the rest", normalized_agents_text)
        self.assertIn("ask immediately and pause", normalized_agents_text)
        self.assertIn("do not retry auth failures", normalized_agents_text)
        self.assertIn(
            "After every push, verify GitHub workflows are green",
            read_instruction_contract(self.repo_root, "AGENTS.md"),
        )
        self.assertIn(
            "issue occurrences for the pushed commit",
            read_instruction_contract(self.repo_root, "AGENTS.md"),
        )
        self.assertIn(
            "DeepSource auth or subscription failures are non-blocking",
            self.read_text(".agents/skills/security-finding-triager/SKILL.md"),
        )
        self.assertIn(
            "official GitHub connector",
            self.read_text(".agents/skills/security-finding-triager/SKILL.md"),
        )
        self.assertIn(
            "against the pre-push baseline",
            self.read_text(".agents/skills/security-finding-triager/SKILL.md"),
        )
        prevention_text = self.read_text(
            "docs/reference/ai-agent-security-prevention-playbook.md"
        )
        normalized_prevention_text = " ".join(prevention_text.split())
        self.assertIn("confirm GitHub workflows are green", prevention_text)
        self.assertIn("compare grouped issues plus issue occurrences", prevention_text)
        self.assertIn("against the pre-push baseline", normalized_prevention_text)

    def test_codeql_file_count_coverage_is_explained(self) -> None:
        """Verify codeql file count coverage is explained.

        Inputs: repository fixtures. Output: fails on regressions in codeql file count coverage is explained.
        """
        runbook_text = self.read_text("docs/operations/code-scanning.md")
        normalized_runbook_text = " ".join(runbook_text.split())
        workflow_text = self.read_text(".github/workflows/security-code-scanning.yml")

        self.assertIn("CodeQL File-Count Coverage", runbook_text)
        self.assertIn(
            "compare the tracked `.py` implementation inventory with the extracted files for the exact commit",
            normalized_runbook_text,
        )
        self.assertIn(
            "`.pyi` type stubs do not count as Python implementation",
            normalized_runbook_text,
        )
        self.assertIn(
            "Historical UI totals are not a current coverage baseline",
            normalized_runbook_text,
        )
        self.assertIn(
            "reconcile every tracked JS-family file with the extraction log",
            normalized_runbook_text,
        )
        self.assertIn("Audit — explain CodeQL language candidates", workflow_text)
        self.assertIn("git ls-files '*.py'", workflow_text)
        self.assertIn("git ls-files '*.pyi'", workflow_text)
        self.assertIn("git ls-files '*.js' '*.jsx' '*.mjs'", workflow_text)

    def test_python_acceleration_doc_scope_matches_current_tree(self) -> None:
        """Verify the acceleration analysis uses stable tracked-tree scopes.

        Inputs: repository fixtures. Output: fails when the documented footprint
        conclusion or cited production-module scope no longer matches the tree.
        """
        doc_text = self.read_text("docs/design-docs/python-acceleration-options.md")
        production_paths = self.git_files(
            "*.py",
            ":!:tests/*",
            ":!:*/tests/*",
            ":!:third_party/*",
            ":!:.agents/*",
        )
        test_paths = self.git_files("tests/*.py", "*/tests/*.py")

        production_lines = sum(
            len(self.read_text(path).splitlines()) for path in production_paths
        )
        test_lines = sum(len(self.read_text(path).splitlines()) for path in test_paths)

        self.assertGreater(len(production_paths), 0)
        self.assertGreater(len(test_paths), 0)
        self.assertGreater(test_lines, production_lines)
        self.assertIn("Most tracked Python in the repository is test code", doc_text)
        self.assertIn("git ls-files -z '*.py'", doc_text)
        self.assertIn("git ls-files -z 'tests/*.py' '*/tests/*.py'", doc_text)
        self.assertNotIn("Production Python files: `", doc_text)
        self.assertNotIn("Production Python lines: `", doc_text)
        self.assertNotIn("Test Python files: `", doc_text)
        self.assertNotIn("Test Python lines: `", doc_text)

        for relative_path in (
            "omeroweb_import/views/core_functions.py",
            "omeroweb_admin_tools/views/index_view.py",
            "omero_web_zarr/utils.py",
            "omero_imaris_connector/imaris_service.py",
            "omeroweb_omp_plugin/views/index_view.py",
            "omeroweb_import/services/omero/sem_edx_parser.py",
            "omeroweb_import/services/ome_zarr_support.py",
        ):
            with self.subTest(relative_path=relative_path):
                self.assertIn(relative_path, production_paths)
                self.assertIn(f"`{relative_path}`", doc_text)

    def test_agent_instructions_require_current_default_branch_development(
        self,
    ) -> None:
        """Verify agent instructions require current default branch development.

        Inputs: repository fixtures. Output: fails on regressions in agent instructions require current default branch development.
        """
        entrypoints = (
            "AGENTS.md",
            "CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
            ".cursor/rules/00-omero-core.mdc",
            "docs/reference/ai-agent-runtime-playbook.md",
            "docs/reference/ai-agent-integrations.md",
        )
        for path in entrypoints:
            with self.subTest(path=path):
                text = " ".join(read_instruction_contract(self.repo_root, path).split())
                self.assertIn("current remote default branch", text)
                self.assertIn("unless the user explicitly names another branch", text)
                self.assertRegex(
                    text,
                    r"([Dd]o not|never|must not) create feature branches, PR branches",
                )
                self.assertIn("draft PRs", text)

        agents_text = read_instruction_contract(self.repo_root, "AGENTS.md")
        runtime_text = self.read_text("docs/reference/ai-agent-runtime-playbook.md")
        runbook_text = self.read_text("docs/operations/code-scanning.md")
        self.assertIn("never hard-code `main`", agents_text)
        self.assertIn("temporary remote branches", agents_text)
        self.assertIn("official GitHub connector", runtime_text)
        self.assertIn("branch head without force", runtime_text)
        self.assertNotIn("tools/git_push_with_pat.py", runtime_text)
        self.assertIn(
            "official GitHub connector",
            runtime_text,
        )
        self.assertIn("Do not switch to a PAT push helper", runtime_text)
        self.assertNotIn("tools/git_push_with_pat.py origin", runtime_text)
        self.assertNotIn("tools/git_push_with_pat.py origin", runbook_text)
        self.assertNotIn("tools/git_push_with_pat.py origin main", runbook_text)
        self.assertNotIn("--branch main", runbook_text)
        self.assertIn(
            "current-remote-default-branch development rule",
            self.read_text("docs/reference/ai-agent-integrations.md"),
        )

    def test_markdownlint_command_is_pinned(self) -> None:
        """Verify the markdownlint command is pinned execution contract.

        Inputs: repository fixtures. Output: fails on regressions in markdownlint command is pinned integration.
        """
        expected = "npx --yes markdownlint-cli2@0.25.0"
        self.assertIn(expected, read_instruction_contract(self.repo_root, "AGENTS.md"))
        self.assertIn(
            expected,
            self.read_text("docs/reference/plugin-help-page-style-guide.md"),
        )
        self.assertIn(
            expected,
            self.read_text("docs/reference/ai-agent-integrations.md"),
        )

    def test_missing_host_pytest_dependencies_route_to_workflow_venv(self) -> None:
        """Verify the missing host pytest dependencies route to workflow venv execution contract.

        Inputs: repository fixtures. Output: fails on regressions in missing host pytest dependencies route to workflow venv integration.
        """
        troubleshooting_text = self.read_text("docs/troubleshooting/common.md")
        normalized_troubleshooting_text = " ".join(troubleshooting_text.split())

        self.assertIn(
            "lacks Django or optional test dependencies", troubleshooting_text
        )
        self.assertIn(
            "python3 tools/run_local_workflow_gates.py --setup-only",
            troubleshooting_text,
        )
        self.assertIn("LOCAL_WORKFLOW_GATE_VENV", troubleshooting_text)
        self.assertIn("numpy", troubleshooting_text)
        self.assertIn("numcodecs", troubleshooting_text)
        self.assertIn("matplotlib", troubleshooting_text)
        self.assertIn(
            "Use the OMERO.web runtime interpreter only for installed-container or live-runtime verification",
            normalized_troubleshooting_text,
        )
        self.assertNotIn(
            "Prefer the OMERO.web runtime interpreter for full pytest runs.",
            troubleshooting_text,
        )

    def test_explicit_manual_compose_examples_include_required_env_files(
        self,
    ) -> None:
        """Verify explicit manual compose examples include required env files.

        Inputs: repository fixtures. Output: fails on regressions in explicit manual compose examples include required env files.
        """
        tracked_docs = [
            "README.md",
            "CLAUDE.md",
            "docs/deployment/quickstart.md",
            "docs/product-specs/new-user-onboarding.md",
            "docs/references/docker-compose-llms.txt",
            "docs/troubleshooting/common.md",
        ]
        offenders: list[str] = []
        for relative_path in tracked_docs:
            for line_number, line in enumerate(
                self.read_text(relative_path).splitlines(), 1
            ):
                if (
                    "docker compose" in line
                    and "installation_paths.env" in line
                    and (
                        "omero_secrets.env" not in line or "omeroserver.env" not in line
                    )
                ):
                    offenders.append(f"{relative_path}:{line_number}:{line}")
        self.assertEqual(
            [],
            offenders,
            "Found stale compose examples without the full env contract:\n"
            + "\n".join(offenders),
        )

    def test_quickstart_missing_dot_env_exports_full_compose_contract(self) -> None:
        """Verify quickstart missing dot env exports full compose contract.

        Inputs: repository fixtures. Output: fails on regressions in quickstart missing dot env exports full compose contract.
        """
        quickstart = self.read_text("docs/deployment/quickstart.md")
        for env_file in (
            "installation_paths.env",
            "env/omero_secrets.env",
            "env/omeroserver.env",
            "env/omeroweb.env",
            "env/omero-celery.env",
            "env/grafana.env",
        ):
            self.assertIn(f"source {env_file}", quickstart)

    def test_onboarding_creates_required_runtime_env_files(self) -> None:
        """Verify onboarding creates required runtime env files.

        Inputs: repository fixtures. Output: fails on regressions in onboarding creates required runtime env files.
        """
        onboarding = self.read_text("docs/product-specs/new-user-onboarding.md")
        for template, runtime in (
            ("installation_paths_example.env", "installation_paths.env"),
            ("env/omeroserver_example.env", "env/omeroserver.env"),
            ("env/omeroweb_example.env", "env/omeroweb.env"),
            ("env/omero-celery_example.env", "env/omero-celery.env"),
            ("env/grafana_example.env", "env/grafana.env"),
            ("env/omero_secrets_example.env", "env/omero_secrets.env"),
        ):
            self.assertIn(f"cp {template} {runtime}", onboarding)

    def test_import_plugin_docs_match_current_temp_and_upload_env_contract(
        self,
    ) -> None:
        """Verify import plugin docs match current temp and upload env contract.

        Inputs: repository fixtures. Output: fails on regressions in import plugin docs match current temp and upload env contract.
        """
        import_doc = self.read_text("docs/plugins/import-plugin.md")
        import_core = self.read_text("omeroweb_import/views/core_functions.py")
        job_storage = self.read_text("omeroweb_import/services/jobs/job_storage.py")
        file_helpers = self.read_text("omeroweb_import/utils/file_helpers.py")

        self.assertIn(
            'UPLOAD_CONCURRENCY_ENV = "OMERO_WEB_UPLOAD_CONCURRENCY"',
            import_core,
        )
        self.assertIn(
            'UPLOAD_BATCH_FILES_ENV = "OMERO_WEB_UPLOAD_BATCH_FILES"', job_storage
        )
        self.assertIn('return get_plugin_tmp_dir("data")', file_helpers)
        self.assertIn('return get_plugin_tmp_dir("jobs")', file_helpers)

        self.assertIn("`OMERO_WEB_UPLOAD_CONCURRENCY`", import_doc)
        self.assertIn("`OMERO_WEB_UPLOAD_BATCH_FILES`", import_doc)
        self.assertIn("`BIOFORMATS2RAW_CLI`", import_doc)
        self.assertIn("derived from `OMERO_TMP_PATH`", import_doc)
        self.assertIn("`data/.omero-cli-home`", import_doc)
        self.assertIn("not a plugin override", import_doc)
        self.assertNotIn("`UPLOAD_CONCURRENT_LIMIT`", import_doc)
        self.assertNotIn("`UPLOAD_BATCH_SIZE`", import_doc)
        self.assertNotIn("${OMERO_IMPORT_PATH}/.omero-cli-home", import_doc)

    def test_imaris_connector_docs_cover_local_xt_env_contract(self) -> None:
        """Verify Imaris connector docs cover local XT env variables.

        Inputs: repository fixtures. Output: fails on Imaris connector doc drift.
        """
        plugin_doc = self.read_text("docs/plugins/imaris-connector-plugin.md")
        expected_fragments = (
            "`IMARIS_EXE`",
            "`IMARIS_HOME`",
            "`OMERO_WEB_HOST` / `OMERO_HOST` / `OMEROHOST`",
            "`OMERO_WEB_PORT` / `OMERO_WEB_PUBLIC_PORT` / `OMERO_PORT`",
            "`OMERO_USER` / `OMERO_USERNAME`",
            "`OMERO_IMARIS_EXPORT_DIR`",
            "`OMERO_IMARIS_DOWNLOAD_CHUNK_BYTES`",
            "`OMERO_IMARIS_UPLOAD_CHUNK_BYTES`",
            "`OMERO_IMARIS_MULTI_DOWNLOAD_WORKERS`",
            "`OMERO_IMARIS_UNIQUE_DOWNLOAD_SUFFIX`",
            "`OMERO_IMARIS_HTTP_RETRY_ATTEMPTS`",
            "`OMERO_IMARIS_HTTP_RETRY_DELAY_SECONDS`",
            "`OMERO_IMARIS_REFRESH_TIMEOUT_SECONDS`",
            "`OMERO_IMARIS_REFRESH_RETRY_ATTEMPTS`",
            "`OMERO_IMARIS_REFRESH_RETRY_DELAY_SECONDS`",
            "`OMERO_IMARIS_HEALTH_PING_INTERVAL_SECONDS`",
            "`OMERO_IMARIS_HEALTH_PING_TIMEOUT_SECONDS`",
            "`OMERO_IMARIS_HEALTH_PING_RETRY_ATTEMPTS`",
            "`OMERO_IMARIS_HEALTH_PING_RETRY_DELAY_SECONDS`",
            "`IMARIS_OMERO_CONNECTOR_ENABLE_ICEPY`",
        )
        for fragment in expected_fragments:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plugin_doc)

    def test_frontend_docs_cover_current_template_packages(self) -> None:
        """Check frontend docs cover current template packages renders the expected surface.

        Inputs: repository fixtures. Output: fails on regressions in frontend docs cover current template packages.
        """
        frontend_text = self.read_text("docs/FRONTEND.md")
        self.assertIn("<plugin_package>/templates/<plugin_package>/", frontend_text)
        self.assertIn("OMERO.web Zarr", frontend_text)
        self.assertIn("image_preview.html", frontend_text)
        self.assertIn("right_plugin.preview.js.html", frontend_text)
        for relative_path in (
            "omeroweb_omp_plugin/templates/omeroweb_omp_plugin/index.html",
            "omeroweb_import/templates/omeroweb_import/index.html",
            "omeroweb_tools/templates/omeroweb_tools/enhanced_search.html",
            "omeroweb_admin_tools/templates/omeroweb_admin_tools/index.html",
            "omero_web_zarr/templates/omero_web_zarr/image_preview.html",
        ):
            with self.subTest(relative_path=relative_path):
                self.assertTrue((self.repo_root / relative_path).exists())

    def test_service_topology_docs_match_compose_terms(self) -> None:
        """Verify service topology docs match compose terms.

        Inputs: repository fixtures. Output: fails on regressions in service topology docs match compose terms.
        """
        self.assertEqual(22, len(self.services))
        self.assertEqual("none", self.services["internal-tls"]["network_mode"])
        self.assertIn("redis-sysctl-init", self.services)
        self.assertEqual("no", str(self.services["redis-sysctl-init"].get("restart")))
        self.assertEqual("root", self.services["redis-sysctl-init"].get("user"))
        self.assertEqual(
            ["sysctl-init"], self.services["redis-sysctl-init"].get("profiles")
        )
        self.assertIn("crowdsec", self.services)
        self.assertEqual(["crowdsec"], self.services["crowdsec"].get("profiles"))
        self.assertIn("portainer", self.services)
        self.assertNotIn("profiles", self.services["portainer"])

        runtime_services = {
            name: spec
            for name, spec in self.services.items()
            if str(spec.get("restart")) != "no"
        }
        default_runtime_count = sum(
            not spec.get("profiles") for spec in runtime_services.values()
        )
        expected_phrases = [
            f"{len(self.services)} Compose services",
            f"{default_runtime_count} long-running runtime containers by default",
            f"{len(runtime_services)} when the profile-gated",
            "crowdsec",
            "redis-sysctl-init",
        ]
        tracked_docs = [
            "README.md",
            "ARCHITECTURE.md",
            "docs/reference/ai-agent-task-contracts.md",
            "docs/references/docker-compose-llms.txt",
        ]
        for relative_path in tracked_docs:
            text = self.read_text(relative_path)
            for phrase in expected_phrases:
                self.assertIn(phrase, text, f"{relative_path} is missing: {phrase}")

    def test_service_endpoint_health_table_covers_compose_healthchecks(self) -> None:
        """Verify service endpoint health table covers compose healthchecks.

        Inputs: repository fixtures. Output: fails on regressions in service endpoint health table covers compose healthchecks.
        """
        endpoint_text = self.read_text("docs/reference/service-endpoints.md")
        expected_services = sorted(
            service_name
            for service_name, service_config in self.services.items()
            if "healthcheck" in service_config
        )
        self.assertNotIn("redis-sysctl-init", expected_services)
        for service_name in expected_services:
            with self.subTest(service_name=service_name):
                self.assertIn(f"`{service_name}`", endpoint_text)

    def test_service_endpoint_route_tables_match_current_urlconfs(self) -> None:
        """Verify service endpoint route tables match current URLconf contracts.

        Inputs: repository fixtures. Output: fails on regressions in endpoint route docs.
        """
        endpoint_text = self.read_text("docs/reference/service-endpoints.md")
        expected_routes = (
            "/special-method-settings/save/",
            "/special-method-settings/load/",
            "/enhanced-search/settings/",
            "/enhanced-search/saved-queries/<int:query_id>/",
            "/progress/<str:job_id>/",
            "/upload/<str:job_id>/",
            "/import/<str:job_id>/",
            "/confirm/<str:job_id>/",
            "/prune/<str:job_id>/",
            "/status/<str:job_id>/",
            "/v0.3/image/<image_id>.zarr/.zattrs",
            "/v0.4/image/<image_id>.zarr/.zattrs",
            "/v0.3/image/<image_id>.zarr/.zgroup",
            "/v0.4/image/<image_id>.zarr/.zgroup",
            "/v0.4/preview/image/<image_id>.zarr/.zattrs",
            "/v0.4/preview/image/<image_id>.zarr/.zgroup",
            "/v0.4/preview/image/<image_id>.zarr/<level>/.zarray",
            "/v0.4/preview/image/<image_id>.zarr/<level>/<chunk>",
            "/resource-monitoring/grafana-proxy/",
            "/resource-monitoring/grafana-proxy/<path:subpath>",
            "/resource-monitoring/prometheus-proxy/",
            "/resource-monitoring/prometheus-proxy/<path:subpath>",
        )
        for route in expected_routes:
            with self.subTest(route=route):
                self.assertIn(route, endpoint_text)
        self.assertNotIn("`/special-method-settings/save/`, `/load/`", endpoint_text)
        plugin_route_text = "\n".join(
            self.read_text(path)
            for path in (
                "docs/plugins/omp-plugin.md",
                "docs/plugins/omp-plugin-workflow.md",
                "docs/plugins/import-plugin.md",
                "docs/plugins/tools-plugin.md",
            )
        )
        for stale_route in (
            "/progress/<job_id>",
            "/upload/<job_id>",
            "/confirm/<job_id>",
            "/enhanced-search/saved-queries/<query_id>",
            "/resource-monitoring/grafana-proxy/<subpath>",
        ):
            with self.subTest(stale_route=stale_route):
                self.assertNotIn(stale_route, plugin_route_text)

    def test_admin_quota_docs_match_host_side_enforcer_model(self) -> None:
        """Verify admin quota docs match the host-side enforcer model.

        Inputs: repository fixtures. Output: fails on quota documentation drift.
        """
        plugin_text = self.read_text("docs/plugins/admin-tools-plugin.md")
        workflow_text = self.read_text("docs/plugins/admin-tools-workflow.md")
        combined_text = f"{plugin_text}\n{workflow_text}"

        self.assertNotIn("ADMIN_TOOLS_QUOTA_APPLY_COMMAND_TEMPLATE", combined_text)
        self.assertNotIn("background loop applies it", workflow_text)
        self.assertIn("The host `omero-quota-enforcer` systemd", plugin_text)
        self.assertIn("host-side `omero-quota-enforcer`", workflow_text)
        self.assertIn("does not invoke\n`chattr` or `setquota` directly", plugin_text)
        self.assertIn("/OMERO/.admin-tools/group-quotas.json", plugin_text)
        self.assertIn("/OMERO/.admin-tools/quota/projects", plugin_text)
        self.assertIn("/OMERO/.admin-tools/quota/projid", plugin_text)
        self.assertIn("quota-enforcer-installed", plugin_text)
        legacy_tmp_quota_path = "/".join(("", "tmp", "omero-admin-tools", "quota"))
        self.assertNotIn(legacy_tmp_quota_path, plugin_text)

    def test_admin_tools_docs_match_runtime_env_contract(self) -> None:
        """Verify Admin Tools docs cover runtime env knobs used by code.

        Inputs: repository fixtures. Output: fails on Admin Tools env doc drift.
        """
        plugin_text = self.read_text("docs/plugins/admin-tools-plugin.md")
        expected_fragments = (
            "`ADMIN_TOOLS_GRAFANA_DASHBOARD_UID`",
            "`ADMIN_TOOLS_GRAFANA_DASHBOARD_SLUG`",
            "`ADMIN_TOOLS_GRAFANA_PUBLIC_URL`",
            "`ADMIN_TOOLS_PROMETHEUS_PUBLIC_URL`",
            "`ADMIN_TOOLS_INTERNAL_SERVICE_SCHEME`",
            "`ADMIN_TOOLS_DOCKER_SOCKET`",
            "`ADMIN_TOOLS_COMPOSE_PROJECT_NAME`",
            "`GRAFANA_HOST_PORT`",
            "`PROMETHEUS_HOST_PORT`",
            "`ADMIN_TOOLS_DIAGNOSTIC_TIMEOUT_SECONDS`",
            "`ADMIN_TOOLS_OMERO_SERVER_HOST`",
            "`ADMIN_TOOLS_OMERO_BLITZ_PORT`",
            "`ADMIN_TOOLS_OMERO_SECURE_PORT`",
            "`ADMIN_TOOLS_OMERO_WEB_HOST`",
            "`ADMIN_TOOLS_OMERO_WEB_PORT`",
            "`ADMIN_TOOLS_OMERO_WEB_PATH`",
            "`ADMIN_TOOLS_OMERO_WEB_HEALTH_URL`",
            "`/omeroweb_admin_tools/resource-monitoring/grafana-proxy/`",
            "`/omeroweb_admin_tools/resource-monitoring/prometheus-proxy/`",
        )
        for fragment in expected_fragments:
            with self.subTest(fragment=fragment):
                self.assertIn(fragment, plugin_text)

    def test_monitoring_docs_match_prometheus_probe_counts(self) -> None:
        """Verify monitoring docs match prometheus probe counts.

        Inputs: repository fixtures. Output: fails on regressions in monitoring docs match prometheus probe counts.
        """
        prometheus_data = yaml.safe_load(
            (self.repo_root / "monitoring/prometheus/prometheus.yml").read_text(
                encoding="utf-8"
            )
        )
        scrape_configs = prometheus_data["scrape_configs"]
        scrape_configs_by_name = {
            config["job_name"]: config for config in scrape_configs
        }
        direct_jobs = [
            config
            for config in scrape_configs
            if config.get("metrics_path") != "/probe"
        ]
        blackbox_http = scrape_configs_by_name["blackbox_http"]
        blackbox_tcp = scrape_configs_by_name["blackbox_tcp"]
        http_targets = [
            *blackbox_http["static_configs"][0]["targets"],
            *scrape_configs_by_name["blackbox_portainer"]["static_configs"][0][
                "targets"
            ],
        ]
        tcp_targets = blackbox_tcp["static_configs"][0]["targets"]
        self.assertEqual(10, len(direct_jobs))
        self.assertEqual(13, len(http_targets))
        self.assertEqual(5, len(tcp_targets))

        expected_phrases = {
            "README.md": "Prometheus** scrapes 10 direct metric targets",
            "ARCHITECTURE.md": "Prometheus scrapes 10 direct metric targets",
            "docs/architecture/system-overview.md": "scrapes 10 direct metric targets",
            "docs/operations/monitoring.md": "13 HTTP probe targets",
            "docs/references/docker-compose-llms.txt": "10 direct targets",
        }
        for relative_path, phrase in expected_phrases.items():
            with self.subTest(relative_path=relative_path):
                self.assertIn(phrase, self.read_text(relative_path))

    def test_plugin_help_pages_are_concise_user_help(self) -> None:
        """Verify plugin help pages are concise user help.

        Inputs: repository fixtures. Output: fails on regressions in plugin help pages are concise user help.
        """
        expected_phrases = {
            "docs/help/omeroweb_omp_plugin_help.md": [
                "Select and Prepare",
                "Preview and Apply",
                "Apply metadata only when the preview matches the filenames.",
            ],
            "docs/help/omeroweb_import_help.md": [
                "Choose the target project.",
                "Upload and import are separate steps.",
                "Read the latest message before retrying.",
            ],
            "docs/help/omeroweb_admin_tools_help.md": [
                "Admin Tools is for OMERO administrators.",
                "Make one operational change at a time.",
                "Use Logs and Monitoring together to narrow the cause.",
            ],
        }
        runbook_terms = [
            "docker compose",
            "env/",
            "psycopg2",
            "container",
            "mounted",
            "supervisor",
            "Loki",
            "Prometheus reachability",
        ]
        for relative_path, phrases in expected_phrases.items():
            text = self.read_text(relative_path)
            nonempty_lines = [line for line in text.splitlines() if line.strip()]
            self.assertLessEqual(
                len(nonempty_lines),
                55,
                f"{relative_path} should stay compact end-user help.",
            )
            for phrase in phrases:
                self.assertIn(phrase, text, f"{relative_path} is missing: {phrase}")
            for term in runbook_terms:
                self.assertNotIn(
                    term,
                    text,
                    f"{relative_path} drifted into admin/runbook language: {term}",
                )

    def test_tools_help_is_canonical_html_help(self) -> None:
        """Check tools help is canonical html help renders the expected surface.

        Inputs: repository fixtures. Output: fails on regressions in tools help is canonical html help.
        """
        stale_markdown = self.repo_root / "docs/help/omeroweb_tools_help.md"
        self.assertFalse(
            stale_markdown.exists(),
            "Enhanced search help should be the HTML template, not stale Markdown.",
        )

        docs_index = self.read_text("docs/index.md")
        template_text = self.read_text(
            "omeroweb_tools/templates/omeroweb_tools/help.html"
        )
        self.assertIn("omeroweb_tools/templates/omeroweb_tools/help.html", docs_index)
        self.assertIn("<title>Tools help</title>", template_text)
        self.assertIn("tools-help-screenshot", template_text)
        self.assertIn("Troubleshooting", template_text)
        self.assertNotIn("Open Enhanced search", template_text)

    def test_plugin_help_style_guide_is_agent_routed(self) -> None:
        """Verify plugin help style guide is agent routed.

        Inputs: repository fixtures. Output: fails on regressions in plugin help style guide is agent routed.
        """
        guide_path = self.repo_root / "docs/reference/plugin-help-page-style-guide.md"
        self.assertTrue(guide_path.exists(), "Plugin help style guide is missing")

        guide_text = guide_path.read_text(encoding="utf-8")
        for phrase in [
            "use an `<a>` element, not a `<button>`",
            "the expanded state keeps the unrotated horizontal indicator",
            "crop rectangles consistently",
            "keep the full blue border",
            "no persisted state",
        ]:
            self.assertIn(phrase, guide_text)

        expected_references = {
            "docs/reference/ai-agent-task-contracts.md": "docs/reference/plugin-help-page-style-guide.md",
            "docs/index.md": "reference/plugin-help-page-style-guide.md",
            "docs/reference/ai-agent-context-routing.md": (
                "docs/reference/plugin-help-page-style-guide.md"
            ),
        }
        for relative_path, expected_reference in expected_references.items():
            self.assertIn(
                expected_reference,
                self.read_text(relative_path),
                f"{relative_path} does not route agents to the help-page guide.",
            )


if __name__ == "__main__":
    unittest.main()
