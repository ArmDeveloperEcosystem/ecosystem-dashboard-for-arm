#!/usr/bin/env python3
"""Local tests for result reporting, runner admission and the HTTP probe."""

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


summary = load("nginx-pilot-summary")
probe = load("nginx-http-smoke")


def passing_steps():
    steps = {
        "install": {"outcome": "success", "outputs": {"install_status": "success"}},
        "version": {"outcome": "success", "outputs": {"version": "1.20.1"}},
        "test6": {"outcome": "success", "outputs": {
            "status": "skipped", "decision": "newer_version_deferred", "duration": "0"}},
    }
    for number in range(1, 6):
        steps[f"test{number}"] = {
            "outcome": "success", "outputs": {"status": "passed", "duration": "01"}}
    return steps


class SummaryTests(unittest.TestCase):
    def test_only_five_passes_and_one_explicit_deferral(self):
        result = summary.summarize(passing_steps(), "1.20.1")
        self.assertEqual(result, {
            "passed": 5, "failed": 0, "skipped": 1, "core_failed": 0,
            "duration": 5, "overall_status": "success", "badge_status": "passing"})

    def test_missing_and_failed_steps_cannot_pass(self):
        for name in passing_steps():
            for change in ("missing", "failure", "skipped", "cancelled"):
                with self.subTest(name=name, change=change):
                    steps = passing_steps()
                    if change == "missing":
                        del steps[name]
                    else:
                        steps[name]["outcome"] = change
                    self.assertEqual(summary.summarize(steps, "1.20.1")["overall_status"], "failure")

    def test_incorrect_baseline_or_invented_regression_is_failure(self):
        for name, key, value in [
            ("version", "version", "1.20.2"),
            ("install", "install_status", ""),
            ("test2", "status", "skipped"),
            ("test6", "status", "passed"),
            ("test6", "decision", "newer_version_passed"),
            ("test6", "decision", "baseline_failed"),
        ]:
            with self.subTest(name=name, key=key, value=value):
                steps = passing_steps()
                steps[name]["outputs"][key] = value
                self.assertEqual(summary.summarize(steps, "1.20.1")["overall_status"], "failure")

    def test_malformed_output_and_duration_fail_safely(self):
        steps = passing_steps()
        steps["test1"]["outputs"] = None
        steps["test2"]["outputs"]["duration"] = "-1\noverall_status=success"
        steps["test3"]["outputs"]["duration"] = "9" * 10000
        result = summary.summarize(steps, "1.20.1")
        self.assertEqual(result["overall_status"], "failure")
        self.assertEqual(result["duration"], 2)

    def test_cli_writes_failure_outputs_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "output"
            env = dict(os.environ, STEPS_JSON="{}", BASELINE_VERSION="1.20.1",
                       GITHUB_OUTPUT=str(output))
            result = subprocess.run([os.sys.executable, str(HERE / "nginx-pilot-summary.py")],
                                    env=env, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertIn("overall_status=failure\n", output.read_text())


class AdmissionTests(unittest.TestCase):
    def test_exact_job_admitted_and_mismatches_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sha = "a" * 40
            label = f"agi-nginx-{sha}"
            config = root / "admission.conf"
            config.write_text(f"EXPECTED_SHA={sha}\nEXPECTED_LABEL={label}\n")
            event = root / "event.json"
            payload = {"ref": "refs/heads/agi/runner-pilot", "after": sha}
            event.write_text(json.dumps(payload))
            env = dict(os.environ, GITHUB_REPOSITORY="ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
                       GITHUB_WORKFLOW_REF="ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-nginx-pilot.yml@refs/heads/agi/runner-pilot",
                       GITHUB_REF=payload["ref"], GITHUB_SHA=sha, GITHUB_EVENT_NAME="push",
                       GITHUB_JOB="test-nginx", GITHUB_ACTOR="ranimandepudi",
                       GITHUB_TRIGGERING_ACTOR="pareenaverma", RUNNER_NAME=label,
                       RUNNER_OS="Linux", RUNNER_ARCH="ARM64", GITHUB_EVENT_PATH=str(event))

            def run(candidate):
                return subprocess.run(["bash", str(HERE / "admit-nginx-job.sh"), str(config)],
                                      env=candidate, capture_output=True, text=True, timeout=5)

            self.assertEqual(run(env).returncode, 0)
            for key in ("GITHUB_REPOSITORY", "GITHUB_WORKFLOW_REF", "GITHUB_REF", "GITHUB_SHA",
                        "GITHUB_EVENT_NAME", "GITHUB_JOB", "GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR",
                        "RUNNER_NAME", "RUNNER_OS", "RUNNER_ARCH", "GITHUB_EVENT_PATH"):
                with self.subTest(key=key):
                    candidate = dict(env)
                    candidate[key] = "unexpected"
                    self.assertNotEqual(run(candidate).returncode, 0)
            for key in ("ref", "after"):
                changed = copy.copy(payload)
                changed[key] = "unexpected"
                event.write_text(json.dumps(changed))
                self.assertNotEqual(run(env).returncode, 0)


class HttpTests(unittest.TestCase):
    def test_bad_configuration_fails_without_a_success_marker(self):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(subprocess.CalledProcessError):
                probe.smoke("/usr/bin/false", root)
            self.assertNotIn("NGINX_HTTP_OK", output.getvalue())
            self.assertEqual(list(Path(root).iterdir()), [])

    def test_wrong_body_fails_and_stops_the_process(self):
        with tempfile.TemporaryDirectory() as root:
            fake = Path(root) / "fake-nginx"
            pid_file = Path(root) / "pid"
            fake.write_text(f"#!{os.sys.executable}\n" + r'''
import http.server, os, pathlib, re, sys
if '-t' in sys.argv:
    sys.exit(0)
root = pathlib.Path(sys.argv[sys.argv.index('-p') + 1])
port = int(re.search(r'listen 127.0.0.1:(\d+);', (root / 'nginx.conf').read_text()).group(1))
pathlib.Path(__file__).with_name('pid').write_text(str(os.getpid()))
class WrongBody(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'wrong-server')
    def log_message(self, *args):
        pass
http.server.HTTPServer(('127.0.0.1', port), WrongBody).serve_forever()
''')
            fake.chmod(0o755)
            with contextlib.redirect_stdout(io.StringIO()) as output:
                with self.assertRaisesRegex(RuntimeError, "did not match"):
                    probe.smoke(fake, root)
            self.assertNotIn("NGINX_HTTP_OK", output.getvalue())
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid_file.read_text()), 0)
            self.assertFalse(list(Path(root).glob("nginx-http-*")))

    @unittest.skipUnless(os.environ.get("NGINX_TEST_BINARY"), "set NGINX_TEST_BINARY for native integration")
    def test_real_nginx_http_and_shutdown(self):
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stdout(io.StringIO()) as output:
            probe.smoke(os.environ["NGINX_TEST_BINARY"], root)
            self.assertIn("NGINX_HTTP_OK", output.getvalue())
            self.assertEqual(list(Path(root).iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
