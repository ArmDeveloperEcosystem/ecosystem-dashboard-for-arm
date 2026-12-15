"""Contract checks; no package installation or Docker access."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import rehearse as r


def trace():
    entries = ["DEB|gzip|1.12|arm64|installed"]
    for key in r.STEPS:
        data = "status=passed"
        if key == "version":
            data = "version=1.12"
        if key == "test6":
            data = "status=skipped\ndecision=not_applicable_package_manager"
        entries.append(f"marker|{key}|0\n{data}\nmarkerEND")
    return "\n".join(entries)


class ContractTests(unittest.TestCase):
    def test_matrix(self):
        self.assertEqual(r.plan("gzip expat"),
                         {"package": ["gzip", "expat"], "os": ["24.04", "26.04"]})

    def test_reject_unsafe_requests(self):
        for value in ("", "gzip gzip", "gzip  expat", "GZIP", "gzip;id", "gzip\n", "../gzip",
                      "all", "gzip expat git groff gcc musl"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                r.plan(value)

    def test_reject_changed_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / ".github/workflows"
            directory.mkdir(parents=True)
            (directory / "test-gzip.yml").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Unreviewed"):
                r.locked("gzip", Path(tmp))

    def test_bad_install_list(self):
        with patch.dict(r.PACKAGES, {"gzip": {"apt": "gzip;id"}}):
            with self.assertRaisesRegex(ValueError, "apt"):
                r.locked("gzip")

    def test_environment(self):
        for slug in ("LZO", "notary", "gzip", "gRPC"):
            raw, deps = r.locked(slug)
            steps = r.read_workflow(raw, slug)
            body = r.probe_script(steps, deps, "marker", "26.04")
            self.assertIn('= "26.04"', body)
            self.assertNotIn("${{", body)
            self.assertNotIn("sudo apt-get", body)
            self.assertIn("< /dev/null", body)
            self.assertEqual(body.count("timeout -k 3s 60s"), 7)
            steps["test1"]["env"] = {"X": "${{ secrets.KEY }}"}
            with self.assertRaises(ValueError):
                r.probe_script(steps, deps, "marker", "26.04")

    def parse(self, text, rc=0):
        self.report = {"tests": [], "apt": "gzip"}
        return r.parse(self.report, subprocess.CompletedProcess([], rc, text), "marker")

    def test_full_result(self):
        self.assertIsNone(self.parse(trace()))
        self.assertEqual(self.report["tests"], [True] * 5)
        self.assertEqual(self.report["regression"], "not_applicable_package_manager")

    def test_untrusted_results(self):
        for before, after, reason in (
                ("arm64", "amd64", "metadata"), ("gzip", "other", "metadata"),
                ("installed", "unpacked", "metadata"), ("version=1.12", "version=", "baseline"),
                ("status=passed", "status=skipped", "baseline"),
                ("status=passed", "status=failed\nstatus=passed", "baseline"),
                ("test1|0", "test1|2", "baseline"), ("test3|0", "test3|124", "step-timeout"),
                ("test4", "test5", "harness"), ("test6|0", "test6|2", "regression"),
                ("status=skipped", "status=passed", "regression"),
                ("not_applicable_package_manager", "other", "regression")):
            with self.subTest(before=before, after=after):
                self.assertEqual(self.parse(trace().replace(before, after, 1)), reason)
        self.assertEqual(self.parse(trace(), 1), "harness")
        self.assertEqual(self.parse(""), "harness")

    def test_reject_nonhosted_or_untrusted_run(self):
        for key, value in (("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_ARCH", "X64"),
                           ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_REPOSITORY", "user/fork"),
                           ("GITHUB_REF", "refs/heads/topic")):
            env = dict(RUNNER_ENVIRONMENT="github-hosted", RUNNER_ARCH="ARM64",
                       GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                       GITHUB_REPOSITORY="ArmDeveloperEcosystem/ecosystem-dashboard-for-arm")
            env[key] = value
            with self.subTest(key=key), patch.dict(os.environ, env, clear=True), \
                    patch("sys.argv", ["rehearse.py", "check"]), patch.object(r, "check") as checker, \
                    patch("sys.stderr"), self.assertRaises(SystemExit):
                r.main()
            checker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
