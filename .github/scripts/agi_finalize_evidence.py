#!/usr/bin/env python3
"""Finalize bounded AGI evidence offline without publishing dashboard data."""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import importlib.util
import os
import re
import secrets
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping, Sequence


SCHEMA = "arm-dashboard-agi-evidence-finalization"
VERSION = 1
TRUSTED_REPOSITORY = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
TRUSTED_WORKFLOW_REF = (
    "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/"
    ".github/workflows/agi-cohort-dispatch.yml@refs/heads/main"
)
TRUSTED_GIT_REF = "refs/heads/main"
TRUSTED_EVENT = "workflow_dispatch"
TRUSTED_UBUNTU_JOB = "ubuntu-libkrun"
TRUSTED_AGI_JOB = "agi-libkrun"
TRUSTED_CLEANUP_JOB = "test-libkrun"
APPROVED_OS_DELTA_REASON = (
    "The protected AGI lane intentionally runs Ubuntu 26.04 while the "
    "hosted reference lane runs Ubuntu 24.04."
)
MAX_BUNDLE_BYTES = 1_048_576
MAX_CLEANUP_BYTES = 32_768
MAX_CHECKSUM_BYTES = 512
MAX_CLEANUP_AGE_SECONDS = 86_400
MAX_FUTURE_SKEW_SECONDS = 300
LINUX_RENAME_NOREPLACE = 1
DARWIN_RENAME_EXCL = 0x00000004

_DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z", re.ASCII)
_BASENAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,254}\Z", re.ASCII)
_CHECKSUM_RE = re.compile(
    rb"\A([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]{0,254})\n\Z",
    re.ASCII,
)

_BUNDLE_KEYS = frozenset(
    {"schema", "version", "publishable", "run", "plan", "evidence_window", "inputs"}
)
_RUN_KEYS = frozenset({"id", "attempt"})
_PLAN_KEYS = frozenset(
    {
        "upstream_repository",
        "reviewed_commit_sha",
        "cohort_id",
        "runner_group",
        "runner_name",
        "runner_label",
        "expected_os_delta_reason",
        "ubuntu_job_name",
        "agi_job_name",
        "ubuntu_workflow_sha256",
        "agi_workflow_sha256",
        "test_scope_sha256",
        "manifest_sha256",
        "plan_sha256",
    }
)
_WINDOW_KEYS = frozenset({"ubuntu", "agi"})
_LANE_WINDOW_KEYS = frozenset({"started_at", "completed_at"})
_INPUT_KEYS = frozenset({"ubuntu_raw_result", "agi_raw_result", "agi_host_facts"})
_HOST_WRAPPER_KEYS = frozenset({"schema", "version", "facts"})
_HOST_KEYS = frozenset(
    {
        "execution_lane",
        "os",
        "kernel",
        "cpu",
        "runner",
        "started_at",
        "completed_at",
        "infrastructure_status",
        "expected_os_delta",
    }
)
_CLEANUP_KEYS = frozenset(
    {
        "attested_at",
        "cleanup_completed_at",
        "enrollment_receipt_sha256",
        "event_name",
        "evidence",
        "evidence_digest",
        "git_ref",
        "host_identity_digest",
        "job_name",
        "job_uid",
        "manifest_digest",
        "plan_digest",
        "repository",
        "repository_sha",
        "run_attempt",
        "run_id",
        "runner_group_id",
        "runner_group_name",
        "runner_label",
        "runner_name",
        "runner_registration_id",
        "schema",
        "source_cleanup_certificate_anchor",
        "source_cleanup_certificate_sha256",
        "test_scope_digest",
        "version",
        "workflow_digest",
        "workflow_ref",
    }
)
_CLEANUP_EVIDENCE_KEYS = frozenset(
    {
        "accounts_absent",
        "cleanup_service",
        "groups_absent",
        "ipc_cleanup",
        "listener_absent",
        "matching_processes_absent",
        "permanent_restart",
        "runner_service",
        "workspace_mounts_absent",
        "workspace_paths_absent",
    }
)


class FinalizationError(ValueError):
    """An input or output violates the offline finalization contract."""


def _load_emitter() -> ModuleType:
    path = Path(__file__).with_name("agi_emit_evidence.py")
    name = "_agi_finalize_evidence_emitter"
    specification = importlib.util.spec_from_file_location(name, path)
    if specification is None or specification.loader is None:
        raise RuntimeError("cannot load the AGI evidence emitter")
    module = importlib.util.module_from_spec(specification)
    sys.modules[name] = module
    specification.loader.exec_module(module)
    return module


emitter = _load_emitter()
comparator = emitter.comparator


def _contract(function: Any, *arguments: object, **keywords: object) -> Any:
    try:
        return function(*arguments, **keywords)
    except (emitter.EvidenceError, comparator.ComparisonError) as error:
        raise FinalizationError(str(error)) from error


def _canonical_json(payload: object) -> str:
    return comparator.canonical_json(payload)


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise FinalizationError(f"{label} must be an object")
    return value


def _exact_keys(value: Mapping[str, Any], expected: frozenset[str], label: str) -> None:
    actual = frozenset(value)
    if actual != expected:
        raise FinalizationError(
            f"{label} has missing or unexpected keys: "
            f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )


def _text(value: object, label: str, *, minimum: int = 1, maximum: int = 4096) -> str:
    return _contract(
        comparator._text,
        value,
        label,
        minimum=minimum,
        maximum=maximum,
    )


def _digest(value: object, label: str, *, sha1: bool = False) -> str:
    return _contract(comparator._digest, value, label, sha1=sha1)


def _decimal(value: object, label: str) -> str:
    return _contract(comparator._canonical_decimal, value, label)


def _timestamp(value: object, label: str) -> tuple[str, datetime]:
    return _contract(comparator._utc_timestamp, value, label)


def _safe_absolute_path(path: Path, label: str) -> Path:
    raw = os.fspath(path)
    if not raw or "\x00" in raw or ".." in Path(raw).parts:
        raise FinalizationError(f"{label} path is invalid")
    absolute = Path(os.path.abspath(raw))
    if absolute.name in {"", ".", ".."}:
        raise FinalizationError(f"{label} path must name an entry")
    return absolute


def _reject_symlink_ancestors(path: Path, label: str, *, include_leaf: bool = False) -> None:
    current = Path(path.anchor)
    end = len(path.parts) if include_leaf else len(path.parts) - 1
    for component in path.parts[1:end]:
        current /= component
        try:
            metadata = os.lstat(current)
        except OSError as error:
            raise FinalizationError(f"cannot inspect {label} ancestry") from error
        if stat.S_ISLNK(metadata.st_mode):
            raise FinalizationError(f"{label} ancestry must not contain symlinks")
        if not stat.S_ISDIR(metadata.st_mode):
            raise FinalizationError(f"{label} ancestry must contain only directories")


def _read_regular_file(path: Path, label: str, maximum: int) -> bytes:
    safe_path = _safe_absolute_path(path, label)
    _reject_symlink_ancestors(safe_path, label)
    try:
        before = os.lstat(safe_path)
    except OSError as error:
        raise FinalizationError(f"cannot inspect {label}") from error
    if (
        not stat.S_ISREG(before.st_mode)
        or stat.S_ISLNK(before.st_mode)
        or before.st_size < 1
        or before.st_size > maximum
    ):
        raise FinalizationError(f"{label} must be a bounded regular non-symlink file")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(safe_path, flags)
    except OSError as error:
        raise FinalizationError(f"cannot open {label} safely") from error
    try:
        opened = os.fstat(descriptor)
        stable_fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if tuple(getattr(before, field) for field in stable_fields) != tuple(
            getattr(opened, field) for field in stable_fields
        ):
            raise FinalizationError(f"{label} changed while being opened")
        chunks: list[bytes] = []
        remaining = maximum + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        _contract(comparator.verify_readback, descriptor, raw, label)
        after = os.fstat(descriptor)
        if len(raw) > maximum or len(raw) != opened.st_size:
            raise FinalizationError(f"{label} changed size while being read")
        if tuple(getattr(opened, field) for field in stable_fields) != tuple(
            getattr(after, field) for field in stable_fields
        ):
            raise FinalizationError(f"{label} changed while being read")
        try:
            path_after = os.lstat(safe_path)
        except OSError as error:
            raise FinalizationError(f"{label} path changed while being read") from error
        if tuple(getattr(opened, field) for field in stable_fields) != tuple(
            getattr(path_after, field) for field in stable_fields
        ):
            raise FinalizationError(f"{label} path changed while being read")
        return raw
    finally:
        os.close(descriptor)


def _parse_canonical_json(raw: bytes, label: str) -> object:
    payload = _contract(comparator.parse_json_bytes, raw, label)
    expected = (_canonical_json(payload) + "\n").encode("ascii")
    if raw != expected:
        raise FinalizationError(f"{label} must be canonical JSON with one trailing newline")
    return payload


def _load_verified_bundle(
    bundle_path: Path,
    checksum_path: Path,
    *,
    expected_sha256: str,
) -> Mapping[str, Any]:
    safe_bundle_path = _safe_absolute_path(bundle_path, "comparison-input bundle")
    safe_checksum_path = _safe_absolute_path(checksum_path, "bundle checksum")
    if (
        safe_checksum_path.parent != safe_bundle_path.parent
        or safe_checksum_path.name != f"{safe_bundle_path.name}.sha256"
    ):
        raise FinalizationError("bundle checksum is not the bundle's exact sidecar")
    bundle_bytes = _read_regular_file(bundle_path, "comparison-input bundle", MAX_BUNDLE_BYTES)
    checksum_bytes = _read_regular_file(checksum_path, "bundle checksum", MAX_CHECKSUM_BYTES)
    match = _CHECKSUM_RE.fullmatch(checksum_bytes)
    if match is None:
        raise FinalizationError("bundle checksum sidecar is not canonical")
    expected_basename = safe_bundle_path.name
    if _BASENAME_RE.fullmatch(expected_basename) is None:
        raise FinalizationError("comparison-input bundle basename is not canonical")
    if match.group(2).decode("ascii") != expected_basename:
        raise FinalizationError("bundle checksum sidecar names a different file")
    observed = hashlib.sha256(bundle_bytes).hexdigest()
    if _digest(expected_sha256, "trusted bundle digest") != observed:
        raise FinalizationError(
            "comparison-input bundle does not match the independently trusted digest"
        )
    if match.group(1).decode("ascii") != observed:
        raise FinalizationError("comparison-input bundle checksum does not match exact bytes")
    return _mapping(_parse_canonical_json(bundle_bytes, "comparison-input bundle"), "bundle")


def _validate_lane_window(value: object, label: str) -> dict[str, Any]:
    window = _mapping(value, label)
    _exact_keys(window, _LANE_WINDOW_KEYS, label)
    started_text, started = _timestamp(window["started_at"], f"{label}.started_at")
    completed_text, completed = _timestamp(window["completed_at"], f"{label}.completed_at")
    if completed < started:
        raise FinalizationError(f"{label} completion precedes its start")
    return {
        "started_at": started_text,
        "completed_at": completed_text,
        "started": started,
        "completed": completed,
    }


def _validate_host_facts(
    payload: object,
    *,
    runner_name: str,
    runner_label: str,
    agi_window: Mapping[str, Any],
    expected_os_delta_reason: str,
) -> dict[str, Any]:
    wrapper = _mapping(payload, "AGI host-facts wrapper")
    _exact_keys(wrapper, _HOST_WRAPPER_KEYS, "AGI host-facts wrapper")
    if wrapper["schema"] != "arm-dashboard-agi-host-facts" or wrapper["version"] != 1:
        raise FinalizationError("AGI host-facts schema is unsupported")
    facts = _mapping(wrapper["facts"], "AGI host facts")
    _exact_keys(facts, _HOST_KEYS, "AGI host facts")
    if facts["execution_lane"] != "agi-ubuntu-26.04":
        raise FinalizationError("AGI host facts identify an unsupported lane")
    os_identity = _mapping(facts["os"], "AGI host facts.os")
    _exact_keys(os_identity, frozenset({"id", "version_id"}), "AGI host facts.os")
    kernel = _mapping(facts["kernel"], "AGI host facts.kernel")
    _exact_keys(kernel, frozenset({"release", "architecture"}), "AGI host facts.kernel")
    cpu = _mapping(facts["cpu"], "AGI host facts.cpu")
    _exact_keys(cpu, frozenset({"architecture", "model_name"}), "AGI host facts.cpu")
    runner = _mapping(facts["runner"], "AGI host facts.runner")
    _exact_keys(runner, frozenset({"name", "label", "ephemeral"}), "AGI host facts.runner")
    delta = _mapping(facts["expected_os_delta"], "AGI host facts.expected_os_delta")
    _exact_keys(delta, frozenset({"status", "reason"}), "AGI host facts.expected_os_delta")
    if delta != {
        "status": "approved",
        "reason": expected_os_delta_reason,
    }:
        raise FinalizationError(
            "AGI host facts do not match the independently approved OS delta"
        )
    if runner != {"name": runner_name, "label": runner_label, "ephemeral": True}:
        raise FinalizationError("AGI host facts use the wrong runner identity")
    if facts["started_at"] != agi_window["started_at"] or facts["completed_at"] != agi_window["completed_at"]:
        raise FinalizationError("AGI host facts do not match the trusted evidence window")
    return dict(facts)


def _validate_bundle(
    payload: Mapping[str, Any],
    *,
    expected_repository_sha: str,
    expected_run_id: str,
    expected_run_attempt: str,
    expected_plan_digest: str,
) -> dict[str, Any]:
    _exact_keys(payload, _BUNDLE_KEYS, "comparison-input bundle")
    if (
        payload["schema"] != "arm-dashboard-agi-comparison-input-bundle"
        or type(payload["version"]) is not int
        or payload["version"] != 1
        or payload["publishable"] is not False
    ):
        raise FinalizationError("comparison-input bundle schema is unsupported")

    run = _mapping(payload["run"], "bundle.run")
    _exact_keys(run, _RUN_KEYS, "bundle.run")
    run_id = _decimal(run["id"], "bundle.run.id")
    run_attempt = _decimal(run["attempt"], "bundle.run.attempt")
    if run_id != _decimal(expected_run_id, "trusted run ID"):
        raise FinalizationError("bundle run ID does not match the trusted run")
    if run_attempt != _decimal(expected_run_attempt, "trusted run attempt"):
        raise FinalizationError("bundle run attempt does not match the trusted run")

    plan = _mapping(payload["plan"], "bundle.plan")
    _exact_keys(plan, _PLAN_KEYS, "bundle.plan")
    if plan["upstream_repository"] != TRUSTED_REPOSITORY:
        raise FinalizationError("bundle repository is outside the trusted boundary")
    repository_sha = _digest(plan["reviewed_commit_sha"], "bundle reviewed SHA", sha1=True)
    if repository_sha != _digest(
        expected_repository_sha, "trusted repository SHA", sha1=True
    ):
        raise FinalizationError("bundle repository SHA does not match the trusted plan")
    runner_name = _text(plan["runner_name"], "bundle runner name", maximum=64)
    runner_label = _text(plan["runner_label"], "bundle runner label", maximum=200)
    if plan["runner_group"] != "ecosystem-dashboard-agi":
        raise FinalizationError("bundle runner group is outside the protected boundary")
    expected_runner_name = _contract(
        comparator.derive_runner_name,
        TRUSTED_REPOSITORY,
        repository_sha,
        run_id,
        run_attempt,
    )
    expected_runner_label = _contract(
        comparator.derive_runner_label,
        TRUSTED_REPOSITORY,
        repository_sha,
        run_id,
        run_attempt,
    )
    if runner_name != expected_runner_name:
        raise FinalizationError(
            "bundle runner name does not bind the reviewed SHA, run and attempt"
        )
    if runner_label != expected_runner_label:
        raise FinalizationError(
            "bundle runner label does not bind the reviewed SHA, run and attempt"
        )
    if plan["ubuntu_job_name"] != TRUSTED_UBUNTU_JOB or plan["agi_job_name"] != TRUSTED_AGI_JOB:
        raise FinalizationError("bundle lane job identities are unsupported")
    plan_values = {
        "repository_sha": repository_sha,
        "cohort_id": _text(plan["cohort_id"], "bundle cohort ID", maximum=200),
        "runner_group": "ecosystem-dashboard-agi",
        "runner_name": runner_name,
        "runner_label": runner_label,
        "expected_os_delta_reason": _text(
            plan["expected_os_delta_reason"],
            "bundle expected OS-delta reason",
            maximum=500,
        ),
        "ubuntu_job_name": TRUSTED_UBUNTU_JOB,
        "agi_job_name": TRUSTED_AGI_JOB,
        "ubuntu_workflow_digest": _digest(plan["ubuntu_workflow_sha256"], "Ubuntu workflow digest"),
        "agi_workflow_digest": _digest(plan["agi_workflow_sha256"], "AGI workflow digest"),
        "test_scope_digest": _digest(plan["test_scope_sha256"], "test-scope digest"),
        "manifest_digest": _digest(plan["manifest_sha256"], "manifest digest"),
        "plan_digest": _digest(plan["plan_sha256"], "plan digest"),
    }
    if plan_values["plan_digest"] != _digest(
        expected_plan_digest, "trusted plan digest"
    ):
        raise FinalizationError("bundle plan digest does not match the trusted plan")
    if plan_values["expected_os_delta_reason"] != APPROVED_OS_DELTA_REASON:
        raise FinalizationError("bundle uses an unsupported OS-delta policy")

    windows = _mapping(payload["evidence_window"], "bundle.evidence_window")
    _exact_keys(windows, _WINDOW_KEYS, "bundle.evidence_window")
    ubuntu_window = _validate_lane_window(windows["ubuntu"], "Ubuntu evidence window")
    agi_window = _validate_lane_window(windows["agi"], "AGI evidence window")

    inputs = _mapping(payload["inputs"], "bundle.inputs")
    _exact_keys(inputs, _INPUT_KEYS, "bundle.inputs")
    ubuntu_result = _contract(
        comparator.validate_ubuntu_input, inputs["ubuntu_raw_result"]
    )
    agi_result = _contract(comparator.validate_ubuntu_input, inputs["agi_raw_result"])
    if ubuntu_result["timestamp"] != ubuntu_window["completed_at"]:
        raise FinalizationError(
            "Ubuntu package result does not match its lane completion timestamp"
        )
    if agi_result["timestamp"] != agi_window["completed_at"]:
        raise FinalizationError(
            "AGI package result does not match its lane completion timestamp"
        )
    host_facts = _validate_host_facts(
        inputs["agi_host_facts"],
        runner_name=runner_name,
        runner_label=runner_label,
        agi_window=agi_window,
        expected_os_delta_reason=plan_values["expected_os_delta_reason"],
    )
    return {
        "run_id": run_id,
        "run_attempt": run_attempt,
        "plan": plan_values,
        "ubuntu_window": ubuntu_window,
        "agi_window": agi_window,
        "ubuntu_raw_result": inputs["ubuntu_raw_result"],
        "agi_raw_result": inputs["agi_raw_result"],
        "host_facts": host_facts,
    }


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _validate_cleanup(
    payload: object,
    *,
    bundle: Mapping[str, Any],
    now: datetime,
    expected_host_identity_digest: str,
    expected_runner_registration_id: str,
    expected_runner_group_id: str,
    expected_enrollment_receipt_sha256: str,
    expected_source_cleanup_certificate_anchor: str,
    expected_source_cleanup_certificate_sha256: str,
) -> Mapping[str, Any]:
    cleanup = _mapping(payload, "cleanup attestation")
    _exact_keys(cleanup, _CLEANUP_KEYS, "cleanup attestation")
    if cleanup["schema"] != "arm-dashboard-agi-cleanup-attestation" or cleanup["version"] != 3:
        raise FinalizationError("cleanup attestation schema is unsupported")
    evidence = _mapping(cleanup["evidence"], "cleanup attestation.evidence")
    _exact_keys(evidence, _CLEANUP_EVIDENCE_KEYS, "cleanup attestation.evidence")
    expected_evidence = {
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
    }
    if dict(evidence) != expected_evidence:
        raise FinalizationError("cleanup attestation does not prove complete teardown")

    plan = bundle["plan"]
    # Bundle v1 identifies the run, not a specific enrollment. Registration and
    # receipt anchors must come independently from the operator's preparation.
    trusted_registration_id = _decimal(
        expected_runner_registration_id, "trusted runner registration ID"
    )
    trusted_runner_group_id = _decimal(
        expected_runner_group_id, "trusted runner group ID"
    )
    exact_bindings = {
        "repository": TRUSTED_REPOSITORY,
        "repository_sha": plan["repository_sha"],
        "run_id": bundle["run_id"],
        "run_attempt": bundle["run_attempt"],
        "runner_name": plan["runner_name"],
        "runner_label": plan["runner_label"],
        "runner_registration_id": trusted_registration_id,
        "runner_group_name": "ecosystem-dashboard-agi",
        "runner_group_id": trusted_runner_group_id,
        "enrollment_receipt_sha256": _digest(
            expected_enrollment_receipt_sha256,
            "trusted enrollment receipt digest",
        ),
        "source_cleanup_certificate_anchor": _digest(
            expected_source_cleanup_certificate_anchor,
            "trusted source cleanup certificate anchor",
        ),
        "plan_digest": plan["plan_digest"],
        "manifest_digest": plan["manifest_digest"],
        "workflow_digest": plan["agi_workflow_digest"],
        "test_scope_digest": plan["test_scope_digest"],
        "workflow_ref": TRUSTED_WORKFLOW_REF,
        "git_ref": TRUSTED_GIT_REF,
        "event_name": TRUSTED_EVENT,
        "job_name": TRUSTED_CLEANUP_JOB,
    }
    for field, expected in exact_bindings.items():
        if cleanup[field] != expected:
            raise FinalizationError(f"cleanup attestation {field} does not match the bundle")
    if plan["agi_job_name"] != TRUSTED_AGI_JOB:
        raise FinalizationError("cleanup attestation is not bound to the approved AGI lane")

    for field in (
        "evidence_digest",
        "enrollment_receipt_sha256",
        "host_identity_digest",
        "source_cleanup_certificate_anchor",
        "source_cleanup_certificate_sha256",
    ):
        _digest(cleanup[field], f"cleanup attestation {field}")
    if cleanup["host_identity_digest"] != _digest(
        expected_host_identity_digest, "trusted host identity digest"
    ):
        raise FinalizationError(
            "cleanup attestation host identity does not match the trusted host"
        )
    if cleanup["source_cleanup_certificate_sha256"] != _digest(
        expected_source_cleanup_certificate_sha256,
        "trusted source cleanup certificate digest",
    ):
        raise FinalizationError(
            "cleanup attestation source certificate does not match the trusted certificate"
        )
    job_uid = _text(cleanup["job_uid"], "cleanup attestation job_uid", maximum=10)
    if re.fullmatch(r"(?:0|[1-9][0-9]{0,9})", job_uid, re.ASCII) is None:
        raise FinalizationError("cleanup attestation job_uid is not canonical")

    claim = dict(cleanup)
    observed_evidence_digest = claim.pop("evidence_digest")
    calculated_evidence_digest = hashlib.sha256(
        _canonical_json(claim).encode("ascii")
    ).hexdigest()
    if observed_evidence_digest != calculated_evidence_digest:
        raise FinalizationError("cleanup attestation evidence digest is invalid")

    _, cleanup_completed = _timestamp(
        cleanup["cleanup_completed_at"], "cleanup completion timestamp"
    )
    _, attested = _timestamp(cleanup["attested_at"], "cleanup attestation timestamp")
    if now.tzinfo is None or now.utcoffset() is None:
        raise FinalizationError("trusted current time must be timezone-aware")
    current = now.astimezone(timezone.utc).replace(microsecond=0)
    agi_completed = bundle["agi_window"]["completed"]
    if cleanup_completed < agi_completed or attested < cleanup_completed:
        raise FinalizationError("cleanup timestamps precede AGI completion or teardown")
    if (cleanup_completed - agi_completed).total_seconds() > MAX_CLEANUP_AGE_SECONDS:
        raise FinalizationError("cleanup completion is not fresh for this AGI run")
    age = (current - attested).total_seconds()
    if age > MAX_CLEANUP_AGE_SECONDS or age < -MAX_FUTURE_SKEW_SECONDS:
        raise FinalizationError("cleanup attestation is stale or from the future")
    for label, instant in (
        ("Ubuntu evidence", bundle["ubuntu_window"]["completed"]),
        ("AGI evidence", agi_completed),
        ("cleanup completion", cleanup_completed),
    ):
        age = (current - instant).total_seconds()
        if age > MAX_CLEANUP_AGE_SECONDS or age < -MAX_FUTURE_SKEW_SECONDS:
            raise FinalizationError(f"{label} is stale or from the future")
    return cleanup


def _open_publication_parent(
    path: Path,
) -> tuple[int, os.stat_result, Path, str]:
    safe_path = _safe_absolute_path(path, "output directory")
    if _BASENAME_RE.fullmatch(safe_path.name) is None:
        raise FinalizationError("output directory basename is not canonical")
    parent = safe_path.parent
    _reject_symlink_ancestors(safe_path, "output directory")
    try:
        before = os.lstat(parent)
    except OSError as error:
        raise FinalizationError("cannot inspect output parent directory") from error
    if not stat.S_ISDIR(before.st_mode) or stat.S_ISLNK(before.st_mode):
        raise FinalizationError(
            "output parent must be an existing non-symlink directory"
        )
    if before.st_uid != os.geteuid():
        raise FinalizationError("output parent must be owned by the caller")
    if stat.S_IMODE(before.st_mode) != 0o700:
        raise FinalizationError("output parent must have exact mode 0700")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(parent, flags)
    except OSError as error:
        raise FinalizationError("cannot open output parent safely") from error
    opened = os.fstat(descriptor)
    stable = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
    if tuple(getattr(before, field) for field in stable) != tuple(
        getattr(opened, field) for field in stable
    ):
        os.close(descriptor)
        raise FinalizationError("output parent changed while being opened")
    try:
        os.stat(safe_path.name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        os.close(descriptor)
        raise FinalizationError("output destination already exists")
    return descriptor, opened, parent, safe_path.name


def _write_descriptor(descriptor: int, content: bytes) -> None:
    offset = 0
    while offset < len(content):
        offset += os.write(descriptor, content[offset:])


def _fsync_descriptor(descriptor: int, label: str) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        raise FinalizationError(f"cannot fsync {label}") from error


def _write_staged_file(
    directory_descriptor: int,
    name: str,
    content: bytes,
) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(
            name,
            flags,
            0o600,
            dir_fd=directory_descriptor,
        )
    except OSError as error:
        raise FinalizationError(f"cannot create staged output: {name}") from error
    try:
        os.fchmod(descriptor, 0o600)
        _write_descriptor(descriptor, content)
        _fsync_descriptor(descriptor, f"staged output {name}")
    except OSError as error:
        raise FinalizationError(f"cannot write staged output: {name}") from error
    finally:
        os.close(descriptor)


def _rename_directory_noreplace(
    parent_descriptor: int,
    source: str,
    destination: str,
) -> None:
    library = ctypes.CDLL(None, use_errno=True)
    encoded_source = os.fsencode(source)
    encoded_destination = os.fsencode(destination)
    renameat2 = getattr(library, "renameat2", None)
    if renameat2 is not None:
        renameat2.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        renameat2.restype = ctypes.c_int
        ctypes.set_errno(0)
        result = renameat2(
            parent_descriptor,
            encoded_source,
            parent_descriptor,
            encoded_destination,
            LINUX_RENAME_NOREPLACE,
        )
    else:
        renameatx_np = getattr(library, "renameatx_np", None)
        if renameatx_np is None:
            raise FinalizationError(
                "atomic no-clobber directory rename is unavailable"
            )
        renameatx_np.argtypes = (
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        )
        renameatx_np.restype = ctypes.c_int
        ctypes.set_errno(0)
        result = renameatx_np(
            parent_descriptor,
            encoded_source,
            parent_descriptor,
            encoded_destination,
            DARWIN_RENAME_EXCL,
        )
    if result == 0:
        return
    error_number = ctypes.get_errno()
    if error_number in {errno.EEXIST, errno.ENOTEMPTY}:
        raise FinalizationError("output destination already exists")
    raise FinalizationError("cannot atomically publish output directory") from OSError(
        error_number,
        os.strerror(error_number),
    )


def _verify_publication_parent(
    descriptor: int,
    initial_status: os.stat_result,
    path: Path,
) -> None:
    _reject_symlink_ancestors(path / "placeholder", "output parent")
    try:
        opened = os.fstat(descriptor)
        observed = os.lstat(path)
    except OSError as error:
        raise FinalizationError("output parent changed during finalization") from error
    stable = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
    expected = tuple(getattr(initial_status, field) for field in stable)
    opened_identity = tuple(getattr(opened, field) for field in stable)
    observed_identity = tuple(getattr(observed, field) for field in stable)
    if expected != opened_identity or expected != observed_identity:
        raise FinalizationError("output parent changed during finalization")
    if opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) != 0o700:
        raise FinalizationError("output parent permissions changed during finalization")


def _remove_staging_directory(
    parent_descriptor: int,
    staging_descriptor: int,
    staging_name: str,
    created_files: Sequence[str],
) -> None:
    for name in reversed(created_files):
        try:
            os.unlink(name, dir_fd=staging_descriptor)
        except FileNotFoundError:
            pass
    try:
        staging_status = os.fstat(staging_descriptor)
        path_status = os.stat(
            staging_name,
            dir_fd=parent_descriptor,
            follow_symlinks=False,
        )
    except FileNotFoundError:
        return
    if (
        not stat.S_ISDIR(path_status.st_mode)
        or (staging_status.st_dev, staging_status.st_ino)
        != (path_status.st_dev, path_status.st_ino)
    ):
        raise FinalizationError("staging directory changed during cleanup")
    os.rmdir(staging_name, dir_fd=parent_descriptor)


def _publish_transaction(output_directory: Path, files: Mapping[str, bytes]) -> None:
    if tuple(files) != (
        "agi-sidecar-evidence.json",
        "agi-comparison.json",
        "agi-finalization-manifest.json",
    ):
        raise FinalizationError("internal output set is invalid")
    (
        parent_descriptor,
        initial_status,
        safe_parent,
        final_name,
    ) = _open_publication_parent(output_directory)
    staging_name = ""
    staging_descriptor: int | None = None
    created_files: list[str] = []
    published = False
    try:
        for _ in range(16):
            candidate = f".agi-finalize-{secrets.token_hex(16)}.tmp"
            try:
                os.mkdir(candidate, 0o700, dir_fd=parent_descriptor)
            except FileExistsError:
                continue
            except OSError as error:
                raise FinalizationError("cannot create staging directory") from error
            staging_name = candidate
            break
        if not staging_name:
            raise FinalizationError("cannot allocate a unique staging directory")
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            staging_descriptor = os.open(
                staging_name,
                flags,
                dir_fd=parent_descriptor,
            )
        except OSError as error:
            raise FinalizationError("cannot open staging directory safely") from error
        os.fchmod(staging_descriptor, 0o700)
        for name, content in files.items():
            created_files.append(name)
            _write_staged_file(staging_descriptor, name, content)
        _fsync_descriptor(staging_descriptor, "staging directory")
        _verify_publication_parent(parent_descriptor, initial_status, safe_parent)
        _rename_directory_noreplace(
            parent_descriptor,
            staging_name,
            final_name,
        )
        published = True
        _fsync_descriptor(parent_descriptor, "output parent")
    finally:
        try:
            if staging_descriptor is not None:
                try:
                    if not published and staging_name:
                        _remove_staging_directory(
                            parent_descriptor,
                            staging_descriptor,
                            staging_name,
                            created_files,
                        )
                finally:
                    os.close(staging_descriptor)
            elif staging_name and not published:
                try:
                    os.rmdir(staging_name, dir_fd=parent_descriptor)
                except FileNotFoundError:
                    pass
        finally:
            os.close(parent_descriptor)


def finalize_evidence(
    bundle_path: Path,
    checksum_path: Path,
    cleanup_path: Path,
    output_directory: Path,
    *,
    expected_bundle_sha256: str,
    expected_cleanup_attestation_sha256: str,
    expected_host_identity_digest: str,
    expected_runner_registration_id: str,
    expected_runner_group_id: str,
    expected_enrollment_receipt_sha256: str,
    expected_source_cleanup_certificate_anchor: str,
    expected_source_cleanup_certificate_sha256: str,
    expected_repository_sha: str,
    expected_run_id: str,
    expected_run_attempt: str,
    expected_plan_digest: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    trusted_bundle_digest = _digest(
        expected_bundle_sha256, "trusted bundle digest"
    )
    bundle_payload = _load_verified_bundle(
        bundle_path,
        checksum_path,
        expected_sha256=trusted_bundle_digest,
    )
    bundle = _validate_bundle(
        bundle_payload,
        expected_repository_sha=expected_repository_sha,
        expected_run_id=expected_run_id,
        expected_run_attempt=expected_run_attempt,
        expected_plan_digest=expected_plan_digest,
    )
    cleanup_bytes = _read_regular_file(
        cleanup_path, "cleanup attestation", MAX_CLEANUP_BYTES
    )
    cleanup_payload = _parse_canonical_json(cleanup_bytes, "cleanup attestation")
    cleanup_digest = hashlib.sha256(cleanup_bytes).hexdigest()
    if cleanup_digest != _digest(
        expected_cleanup_attestation_sha256,
        "trusted cleanup attestation digest",
    ):
        raise FinalizationError(
            "cleanup attestation does not match the independently trusted digest"
        )
    _validate_cleanup(
        cleanup_payload,
        bundle=bundle,
        now=now or _utc_now(),
        expected_host_identity_digest=expected_host_identity_digest,
        expected_runner_registration_id=expected_runner_registration_id,
        expected_runner_group_id=expected_runner_group_id,
        expected_enrollment_receipt_sha256=expected_enrollment_receipt_sha256,
        expected_source_cleanup_certificate_anchor=(
            expected_source_cleanup_certificate_anchor
        ),
        expected_source_cleanup_certificate_sha256=(
            expected_source_cleanup_certificate_sha256
        ),
    )

    plan = bundle["plan"]
    host = bundle["host_facts"]
    evidence = _contract(
        emitter.build_evidence,
        bundle["agi_raw_result"],
        repository=TRUSTED_REPOSITORY,
        repository_sha=plan["repository_sha"],
        run_id=bundle["run_id"],
        run_attempt=bundle["run_attempt"],
        job_name=plan["agi_job_name"],
        runner_name=plan["runner_name"],
        runner_label=plan["runner_label"],
        workflow_digest=plan["agi_workflow_digest"],
        test_scope_digest=plan["test_scope_digest"],
        manifest_digest=plan["manifest_digest"],
        cohort_id=plan["cohort_id"],
        cleanup_certificate_digest=cleanup_digest,
        os_id=host["os"]["id"],
        os_version_id=host["os"]["version_id"],
        kernel_release=host["kernel"]["release"],
        kernel_architecture=host["kernel"]["architecture"],
        cpu_architecture=host["cpu"]["architecture"],
        cpu_model_name=host["cpu"]["model_name"],
        started_at=bundle["agi_window"]["started_at"],
        completed_at=bundle["agi_window"]["completed_at"],
        infrastructure_status=host["infrastructure_status"],
        expected_os_delta_status="approved",
        expected_os_delta_reason=plan["expected_os_delta_reason"],
    )

    evidence_not_before = min(
        bundle["ubuntu_window"]["started"], bundle["agi_window"]["started"]
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    evidence_not_after = max(
        bundle["ubuntu_window"]["completed"], bundle["agi_window"]["completed"]
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    approved_reasons = (plan["expected_os_delta_reason"],)
    evidence_bytes = (_canonical_json(evidence) + "\n").encode("ascii")
    evidence_digest = hashlib.sha256(evidence_bytes).hexdigest()
    comparison = _contract(
        comparator.compare_results,
        bundle["ubuntu_raw_result"],
        evidence_bytes,
        expected_repository_sha=plan["repository_sha"],
        expected_ubuntu_workflow_digest=plan["ubuntu_workflow_digest"],
        expected_agi_workflow_digest=plan["agi_workflow_digest"],
        expected_test_scope_digest=plan["test_scope_digest"],
        expected_cohort_manifest_digest=plan["manifest_digest"],
        expected_runner_name=plan["runner_name"],
        expected_runner_label=plan["runner_label"],
        expected_ubuntu_run_id=bundle["run_id"],
        expected_ubuntu_run_attempt=bundle["run_attempt"],
        expected_ubuntu_job_name=plan["ubuntu_job_name"],
        expected_agi_run_id=bundle["run_id"],
        expected_agi_run_attempt=bundle["run_attempt"],
        expected_agi_job_name=plan["agi_job_name"],
        evidence_not_before=evidence_not_before,
        evidence_not_after=evidence_not_after,
        expected_cleanup_certificate_sha256=cleanup_digest,
        expected_agi_evidence_sha256=evidence_digest,
        approved_os_delta_reasons=approved_reasons,
    )

    comparison_bytes = (_canonical_json(comparison) + "\n").encode("ascii")
    comparison_digest = hashlib.sha256(comparison_bytes).hexdigest()
    manifest = {
        "schema": "arm-dashboard-agi-finalization-manifest",
        "version": 1,
        "publishable": False,
        "run": {"id": bundle["run_id"], "attempt": bundle["run_attempt"]},
        "repository_sha": plan["repository_sha"],
        "runner_name": plan["runner_name"],
        "runner_label": plan["runner_label"],
        "runner_group": plan["runner_group"],
        "runner_group_id": _decimal(
            expected_runner_group_id, "trusted runner group ID"
        ),
        "runner_registration_id": _decimal(
            expected_runner_registration_id, "trusted runner registration ID"
        ),
        "enrollment_receipt_sha256": _digest(
            expected_enrollment_receipt_sha256,
            "trusted enrollment receipt digest",
        ),
        "host_identity_sha256": _digest(
            expected_host_identity_digest, "trusted host identity digest"
        ),
        "source_cleanup_certificate_anchor": _digest(
            expected_source_cleanup_certificate_anchor,
            "trusted source cleanup certificate anchor",
        ),
        "plan_sha256": plan["plan_digest"],
        "bundle_sha256": trusted_bundle_digest,
        "cleanup_attestation_sha256": cleanup_digest,
        "outputs": {
            "agi-comparison.json": comparison_digest,
            "agi-sidecar-evidence.json": evidence_digest,
        },
    }
    manifest_bytes = (_canonical_json(manifest) + "\n").encode("ascii")
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    _publish_transaction(
        output_directory,
        {
            "agi-sidecar-evidence.json": evidence_bytes,
            "agi-comparison.json": comparison_bytes,
            "agi-finalization-manifest.json": manifest_bytes,
        },
    )
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "classification": comparison["classification"],
        "output_sha256": {
            "agi-comparison.json": comparison_digest,
            "agi-finalization-manifest.json": manifest_digest,
            "agi-sidecar-evidence.json": evidence_digest,
        },
    }


class _FailClosedParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise FinalizationError("command-line arguments failed validation")


class _StoreOnce(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            raise FinalizationError(f"{option_string or self.dest} may appear only once")
        setattr(namespace, self.dest, values)


def _parser() -> argparse.ArgumentParser:
    parser = _FailClosedParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--bundle", required=True, type=Path, action=_StoreOnce)
    parser.add_argument("--bundle-sha256", required=True, type=Path, action=_StoreOnce)
    parser.add_argument("--cleanup-attestation", required=True, type=Path, action=_StoreOnce)
    parser.add_argument("--output-directory", required=True, type=Path, action=_StoreOnce)
    parser.add_argument("--expected-bundle-sha256", required=True, action=_StoreOnce)
    parser.add_argument(
        "--expected-cleanup-attestation-sha256", required=True, action=_StoreOnce
    )
    parser.add_argument(
        "--expected-host-identity-sha256", required=True, action=_StoreOnce
    )
    parser.add_argument(
        "--expected-runner-registration-id", required=True, action=_StoreOnce
    )
    parser.add_argument(
        "--expected-runner-group-id", required=True, action=_StoreOnce
    )
    parser.add_argument(
        "--expected-enrollment-receipt-sha256", required=True, action=_StoreOnce
    )
    parser.add_argument(
        "--expected-source-cleanup-certificate-anchor",
        required=True,
        action=_StoreOnce,
    )
    parser.add_argument(
        "--expected-source-cleanup-certificate-sha256",
        required=True,
        action=_StoreOnce,
    )
    parser.add_argument("--expected-repository-sha", required=True, action=_StoreOnce)
    parser.add_argument("--expected-run-id", required=True, action=_StoreOnce)
    parser.add_argument("--expected-run-attempt", required=True, action=_StoreOnce)
    parser.add_argument("--expected-plan-sha256", required=True, action=_StoreOnce)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        arguments = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
        receipt = finalize_evidence(
            arguments.bundle,
            arguments.bundle_sha256,
            arguments.cleanup_attestation,
            arguments.output_directory,
            expected_bundle_sha256=arguments.expected_bundle_sha256,
            expected_cleanup_attestation_sha256=(
                arguments.expected_cleanup_attestation_sha256
            ),
            expected_host_identity_digest=arguments.expected_host_identity_sha256,
            expected_runner_registration_id=(
                arguments.expected_runner_registration_id
            ),
            expected_runner_group_id=arguments.expected_runner_group_id,
            expected_enrollment_receipt_sha256=(
                arguments.expected_enrollment_receipt_sha256
            ),
            expected_source_cleanup_certificate_anchor=(
                arguments.expected_source_cleanup_certificate_anchor
            ),
            expected_source_cleanup_certificate_sha256=(
                arguments.expected_source_cleanup_certificate_sha256
            ),
            expected_repository_sha=arguments.expected_repository_sha,
            expected_run_id=arguments.expected_run_id,
            expected_run_attempt=arguments.expected_run_attempt,
            expected_plan_digest=arguments.expected_plan_sha256,
        )
        sys.stdout.write(_canonical_json(receipt) + "\n")
        return 0
    except (FinalizationError, OSError, RuntimeError):
        sys.stderr.write(
            _canonical_json(
                {
                    "schema": SCHEMA,
                    "version": VERSION,
                    "error": {"code": "finalization_failed"},
                }
            )
            + "\n"
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
