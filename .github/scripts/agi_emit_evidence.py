#!/usr/bin/env python3
"""Emit canonical, non-publishable evidence for one trusted Arm AGI run."""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import secrets
import stat
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any, Sequence


TRUSTED_REPOSITORY = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
ERROR_SCHEMA = "arm-dashboard-agi-evidence-emitter"
SCHEMA_VERSION = 1
_REPOSITORY_RE = re.compile(
    r"\A[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z", re.ASCII
)


class EvidenceError(ValueError):
    """Package evidence or a trusted binding is invalid."""


def _load_comparator() -> ModuleType:
    module_name = "_agi_emit_evidence_comparison_contract"
    module_path = Path(__file__).with_name("agi_compare_results.py")
    specification = importlib.util.spec_from_file_location(module_name, module_path)
    if specification is None or specification.loader is None:
        raise RuntimeError("cannot load the AGI comparison contract")
    module = importlib.util.module_from_spec(specification)
    sys.modules[module_name] = module
    specification.loader.exec_module(module)
    return module


comparator = _load_comparator()


def _contract_call(function: Any, *arguments: object, **keywords: object) -> Any:
    try:
        return function(*arguments, **keywords)
    except comparator.ComparisonError as error:
        raise EvidenceError(str(error)) from error


def _canonical_json(payload: object) -> str:
    return comparator.canonical_json(payload)


def _reject_path_traversal(path: Path, label: str) -> Path:
    raw_path = os.fspath(path)
    if not raw_path or "\x00" in raw_path:
        raise EvidenceError(f"{label} path is invalid")
    if ".." in Path(raw_path).parts:
        raise EvidenceError(f"{label} path traversal is not accepted")
    absolute = Path(os.path.abspath(raw_path))
    if absolute.name in {"", ".", ".."}:
        raise EvidenceError(f"{label} path must name a file")
    return absolute


def _reject_symlink_ancestors(path: Path, label: str) -> None:
    current = Path(path.anchor)
    for component in path.parts[1:-1]:
        current /= component
        try:
            status = os.lstat(current)
        except OSError as error:
            raise EvidenceError(f"cannot inspect {label} parent directory") from error
        if stat.S_ISLNK(status.st_mode):
            raise EvidenceError(f"{label} parent directories must not be symlinks")
        if not stat.S_ISDIR(status.st_mode):
            raise EvidenceError(f"{label} parent path must contain only directories")


def load_package_result(path: Path) -> object:
    safe_path = _reject_path_traversal(path, "package result")
    _reject_symlink_ancestors(safe_path, "package result")
    return _contract_call(comparator.load_json, safe_path, "package result")


def _trusted_text(
    value: object,
    label: str,
    *,
    minimum: int = 1,
    maximum: int = 4_096,
) -> str:
    return _contract_call(
        comparator._text,
        value,
        label,
        minimum=minimum,
        maximum=maximum,
    )


def _trusted_digest(value: object, label: str, *, sha1: bool = False) -> str:
    return _contract_call(comparator._digest, value, label, sha1=sha1)


def _trusted_decimal(value: object, label: str) -> str:
    return _contract_call(comparator._canonical_decimal, value, label)


def _trusted_timestamp(value: object, label: str) -> tuple[str, datetime]:
    return _contract_call(comparator._utc_timestamp, value, label)


def _require_equal(observed: object, expected: object, label: str) -> None:
    if observed != expected:
        raise EvidenceError(f"package result {label} does not match trusted input")


def _validate_repository(value: object) -> str:
    repository = _trusted_text(value, "repository", maximum=200)
    if _REPOSITORY_RE.fullmatch(repository) is None:
        raise EvidenceError("repository is not canonical")
    if repository != TRUSTED_REPOSITORY:
        raise EvidenceError("repository is outside the trusted dashboard boundary")
    return repository


def build_evidence(
    package_payload: object,
    *,
    repository: object,
    repository_sha: object,
    run_id: object,
    run_attempt: object,
    job_name: object,
    runner_name: object,
    runner_label: object,
    workflow_digest: object,
    test_scope_digest: object,
    manifest_digest: object,
    cohort_id: object,
    cleanup_certificate_digest: object,
    os_id: object,
    os_version_id: object,
    kernel_release: object,
    kernel_architecture: object,
    cpu_architecture: object,
    cpu_model_name: object,
    started_at: object,
    completed_at: object,
    infrastructure_status: object,
    expected_os_delta_status: object,
    expected_os_delta_reason: object,
) -> dict[str, Any]:
    """Validate one package result and bind it to trusted execution identity."""

    trusted_repository = _validate_repository(repository)
    result = _contract_call(comparator.validate_ubuntu_input, package_payload)

    trusted_sha = _trusted_digest(repository_sha, "repository SHA", sha1=True)
    trusted_run_id = _trusted_decimal(run_id, "run ID")
    trusted_run_attempt = _trusted_decimal(run_attempt, "run attempt")
    trusted_job_name = _trusted_text(job_name, "job name", maximum=300)
    trusted_workflow_digest = _trusted_digest(
        workflow_digest, "workflow digest"
    )
    trusted_scope_digest = _trusted_digest(
        test_scope_digest, "test-scope digest"
    )
    trusted_manifest_digest = _trusted_digest(
        manifest_digest, "cohort manifest digest"
    )
    trusted_cleanup_digest = _trusted_digest(
        cleanup_certificate_digest, "cleanup-certificate digest"
    )
    _, started = _trusted_timestamp(started_at, "started-at")
    trusted_completed_at, completed = _trusted_timestamp(
        completed_at, "completed-at"
    )
    if completed < started:
        raise EvidenceError("completed-at must not be before started-at")
    elapsed_seconds = int((completed - started).total_seconds())

    for field, trusted_value in (
        ("repository_sha", trusted_sha),
        ("run_id", trusted_run_id),
        ("run_attempt", trusted_run_attempt),
        ("job_name", trusted_job_name),
        ("workflow_digest", trusted_workflow_digest),
        ("test_scope_digest", trusted_scope_digest),
        ("timestamp", trusted_completed_at),
    ):
        _require_equal(result[field], trusted_value, field)

    summed_test_duration = result["duration_seconds"]
    if elapsed_seconds == 0 and summed_test_duration > 0:
        raise EvidenceError("positive test duration requires positive elapsed time")
    if not 0 <= summed_test_duration <= elapsed_seconds:
        raise EvidenceError("summed test duration exceeds trusted elapsed time")

    trusted_runner_name = _trusted_text(
        runner_name, "runner name", maximum=200
    )
    trusted_runner_label = _trusted_text(
        runner_label, "runner label", maximum=200
    )
    expected_runner_name = _contract_call(
        comparator.derive_runner_name,
        trusted_repository,
        trusted_sha,
        trusted_run_id,
        trusted_run_attempt,
    )
    expected_runner_label = _contract_call(
        comparator.derive_runner_label,
        trusted_repository,
        trusted_sha,
        trusted_run_id,
        trusted_run_attempt,
    )
    if trusted_runner_name != expected_runner_name:
        raise EvidenceError(
            "runner name does not match the trusted repository, SHA, run and attempt"
        )
    if trusted_runner_label != expected_runner_label:
        raise EvidenceError(
            "runner label does not match the trusted repository, SHA, run and attempt"
        )
    trusted_cohort_id = _trusted_text(cohort_id, "cohort ID", maximum=200)
    trusted_os_id = _trusted_text(os_id, "OS ID", maximum=64)
    trusted_os_version = _trusted_text(
        os_version_id, "OS version ID", maximum=64
    )
    trusted_kernel_release = _trusted_text(
        kernel_release, "kernel release", maximum=200
    )
    trusted_kernel_architecture = _trusted_text(
        kernel_architecture, "kernel architecture", maximum=64
    )
    trusted_cpu_architecture = _trusted_text(
        cpu_architecture, "CPU architecture", maximum=64
    )
    trusted_cpu_model = _trusted_text(
        cpu_model_name, "CPU model name", maximum=200
    )
    trusted_infrastructure_status = _trusted_text(
        infrastructure_status, "infrastructure status", maximum=16
    )
    trusted_delta_status = _trusted_text(
        expected_os_delta_status, "expected OS-delta status", maximum=16
    )
    if expected_os_delta_reason == "":
        trusted_delta_reason = ""
    else:
        trusted_delta_reason = _trusted_text(
            expected_os_delta_reason,
            "expected OS-delta reason",
            minimum=20,
            maximum=1_024,
        )

    evidence = {
        "schema": comparator.AGI_SIDECAR_SCHEMA,
        "version": comparator.SCHEMA_VERSION,
        "result": result,
        "attestation": {
            "execution_lane": "agi-ubuntu-26.04",
            "os": {"id": trusted_os_id, "version_id": trusted_os_version},
            "kernel": {
                "release": trusted_kernel_release,
                "architecture": trusted_kernel_architecture,
            },
            "cpu": {
                "architecture": trusted_cpu_architecture,
                "model_name": trusted_cpu_model,
            },
            "runner": {
                "name": trusted_runner_name,
                "label": trusted_runner_label,
                "ephemeral": True,
            },
            "cohort": {
                "id": trusted_cohort_id,
                "manifest_digest": trusted_manifest_digest,
            },
            "cleanup": {
                "status": "verified",
                "certificate_digest": trusted_cleanup_digest,
            },
            "repository_sha": trusted_sha,
            "workflow_digest": trusted_workflow_digest,
            "test_scope_digest": trusted_scope_digest,
            "infrastructure_status": trusted_infrastructure_status,
            "expected_os_delta": {
                "status": trusted_delta_status,
                "reason": trusted_delta_reason,
            },
            "publishable": False,
        },
    }
    validated_result, validated_attestation = _contract_call(
        comparator.validate_agi_input, evidence
    )
    return {
        "schema": comparator.AGI_SIDECAR_SCHEMA,
        "version": comparator.SCHEMA_VERSION,
        "result": validated_result,
        "attestation": validated_attestation,
    }


def _open_output_directory(path: Path) -> tuple[int, os.stat_result]:
    safe_parent = _reject_path_traversal(path, "output directory")
    _reject_symlink_ancestors(safe_parent / "placeholder", "output")
    try:
        path_status = os.lstat(safe_parent)
    except OSError as error:
        raise EvidenceError("cannot inspect output directory safely") from error
    if not stat.S_ISDIR(path_status.st_mode) or stat.S_ISLNK(path_status.st_mode):
        raise EvidenceError("output parent must be a non-symlink directory")
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(safe_parent, flags)
    except OSError as error:
        raise EvidenceError("cannot open output directory safely") from error
    opened_status = os.fstat(descriptor)
    stable_fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
    if (
        not stat.S_ISDIR(opened_status.st_mode)
        or tuple(getattr(path_status, field) for field in stable_fields)
        != tuple(getattr(opened_status, field) for field in stable_fields)
    ):
        os.close(descriptor)
        raise EvidenceError("output directory changed while it was being opened")
    return descriptor, opened_status


def _atomic_write(path: Path, content: str) -> None:
    safe_path = _reject_path_traversal(path, "output")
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
            raise EvidenceError("output destination already exists")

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
        final_directory_status = os.fstat(directory_descriptor)
        stable_fields = ("st_dev", "st_ino", "st_mode", "st_uid", "st_gid")
        if tuple(
            getattr(initial_directory_status, field) for field in stable_fields
        ) != tuple(
            getattr(final_directory_status, field) for field in stable_fields
        ):
            raise EvidenceError("output directory changed during write")
        try:
            final_path_status = os.lstat(safe_path.parent)
        except OSError as error:
            raise EvidenceError("output directory changed during write") from error
        if tuple(
            getattr(initial_directory_status, field) for field in stable_fields
        ) != tuple(
            getattr(final_path_status, field) for field in stable_fields
        ):
            raise EvidenceError("output directory changed during write")
        try:
            os.link(
                temporary_name,
                safe_path.name,
                src_dir_fd=directory_descriptor,
                dst_dir_fd=directory_descriptor,
                follow_symlinks=False,
            )
        except FileExistsError as error:
            raise EvidenceError("output destination already exists") from error
        except OSError as error:
            raise EvidenceError("cannot publish output without clobbering") from error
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
        raise EvidenceError("command-line arguments failed validation")


class _StoreOnce(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            raise EvidenceError(f"{option_string or self.dest} may appear only once")
        setattr(namespace, self.dest, values)


def _emit_error() -> None:
    sys.stderr.write(
        _canonical_json(
            {
                "schema": ERROR_SCHEMA,
                "version": SCHEMA_VERSION,
                "error": {
                    "code": "invalid_input",
                    "message": "evidence input failed validation",
                },
            }
        )
        + "\n"
    )


def _parser() -> argparse.ArgumentParser:
    parser = _FailClosedArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("package_result", type=Path)
    parser.add_argument("--output", type=Path, action=_StoreOnce)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--repository-sha", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--run-attempt", required=True)
    parser.add_argument("--job-name", required=True)
    parser.add_argument("--runner-name", required=True)
    parser.add_argument("--runner-label", required=True)
    parser.add_argument("--workflow-digest", required=True)
    parser.add_argument("--test-scope-digest", required=True)
    parser.add_argument("--manifest-digest", required=True)
    parser.add_argument("--cohort-id", required=True)
    parser.add_argument("--cleanup-certificate-digest", required=True)
    parser.add_argument("--os-id", required=True)
    parser.add_argument("--os-version-id", required=True)
    parser.add_argument("--kernel-release", required=True)
    parser.add_argument("--kernel-architecture", required=True)
    parser.add_argument("--cpu-architecture", required=True)
    parser.add_argument("--cpu-model-name", required=True)
    parser.add_argument("--started-at", required=True)
    parser.add_argument("--completed-at", required=True)
    parser.add_argument("--infrastructure-status", required=True)
    parser.add_argument(
        "--expected-os-delta-status", choices=("none", "approved"), required=True
    )
    parser.add_argument("--expected-os-delta-reason", default="")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        arguments = _parser().parse_args(raw_arguments)
        evidence = build_evidence(
            load_package_result(arguments.package_result),
            repository=arguments.repository,
            repository_sha=arguments.repository_sha,
            run_id=arguments.run_id,
            run_attempt=arguments.run_attempt,
            job_name=arguments.job_name,
            runner_name=arguments.runner_name,
            runner_label=arguments.runner_label,
            workflow_digest=arguments.workflow_digest,
            test_scope_digest=arguments.test_scope_digest,
            manifest_digest=arguments.manifest_digest,
            cohort_id=arguments.cohort_id,
            cleanup_certificate_digest=arguments.cleanup_certificate_digest,
            os_id=arguments.os_id,
            os_version_id=arguments.os_version_id,
            kernel_release=arguments.kernel_release,
            kernel_architecture=arguments.kernel_architecture,
            cpu_architecture=arguments.cpu_architecture,
            cpu_model_name=arguments.cpu_model_name,
            started_at=arguments.started_at,
            completed_at=arguments.completed_at,
            infrastructure_status=arguments.infrastructure_status,
            expected_os_delta_status=arguments.expected_os_delta_status,
            expected_os_delta_reason=arguments.expected_os_delta_reason,
        )
        rendered = _canonical_json(evidence) + "\n"
        if arguments.output is None:
            sys.stdout.write(rendered)
        else:
            _atomic_write(arguments.output, rendered)
        return 0
    except (EvidenceError, OSError):
        _emit_error()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
