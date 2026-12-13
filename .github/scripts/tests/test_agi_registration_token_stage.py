#!/usr/bin/env python3
"""Adversarial tests for private AGI registration-token staging."""

from __future__ import annotations

import importlib.util
import io
import os
from pathlib import Path
import secrets
import select
import signal
import stat
import subprocess
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    REPOSITORY_ROOT
    / ".github"
    / "runner"
    / "agi"
    / "stage-libkrun-registration-token.py"
)
LEASE_SCRIPT = SCRIPT.with_name("lease-libkrun-registration-token.sh")
SPEC = importlib.util.spec_from_file_location("agi_token_stage", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("unable to load token-staging module")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class RegistrationTokenStageTests(unittest.TestCase):
    def test_staging_is_private_exclusive_and_unique(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        token = b"A_valid-registration-token_1234567890"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = MODULE.stage_token(io.BytesIO(token), root)
            second = MODULE.stage_token(io.BytesIO(token), root)
            self.assertNotEqual(first.parent, second.parent)
            for destination in (first, second):
                self.assertEqual(destination.read_bytes(), token)
                self.assertEqual(destination.name, "registration-token")
                self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(destination.parent.stat().st_mode), 0o700)
                self.assertEqual(destination.stat().st_uid, os.geteuid())
                self.assertEqual(destination.parent.stat().st_uid, os.geteuid())

    def test_private_lease_supports_exact_cleanup(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        token = b"A_valid-registration-token_1234567890"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            lease = root / f"agi-libkrun-lease-{os.geteuid()}-abcdefghijklmnop"
            destination = MODULE.stage_token(
                io.BytesIO(token),
                root,
                lease_path=lease,
            )
            self.assertEqual(lease.read_bytes(), os.fsencode(destination))
            self.assertEqual(stat.S_IMODE(lease.stat().st_mode), 0o600)
            MODULE.cleanup_lease(lease, root)
            self.assertEqual(list(root.iterdir()), [])

    def test_sigterm_during_write_removes_token_and_directory(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        token = b"A_valid-registration-token_1234567890"
        original_write_all = MODULE._write_all

        def terminate_after_write(descriptor: int, payload: bytes) -> None:
            original_write_all(descriptor, payload)
            os.kill(os.getpid(), signal.SIGTERM)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous_handlers = MODULE.install_signal_handlers()
            MODULE._write_all = terminate_after_write
            try:
                with self.assertRaises(MODULE.StagingError):
                    MODULE.stage_token(io.BytesIO(token), root)
            finally:
                MODULE._write_all = original_write_all
                MODULE.restore_signal_handlers(previous_handlers)
            self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(Path("/dev/shm").is_dir(), "requires Linux /dev/shm")
    def test_remote_lease_cleans_stage_after_acknowledgement(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        token = b"A_valid-registration-token_1234567890"
        lease_id = secrets.token_urlsafe(24)
        lease = Path(f"/dev/shm/agi-libkrun-lease-{os.geteuid()}-{lease_id}")
        acknowledgement = Path(f"{lease}.promoted")
        process = subprocess.Popen(
            ["bash", str(LEASE_SCRIPT), lease_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        destination: Path | None = None
        try:
            if process.stdin is None or process.stdout is None:
                self.fail("lease process pipes were not created")
            process.stdin.write(token)
            process.stdin.close()
            readable, _, _ = select.select([process.stdout], [], [], 10)
            self.assertTrue(readable, "lease did not return a token path")
            destination = Path(process.stdout.readline().decode().strip())
            self.assertTrue(destination.is_file())
            descriptor = os.open(
                acknowledgement,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            try:
                os.write(descriptor, b"promoted")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.parent.exists())
            self.assertFalse(lease.exists())
            self.assertFalse(acknowledgement.exists())
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            acknowledgement.unlink(missing_ok=True)
            try:
                MODULE.cleanup_lease(lease, missing_ok=True)
            except (OSError, MODULE.StagingError):
                pass

    @unittest.skipUnless(Path("/dev/shm").is_dir(), "requires Linux /dev/shm")
    def test_remote_lease_reports_cleanup_failure(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        token = b"A_valid-registration-token_1234567890"
        lease_id = secrets.token_urlsafe(24)
        lease = Path(f"/dev/shm/agi-libkrun-lease-{os.geteuid()}-{lease_id}")
        acknowledgement = Path(f"{lease}.promoted")
        process = subprocess.Popen(
            ["bash", str(LEASE_SCRIPT), lease_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        destination: Path | None = None
        try:
            if process.stdin is None or process.stdout is None:
                self.fail("lease process pipes were not created")
            process.stdin.write(token)
            process.stdin.close()
            readable, _, _ = select.select([process.stdout], [], [], 10)
            self.assertTrue(readable, "lease did not return a token path")
            destination = Path(process.stdout.readline().decode().strip())
            lease.chmod(0o640)
            descriptor = os.open(
                acknowledgement,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
            )
            try:
                os.write(descriptor, b"promoted")
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            self.assertNotEqual(process.wait(timeout=10), 0)
            self.assertTrue(destination.is_file())
            self.assertTrue(lease.is_file())
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
            acknowledgement.unlink(missing_ok=True)
            if lease.exists():
                lease.chmod(0o600)
            try:
                MODULE.cleanup_lease(lease, missing_ok=True)
            except (OSError, MODULE.StagingError):
                pass

    def test_invalid_token_never_leaves_a_stage_directory(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        invalid_tokens = (b"short", b"valid-looking-token\n", b"x" * 1024)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for token in invalid_tokens:
                with self.subTest(token_length=len(token)):
                    with self.assertRaises(MODULE.StagingError):
                        MODULE.stage_token(io.BytesIO(token), root)
                    self.assertEqual(list(root.iterdir()), [])

    def test_symlink_staging_root_is_rejected(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("the production helper correctly refuses root")
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            real = base / "real"
            real.mkdir()
            link = base / "link"
            link.symlink_to(real, target_is_directory=True)
            with self.assertRaises(MODULE.StagingError):
                MODULE.stage_token(
                    io.BytesIO(b"A_valid-registration-token_1234567890"),
                    link,
                )
            self.assertEqual(list(real.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
