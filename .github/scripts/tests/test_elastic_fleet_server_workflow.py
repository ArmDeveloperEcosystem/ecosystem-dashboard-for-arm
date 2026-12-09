"""Regression tests for the Elastic Fleet Server Arm64 workflow."""

import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/test-elastic-fleet-server.yml"


class ElasticFleetServerWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        payload = yaml.safe_load(WORKFLOW.read_text())
        cls.job = payload["jobs"]["test-elastic-fleet-server"]
        cls.steps = {step.get("id"): step for step in cls.job["steps"] if step.get("id")}

    def test_baseline_and_candidate_downloads_are_bounded_and_validated(self):
        for step_id in ("install", "test6"):
            with self.subTest(step=step_id):
                script = self.steps[step_id]["run"]
                self.assertIn(".github/scripts/download-with-fallback.sh", script)
                self.assertIn("DOWNLOAD_ATTEMPTS=3", script)
                self.assertIn("DOWNLOAD_CONNECT_TIMEOUT=30", script)
                self.assertIn("DOWNLOAD_MAX_TIME=300", script)
                self.assertIn("timeout --kill-after=10s 20m", script)
                self.assertLess(script.index("tar -tzf"), script.index("tar -xzf"))

    def test_component_discovery_is_sorted_and_deterministic(self):
        workflow = WORKFLOW.read_text()
        self.assertEqual(2, workflow.count("-type f -print0 | sort -z"))
        self.assertNotRegex(workflow, re.compile(r"find[^\n]*\|\s*head"))
        self.assertEqual(2, workflow.count('COMPONENT="${COMPONENTS[0]:-}"'))

    def test_candidate_transport_failures_are_explicit_and_strict(self):
        script = self.steps["test6"]["run"]
        for decision in (
            "next_download_failed",
            "next_archive_invalid",
            "next_extract_failed",
        ):
            self.assertIn(f'"{decision}"', script)
        self.assertIn('echo "status=failed" >> "$GITHUB_OUTPUT"', script)
        self.assertIn("exit 1", script)

    def run_candidate_failure(self, helper_mode):
        script = self.steps["test6"]["run"].replace(
            "${{ steps.install.outputs.baseline_version }}", "9.2.0"
        )
        with tempfile.TemporaryDirectory(prefix="elastic-fleet-test6-") as temporary:
            root = Path(temporary)
            helper = root / ".github/scripts/download-with-fallback.sh"
            helper.parent.mkdir(parents=True)
            helper.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "if [ \"${HELPER_MODE}\" = \"fail\" ]; then exit 1; fi\n"
                "printf 'not a gzip archive' > \"$1\"\n"
            )
            helper.chmod(0o755)

            bin_dir = root / "bin"
            bin_dir.mkdir()
            timeout = bin_dir / "timeout"
            timeout.write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "shift 2\n"
                "exec \"$@\"\n"
            )
            timeout.chmod(0o755)

            output = root / "outputs"
            env = dict(
                os.environ,
                PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
                GITHUB_OUTPUT=str(output),
                HELPER_MODE=helper_mode,
                ELASTIC_FLEET_SERVER_NEXT_VERSION="9.2.1",
            )
            result = subprocess.run(
                ["/bin/bash", "-euo", "pipefail", "-c", script],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
            )
            outputs = dict(
                line.split("=", 1) for line in output.read_text().splitlines()
            )
            return result, outputs

    def test_download_failure_emits_complete_fail_closed_outputs(self):
        result, outputs = self.run_candidate_failure("fail")
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("failed", outputs["status"])
        self.assertEqual("next_download_failed", outputs["decision"])
        self.assertEqual("download_failed", outputs["next_installed_version"])
        self.assertIn("bounded HTTP/1.1 retries", outputs["comparison"])
        self.assertIn("duration", outputs)

    def test_invalid_archive_emits_complete_fail_closed_outputs(self):
        result, outputs = self.run_candidate_failure("malformed")
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("failed", outputs["status"])
        self.assertEqual("next_archive_invalid", outputs["decision"])
        self.assertEqual("archive_invalid", outputs["next_installed_version"])
        self.assertIn("valid gzip tar archive", outputs["comparison"])
        self.assertIn("duration", outputs)


if __name__ == "__main__":
    unittest.main()
