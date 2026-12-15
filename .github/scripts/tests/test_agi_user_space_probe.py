"""Exercise the installed package CLIs offline. ELF fixtures are not Arm evidence."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "agi_user_space_probe.py"
SPEC = importlib.util.spec_from_file_location("agi_user_space_probe", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def cli(*args: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as tmp:
        result = subprocess.run(
            [sys.executable, "-IB", SCRIPT, *args],
            cwd=tmp,
            env={"TMPDIR": tmp, "HOME": tmp, "PATH": tmp, "GZIP": "--invalid-option"},
            capture_output=True,
            timeout=70,
        )
        if any(Path(tmp).iterdir()):
            raise AssertionError("probe left files behind")
        return result


@unittest.skipIf(os.geteuid() == 0, "real probes require an unprivileged account")
class InstalledPackageTests(unittest.TestCase):
    def check_package(self, package: str, expected: dict) -> None:
        result = cli("--package", package)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stderr, b"")
        report = json.loads(result.stdout)
        host = os.uname()
        native = host.sysname == "Linux" and host.machine in ("arm64", "aarch64")
        expected["test5" if package == "gzip" else "test4"]["linux_arm64_elf"] = (
            "passed" if native else "skipped"
        )
        # Check the reported version against the actual banner, including Apple gzip.
        binary = probe.executable(package, host.sysname)
        banner = subprocess.run(
            [binary, "--version" if package == "gzip" else "version"],
            env={"LC_ALL": "C"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=True,
        ).stdout.decode().splitlines()[0]
        implementation = report["implementation"]
        allowed = ("gzip", "Apple gzip") if package == "gzip" else ("OpenSSL",)
        self.assertIn(implementation, allowed)
        version = report["package_version"]
        self.assertRegex(version, r"^[0-9]+(?:\.[0-9]+)+[a-z]*$")
        self.assertTrue((banner + " ").startswith(f"{implementation} {version} "))
        self.assertIs(report["publishable"], False)
        self.assertEqual(
            report,
            {
                "package": package,
                "package_version": version,
                "implementation": implementation,
                "system": host.sysname,
                "machine": host.machine,
                "scope": "linux-arm64-prequalification" if native else "host-only",
                "publishable": False,
                "status": "passed",
                "checks": {
                    "test1": {"binary": "passed"},
                    "test2": {"version": "passed"},
                    **expected,
                },
            },
        )

    def test_gzip_file_and_pipe_round_trips(self):
        self.check_package(
            "gzip",
            {
                "test3": {"compress_file": "passed"},
                "test4": {"decompress_file": "passed"},
                "test5": {"pipe_round_trip": "passed"},
            },
        )

    def test_openssl_ciphers_and_temporary_certificate(self):
        self.check_package(
            "openssl",
            {
                "test3": {"cipher_commands": "passed"},
                "test4": {},
                "test5": {"certificate": "passed"},
            },
        )

    def test_linux_arm64_never_falls_back_on_wrong_binary(self):
        arm = os.uname_result(("Linux", "", "", "", "aarch64"))
        # A real, non-ELF file must fail before any command is launched.
        with patch.object(os, "uname", return_value=arm):
            with patch.object(probe, "executable", return_value=SCRIPT):
                with patch.object(subprocess, "run") as run:
                    report = probe.smoke("gzip")
                    run.assert_not_called()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["checks"]["test5"], {"linux_arm64_elf": "failed"})
        self.assertIsNone(report["package_version"])

    def test_missing_binary_fails_before_running_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(probe.PROGRAMS, gzip=Path(tmp) / "missing"):
                report = probe.smoke("gzip")
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["checks"]["test1"], {"binary": "failed"})
        self.assertIsNone(report["package_version"])
        self.assertNotIn(tmp, json.dumps(report))

    def test_subprocess_failure_is_sanitized(self):
        failures = (
            subprocess.TimeoutExpired("hidden", 10, output=b"hidden"),
            subprocess.CalledProcessError(2, "hidden", stderr=b"hidden"),
        )
        for failure in failures:
            with self.subTest(failure=failure), patch.object(subprocess, "run", side_effect=failure):
                report = probe.smoke("gzip")
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["checks"]["test2"], {"version": "failed"})
                self.assertNotIn("hidden", json.dumps(report))


class ProbeContractTests(unittest.TestCase):
    def test_certificate_requires_full_rfc2253_subject_and_matching_keys(self):
        expected = b"subject=CN=arm64.openssl.test,O=Arm,L=Austin,ST=TX,C=US\n"

        def check(subject, key=b"public"):
            def run(*args):
                if "-subject" in args:
                    self.assertEqual(args[-2:], ("-nameopt", "RFC2253"))
                    return subject
                if "-pubout" in args:
                    return key
                if "-pubkey" in args:
                    return b"public"
                return b""

            probe.check_certificate(run)

        check(expected)
        for subject in (
            expected.replace(b"O=Arm", b"O=Other"),
            expected.replace(b",L=Austin", b""),
            expected.replace(b"CN=", b"CN=other,CN="),
        ):
            with self.subTest(subject=subject), self.assertRaisesRegex(probe.ProbeError, "subject"):
                check(subject)
        for key in (b"", b"different"):
            with self.subTest(key=key), self.assertRaisesRegex(probe.ProbeError, "key"):
                check(expected, key)

    def test_cli_rejects_unlisted_commands_and_paths(self):
        for args in (
            (),
            ("--package", "/usr/bin/gzip"),
            ("--package", "true"),
            ("--package", "gzip", "--binary", "/usr/bin/gzip"),
        ):
            with self.subTest(args=args):
                result = cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")

    def test_no_execution_as_root(self):
        with patch.object(os, "geteuid", return_value=0):
            report = probe.smoke("openssl")
        self.assertEqual(report["status"], "failed")
        self.assertIn("non-root", report["error"])
        self.assertIs(report["publishable"], False)

    def test_versions_require_the_actual_product(self):
        self.assertEqual(probe.parse_version("gzip", b"gzip 1.13\n"), ("gzip", "1.13"))
        self.assertEqual(
            probe.parse_version("openssl", b"OpenSSL 1.1.1w  11 Sep 2023"),
            ("OpenSSL", "1.1.1w"),
        )
        for package, output in (
            ("openssl", b"LibreSSL 3.3.6"),
            ("openssl", b"OpenSSL unknown"),
            ("gzip", b"gzip"),
            ("gzip", b"gzip 1.2/invalid"),
        ):
            with self.subTest(output=output), self.assertRaises(probe.ProbeError):
                probe.parse_version(package, output)

    def test_only_little_endian_aarch64_elf64_executables(self):
        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        for kind in (2, 3):
            struct.pack_into("<HHI", header, 16, kind, 183, 1)
            self.assertTrue(probe.is_arm64_elf(header))
        self.assertFalse(probe.is_arm64_elf(header[:32]))
        for offset, value in ((0, 0), (4, 1), (5, 2), (6, 0), (16, 1), (18, 62), (20, 0)):
            with self.subTest(offset=offset):
                invalid = header.copy()
                invalid[offset] = value
                self.assertFalse(probe.is_arm64_elf(invalid))


if __name__ == "__main__":
    unittest.main()
