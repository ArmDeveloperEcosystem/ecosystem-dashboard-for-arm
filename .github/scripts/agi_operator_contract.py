#!/usr/bin/env python3
"""Create and read closed operator receipts for one bounded AGI pilot."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any


REPOSITORY = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
RUNNER_GROUP = "ecosystem-dashboard-agi"
APPROVED_OS_DELTA_REASON = (
    "The protected AGI lane intentionally runs Ubuntu 26.04 while the "
    "hosted reference lane runs Ubuntu 24.04."
)
MAX_JSON_BYTES = 1_048_576
MAX_LOG_BYTES = 4_194_304
SHA_RE = re.compile(r"[0-9a-f]{40}")
DIGEST_RE = re.compile(r"[0-9a-f]{64}")
DECIMAL_RE = re.compile(r"[1-9][0-9]{0,19}")
ATTEMPT_RE = re.compile(r"[1-9][0-9]{0,5}")
RUNNER_LABEL_RE = re.compile(
    r"agi-libkrun-[0-9a-f]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}"
)
RUNNER_NAME_DOMAIN = "arm-dashboard-agi-runner-name-v1"
RUNNER_NAME_RE = re.compile(r"agi-libkrun-v1-[0-9a-f]{48}")
ABSOLUTE_JSON_PATH_RE = re.compile(r"/[A-Za-z0-9._/-]+\.json")
NON_SUCCESS_CONCLUSIONS = {
    "action_required",
    "cancelled",
    "failure",
    "neutral",
    "skipped",
    "stale",
    "timed_out",
}


class OperatorContractError(RuntimeError):
    """Raised when an operator handoff is incomplete or ambiguous."""


def canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise OperatorContractError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_regular_file(path: Path, label: str, maximum: int) -> bytes:
    try:
        before = path.lstat()
    except OSError as error:
        raise OperatorContractError(f"{label} is unavailable") from error
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise OperatorContractError(f"{label} must be a regular non-symlink file")
    if not 1 <= before.st_size <= maximum:
        raise OperatorContractError(f"{label} size is outside the accepted bound")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise OperatorContractError(f"unable to open {label}") from error
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
            or opened.st_size != before.st_size
            or opened.st_mode != before.st_mode
            or opened.st_uid != before.st_uid
            or opened.st_gid != before.st_gid
            or opened.st_mtime_ns != before.st_mtime_ns
            or opened.st_ctime_ns != before.st_ctime_ns
        ):
            raise OperatorContractError(f"{label} changed while being opened")
        chunks: list[bytes] = []
        remaining = maximum + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        if (
            len(raw) != before.st_size
            or len(raw) > maximum
            or (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mode,
                after.st_uid,
                after.st_gid,
                after.st_mtime_ns,
                after.st_ctime_ns,
            )
            != (
                opened.st_dev,
                opened.st_ino,
                opened.st_size,
                opened.st_mode,
                opened.st_uid,
                opened.st_gid,
                opened.st_mtime_ns,
                opened.st_ctime_ns,
            )
        ):
            raise OperatorContractError(f"{label} changed while being read")
        return raw
    finally:
        os.close(descriptor)


def _decode_canonical_json(raw: bytes, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OperatorContractError(f"{label} is not valid ASCII JSON") from error
    if not isinstance(payload, dict):
        raise OperatorContractError(f"{label} must be a JSON object")
    if raw != (canonical_json(payload) + "\n").encode("ascii"):
        raise OperatorContractError(f"{label} is not canonical JSON")
    return payload


def _read_canonical_json(path: Path, label: str) -> tuple[dict[str, Any], bytes]:
    raw = _read_regular_file(path, label, MAX_JSON_BYTES)
    return _decode_canonical_json(raw, label), raw


def _parse_canonical_json(path: Path, label: str) -> dict[str, Any]:
    payload, _ = _read_canonical_json(path, label)
    return payload


def _require_keys(payload: object, expected: set[str], label: str) -> None:
    if not isinstance(payload, dict) or set(payload) != expected:
        raise OperatorContractError(f"{label} schema is not closed")


def _require_string(value: object, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise OperatorContractError(f"{label} is invalid")
    return value


def _require_digest(value: object, label: str) -> str:
    return _require_string(value, DIGEST_RE, label)


def derive_runner_name(
    repository: str, repository_sha: str, run_id: str, run_attempt: str
) -> str:
    if (
        not isinstance(repository, str)
        or not repository
        or "\0" in repository
    ):
        raise OperatorContractError("repository is invalid for runner-name derivation")
    sha = _require_string(repository_sha, SHA_RE, "repository SHA")
    validated_run_id = _require_string(run_id, DECIMAL_RE, "run ID")
    attempt = _require_string(run_attempt, ATTEMPT_RE, "run attempt")
    try:
        identity = "\0".join(
            (RUNNER_NAME_DOMAIN, repository, sha, validated_run_id, attempt)
        ).encode("ascii")
    except UnicodeEncodeError as error:
        raise OperatorContractError(
            "repository is invalid for runner-name derivation"
        ) from error
    digest = hashlib.sha256(identity).hexdigest()
    return f"agi-libkrun-v1-{digest[:48]}"


def _write_new_json(path: Path, payload: dict[str, Any]) -> None:
    parent = path.parent
    try:
        parent_status = parent.lstat()
    except OSError as error:
        raise OperatorContractError("receipt parent is unavailable") from error
    if (
        stat.S_ISLNK(parent_status.st_mode)
        or not stat.S_ISDIR(parent_status.st_mode)
        or parent_status.st_uid != os.geteuid()
        or stat.S_IMODE(parent_status.st_mode) != 0o700
    ):
        raise OperatorContractError("receipt parent must be caller-owned mode 0700")
    if path.exists() or path.is_symlink():
        raise OperatorContractError("receipt output already exists")
    encoded = (canonical_json(payload) + "\n").encode("ascii")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        view = memoryview(encoded)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OperatorContractError("short write while creating receipt")
            view = view[written:]
        os.fchmod(descriptor, 0o400)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _validate_plan_payload(plan: dict[str, Any]) -> dict[str, Any]:
    _require_keys(
        plan,
        {
            "cohort",
            "dispatch",
            "execution_lane",
            "expected_os_delta",
            "max_parallel",
            "plan_sha256",
            "publishable",
            "reviewed_commit_sha",
            "schema",
            "upstream_repository",
            "version",
        },
        "dispatch plan",
    )
    if (
        plan["schema"] != "arm-dashboard-agi-dispatch-plan"
        or plan["version"] != 1
        or plan["upstream_repository"] != REPOSITORY
        or plan["execution_lane"] != "agi-ubuntu-26.04"
        or plan["publishable"] is not False
        or plan["max_parallel"] != 1
        or plan["expected_os_delta"]
        != {"reason": APPROVED_OS_DELTA_REASON, "status": "approved"}
    ):
        raise OperatorContractError("dispatch plan policy is unsupported")
    _require_string(plan["reviewed_commit_sha"], SHA_RE, "reviewed commit")
    cohort = plan["cohort"]
    _require_keys(
        cohort,
        {"manifest_sha256", "referenced_files_sha256"},
        "dispatch plan cohort",
    )
    _require_digest(cohort["manifest_sha256"], "manifest digest")
    _require_digest(
        cohort["referenced_files_sha256"], "referenced-files digest"
    )
    dispatch = plan["dispatch"]
    if not isinstance(dispatch, dict):
        raise OperatorContractError("dispatch plan lane is not an object")
    _require_keys(
        dispatch,
        {
            "adapter",
            "agi_workflow",
            "package_slug",
            "sequence",
            "test_scope",
            "test_scope_sha256",
            "timeout_minutes",
            "ubuntu_workflow",
        },
        "dispatch plan lane",
    )
    if (
        dispatch["sequence"] != 1
        or dispatch["package_slug"] != "libkrun"
        or dispatch["adapter"] != "agi-libkrun-v1"
        or dispatch["timeout_minutes"] != 45
        or not isinstance(dispatch["test_scope"], list)
        or not dispatch["test_scope"]
    ):
        raise OperatorContractError("dispatch plan selected an unsupported lane")
    for index, record in enumerate(dispatch["test_scope"]):
        _require_keys(record, {"kind", "path", "sha256"}, f"test scope {index}")
        if record["kind"] not in {"lockfile", "probe"}:
            raise OperatorContractError("test scope contains an unsupported kind")
        if (
            not isinstance(record["path"], str)
            or not record["path"].startswith(".github/runner/agi/")
            or ".." in Path(record["path"]).parts
        ):
            raise OperatorContractError("test scope contains an unsafe path")
        _require_digest(record["sha256"], f"test scope {index} digest")
    for key, expected_path in (
        ("ubuntu_workflow", ".github/workflows/test-libkrun.yml"),
        ("agi_workflow", ".github/workflows/agi-libkrun-validation.yml"),
    ):
        record = dispatch[key]
        if not isinstance(record, dict):
            raise OperatorContractError(f"{key} record is not an object")
        _require_keys(record, {"path", "sha256"}, key)
        if record["path"] != expected_path:
            raise OperatorContractError(f"{key} selected an unexpected path")
        _require_digest(record["sha256"], f"{key} digest")
    test_scope_digest = hashlib.sha256(
        canonical_json(dispatch["test_scope"]).encode("ascii")
    ).hexdigest()
    if dispatch["test_scope_sha256"] != test_scope_digest:
        raise OperatorContractError("test-scope digest does not match its bytes")
    body = dict(plan)
    reported_plan_digest = body.pop("plan_sha256")
    observed_plan_digest = hashlib.sha256(canonical_json(body).encode("ascii")).hexdigest()
    if reported_plan_digest != observed_plan_digest:
        raise OperatorContractError("plan digest does not match its bytes")
    return plan


def _validated_plan(path: Path) -> dict[str, Any]:
    plan, _ = _read_canonical_json(path, "dispatch plan")
    return _validate_plan_payload(plan)


PLAN_RECEIPT_KEYS = {
    "agi_workflow_sha256",
    "manifest_digest",
    "plan_digest",
    "publishable",
    "repository",
    "repository_sha",
    "run_attempt",
    "run_id",
    "runner_group_id",
    "runner_group_name",
    "runner_label",
    "runner_name",
    "schema",
    "test_scope_sha256",
    "ubuntu_workflow_sha256",
    "version",
}


def _validate_plan_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    _require_keys(payload, PLAN_RECEIPT_KEYS, "operator plan receipt")
    if (
        payload["schema"] != "arm-dashboard-agi-operator-plan"
        or payload["version"] != 1
        or payload["repository"] != REPOSITORY
        or payload["runner_group_name"] != RUNNER_GROUP
        or payload["publishable"] is not False
    ):
        raise OperatorContractError("operator plan receipt policy is unsupported")
    sha = _require_string(payload["repository_sha"], SHA_RE, "repository SHA")
    run_id = _require_string(payload["run_id"], DECIMAL_RE, "run ID")
    attempt = _require_string(payload["run_attempt"], ATTEMPT_RE, "run attempt")
    _require_string(payload["runner_group_id"], DECIMAL_RE, "runner group ID")
    expected_label = f"agi-libkrun-{sha}-r{run_id}-a{attempt}"
    expected_name = derive_runner_name(payload["repository"], sha, run_id, attempt)
    if (
        _require_string(payload["runner_label"], RUNNER_LABEL_RE, "runner label")
        != expected_label
    ):
        raise OperatorContractError("operator plan receipt runner label is invalid")
    if (
        _require_string(payload["runner_name"], RUNNER_NAME_RE, "runner name")
        != expected_name
    ):
        raise OperatorContractError("operator plan receipt runner name is invalid")
    for key in (
        "agi_workflow_sha256",
        "manifest_digest",
        "plan_digest",
        "test_scope_sha256",
        "ubuntu_workflow_sha256",
    ):
        _require_digest(payload[key], key)
    return payload


def create_plan_receipt(arguments: argparse.Namespace) -> None:
    plan_raw = _read_regular_file(arguments.plan, "dispatch plan", MAX_JSON_BYTES)
    checksum_raw = _read_regular_file(arguments.checksum, "plan checksum", 512)
    observed = hashlib.sha256(plan_raw).hexdigest()
    expected_checksum = f"{observed}  agi-dispatch-plan.json\n".encode("ascii")
    if checksum_raw != expected_checksum:
        raise OperatorContractError("plan checksum sidecar does not match")
    plan = _validate_plan_payload(_decode_canonical_json(plan_raw, "dispatch plan"))
    sha = _require_string(arguments.expected_repository_sha, SHA_RE, "expected SHA")
    run_id = _require_string(arguments.expected_run_id, DECIMAL_RE, "expected run ID")
    attempt = _require_string(
        arguments.expected_run_attempt, ATTEMPT_RE, "expected run attempt"
    )
    group_id = _require_string(
        arguments.runner_group_id, DECIMAL_RE, "runner group ID"
    )
    if plan["reviewed_commit_sha"] != sha:
        raise OperatorContractError("dispatch plan uses another reviewed commit")
    dispatch = plan["dispatch"]
    receipt = {
        "agi_workflow_sha256": dispatch["agi_workflow"]["sha256"],
        "manifest_digest": plan["cohort"]["manifest_sha256"],
        "plan_digest": plan["plan_sha256"],
        "publishable": False,
        "repository": REPOSITORY,
        "repository_sha": sha,
        "run_attempt": attempt,
        "run_id": run_id,
        "runner_group_id": group_id,
        "runner_group_name": RUNNER_GROUP,
        "runner_label": f"agi-libkrun-{sha}-r{run_id}-a{attempt}",
        "runner_name": derive_runner_name(REPOSITORY, sha, run_id, attempt),
        "schema": "arm-dashboard-agi-operator-plan",
        "test_scope_sha256": dispatch["test_scope_sha256"],
        "ubuntu_workflow_sha256": dispatch["ubuntu_workflow"]["sha256"],
        "version": 1,
    }
    _validate_plan_receipt(receipt)
    _write_new_json(arguments.output, receipt)


def _extract_lines(path: Path, keys: set[str], label: str) -> dict[str, str]:
    raw = _read_regular_file(path, label, MAX_LOG_BYTES)
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise OperatorContractError(f"{label} is not UTF-8 text") from error
    values: dict[str, list[str]] = {key: [] for key in keys}
    for line in lines:
        for key in keys:
            prefix = f"{key}="
            if line.startswith(prefix):
                values[key].append(line[len(prefix) :])
                break
    duplicates = [key for key, matches in values.items() if len(matches) != 1]
    if duplicates:
        raise OperatorContractError(
            f"{label} does not contain one exact value for: {', '.join(sorted(duplicates))}"
        )
    return {key: matches[0] for key, matches in values.items()}


PREPARATION_RECEIPT_KEYS = {
    "enrollment_receipt_path",
    "enrollment_receipt_sha256",
    "host_identity_digest",
    "plan_receipt_sha256",
    "publishable",
    "runner_group_id",
    "runner_group_name",
    "runner_label",
    "runner_name",
    "runner_registration_id",
    "schema",
    "source_cleanup_certificate_anchor",
    "status",
    "version",
}


def _validate_preparation_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    _require_keys(payload, PREPARATION_RECEIPT_KEYS, "preparation receipt")
    if (
        payload["schema"] != "arm-dashboard-agi-operator-preparation"
        or payload["version"] != 1
        or payload["status"] != "ready"
        or payload["runner_group_name"] != RUNNER_GROUP
        or payload["publishable"] is not False
    ):
        raise OperatorContractError("preparation receipt policy is unsupported")
    label = _require_string(payload["runner_label"], RUNNER_LABEL_RE, "runner label")
    _require_string(payload["runner_name"], RUNNER_NAME_RE, "runner name")
    registration_id = _require_string(
        payload["runner_registration_id"], DECIMAL_RE, "registration ID"
    )
    _require_string(payload["runner_group_id"], DECIMAL_RE, "runner group ID")
    for key in (
        "enrollment_receipt_sha256",
        "host_identity_digest",
        "plan_receipt_sha256",
        "source_cleanup_certificate_anchor",
    ):
        _require_digest(payload[key], key)
    expected_enrollment_path = (
        f"/var/lib/agi-libkrun-evidence/{label}-{registration_id}/"
        "enrollment-receipt.json"
    )
    if payload["enrollment_receipt_path"] != expected_enrollment_path:
        raise OperatorContractError("preparation receipt enrollment path is invalid")
    return payload


def create_preparation_receipt(arguments: argparse.Namespace) -> None:
    plan_payload, plan_raw = _read_canonical_json(
        arguments.plan_receipt, "operator plan receipt"
    )
    plan = _validate_plan_receipt(plan_payload)
    keys = {
        "enrollment_receipt_path",
        "enrollment_receipt_sha256",
        "ephemeral_runner_status",
        "host_identity_digest",
        "runner_group_id",
        "runner_group_name",
        "runner_label",
        "runner_name",
        "runner_registration_id",
        "source_cleanup_certificate_anchor",
    }
    values = _extract_lines(arguments.log, keys, "preparation log")
    if (
        values["ephemeral_runner_status"] != "ready"
        or values["runner_name"] != plan["runner_name"]
        or values["runner_label"] != plan["runner_label"]
        or values["runner_group_name"] != RUNNER_GROUP
        or values["runner_group_id"] != plan["runner_group_id"]
    ):
        raise OperatorContractError("preparation output contradicts the plan receipt")
    registration_id = _require_string(
        values["runner_registration_id"], DECIMAL_RE, "registration ID"
    )
    expected_path = (
        f"/var/lib/agi-libkrun-evidence/{plan['runner_label']}-"
        f"{registration_id}/enrollment-receipt.json"
    )
    if values["enrollment_receipt_path"] != expected_path:
        raise OperatorContractError("preparation enrollment path is not canonical")
    for key in (
        "enrollment_receipt_sha256",
        "host_identity_digest",
        "source_cleanup_certificate_anchor",
    ):
        _require_digest(values[key], key)
    plan_digest = hashlib.sha256(plan_raw).hexdigest()
    receipt = {
        "enrollment_receipt_path": expected_path,
        "enrollment_receipt_sha256": values["enrollment_receipt_sha256"],
        "host_identity_digest": values["host_identity_digest"],
        "plan_receipt_sha256": plan_digest,
        "publishable": False,
        "runner_group_id": plan["runner_group_id"],
        "runner_group_name": RUNNER_GROUP,
        "runner_label": plan["runner_label"],
        "runner_name": plan["runner_name"],
        "runner_registration_id": registration_id,
        "schema": "arm-dashboard-agi-operator-preparation",
        "source_cleanup_certificate_anchor": values[
            "source_cleanup_certificate_anchor"
        ],
        "status": "ready",
        "version": 1,
    }
    _validate_preparation_receipt(receipt)
    _write_new_json(arguments.output, receipt)


FINALIZATION_RECEIPT_KEYS = {
    "cleanup_attestation_path",
    "cleanup_attestation_sha256",
    "enrollment_receipt_sha256",
    "expected_bundle_sha256",
    "host_identity_digest",
    "plan_receipt_sha256",
    "preparation_receipt_sha256",
    "publishable",
    "runner_group_id",
    "runner_group_name",
    "runner_label",
    "runner_name",
    "runner_registration_id",
    "schema",
    "source_cleanup_certificate_anchor",
    "source_cleanup_certificate_sha256",
    "status",
    "version",
}
CLEANUP_ONLY_RECEIPT_KEYS = (
    FINALIZATION_RECEIPT_KEYS - {"expected_bundle_sha256"}
) | {"run_conclusion"}


def _validate_lifecycle_receipt_fields(payload: dict[str, Any]) -> None:
    _require_string(payload["runner_name"], RUNNER_NAME_RE, "runner name")
    _require_string(payload["runner_label"], RUNNER_LABEL_RE, "runner label")
    _require_string(payload["runner_registration_id"], DECIMAL_RE, "registration ID")
    _require_string(payload["runner_group_id"], DECIMAL_RE, "runner group ID")
    for key in (
        "cleanup_attestation_sha256",
        "enrollment_receipt_sha256",
        "host_identity_digest",
        "plan_receipt_sha256",
        "preparation_receipt_sha256",
        "source_cleanup_certificate_anchor",
        "source_cleanup_certificate_sha256",
    ):
        _require_digest(payload[key], key)
    cleanup_path = payload["cleanup_attestation_path"]
    if (
        not isinstance(cleanup_path, str)
        or ABSOLUTE_JSON_PATH_RE.fullmatch(cleanup_path) is None
        or "/../" in cleanup_path
        or "/./" in cleanup_path
        or "//" in cleanup_path
    ):
        raise OperatorContractError("lifecycle receipt cleanup path is invalid")


def _validate_finalization_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    _require_keys(payload, FINALIZATION_RECEIPT_KEYS, "finalization receipt")
    if (
        payload["schema"] != "arm-dashboard-agi-operator-finalization"
        or payload["version"] != 1
        or payload["status"] != "verified"
        or payload["runner_group_name"] != RUNNER_GROUP
        or payload["publishable"] is not False
    ):
        raise OperatorContractError("finalization receipt policy is unsupported")
    _validate_lifecycle_receipt_fields(payload)
    _require_digest(payload["expected_bundle_sha256"], "expected bundle digest")
    return payload


def _validate_cleanup_only_receipt(payload: dict[str, Any]) -> dict[str, Any]:
    _require_keys(payload, CLEANUP_ONLY_RECEIPT_KEYS, "cleanup-only receipt")
    if (
        payload["schema"] != "arm-dashboard-agi-operator-cleanup-only"
        or payload["version"] != 1
        or payload["status"] != "cleanup-verified-no-comparison"
        or payload["runner_group_name"] != RUNNER_GROUP
        or payload["publishable"] is not False
        or payload["run_conclusion"] not in NON_SUCCESS_CONCLUSIONS
    ):
        raise OperatorContractError("cleanup-only receipt policy is unsupported")
    _validate_lifecycle_receipt_fields(payload)
    return payload


def _validated_lifecycle(arguments: argparse.Namespace) -> dict[str, Any]:
    plan_payload, plan_raw = _read_canonical_json(
        arguments.plan_receipt, "operator plan receipt"
    )
    plan = _validate_plan_receipt(plan_payload)
    preparation_payload, preparation_raw = _read_canonical_json(
        arguments.preparation_receipt, "preparation receipt"
    )
    preparation = _validate_preparation_receipt(preparation_payload)
    expected_plan_receipt_sha = hashlib.sha256(plan_raw).hexdigest()
    if (
        preparation["plan_receipt_sha256"] != expected_plan_receipt_sha
        or preparation["runner_name"] != plan["runner_name"]
        or preparation["runner_label"] != plan["runner_label"]
        or preparation["runner_group_id"] != plan["runner_group_id"]
        or preparation["runner_group_name"] != plan["runner_group_name"]
    ):
        raise OperatorContractError("preparation receipt is bound to another plan")
    values = _extract_lines(
        arguments.log,
        {
            "cleanup_attestation_path",
            "cleanup_attestation_retirement",
            "cleanup_attestation_sha256",
            "enrollment_receipt_sha256",
            "host_cleanup",
            "host_identity_digest",
            "permanent_runner_recovery",
            "remote_runner_absence",
            "runner_group_id",
            "runner_group_identity",
            "runner_group_name",
            "runner_label",
            "runner_name",
            "runner_registration_id",
            "source_cleanup_certificate_anchor",
            "source_cleanup_certificate_sha256",
        },
        "finalization log",
    )
    if (
        values["permanent_runner_recovery"] != "verified"
        or values["runner_group_identity"] != "verified"
        or values["host_cleanup"] != "verified"
        or values["remote_runner_absence"] != "verified"
        or values["cleanup_attestation_retirement"] != "verified"
    ):
        raise OperatorContractError("finalizer did not verify every lifecycle boundary")
    expected_values = {
        "enrollment_receipt_sha256": preparation["enrollment_receipt_sha256"],
        "host_identity_digest": preparation["host_identity_digest"],
        "runner_group_id": plan["runner_group_id"],
        "runner_group_name": RUNNER_GROUP,
        "runner_label": plan["runner_label"],
        "runner_name": plan["runner_name"],
        "runner_registration_id": preparation["runner_registration_id"],
        "source_cleanup_certificate_anchor": preparation[
            "source_cleanup_certificate_anchor"
        ],
    }
    for key, expected in expected_values.items():
        if values[key] != expected:
            raise OperatorContractError(f"finalization output contradicts {key}")
    cleanup, cleanup_raw = _read_canonical_json(
        arguments.cleanup_attestation, "cleanup attestation"
    )
    observed_cleanup_sha = hashlib.sha256(cleanup_raw).hexdigest()
    if (
        values["cleanup_attestation_path"] != str(arguments.cleanup_attestation)
        or values["cleanup_attestation_sha256"] != observed_cleanup_sha
        or cleanup.get("source_cleanup_certificate_sha256")
        != values["source_cleanup_certificate_sha256"]
        or cleanup.get("host_identity_digest") != preparation["host_identity_digest"]
        or cleanup.get("runner_registration_id")
        != preparation["runner_registration_id"]
    ):
        raise OperatorContractError("cleanup attestation contradicts finalization output")
    preparation_receipt_sha = hashlib.sha256(preparation_raw).hexdigest()
    return {
        "cleanup_attestation_path": str(arguments.cleanup_attestation),
        "cleanup_attestation_sha256": observed_cleanup_sha,
        "enrollment_receipt_sha256": preparation["enrollment_receipt_sha256"],
        "host_identity_digest": preparation["host_identity_digest"],
        "plan_receipt_sha256": expected_plan_receipt_sha,
        "preparation_receipt_sha256": preparation_receipt_sha,
        "publishable": False,
        "runner_group_id": plan["runner_group_id"],
        "runner_group_name": RUNNER_GROUP,
        "runner_label": plan["runner_label"],
        "runner_name": plan["runner_name"],
        "runner_registration_id": preparation["runner_registration_id"],
        "source_cleanup_certificate_anchor": preparation[
            "source_cleanup_certificate_anchor"
        ],
        "source_cleanup_certificate_sha256": values[
            "source_cleanup_certificate_sha256"
        ],
    }


def create_finalization_receipt(arguments: argparse.Namespace) -> None:
    receipt = {
        **_validated_lifecycle(arguments),
        "expected_bundle_sha256": _require_digest(
            arguments.expected_bundle_sha256, "expected bundle digest"
        ),
        "schema": "arm-dashboard-agi-operator-finalization",
        "status": "verified",
        "version": 1,
    }
    _validate_finalization_receipt(receipt)
    _write_new_json(arguments.output, receipt)


def create_cleanup_only_receipt(arguments: argparse.Namespace) -> None:
    conclusion = arguments.run_conclusion
    if conclusion not in NON_SUCCESS_CONCLUSIONS:
        raise OperatorContractError("cleanup-only receipt requires a failed run")
    receipt = {
        **_validated_lifecycle(arguments),
        "run_conclusion": conclusion,
        "schema": "arm-dashboard-agi-operator-cleanup-only",
        "status": "cleanup-verified-no-comparison",
        "version": 1,
    }
    _validate_cleanup_only_receipt(receipt)
    _write_new_json(arguments.output, receipt)


def read_field(arguments: argparse.Namespace) -> None:
    payload = _parse_canonical_json(arguments.receipt, "operator receipt")
    schema = payload.get("schema")
    validators = {
        "arm-dashboard-agi-operator-plan": _validate_plan_receipt,
        "arm-dashboard-agi-operator-preparation": _validate_preparation_receipt,
        "arm-dashboard-agi-operator-finalization": _validate_finalization_receipt,
        "arm-dashboard-agi-operator-cleanup-only": _validate_cleanup_only_receipt,
    }
    validator = validators.get(schema)
    if validator is None:
        raise OperatorContractError("operator receipt schema is unsupported")
    validated = validator(payload)
    if arguments.name not in validated:
        raise OperatorContractError("requested field is not in this receipt")
    value = validated[arguments.name]
    if not isinstance(value, (str, int, bool)):
        raise OperatorContractError("requested field is not scalar")
    if isinstance(value, bool):
        print("true" if value else "false")
    else:
        print(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="create a validated plan receipt")
    plan.add_argument("--plan", type=Path, required=True)
    plan.add_argument("--checksum", type=Path, required=True)
    plan.add_argument("--expected-repository-sha", required=True)
    plan.add_argument("--expected-run-id", required=True)
    plan.add_argument("--expected-run-attempt", required=True)
    plan.add_argument("--runner-group-id", required=True)
    plan.add_argument("--output", type=Path, required=True)
    plan.set_defaults(handler=create_plan_receipt)

    preparation = commands.add_parser(
        "preparation", help="create a validated preparation receipt"
    )
    preparation.add_argument("--log", type=Path, required=True)
    preparation.add_argument("--plan-receipt", type=Path, required=True)
    preparation.add_argument("--output", type=Path, required=True)
    preparation.set_defaults(handler=create_preparation_receipt)

    finalization = commands.add_parser(
        "finalization", help="create a validated finalization receipt"
    )
    finalization.add_argument("--log", type=Path, required=True)
    finalization.add_argument("--plan-receipt", type=Path, required=True)
    finalization.add_argument("--preparation-receipt", type=Path, required=True)
    finalization.add_argument("--cleanup-attestation", type=Path, required=True)
    finalization.add_argument("--expected-bundle-sha256", required=True)
    finalization.add_argument("--output", type=Path, required=True)
    finalization.set_defaults(handler=create_finalization_receipt)

    cleanup_only = commands.add_parser(
        "cleanup-only", help="create a lifecycle receipt for an unsuccessful run"
    )
    cleanup_only.add_argument("--log", type=Path, required=True)
    cleanup_only.add_argument("--plan-receipt", type=Path, required=True)
    cleanup_only.add_argument("--preparation-receipt", type=Path, required=True)
    cleanup_only.add_argument("--cleanup-attestation", type=Path, required=True)
    cleanup_only.add_argument("--run-conclusion", required=True)
    cleanup_only.add_argument("--output", type=Path, required=True)
    cleanup_only.set_defaults(handler=create_cleanup_only_receipt)

    field = commands.add_parser("field", help="read one validated scalar field")
    field.add_argument("--receipt", type=Path, required=True)
    field.add_argument("--name", required=True)
    field.set_defaults(handler=read_field)
    return parser


def main() -> int:
    arguments = _parser().parse_args()
    try:
        arguments.handler(arguments)
    except (OSError, OperatorContractError) as error:
        print(f"Operator contract rejected: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
