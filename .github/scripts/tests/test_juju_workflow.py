"""Regression contracts for Juju's verified Arm64 release workflow."""

from pathlib import Path
import re
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/test-juju.yml"

BASELINE_VERSION = "3.6.29"
CANDIDATE_VERSION = "3.6.30"
BASELINE_SHA256 = "22c1183208eea01ef70ae2362df59e8fe9c20f07feba340889021ff8190e57ab"
CANDIDATE_SHA256 = "c9c6f980327805decd76cfeb372cb610ab6f32c6be0adb01a11dd8ae720295c0"


class JujuWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKFLOW.read_text(encoding="utf-8")
        cls.job = yaml.safe_load(cls.source)["jobs"]["test-juju"]
        cls.steps = {
            step["id"]: step for step in cls.job["steps"] if "id" in step
        }

    def test_native_runner_timeout_and_exact_six_test_ids(self):
        test_ids = [
            step["id"]
            for step in self.job["steps"]
            if re.fullmatch(r"test\d+", step.get("id", ""))
        ]
        self.assertEqual("ubuntu-24.04-arm", self.job["runs-on"])
        self.assertEqual(35, self.job["timeout-minutes"])
        self.assertEqual([f"test{number}" for number in range(1, 7)], test_ids)

    def test_supported_lts_releases_and_digests_are_exactly_pinned(self):
        env = self.job["env"]
        self.assertEqual(BASELINE_VERSION, env["JUJU_VERSION"])
        self.assertEqual(CANDIDATE_VERSION, env["JUJU_NEXT_VERSION"])
        self.assertEqual(BASELINE_SHA256, env["JUJU_TARBALL_SHA256"])
        self.assertEqual(CANDIDATE_SHA256, env["JUJU_NEXT_TARBALL_SHA256"])
        self.assertEqual(
            f"https://github.com/juju/juju/releases/download/v{BASELINE_VERSION}/"
            f"juju-{BASELINE_VERSION}-linux-arm64.tar.xz",
            env["JUJU_TARBALL_URL"],
        )
        self.assertEqual(
            f"https://github.com/juju/juju/releases/download/v{CANDIDATE_VERSION}/"
            f"juju-{CANDIDATE_VERSION}-linux-arm64.tar.xz",
            env["JUJU_NEXT_TARBALL_URL"],
        )

    def test_baseline_and_candidate_verify_checksums_before_execution(self):
        install = self.steps["install"]["run"]
        regression = self.steps["test6"]["run"]
        self.assertIn('"${JUJU_TARBALL_SHA256}"', install)
        self.assertIn("sha256sum --check --strict", install)
        self.assertIn('"${JUJU_NEXT_TARBALL_SHA256}"', regression)
        self.assertIn("sha256sum --check --strict", regression)
        self.assertLess(
            install.index("sha256sum --check --strict"),
            install.index("tar -xJf"),
        )
        self.assertLess(
            regression.index("sha256sum --check --strict"),
            regression.index('NEXT_BIN="$TMPDIR/juju"'),
        )

    def test_workflow_has_no_launchpad_or_nondeterministic_binary_selection(self):
        self.assertNotIn("launchpad.net", self.source)
        self.assertNotIn("launchpadlibrarian.net", self.source)
        self.assertNotIn("JUJU_TARBALL_FALLBACK_URL", self.source)
        self.assertNotRegex(self.source, r"find\s+.*juju.*head")
        self.assertIn('NEXT_BIN="$TMPDIR/juju"', self.steps["test6"]["run"])

    def test_reported_binary_versions_must_match_reviewed_versions(self):
        version = self.steps["version"]["run"]
        regression = self.steps["test6"]["run"]
        self.assertIn(
            'if [ "$DETECTED_VERSION" != "$JUJU_VERSION" ]',
            version,
        )
        self.assertIn(
            'if [ "$NEXT_INSTALLED_VERSION" != "$LATEST_CLEAN" ]',
            regression,
        )
        self.assertIn('"$NEXT_BIN" clouds --format yaml', regression)


if __name__ == "__main__":
    unittest.main()
