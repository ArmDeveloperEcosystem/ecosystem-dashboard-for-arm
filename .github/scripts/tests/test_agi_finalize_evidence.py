from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "agi_finalize_evidence.py"
SPEC = importlib.util.spec_from_file_location("agi_finalize_evidence", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
finalizer = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = finalizer
SPEC.loader.exec_module(finalizer)

SHA = "8bd9c3420398b8f133c13fdab6831411b49663e1"
UBUNTU_WORKFLOW_DIGEST = "1" * 64
AGI_WORKFLOW_DIGEST = "2" * 64
TEST_SCOPE_DIGEST = "3" * 64
MANIFEST_DIGEST = "4" * 64
PLAN_DIGEST = "5" * 64
HOST_IDENTITY_DIGEST = "6" * 64
SOURCE_CLEANUP_DIGEST = "7" * 64
ENROLLMENT_RECEIPT_DIGEST = "8" * 64
SOURCE_CLEANUP_ANCHOR = "9" * 64
RUNNER_REGISTRATION_ID = "987654321"
RUNNER_GROUP_ID = "4321"
RUN_ID = "48668779268"
RUN_ATTEMPT = "2"
RUNNER_NAME = "agi-libkrun-v1-6b35ede8ce37c5f4ef5991e0a35d29b7c477b29abe594102"
RUNNER_LABEL = f"agi-libkrun-{SHA}-r{RUN_ID}-a{RUN_ATTEMPT}"
UBUNTU_STARTED = "2026-12-11T08:00:00Z"
UBUNTU_COMPLETED = "2026-12-11T08:05:00Z"
AGI_STARTED = "2026-12-11T08:00:30Z"
AGI_COMPLETED = "2026-12-11T08:06:00Z"
CLEANUP_COMPLETED = "2026-12-11T08:06:30Z"
ATTESTED_AT = "2026-12-11T08:07:00Z"
NOW = datetime(2026, 12, 11, 8, 10, tzinfo=timezone.utc)


def canonical_bytes(payload: object) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode("ascii")


def result(*, job_name: str, workflow_digest: str, completed_at: str) -> dict[str, object]:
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
            "job_name": job_name,
            "dashboard_link": "/linux/opensource_packages/libkrun",
            "timestamp": completed_at,
            "repository_sha": SHA,
            "workflow_digest": workflow_digest,
            "test_scope_digest": TEST_SCOPE_DIGEST,
        },
    }


def host_facts() -> dict[str, object]:
    return {
        "schema": "arm-dashboard-agi-host-facts",
        "version": 1,
        "facts": {
            "execution_lane": "agi-ubuntu-26.04",
            "os": {"id": "ubuntu", "version_id": "26.04"},
            "kernel": {
                "release": "7.1.3-arm-agi-20261104-v1.0.0-g9c226a255e9c",
                "architecture": "aarch64",
            },
            "cpu": {"architecture": "aarch64", "model_name": "Neoverse-V3AE"},
            "runner": {
                "name": RUNNER_NAME,
                "label": RUNNER_LABEL,
                "ephemeral": True,
            },
            "started_at": AGI_STARTED,
            "completed_at": AGI_COMPLETED,
            "infrastructure_status": "passed",
            "expected_os_delta": {
                "status": "approved",
                "reason": finalizer.APPROVED_OS_DELTA_REASON,
            },
        },
    }


def bundle() -> dict[str, object]:
    return {
        "schema": "arm-dashboard-agi-comparison-input-bundle",
        "version": 1,
        "publishable": False,
        "run": {"id": RUN_ID, "attempt": RUN_ATTEMPT},
        "plan": {
            "upstream_repository": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
            "reviewed_commit_sha": SHA,
            "cohort_id": "canary-001",
            "runner_group": "ecosystem-dashboard-agi",
            "runner_name": RUNNER_NAME,
            "runner_label": RUNNER_LABEL,
            "expected_os_delta_reason": finalizer.APPROVED_OS_DELTA_REASON,
            "ubuntu_job_name": "ubuntu-libkrun",
            "agi_job_name": "agi-libkrun",
            "ubuntu_workflow_sha256": UBUNTU_WORKFLOW_DIGEST,
            "agi_workflow_sha256": AGI_WORKFLOW_DIGEST,
            "test_scope_sha256": TEST_SCOPE_DIGEST,
            "manifest_sha256": MANIFEST_DIGEST,
            "plan_sha256": PLAN_DIGEST,
        },
        "evidence_window": {
            "ubuntu": {"started_at": UBUNTU_STARTED, "completed_at": UBUNTU_COMPLETED},
            "agi": {"started_at": AGI_STARTED, "completed_at": AGI_COMPLETED},
        },
        "inputs": {
            "ubuntu_raw_result": result(
                job_name="ubuntu-libkrun",
                workflow_digest=UBUNTU_WORKFLOW_DIGEST,
                completed_at=UBUNTU_COMPLETED,
            ),
            "agi_raw_result": result(
                job_name="agi-libkrun",
                workflow_digest=AGI_WORKFLOW_DIGEST,
                completed_at=AGI_COMPLETED,
            ),
            "agi_host_facts": host_facts(),
        },
    }


def cleanup_attestation() -> dict[str, object]:
    payload: dict[str, object] = {
        "attested_at": ATTESTED_AT,
        "cleanup_completed_at": CLEANUP_COMPLETED,
        "enrollment_receipt_sha256": ENROLLMENT_RECEIPT_DIGEST,
        "event_name": "workflow_dispatch",
        "evidence": {
            "accounts_absent": True,
            "cleanup_service": "inactive",
            "groups_absent": True,
            "ipc_cleanup": "verified",
            "listener_absent": True,
            "matching_processes_absent": True,
            "permanent_restart": "requested",
            "runner_service": "inactive",
            "workspace_mounts_absent": True,
            "workspace_paths_absent": True,
        },
        "git_ref": "refs/heads/main",
        "host_identity_digest": HOST_IDENTITY_DIGEST,
        "job_name": "test-libkrun",
        "job_uid": "1004",
        "manifest_digest": MANIFEST_DIGEST,
        "plan_digest": PLAN_DIGEST,
        "repository": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
        "repository_sha": SHA,
        "run_attempt": RUN_ATTEMPT,
        "run_id": RUN_ID,
        "runner_group_id": RUNNER_GROUP_ID,
        "runner_group_name": "ecosystem-dashboard-agi",
        "runner_label": RUNNER_LABEL,
        "runner_name": RUNNER_NAME,
        "runner_registration_id": RUNNER_REGISTRATION_ID,
        "schema": "arm-dashboard-agi-cleanup-attestation",
        "source_cleanup_certificate_anchor": SOURCE_CLEANUP_ANCHOR,
        "source_cleanup_certificate_sha256": SOURCE_CLEANUP_DIGEST,
        "test_scope_digest": TEST_SCOPE_DIGEST,
        "version": 3,
        "workflow_digest": AGI_WORKFLOW_DIGEST,
        "workflow_ref": (
            "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/"
            ".github/workflows/agi-cohort-dispatch.yml@refs/heads/main"
        ),
    }
    payload["evidence_digest"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode(
            "ascii"
        )
    ).hexdigest()
    return payload


def refresh_cleanup_digest(payload: dict[str, object]) -> None:
    payload.pop("evidence_digest", None)
    payload["evidence_digest"] = hashlib.sha256(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode(
            "ascii"
        )
    ).hexdigest()


class Fixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.bundle_path = root / "agi-comparison-input-bundle.json"
        self.checksum_path = root / "agi-comparison-input-bundle.json.sha256"
        self.cleanup_path = root / "cleanup-attestation.json"
        self.output = root / "output"
        os.chmod(root, 0o700)
        self.write_bundle(bundle())
        self.write_cleanup(cleanup_attestation())

    def write_bundle(self, payload: object, *, raw: bytes | None = None) -> None:
        content = canonical_bytes(payload) if raw is None else raw
        self.bundle_path.write_bytes(content)
        self.checksum_path.write_text(
            f"{hashlib.sha256(content).hexdigest()}  {self.bundle_path.name}\n",
            encoding="ascii",
            newline="\n",
        )

    def write_cleanup(self, payload: object, *, raw: bytes | None = None) -> None:
        self.cleanup_path.write_bytes(canonical_bytes(payload) if raw is None else raw)

    def finalize(self, output: Path | None = None) -> dict[str, object]:
        return finalizer.finalize_evidence(
            self.bundle_path,
            self.checksum_path,
            self.cleanup_path,
            output or self.output,
            expected_bundle_sha256=hashlib.sha256(
                self.bundle_path.read_bytes()
            ).hexdigest(),
            expected_cleanup_attestation_sha256=hashlib.sha256(
                self.cleanup_path.read_bytes()
            ).hexdigest(),
            expected_host_identity_digest=HOST_IDENTITY_DIGEST,
            expected_runner_registration_id=RUNNER_REGISTRATION_ID,
            expected_runner_group_id=RUNNER_GROUP_ID,
            expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
            expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
            expected_source_cleanup_certificate_sha256=SOURCE_CLEANUP_DIGEST,
            expected_repository_sha=SHA,
            expected_run_id=RUN_ID,
            expected_run_attempt=RUN_ATTEMPT,
            expected_plan_digest=PLAN_DIGEST,
            now=NOW,
        )


class AgiFinalizeEvidenceTests(unittest.TestCase):
    def fixture(self, directory: str) -> Fixture:
        return Fixture(Path(directory))

    def assert_no_partial_publication(self, fixture: Fixture) -> None:
        self.assertFalse(os.path.lexists(fixture.output))
        self.assertEqual(
            [],
            sorted(
                path.name
                for path in fixture.root.iterdir()
                if path.name.startswith(".agi-finalize-")
            ),
        )

    def test_happy_path_is_deterministic_and_writes_committed_transaction(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as first_dir, tempfile.TemporaryDirectory(
            dir=Path.cwd()
        ) as second_dir:
            first = self.fixture(first_dir)
            second = self.fixture(second_dir)
            first_receipt = first.finalize()
            second_receipt = second.finalize()
            self.assertEqual(first_receipt, second_receipt)
            self.assertEqual("parity", first_receipt["classification"])
            expected_names = {
                "agi-sidecar-evidence.json",
                "agi-comparison.json",
                "agi-finalization-manifest.json",
            }
            self.assertEqual(expected_names, {path.name for path in first.output.iterdir()})
            output_status = first.output.stat()
            self.assertEqual(os.geteuid(), output_status.st_uid)
            self.assertEqual(0o700, stat.S_IMODE(output_status.st_mode))
            for name in expected_names:
                first_bytes = (first.output / name).read_bytes()
                self.assertEqual(first_bytes, (second.output / name).read_bytes())
                self.assertTrue(first_bytes.endswith(b"\n"))
                self.assertEqual(
                    0o600,
                    stat.S_IMODE((first.output / name).stat().st_mode),
                )
                self.assertEqual(
                    hashlib.sha256(first_bytes).hexdigest(),
                    first_receipt["output_sha256"][name],
                )
            evidence = json.loads((first.output / "agi-sidecar-evidence.json").read_text())
            cleanup_digest = hashlib.sha256(first.cleanup_path.read_bytes()).hexdigest()
            self.assertEqual(
                cleanup_digest, evidence["attestation"]["cleanup"]["certificate_digest"]
            )
            self.assertFalse(evidence["attestation"]["publishable"])
            self.assertEqual(
                {"name": RUNNER_NAME, "label": RUNNER_LABEL, "ephemeral": True},
                evidence["attestation"]["runner"],
            )
            comparison = json.loads(
                (first.output / "agi-comparison.json").read_text(encoding="ascii")
            )
            self.assertFalse(comparison["publishable"])
            self.assertEqual(
                hashlib.sha256(
                    (first.output / "agi-sidecar-evidence.json").read_bytes()
                ).hexdigest(),
                comparison["binding"]["agi"]["evidence_sha256"],
            )
            manifest = json.loads(
                (first.output / "agi-finalization-manifest.json").read_text(
                    encoding="ascii"
                )
            )
            self.assertFalse(manifest["publishable"])
            self.assertEqual(RUNNER_NAME, manifest["runner_name"])
            self.assertEqual(RUNNER_LABEL, manifest["runner_label"])
            self.assertEqual(
                RUNNER_REGISTRATION_ID, manifest["runner_registration_id"]
            )
            self.assertEqual(RUNNER_GROUP_ID, manifest["runner_group_id"])
            self.assertEqual(
                ENROLLMENT_RECEIPT_DIGEST,
                manifest["enrollment_receipt_sha256"],
            )
            self.assertEqual(
                SOURCE_CLEANUP_ANCHOR,
                manifest["source_cleanup_certificate_anchor"],
            )
            self.assertEqual(
                {
                    name: first_receipt["output_sha256"][name]
                    for name in (
                        "agi-comparison.json",
                        "agi-sidecar-evidence.json",
                    )
                },
                manifest["outputs"],
            )

    def test_independent_trust_anchors_reject_coherent_replacements(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            trusted_bundle_digest = hashlib.sha256(
                fixture.bundle_path.read_bytes()
            ).hexdigest()
            replacement = bundle()
            replacement["plan"]["cohort_id"] = "forged-cohort"
            fixture.write_bundle(replacement)
            with self.assertRaisesRegex(finalizer.FinalizationError, "trusted digest"):
                finalizer.finalize_evidence(
                    fixture.bundle_path,
                    fixture.checksum_path,
                    fixture.cleanup_path,
                    fixture.output,
                    expected_bundle_sha256=trusted_bundle_digest,
                    expected_cleanup_attestation_sha256=hashlib.sha256(
                        fixture.cleanup_path.read_bytes()
                    ).hexdigest(),
                    expected_host_identity_digest=HOST_IDENTITY_DIGEST,
                    expected_runner_registration_id=RUNNER_REGISTRATION_ID,
                    expected_runner_group_id=RUNNER_GROUP_ID,
                    expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
                    expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
                    expected_source_cleanup_certificate_sha256=SOURCE_CLEANUP_DIGEST,
                    expected_repository_sha=SHA,
                    expected_run_id=RUN_ID,
                    expected_run_attempt=RUN_ATTEMPT,
                    expected_plan_digest=PLAN_DIGEST,
                    now=NOW,
                )

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            trusted_cleanup_digest = hashlib.sha256(
                fixture.cleanup_path.read_bytes()
            ).hexdigest()
            replacement = cleanup_attestation()
            replacement["host_identity_digest"] = "a" * 64
            refresh_cleanup_digest(replacement)
            fixture.write_cleanup(replacement)
            with self.assertRaisesRegex(finalizer.FinalizationError, "trusted digest"):
                finalizer.finalize_evidence(
                    fixture.bundle_path,
                    fixture.checksum_path,
                    fixture.cleanup_path,
                    fixture.output,
                    expected_bundle_sha256=hashlib.sha256(
                        fixture.bundle_path.read_bytes()
                    ).hexdigest(),
                    expected_cleanup_attestation_sha256=trusted_cleanup_digest,
                    expected_host_identity_digest=HOST_IDENTITY_DIGEST,
                    expected_runner_registration_id=RUNNER_REGISTRATION_ID,
                    expected_runner_group_id=RUNNER_GROUP_ID,
                    expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
                    expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
                    expected_source_cleanup_certificate_sha256=SOURCE_CLEANUP_DIGEST,
                    expected_repository_sha=SHA,
                    expected_run_id=RUN_ID,
                    expected_run_attempt=RUN_ATTEMPT,
                    expected_plan_digest=PLAN_DIGEST,
                    now=NOW,
                )

    def test_runner_registration_id_requires_independent_exact_binding(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            cleanup = cleanup_attestation()
            cleanup["runner_registration_id"] = "987654322"
            refresh_cleanup_digest(cleanup)
            fixture.write_cleanup(cleanup)
            with self.assertRaisesRegex(
                finalizer.FinalizationError, "runner_registration_id"
            ):
                fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            with self.assertRaisesRegex(
                finalizer.FinalizationError, "registration ID"
            ):
                finalizer.finalize_evidence(
                    fixture.bundle_path,
                    fixture.checksum_path,
                    fixture.cleanup_path,
                    fixture.output,
                    expected_bundle_sha256=hashlib.sha256(
                        fixture.bundle_path.read_bytes()
                    ).hexdigest(),
                    expected_cleanup_attestation_sha256=hashlib.sha256(
                        fixture.cleanup_path.read_bytes()
                    ).hexdigest(),
                    expected_host_identity_digest=HOST_IDENTITY_DIGEST,
                    expected_runner_registration_id="01",
                    expected_runner_group_id=RUNNER_GROUP_ID,
                    expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
                    expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
                    expected_source_cleanup_certificate_sha256=(
                        SOURCE_CLEANUP_DIGEST
                    ),
                    expected_repository_sha=SHA,
                    expected_run_id=RUN_ID,
                    expected_run_attempt=RUN_ATTEMPT,
                    expected_plan_digest=PLAN_DIGEST,
                    now=NOW,
                )

    def test_group_enrollment_and_source_anchors_require_exact_binding(self) -> None:
        cases = (
            ("runner_group_id", "9999", "runner_group_id"),
            ("enrollment_receipt_sha256", "a" * 64, "enrollment_receipt_sha256"),
            (
                "source_cleanup_certificate_anchor",
                "b" * 64,
                "source_cleanup_certificate_anchor",
            ),
        )
        for field, replacement, message in cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                cleanup = cleanup_attestation()
                cleanup[field] = replacement
                refresh_cleanup_digest(cleanup)
                fixture.write_cleanup(cleanup)
                with self.assertRaisesRegex(finalizer.FinalizationError, message):
                    fixture.finalize()

    def test_each_lane_result_timestamp_must_equal_its_completion(self) -> None:
        for lane in ("ubuntu_raw_result", "agi_raw_result"):
            with self.subTest(lane=lane), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                payload = bundle()
                payload["inputs"][lane]["result"]["timestamp"] = (
                    "2026-12-11T08:05:30Z"
                )
                fixture.write_bundle(payload)
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "completion timestamp"
                ):
                    fixture.finalize()

    def test_cli_emits_only_a_minimal_canonical_receipt(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            stdout = io.StringIO()
            stderr = io.StringIO()
            arguments = [
                "--bundle",
                str(fixture.bundle_path),
                "--bundle-sha256",
                str(fixture.checksum_path),
                "--cleanup-attestation",
                str(fixture.cleanup_path),
                "--output-directory",
                str(fixture.output),
                "--expected-bundle-sha256",
                hashlib.sha256(fixture.bundle_path.read_bytes()).hexdigest(),
                "--expected-cleanup-attestation-sha256",
                hashlib.sha256(fixture.cleanup_path.read_bytes()).hexdigest(),
                "--expected-host-identity-sha256",
                HOST_IDENTITY_DIGEST,
                "--expected-runner-registration-id",
                RUNNER_REGISTRATION_ID,
                "--expected-runner-group-id",
                RUNNER_GROUP_ID,
                "--expected-enrollment-receipt-sha256",
                ENROLLMENT_RECEIPT_DIGEST,
                "--expected-source-cleanup-certificate-anchor",
                SOURCE_CLEANUP_ANCHOR,
                "--expected-source-cleanup-certificate-sha256",
                SOURCE_CLEANUP_DIGEST,
                "--expected-repository-sha",
                SHA,
                "--expected-run-id",
                RUN_ID,
                "--expected-run-attempt",
                RUN_ATTEMPT,
                "--expected-plan-sha256",
                PLAN_DIGEST,
            ]
            with mock.patch.object(finalizer, "_utc_now", return_value=NOW), redirect_stdout(
                stdout
            ), redirect_stderr(stderr):
                self.assertEqual(0, finalizer.main(arguments))
            self.assertEqual("", stderr.getvalue())
            receipt = json.loads(stdout.getvalue())
            self.assertEqual(
                {"schema", "version", "classification", "output_sha256"}, set(receipt)
            )
            self.assertEqual(stdout.getvalue(), finalizer._canonical_json(receipt) + "\n")

    def test_duplicate_keys_are_rejected_in_both_json_inputs(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = canonical_bytes(bundle())
            duplicate_bundle = payload.replace(
                b'{"evidence_window"',
                b'{"schema":"duplicate","evidence_window"',
                1,
            )
            fixture.write_bundle({}, raw=duplicate_bundle)
            with self.assertRaisesRegex(finalizer.FinalizationError, "duplicate key"):
                fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = canonical_bytes(cleanup_attestation())
            duplicate_cleanup = payload.replace(
                b'{"attested_at"', b'{"schema":"duplicate","attested_at"', 1
            )
            fixture.write_cleanup({}, raw=duplicate_cleanup)
            with self.assertRaisesRegex(finalizer.FinalizationError, "duplicate key"):
                fixture.finalize()

    def test_checksum_mismatch_noncanonical_and_path_tricks_are_rejected(self) -> None:
        cases = (
            f"{'0' * 64}  agi-comparison-input-bundle.json\n",
            f"{hashlib.sha256(canonical_bytes(bundle())).hexdigest()} *agi-comparison-input-bundle.json\n",
            f"{hashlib.sha256(canonical_bytes(bundle())).hexdigest()}  ../agi-comparison-input-bundle.json\n",
            f"{hashlib.sha256(canonical_bytes(bundle())).hexdigest()}  other.json\n",
            f"{hashlib.sha256(canonical_bytes(bundle())).hexdigest()}  agi-comparison-input-bundle.json\nextra\n",
        )
        for sidecar in cases:
            with self.subTest(sidecar=sidecar), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                fixture.checksum_path.write_text(sidecar, encoding="ascii")
                with self.assertRaises(finalizer.FinalizationError):
                    fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            alternate = fixture.root / "alternate.sha256"
            alternate.write_bytes(fixture.checksum_path.read_bytes())
            with self.assertRaisesRegex(finalizer.FinalizationError, "exact sidecar"):
                finalizer.finalize_evidence(
                    fixture.bundle_path,
                    alternate,
                    fixture.cleanup_path,
                    fixture.output,
                    expected_bundle_sha256=hashlib.sha256(
                        fixture.bundle_path.read_bytes()
                    ).hexdigest(),
                    expected_cleanup_attestation_sha256=hashlib.sha256(
                        fixture.cleanup_path.read_bytes()
                    ).hexdigest(),
                    expected_host_identity_digest=HOST_IDENTITY_DIGEST,
                    expected_runner_registration_id=RUNNER_REGISTRATION_ID,
                    expected_runner_group_id=RUNNER_GROUP_ID,
                    expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
                    expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
                    expected_source_cleanup_certificate_sha256=SOURCE_CLEANUP_DIGEST,
                    expected_repository_sha=SHA,
                    expected_run_id=RUN_ID,
                    expected_run_attempt=RUN_ATTEMPT,
                    expected_plan_digest=PLAN_DIGEST,
                    now=NOW,
                )

    def test_utf8_size_depth_and_node_bounds_are_enforced(self) -> None:
        deep: object = 0
        for _ in range(35):
            deep = [deep]
        cases = (
            b"\xff\n",
            b"x" * (finalizer.MAX_BUNDLE_BYTES + 1),
            json.dumps(deep, separators=(",", ":")).encode("ascii") + b"\n",
            ("[" + ",".join("0" for _ in range(20_001)) + "]\n").encode("ascii"),
        )
        for raw in cases:
            with self.subTest(size=len(raw)), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                fixture.write_bundle({}, raw=raw)
                with self.assertRaises(finalizer.FinalizationError):
                    fixture.finalize()

    def test_noncanonical_bundle_bytes_are_rejected_even_with_matching_checksum(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            raw = json.dumps(bundle(), sort_keys=True, indent=2).encode("ascii") + b"\n"
            fixture.write_bundle({}, raw=raw)
            with self.assertRaisesRegex(finalizer.FinalizationError, "canonical JSON"):
                fixture.finalize()

    def test_bundle_and_cleanup_schemas_are_closed(self) -> None:
        for target, mutation in (
            ("bundle", lambda value: value.__setitem__("extra", True)),
            ("bundle", lambda value: value["plan"].pop("runner_name")),
            ("bundle", lambda value: value["plan"].pop("plan_sha256")),
            ("cleanup", lambda value: value.__setitem__("extra", True)),
            ("cleanup", lambda value: value["evidence"].pop("accounts_absent")),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                if target == "bundle":
                    payload = bundle()
                    mutation(payload)
                    fixture.write_bundle(payload)
                else:
                    payload = cleanup_attestation()
                    mutation(payload)
                    refresh_cleanup_digest(payload)
                    fixture.write_cleanup(payload)
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "missing or unexpected keys"
                ):
                    fixture.finalize()

    def test_workflow_bundle_requires_the_exact_derived_runner_name(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = bundle()
            payload["plan"]["runner_name"] = "agi-libkrun-v1-" + "a" * 48
            fixture.write_bundle(payload)
            with self.assertRaisesRegex(
                finalizer.FinalizationError, "bundle runner name"
            ):
                fixture.finalize()

    def test_replay_mismatched_run_and_swapped_jobs_fail_closed(self) -> None:
        mutations = (
            ("run_id", "1"),
            ("run_attempt", "9"),
            ("job_name", "agi-libkrun"),
            ("runner_name", "agi-libkrun-v1-" + "a" * 48),
            (
                "runner_label",
                f"agi-libkrun-{'a' * 40}-r{RUN_ID}-a{RUN_ATTEMPT}",
            ),
            ("repository_sha", "a" * 40),
            ("repository", "ArmDeveloperEcosystem/other"),
            ("git_ref", "refs/heads/agi/runner-pilot"),
            ("event_name", "pull_request"),
            (
                "workflow_ref",
                "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/"
                ".github/workflows/agi-cohort-dispatch.yml@refs/heads/develop",
            ),
        )
        for field, value in mutations:
            with self.subTest(field=field), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                cleanup = cleanup_attestation()
                cleanup[field] = value
                refresh_cleanup_digest(cleanup)
                fixture.write_cleanup(cleanup)
                with self.assertRaises(finalizer.FinalizationError):
                    fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = bundle()
            payload["plan"]["ubuntu_job_name"] = "agi-libkrun"
            payload["plan"]["agi_job_name"] = "ubuntu-libkrun"
            fixture.write_bundle(payload)
            with self.assertRaisesRegex(finalizer.FinalizationError, "job identities"):
                fixture.finalize()

    def test_stale_future_and_pre_run_cleanup_timestamps_are_rejected(self) -> None:
        cases = (
            ("attested_at", "2026-12-10T08:06:59Z"),
            ("attested_at", "2026-12-11T08:16:00Z"),
            ("cleanup_completed_at", "2026-12-11T08:05:59Z"),
            ("cleanup_completed_at", "2026-12-11T08:08:00Z", "attested_at", "2026-12-11T08:07:00Z"),
        )
        for values in cases:
            with self.subTest(values=values), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                cleanup = cleanup_attestation()
                for index in range(0, len(values), 2):
                    cleanup[values[index]] = values[index + 1]
                refresh_cleanup_digest(cleanup)
                fixture.write_cleanup(cleanup)
                with self.assertRaises(finalizer.FinalizationError):
                    fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            replay_time = datetime(2026, 12, 13, 8, 10, tzinfo=timezone.utc)
            with self.assertRaisesRegex(finalizer.FinalizationError, "stale"):
                finalizer.finalize_evidence(
                    fixture.bundle_path,
                    fixture.checksum_path,
                    fixture.cleanup_path,
                    fixture.output,
                    expected_bundle_sha256=hashlib.sha256(
                        fixture.bundle_path.read_bytes()
                    ).hexdigest(),
                    expected_cleanup_attestation_sha256=hashlib.sha256(
                        fixture.cleanup_path.read_bytes()
                    ).hexdigest(),
                    expected_host_identity_digest=HOST_IDENTITY_DIGEST,
                    expected_runner_registration_id=RUNNER_REGISTRATION_ID,
                    expected_runner_group_id=RUNNER_GROUP_ID,
                    expected_enrollment_receipt_sha256=ENROLLMENT_RECEIPT_DIGEST,
                    expected_source_cleanup_certificate_anchor=SOURCE_CLEANUP_ANCHOR,
                    expected_source_cleanup_certificate_sha256=SOURCE_CLEANUP_DIGEST,
                    expected_repository_sha=SHA,
                    expected_run_id=RUN_ID,
                    expected_run_attempt=RUN_ATTEMPT,
                    expected_plan_digest=PLAN_DIGEST,
                    now=replay_time,
                )

    def test_every_cleanup_digest_binding_is_enforced(self) -> None:
        fields = ("plan_digest", "manifest_digest", "workflow_digest", "test_scope_digest")
        for field in fields:
            with self.subTest(field=field), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                cleanup = cleanup_attestation()
                cleanup[field] = "f" * 64
                refresh_cleanup_digest(cleanup)
                fixture.write_cleanup(cleanup)
                with self.assertRaisesRegex(finalizer.FinalizationError, field):
                    fixture.finalize()

    def test_cleanup_internal_evidence_digest_is_verified(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            cleanup = cleanup_attestation()
            cleanup["job_uid"] = "1005"
            fixture.write_cleanup(cleanup)
            with self.assertRaisesRegex(finalizer.FinalizationError, "evidence digest"):
                fixture.finalize()

    def test_cleanup_host_and_source_certificate_are_independently_anchored(self) -> None:
        for field in (
            "host_identity_digest",
            "source_cleanup_certificate_sha256",
        ):
            with self.subTest(field=field), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                cleanup = cleanup_attestation()
                cleanup[field] = "a" * 64
                refresh_cleanup_digest(cleanup)
                fixture.write_cleanup(cleanup)
                with self.assertRaisesRegex(
                    finalizer.FinalizationError,
                    "trusted host|trusted certificate",
                ):
                    fixture.finalize()

    def test_exact_approved_os_delta_reason_reaches_comparator(self) -> None:
        reason = finalizer.APPROVED_OS_DELTA_REASON
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = bundle()
            agi_result = payload["inputs"]["agi_raw_result"]["result"]
            agi_result["test_statuses"]["test6"] = "skipped"
            agi_result["tests_passed"] = 5
            agi_result["tests_skipped"] = 1
            agi_result["regression_status"] = "deferred"
            agi_result["regression_decision"] = "runtime_validation_not_automated"
            host = payload["inputs"]["agi_host_facts"]["facts"]
            host["expected_os_delta"] = {"status": "approved", "reason": reason}
            fixture.write_bundle(payload)
            receipt = fixture.finalize()
            self.assertEqual("expected_os_delta", receipt["classification"])
            evidence = json.loads(
                (fixture.output / "agi-sidecar-evidence.json").read_text(encoding="ascii")
            )
            self.assertEqual(
                {"status": "approved", "reason": reason},
                evidence["attestation"]["expected_os_delta"],
            )

    def test_host_cannot_self_approve_a_different_os_delta(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = bundle()
            payload["inputs"]["agi_host_facts"]["facts"]["expected_os_delta"] = {
                "status": "approved",
                "reason": "The AGI host approved its own different OS policy.",
            }
            fixture.write_bundle(payload)
            with self.assertRaisesRegex(
                finalizer.FinalizationError,
                "independently approved OS delta",
            ):
                fixture.finalize()

    def test_bundle_cannot_replace_the_reviewed_os_delta_policy(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            payload = bundle()
            payload["plan"]["expected_os_delta_reason"] = (
                "A caller-selected policy must not replace the reviewed one."
            )
            payload["inputs"]["agi_host_facts"]["facts"]["expected_os_delta"][
                "reason"
            ] = payload["plan"]["expected_os_delta_reason"]
            fixture.write_bundle(payload)
            with self.assertRaisesRegex(
                finalizer.FinalizationError,
                "unsupported OS-delta policy",
            ):
                fixture.finalize()

    def test_input_symlinks_and_output_path_symlinks_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_bundle = fixture.root / "real-bundle.json"
            real_bundle.write_bytes(fixture.bundle_path.read_bytes())
            fixture.bundle_path.unlink()
            fixture.bundle_path.symlink_to(real_bundle)
            with self.assertRaisesRegex(finalizer.FinalizationError, "non-symlink"):
                fixture.finalize()

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_output = fixture.root / "real-output"
            real_output.mkdir(mode=0o700)
            fixture.output.symlink_to(real_output, target_is_directory=True)
            with self.assertRaisesRegex(finalizer.FinalizationError, "already exists"):
                fixture.finalize()
            self.assertTrue(fixture.output.is_symlink())

    def test_output_symlink_ancestry_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_parent = fixture.root / "real-parent"
            real_parent.mkdir(mode=0o700)
            linked_parent = fixture.root / "linked-parent"
            linked_parent.symlink_to(real_parent, target_is_directory=True)
            with self.assertRaisesRegex(finalizer.FinalizationError, "symlinks"):
                fixture.finalize(linked_parent / "output")
            self.assertFalse((real_parent / "output").exists())

    def test_output_parent_requires_caller_ownership_and_exact_mode_0700(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            os.chmod(fixture.root, 0o750)
            with self.assertRaisesRegex(finalizer.FinalizationError, "mode 0700"):
                fixture.finalize()
            self.assert_no_partial_publication(fixture)

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            with mock.patch.object(
                finalizer.os,
                "geteuid",
                return_value=os.geteuid() + 1,
            ):
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "owned by the caller"
                ):
                    fixture.finalize()
            self.assert_no_partial_publication(fixture)

    def test_same_size_input_mutation_during_read_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            before = fixture.bundle_path.stat()
            replacement = bundle()
            replacement["inputs"]["agi_raw_result"]["result"]["duration_seconds"] += 1
            rewritten = canonical_bytes(replacement)
            self.assertEqual(before.st_size, len(rewritten))
            real_fstat, real_lstat = os.fstat, os.lstat
            original_read = finalizer.os.read
            mutated = False

            # Keep the bundle's metadata fixed, but leave the other inputs alone.
            def same_tick_stat(target: int | Path) -> os.stat_result:
                current = real_fstat(target) if isinstance(target, int) else real_lstat(target)
                return before if os.path.samestat(before, current) else current

            def racing_read(descriptor: int, count: int) -> bytes:
                nonlocal mutated
                chunk = original_read(descriptor, count)
                if chunk and not mutated:
                    with fixture.bundle_path.open("r+b") as stream:
                        stream.write(rewritten)
                    mutated = True
                return chunk

            with (
                mock.patch.object(finalizer.os, "fstat", same_tick_stat),
                mock.patch.object(finalizer.os, "lstat", same_tick_stat),
                mock.patch.object(finalizer.os, "read", side_effect=racing_read),
            ):
                with self.assertRaisesRegex(finalizer.FinalizationError, "changed"):
                    fixture.finalize()
            self.assertEqual(rewritten, fixture.bundle_path.read_bytes())
            self.assert_no_partial_publication(fixture)

    def test_existing_output_directory_collision_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            fixture.output.mkdir(mode=0o700)
            sentinel = fixture.output / "sentinel"
            sentinel.write_text("keep", encoding="ascii")
            with self.assertRaisesRegex(finalizer.FinalizationError, "already exists"):
                fixture.finalize()
            self.assertEqual("keep", sentinel.read_text(encoding="ascii"))
            self.assertEqual({"sentinel"}, {path.name for path in fixture.output.iterdir()})

    def test_raced_output_directory_collision_is_preserved(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_rename = finalizer._rename_directory_noreplace

            def racing_rename(
                parent_descriptor: int,
                source: str,
                destination: str,
            ) -> None:
                fixture.output.mkdir(mode=0o700)
                (fixture.output / "sentinel").write_text("keep", encoding="ascii")
                real_rename(parent_descriptor, source, destination)

            with mock.patch.object(
                finalizer,
                "_rename_directory_noreplace",
                side_effect=racing_rename,
            ):
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "already exists"
                ):
                    fixture.finalize()
            self.assertEqual(
                "keep",
                (fixture.output / "sentinel").read_text(encoding="ascii"),
            )
            self.assertEqual(
                [],
                [
                    path.name
                    for path in fixture.root.iterdir()
                    if path.name.startswith(".agi-finalize-")
                ],
            )

    def test_manifest_is_staged_last(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            observed: list[str] = []
            fsync_labels: list[str] = []
            real_write = finalizer._write_staged_file
            real_fsync = finalizer._fsync_descriptor

            def recording_write(
                descriptor: int,
                name: str,
                content: bytes,
            ) -> None:
                self.assertFalse(os.path.lexists(fixture.output))
                observed.append(name)
                real_write(descriptor, name, content)

            def recording_fsync(descriptor: int, label: str) -> None:
                fsync_labels.append(label)
                real_fsync(descriptor, label)

            with mock.patch.object(
                finalizer,
                "_write_staged_file",
                side_effect=recording_write,
            ), mock.patch.object(
                finalizer,
                "_fsync_descriptor",
                side_effect=recording_fsync,
            ):
                fixture.finalize()
            self.assertEqual(
                [
                    "agi-sidecar-evidence.json",
                    "agi-comparison.json",
                    "agi-finalization-manifest.json",
                ],
                observed,
            )
            self.assertEqual(
                [
                    "staged output agi-sidecar-evidence.json",
                    "staged output agi-comparison.json",
                    "staged output agi-finalization-manifest.json",
                    "staging directory",
                    "output parent",
                ],
                fsync_labels,
            )

    def test_pre_rename_failures_leave_no_partial_final_directory(self) -> None:
        for failing_name in (
            "agi-sidecar-evidence.json",
            "agi-comparison.json",
            "agi-finalization-manifest.json",
        ):
            with self.subTest(failing_name=failing_name), tempfile.TemporaryDirectory(
                dir=Path.cwd()
            ) as directory:
                fixture = self.fixture(directory)
                real_write = finalizer._write_staged_file

                def failing_write(
                    descriptor: int,
                    name: str,
                    content: bytes,
                ) -> None:
                    if name == failing_name:
                        raise finalizer.FinalizationError("injected staged write failure")
                    real_write(descriptor, name, content)

                with mock.patch.object(
                    finalizer,
                    "_write_staged_file",
                    side_effect=failing_write,
                ):
                    with self.assertRaisesRegex(
                        finalizer.FinalizationError, "injected staged write failure"
                    ):
                        fixture.finalize()
                self.assert_no_partial_publication(fixture)

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_fsync = finalizer._fsync_descriptor

            def failing_fsync(descriptor: int, label: str) -> None:
                if label == "staging directory":
                    raise finalizer.FinalizationError("injected staging fsync failure")
                real_fsync(descriptor, label)

            with mock.patch.object(
                finalizer,
                "_fsync_descriptor",
                side_effect=failing_fsync,
            ):
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "injected staging fsync failure"
                ):
                    fixture.finalize()
            self.assert_no_partial_publication(fixture)

        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            with mock.patch.object(
                finalizer,
                "_rename_directory_noreplace",
                side_effect=finalizer.FinalizationError("injected rename failure"),
            ):
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "injected rename failure"
                ):
                    fixture.finalize()
            self.assert_no_partial_publication(fixture)

    def test_parent_fsync_failure_leaves_only_complete_final_directory(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            real_fsync = finalizer._fsync_descriptor

            def failing_fsync(descriptor: int, label: str) -> None:
                if label == "output parent":
                    raise finalizer.FinalizationError("injected parent fsync failure")
                real_fsync(descriptor, label)

            with mock.patch.object(
                finalizer,
                "_fsync_descriptor",
                side_effect=failing_fsync,
            ):
                with self.assertRaisesRegex(
                    finalizer.FinalizationError, "injected parent fsync failure"
                ):
                    fixture.finalize()
            self.assertEqual(
                {
                    "agi-sidecar-evidence.json",
                    "agi-comparison.json",
                    "agi-finalization-manifest.json",
                },
                {path.name for path in fixture.output.iterdir()},
            )
            for path in fixture.output.iterdir():
                json.loads(path.read_text(encoding="ascii"))
            self.assertEqual(
                [],
                [
                    path.name
                    for path in fixture.root.iterdir()
                    if path.name.startswith(".agi-finalize-")
                ],
            )

    def test_concurrent_writers_produce_one_complete_transaction_without_clobbering(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            barrier = threading.Barrier(2)

            def run() -> object:
                barrier.wait()
                try:
                    return fixture.finalize()
                except finalizer.FinalizationError as error:
                    return error

            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(lambda _: run(), range(2)))
            self.assertEqual(1, sum(isinstance(value, dict) for value in results))
            self.assertEqual(1, sum(isinstance(value, finalizer.FinalizationError) for value in results))
            self.assertEqual(
                {
                    "agi-sidecar-evidence.json",
                    "agi-comparison.json",
                    "agi-finalization-manifest.json",
                },
                {path.name for path in fixture.output.iterdir()},
            )
            for path in fixture.output.iterdir():
                json.loads(path.read_text(encoding="ascii"))

    def test_failed_cli_is_generic_and_creates_no_output(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory:
            fixture = self.fixture(directory)
            cleanup = cleanup_attestation()
            cleanup["run_id"] = "1"
            refresh_cleanup_digest(cleanup)
            fixture.write_cleanup(cleanup)
            stdout = io.StringIO()
            stderr = io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = finalizer.main(
                    [
                        "--bundle",
                        str(fixture.bundle_path),
                        "--bundle-sha256",
                        str(fixture.checksum_path),
                        "--cleanup-attestation",
                        str(fixture.cleanup_path),
                        "--output-directory",
                        str(fixture.output),
                        "--expected-bundle-sha256",
                        hashlib.sha256(fixture.bundle_path.read_bytes()).hexdigest(),
                        "--expected-cleanup-attestation-sha256",
                        hashlib.sha256(fixture.cleanup_path.read_bytes()).hexdigest(),
                        "--expected-host-identity-sha256",
                        HOST_IDENTITY_DIGEST,
                        "--expected-runner-registration-id",
                        RUNNER_REGISTRATION_ID,
                        "--expected-runner-group-id",
                        RUNNER_GROUP_ID,
                        "--expected-enrollment-receipt-sha256",
                        ENROLLMENT_RECEIPT_DIGEST,
                        "--expected-source-cleanup-certificate-anchor",
                        SOURCE_CLEANUP_ANCHOR,
                        "--expected-source-cleanup-certificate-sha256",
                        SOURCE_CLEANUP_DIGEST,
                        "--expected-repository-sha",
                        SHA,
                        "--expected-run-id",
                        RUN_ID,
                        "--expected-run-attempt",
                        RUN_ATTEMPT,
                        "--expected-plan-sha256",
                        PLAN_DIGEST,
                    ]
                )
            self.assertEqual(2, status)
            self.assertEqual("", stdout.getvalue())
            self.assertEqual(
                {
                    "schema": finalizer.SCHEMA,
                    "version": finalizer.VERSION,
                    "error": {"code": "finalization_failed"},
                },
                json.loads(stderr.getvalue()),
            )
            self.assert_no_partial_publication(fixture)


if __name__ == "__main__":
    unittest.main()
