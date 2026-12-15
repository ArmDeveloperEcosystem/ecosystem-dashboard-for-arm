from __future__ import annotations

import copy
import hashlib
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


SCRIPT = Path(__file__).resolve().parents[1] / "agi_compare_results.py"
SPEC = importlib.util.spec_from_file_location("agi_compare_results", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
comparator = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = comparator
SPEC.loader.exec_module(comparator)

SHA = "8bd9c3420398b8f133c13fdab6831411b49663e1"
UBUNTU_WORKFLOW_DIGEST = "1" * 64
AGI_WORKFLOW_DIGEST = "5" * 64
TEST_SCOPE_DIGEST = "2" * 64
MANIFEST_DIGEST = "3" * 64
CLEANUP_DIGEST = "4" * 64
UBUNTU_RUN_ID = "48668779268"
UBUNTU_RUN_ATTEMPT = "1"
UBUNTU_JOB_NAME = "ubuntu-test-libkrun"
AGI_RUN_ID = "48668779269"
AGI_RUN_ATTEMPT = "2"
AGI_JOB_NAME = "agi-test-libkrun"
RUNNER_NAME = "agi-libkrun-v1-66af5c963a5271f3cff523aa785bc8bbc83e9c2d007eee7f"
RUNNER_LABEL = f"agi-libkrun-{SHA}-r{AGI_RUN_ID}-a{AGI_RUN_ATTEMPT}"
UBUNTU_TIMESTAMP = "2026-12-11T08:05:00Z"
AGI_TIMESTAMP = "2026-12-11T08:06:00Z"
EVIDENCE_NOT_BEFORE = "2026-12-11T08:00:00Z"
EVIDENCE_NOT_AFTER = "2026-12-11T08:10:00Z"
APPROVED_DELTA_REASON = (
    "Ubuntu 26.04 intentionally selects a different reviewed runtime path."
)
TRUSTED_EXPECTATIONS = {
    "expected_repository_sha": SHA,
    "expected_ubuntu_workflow_digest": UBUNTU_WORKFLOW_DIGEST,
    "expected_agi_workflow_digest": AGI_WORKFLOW_DIGEST,
    "expected_test_scope_digest": TEST_SCOPE_DIGEST,
    "expected_cohort_manifest_digest": MANIFEST_DIGEST,
    "expected_runner_name": RUNNER_NAME,
    "expected_runner_label": RUNNER_LABEL,
    "expected_ubuntu_run_id": UBUNTU_RUN_ID,
    "expected_ubuntu_run_attempt": UBUNTU_RUN_ATTEMPT,
    "expected_ubuntu_job_name": UBUNTU_JOB_NAME,
    "expected_agi_run_id": AGI_RUN_ID,
    "expected_agi_run_attempt": AGI_RUN_ATTEMPT,
    "expected_agi_job_name": AGI_JOB_NAME,
    "evidence_not_before": EVIDENCE_NOT_BEFORE,
    "evidence_not_after": EVIDENCE_NOT_AFTER,
    "expected_cleanup_certificate_sha256": CLEANUP_DIGEST,
    "approved_os_delta_reasons": (APPROVED_DELTA_REASON,),
}


def package_result(
    *,
    decision: str = "next_install_validated",
    test6: str = "passed",
    failed_test: int | None = None,
    run_id: str = UBUNTU_RUN_ID,
    run_attempt: str = UBUNTU_RUN_ATTEMPT,
    job_name: str = UBUNTU_JOB_NAME,
    timestamp: str = UBUNTU_TIMESTAMP,
    workflow_digest: str = UBUNTU_WORKFLOW_DIGEST,
) -> dict[str, object]:
    statuses = {f"test{ordinal}": "passed" for ordinal in range(1, 7)}
    statuses["test6"] = test6
    if failed_test is not None:
        statuses[f"test{failed_test}"] = "failed"
        statuses["test6"] = "skipped"
        decision = "baseline_failed"
    values = list(statuses.values())
    core_failed = sum(statuses[f"test{ordinal}"] == "failed" for ordinal in range(1, 6))
    if core_failed:
        regression_status = "skipped"
        run_status = "failure"
    elif decision == "runtime_validation_not_automated":
        regression_status = "deferred"
        run_status = "success"
    elif test6 == "failed":
        regression_status = "failed"
        run_status = "failure"
    else:
        regression_status = "passed"
        run_status = "success"
    return {
        "contract_version": "2.0",
        "package_slug": "libkrun",
        "package_name": "libkrun",
        "package_version": "1.19.7",
        "run_status": run_status,
        "badge_status": "passing" if run_status == "success" else "failing",
        "core_failed": core_failed,
        "tests_passed": values.count("passed"),
        "tests_failed": values.count("failed"),
        "tests_skipped": values.count("skipped"),
        "duration_seconds": 117,
        "test_statuses": statuses,
        "regression_status": regression_status,
        "regression_decision": decision,
        "regression_result": "The bounded native Arm64 regression probe completed with evidence.",
        "regression_comparison": (
            "The candidate was compared with the exact reviewed baseline scope."
        ),
        "regression_current_version": "1.19.7",
        "regression_latest_version": "1.20.0",
        "regression_next_installed_version": "1.20.0",
        "run_id": run_id,
        "run_attempt": run_attempt,
        "job_name": job_name,
        "dashboard_link": "/linux/opensource_packages/libkrun",
        "timestamp": timestamp,
        "repository_sha": SHA,
        "workflow_digest": workflow_digest,
        "test_scope_digest": TEST_SCOPE_DIGEST,
    }


def ubuntu_input(result: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "schema": "arm-dashboard-package-comparison-result",
        "version": 1,
        "result": result or package_result(),
    }


def agi_input(
    result: dict[str, object] | None = None,
    *,
    infrastructure_status: str = "passed",
    delta_status: str = "none",
) -> dict[str, object]:
    agi_result = copy.deepcopy(result) if result is not None else package_result()
    agi_result["run_id"] = AGI_RUN_ID
    agi_result["run_attempt"] = AGI_RUN_ATTEMPT
    agi_result["job_name"] = AGI_JOB_NAME
    agi_result["timestamp"] = AGI_TIMESTAMP
    agi_result["workflow_digest"] = AGI_WORKFLOW_DIGEST
    return {
        "schema": "arm-dashboard-agi-sidecar-result",
        "version": 1,
        "result": agi_result,
        "attestation": {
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
            "cohort": {"id": "canary-001", "manifest_digest": MANIFEST_DIGEST},
            "cleanup": {"status": "verified", "certificate_digest": CLEANUP_DIGEST},
            "repository_sha": SHA,
            "workflow_digest": AGI_WORKFLOW_DIGEST,
            "test_scope_digest": TEST_SCOPE_DIGEST,
            "infrastructure_status": infrastructure_status,
            "expected_os_delta": {
                "status": delta_status,
                "reason": (
                    APPROVED_DELTA_REASON
                    if delta_status == "approved"
                    else ""
                ),
            },
            "publishable": False,
        },
    }


def bind_agi_runner(payload: dict[str, object]) -> None:
    result = payload["result"]
    payload["attestation"]["runner"] = {
        "name": comparator.derive_runner_name(
            comparator.TRUSTED_REPOSITORY,
            result["repository_sha"],
            result["run_id"],
            result["run_attempt"],
        ),
        "label": comparator.derive_runner_label(
            comparator.TRUSTED_REPOSITORY,
            result["repository_sha"],
            result["run_id"],
            result["run_attempt"],
        ),
        "ephemeral": True,
    }


def canonical_bytes(payload: object) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        + "\n"
    ).encode("ascii")


def expectations_for(sidecar: dict[str, object]) -> dict[str, object]:
    return {
        **TRUSTED_EXPECTATIONS,
        "expected_agi_evidence_sha256": hashlib.sha256(canonical_bytes(sidecar)).hexdigest(),
    }


def compare(
    ubuntu: dict[str, object], agi: dict[str, object]
) -> dict[str, object]:
    return comparator.compare_results(ubuntu, agi, **expectations_for(agi))


def cli_arguments(
    ubuntu_path: Path, agi_path: Path, output_path: Path, *,
    evidence_snapshot: bytes = json.dumps(agi_input()).encode("utf-8"),
) -> list[str]:
    return [
        str(ubuntu_path),
        str(agi_path),
        "--output",
        str(output_path),
        "--expected-repository-sha",
        SHA,
        "--expected-ubuntu-workflow-digest",
        UBUNTU_WORKFLOW_DIGEST,
        "--expected-agi-workflow-digest",
        AGI_WORKFLOW_DIGEST,
        "--expected-test-scope-digest",
        TEST_SCOPE_DIGEST,
        "--expected-cohort-manifest-digest",
        MANIFEST_DIGEST,
        "--expected-runner-name",
        RUNNER_NAME,
        "--expected-runner-label",
        RUNNER_LABEL,
        "--expected-ubuntu-run-id",
        UBUNTU_RUN_ID,
        "--expected-ubuntu-run-attempt",
        UBUNTU_RUN_ATTEMPT,
        "--expected-ubuntu-job-name",
        UBUNTU_JOB_NAME,
        "--expected-agi-run-id",
        AGI_RUN_ID,
        "--expected-agi-run-attempt",
        AGI_RUN_ATTEMPT,
        "--expected-agi-job-name",
        AGI_JOB_NAME,
        "--evidence-not-before",
        EVIDENCE_NOT_BEFORE,
        "--evidence-not-after",
        EVIDENCE_NOT_AFTER,
        "--expected-cleanup-certificate-sha256",
        CLEANUP_DIGEST,
        "--expected-agi-evidence-sha256",
        hashlib.sha256(evidence_snapshot).hexdigest(),
        "--approved-os-delta-reason",
        APPROVED_DELTA_REASON,
    ]


class AgiCompareResultsTests(unittest.TestCase):
    def test_strict_success_parity(self) -> None:
        result = compare(ubuntu_input(), agi_input())
        self.assertEqual(
            {
                "schema",
                "version",
                "publishable",
                "classification",
                "identity",
                "binding",
                "reasons",
            },
            set(result),
        )
        self.assertEqual("parity", result["classification"])
        self.assertEqual([{"code": "strict_result_parity"}], result["reasons"])
        self.assertEqual(
            UBUNTU_WORKFLOW_DIGEST,
            result["identity"]["ubuntu"]["workflow_digest"],
        )
        self.assertEqual(
            AGI_WORKFLOW_DIGEST,
            result["identity"]["agi"]["workflow_digest"],
        )
        self.assertIs(False, result["publishable"])
        self.assertEqual(
            {
                "schema": "arm-dashboard-agi-comparison-binding",
                "version": 1,
                "repository_sha": SHA,
                "test_scope_digest": TEST_SCOPE_DIGEST,
                "cohort_manifest_digest": MANIFEST_DIGEST,
                "runner_name": RUNNER_NAME,
                "runner_label": RUNNER_LABEL,
                "ubuntu": {
                    "run_id": UBUNTU_RUN_ID,
                    "run_attempt": UBUNTU_RUN_ATTEMPT,
                    "job_name": UBUNTU_JOB_NAME,
                    "workflow_digest": UBUNTU_WORKFLOW_DIGEST,
                },
                "agi": {
                    "run_id": AGI_RUN_ID,
                    "run_attempt": AGI_RUN_ATTEMPT,
                    "job_name": AGI_JOB_NAME,
                    "workflow_digest": AGI_WORKFLOW_DIGEST,
                    "evidence_sha256": hashlib.sha256(canonical_bytes(agi_input())).hexdigest(),
                },
                "cleanup_certificate_sha256": CLEANUP_DIGEST,
                "evidence_window": {
                    "not_before": EVIDENCE_NOT_BEFORE,
                    "not_after": EVIDENCE_NOT_AFTER,
                },
            },
            result["binding"],
        )
        self.assertEqual(RUNNER_NAME, result["identity"]["agi"]["runner_name"])
        self.assertEqual(RUNNER_LABEL, result["identity"]["agi"]["runner_label"])

    def test_runner_name_and_label_have_independent_exact_derivations(self) -> None:
        self.assertEqual(
            RUNNER_NAME,
            comparator.derive_runner_name(
                comparator.TRUSTED_REPOSITORY,
                SHA,
                AGI_RUN_ID,
                AGI_RUN_ATTEMPT,
            ),
        )
        self.assertEqual(
            RUNNER_LABEL,
            comparator.derive_runner_label(
                comparator.TRUSTED_REPOSITORY,
                SHA,
                AGI_RUN_ID,
                AGI_RUN_ATTEMPT,
            ),
        )
        self.assertNotEqual(RUNNER_NAME, RUNNER_LABEL)
        self.assertEqual(63, len(RUNNER_NAME))
        for field, values in {
            "sha": ("a" * 40, AGI_RUN_ID, AGI_RUN_ATTEMPT),
            "run_id": (SHA, "1", AGI_RUN_ATTEMPT),
            "run_attempt": (SHA, AGI_RUN_ID, "1"),
        }.items():
            with self.subTest(field=field):
                changed_sha, changed_run_id, changed_attempt = values
                self.assertNotEqual(
                    RUNNER_NAME,
                    comparator.derive_runner_name(
                        comparator.TRUSTED_REPOSITORY,
                        changed_sha,
                        changed_run_id,
                        changed_attempt,
                    ),
                )
                self.assertNotEqual(
                    RUNNER_LABEL,
                    comparator.derive_runner_label(
                        comparator.TRUSTED_REPOSITORY,
                        changed_sha,
                        changed_run_id,
                        changed_attempt,
                    ),
                )
        with self.assertRaisesRegex(comparator.ComparisonError, "trusted boundary"):
            comparator.derive_runner_name(
                "ArmDeveloperEcosystem/other",
                SHA,
                AGI_RUN_ID,
                AGI_RUN_ATTEMPT,
            )

    def test_each_material_result_field_is_required_for_strict_parity(self) -> None:
        mutations = {
            "duration_seconds": 118,
            "regression_result": (
                "The bounded native Arm64 regression probe completed with "
                "different evidence."
            ),
            "regression_comparison": (
                "The candidate used a different reviewed baseline comparison."
            ),
        }
        for field, value in mutations.items():
            agi_result = package_result()
            agi_result[field] = value
            with self.subTest(field=field):
                result = compare(ubuntu_input(), agi_input(agi_result))
                self.assertEqual("incomparable", result["classification"])
                self.assertEqual(
                    [{"code": "result_outcomes_not_equivalent"}],
                    result["reasons"],
                )

    def test_matching_deferred_test6_is_parity_but_not_reported_as_passed(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        result = compare(
            ubuntu_input(copy.deepcopy(deferred)),
            agi_input(copy.deepcopy(deferred)),
        )
        self.assertEqual("parity", result["classification"])
        self.assertEqual(
            [
                {"code": "strict_result_parity"},
                {"code": "test6_not_claimed_passed"},
            ],
            result["reasons"],
        )

    def test_raw_skipped_regression_status_normalizes_to_deferred(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        deferred["regression_status"] = "skipped"
        validated = comparator.validate_ubuntu_input(ubuntu_input(deferred))
        self.assertEqual("deferred", validated["regression_status"])

    def test_agi_only_baseline_failure(self) -> None:
        failed = package_result(failed_test=3)
        result = compare(ubuntu_input(), agi_input(failed))
        self.assertEqual("agi_only_failure", result["classification"])
        self.assertEqual([{"code": "agi_baseline_failure"}], result["reasons"])

    def test_agi_only_regression_failure(self) -> None:
        failed = package_result(decision="next_runtime_failed", test6="failed")
        result = compare(ubuntu_input(), agi_input(failed))
        self.assertEqual("agi_only_failure", result["classification"])
        self.assertEqual([{"code": "agi_regression_failure"}], result["reasons"])

    def test_approved_os_delta_does_not_mask_baseline_failure(self) -> None:
        failed = package_result(failed_test=2)
        result = compare(
            ubuntu_input(), agi_input(failed, delta_status="approved")
        )
        self.assertEqual("agi_only_failure", result["classification"])
        self.assertEqual([{"code": "agi_baseline_failure"}], result["reasons"])

    def test_approved_os_delta_does_not_mask_test6_failure(self) -> None:
        failed = package_result(decision="next_runtime_failed", test6="failed")
        result = compare(
            ubuntu_input(), agi_input(failed, delta_status="approved")
        )
        self.assertEqual("agi_only_failure", result["classification"])
        self.assertEqual([{"code": "agi_regression_failure"}], result["reasons"])

    def test_approved_os_delta_requires_non_failing_mismatch(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        result = compare(
            ubuntu_input(), agi_input(deferred, delta_status="approved")
        )
        self.assertEqual("expected_os_delta", result["classification"])
        self.assertEqual(
            [{"code": "approved_non_failing_ubuntu_26_04_delta"}],
            result["reasons"],
        )

    def test_infrastructure_limited_precedes_package_comparison(self) -> None:
        failed = package_result(failed_test=1)
        result = compare(
            ubuntu_input(), agi_input(failed, infrastructure_status="limited")
        )
        self.assertEqual("infrastructure_limited", result["classification"])
        self.assertEqual(
            [{"code": "agi_infrastructure_limited"}], result["reasons"]
        )

    def test_identity_mismatches_are_incomparable_and_deterministic(self) -> None:
        agi_result = package_result()
        agi_result["package_version"] = "1.19.8"
        agi_result["regression_current_version"] = "1.19.8"
        result = compare(ubuntu_input(), agi_input(agi_result))
        self.assertEqual("incomparable", result["classification"])
        self.assertEqual(
            [{"code": "package_version_mismatch"}],
            result["reasons"],
        )

    def test_matching_but_wrong_result_identities_fail_trusted_binding(self) -> None:
        ubuntu_result = package_result()
        agi_result = package_result()
        for result in (ubuntu_result, agi_result):
            result["repository_sha"] = "a" * 40
            result["workflow_digest"] = "b" * 64
            result["test_scope_digest"] = "c" * 64
        sidecar = agi_input(agi_result)
        sidecar["attestation"]["repository_sha"] = "a" * 40
        sidecar["attestation"]["workflow_digest"] = "b" * 64
        sidecar["attestation"]["test_scope_digest"] = "c" * 64
        bind_agi_runner(sidecar)
        with self.assertRaisesRegex(
            comparator.ComparisonError, "trusted expected value"
        ):
            compare(ubuntu_input(ubuntu_result), sidecar)

    def test_each_lane_requires_its_exact_trusted_workflow_digest(self) -> None:
        wrong_ubuntu = ubuntu_input()
        wrong_ubuntu["result"]["workflow_digest"] = "6" * 64
        with self.assertRaisesRegex(
            comparator.ComparisonError, "Ubuntu workflow_digest does not match"
        ):
            compare(wrong_ubuntu, agi_input())

        wrong_agi = agi_input()
        wrong_agi["result"]["workflow_digest"] = "7" * 64
        wrong_agi["attestation"]["workflow_digest"] = "7" * 64
        with self.assertRaisesRegex(
            comparator.ComparisonError, "AGI workflow_digest does not match"
        ):
            compare(ubuntu_input(), wrong_agi)

    def test_agi_attestation_must_match_the_agi_result_workflow_digest(self) -> None:
        sidecar = agi_input()
        sidecar["attestation"]["workflow_digest"] = "8" * 64
        with self.assertRaisesRegex(
            comparator.ComparisonError,
            "AGI attestation workflow_digest does not match AGI result",
        ):
            compare(ubuntu_input(), sidecar)

    def test_wrong_cohort_manifest_digest_fails_trusted_binding(self) -> None:
        sidecar = agi_input()
        sidecar["attestation"]["cohort"]["manifest_digest"] = "a" * 64
        with self.assertRaisesRegex(
            comparator.ComparisonError, "cohort manifest digest"
        ):
            compare(ubuntu_input(), sidecar)

    def test_wrong_attested_result_identity_fails_trusted_binding(self) -> None:
        fields = {
            "repository_sha": "a" * 40,
            "workflow_digest": "b" * 64,
            "test_scope_digest": "c" * 64,
        }
        for field, value in fields.items():
            sidecar = agi_input()
            sidecar["attestation"][field] = value
            with self.subTest(field=field):
                with self.assertRaisesRegex(
                    comparator.ComparisonError,
                    f"AGI attestation {field} does not match",
                ):
                    compare(ubuntu_input(), sidecar)

    def test_wrong_exact_runner_fails_trusted_binding(self) -> None:
        mutations = {
            "name": "agi-libkrun-v1-" + "a" * 48,
            "label": f"agi-libkrun-{'a' * 40}-r{AGI_RUN_ID}-a{AGI_RUN_ATTEMPT}",
        }
        for field, value in mutations.items():
            sidecar = agi_input()
            sidecar["attestation"]["runner"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(
                comparator.ComparisonError, f"runner {field}"
            ):
                compare(ubuntu_input(), sidecar)

    def test_replayed_evidence_fails_against_current_trusted_expectations(self) -> None:
        ubuntu_result = package_result(run_id="40000000000")
        agi_result = package_result(run_id="40000000001")
        for result in (ubuntu_result, agi_result):
            result["repository_sha"] = "d" * 40
            result["workflow_digest"] = "e" * 64
            result["test_scope_digest"] = "f" * 64
        sidecar = agi_input(agi_result)
        sidecar["attestation"]["repository_sha"] = "d" * 40
        sidecar["attestation"]["workflow_digest"] = "e" * 64
        sidecar["attestation"]["test_scope_digest"] = "f" * 64
        sidecar["attestation"]["cohort"]["manifest_digest"] = "a" * 64
        bind_agi_runner(sidecar)
        with self.assertRaisesRegex(
            comparator.ComparisonError, "trusted expected value"
        ):
            compare(ubuntu_input(ubuntu_result), sidecar)

    def test_same_scope_replay_outside_trusted_window_is_rejected(self) -> None:
        replayed = ubuntu_input()
        replayed["result"]["timestamp"] = "2000-01-01T00:00:00Z"
        with self.assertRaisesRegex(
            comparator.ComparisonError, "outside the trusted evidence window"
        ):
            compare(replayed, agi_input())

    def test_future_evidence_outside_trusted_window_is_rejected(self) -> None:
        future = agi_input()
        future["result"]["timestamp"] = "2026-12-11T08:10:01Z"
        with self.assertRaisesRegex(
            comparator.ComparisonError, "outside the trusted evidence window"
        ):
            compare(ubuntu_input(), future)

    def test_malformed_real_world_timestamp_is_rejected(self) -> None:
        malformed_values = (
            "2026-02-30T08:05:00Z",
            "2026-12-11T25:05:00Z",
            "9999-99-99T99:99:99Z",
        )
        for timestamp in malformed_values:
            payload = ubuntu_input()
            payload["result"]["timestamp"] = timestamp
            with self.subTest(timestamp=timestamp):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "real UTC RFC3339 timestamp"
                ):
                    compare(payload, agi_input())

    def test_wrong_run_ids_and_attempts_are_rejected(self) -> None:
        cases = (
            ("Ubuntu", ubuntu_input(), agi_input(), "run_id", "1", "run ID"),
            ("Ubuntu", ubuntu_input(), agi_input(), "run_attempt", "9", "run attempt"),
            ("AGI", ubuntu_input(), agi_input(), "run_id", "2", "run ID"),
            ("AGI", ubuntu_input(), agi_input(), "run_attempt", "9", "run attempt"),
        )
        for lane, ubuntu, agi, field, value, message in cases:
            target = ubuntu if lane == "Ubuntu" else agi
            target["result"][field] = value
            if lane == "AGI":
                bind_agi_runner(agi)
            with self.subTest(lane=lane, field=field):
                with self.assertRaisesRegex(
                    comparator.ComparisonError,
                    f"{lane} {message} does not match",
                ):
                    compare(ubuntu, agi)

    def test_swapped_lane_run_identities_are_rejected(self) -> None:
        ubuntu = ubuntu_input()
        agi = agi_input()
        ubuntu["result"]["run_id"] = AGI_RUN_ID
        ubuntu["result"]["run_attempt"] = AGI_RUN_ATTEMPT
        agi["result"]["run_id"] = UBUNTU_RUN_ID
        agi["result"]["run_attempt"] = UBUNTU_RUN_ATTEMPT
        bind_agi_runner(agi)
        with self.assertRaisesRegex(comparator.ComparisonError, "Ubuntu run ID"):
            compare(ubuntu, agi)

    def test_same_workflow_run_is_allowed_for_distinct_jobs(self) -> None:
        sidecar = agi_input()
        sidecar["result"]["run_id"] = UBUNTU_RUN_ID
        sidecar["result"]["run_attempt"] = UBUNTU_RUN_ATTEMPT
        bind_agi_runner(sidecar)
        expectations = expectations_for(sidecar)
        expectations["expected_agi_run_id"] = UBUNTU_RUN_ID
        expectations["expected_agi_run_attempt"] = UBUNTU_RUN_ATTEMPT
        expectations["expected_runner_name"] = sidecar["attestation"]["runner"][
            "name"
        ]
        expectations["expected_runner_label"] = sidecar["attestation"]["runner"][
            "label"
        ]
        result = comparator.compare_results(
            ubuntu_input(), sidecar, **expectations
        )
        self.assertEqual("parity", result["classification"])

    def test_swapped_or_equal_lane_jobs_are_rejected(self) -> None:
        ubuntu = ubuntu_input()
        sidecar = agi_input()
        ubuntu["result"]["job_name"] = AGI_JOB_NAME
        sidecar["result"]["job_name"] = UBUNTU_JOB_NAME
        with self.assertRaisesRegex(comparator.ComparisonError, "Ubuntu job name"):
            compare(ubuntu, sidecar)

        expectations = expectations_for(agi_input())
        expectations["expected_agi_job_name"] = UBUNTU_JOB_NAME
        with self.assertRaisesRegex(comparator.ComparisonError, "job names.*distinct"):
            comparator.compare_results(
                ubuntu_input(), agi_input(), **expectations
            )

    def test_wrong_cleanup_certificate_digest_is_rejected(self) -> None:
        sidecar = agi_input()
        sidecar["attestation"]["cleanup"]["certificate_digest"] = "a" * 64
        with self.assertRaisesRegex(
            comparator.ComparisonError, "cleanup-certificate digest"
        ):
            compare(ubuntu_input(), sidecar)

    def test_expected_agi_evidence_digest_must_be_lowercase_sha256(self) -> None:
        expectations = expectations_for(agi_input())
        expectations["expected_agi_evidence_sha256"] = "AB" * 32
        with self.assertRaisesRegex(
            comparator.ComparisonError, "expected AGI evidence digest"
        ):
            comparator.compare_results(
                ubuntu_input(), agi_input(), **expectations
            )

    def test_agi_evidence_digest_binds_the_original_sidecar(self) -> None:
        sidecar = agi_input()
        expectations = expectations_for(sidecar)
        sidecar["attestation"]["cpu"]["model_name"] = "Neoverse-V2"
        with self.assertRaisesRegex(comparator.ComparisonError, "AGI evidence digest"):
            comparator.compare_results(ubuntu_input(), sidecar, **expectations)

    def test_os_delta_requires_external_exact_reason_approval(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        sidecar = agi_input(deferred, delta_status="approved")
        expectations = expectations_for(sidecar)
        expectations["approved_os_delta_reasons"] = ()
        with self.assertRaisesRegex(
            comparator.ComparisonError, "externally approved allowlist"
        ):
            comparator.compare_results(
                ubuntu_input(),
                sidecar,
                **expectations,
            )

    def test_similar_but_not_exact_delta_reason_is_rejected(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        sidecar = agi_input(deferred, delta_status="approved")
        sidecar["attestation"]["expected_os_delta"]["reason"] += " Extra"
        with self.assertRaisesRegex(
            comparator.ComparisonError, "externally approved allowlist"
        ):
            compare(ubuntu_input(), sidecar)

    def test_non_equivalent_non_failure_outcomes_are_incomparable(self) -> None:
        deferred = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        result = compare(ubuntu_input(), agi_input(deferred))
        self.assertEqual("incomparable", result["classification"])
        self.assertEqual(
            [{"code": "result_outcomes_not_equivalent"}], result["reasons"]
        )

    def test_duplicate_json_key_is_rejected(self) -> None:
        with self.assertRaisesRegex(comparator.ComparisonError, "duplicate key 'schema'"):
            comparator.parse_json_bytes(
                b'{"schema":"one","schema":"two"}', "input"
            )

    def test_non_finite_json_constant_is_rejected(self) -> None:
        with self.assertRaisesRegex(comparator.ComparisonError, "unsupported constant"):
            comparator.parse_json_bytes(b'{"value":NaN}', "input")

    def test_load_json_rejects_non_regular_and_symlink_inputs(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            with self.assertRaisesRegex(
                comparator.ComparisonError, "must be a regular file"
            ):
                comparator.load_json(directory, "input")

            target = directory / "target.json"
            target.write_text("{}", encoding="utf-8")
            link = directory / "input.json"
            link.symlink_to(target.name)
            with self.assertRaisesRegex(
                comparator.ComparisonError, "must be a regular file"
            ):
                comparator.load_json(link, "input")

    def test_load_json_rejects_symlinked_ancestor(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            real_parent = directory / "real-parent"
            real_parent.mkdir()
            input_path = real_parent / "input.json"
            input_path.write_text("{}", encoding="utf-8")
            linked_parent = directory / "linked-parent"
            linked_parent.symlink_to(real_parent, target_is_directory=True)

            with self.assertRaisesRegex(
                comparator.ComparisonError,
                "parent directories must not be symlinks",
            ):
                comparator.load_json(linked_parent / input_path.name, "input")

    def test_load_json_rejects_known_oversized_input_before_reading(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "oversized.json"
            path.write_bytes(b"{" + b" " * comparator.MAX_INPUT_BYTES)
            with mock.patch.object(
                comparator.os,
                "read",
                side_effect=AssertionError("oversized input must not be read"),
            ):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "must contain between 1 and"
                ):
                    comparator.load_json(path, "input")

    def test_load_json_uses_bounded_descriptor_reads(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_text("{}", encoding="utf-8")
            requested_sizes: list[int] = []
            real_read = comparator.os.read

            def observed_read(descriptor: int, size: int) -> bytes:
                requested_sizes.append(size)
                return real_read(descriptor, size)

            with mock.patch.object(comparator.os, "read", side_effect=observed_read):
                self.assertEqual({}, comparator.load_json(path, "input"))
            self.assertTrue(requested_sizes)
            self.assertTrue(
                all(0 < size <= comparator.MAX_INPUT_BYTES + 1 for size in requested_sizes)
            )

    def test_load_json_rejects_short_descriptor_read(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_text('{"value":1}', encoding="utf-8")

            with mock.patch.object(
                comparator.os,
                "read",
                side_effect=[b"{}", b""],
            ):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "changed while it was being read"
                ):
                    comparator.load_json(path, "input")

    def test_load_json_rejects_concurrent_path_replacement(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            path = directory / "input.json"
            displaced = directory / "displaced.json"
            path.write_text("{}", encoding="utf-8")
            real_read = comparator.os.read
            replaced = False

            def replacing_read(descriptor: int, size: int) -> bytes:
                nonlocal replaced
                chunk = real_read(descriptor, size)
                if not replaced:
                    path.replace(displaced)
                    path.write_text("{}", encoding="utf-8")
                    replaced = True
                return chunk

            with mock.patch.object(
                comparator.os, "read", side_effect=replacing_read
            ):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "changed while it was being read"
                ):
                    comparator.load_json(path, "input")

    def test_readback_rejects_changed_content_even_with_unchanged_metadata(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_bytes(b"{}")
            with mock.patch.object(comparator.os, "pread", return_value=b"[]"):
                with self.assertRaisesRegex(comparator.ComparisonError, "changed"):
                    comparator.load_json(path, "input")

    def test_load_json_rejects_concurrent_in_place_mutation(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_text("{}", encoding="utf-8")
            before = path.stat()
            real_fstat, real_lstat = os.fstat, os.lstat
            real_read = comparator.os.read
            mutated = False

            # Model a same-tick rewrite without mocking the descriptor readback.
            def same_tick_stat(target: int | Path) -> os.stat_result:
                current = real_fstat(target) if isinstance(target, int) else real_lstat(target)
                return before if os.path.samestat(before, current) else current

            def mutating_read(descriptor: int, size: int) -> bytes:
                nonlocal mutated
                chunk = real_read(descriptor, size)
                if chunk and not mutated:
                    with path.open("r+b") as stream:
                        stream.write(b"[]")
                    mutated = True
                return chunk

            with (
                mock.patch.object(comparator.os, "fstat", same_tick_stat),
                mock.patch.object(comparator.os, "lstat", same_tick_stat),
                mock.patch.object(comparator.os, "read", side_effect=mutating_read),
            ):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "changed while it was being read"
                ):
                    comparator.load_json(path, "input")
            self.assertEqual(b"[]", path.read_bytes())

    def test_load_json_rejects_concurrent_truncation(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_text('{"value":1}', encoding="utf-8")
            real_read = comparator.os.read
            truncated = False

            def truncating_read(descriptor: int, size: int) -> bytes:
                nonlocal truncated
                chunk = real_read(descriptor, size)
                if not truncated:
                    path.write_text("{}", encoding="utf-8")
                    truncated = True
                return chunk

            with mock.patch.object(comparator.os, "read", side_effect=truncating_read):
                with self.assertRaisesRegex(
                    comparator.ComparisonError, "changed while it was being read"
                ):
                    comparator.load_json(path, "input")

    def test_load_json_rejects_concurrent_oversize_growth(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            path = Path(directory_name) / "input.json"
            path.write_text("{}", encoding="utf-8")
            real_read = comparator.os.read
            grown = False

            def growing_read(descriptor: int, size: int) -> bytes:
                nonlocal grown
                chunk = real_read(descriptor, size)
                if not grown:
                    with path.open("ab") as stream:
                        stream.write(b" " * comparator.MAX_INPUT_BYTES)
                    grown = True
                return chunk

            with mock.patch.object(comparator.os, "read", side_effect=growing_read):
                with self.assertRaisesRegex(
                    comparator.ComparisonError,
                    "changed while it was being read|must contain between 1 and",
                ):
                    comparator.load_json(path, "input")

    def test_unknown_fields_are_rejected_at_every_boundary(self) -> None:
        cases = []
        root = ubuntu_input()
        root["extra"] = True
        cases.append(root)
        result = ubuntu_input()
        result["result"]["extra"] = True
        cases.append(result)
        sidecar = agi_input()
        sidecar["attestation"]["cpu"]["extra"] = True
        cases.append(sidecar)
        for payload in cases:
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(comparator.ComparisonError, "unexpected keys"):
                    if payload.get("schema") == "arm-dashboard-agi-sidecar-result":
                        comparator.validate_agi_input(payload)
                    else:
                        comparator.validate_ubuntu_input(payload)

    def test_schema_or_contract_mismatch_is_rejected(self) -> None:
        wrong_schema = ubuntu_input()
        wrong_schema["version"] = 2
        with self.assertRaisesRegex(comparator.ComparisonError, "schema is unsupported"):
            comparator.validate_ubuntu_input(wrong_schema)
        wrong_contract = ubuntu_input()
        wrong_contract["result"]["contract_version"] = "1.0"
        with self.assertRaisesRegex(comparator.ComparisonError, "contract_version"):
            comparator.validate_ubuntu_input(wrong_contract)
        boolean_version = ubuntu_input()
        boolean_version["version"] = True
        with self.assertRaisesRegex(comparator.ComparisonError, "schema is unsupported"):
            comparator.validate_ubuntu_input(boolean_version)

    def test_skipped_test6_cannot_use_a_passing_decision(self) -> None:
        invalid = package_result()
        invalid["test_statuses"]["test6"] = "skipped"
        invalid["tests_passed"] = 5
        invalid["tests_skipped"] = 1
        with self.assertRaisesRegex(comparator.ComparisonError, "Test 6 status contradicts"):
            comparator.validate_ubuntu_input(ubuntu_input(invalid))

    def test_deferred_test6_cannot_be_counted_as_passed(self) -> None:
        invalid = package_result(
            decision="runtime_validation_not_automated", test6="skipped"
        )
        invalid["regression_status"] = "passed"
        with self.assertRaisesRegex(comparator.ComparisonError, "regression_status"):
            comparator.validate_ubuntu_input(ubuntu_input(invalid))

    def test_baseline_test_cannot_be_skipped(self) -> None:
        invalid = package_result()
        invalid["test_statuses"]["test2"] = "skipped"
        invalid["tests_passed"] = 5
        invalid["tests_skipped"] = 1
        with self.assertRaisesRegex(comparator.ComparisonError, "unsupported value 'skipped'"):
            comparator.validate_ubuntu_input(ubuntu_input(invalid))

    def test_counter_contradiction_is_rejected(self) -> None:
        invalid = package_result()
        invalid["tests_passed"] = 5
        with self.assertRaisesRegex(comparator.ComparisonError, "counters contradict"):
            comparator.validate_ubuntu_input(ubuntu_input(invalid))

    def test_unknown_regression_decision_is_rejected(self) -> None:
        invalid = package_result()
        invalid["regression_decision"] = "looks_good"
        with self.assertRaisesRegex(comparator.ComparisonError, "unapproved"):
            comparator.validate_ubuntu_input(ubuntu_input(invalid))

    def test_attestation_cannot_claim_publication(self) -> None:
        invalid = agi_input()
        invalid["attestation"]["publishable"] = True
        with self.assertRaisesRegex(comparator.ComparisonError, "publishable must be false"):
            comparator.validate_agi_input(invalid)

    def test_attestation_requires_exact_lane_host_and_runner_contract(self) -> None:
        mutations = (
            ("execution_lane", "other-lane", "execution_lane"),
            ("os.version_id", "24.04", "Ubuntu 26.04"),
            ("kernel.architecture", "x86_64", "kernel architecture"),
            ("cpu.architecture", "x86_64", "CPU architecture"),
            ("runner.label", "different-runner", "runner label"),
            ("runner.ephemeral", False, "explicitly ephemeral"),
            ("cleanup.status", "pending", "cleanup status"),
        )
        for dotted_key, value, message in mutations:
            payload = agi_input()
            target = payload["attestation"]
            parts = dotted_key.split(".")
            for part in parts[:-1]:
                target = target[part]
            target[parts[-1]] = value
            with self.subTest(field=dotted_key):
                with self.assertRaisesRegex(comparator.ComparisonError, message):
                    comparator.validate_agi_input(payload)

    def test_infrastructure_failure_cannot_wrap_success(self) -> None:
        with self.assertRaisesRegex(comparator.ComparisonError, "cannot succeed"):
            comparator.validate_agi_input(
                agi_input(infrastructure_status="failed")
            )

    def test_unapproved_delta_cannot_smuggle_a_reason(self) -> None:
        invalid = agi_input()
        invalid["attestation"]["expected_os_delta"]["reason"] = "Treat this as expected."
        with self.assertRaisesRegex(comparator.ComparisonError, "empty reason"):
            comparator.validate_agi_input(invalid)

    def test_cli_output_is_canonical_and_invalid_input_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            output_path = directory / "comparison.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(
                    0,
                    comparator.main(cli_arguments(ubuntu_path, agi_path, output_path)),
                )
            self.assertEqual("", stdout.getvalue())
            rendered = output_path.read_text(encoding="utf-8")
            self.assertEqual(
                comparator.canonical_json(json.loads(rendered)) + "\n", rendered
            )

            output_path.write_text("stale evidence\n", encoding="utf-8")
            ubuntu_path.write_text(
                '{"schema":"a","schema":"b"}', encoding="utf-8"
            )
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(
                    2,
                    comparator.main(
                        cli_arguments(ubuntu_path, agi_path, output_path)
                    ),
                )
            self.assertEqual(
                "stale evidence\n", output_path.read_text(encoding="utf-8")
            )
            error = json.loads(stderr.getvalue())
            self.assertEqual("invalid_input", error["error"]["code"])

    def test_cli_digest_binds_exact_sidecar_bytes(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            output_path = directory / "comparison.json"
            ubuntu_path.write_bytes(canonical_bytes(ubuntu_input()))
            snapshot = canonical_bytes(agi_input())
            arguments = cli_arguments(
                ubuntu_path, agi_path, output_path, evidence_snapshot=snapshot
            )
            agi_path.write_bytes(snapshot.rstrip(b"\n"))
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(2, comparator.main(arguments))
            self.assertIn("AGI evidence digest", json.loads(stderr.getvalue())["error"]["message"])
            self.assertFalse(output_path.exists())

            agi_path.write_bytes(snapshot)
            self.assertEqual(0, comparator.main(arguments))
            self.assertEqual(
                hashlib.sha256(snapshot).hexdigest(),
                json.loads(output_path.read_bytes())["binding"]["agi"]["evidence_sha256"],
            )

    def test_cli_preserves_existing_output_on_trust_binding_error(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            output_path = directory / "comparison.json"
            wrong_run = ubuntu_input()
            wrong_run["result"]["run_id"] = "1"
            ubuntu_path.write_text(json.dumps(wrong_run), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            output_path.write_text("stale evidence\n", encoding="utf-8")

            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(
                    2,
                    comparator.main(
                        cli_arguments(ubuntu_path, agi_path, output_path)
                    ),
                )
            self.assertEqual(
                "stale evidence\n", output_path.read_text(encoding="utf-8")
            )
            error = json.loads(stderr.getvalue())
            self.assertIn("Ubuntu run ID", error["error"]["message"])

    def test_existing_output_is_preserved_on_argument_error(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            output_path = directory / "comparison.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            output_path.write_text("stale evidence\n", encoding="utf-8")
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(
                    2,
                    comparator.main(
                        [
                            str(ubuntu_path),
                            str(agi_path),
                            "--output",
                            str(output_path),
                        ]
                    ),
                )
            self.assertEqual(
                "stale evidence\n", output_path.read_text(encoding="utf-8")
            )

    def test_valid_run_cannot_clobber_regular_or_symlink_output(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")

            regular_output = directory / "regular.json"
            regular_output.write_bytes(b"protected regular bytes\n")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    comparator.main(
                        cli_arguments(ubuntu_path, agi_path, regular_output)
                    ),
                )
            self.assertEqual(b"protected regular bytes\n", regular_output.read_bytes())

            target = directory / "target.json"
            target.write_bytes(b"protected target bytes\n")
            symlink_output = directory / "symlink.json"
            symlink_output.symlink_to(target.name)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    comparator.main(
                        cli_arguments(ubuntu_path, agi_path, symlink_output)
                    ),
                )
            self.assertTrue(symlink_output.is_symlink())
            self.assertEqual(b"protected target bytes\n", target.read_bytes())

    def test_concurrently_created_output_wins_without_clobber(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            output_path = directory / "comparison.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            real_link = comparator.os.link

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

            with mock.patch.object(comparator.os, "link", side_effect=racing_link):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        2,
                        comparator.main(
                            cli_arguments(ubuntu_path, agi_path, output_path)
                        ),
                    )
            self.assertEqual(b"concurrent winner\n", output_path.read_bytes())
            self.assertEqual([], list(directory.glob(".comparison.json.*.tmp")))

    def test_duplicate_output_argument_cannot_delete_any_destination(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            first_output = directory / "first.json"
            second_output = directory / "second.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            first_output.write_bytes(b"first protected\n")
            second_output.write_bytes(b"second protected\n")
            arguments = cli_arguments(ubuntu_path, agi_path, first_output)
            arguments.extend(("--output", str(second_output)))
            with redirect_stderr(io.StringIO()):
                self.assertEqual(2, comparator.main(arguments))
            self.assertEqual(b"first protected\n", first_output.read_bytes())
            self.assertEqual(b"second protected\n", second_output.read_bytes())

    def test_invalid_output_path_cannot_delete_existing_file(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as directory_name:
            directory = Path(directory_name)
            child = directory / "child"
            child.mkdir()
            ubuntu_path = directory / "ubuntu.json"
            agi_path = directory / "agi.json"
            protected_output = directory / "protected.json"
            ubuntu_path.write_text(json.dumps(ubuntu_input()), encoding="utf-8")
            agi_path.write_text(json.dumps(agi_input()), encoding="utf-8")
            protected_output.write_bytes(b"path traversal target\n")
            invalid_output = child / ".." / protected_output.name
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    2,
                    comparator.main(
                        cli_arguments(ubuntu_path, agi_path, invalid_output)
                    ),
                )
            self.assertEqual(
                b"path traversal target\n", protected_output.read_bytes()
            )

    def test_comparison_api_requires_trusted_expectations(self) -> None:
        with self.assertRaises(TypeError):
            comparator.compare_results(ubuntu_input(), agi_input())


if __name__ == "__main__":
    unittest.main()
