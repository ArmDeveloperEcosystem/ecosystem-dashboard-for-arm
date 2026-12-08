"""Contract tests for the PROJ native Arm64 workflow."""

from pathlib import Path
import os
import shlex
import subprocess
import tempfile
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[2] / "workflows/test-proj.yml"


class ProjWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["test-proj"]
        self.steps = {
            step["id"]: step for step in self.job["steps"] if "id" in step
        }

    def test_source_download_has_bounded_retries_on_the_official_artifact(self):
        source = self.steps["install"]["run"]
        lines = source.splitlines()
        start = next(index for index, line in enumerate(lines) if "curl -fsSL" in line)
        command_lines = []
        for line in lines[start:]:
            command_lines.append(line.strip().removesuffix("\\").strip())
            if not line.rstrip().endswith("\\"):
                break
        arguments = shlex.split(" ".join(command_lines))

        self.assertEqual("curl", arguments[0])
        for flag, value in (
            ("--retry", "5"),
            ("--retry-delay", "3"),
            ("--retry-max-time", "180"),
            ("--connect-timeout", "20"),
            ("--max-time", "600"),
        ):
            self.assertEqual(value, arguments[arguments.index(flag) + 1])
        self.assertIn("--retry-all-errors", arguments)
        self.assertIn("-fsSL", arguments)
        self.assertEqual("${PROJ_URL}", arguments[-1])
        self.assertEqual(
            "https://download.osgeo.org/proj/proj-9.7.1.tar.gz",
            self.job["env"]["PROJ_URL"],
        )
        self.assertEqual(
            "6c097dc803c561929cdfcc46e4bf9945ea977611fb31493ad14e88edaeae260f",
            self.job["env"]["PROJ_SHA256"],
        )
        self.assertIn("sha256sum --check --strict", source)
        self.assertNotIn("--insecure", arguments)

    def test_download_failure_remains_terminal_before_extract_and_build(self):
        source = self.steps["install"]["run"]
        self.assertTrue(source.startswith("set -euo pipefail\n"))
        curl_start = source.index("curl -fsSL")
        checksum_start = source.index("sha256sum --check --strict")
        tar_start = source.index("tar -xzf")
        self.assertLess(curl_start, checksum_start)
        self.assertLess(checksum_start, tar_start)
        self.assertLess(curl_start, tar_start)
        self.assertLess(tar_start, source.index("cmake -S"))

        curl_block = source[curl_start:tar_start]
        self.assertNotIn("|| true", curl_block)
        self.assertNotIn("if curl", curl_block)
        self.assertNotIn("if ! curl", curl_block)

    def test_native_runner_and_six_test_contract_are_preserved(self):
        self.assertEqual("ubuntu-24.04-arm", self.job["runs-on"])
        self.assertEqual(30, self.job["timeout-minutes"])
        self.assertEqual(
            [f"test{number}" for number in range(1, 7)],
            [step_id for step_id in self.steps if step_id.startswith("test")],
        )
        self.assertNotIn("continue-on-error", self.steps["install"])

    def test_proj_data_discovery_is_scoped_and_deterministic(self):
        install = self.steps["install"]["run"]
        regression = self.steps["test6"]["run"]

        for source in (install, regression):
            self.assertIn("-type f -name proj.db -print", source)
            self.assertIn("LC_ALL=C sort | sed -n '1p'", source)
            self.assertNotRegex(source, r"find .*\|\s*head")

    def test_regression_stage_failures_emit_failed_structured_outputs(self):
        regression = self.steps["test6"]["run"]
        summary = self.steps["summary"]["run"]

        self.assertIn("fail_regression_stage()", regression)
        for command in (
            "git clone",
            "cmake -S",
            "cmake --build",
            "cmake --install",
        ):
            self.assertIn(f"if ! {command}", regression)
        self.assertIn('echo "status=failed" >> "$GITHUB_OUTPUT"', regression)
        self.assertIn('TEST6_OUTCOME="${{ steps.test6.outcome }}"', summary)
        self.assertIn('elif [ "$TEST6_OUTCOME" != "success" ]; then', summary)
        self.assertIn('TEST6_STATUS="failed"', summary)

    def test_summary_owns_normalized_regression_outputs(self):
        outputs = self.job["outputs"]
        summary = self.steps["summary"]["run"]

        self.assertEqual(
            "${{ steps.summary.outputs.skipped || '0' }}",
            outputs["tests_skipped"],
        )
        for name, fallback in (
            ("regression_status", "failed"),
            ("regression_decision", "next_regression_failed"),
            ("regression_result", "Regression validation did not complete."),
            ("regression_comparison", "Regression comparison summary unavailable."),
        ):
            self.assertEqual(
                "${{ steps.summary.outputs."
                + name
                + " || '"
                + fallback
                + "' }}",
                outputs[name],
            )
        for name in (
            "skipped",
            "regression_status",
            "regression_decision",
            "regression_result",
            "regression_comparison",
        ):
            self.assertIn(f'echo "{name}=', summary)

    def test_unexpected_regression_failure_is_normalized_as_failed(self):
        summary = self.steps["summary"]["run"]
        for number in range(1, 6):
            summary = summary.replace(
                f"${{{{ steps.test{number}.outputs.status || 'skipped' }}}}",
                "passed",
            ).replace(
                f"${{{{ steps.test{number}.outputs.duration || 0 }}}}",
                "0",
            )
        replacements = {
            "${{ steps.test6.outputs.status || 'skipped' }}": "skipped",
            "${{ steps.test6.outcome }}": "failure",
            "${{ steps.test6.outputs.decision || 'not_configured' }}": "not_configured",
            "${{ steps.test6.outputs.regression_result || 'Regression validation did not complete.' }}": "Regression validation did not complete.",
            "${{ steps.test6.outputs.comparison || 'Regression comparison summary unavailable.' }}": "Regression comparison summary unavailable.",
            "${{ steps.install.outcome }}": "success",
            "${{ steps.test6.outputs.duration || 0 }}": "0",
        }
        for expression, value in replacements.items():
            summary = summary.replace(expression, value)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            completed = subprocess.run(
                ["bash", "-c", summary],
                env={**os.environ, "GITHUB_OUTPUT": str(output)},
                capture_output=True,
                text=True,
                timeout=15,
            )

            self.assertNotEqual(0, completed.returncode)
            normalized = dict(
                line.split("=", 1)
                for line in output.read_text().splitlines()
                if "=" in line
            )
            self.assertEqual("1", normalized["failed"])
            self.assertEqual("0", normalized["skipped"])
            self.assertEqual("failed", normalized["regression_status"])
            self.assertEqual(
                "next_regression_failed", normalized["regression_decision"]
            )

    def test_clone_failure_is_fail_closed_with_complete_outputs(self):
        regression = self.steps["test6"]["run"]
        regression = regression.replace(
            "${{ steps.metadata.outputs.regression_policy || 'applicable' }}",
            "applicable",
        ).replace(
            "${{ steps.version.outputs.latest || 'unknown' }}",
            "9.8.0",
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "github-output"
            stub_bin = root / "bin"
            stub_bin.mkdir()
            git_stub = stub_bin / "git"
            git_stub.write_text("#!/bin/sh\nexit 42\n")
            git_stub.chmod(0o755)
            environment = {
                **os.environ,
                "GITHUB_OUTPUT": str(output),
                "PATH": f"{stub_bin}:{os.environ['PATH']}",
                "PROJ_VERSION": "9.7.1",
            }

            completed = subprocess.run(
                ["bash", "-c", regression],
                cwd=WORKFLOW.parents[2],
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
            )

            self.assertNotEqual(0, completed.returncode)
            outputs = dict(
                line.split("=", 1)
                for line in output.read_text().splitlines()
                if "=" in line
            )
            self.assertEqual("failed", outputs["status"])
            self.assertEqual("next_install_failed", outputs["decision"])
            self.assertEqual("not_installed", outputs["next_installed_version"])
            self.assertEqual(
                "Next version install failed on Arm64",
                outputs["regression_result"],
            )


if __name__ == "__main__":
    unittest.main()
