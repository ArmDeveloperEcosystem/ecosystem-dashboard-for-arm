"""Contract checks; no package installation or Docker access."""
from contextlib import chdir
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import rehearse as r


WORKFLOW = b"""jobs:
  sample:
    steps:
      - id: install
        run: if sudo apt-get install -y fixture-package; then true; fi
      - {id: version, run: 'echo version=1.12'}
      - {id: test1, run: 'true'}
      - id: test2
        env:
          VERIFY_BASELINE: '1'
          VERSION_STATUS: ${{ steps.version.outputs.status }}
          VERSION_OUTCOME: ${{ steps.version.outcome }}
        run: 'true'
      - {id: test3, run: 'true'}
      - {id: test4, run: 'true'}
      - {id: test5, run: 'true'}
      - id: test6
        run: |
          echo "${{ steps.version.outputs.version || 'unknown' }}"
          echo "${{ steps.install.outcome }} ${{ steps.test1.outcome }} ${{ steps.test1.outputs.status }}"
"""
FLAGGED = ("gmp", "in-toto", "gromacs", "memtester", "mopac")


def trace(apt="gzip"):
    entries = [f"DEB|{apt}|1.12|arm64|installed"]
    for key in r.STEPS:
        data = "status=passed"
        if key == "version":
            data = "version=1.12"
        if key == "test6":
            data = "status=skipped\ndecision=not_applicable_package_manager"
        entries.append(f"marker|{key}|0\n{data}\nmarkerEND")
    return "\n".join(entries)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workflows = root / ".github/workflows"
        self.workflows.mkdir(parents=True)
        packages = {}
        for slug in ("gzip", "expat", *FLAGGED):
            raw = WORKFLOW.replace(b"fixture-package", slug.encode())
            (self.workflows / f"test-{slug}.yml").write_bytes(raw)
            packages[slug] = {"apt": slug, "workflow": hashlib.sha256(raw).hexdigest()}
        self.enterContext(patch.dict(r.PACKAGES, packages, clear=True))
        # Exercise the real digest guard against fixtures, never unrelated live workflows.
        self.enterContext(patch.object(r, "locked", partial(r.locked, root=root)))

    def test_matrix(self):
        self.assertEqual(r.plan("gzip expat"),
                         {"package": ["gzip", "expat"], "os": ["24.04", "26.04"]})
        self.assertEqual(r.plan(" ".join(FLAGGED))["package"], list(FLAGGED))

    def test_reject_unsafe_requests(self):
        for value in ("", "gzip gzip", "gzip  expat", "GZIP", "gzip;id", "gzip\n", "../gzip",
                      "all", "gzip " + " ".join(FLAGGED)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                r.plan(value)

    def test_only_selected_digests_are_required(self):
        r.plan("gzip expat")
        (self.workflows / "test-expat.yml").write_bytes(b"changed")
        self.assertEqual(r.plan("gzip")["package"], ["gzip"])
        with self.assertRaisesRegex(ValueError, "Unreviewed workflow: expat"):
            r.plan("gzip expat")
        with patch.object(r, "run") as docker:
            with self.assertRaisesRegex(ValueError, "Unreviewed workflow: expat"):
                r.check("expat", "24.04")
            docker.assert_not_called()

    def test_bad_install_list(self):
        with patch.dict(r.PACKAGES, {"gzip": {"apt": "gzip;id"}}):
            with self.assertRaisesRegex(ValueError, "apt"):
                r.locked("gzip")

    def test_environment(self):
        raw, deps = r.locked("gzip")
        steps = r.read_workflow(raw, "gzip")
        body = r.probe_script(steps, deps, "marker", "26.04")
        self.assertIn('= "26.04"', body)
        self.assertIn('export VERIFY_BASELINE="1"', body)
        self.assertIn('export VERSION_OUTCOME="$outcome_version"', body)
        self.assertIn("s/^status=//p' /tmp/version-outputs", body)
        self.assertIn('echo "$DETECTED"', body)
        self.assertIn('echo "success $outcome_test1 $status_test1"', body)
        self.assertNotIn("${{", body)
        self.assertNotIn("sudo apt-get", body)
        self.assertIn("< /dev/null", body)
        self.assertEqual(body.count("timeout -k 3s 60s"), 7)
        steps["test1"]["env"] = {"X": "${{ secrets.KEY }}"}
        with self.assertRaises(ValueError):
            r.probe_script(steps, deps, "marker", "26.04")

    def test_flagged_probes_cannot_pass(self):
        def fake_docker(args, body, timeout):
            if args[0] == "build":
                Path(args[args.index("--iidfile") + 1]).write_text("sha256:" + "0" * 64)
                return subprocess.CompletedProcess(args, 0, "")
            self.assertEqual(args[0], "run")
            return subprocess.CompletedProcess(args, 0, trace(slug))

        env = dict(GITHUB_SHA="abc", GITHUB_RUN_ID="1", GITHUB_RUN_ATTEMPT="1",
                   GITHUB_STEP_SUMMARY="summary")
        with patch.dict(os.environ, env), patch.object(r, "run", fake_docker), \
                patch.object(r.secrets, "token_hex", return_value="marker"), patch("sys.stdout"):
            for slug in (*FLAGGED, "gzip"):
                with self.subTest(slug=slug), tempfile.TemporaryDirectory() as tmp, chdir(tmp):
                    rc = r.check(slug, "24.04")
                    report = json.loads(Path("rehearsal-report/result.json").read_bytes())
                    self.assertEqual(report["tests"], [True] * 5)
                    if slug in FLAGGED:
                        self.assertEqual(rc, 1)
                        self.assertEqual(report["error"], "probe-review-required")
                    else:
                        self.assertEqual(rc, 0)
                        self.assertNotIn("error", report)


class ContractTests(unittest.TestCase):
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
