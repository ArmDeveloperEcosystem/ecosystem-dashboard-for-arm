#!/usr/bin/env python3
"""Tests for machine-readable AGI operator handoffs."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


import sys

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import agi_operator_contract as contract  # noqa: E402


SHA = "a" * 40
DIGEST = "b" * 64
RUN_ID = "123456789"
RUN_ATTEMPT = "1"
GROUP_ID = "2468"
REGISTRATION_ID = "1357"
LABEL = f"agi-libkrun-{SHA}-r{RUN_ID}-a{RUN_ATTEMPT}"
NAME = contract.derive_runner_name(
    contract.REPOSITORY, SHA, RUN_ID, RUN_ATTEMPT
)


def _write_canonical(path: Path, payload: object) -> None:
    path.write_text(contract.canonical_json(payload) + "\n", encoding="ascii")


def _plan(repository_sha: str = SHA) -> dict[str, object]:
    test_scope = [
        {
            "kind": "lockfile",
            "path": ".github/runner/agi/libkrun-packages.ubuntu-26.04.lock",
            "sha256": "c" * 64,
        },
        {
            "kind": "probe",
            "path": ".github/runner/agi/libkrun-api-probe.py",
            "sha256": "d" * 64,
        },
    ]
    body: dict[str, object] = {
        "cohort": {
            "manifest_sha256": "e" * 64,
            "referenced_files_sha256": "f" * 64,
        },
        "dispatch": {
            "adapter": "agi-libkrun-v1",
            "agi_workflow": {
                "path": ".github/workflows/agi-libkrun-validation.yml",
                "sha256": "1" * 64,
            },
            "package_slug": "libkrun",
            "sequence": 1,
            "test_scope": test_scope,
            "test_scope_sha256": hashlib.sha256(
                contract.canonical_json(test_scope).encode("ascii")
            ).hexdigest(),
            "timeout_minutes": 45,
            "ubuntu_workflow": {
                "path": ".github/workflows/test-libkrun.yml",
                "sha256": "2" * 64,
            },
        },
        "execution_lane": "agi-ubuntu-26.04",
        "expected_os_delta": {
            "reason": contract.APPROVED_OS_DELTA_REASON,
            "status": "approved",
        },
        "max_parallel": 1,
        "publishable": False,
        "reviewed_commit_sha": repository_sha,
        "schema": "arm-dashboard-agi-dispatch-plan",
        "upstream_repository": contract.REPOSITORY,
        "version": 1,
    }
    return {
        **body,
        "plan_sha256": hashlib.sha256(
            contract.canonical_json(body).encode("ascii")
        ).hexdigest(),
    }


class OperatorContractTests(unittest.TestCase):
    def _create_plan_receipt(
        self,
        root: Path,
        repository_sha: str = SHA,
        run_id: str = RUN_ID,
        run_attempt: str = RUN_ATTEMPT,
    ) -> Path:
        plan = root / "agi-dispatch-plan.json"
        checksum = root / "agi-dispatch-plan.json.sha256"
        output = root / "plan-receipt.json"
        _write_canonical(plan, _plan(repository_sha))
        digest = hashlib.sha256(plan.read_bytes()).hexdigest()
        checksum.write_text(
            f"{digest}  agi-dispatch-plan.json\n", encoding="ascii"
        )
        contract.create_plan_receipt(
            argparse.Namespace(
                plan=plan,
                checksum=checksum,
                expected_repository_sha=repository_sha,
                expected_run_id=run_id,
                expected_run_attempt=run_attempt,
                runner_group_id=GROUP_ID,
                output=output,
            )
        )
        return output

    def _create_preparation_receipt(self, root: Path, plan_receipt: Path) -> Path:
        plan = contract._parse_canonical_json(plan_receipt, "plan receipt")
        runner_label = plan["runner_label"]
        runner_name = plan["runner_name"]
        log = root / "preparation.log"
        enrollment_path = (
            f"/var/lib/agi-libkrun-evidence/{runner_label}-{REGISTRATION_ID}/"
            "enrollment-receipt.json"
        )
        log.write_text(
            "\n".join(
                (
                    "unrelated systemd output",
                    "ephemeral_runner_status=ready",
                    f"runner_name={runner_name}",
                    f"runner_label={runner_label}",
                    f"runner_registration_id={REGISTRATION_ID}",
                    f"runner_group_name={contract.RUNNER_GROUP}",
                    f"runner_group_id={GROUP_ID}",
                    f"host_identity_digest={'3' * 64}",
                    f"source_cleanup_certificate_anchor={'4' * 64}",
                    f"enrollment_receipt_path={enrollment_path}",
                    f"enrollment_receipt_sha256={'5' * 64}",
                    "",
                )
            ),
            encoding="utf-8",
        )
        output = root / "preparation-receipt.json"
        contract.create_preparation_receipt(
            argparse.Namespace(log=log, plan_receipt=plan_receipt, output=output)
        )
        return output

    def _create_finalization_inputs(
        self, root: Path, plan_receipt: Path, preparation_receipt: Path
    ) -> tuple[Path, Path]:
        plan = contract._parse_canonical_json(plan_receipt, "plan receipt")
        preparation = contract._parse_canonical_json(
            preparation_receipt, "preparation receipt"
        )
        cleanup = root / "cleanup-attestation.json"
        cleanup_payload = {
            "host_identity_digest": preparation["host_identity_digest"],
            "runner_registration_id": preparation["runner_registration_id"],
            "source_cleanup_certificate_sha256": "6" * 64,
        }
        _write_canonical(cleanup, cleanup_payload)
        cleanup_sha = hashlib.sha256(cleanup.read_bytes()).hexdigest()
        final_log = root / "finalization.log"
        final_log.write_text(
            "\n".join(
                (
                    "permanent_runner_recovery=verified",
                    "runner_group_identity=verified",
                    "host_cleanup=verified",
                    "remote_runner_absence=verified",
                    "cleanup_attestation_retirement=verified",
                    f"runner_name={plan['runner_name']}",
                    f"runner_label={plan['runner_label']}",
                    f"runner_registration_id={preparation['runner_registration_id']}",
                    f"runner_group_name={contract.RUNNER_GROUP}",
                    f"runner_group_id={plan['runner_group_id']}",
                    f"host_identity_digest={preparation['host_identity_digest']}",
                    f"source_cleanup_certificate_sha256={'6' * 64}",
                    "source_cleanup_certificate_anchor="
                    f"{preparation['source_cleanup_certificate_anchor']}",
                    "enrollment_receipt_sha256="
                    f"{preparation['enrollment_receipt_sha256']}",
                    f"cleanup_attestation_path={cleanup}",
                    f"cleanup_attestation_sha256={cleanup_sha}",
                    "",
                )
            ),
            encoding="utf-8",
        )
        return cleanup, final_log

    def test_complete_receipt_chain_is_closed_and_readable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan_receipt = self._create_plan_receipt(root)
            preparation_receipt = self._create_preparation_receipt(
                root, plan_receipt
            )
            plan_payload = contract._parse_canonical_json(
                plan_receipt, "plan receipt"
            )
            preparation_payload = contract._parse_canonical_json(
                preparation_receipt, "preparation receipt"
            )
            self.assertEqual(plan_payload["runner_name"], NAME)
            self.assertEqual(plan_payload["runner_label"], LABEL)
            self.assertEqual(preparation_payload["runner_name"], NAME)
            self.assertEqual(preparation_payload["runner_label"], LABEL)
            cleanup, final_log = self._create_finalization_inputs(
                root, plan_receipt, preparation_receipt
            )
            final_receipt = root / "finalization-receipt.json"
            contract.create_finalization_receipt(
                argparse.Namespace(
                    log=final_log,
                    plan_receipt=plan_receipt,
                    preparation_receipt=preparation_receipt,
                    cleanup_attestation=cleanup,
                    expected_bundle_sha256="7" * 64,
                    output=final_receipt,
                )
            )
            payload = contract._parse_canonical_json(
                final_receipt, "finalization receipt"
            )
            contract._validate_finalization_receipt(payload)
            self.assertEqual(payload["status"], "verified")
            self.assertFalse(payload["publishable"])
            self.assertEqual(payload["expected_bundle_sha256"], "7" * 64)
            self.assertEqual(payload["runner_name"], NAME)
            self.assertEqual(payload["runner_label"], LABEL)
            self.assertNotEqual(payload["runner_name"], payload["runner_label"])

            cleanup_receipt = root / "cleanup-only-receipt.json"
            cleanup_arguments = argparse.Namespace(
                log=final_log,
                plan_receipt=plan_receipt,
                preparation_receipt=preparation_receipt,
                cleanup_attestation=cleanup,
                run_conclusion="failure",
                output=cleanup_receipt,
            )
            contract.create_cleanup_only_receipt(cleanup_arguments)
            cleanup_payload = contract._parse_canonical_json(
                cleanup_receipt, "cleanup-only receipt"
            )
            contract._validate_cleanup_only_receipt(cleanup_payload)
            self.assertEqual(
                cleanup_payload["status"], "cleanup-verified-no-comparison"
            )
            self.assertEqual(cleanup_payload["run_conclusion"], "failure")
            self.assertNotIn("expected_bundle_sha256", cleanup_payload)
            self.assertEqual(cleanup_payload["runner_name"], NAME)
            self.assertEqual(cleanup_payload["runner_label"], LABEL)

            cleanup_arguments.run_conclusion = "success"
            cleanup_arguments.output = root / "invalid-cleanup-receipt.json"
            with self.assertRaises(contract.OperatorContractError):
                contract.create_cleanup_only_receipt(cleanup_arguments)

    def test_runner_name_is_deterministic_and_bounded_for_long_labels(self) -> None:
        observed_sha = "728a4941ddd6e25c4f98bccc5a430b281580033f"
        observed_run_id = "49347618848"
        observed_attempt = "1"
        observed_label = (
            f"agi-libkrun-{observed_sha}-r{observed_run_id}-a{observed_attempt}"
        )
        observed_name = contract.derive_runner_name(
            contract.REPOSITORY,
            observed_sha,
            observed_run_id,
            observed_attempt,
        )
        self.assertEqual(len(observed_label), 68)
        self.assertEqual(
            observed_name,
            "agi-libkrun-v1-0ea322313dc90f72987c4c50a50cec721d25ea62a4a5a8f3",
        )
        self.assertEqual(len(observed_name), 63)
        self.assertRegex(observed_name, contract.RUNNER_NAME_RE)
        self.assertNotEqual(observed_name, observed_label)

        maximum_sha = "f" * 40
        maximum_run_id = "9" * 20
        maximum_attempt = "9" * 6
        maximum_label = (
            f"agi-libkrun-{maximum_sha}-r{maximum_run_id}-a{maximum_attempt}"
        )
        maximum_name = contract.derive_runner_name(
            contract.REPOSITORY,
            maximum_sha,
            maximum_run_id,
            maximum_attempt,
        )
        self.assertEqual(len(maximum_label), 82)
        self.assertEqual(
            maximum_name,
            "agi-libkrun-v1-0897324ab097ece5d49c427f2ea93a007d9f558f93ab8553",
        )
        self.assertEqual(len(maximum_name), 63)
        self.assertNotEqual(
            maximum_name,
            contract.derive_runner_name(
                contract.REPOSITORY, maximum_sha, maximum_run_id, "1"
            ),
        )

        invalid_inputs = (
            (contract.REPOSITORY, maximum_sha, "9" * 21, maximum_attempt),
            (contract.REPOSITORY, maximum_sha, maximum_run_id, "9" * 7),
            (f"{contract.REPOSITORY}\0other", maximum_sha, maximum_run_id, "1"),
        )
        for arguments in invalid_inputs:
            with self.subTest(invalid=arguments):
                with self.assertRaises(contract.OperatorContractError):
                    contract.derive_runner_name(*arguments)

        with tempfile.TemporaryDirectory() as temporary:
            receipt_path = self._create_plan_receipt(
                Path(temporary), maximum_sha, maximum_run_id, maximum_attempt
            )
            receipt = contract._parse_canonical_json(receipt_path, "plan receipt")
            self.assertEqual(receipt["runner_name"], maximum_name)
            self.assertEqual(receipt["runner_label"], maximum_label)
            contract._validate_plan_receipt(receipt)

    def test_receipt_schemas_are_closed_and_identities_are_not_interchangeable(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan_receipt = self._create_plan_receipt(root)
            preparation_receipt = self._create_preparation_receipt(
                root, plan_receipt
            )
            cleanup, final_log = self._create_finalization_inputs(
                root, plan_receipt, preparation_receipt
            )
            final_receipt = root / "finalization-receipt.json"
            contract.create_finalization_receipt(
                argparse.Namespace(
                    log=final_log,
                    plan_receipt=plan_receipt,
                    preparation_receipt=preparation_receipt,
                    cleanup_attestation=cleanup,
                    expected_bundle_sha256="7" * 64,
                    output=final_receipt,
                )
            )
            cleanup_receipt = root / "cleanup-only-receipt.json"
            contract.create_cleanup_only_receipt(
                argparse.Namespace(
                    log=final_log,
                    plan_receipt=plan_receipt,
                    preparation_receipt=preparation_receipt,
                    cleanup_attestation=cleanup,
                    run_conclusion="failure",
                    output=cleanup_receipt,
                )
            )
            cases = (
                (
                    contract._parse_canonical_json(plan_receipt, "plan receipt"),
                    contract._validate_plan_receipt,
                ),
                (
                    contract._parse_canonical_json(
                        preparation_receipt, "preparation receipt"
                    ),
                    contract._validate_preparation_receipt,
                ),
                (
                    contract._parse_canonical_json(
                        final_receipt, "finalization receipt"
                    ),
                    contract._validate_finalization_receipt,
                ),
                (
                    contract._parse_canonical_json(
                        cleanup_receipt, "cleanup-only receipt"
                    ),
                    contract._validate_cleanup_only_receipt,
                ),
            )
            for payload, validator in cases:
                with self.subTest(schema=payload["schema"], mutation="extra-key"):
                    mutated = dict(payload)
                    mutated["unexpected"] = "value"
                    with self.assertRaises(contract.OperatorContractError):
                        validator(mutated)
                with self.subTest(schema=payload["schema"], mutation="name-is-label"):
                    mutated = dict(payload)
                    mutated["runner_name"] = payload["runner_label"]
                    with self.assertRaises(contract.OperatorContractError):
                        validator(mutated)
                with self.subTest(schema=payload["schema"], mutation="label-is-name"):
                    mutated = dict(payload)
                    mutated["runner_label"] = payload["runner_name"]
                    with self.assertRaises(contract.OperatorContractError):
                        validator(mutated)

    def test_lifecycle_rejects_valid_but_wrong_name_or_label(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan_receipt = self._create_plan_receipt(root)
            preparation_receipt = self._create_preparation_receipt(
                root, plan_receipt
            )
            cleanup, final_log = self._create_finalization_inputs(
                root, plan_receipt, preparation_receipt
            )
            preparation = contract._parse_canonical_json(
                preparation_receipt, "preparation receipt"
            )
            mutations = {
                "runner_name": "agi-libkrun-v1-" + "0" * 48,
                "runner_label": f"agi-libkrun-{'b' * 40}-r{RUN_ID}-a{RUN_ATTEMPT}",
            }
            for field, replacement in mutations.items():
                with self.subTest(field=field):
                    mutated = dict(preparation)
                    mutated[field] = replacement
                    if field == "runner_label":
                        mutated["enrollment_receipt_path"] = (
                            f"/var/lib/agi-libkrun-evidence/{replacement}-"
                            f"{REGISTRATION_ID}/enrollment-receipt.json"
                        )
                    mutated_path = root / f"wrong-{field}.json"
                    _write_canonical(mutated_path, mutated)
                    contract._validate_preparation_receipt(mutated)
                    with self.assertRaises(contract.OperatorContractError):
                        contract.create_finalization_receipt(
                            argparse.Namespace(
                                log=final_log,
                                plan_receipt=plan_receipt,
                                preparation_receipt=mutated_path,
                                cleanup_attestation=cleanup,
                                expected_bundle_sha256="7" * 64,
                                output=root / f"invalid-{field}.json",
                            )
                        )

    def test_checksum_tampering_and_duplicate_log_keys_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan = root / "agi-dispatch-plan.json"
            checksum = root / "agi-dispatch-plan.json.sha256"
            _write_canonical(plan, _plan())
            checksum.write_text(
                f"{'0' * 64}  agi-dispatch-plan.json\n", encoding="ascii"
            )
            with self.assertRaises(contract.OperatorContractError):
                contract.create_plan_receipt(
                    argparse.Namespace(
                        plan=plan,
                        checksum=checksum,
                        expected_repository_sha=SHA,
                        expected_run_id=RUN_ID,
                        expected_run_attempt=RUN_ATTEMPT,
                        runner_group_id=GROUP_ID,
                        output=root / "receipt.json",
                    )
                )

            plan_receipt = self._create_plan_receipt(root)
            log = root / "duplicate.log"
            log.write_text(
                "ephemeral_runner_status=ready\n"
                "ephemeral_runner_status=ready\n",
                encoding="utf-8",
            )
            with self.assertRaises(contract.OperatorContractError):
                contract.create_preparation_receipt(
                    argparse.Namespace(
                        log=log,
                        plan_receipt=plan_receipt,
                        output=root / "preparation.json",
                    )
                )

    def test_receipts_cannot_execute_or_clobber(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            receipt = self._create_plan_receipt(root)
            payload = json.loads(receipt.read_text(encoding="ascii"))
            payload["runner_label"] = "$(touch should-not-exist)"
            malicious = root / "malicious.json"
            _write_canonical(malicious, payload)
            with self.assertRaises(contract.OperatorContractError):
                contract._validate_plan_receipt(
                    contract._parse_canonical_json(malicious, "receipt")
                )
            self.assertFalse((root / "should-not-exist").exists())
            with self.assertRaises(contract.OperatorContractError):
                contract._write_new_json(receipt, {"unexpected": True})

    def test_plan_checksum_and_receipt_use_the_same_file_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan = root / "agi-dispatch-plan.json"
            checksum = root / "agi-dispatch-plan.json.sha256"
            output = root / "plan-receipt.json"
            original_plan = _plan()
            replacement_plan = _plan()
            replacement_plan["dispatch"]["agi_workflow"]["sha256"] = "9" * 64
            replacement_body = dict(replacement_plan)
            replacement_body.pop("plan_sha256")
            replacement_plan["plan_sha256"] = hashlib.sha256(
                contract.canonical_json(replacement_body).encode("ascii")
            ).hexdigest()
            _write_canonical(plan, original_plan)
            digest = hashlib.sha256(plan.read_bytes()).hexdigest()
            checksum.write_text(
                f"{digest}  agi-dispatch-plan.json\n", encoding="ascii"
            )

            original_reader = contract._read_regular_file
            mutated = False

            def mutate_after_read(path: Path, label: str, maximum: int) -> bytes:
                nonlocal mutated
                raw = original_reader(path, label, maximum)
                if label == "dispatch plan" and not mutated:
                    mutated = True
                    _write_canonical(plan, replacement_plan)
                return raw

            with mock.patch.object(
                contract, "_read_regular_file", side_effect=mutate_after_read
            ):
                contract.create_plan_receipt(
                    argparse.Namespace(
                        plan=plan,
                        checksum=checksum,
                        expected_repository_sha=SHA,
                        expected_run_id=RUN_ID,
                        expected_run_attempt=RUN_ATTEMPT,
                        runner_group_id=GROUP_ID,
                        output=output,
                    )
                )

            receipt = contract._parse_canonical_json(output, "plan receipt")
            self.assertEqual(
                receipt["agi_workflow_sha256"],
                original_plan["dispatch"]["agi_workflow"]["sha256"],
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
