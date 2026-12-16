#!/usr/bin/env python3
"""Tests for machine-readable AGI operator handoffs."""

from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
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


def _cancelled_snapshots() -> dict[str, dict]:
    common = {
        "head_branch": "main", "head_sha": SHA,
        "run_attempt": int(RUN_ATTEMPT), "status": "completed",
    }
    repository = {"id": 1, "full_name": contract.REPOSITORY}
    job = {**common, "run_id": int(RUN_ID), "labels": ["ubuntu-24.04-arm"]}
    hosted = {
        **job, "conclusion": "success", "runner_group_id": 0,
        "runner_group_name": "GitHub Actions", "runner_id": 123,
        "runner_name": "GitHub Actions 123", "steps": [{"name": "Set up job"}],
    }
    cancelled = {**job, "conclusion": "cancelled", "steps": []}
    unassigned = {
        "runner_id": 0, "runner_name": "", "runner_group_id": 0, "runner_group_name": "",
    }
    jobs = [
        {**hosted, "id": 1, "name": "Validate immutable canary-001 dispatch plan"},
        {
            **hosted, "id": 2,
            "name": "Run Ubuntu 24.04 Arm reference at reviewed SHA / ubuntu-libkrun",
        },
        {
            **cancelled, **unassigned, "id": 3, "labels": [LABEL],
            "name": "Queue protected AGI sidecar at reviewed SHA / agi-libkrun",
        },
        {
            **cancelled, **dict.fromkeys(unassigned), "id": 4,
            "name": "Verify Ubuntu and AGI commit bindings",
        },
    ]
    runner = {
        "id": int(REGISTRATION_ID), "name": NAME, "status": "offline", "busy": False,
        "labels": [{"name": LABEL, "type": "custom"}],
    }
    other = {**runner, "id": 999, "name": "other", "labels": []}
    return {
        "run": {
            **common, "id": int(RUN_ID), "conclusion": "cancelled",
            "event": "workflow_dispatch", "path": ".github/workflows/agi-cohort-dispatch.yml",
            "repository": repository, "head_repository": repository,
        },
        "jobs": {"total_count": len(jobs), "jobs": jobs},
        "group": {
            "id": int(GROUP_ID), "name": contract.RUNNER_GROUP, "visibility": "selected",
            "restricted_to_workflows": True, "allows_public_repositories": True,
            "selected_workflows": [
                f"{contract.REPOSITORY}/.github/workflows/{name}.yml@refs/heads/main"
                for name in ("agi-cohort-dispatch", "agi-libkrun-validation")
            ],
        },
        "repositories": {"total_count": 1, "repositories": [repository]},
        "group-runners": {"total_count": 1, "runners": [runner]},
        "org-runners": {"total_count": 2, "runners": [runner.copy(), other]},
    }


class OperatorContractTests(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "run the workstation preflight without privileges")
    def test_preflight_blocks_prior_state_before_dispatch(self) -> None:
        runbook = (SCRIPTS.parent / "AGI_RUNNER_OPERATIONS.md").read_text()
        before, _ = runbook.split("gh workflow run agi-cohort-dispatch.yml", 1)
        probe = before.split("<<'CHECK_POLICY'\n", 1)[1].split("\nCHECK_POLICY\n```", 1)[0]
        paths, checks = probe.split("<<'PY'", 1)
        prefix, arguments = paths.split("python3 -IB - ", 1)
        self.assertCountEqual(arguments.replace("\\", "").split(), [
            "/var/lib/agi-libkrun-evidence", "/var/lib/agi-libkrun-last-cleanup",
            "/var/lib/agi-libkrun-ephemeral", "/opt/actions-runner-libkrun",
            "/usr/local/libexec/agi-libkrun-cleanup-attester",
            "/etc/sudoers.d/agi-libkrun-cleanup-attester",
            "/run/agi-libkrun-plan-receipt.json", "/run/agi-libkrun-registration-token",
        ])
        self.assertIn("/usr/sbin/visudo -cf -", checks)
        script = prefix + """policy=$2
visudo() { cat >/dev/null; echo policy-checked; return "$policy"; }
python3 -IB - missing "$1" <<'PY'""" + checks.replace("/usr/sbin/visudo -cf -", "visudo")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "prior").touch()
            (root / "link").symlink_to("missing")
            (root / "parent").symlink_to(root)
            (root / "private").mkdir(mode=0)
            for item in ("missing", "prior", "link", "prior/child", "link/child",
                         "parent/child", "private/child", "."):
                for policy in (0, 1):
                    with self.subTest(path=item, policy=policy):
                        result = subprocess.run(
                            ["bash", "-ec", script, "probe", item, str(policy)], cwd=root,
                            text=True, capture_output=True, timeout=5,
                        )
                        self.assertEqual(result.returncode, policy if item == "missing" else 1)
                        self.assertIn("policy-checked", result.stdout)
                        if item != "missing":
                            self.assertIn("before dispatch", result.stderr)
            self.assertTrue((root / "prior").is_file())
            self.assertTrue((root / "link").is_symlink())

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

    def _review_cancelled_cli(
        self, snapshots: dict, expected_exit: int, *, reuse_inventory: bool = False,
        error: str = "",
    ) -> str:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            plan = self._create_plan_receipt(root)
            preparation = self._create_preparation_receipt(root, plan)
            argv = [
                "agi_operator_contract.py", "review-cancelled",
                "--plan-receipt", str(plan), "--preparation-receipt", str(preparation),
            ]
            for option, payload in snapshots.items():
                path = root / f"{option}.json"
                if isinstance(payload, str):
                    path.write_text(payload, encoding="utf-8")
                else:
                    _write_canonical(path, payload)
                argv.extend((f"--{option}", str(path)))
            if reuse_inventory:
                argv[argv.index("--org-runners") + 1] = str(root / "group-runners.json")
            inputs = set(root.iterdir())
            with (
                mock.patch.object(sys, "argv", argv),
                redirect_stdout(io.StringIO()) as stdout,
                redirect_stderr(io.StringIO()) as stderr,
            ):
                self.assertEqual(contract.main(), expected_exit, stderr.getvalue())
                if error:
                    self.assertIn(error, stderr.getvalue())
            self.assertEqual(set(root.iterdir()), inputs)
            return stdout.getvalue()

    def test_review_cancelled_is_not_a_cleanup_receipt(self) -> None:
        output = self._review_cancelled_cli(_cancelled_snapshots(), 0)
        expected = {
            "run_id": RUN_ID, "run_attempt": RUN_ATTEMPT,
            "runner_registration_id": REGISTRATION_ID,
            "status": "owner-review-required", "cleanup_verified": False, "publishable": False,
        }
        self.assertEqual(output, contract.canonical_json(expected) + "\n")

    def test_review_requires_independent_inventory_files(self) -> None:
        snapshots = _cancelled_snapshots()
        snapshots["org-runners"] = snapshots["group-runners"]
        self._review_cancelled_cli(snapshots, 0)
        self.assertEqual(self._review_cancelled_cli(snapshots, 1, reuse_inventory=True), "")

    def test_absence_and_partial_visibility_cannot_retire_a_runner(self) -> None:
        snapshots = _cancelled_snapshots()
        snapshots["group-runners"] = {"total_count": 0, "runners": []}
        self.assertEqual(self._review_cancelled_cli(snapshots, 1, error="inventories disagree"), "")
        snapshots["org-runners"] = {"total_count": 0, "runners": []}
        self.assertEqual(self._review_cancelled_cli(snapshots, 1, error="not visible in either"), "")
        snapshots["org-runners"] = {"total_count": 1, "runners": [{
            "id": 999, "name": NAME, "labels": [],
        }]}
        self.assertEqual(self._review_cancelled_cli(snapshots, 1, error="ambiguous runner"), "")

    def test_review_cancelled_rejects_inconsistent_snapshots_without_output(self) -> None:
        snapshots = _cancelled_snapshots()
        run, group = snapshots["run"], snapshots["group"]
        hosted, _, agi, verify = snapshots["jobs"]["jobs"]
        runner = snapshots["group-runners"]["runners"][0]
        org = snapshots["org-runners"]
        registered, other = org["runners"]
        workflows = group["selected_workflows"]
        reused = {
            "runner_id": int(REGISTRATION_ID), "runner_name": f"GitHub Actions {REGISTRATION_ID}",
        }
        cases = (
            ("wrong run", run, {"id": int(RUN_ID) + 1}),
            ("not cancelled", run, {"conclusion": "failure"}),
            ("wrong SHA", run, {"head_sha": "b" * 40}),
            ("fork", run, {"head_repository": {"full_name": "fork/repo"}}),
            ("wrong repo ID", run, {"repository": {**run["repository"], "id": 2}}),
            ("wrong head ID", run, {"head_repository": {**run["repository"], "id": True}}),
            ("later attempt", run, {"run_attempt": 2}),
            ("mixed attempts", agi, {"run_attempt": 2}),
            ("wrong job label", agi, {"labels": [NAME]}),
            ("protected runner on hosted job", hosted, reused),
            ("hosted job without steps", hosted, {"steps": []}),
            ("assigned", agi, {"runner_id": int(REGISTRATION_ID)}),
            ("boolean zero", agi, {"runner_id": False}),
            ("mixed null and empty", verify, {"runner_name": ""}),
            ("started", agi, {"steps": [{"name": "Set up job"}]}),
            ("wrong registration", runner, {"id": 999}),
            ("non-custom label", runner, {"labels": [{"name": LABEL, "type": "read-only"}]}),
            ("online", runner, {"status": "online"}),
            ("busy", registered, {"busy": True}),
            ("partial inventory", org, {"total_count": 3}),
            ("missing registration", org, {"total_count": 1, "runners": [other]}),
            ("name alias", other, {"name": NAME.upper()}),
            ("label alias", other, {"labels": [{"name": LABEL.upper(), "type": "custom"}]}),
            ("wrong group", group, {"id": int(GROUP_ID) + 1}),
            ("unrestricted", group, {"restricted_to_workflows": False}),
            ("wrong ref", group, {"selected_workflows": [workflows[0], workflows[1] + "2"]}),
            ("wrong repo", snapshots["repositories"], {
                "repositories": [{"id": 1, "full_name": "other/repo"}],
            }),
            ("malformed row", org, {"runners": [registered, None]}),
            ("truncated JSON", snapshots, {"run": "{"}),
            ("duplicate key", snapshots, {"run": '{"id":0,' + contract.canonical_json(run)[1:]}),
        )
        for case, target, changes in cases:
            with self.subTest(case=case), mock.patch.dict(target, changes):
                self.assertEqual(self._review_cancelled_cli(snapshots, 1), "")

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
