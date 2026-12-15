#!/usr/bin/env python3
"""Compare one Ubuntu 24.04 result with one AGI Ubuntu 26.04 sidecar.

The comparator reports evidence equivalence only.  It never decides whether a
result may be published.  Inputs are deliberately closed schemas: malformed,
ambiguous, duplicated, or extended JSON is rejected rather than normalized.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


PACKAGE_RESULT_SCHEMA = "arm-dashboard-package-comparison-result"
AGI_SIDECAR_SCHEMA = "arm-dashboard-agi-sidecar-result"
COMPARISON_SCHEMA = "arm-dashboard-agi-comparison"
COMPARISON_BINDING_SCHEMA = "arm-dashboard-agi-comparison-binding"
SCHEMA_VERSION = 1
CONTRACT_VERSION = "2.0"
TRUSTED_REPOSITORY = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
MAX_INPUT_BYTES = 1_048_576
MAX_JSON_DEPTH = 32
MAX_JSON_NODES = 20_000

CLASSIFICATIONS = frozenset(
    {
        "parity",
        "expected_os_delta",
        "agi_only_failure",
        "infrastructure_limited",
        "incomparable",
    }
)

_INPUT_KEYS = frozenset({"schema", "version", "result"})
_AGI_INPUT_KEYS = _INPUT_KEYS | {"attestation"}
_RESULT_KEYS = frozenset(
    {
        "contract_version",
        "package_slug",
        "package_name",
        "package_version",
        "run_status",
        "badge_status",
        "core_failed",
        "tests_passed",
        "tests_failed",
        "tests_skipped",
        "duration_seconds",
        "test_statuses",
        "regression_status",
        "regression_decision",
        "regression_result",
        "regression_comparison",
        "regression_current_version",
        "regression_latest_version",
        "regression_next_installed_version",
        "run_id",
        "run_attempt",
        "job_name",
        "dashboard_link",
        "timestamp",
        "repository_sha",
        "workflow_digest",
        "test_scope_digest",
    }
)
_TEST_STATUS_KEYS = frozenset(f"test{ordinal}" for ordinal in range(1, 7))
_ATTESTATION_KEYS = frozenset(
    {
        "execution_lane",
        "os",
        "kernel",
        "cpu",
        "runner",
        "cohort",
        "cleanup",
        "repository_sha",
        "workflow_digest",
        "test_scope_digest",
        "infrastructure_status",
        "expected_os_delta",
        "publishable",
    }
)
_OS_KEYS = frozenset({"id", "version_id"})
_KERNEL_KEYS = frozenset({"release", "architecture"})
_CPU_KEYS = frozenset({"architecture", "model_name"})
_RUNNER_KEYS = frozenset({"name", "label", "ephemeral"})
_COHORT_KEYS = frozenset({"id", "manifest_digest"})
_CLEANUP_KEYS = frozenset({"status", "certificate_digest"})
_EXPECTED_DELTA_KEYS = frozenset({"status", "reason"})

_SLUG_RE = re.compile(
    r"\A[A-Za-z0-9](?:[A-Za-z0-9_-]{0,98}[A-Za-z0-9])?\Z", re.ASCII
)
_IDENTITY_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}\Z", re.ASCII)
_RUNNER_NAME_RE = re.compile(r"\Aagi-libkrun-v1-[0-9a-f]{48}\Z", re.ASCII)
_RUNNER_LABEL_RE = re.compile(
    r"\Aagi-libkrun-([0-9a-f]{40})-r([1-9][0-9]{0,19})-a([1-9][0-9]{0,5})\Z",
    re.ASCII,
)
_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z", re.ASCII)
_DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_DECIMAL_RE = re.compile(r"\A[1-9][0-9]*\Z", re.ASCII)
_TIMESTAMP_RE = re.compile(
    r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z",
    re.ASCII,
)

_NOT_APPLICABLE_DECISIONS = frozenset(
    {
        "current_is_latest_stable",
        "no_newer_stable_available",
        "not_applicable_package_manager",
    }
)
_DEFERRED_DECISIONS = frozenset(
    {
        "arm64_desktop_artifact_unavailable",
        "manual_review_needed",
        "metadata_review_required",
        "next_lookup_deferred",
        "no_public_arm64_candidate",
        "runtime_validation_infrastructure_failure",
        "runtime_validation_not_automated",
        "upgrade_candidate_available",
    }
)
_BASELINE_DECISIONS = frozenset({"baseline_failed", "baseline_install_failed"})
_PASSED_DECISIONS = frozenset(
    {
        "limited_cpu_smoke_validated",
        "next_bundle_validated",
        "next_image_validated",
        "next_install_validated",
        "next_source_preflight_validated",
        "validated_next_release",
        "validated_next_release_metadata",
    }
)
_FAILED_DECISIONS = frozenset(
    {
        "install_failed",
        "limited_cpu_smoke_failed",
        "next_artifact_validation_failed",
        "next_bundle_failed",
        "next_download_failed",
        "next_image_download_failed",
        "next_image_failed",
        "next_image_load_failed",
        "next_image_unknown",
        "next_install_blocked_java_runtime",
        "next_install_blocked_non_arm64_release_assets",
        "next_install_failed",
        "next_install_or_version_mismatch",
        "next_lookup_failed",
        "next_regression_failed",
        "next_runtime_failed",
        "next_source_preflight_failed",
    }
)


class ComparisonError(ValueError):
    """Input evidence does not satisfy the comparison contract."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ComparisonError(f"JSON contains duplicate key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ComparisonError(f"JSON contains unsupported constant {value!r}")


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ComparisonError(f"{label} must be an object")
    return value


def _exact_keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = frozenset(value)
    if actual != expected:
        raise ComparisonError(
            f"{label} has missing or unexpected keys: "
            f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )


def _text(
    value: object,
    label: str,
    *,
    minimum: int = 1,
    maximum: int = 4_096,
) -> str:
    if not isinstance(value, str):
        raise ComparisonError(f"{label} must be text")
    if value != value.strip():
        raise ComparisonError(f"{label} must not have surrounding whitespace")
    if unicodedata.normalize("NFC", value) != value:
        raise ComparisonError(f"{label} must use NFC Unicode normalization")
    if not minimum <= len(value) <= maximum:
        raise ComparisonError(
            f"{label} length must be between {minimum} and {maximum} characters"
        )
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ComparisonError(f"{label} contains a control character")
    return value


def _nonnegative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ComparisonError(f"{label} must be a non-negative integer")
    return value


def _canonical_decimal(value: object, label: str) -> str:
    text = _text(value, label, maximum=20)
    if _DECIMAL_RE.fullmatch(text) is None:
        raise ComparisonError(f"{label} must be a canonical positive decimal string")
    return text


def _runner_contract_components(
    repository: object,
    repository_sha: object,
    run_id: object,
    run_attempt: object,
) -> tuple[str, str, str, str]:
    trusted_repository = _text(repository, "runner repository", maximum=200)
    if trusted_repository != TRUSTED_REPOSITORY:
        raise ComparisonError("runner repository is outside the trusted boundary")
    return (
        trusted_repository,
        _digest(repository_sha, "runner repository SHA", sha1=True),
        _canonical_decimal(run_id, "runner run ID"),
        _canonical_decimal(run_attempt, "runner run attempt"),
    )


def derive_runner_name(
    repository: object,
    repository_sha: object,
    run_id: object,
    run_attempt: object,
) -> str:
    """Derive the bounded GitHub runner display name for one trusted run."""

    trusted_repository, trusted_sha, trusted_run_id, trusted_attempt = (
        _runner_contract_components(
            repository,
            repository_sha,
            run_id,
            run_attempt,
        )
    )
    digest = hashlib.sha256(
        b"arm-dashboard-agi-runner-name-v1\0"
        + trusted_repository.encode("ascii")
        + b"\0"
        + trusted_sha.encode("ascii")
        + b"\0"
        + trusted_run_id.encode("ascii")
        + b"\0"
        + trusted_attempt.encode("ascii")
    ).hexdigest()
    runner_name = f"agi-libkrun-v1-{digest[:48]}"
    if _RUNNER_NAME_RE.fullmatch(runner_name) is None or len(runner_name) > 64:
        raise AssertionError("derived runner name violates the internal contract")
    return runner_name


def derive_runner_label(
    repository: object,
    repository_sha: object,
    run_id: object,
    run_attempt: object,
) -> str:
    """Derive the full routing label for one trusted run."""

    _, trusted_sha, trusted_run_id, trusted_attempt = _runner_contract_components(
        repository,
        repository_sha,
        run_id,
        run_attempt,
    )
    runner_label = (
        f"agi-libkrun-{trusted_sha}-r{trusted_run_id}-a{trusted_attempt}"
    )
    if _RUNNER_LABEL_RE.fullmatch(runner_label) is None:
        raise AssertionError("derived runner label violates the internal contract")
    return runner_label


def _digest(value: object, label: str, *, sha1: bool = False) -> str:
    text = _text(value, label, maximum=64)
    pattern = _SHA_RE if sha1 else _DIGEST_RE
    if pattern.fullmatch(text) is None:
        expected = "40-character commit SHA" if sha1 else "64-character SHA-256"
        raise ComparisonError(f"{label} must be a lowercase {expected}")
    return text


def _utc_timestamp(value: object, label: str) -> tuple[str, datetime]:
    text = _text(value, label, maximum=20)
    if _TIMESTAMP_RE.fullmatch(text) is None:
        raise ComparisonError(f"{label} must be UTC RFC3339 seconds")
    try:
        instant = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except ValueError as error:
        raise ComparisonError(
            f"{label} must be a real UTC RFC3339 timestamp"
        ) from error
    return text, instant


def _approved_delta_allowlist(value: object) -> frozenset[str]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ComparisonError("approved OS-delta reasons must be a sequence")
    if len(value) > 32:
        raise ComparisonError("approved OS-delta reasons exceed the maximum count")
    reasons = [
        _text(
            item,
            f"approved OS-delta reason {index + 1}",
            minimum=20,
            maximum=1_024,
        )
        for index, item in enumerate(value)
    ]
    if len(reasons) != len(set(reasons)):
        raise ComparisonError("approved OS-delta reasons must be unique")
    return frozenset(reasons)


def _walk_json(value: object, *, depth: int = 0) -> int:
    if depth > MAX_JSON_DEPTH:
        raise ComparisonError("JSON exceeds the maximum nesting depth")
    count = 1
    if isinstance(value, Mapping):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ComparisonError("JSON object keys must be text")
            count += _walk_json(child, depth=depth + 1)
    elif isinstance(value, list):
        for child in value:
            count += _walk_json(child, depth=depth + 1)
    return count


def parse_json_bytes(raw: bytes, label: str) -> object:
    if not raw or len(raw) > MAX_INPUT_BYTES:
        raise ComparisonError(
            f"{label} must contain between 1 and {MAX_INPUT_BYTES} bytes"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ComparisonError(f"{label} is not valid UTF-8") from error
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except ComparisonError:
        raise
    except json.JSONDecodeError as error:
        raise ComparisonError(f"{label} is not valid JSON: {error.msg}") from error
    if _walk_json(payload) > MAX_JSON_NODES:
        raise ComparisonError(f"{label} exceeds the maximum JSON node count")
    return payload


def verify_readback(descriptor: int, raw: bytes | bytearray, label: str) -> None:
    # Same-size rewrites on tmpfs can share both timestamps with the original.
    offset = 0
    while offset < len(raw):
        try:
            chunk = os.pread(descriptor, min(65_536, len(raw) - offset), offset)
        except OSError as error:
            raise ComparisonError(f"cannot recheck {label}") from error
        if not chunk or chunk != raw[offset : offset + len(chunk)]:
            raise ComparisonError(f"{label} changed while it was being read")
        offset += len(chunk)


def _read_json_bytes(path: Path, label: str) -> bytes:
    raw_path = os.fspath(path)
    if not raw_path or "\x00" in raw_path:
        raise ComparisonError(f"{label} path is invalid")
    safe_path = Path(os.path.abspath(raw_path))
    current = Path(safe_path.anchor)
    for component in safe_path.parts[1:-1]:
        current /= component
        try:
            ancestor_status = os.lstat(current)
        except OSError as error:
            raise ComparisonError(
                f"cannot inspect {label} parent directory"
            ) from error
        if stat.S_ISLNK(ancestor_status.st_mode):
            raise ComparisonError(
                f"{label} parent directories must not be symlinks"
            )
        if not stat.S_ISDIR(ancestor_status.st_mode):
            raise ComparisonError(
                f"{label} parent path must contain only directories"
            )
    path = safe_path
    try:
        path_status = os.lstat(path)
    except OSError as error:
        raise ComparisonError(f"cannot read {label}: {error}") from error
    if not stat.S_ISREG(path_status.st_mode):
        raise ComparisonError(f"{label} must be a regular file")
    if not 1 <= path_status.st_size <= MAX_INPUT_BYTES:
        raise ComparisonError(
            f"{label} must contain between 1 and {MAX_INPUT_BYTES} bytes"
        )

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        raise ComparisonError(f"cannot read {label}: {error}") from error

    try:
        opened_status = os.fstat(descriptor)
        if not stat.S_ISREG(opened_status.st_mode):
            raise ComparisonError(f"{label} must be a regular file")
        if (opened_status.st_dev, opened_status.st_ino) != (
            path_status.st_dev,
            path_status.st_ino,
        ):
            raise ComparisonError(f"{label} changed while it was being opened")
        if not 1 <= opened_status.st_size <= MAX_INPUT_BYTES:
            raise ComparisonError(
                f"{label} must contain between 1 and {MAX_INPUT_BYTES} bytes"
            )

        raw = bytearray()
        while len(raw) <= MAX_INPUT_BYTES:
            chunk = os.read(
                descriptor,
                min(65_536, MAX_INPUT_BYTES + 1 - len(raw)),
            )
            if not chunk:
                break
            raw.extend(chunk)

        verify_readback(descriptor, raw, label)
        final_opened_status = os.fstat(descriptor)
        try:
            final_path_status = os.lstat(path)
        except OSError as error:
            raise ComparisonError(
                f"{label} changed while it was being read: {error}"
            ) from error

        stable_fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_nlink",
            "st_uid",
            "st_gid",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        opened_state = tuple(getattr(opened_status, field) for field in stable_fields)
        final_opened_state = tuple(
            getattr(final_opened_status, field) for field in stable_fields
        )
        final_path_state = tuple(
            getattr(final_path_status, field) for field in stable_fields
        )
        if (
            not stat.S_ISREG(final_opened_status.st_mode)
            or not stat.S_ISREG(final_path_status.st_mode)
            or opened_state != final_opened_state
            or final_opened_state != final_path_state
            or len(raw) != opened_status.st_size
        ):
            raise ComparisonError(f"{label} changed while it was being read")
        if not 1 <= final_opened_status.st_size <= MAX_INPUT_BYTES:
            raise ComparisonError(
                f"{label} must contain between 1 and {MAX_INPUT_BYTES} bytes"
            )
    except OSError as error:
        raise ComparisonError(f"cannot read {label}: {error}") from error
    finally:
        os.close(descriptor)
    return bytes(raw)


def load_json(path: Path, label: str) -> object:
    return parse_json_bytes(_read_json_bytes(path, label), label)


def _decision_group(decision: str) -> str:
    if decision in _NOT_APPLICABLE_DECISIONS:
        return "not_applicable"
    if decision in _DEFERRED_DECISIONS:
        return "deferred"
    if decision in _BASELINE_DECISIONS:
        return "baseline"
    if decision in _PASSED_DECISIONS:
        return "passed"
    if decision in _FAILED_DECISIONS:
        return "failed"
    raise ComparisonError(f"unapproved regression decision: {decision!r}")


def _validate_result(payload: object, label: str) -> dict[str, Any]:
    result = _mapping(payload, label)
    _exact_keys(result, _RESULT_KEYS, label)
    if result["contract_version"] != CONTRACT_VERSION:
        raise ComparisonError(f"{label}.contract_version must be {CONTRACT_VERSION!r}")

    slug = _text(result["package_slug"], f"{label}.package_slug", maximum=100)
    if _SLUG_RE.fullmatch(slug) is None:
        raise ComparisonError(f"{label}.package_slug is not canonical")
    package_name = _text(
        result["package_name"], f"{label}.package_name", maximum=200
    )
    package_version = _text(
        result["package_version"], f"{label}.package_version", maximum=200
    )
    if package_version.lower() in {"unknown", "n/a", "na", "none", "null"}:
        raise ComparisonError(f"{label}.package_version must not be a placeholder")

    run_status = _text(result["run_status"], f"{label}.run_status", maximum=16)
    if run_status not in {"success", "failure"}:
        raise ComparisonError(f"{label}.run_status is unsupported")
    badge_status = _text(
        result["badge_status"], f"{label}.badge_status", maximum=16
    )
    if badge_status not in {"passing", "failing"}:
        raise ComparisonError(f"{label}.badge_status is unsupported")

    test_statuses = _mapping(result["test_statuses"], f"{label}.test_statuses")
    _exact_keys(test_statuses, _TEST_STATUS_KEYS, f"{label}.test_statuses")
    statuses: list[str] = []
    for ordinal in range(1, 7):
        status = _text(
            test_statuses[f"test{ordinal}"],
            f"{label}.test_statuses.test{ordinal}",
            maximum=16,
        )
        allowed = {"passed", "failed"} if ordinal <= 5 else {
            "passed",
            "failed",
            "skipped",
        }
        if status not in allowed:
            raise ComparisonError(
                f"{label}.test_statuses.test{ordinal} has unsupported value {status!r}"
            )
        statuses.append(status)

    counters = {
        "passed": _nonnegative_int(result["tests_passed"], f"{label}.tests_passed"),
        "failed": _nonnegative_int(result["tests_failed"], f"{label}.tests_failed"),
        "skipped": _nonnegative_int(result["tests_skipped"], f"{label}.tests_skipped"),
        "core_failed": _nonnegative_int(result["core_failed"], f"{label}.core_failed"),
    }
    derived = {
        "passed": statuses.count("passed"),
        "failed": statuses.count("failed"),
        "skipped": statuses.count("skipped"),
        "core_failed": statuses[:5].count("failed"),
    }
    if counters != derived:
        raise ComparisonError(
            f"{label} counters contradict the six test statuses: "
            f"declared={counters}, derived={derived}"
        )
    duration_seconds = _nonnegative_int(
        result["duration_seconds"], f"{label}.duration_seconds"
    )

    decision = _text(
        result["regression_decision"],
        f"{label}.regression_decision",
        maximum=80,
    )
    group = _decision_group(decision)
    expected_test6 = {
        "passed": "passed",
        "failed": "failed",
        "deferred": "skipped",
        "not_applicable": "skipped",
        "baseline": "skipped",
    }[group]
    if statuses[5] != expected_test6:
        raise ComparisonError(
            f"{label} Test 6 status contradicts decision {decision!r}"
        )
    if derived["core_failed"]:
        if group != "baseline":
            raise ComparisonError(
                f"{label} baseline failures require a baseline regression decision"
            )
        allowed_regression_statuses = {"skipped"}
        normalized_regression_status = "skipped"
        expected_run_status = "failure"
    else:
        if group == "baseline":
            raise ComparisonError(
                f"{label} baseline regression decision contradicts passing Tests 1-5"
            )
        allowed_regression_statuses = {
            "passed": {"passed"},
            "failed": {"failed"},
            "deferred": {"deferred", "skipped"},
            "not_applicable": {"not_applicable", "skipped"},
        }[group]
        normalized_regression_status = group
        expected_run_status = "failure" if group == "failed" else "success"
    regression_status = _text(
        result["regression_status"], f"{label}.regression_status", maximum=32
    )
    if regression_status not in allowed_regression_statuses:
        raise ComparisonError(
            f"{label}.regression_status contradicts its Test 6 decision"
        )
    if run_status != expected_run_status:
        raise ComparisonError(f"{label}.run_status contradicts the six-test evidence")
    expected_badge = "passing" if expected_run_status == "success" else "failing"
    if badge_status != expected_badge:
        raise ComparisonError(f"{label}.badge_status contradicts the six-test evidence")

    regression_current = _text(
        result["regression_current_version"],
        f"{label}.regression_current_version",
        maximum=200,
    )
    if regression_current != package_version:
        raise ComparisonError(
            f"{label}.regression_current_version contradicts package_version"
        )
    regression_latest = _text(
        result["regression_latest_version"],
        f"{label}.regression_latest_version",
        maximum=200,
    )
    regression_next = _text(
        result["regression_next_installed_version"],
        f"{label}.regression_next_installed_version",
        maximum=200,
    )
    regression_result = _text(
        result["regression_result"],
        f"{label}.regression_result",
        minimum=20,
        maximum=1_024,
    )
    regression_comparison = _text(
        result["regression_comparison"],
        f"{label}.regression_comparison",
        minimum=20,
        maximum=4_096,
    )

    run_id = _canonical_decimal(result["run_id"], f"{label}.run_id")
    run_attempt = _canonical_decimal(result["run_attempt"], f"{label}.run_attempt")
    job_name = _text(result["job_name"], f"{label}.job_name", maximum=300)
    dashboard_link = _text(
        result["dashboard_link"], f"{label}.dashboard_link", maximum=300
    )
    if dashboard_link != f"/linux/opensource_packages/{slug}":
        raise ComparisonError(f"{label}.dashboard_link is not canonical")
    timestamp, _ = _utc_timestamp(result["timestamp"], f"{label}.timestamp")

    return {
        "contract_version": CONTRACT_VERSION,
        "package_slug": slug,
        "package_name": package_name,
        "package_version": package_version,
        "run_status": run_status,
        "badge_status": badge_status,
        "core_failed": derived["core_failed"],
        "tests_passed": derived["passed"],
        "tests_failed": derived["failed"],
        "tests_skipped": derived["skipped"],
        "duration_seconds": duration_seconds,
        "test_statuses": {
            f"test{ordinal}": status
            for ordinal, status in enumerate(statuses, start=1)
        },
        "regression_status": normalized_regression_status,
        "regression_decision": decision,
        "regression_result": regression_result,
        "regression_comparison": regression_comparison,
        "regression_current_version": regression_current,
        "regression_latest_version": regression_latest,
        "regression_next_installed_version": regression_next,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "job_name": job_name,
        "dashboard_link": dashboard_link,
        "timestamp": timestamp,
        "repository_sha": _digest(
            result["repository_sha"], f"{label}.repository_sha", sha1=True
        ),
        "workflow_digest": _digest(
            result["workflow_digest"], f"{label}.workflow_digest"
        ),
        "test_scope_digest": _digest(
            result["test_scope_digest"], f"{label}.test_scope_digest"
        ),
    }


def _validate_attestation(payload: object, result: Mapping[str, Any]) -> dict[str, Any]:
    attestation = _mapping(payload, "AGI attestation")
    _exact_keys(attestation, _ATTESTATION_KEYS, "AGI attestation")
    if attestation["execution_lane"] != "agi-ubuntu-26.04":
        raise ComparisonError("AGI attestation execution_lane is unsupported")

    os_identity = _mapping(attestation["os"], "AGI attestation.os")
    _exact_keys(os_identity, _OS_KEYS, "AGI attestation.os")
    if dict(os_identity) != {"id": "ubuntu", "version_id": "26.04"}:
        raise ComparisonError("AGI attestation must identify Ubuntu 26.04 exactly")

    kernel = _mapping(attestation["kernel"], "AGI attestation.kernel")
    _exact_keys(kernel, _KERNEL_KEYS, "AGI attestation.kernel")
    kernel_release = _text(
        kernel["release"], "AGI attestation.kernel.release", maximum=200
    )
    if kernel_release.lower() in {"unknown", "n/a", "none", "null"}:
        raise ComparisonError("AGI kernel release must not be a placeholder")
    if kernel["architecture"] != "aarch64":
        raise ComparisonError("AGI kernel architecture must be aarch64")

    cpu = _mapping(attestation["cpu"], "AGI attestation.cpu")
    _exact_keys(cpu, _CPU_KEYS, "AGI attestation.cpu")
    if cpu["architecture"] != "aarch64":
        raise ComparisonError("AGI CPU architecture must be aarch64")
    cpu_model = _text(cpu["model_name"], "AGI attestation.cpu.model_name", maximum=200)
    if cpu_model.lower() in {"unknown", "n/a", "none", "null"}:
        raise ComparisonError("AGI CPU model must not be a placeholder")

    runner = _mapping(attestation["runner"], "AGI attestation.runner")
    _exact_keys(runner, _RUNNER_KEYS, "AGI attestation.runner")
    runner_name = _text(runner["name"], "AGI attestation.runner.name", maximum=200)
    runner_label = _text(runner["label"], "AGI attestation.runner.label", maximum=200)
    expected_runner_name = derive_runner_name(
        TRUSTED_REPOSITORY,
        result["repository_sha"],
        result["run_id"],
        result["run_attempt"],
    )
    expected_runner_label = derive_runner_label(
        TRUSTED_REPOSITORY,
        result["repository_sha"],
        result["run_id"],
        result["run_attempt"],
    )
    if runner_name != expected_runner_name:
        raise ComparisonError(
            "AGI runner name does not match the trusted repository, SHA, run and attempt"
        )
    if runner_label != expected_runner_label:
        raise ComparisonError(
            "AGI runner label does not match the trusted repository, SHA, run and attempt"
        )
    if runner["ephemeral"] is not True:
        raise ComparisonError("AGI runner must be explicitly ephemeral")

    cohort = _mapping(attestation["cohort"], "AGI attestation.cohort")
    _exact_keys(cohort, _COHORT_KEYS, "AGI attestation.cohort")
    cohort_id = _text(cohort["id"], "AGI attestation.cohort.id", maximum=200)
    if _IDENTITY_RE.fullmatch(cohort_id) is None:
        raise ComparisonError("AGI cohort id is not canonical")
    cohort_digest = _digest(
        cohort["manifest_digest"], "AGI attestation.cohort.manifest_digest"
    )

    cleanup = _mapping(attestation["cleanup"], "AGI attestation.cleanup")
    _exact_keys(cleanup, _CLEANUP_KEYS, "AGI attestation.cleanup")
    if cleanup["status"] != "verified":
        raise ComparisonError("AGI cleanup status must be verified")
    cleanup_digest = _digest(
        cleanup["certificate_digest"],
        "AGI attestation.cleanup.certificate_digest",
    )
    repository_sha = _digest(
        attestation["repository_sha"],
        "AGI attestation.repository_sha",
        sha1=True,
    )
    workflow_digest = _digest(
        attestation["workflow_digest"], "AGI attestation.workflow_digest"
    )
    test_scope_digest = _digest(
        attestation["test_scope_digest"], "AGI attestation.test_scope_digest"
    )

    infrastructure_status = _text(
        attestation["infrastructure_status"],
        "AGI attestation.infrastructure_status",
        maximum=16,
    )
    if infrastructure_status not in {"passed", "limited", "failed"}:
        raise ComparisonError("AGI infrastructure status is unsupported")
    if infrastructure_status != "passed" and result["run_status"] == "success":
        raise ComparisonError(
            "AGI package result cannot succeed when infrastructure did not pass"
        )

    expected_delta = _mapping(
        attestation["expected_os_delta"], "AGI attestation.expected_os_delta"
    )
    _exact_keys(
        expected_delta, _EXPECTED_DELTA_KEYS, "AGI attestation.expected_os_delta"
    )
    delta_status = _text(
        expected_delta["status"],
        "AGI attestation.expected_os_delta.status",
        maximum=16,
    )
    if delta_status not in {"none", "approved"}:
        raise ComparisonError("AGI expected OS delta status is unsupported")
    delta_reason = expected_delta["reason"]
    if delta_status == "none":
        if delta_reason != "":
            raise ComparisonError("unapproved AGI OS delta must have an empty reason")
    else:
        delta_reason = _text(
            delta_reason,
            "AGI attestation.expected_os_delta.reason",
            minimum=20,
            maximum=1_024,
        )
        if infrastructure_status != "passed":
            raise ComparisonError(
                "expected OS delta cannot override an infrastructure limitation"
            )
    if attestation["publishable"] is not False:
        raise ComparisonError("AGI attestation publishable must be false")

    return {
        "execution_lane": "agi-ubuntu-26.04",
        "os": {"id": "ubuntu", "version_id": "26.04"},
        "kernel": {"release": kernel_release, "architecture": "aarch64"},
        "cpu": {"architecture": "aarch64", "model_name": cpu_model},
        "runner": {"name": runner_name, "label": runner_label, "ephemeral": True},
        "cohort": {"id": cohort_id, "manifest_digest": cohort_digest},
        "cleanup": {"status": "verified", "certificate_digest": cleanup_digest},
        "repository_sha": repository_sha,
        "workflow_digest": workflow_digest,
        "test_scope_digest": test_scope_digest,
        "infrastructure_status": infrastructure_status,
        "expected_os_delta": {"status": delta_status, "reason": delta_reason},
        "publishable": False,
    }


def validate_ubuntu_input(payload: object) -> dict[str, Any]:
    wrapper = _mapping(payload, "Ubuntu comparison input")
    _exact_keys(wrapper, _INPUT_KEYS, "Ubuntu comparison input")
    if (
        wrapper["schema"] != PACKAGE_RESULT_SCHEMA
        or type(wrapper["version"]) is not int
        or wrapper["version"] != SCHEMA_VERSION
    ):
        raise ComparisonError("Ubuntu comparison input schema is unsupported")
    return _validate_result(wrapper["result"], "Ubuntu result")


def validate_agi_input(payload: object) -> tuple[dict[str, Any], dict[str, Any]]:
    wrapper = _mapping(payload, "AGI sidecar input")
    _exact_keys(wrapper, _AGI_INPUT_KEYS, "AGI sidecar input")
    if (
        wrapper["schema"] != AGI_SIDECAR_SCHEMA
        or type(wrapper["version"]) is not int
        or wrapper["version"] != SCHEMA_VERSION
    ):
        raise ComparisonError("AGI sidecar input schema is unsupported")
    result = _validate_result(wrapper["result"], "AGI result")
    return result, _validate_attestation(wrapper["attestation"], result)


def _result_signature(result: Mapping[str, Any]) -> tuple[object, ...]:
    return (
        result["run_status"],
        result["badge_status"],
        result["core_failed"],
        result["tests_passed"],
        result["tests_failed"],
        result["tests_skipped"],
        result["duration_seconds"],
        tuple(
            result["test_statuses"][f"test{ordinal}"]
            for ordinal in range(1, 7)
        ),
        result["regression_status"],
        result["regression_decision"],
        result["regression_result"],
        result["regression_comparison"],
        result["regression_current_version"],
        result["regression_latest_version"],
        result["regression_next_installed_version"],
    )


def _reason(code: str) -> dict[str, str]:
    return {"code": code}


def _trusted_expectations(
    *,
    repository_sha: object,
    ubuntu_workflow_digest: object,
    agi_workflow_digest: object,
    test_scope_digest: object,
    cohort_manifest_digest: object,
    runner_name: object,
    runner_label: object,
    ubuntu_run_id: object,
    ubuntu_run_attempt: object,
    ubuntu_job_name: object,
    agi_run_id: object,
    agi_run_attempt: object,
    agi_job_name: object,
    evidence_not_before: object,
    evidence_not_after: object,
    cleanup_certificate_digest: object,
    agi_evidence_digest: object,
    approved_os_delta_reasons: object,
) -> dict[str, Any]:
    _, not_before = _utc_timestamp(evidence_not_before, "evidence not-before")
    _, not_after = _utc_timestamp(evidence_not_after, "evidence not-after")
    if not_before > not_after:
        raise ComparisonError("evidence not-before must not be after not-after")
    trusted_ubuntu_run_id = _canonical_decimal(
        ubuntu_run_id, "expected Ubuntu run ID"
    )
    trusted_ubuntu_run_attempt = _canonical_decimal(
        ubuntu_run_attempt, "expected Ubuntu run attempt"
    )
    trusted_agi_run_id = _canonical_decimal(agi_run_id, "expected AGI run ID")
    trusted_agi_run_attempt = _canonical_decimal(
        agi_run_attempt, "expected AGI run attempt"
    )
    trusted_repository_sha = _digest(
        repository_sha, "expected repository SHA", sha1=True
    )
    trusted_runner_name = _text(
        runner_name, "expected runner name", maximum=64
    )
    trusted_runner_label = _text(
        runner_label, "expected runner label", maximum=200
    )
    if trusted_runner_name != derive_runner_name(
        TRUSTED_REPOSITORY,
        trusted_repository_sha,
        trusted_agi_run_id,
        trusted_agi_run_attempt,
    ):
        raise ComparisonError(
            "expected runner name does not bind the trusted repository, SHA, run and attempt"
        )
    if trusted_runner_label != derive_runner_label(
        TRUSTED_REPOSITORY,
        trusted_repository_sha,
        trusted_agi_run_id,
        trusted_agi_run_attempt,
    ):
        raise ComparisonError(
            "expected runner label does not bind the trusted repository, SHA, run and attempt"
        )
    trusted_ubuntu_job_name = _text(
        ubuntu_job_name, "expected Ubuntu job name", maximum=300
    )
    trusted_agi_job_name = _text(
        agi_job_name, "expected AGI job name", maximum=300
    )
    if trusted_ubuntu_job_name == trusted_agi_job_name:
        raise ComparisonError("trusted Ubuntu and AGI job names must be distinct")
    ubuntu_lane_identity = (
        trusted_ubuntu_run_id,
        trusted_ubuntu_run_attempt,
        trusted_ubuntu_job_name,
    )
    agi_lane_identity = (
        trusted_agi_run_id,
        trusted_agi_run_attempt,
        trusted_agi_job_name,
    )
    if ubuntu_lane_identity == agi_lane_identity:
        raise ComparisonError(
            "trusted Ubuntu and AGI lane identities must be distinct"
        )
    return {
        "repository_sha": trusted_repository_sha,
        "ubuntu_workflow_digest": _digest(
            ubuntu_workflow_digest, "expected Ubuntu workflow digest"
        ),
        "agi_workflow_digest": _digest(
            agi_workflow_digest, "expected AGI workflow digest"
        ),
        "test_scope_digest": _digest(
            test_scope_digest, "expected test-scope digest"
        ),
        "cohort_manifest_digest": _digest(
            cohort_manifest_digest, "expected cohort manifest digest"
        ),
        "runner_name": trusted_runner_name,
        "runner_label": trusted_runner_label,
        "ubuntu_run_id": trusted_ubuntu_run_id,
        "ubuntu_run_attempt": trusted_ubuntu_run_attempt,
        "ubuntu_job_name": trusted_ubuntu_job_name,
        "agi_run_id": trusted_agi_run_id,
        "agi_run_attempt": trusted_agi_run_attempt,
        "agi_job_name": trusted_agi_job_name,
        "evidence_not_before": not_before,
        "evidence_not_after": not_after,
        "cleanup_certificate_digest": _digest(
            cleanup_certificate_digest,
            "expected cleanup-certificate digest",
        ),
        "agi_evidence_digest": _digest(
            agi_evidence_digest,
            "expected AGI evidence digest",
        ),
        "approved_os_delta_reasons": _approved_delta_allowlist(
            approved_os_delta_reasons
        ),
    }


def _require_trusted_identity(
    ubuntu: Mapping[str, Any],
    agi: Mapping[str, Any],
    attestation: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> None:
    for field in ("repository_sha", "test_scope_digest"):
        for lane, result in (("Ubuntu", ubuntu), ("AGI", agi)):
            if result[field] != expected[field]:
                raise ComparisonError(
                    f"{lane} {field} does not match the trusted expected value"
                )
        if attestation[field] != expected[field]:
            raise ComparisonError(
                f"AGI attestation {field} does not match the trusted expected value"
            )
    if ubuntu["workflow_digest"] != expected["ubuntu_workflow_digest"]:
        raise ComparisonError(
            "Ubuntu workflow_digest does not match the trusted expected value"
        )
    if agi["workflow_digest"] != expected["agi_workflow_digest"]:
        raise ComparisonError(
            "AGI workflow_digest does not match the trusted expected value"
        )
    if attestation["workflow_digest"] != agi["workflow_digest"]:
        raise ComparisonError(
            "AGI attestation workflow_digest does not match AGI result workflow_digest"
        )
    if (
        attestation["cohort"]["manifest_digest"]
        != expected["cohort_manifest_digest"]
    ):
        raise ComparisonError(
            "AGI cohort manifest digest does not match the trusted expected value"
        )
    for lane, result, run_id_key, run_attempt_key, job_name_key in (
        (
            "Ubuntu",
            ubuntu,
            "ubuntu_run_id",
            "ubuntu_run_attempt",
            "ubuntu_job_name",
        ),
        ("AGI", agi, "agi_run_id", "agi_run_attempt", "agi_job_name"),
    ):
        if result["run_id"] != expected[run_id_key]:
            raise ComparisonError(
                f"{lane} run ID does not match the trusted expected value"
            )
        if result["run_attempt"] != expected[run_attempt_key]:
            raise ComparisonError(
                f"{lane} run attempt does not match the trusted expected value"
            )
        if result["job_name"] != expected[job_name_key]:
            raise ComparisonError(
                f"{lane} job name does not match the trusted expected value"
            )
        _, timestamp = _utc_timestamp(
            result["timestamp"], f"{lane} result.timestamp"
        )
        if not (
            expected["evidence_not_before"]
            <= timestamp
            <= expected["evidence_not_after"]
        ):
            raise ComparisonError(
                f"{lane} timestamp is outside the trusted evidence window"
            )
    if attestation["runner"]["name"] != expected["runner_name"]:
        raise ComparisonError(
            "AGI runner name does not match the trusted expected value"
        )
    if attestation["runner"]["label"] != expected["runner_label"]:
        raise ComparisonError(
            "AGI runner label does not match the trusted expected value"
        )
    if (
        attestation["cleanup"]["certificate_digest"]
        != expected["cleanup_certificate_digest"]
    ):
        raise ComparisonError(
            "AGI cleanup-certificate digest does not match the trusted expected value"
        )
    observed_delta = attestation["expected_os_delta"]
    if (
        observed_delta["status"] == "approved"
        and observed_delta["reason"] not in expected["approved_os_delta_reasons"]
    ):
        raise ComparisonError(
            "AGI OS delta is not present in the externally approved allowlist"
        )


def _non_failing_os_delta(
    ubuntu: Mapping[str, Any], agi: Mapping[str, Any]
) -> bool:
    return (
        ubuntu["run_status"] == "success"
        and agi["run_status"] == "success"
        and ubuntu["core_failed"] == 0
        and agi["core_failed"] == 0
        and ubuntu["tests_failed"] == 0
        and agi["tests_failed"] == 0
        and _result_signature(ubuntu) != _result_signature(agi)
        and all(
            result["test_statuses"][f"test{ordinal}"] == "passed"
            for result in (ubuntu, agi)
            for ordinal in range(1, 6)
        )
    )


def compare_results(
    ubuntu_payload: object,
    agi_payload: object,
    *,
    expected_repository_sha: object,
    expected_ubuntu_workflow_digest: object,
    expected_agi_workflow_digest: object,
    expected_test_scope_digest: object,
    expected_cohort_manifest_digest: object,
    expected_runner_name: object,
    expected_runner_label: object,
    expected_ubuntu_run_id: object,
    expected_ubuntu_run_attempt: object,
    expected_ubuntu_job_name: object,
    expected_agi_run_id: object,
    expected_agi_run_attempt: object,
    expected_agi_job_name: object,
    evidence_not_before: object,
    evidence_not_after: object,
    expected_cleanup_certificate_sha256: object,
    expected_agi_evidence_sha256: object,
    approved_os_delta_reasons: object,
) -> dict[str, Any]:
    """Bind the exact AGI bytes, or the emitter's canonical JSON plus LF for objects."""
    expected = _trusted_expectations(
        repository_sha=expected_repository_sha,
        ubuntu_workflow_digest=expected_ubuntu_workflow_digest,
        agi_workflow_digest=expected_agi_workflow_digest,
        test_scope_digest=expected_test_scope_digest,
        cohort_manifest_digest=expected_cohort_manifest_digest,
        runner_name=expected_runner_name,
        runner_label=expected_runner_label,
        ubuntu_run_id=expected_ubuntu_run_id,
        ubuntu_run_attempt=expected_ubuntu_run_attempt,
        ubuntu_job_name=expected_ubuntu_job_name,
        agi_run_id=expected_agi_run_id,
        agi_run_attempt=expected_agi_run_attempt,
        agi_job_name=expected_agi_job_name,
        evidence_not_before=evidence_not_before,
        evidence_not_after=evidence_not_after,
        cleanup_certificate_digest=expected_cleanup_certificate_sha256,
        agi_evidence_digest=expected_agi_evidence_sha256,
        approved_os_delta_reasons=approved_os_delta_reasons,
    )
    if isinstance(agi_payload, bytes):
        evidence_bytes = agi_payload
    else:
        try:
            evidence_bytes = (canonical_json(agi_payload) + "\n").encode("ascii")
        except (TypeError, ValueError, RecursionError) as error:
            raise ComparisonError("AGI sidecar result is not valid JSON") from error
    evidence_digest = hashlib.sha256(evidence_bytes).hexdigest()
    if evidence_digest != expected["agi_evidence_digest"]:
        raise ComparisonError(
            "AGI evidence digest does not match the trusted expected value"
        )
    ubuntu = validate_ubuntu_input(ubuntu_payload)
    agi, attestation = validate_agi_input(
        parse_json_bytes(evidence_bytes, "AGI sidecar result")
    )
    _require_trusted_identity(ubuntu, agi, attestation, expected)

    identity_fields = (
        "package_slug",
        "package_version",
        "repository_sha",
        "test_scope_digest",
    )
    mismatch_reasons = [
        _reason(f"{field}_mismatch")
        for field in identity_fields
        if ubuntu[field] != agi[field]
    ]
    if ubuntu["package_name"] != agi["package_name"]:
        mismatch_reasons.append(_reason("package_name_mismatch"))
    if mismatch_reasons:
        classification = "incomparable"
        reasons = mismatch_reasons
    elif attestation["infrastructure_status"] != "passed":
        classification = "infrastructure_limited"
        reasons = [
            _reason(
                "agi_infrastructure_limited"
                if attestation["infrastructure_status"] == "limited"
                else "agi_infrastructure_failed"
            )
        ]
    elif _result_signature(ubuntu) == _result_signature(agi):
        classification = "parity"
        reasons = [_reason("strict_result_parity")]
        if agi["test_statuses"]["test6"] == "skipped":
            reasons.append(_reason("test6_not_claimed_passed"))
    elif ubuntu["run_status"] == "success" and agi["run_status"] == "failure":
        classification = "agi_only_failure"
        reasons = [
            _reason(
                "agi_baseline_failure"
                if agi["core_failed"]
                else "agi_regression_failure"
            )
        ]
    elif (
        attestation["expected_os_delta"]["status"] == "approved"
        and attestation["expected_os_delta"]["reason"]
        in expected["approved_os_delta_reasons"]
        and _non_failing_os_delta(ubuntu, agi)
    ):
        classification = "expected_os_delta"
        reasons = [_reason("approved_non_failing_ubuntu_26_04_delta")]
    else:
        classification = "incomparable"
        reasons = [_reason("result_outcomes_not_equivalent")]

    if classification not in CLASSIFICATIONS:
        raise AssertionError("internal classification is unsupported")
    return {
        "schema": COMPARISON_SCHEMA,
        "version": SCHEMA_VERSION,
        "publishable": False,
        "classification": classification,
        "identity": {
            "ubuntu": {
                "package_slug": ubuntu["package_slug"],
                "package_version": ubuntu["package_version"],
                "repository_sha": ubuntu["repository_sha"],
                "workflow_digest": ubuntu["workflow_digest"],
                "test_scope_digest": ubuntu["test_scope_digest"],
            },
            "agi": {
                "package_slug": agi["package_slug"],
                "package_version": agi["package_version"],
                "repository_sha": agi["repository_sha"],
                "workflow_digest": agi["workflow_digest"],
                "test_scope_digest": agi["test_scope_digest"],
                "runner_name": attestation["runner"]["name"],
                "runner_label": attestation["runner"]["label"],
                "cohort_id": attestation["cohort"]["id"],
            },
        },
        "binding": {
            "schema": COMPARISON_BINDING_SCHEMA,
            "version": SCHEMA_VERSION,
            "repository_sha": expected["repository_sha"],
            "test_scope_digest": expected["test_scope_digest"],
            "cohort_manifest_digest": expected["cohort_manifest_digest"],
            "runner_name": expected["runner_name"],
            "runner_label": expected["runner_label"],
            "ubuntu": {
                "run_id": expected["ubuntu_run_id"],
                "run_attempt": expected["ubuntu_run_attempt"],
                "job_name": expected["ubuntu_job_name"],
                "workflow_digest": expected["ubuntu_workflow_digest"],
            },
            "agi": {
                "run_id": expected["agi_run_id"],
                "run_attempt": expected["agi_run_attempt"],
                "job_name": expected["agi_job_name"],
                "workflow_digest": expected["agi_workflow_digest"],
                "evidence_sha256": evidence_digest,
            },
            "cleanup_certificate_sha256": expected[
                "cleanup_certificate_digest"
            ],
            "evidence_window": {
                "not_before": expected["evidence_not_before"].strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "not_after": expected["evidence_not_after"].strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
            },
        },
        "reasons": reasons,
    }


def canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def _reject_output_path_traversal(path: Path, label: str) -> Path:
    raw_path = os.fspath(path)
    if not raw_path or "\x00" in raw_path:
        raise ComparisonError(f"{label} path is invalid")
    if ".." in Path(raw_path).parts:
        raise ComparisonError(f"{label} path traversal is not accepted")
    absolute = Path(os.path.abspath(raw_path))
    if absolute.name in {"", ".", ".."}:
        raise ComparisonError(f"{label} path must name a file")
    return absolute


def _reject_output_symlink_ancestors(path: Path) -> None:
    current = Path(path.anchor)
    for component in path.parts[1:-1]:
        current /= component
        try:
            status = os.lstat(current)
        except OSError as error:
            raise ComparisonError("cannot inspect output parent directory") from error
        if stat.S_ISLNK(status.st_mode):
            raise ComparisonError("output parent directories must not be symlinks")
        if not stat.S_ISDIR(status.st_mode):
            raise ComparisonError("output parent path must contain only directories")


def _open_output_directory(path: Path) -> tuple[int, os.stat_result]:
    safe_parent = _reject_output_path_traversal(path, "output directory")
    _reject_output_symlink_ancestors(safe_parent / "placeholder")
    try:
        path_status = os.lstat(safe_parent)
    except OSError as error:
        raise ComparisonError("cannot inspect output directory safely") from error
    if not stat.S_ISDIR(path_status.st_mode) or stat.S_ISLNK(path_status.st_mode):
        raise ComparisonError("output parent must be a non-symlink directory")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(safe_parent, flags)
    except OSError as error:
        raise ComparisonError("cannot open output directory safely") from error
    opened_status = os.fstat(descriptor)
    stable_fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
    if (
        not stat.S_ISDIR(opened_status.st_mode)
        or tuple(getattr(path_status, field) for field in stable_fields)
        != tuple(getattr(opened_status, field) for field in stable_fields)
    ):
        os.close(descriptor)
        raise ComparisonError("output directory changed while it was being opened")
    return descriptor, opened_status


def _atomic_write(path: Path, content: str) -> None:
    safe_path = _reject_output_path_traversal(path, "output")
    directory_descriptor, initial_directory_status = _open_output_directory(
        safe_path.parent
    )
    temporary_name = f".{safe_path.name}.{secrets.token_hex(16)}.tmp"
    file_descriptor: int | None = None
    temporary_created = False
    try:
        try:
            os.stat(
                safe_path.name,
                dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            pass
        else:
            raise ComparisonError("output destination already exists")

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        file_descriptor = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=directory_descriptor,
        )
        temporary_created = True
        with os.fdopen(
            file_descriptor, "w", encoding="utf-8", newline="\n"
        ) as stream:
            file_descriptor = None
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        stable_fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
        final_directory_status = os.fstat(directory_descriptor)
        if tuple(
            getattr(initial_directory_status, field) for field in stable_fields
        ) != tuple(
            getattr(final_directory_status, field) for field in stable_fields
        ):
            raise ComparisonError("output directory changed during write")
        try:
            final_path_status = os.lstat(safe_path.parent)
        except OSError as error:
            raise ComparisonError("output directory changed during write") from error
        if tuple(
            getattr(initial_directory_status, field) for field in stable_fields
        ) != tuple(
            getattr(final_path_status, field) for field in stable_fields
        ):
            raise ComparisonError("output directory changed during write")
        try:
            os.link(
                temporary_name,
                safe_path.name,
                src_dir_fd=directory_descriptor,
                dst_dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileExistsError as error:
            raise ComparisonError("output destination already exists") from error
        except OSError as error:
            raise ComparisonError("cannot publish output without clobbering") from error
    finally:
        if file_descriptor is not None:
            os.close(file_descriptor)
        if temporary_created:
            try:
                os.unlink(temporary_name, dir_fd=directory_descriptor)
            except FileNotFoundError:
                pass
        os.close(directory_descriptor)


class _FailClosedArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ComparisonError("command-line arguments failed validation")


class _StoreOnce(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            raise ComparisonError(f"{option_string or self.dest} may appear only once")
        setattr(namespace, self.dest, values)


def _emit_error(error: BaseException) -> None:
    sys.stderr.write(
        canonical_json(
            {
                "schema": COMPARISON_SCHEMA,
                "version": SCHEMA_VERSION,
                "error": {"code": "invalid_input", "message": str(error)},
            }
        )
        + "\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    parser = _FailClosedArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("ubuntu_result", type=Path)
    parser.add_argument("agi_result", type=Path)
    parser.add_argument("--output", type=Path, action=_StoreOnce)
    parser.add_argument("--expected-repository-sha", required=True)
    parser.add_argument("--expected-ubuntu-workflow-digest", required=True)
    parser.add_argument("--expected-agi-workflow-digest", required=True)
    parser.add_argument("--expected-test-scope-digest", required=True)
    parser.add_argument("--expected-cohort-manifest-digest", required=True)
    parser.add_argument("--expected-runner-name", required=True)
    parser.add_argument("--expected-runner-label", required=True)
    parser.add_argument("--expected-ubuntu-run-id", required=True)
    parser.add_argument("--expected-ubuntu-run-attempt", required=True)
    parser.add_argument("--expected-ubuntu-job-name", required=True)
    parser.add_argument("--expected-agi-run-id", required=True)
    parser.add_argument("--expected-agi-run-attempt", required=True)
    parser.add_argument("--expected-agi-job-name", required=True)
    parser.add_argument("--evidence-not-before", required=True)
    parser.add_argument("--evidence-not-after", required=True)
    parser.add_argument("--expected-cleanup-certificate-sha256", required=True)
    parser.add_argument("--expected-agi-evidence-sha256", required=True)
    parser.add_argument(
        "--approved-os-delta-reason",
        action="append",
        default=[],
        help="exact externally approved OS-delta reason; may be repeated",
    )
    try:
        arguments = parser.parse_args(raw_arguments)
        comparison = compare_results(
            load_json(arguments.ubuntu_result, "Ubuntu result"),
            _read_json_bytes(arguments.agi_result, "AGI sidecar result"),
            expected_repository_sha=arguments.expected_repository_sha,
            expected_ubuntu_workflow_digest=(
                arguments.expected_ubuntu_workflow_digest
            ),
            expected_agi_workflow_digest=arguments.expected_agi_workflow_digest,
            expected_test_scope_digest=arguments.expected_test_scope_digest,
            expected_cohort_manifest_digest=(
                arguments.expected_cohort_manifest_digest
            ),
            expected_runner_name=arguments.expected_runner_name,
            expected_runner_label=arguments.expected_runner_label,
            expected_ubuntu_run_id=arguments.expected_ubuntu_run_id,
            expected_ubuntu_run_attempt=arguments.expected_ubuntu_run_attempt,
            expected_ubuntu_job_name=arguments.expected_ubuntu_job_name,
            expected_agi_run_id=arguments.expected_agi_run_id,
            expected_agi_run_attempt=arguments.expected_agi_run_attempt,
            expected_agi_job_name=arguments.expected_agi_job_name,
            evidence_not_before=arguments.evidence_not_before,
            evidence_not_after=arguments.evidence_not_after,
            expected_cleanup_certificate_sha256=(
                arguments.expected_cleanup_certificate_sha256
            ),
            expected_agi_evidence_sha256=(
                arguments.expected_agi_evidence_sha256
            ),
            approved_os_delta_reasons=arguments.approved_os_delta_reason,
        )
        rendered = canonical_json(comparison) + "\n"
        if arguments.output is None:
            sys.stdout.write(rendered)
        else:
            _atomic_write(arguments.output, rendered)
        return 0
    except (ComparisonError, OSError) as error:
        _emit_error(error)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
