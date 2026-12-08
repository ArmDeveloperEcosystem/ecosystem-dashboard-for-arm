"""Regression contracts for JMeter's verified downloads and real HTTP smoke."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import unittest
from urllib.error import URLError
from urllib.request import urlopen

import yaml


ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/test-jmeter.yml"
DOWNLOAD_HELPER = ROOT / ".github/scripts/download-verified-jmeter.sh"
LOOPBACK_HELPER = ROOT / ".github/scripts/run-jmeter-loopback-smoke.sh"

BASELINE_VERSION = "5.6.2"
CANDIDATE_VERSION = "5.6.3"
BASELINE_SHA512 = (
    "5abe849f537ccdb17e3ea051e8c359f34e2cd9a112d831ef39aaaea59e42fb69"
    "acec853e99099a7527375dac5fa4a847ee150025d3191fa55aae64fbf3bb5289"
)
CANDIDATE_SHA512 = (
    "5978a1a35edb5a7d428e270564ff49d2b1b257a65e17a759d259a9283fc17093"
    "e522fe46f474a043864aea6910683486340706d745fcdf3db1505fd71e689083"
)
ALLOWED_ORIGINS = {
    "https://archive.apache.org",
    "https://dlcdn.apache.org",
    "https://downloads.apache.org",
}


class JMeterWorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKFLOW.read_text()
        cls.job = yaml.safe_load(cls.source)["jobs"]["test-jmeter"]
        cls.steps = {
            step["id"]: step for step in cls.job["steps"] if "id" in step
        }

    @staticmethod
    def _render(source, values):
        def replace(match):
            expression = match.group(1).strip()
            if "||" in expression:
                key, fallback = expression.split("||", 1)
                return str(values.get(key.strip()) or fallback.strip().strip("'\""))
            return str(values.get(expression, ""))

        return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", replace, source)

    def _run_step(self, step_id, values=None, stubs=None, env=None):
        values = values or {}
        stubs = stubs or {}
        with tempfile.TemporaryDirectory(prefix=f"jmeter-{step_id}-contract-") as directory:
            root = Path(directory)
            tools = root / "bin"
            tools.mkdir()
            for name, body in stubs.items():
                path = tools / name
                path.write_text("#!/bin/sh\nset -eu\n" + body)
                path.chmod(0o755)
            output = root / "output"
            output.touch()
            process = subprocess.run(
                [
                    shutil.which("bash") or "/bin/bash",
                    "-e",
                    "-o",
                    "pipefail",
                    "-c",
                    self._render(self.steps[step_id]["run"], values),
                ],
                cwd=root,
                env={
                    **os.environ,
                    **self.job["env"],
                    "PATH": str(tools) + os.pathsep + os.environ["PATH"],
                    "GITHUB_OUTPUT": str(output),
                    **(env or {}),
                },
                capture_output=True,
                text=True,
                timeout=10,
            )
            fields = dict(
                line.split("=", 1)
                for line in output.read_text().splitlines()
                if "=" in line
            )
            return process, fields

    def _summary_values(self):
        values = {
            "steps.install_state.outputs.install_status": "success",
            "steps.test6.outcome": "success",
            "steps.test6.outputs.status": "passed",
            "steps.test6.outputs.decision": "next_install_validated",
            "steps.test6.outputs.regression_result": (
                "Next version installed successfully on Arm64"
            ),
            "steps.test6.outputs.comparison": "Baseline and candidate passed.",
            "steps.test6.outputs.duration": "1",
        }
        for number in range(1, 6):
            values[f"steps.test{number}.outputs.status"] = "passed"
            values[f"steps.test{number}.outputs.duration"] = "1"
        return values

    def test_native_runner_timeout_and_exact_six_test_ids(self):
        test_ids = [
            step["id"]
            for step in self.job["steps"]
            if re.fullmatch(r"test\d+", step.get("id", ""))
        ]
        self.assertEqual("ubuntu-24.04-arm", self.job["runs-on"])
        self.assertEqual(30, self.job["timeout-minutes"])
        self.assertEqual(
            [f"test{number}" for number in range(1, 7)],
            test_ids,
        )

    def test_test2_accepts_only_the_exact_baseline_version(self):
        values = {"steps.install_state.outputs.install_status": "success"}
        stub = 'printf "Apache JMeter %s\\n" "$FIXTURE_JMETER_VERSION"\n'
        for reported, should_pass in (
            (BASELINE_VERSION, True),
            (CANDIDATE_VERSION, False),
            ("5.6", False),
        ):
            with self.subTest(reported=reported):
                process, fields = self._run_step(
                    "test2",
                    values,
                    stubs={"jmeter": stub},
                    env={"FIXTURE_JMETER_VERSION": reported},
                )
                self.assertEqual(should_pass, process.returncode == 0, process.stderr)
                self.assertEqual("passed" if should_pass else "failed", fields["status"])

    def test_test4_requires_native_runner_java_property_and_launcher(self):
        values = {"steps.install_state.outputs.install_status": "success"}
        stubs = {
            "uname": 'test "$1" = "-m"\nprintf "%s\\n" "$FIXTURE_UNAME"\n',
            "java": (
                'printf "    os.arch = %s\\n" "$FIXTURE_JAVA_ARCH" >&2\n'
            ),
            "readlink": 'printf "%s\\n" "$FIXTURE_JAVA_BIN"\n',
            "file": 'printf "%s: %s\\n" "$1" "$FIXTURE_FILE"\n',
        }
        native = {
            "FIXTURE_UNAME": "aarch64",
            "FIXTURE_JAVA_ARCH": "aarch64",
            "FIXTURE_JAVA_BIN": "/fixture/bin/java",
            "FIXTURE_FILE": "ELF 64-bit LSB executable, ARM aarch64",
        }
        cases = (
            ({}, True),
            ({"FIXTURE_UNAME": "x86_64"}, False),
            ({"FIXTURE_JAVA_ARCH": "amd64"}, False),
            ({"FIXTURE_FILE": "ELF 64-bit LSB executable, x86-64"}, False),
        )
        for overrides, should_pass in cases:
            with self.subTest(overrides=overrides):
                process, fields = self._run_step(
                    "test4",
                    values,
                    stubs=stubs,
                    env={**native, **overrides},
                )
                self.assertEqual(should_pass, process.returncode == 0, process.stderr)
                self.assertEqual("passed" if should_pass else "failed", fields["status"])

    def test_job_regression_contract_uses_normalized_summary_outputs(self):
        outputs = self.job["outputs"]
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

    def test_summary_normalizes_unexpected_test6_failure(self):
        values = self._summary_values()
        values.update({
            "steps.test6.outcome": "failure",
            "steps.test6.outputs.status": "",
            "steps.test6.outputs.decision": "",
            "steps.test6.outputs.regression_result": "",
            "steps.test6.outputs.comparison": "",
        })

        process, fields = self._run_step("summary", values)

        self.assertNotEqual(0, process.returncode)
        self.assertEqual("0", fields["core_failed"])
        self.assertEqual("failed", fields["regression_status"])
        self.assertEqual("next_regression_failed", fields["regression_decision"])
        self.assertEqual("1", fields["failed"])
        self.assertEqual("failure", fields["overall_status"])
        self.assertEqual("failing", fields["badge_status"])

    def test_install_failure_emits_unknown_version_and_consistent_test_counts(self):
        install_failed = {
            "steps.install_state.outputs.install_status": "failed",
        }

        process, fields = self._run_step("version", install_failed)
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertEqual("unknown", fields["version"])

        observed = {}
        for number in range(1, 6):
            process, fields = self._run_step(f"test{number}", install_failed)
            observed[number] = fields["status"]
            self.assertEqual(1 if number == 1 else 0, process.returncode)
        self.assertEqual(
            {1: "failed", 2: "skipped", 3: "skipped", 4: "skipped", 5: "skipped"},
            observed,
        )

        test6_values = {
            **install_failed,
            "steps.version.outputs.version": "unknown",
            "steps.test1.outcome": "failure",
        }
        process, test6_fields = self._run_step("test6", test6_values)
        self.assertEqual(0, process.returncode, process.stderr)
        self.assertEqual("skipped", test6_fields["status"])
        self.assertEqual("baseline_failed", test6_fields["decision"])

        summary_values = self._summary_values()
        summary_values.update({
            **install_failed,
            "steps.test1.outputs.status": "failed",
            "steps.test2.outputs.status": "skipped",
            "steps.test3.outputs.status": "skipped",
            "steps.test4.outputs.status": "skipped",
            "steps.test5.outputs.status": "skipped",
            "steps.test6.outputs.status": "skipped",
            "steps.test6.outputs.decision": "baseline_failed",
            "steps.test6.outputs.duration": "0",
        })
        process, summary = self._run_step("summary", summary_values)
        self.assertNotEqual(0, process.returncode)
        self.assertEqual("0", summary["passed"])
        self.assertEqual("1", summary["failed"])
        self.assertEqual("5", summary["skipped"])
        self.assertEqual("1", summary["core_failed"])
        self.assertEqual("baseline_install_failed", summary["regression_decision"])
        self.assertEqual(
            "${{ steps.version.outputs.version || 'unknown' }}",
            self.job["outputs"]["package_version"],
        )

    def test_summary_keeps_all_five_baseline_tests_strict(self):
        for number in range(1, 6):
            for status in ("failed", "skipped", ""):
                with self.subTest(test=number, status=status or "missing"):
                    values = self._summary_values()
                    values[f"steps.test{number}.outputs.status"] = status
                    process, fields = self._run_step("summary", values)
                    self.assertNotEqual(0, process.returncode)
                    self.assertEqual("1", fields["core_failed"])
                    self.assertEqual("skipped", fields["regression_status"])
                    self.assertEqual("baseline_failed", fields["regression_decision"])
                    self.assertEqual("failure", fields["overall_status"])
                    self.assertEqual("failing", fields["badge_status"])

    def test_versions_and_sha512_digests_are_exactly_pinned(self):
        env = self.job["env"]
        self.assertEqual(BASELINE_VERSION, env["BASELINE_VERSION"])
        self.assertEqual(CANDIDATE_VERSION, env["NEXT_VERSION"])
        self.assertEqual(BASELINE_SHA512, env["BASELINE_SHA512"])
        self.assertEqual(CANDIDATE_SHA512, env["NEXT_SHA512"])

        version_source = self.steps["version"]["run"]
        regression_source = self.steps["test6"]["run"]
        self.assertNotIn("urllib.request", version_source)
        self.assertNotIn("downloads.apache.org/jmeter/binaries/", version_source)
        self.assertIn('echo "latest=$NEXT_VERSION"', version_source)
        self.assertIn('LATEST="$NEXT_VERSION"', regression_source)

    def test_workflow_uses_verified_download_and_real_loopback_helpers(self):
        install = self.steps["install"]["run"]
        test5 = self.steps["test5"]["run"]
        test6 = self.steps["test6"]["run"]

        self.assertEqual("ubuntu-24.04-arm", self.job["runs-on"])
        self.assertIn(".github/scripts/download-verified-jmeter.sh", install)
        self.assertIn('"$BASELINE_SHA512"', install)
        self.assertNotIn("download-with-fallback.sh", install)
        self.assertIn(".github/scripts/run-jmeter-loopback-smoke.sh", test5)

        self.assertIn(".github/scripts/download-verified-jmeter.sh", test6)
        self.assertIn('"$NEXT_SHA512"', test6)
        self.assertNotIn("download-with-fallback.sh", test6)
        self.assertIn(".github/scripts/run-jmeter-loopback-smoke.sh", test6)
        for source in (test5, test6):
            self.assertNotIn("<hashTree/>", source)

    def test_workflow_download_urls_use_only_official_https_origins(self):
        download_steps = self.steps["install"]["run"] + self.steps["test6"]["run"]
        urls = re.findall(r"https?://[^\s\"']+", download_steps)
        self.assertEqual(
            {
                "https://archive.apache.org/dist/jmeter/binaries/${ARCHIVE_ROOT}.tgz",
                "https://dlcdn.apache.org/jmeter/binaries/${ARCHIVE_ROOT}.tgz",
                "https://downloads.apache.org/jmeter/binaries/${ARCHIVE_ROOT}.tgz",
            },
            set(urls),
        )
        for url in urls:
            with self.subTest(url=url):
                match = re.match(r"(https://[^/]+)", url)
                self.assertIsNotNone(match)
                self.assertIn(match.group(1), ALLOWED_ORIGINS)

    def test_locked_workflow_pins_the_exact_local_helper_bytes(self):
        env = self.job["env"]
        expected = {
            "DOWNLOAD_HELPER_SHA256": DOWNLOAD_HELPER,
            "LOOPBACK_HELPER_SHA256": LOOPBACK_HELPER,
        }
        for variable, path in expected.items():
            with self.subTest(variable=variable):
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    env[variable],
                )
                self.assertIn(f'"${variable}"', self.steps["install"]["run"])
        self.assertEqual(
            2,
            self.steps["install"]["run"].count("sha256sum --check --strict"),
        )

    def test_download_budget_completes_before_the_job_deadline(self):
        source = DOWNLOAD_HELPER.read_text()
        self.assertIn("JMETER_DOWNLOAD_MAX_TIME:-120", source)
        self.assertIn("JMETER_DOWNLOAD_RETRY_MAX_TIME:-150", source)
        self.assertIn("JMETER_DOWNLOAD_ORIGIN_TIMEOUT:-180", source)
        self.assertIn("JMETER_DOWNLOAD_MAX_FILESIZE:-200000000", source)
        self.assertIn('timeout --kill-after=10s "${origin_timeout}s" curl', source)
        self.assertIn('--retry-max-time "$retry_max_time"', source)
        self.assertIn('--max-filesize "$max_filesize"', source)
        download_budget = 4 * (180 + 10)
        functional_budget = 2 * (120 + 10)
        package_and_validation_reserve = 300
        worst_bounded_seconds = (
            download_budget + functional_budget + package_and_validation_reserve
        )
        job_seconds = self.job["timeout-minutes"] * 60
        self.assertLess(worst_bounded_seconds, job_seconds)
        self.assertGreaterEqual(job_seconds - worst_bounded_seconds, 300)


class VerifiedJMeterDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jmeter-download-contract-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "curl-calls.jsonl"
        self.archive_root = f"apache-jmeter-{CANDIDATE_VERSION}"
        self.good = self.root / "official-jmeter.tgz"
        self.bad = self.root / "tampered-jmeter.tgz"
        archive_source = self.root / self.archive_root
        (archive_source / "bin").mkdir(parents=True)
        (archive_source / "bin/jmeter").write_text("fixture JMeter binary\n")
        with tarfile.open(self.good, "w:gz") as archive:
            archive.add(archive_source, arcname=self.archive_root)
        shutil.rmtree(archive_source)
        self.bad.write_bytes(b"tampered archive\n")
        self.digest = hashlib.sha512(self.good.read_bytes()).hexdigest()
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "CURL_CALLS": str(self.calls),
            "CURL_RESPONSES": "{}",
            "TMPDIR": str(self.root),
        }
        self._write_timeout_stub()
        self._write_curl_stub()
        self._write_sha512sum_stub()

    def _write_executable(self, name, source):
        path = self.bin / name
        path.write_text(source)
        path.chmod(0o755)

    def _write_timeout_stub(self):
        self._write_executable(
            "timeout",
            "#!/bin/sh\n"
            "set -eu\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  case \"$1\" in --kill-after=*|[0-9]*[smh]) shift ;; *) break ;; esac\n"
            "done\n"
            "exec \"$@\"\n",
        )

    def _write_curl_stub(self):
        self._write_executable(
            "curl",
            f"#!{sys.executable}\n" + textwrap.dedent(
                """
                import json
                import os
                from pathlib import Path
                import shutil
                import sys

                args = sys.argv[1:]
                output = None
                for index, argument in enumerate(args):
                    if argument in ("-o", "--output"):
                        output = args[index + 1]
                    elif argument.startswith("--output="):
                        output = argument.split("=", 1)[1]
                url = next((arg for arg in reversed(args) if "://" in arg), "")
                with Path(os.environ["CURL_CALLS"]).open("a") as log:
                    log.write(json.dumps({"url": url, "args": args}) + "\\n")
                response = json.loads(os.environ["CURL_RESPONSES"]).get(url, {})
                rc = int(response.get("returncode", 0 if "fixture" in response else 22))
                if rc:
                    raise SystemExit(rc)
                if not output or "fixture" not in response:
                    raise SystemExit(64)
                Path(output).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(response["fixture"], output)
                """
            ),
        )

    def _write_sha512sum_stub(self):
        self._write_executable(
            "sha512sum",
            f"#!{sys.executable}\n" + textwrap.dedent(
                """
                import hashlib
                from pathlib import Path
                import sys

                args = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
                if args:
                    for name in args:
                        print(f"{hashlib.sha512(Path(name).read_bytes()).hexdigest()}  {name}")
                    raise SystemExit(0)
                record = sys.stdin.read().strip()
                if not record:
                    raise SystemExit(2)
                expected, name = record.split(None, 1)
                name = name.lstrip(" *")
                actual = hashlib.sha512(Path(name).read_bytes()).hexdigest()
                if actual != expected:
                    print(f"{name}: FAILED", file=sys.stderr)
                    raise SystemExit(1)
                print(f"{name}: OK")
                """
            ),
        )

    def _responses(self, mapping):
        self.env["CURL_RESPONSES"] = json.dumps(mapping)

    def _run(self, destination, urls, digest=None, archive_root=None):
        self.assertTrue(
            DOWNLOAD_HELPER.is_file(),
            f"missing forthcoming helper: {DOWNLOAD_HELPER}",
        )
        return subprocess.run(
            [
                shutil.which("bash") or "/bin/bash",
                str(DOWNLOAD_HELPER),
                str(destination),
                digest or self.digest,
                archive_root or self.archive_root,
                *urls,
            ],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def _curl_calls(self):
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def _assert_no_partial_files(self, destination):
        leftovers = [
            path for path in self.root.iterdir()
            if path.name.startswith(destination.name) and path != destination
        ]
        self.assertEqual([], leftovers)
        self.assertEqual([], list(self.root.glob("jmeter-download.*")))
        self.assertEqual([], list(self.root.glob("jmeter-listing.*")))

    def _assert_https_only_curl(self):
        for call in self._curl_calls():
            arguments = call["args"]
            for option in ("--proto", "--proto-redir"):
                values = [
                    arguments[index + 1]
                    for index, argument in enumerate(arguments[:-1])
                    if argument == option
                ]
                values.extend(
                    argument.split("=", 1)[1]
                    for argument in arguments
                    if argument.startswith(option + "=")
                )
                self.assertEqual(["https"], [value.lstrip("=") for value in values])

    def test_transport_failure_falls_back_to_next_official_origin(self):
        first = (
            "https://archive.apache.org/dist/jmeter/binaries/"
            "apache-jmeter-5.6.3.tgz"
        )
        second = (
            "https://downloads.apache.org/jmeter/binaries/"
            "apache-jmeter-5.6.3.tgz"
        )
        self._responses({
            first: {"returncode": 28},
            second: {"fixture": str(self.good)},
        })
        destination = self.root / "jmeter.tgz"

        result = self._run(destination, [first, second])

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.good.read_bytes(), destination.read_bytes())
        self.assertEqual([first, second], [call["url"] for call in self._curl_calls()])
        self._assert_no_partial_files(destination)

    def test_checksum_failure_is_discarded_before_fallback(self):
        first = (
            "https://dlcdn.apache.org/jmeter/binaries/apache-jmeter-5.6.3.tgz"
        )
        second = (
            "https://downloads.apache.org/jmeter/binaries/"
            "apache-jmeter-5.6.3.tgz"
        )
        self._responses({
            first: {"fixture": str(self.bad)},
            second: {"fixture": str(self.good)},
        })
        destination = self.root / "candidate.tgz"

        result = self._run(destination, [first, second])

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(self.good.read_bytes(), destination.read_bytes())
        self.assertEqual([first, second], [call["url"] for call in self._curl_calls()])
        self._assert_no_partial_files(destination)

    def test_all_origins_failing_never_publishes_an_archive(self):
        urls = [
            "https://dlcdn.apache.org/jmeter/binaries/apache-jmeter-5.6.3.tgz",
            "https://downloads.apache.org/jmeter/binaries/apache-jmeter-5.6.3.tgz",
            "https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-5.6.3.tgz",
        ]
        self._responses({
            urls[0]: {"returncode": 28},
            urls[1]: {"fixture": str(self.bad)},
            urls[2]: {"returncode": 22},
        })
        destination = self.root / "candidate.tgz"

        result = self._run(destination, urls)

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(destination.exists())
        self.assertEqual(urls, [call["url"] for call in self._curl_calls()])
        self._assert_no_partial_files(destination)

    def test_curl_keeps_initial_and_redirect_protocols_on_https(self):
        url = (
            "https://archive.apache.org/dist/jmeter/binaries/"
            "apache-jmeter-5.6.3.tgz"
        )
        self._responses({url: {"returncode": 28}})
        destination = self.root / "jmeter.tgz"

        result = self._run(destination, [url])

        self.assertNotEqual(0, result.returncode)
        self._assert_https_only_curl()

    def test_non_https_and_non_apache_origins_are_rejected_before_curl(self):
        invalid_urls = (
            "http://archive.apache.org/dist/jmeter/binaries/apache-jmeter-5.6.3.tgz",
            "https://archive.apache.org.example.com/dist/jmeter/binaries/apache-jmeter-5.6.3.tgz",
            "https://example.com/apache-jmeter-5.6.3.tgz",
        )
        for index, url in enumerate(invalid_urls):
            with self.subTest(url=url):
                self.calls.unlink(missing_ok=True)
                destination = self.root / f"rejected-{index}.tgz"
                result = self._run(destination, [url])
                self.assertNotEqual(0, result.returncode)
                self.assertFalse(destination.exists())
                self.assertEqual([], self._curl_calls())

    def test_archive_safety_rejects_unsafe_members_after_checksum_verification(self):
        url = (
            "https://archive.apache.org/dist/jmeter/binaries/"
            "apache-jmeter-5.6.3.tgz"
        )
        cases = (
            ("absolute", f"/{self.archive_root}/bin/jmeter", tarfile.REGTYPE, ""),
            ("traversal", f"{self.archive_root}/../escape", tarfile.REGTYPE, ""),
            ("wrong-root", "not-jmeter/bin/jmeter", tarfile.REGTYPE, ""),
            ("escaping-symlink", f"{self.archive_root}/bin/link", tarfile.SYMTYPE, "../../../outside"),
            ("escaping-hardlink", f"{self.archive_root}/bin/hardlink", tarfile.LNKTYPE, "../../outside"),
            ("fifo", f"{self.archive_root}/bin/pipe", tarfile.FIFOTYPE, ""),
            ("device", f"{self.archive_root}/bin/device", tarfile.CHRTYPE, ""),
        )
        for label, member_name, member_type, link_name in cases:
            with self.subTest(case=label):
                self.calls.unlink(missing_ok=True)
                fixture = self.root / f"unsafe-{label}.tgz"
                member = tarfile.TarInfo(member_name)
                member.type = member_type
                member.linkname = link_name
                data = b"fixture\n" if member_type == tarfile.REGTYPE else b""
                member.size = len(data)
                if member_type == tarfile.CHRTYPE:
                    member.devmajor = 1
                    member.devminor = 3
                with tarfile.open(fixture, "w:gz") as archive:
                    archive.addfile(member, io.BytesIO(data) if data else None)
                digest = hashlib.sha512(fixture.read_bytes()).hexdigest()
                self._responses({url: {"fixture": str(fixture)}})
                destination = self.root / f"rejected-{label}.tgz"

                result = self._run(destination, [url], digest=digest)

                self.assertNotEqual(0, result.returncode, result.stdout)
                self.assertFalse(destination.exists())
                self.assertIn("unsafe root", result.stderr)
                self._assert_no_partial_files(destination)


class JMeterLoopbackSmokeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="jmeter-loopback-contract-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.probe = self.root / "probe.json"
        self.jmeter = self.bin / "jmeter"
        self.jmeter.write_text(
            f"#!{sys.executable}\n" + textwrap.dedent(
                """
                import csv
                import json
                import os
                from pathlib import Path
                import sys
                import time
                from urllib.request import urlopen
                import xml.etree.ElementTree as ET

                if "--version" in sys.argv:
                    print("Apache JMeter 5.6.3")
                    raise SystemExit(0)
                args = sys.argv[1:]
                plan = Path(args[args.index("-t") + 1])
                results = Path(args[args.index("-l") + 1])
                root = ET.parse(plan).getroot()
                if root.find(".//ThreadGroup") is None:
                    raise SystemExit("missing ThreadGroup")
                if root.find('.//elementProp[@elementType="LoopController"]') is None:
                    raise SystemExit("missing LoopController")
                samplers = root.findall(".//HTTPSamplerProxy")
                if len(samplers) != 1:
                    raise SystemExit("expected exactly one HTTP sampler")
                assertions = root.findall(".//ResponseAssertion")
                if len(assertions) != 1 or "arm-jmeter-smoke-ok" not in plan.read_text():
                    raise SystemExit("missing loopback response assertion")
                properties = {
                    item.attrib.get("name"): item.text or ""
                    for item in samplers[0].findall(".//stringProp")
                }
                if properties.get("HTTPSampler.domain") != "127.0.0.1":
                    raise SystemExit("sampler is not bound to numeric loopback")
                if properties.get("HTTPSampler.protocol") != "http":
                    raise SystemExit("sampler must use local HTTP")
                port = int(properties["HTTPSampler.port"])
                path = properties.get("HTTPSampler.path", "/")
                url = f"http://127.0.0.1:{port}/{path.lstrip('/')}"
                body = None
                error = None
                for _ in range(40):
                    try:
                        with urlopen(url, timeout=0.25) as response:
                            body = response.read()
                            if response.status != 200:
                                raise RuntimeError(f"unexpected status {response.status}")
                        break
                    except Exception as exc:
                        error = exc
                        time.sleep(0.05)
                if body is None:
                    raise SystemExit(f"loopback endpoint was not reachable: {error}")
                if body.strip() != b"arm-jmeter-smoke-ok":
                    raise SystemExit(f"unexpected loopback response: {body!r}")
                Path(os.environ["JMETER_PROBE"]).write_text(json.dumps({
                    "url": url,
                    "body_length": len(body),
                    "thread_group": True,
                    "loop_controller": True,
                    "sampler_count": len(samplers),
                }))
                mode = os.environ.get("JMETER_FIXTURE_MODE", "success")
                if mode == "jmeter-error":
                    raise SystemExit(7)
                header = [
                    "timeStamp", "elapsed", "label", "responseCode",
                    "responseMessage", "threadName", "dataType", "success",
                    "failureMessage", "bytes", "sentBytes", "grpThreads",
                    "allThreads", "URL", "Latency", "IdleTime", "Connect",
                ]
                rows = []
                if mode != "no-samples":
                    success = "false" if mode == "failed-sample" else "true"
                    rows.append([
                        "1", "1", "GET loopback health", "200", "OK", "main 1-1",
                        "text", success, "", str(len(body)), "0", "1", "1",
                        url, "1", "0", "1",
                    ])
                with results.open("w", newline="") as stream:
                    writer = csv.writer(stream)
                    writer.writerow(header)
                    writer.writerows(rows)
                """
            )
        )
        self.jmeter.chmod(0o755)
        timeout = self.bin / "timeout"
        timeout.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  case \"$1\" in --kill-after=*|[0-9]*[smh]) shift ;; *) break ;; esac\n"
            "done\n"
            "exec \"$@\"\n"
        )
        timeout.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "JMETER_PROBE": str(self.probe),
        }

    def _run(self, mode="success"):
        self.assertTrue(
            LOOPBACK_HELPER.is_file(),
            f"missing forthcoming helper: {LOOPBACK_HELPER}",
        )
        return subprocess.run(
            [
                shutil.which("bash") or "/bin/bash",
                str(LOOPBACK_HELPER),
                str(self.jmeter),
                CANDIDATE_VERSION,
                str(self.root / f"smoke-{mode}"),
            ],
            cwd=self.root,
            env={**self.env, "JMETER_FIXTURE_MODE": mode},
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_helper_runs_one_real_loopback_http_sample_and_cleans_up(self):
        result = self._run()
        self.assertEqual(0, result.returncode, result.stderr)
        probe = json.loads(self.probe.read_text())
        self.assertGreater(probe["body_length"], 0)
        self.assertEqual(1, probe["sampler_count"])
        self.assertTrue(probe["thread_group"])
        self.assertTrue(probe["loop_controller"])
        with self.assertRaises((URLError, OSError)):
            urlopen(probe["url"], timeout=0.25)

    def test_helper_rejects_jmeter_errors_empty_results_and_failed_samples(self):
        for mode in ("jmeter-error", "no-samples", "failed-sample"):
            with self.subTest(mode=mode):
                self.probe.unlink(missing_ok=True)
                result = self._run(mode)
                self.assertNotEqual(0, result.returncode)


if __name__ == "__main__":
    unittest.main()
