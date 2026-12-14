from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "agi_emit_evidence.py"
SPEC = importlib.util.spec_from_file_location("agi_emit_evidence", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
emitter = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = emitter
SPEC.loader.exec_module(emitter)

SHA = "8bd9c3420398b8f133c13fdab6831411b49663e1"
WORKFLOW_DIGEST = "1" * 64
TEST_SCOPE_DIGEST = "2" * 64
MANIFEST_DIGEST = "3" * 64
CLEANUP_DIGEST = "4" * 64
RUN_ID = "48668779269"
RUN_ATTEMPT = "2"
RUNNER_NAME = "agi-libkrun-v1-66af5c963a5271f3cff523aa785bc8bbc83e9c2d007eee7f"
RUNNER_LABEL = f"agi-libkrun-{SHA}-r{RUN_ID}-a{RUN_ATTEMPT}"
STARTED_AT = "2026-12-11T08:04:03Z"
COMPLETED_AT = "2026-12-11T08:06:00Z"


def package_result() -> dict[str, object]:
    return {
        "schema": "arm-dashboard-package-comparison-result",
        "version": 1,
        "result": {
            "contract_version": "2.0",
            "package_slug": "libkrun",
            "package_name": "libkrun",
            "package_version": "1.19.7",
            "run_status": "success",
            "badge_status": "passing",
            "core_failed": 0,
            "tests_passed": 6,
            "tests_failed": 0,
            "tests_skipped": 0,
            "duration_seconds": 117,
            "test_statuses": {
                "test1": "passed",
                "test2": "passed",
                "test3": "passed",
                "test4": "passed",
                "test5": "passed",
                "test6": "passed",
            },
            "regression_status": "passed",
            "regression_decision": "next_install_validated",
            "regression_result": (
                "The bounded native Arm64 regression probe completed with evidence."
            ),
            "regression_comparison": (
                "The candidate was compared with the exact reviewed baseline scope."
            ),
            "regression_current_version": "1.19.7",
            "regression_latest_version": "1.20.0",
            "regression_next_installed_version": "1.20.0",
            "run_id": RUN_ID,
            "run_attempt": RUN_ATTEMPT,
            "job_name": "test-libkrun",
            "dashboard_link": "/linux/opensource_packages/libkrun",
            "timestamp": COMPLETED_AT,
            "repository_sha": SHA,
            "workflow_digest": WORKFLOW_DIGEST,
            "test_scope_digest": TEST_SCOPE_DIGEST,
        },
    }


def trusted_arguments() -> dict[str, object]:
    return {
        "repository": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
        "repository_sha": SHA,
        "run_id": RUN_ID,
        "run_attempt": RUN_ATTEMPT,
        "job_name": "test-libkrun",
        "runner_name": RUNNER_NAME,
        "runner_label": RUNNER_LABEL,
        "workflow_digest": WORKFLOW_DIGEST,
        "test_scope_digest": TEST_SCOPE_DIGEST,
        "manifest_digest": MANIFEST_DIGEST,
        "cohort_id": "canary-001",
        "cleanup_certificate_digest": CLEANUP_DIGEST,
        "os_id": "ubuntu",
        "os_version_id": "26.04",
        "kernel_release": "7.1.3-arm-agi-20261104-v1.0.0-g9c226a255e9c",
        "kernel_architecture": "aarch64",
        "cpu_architecture": "aarch64",
        "cpu_model_name": "Neoverse-V3AE",
        "started_at": STARTED_AT,
        "completed_at": COMPLETED_AT,
        "infrastructure_status": "passed",
        "expected_os_delta_status": "none",
        "expected_os_delta_reason": "",
    }


def cli_arguments(package_path: Path, output_path: Path | None = None) -> list[str]:
    values = trusted_arguments()
    arguments = [str(package_path)]
    if output_path is not None:
        arguments.extend(("--output", str(output_path)))
    option_names = {
        "repository": "repository",
        "repository_sha": "repository-sha",
        "run_id": "run-id",
        "run_attempt": "run-attempt",
        "job_name": "job-name",
        "runner_name": "runner-name",
        "runner_label": "runner-label",
        "workflow_digest": "workflow-digest",
        "test_scope_digest": "test-scope-digest",
        "manifest_digest": "manifest-digest",
        "cohort_id": "cohort-id",
        "cleanup_certificate_digest": "cleanup-certificate-digest",
        "os_id": "os-id",
        "os_version_id": "os-version-id",
        "kernel_release": "kernel-release",
        "kernel_architecture": "kernel-architecture",
        "cpu_architecture": "cpu-architecture",
        "cpu_model_name": "cpu-model-name",
        "started_at": "started-at",
        "completed_at": "completed-at",
        "infrastructure_status": "infrastructure-status",
        "expected_os_delta_status": "expected-os-delta-status",
    }
    for key, option_name in option_names.items():
        arguments.extend((f"--{option_name}", str(values[key])))
    return arguments


class AgiEmitEvidenceTests(unittest.TestCase):
    def test_valid_evidence_is_canonical_and_comparator_compatible(self) -> None:
        first = emitter.build_evidence(package_result(), **trusted_arguments())
        second = emitter.build_evidence(package_result(), **trusted_arguments())
        self.assertEqual(first, second)
        self.assertEqual(
            emitter._canonical_json(first), emitter._canonical_json(second)
        )
        result, attestation = emitter.comparator.validate_agi_input(first)
        self.assertEqual("libkrun", result["package_slug"])
        self.assertEqual(RUNNER_NAME, attestation["runner"]["name"])
        self.assertEqual(RUNNER_LABEL, attestation["runner"]["label"])
        self.assertFalse(attestation["publishable"])
        self.assertNotIn("started_at", first)
        self.assertEqual(COMPLETED_AT, result["timestamp"])
        self.assertEqual(117, result["duration_seconds"])

    def test_shorter_summed_test_duration_is_accepted(self) -> None:
        arguments = trusted_arguments()
        arguments["started_at"] = "2026-12-11T08:03:00Z"
        evidence = emitter.build_evidence(package_result(), **arguments)
        self.assertEqual(117, evidence["result"]["duration_seconds"])
        self.assertEqual(COMPLETED_AT, evidence["result"]["timestamp"])

    def test_summed_test_duration_above_elapsed_is_rejected(self) -> None:
        payload = package_result()
        payload["result"]["duration_seconds"] = 118
        with self.assertRaisesRegex(emitter.EvidenceError, "exceeds"):
            emitter.build_evidence(payload, **trusted_arguments())

    def test_zero_elapsed_rejects_positive_but_accepts_zero_duration(self) -> None:
        arguments = trusted_arguments()
        arguments["started_at"] = COMPLETED_AT
        with self.assertRaisesRegex(emitter.EvidenceError, "positive test duration"):
            emitter.build_evidence(package_result(), **arguments)

        payload = package_result()
        payload["result"]["duration_seconds"] = 0
        evidence = emitter.build_evidence(payload, **arguments)
        self.assertEqual(0, evidence["result"]["duration_seconds"])

    def test_every_trusted_result_binding_is_required_to_match(self) -> None:
        cases = {
            "repository_sha": "a" * 40,
            "run_id": "1",
            "run_attempt": "9",
            "job_name": "other-job",
            "workflow_digest": "a" * 64,
            "test_scope_digest": "b" * 64,
            "completed_at": "2026-12-11T08:06:01Z",
            "started_at": "2026-12-11T08:04:04Z",
        }
        for field, value in cases.items():
            arguments = trusted_arguments()
            arguments[field] = value
            with self.subTest(field=field), self.assertRaises(
                emitter.EvidenceError
            ):
                emitter.build_evidence(package_result(), **arguments)

    def test_repository_is_exactly_scoped(self) -> None:
        for repository in (
            "ranimandepudi/ecosystem-dashboard-for-arm",
            "ArmDeveloperEcosystem/other",
            "../ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
        ):
            arguments = trusted_arguments()
            arguments["repository"] = repository
            with self.subTest(repository=repository), self.assertRaises(
                emitter.EvidenceError
            ):
                emitter.build_evidence(package_result(), **arguments)

    def test_unknown_keys_and_duplicate_keys_are_rejected(self) -> None:
        unknown_root = package_result()
        unknown_root["extra"] = True
        unknown_result = package_result()
        unknown_result["result"]["extra"] = True
        for payload in (unknown_root, unknown_result):
            with self.subTest(payload=payload), self.assertRaisesRegex(
                emitter.EvidenceError, "unexpected keys"
            ):
                emitter.build_evidence(payload, **trusted_arguments())

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            duplicate = Path(directory_name) / "duplicate.json"
            duplicate.write_bytes(b'{"schema":"one","schema":"two"}')
            with self.assertRaisesRegex(emitter.EvidenceError, "duplicate key"):
                emitter.load_package_result(duplicate)

    def test_malformed_numbers_timestamps_and_statuses_are_rejected(self) -> None:
        mutations = (
            ("run_id", True),
            ("duration_seconds", "117"),
            ("timestamp", "2026-02-30T08:06:00Z"),
            ("run_status", "maybe"),
            ("regression_status", "maybe"),
        )
        for field, value in mutations:
            payload = package_result()
            payload["result"][field] = value
            with self.subTest(field=field), self.assertRaises(
                emitter.EvidenceError
            ):
                emitter.build_evidence(payload, **trusted_arguments())

    def test_inconsistent_counts_and_test_six_semantics_are_rejected(self) -> None:
        bad_count = package_result()
        bad_count["result"]["tests_passed"] = 5
        bad_test6 = package_result()
        bad_test6["result"]["test_statuses"]["test6"] = "skipped"
        bad_baseline = package_result()
        bad_baseline["result"]["test_statuses"]["test2"] = "skipped"
        for payload in (bad_count, bad_test6, bad_baseline):
            with self.subTest(payload=payload), self.assertRaises(
                emitter.EvidenceError
            ):
                emitter.build_evidence(payload, **trusted_arguments())

    def test_attestation_fingerprints_are_fail_closed(self) -> None:
        cases = {
            "runner_name": "agi-libkrun-v1-" + "a" * 48,
            "runner_label": f"agi-libkrun-{'a' * 40}-r{RUN_ID}-a{RUN_ATTEMPT}",
            "os_version_id": "24.04",
            "kernel_architecture": "x86_64",
            "cpu_architecture": "x86_64",
            "cpu_model_name": "unknown",
            "infrastructure_status": "limited",
        }
        for field, value in cases.items():
            arguments = trusted_arguments()
            arguments[field] = value
            with self.subTest(field=field), self.assertRaises(
                emitter.EvidenceError
            ):
                emitter.build_evidence(package_result(), **arguments)

    def test_approved_os_delta_requires_a_real_reason(self) -> None:
        arguments = trusted_arguments()
        arguments["expected_os_delta_status"] = "approved"
        with self.assertRaises(emitter.EvidenceError):
            emitter.build_evidence(package_result(), **arguments)
        arguments["expected_os_delta_reason"] = (
            "Ubuntu 26.04 intentionally selects a reviewed runtime path."
        )
        evidence = emitter.build_evidence(package_result(), **arguments)
        self.assertEqual(
            "approved",
            evidence["attestation"]["expected_os_delta"]["status"],
        )

    def test_loader_rejects_directory_symlink_fifo_and_oversize(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            target = directory / "target.json"
            target.write_text(json.dumps(package_result()), encoding="utf-8")
            symlink = directory / "link.json"
            symlink.symlink_to(target.name)
            fifo = directory / "result.fifo"
            os.mkfifo(fifo)
            oversized = directory / "oversized.json"
            oversized.write_bytes(b"{" + b" " * emitter.comparator.MAX_INPUT_BYTES)
            for path in (directory, symlink, fifo, oversized):
                with self.subTest(path=path), self.assertRaises(
                    emitter.EvidenceError
                ):
                    emitter.load_package_result(path)

    def test_loader_rejects_path_traversal_and_symlinked_parent(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            real_parent = directory / "real"
            real_parent.mkdir()
            path = real_parent / "result.json"
            path.write_text(json.dumps(package_result()), encoding="utf-8")
            linked_parent = directory / "linked"
            linked_parent.symlink_to(real_parent, target_is_directory=True)
            with self.assertRaisesRegex(emitter.EvidenceError, "symlinks"):
                emitter.load_package_result(linked_parent / "result.json")
            with self.assertRaisesRegex(emitter.EvidenceError, "traversal"):
                emitter.load_package_result(Path("..") / "result.json")

    def test_loader_rejects_read_races(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "result.json"
            path.write_text(json.dumps(package_result()), encoding="utf-8")
            real_read = emitter.comparator.os.read
            mutated = False

            def mutating_read(descriptor: int, size: int) -> bytes:
                nonlocal mutated
                chunk = real_read(descriptor, size)
                if not mutated:
                    path.write_text("{}", encoding="utf-8")
                    mutated = True
                return chunk

            with mock.patch.object(
                emitter.comparator.os, "read", side_effect=mutating_read
            ), self.assertRaisesRegex(emitter.EvidenceError, "changed while"):
                emitter.load_package_result(path)

    def test_cli_writes_only_canonical_json_and_ignores_environment_secrets(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            output_path = directory / "evidence.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            stdout = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {"SUPER_SECRET_TOKEN": "must-never-appear"},
                clear=False,
            ), redirect_stdout(stdout):
                self.assertEqual(
                    0,
                    emitter.main(cli_arguments(package_path, output_path)),
                )
            self.assertEqual("", stdout.getvalue())
            rendered = output_path.read_text(encoding="utf-8")
            self.assertEqual(
                emitter._canonical_json(json.loads(rendered)) + "\n", rendered
            )
            self.assertNotIn("must-never-appear", rendered)

    def test_cli_validation_failure_preserves_existing_regular_output(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            output_path = directory / "evidence.json"
            package_path.write_text('{"schema":"a","schema":"b"}', encoding="utf-8")
            protected = b"stale evidence\n\x00exact bytes"
            output_path.write_bytes(protected)
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(
                    2,
                    emitter.main(cli_arguments(package_path, output_path)),
                )
            self.assertEqual(protected, output_path.read_bytes())
            error = json.loads(stderr.getvalue())
            self.assertEqual("invalid_input", error["error"]["code"])
            self.assertNotIn("schema", error["error"]["message"])

    def test_valid_run_cannot_clobber_existing_regular_output(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            output_path = directory / "evidence.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            protected = b"protected regular bytes\n\x00unchanged"
            output_path.write_bytes(protected)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    emitter.main(cli_arguments(package_path, output_path)),
                )
            self.assertEqual(protected, output_path.read_bytes())

    def test_cli_rejects_output_symlink_without_touching_target(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            target = directory / "target.json"
            target.write_text("protected\n", encoding="utf-8")
            output_path = directory / "evidence.json"
            output_path.symlink_to(target.name)
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(
                    2,
                    emitter.main(cli_arguments(package_path, output_path)),
                )
            self.assertEqual("protected\n", target.read_text(encoding="utf-8"))
            self.assertTrue(output_path.is_symlink())

            invalid_package_path = directory / "invalid-package.json"
            invalid_package_path.write_text(
                '{"schema":"a","schema":"b"}', encoding="utf-8"
            )
            invalid_target = directory / "invalid-target.json"
            invalid_target.write_bytes(b"invalid-path target bytes\n")
            invalid_output = directory / "invalid-evidence.json"
            invalid_output.symlink_to(invalid_target.name)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    emitter.main(
                        cli_arguments(invalid_package_path, invalid_output)
                    ),
                )
            self.assertTrue(invalid_output.is_symlink())
            self.assertEqual(
                b"invalid-path target bytes\n", invalid_target.read_bytes()
            )

    def test_concurrently_created_output_wins_without_clobber(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            output_path = directory / "evidence.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            real_link = emitter.os.link

            def racing_link(
                source: str,
                destination: str,
                *,
                src_dir_fd: int,
                dst_dir_fd: int,
                follow_symlinks: bool,
            ) -> None:
                descriptor = os.open(
                    destination,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                    dir_fd=dst_dir_fd,
                )
                try:
                    os.write(descriptor, b"concurrent winner\n")
                finally:
                    os.close(descriptor)
                real_link(
                    source,
                    destination,
                    src_dir_fd=src_dir_fd,
                    dst_dir_fd=dst_dir_fd,
                    follow_symlinks=follow_symlinks,
                )

            with mock.patch.object(emitter.os, "link", side_effect=racing_link):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        2,
                        emitter.main(cli_arguments(package_path, output_path)),
                    )
            self.assertEqual(b"concurrent winner\n", output_path.read_bytes())
            self.assertEqual([], list(directory.glob(".evidence.json.*.tmp")))

    def test_duplicate_output_argument_cannot_delete_any_destination(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            package_path = directory / "package.json"
            first_output = directory / "first.json"
            second_output = directory / "second.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            first_output.write_bytes(b"first protected\n")
            second_output.write_bytes(b"second protected\n")
            arguments = cli_arguments(package_path, first_output)
            arguments.extend(("--output", str(second_output)))
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, emitter.main(arguments))
            self.assertEqual(b"first protected\n", first_output.read_bytes())
            self.assertEqual(b"second protected\n", second_output.read_bytes())

    def test_invalid_output_path_cannot_delete_existing_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            child = directory / "child"
            child.mkdir()
            package_path = directory / "package.json"
            package_path.write_text(json.dumps(package_result()), encoding="utf-8")
            protected_output = directory / "protected.json"
            protected_output.write_bytes(b"path traversal target\n")
            invalid_output = child / ".." / protected_output.name
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    emitter.main(cli_arguments(package_path, invalid_output)),
                )
            self.assertEqual(
                b"path traversal target\n", protected_output.read_bytes()
            )


if __name__ == "__main__":
    unittest.main()
