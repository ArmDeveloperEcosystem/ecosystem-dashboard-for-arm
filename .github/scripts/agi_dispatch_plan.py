#!/usr/bin/env python3
"""Create a fail-closed, credential-free plan for trusted AGI dispatch."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import agi_cohort_contract as cohort_contract


DISPATCH_PLAN_SCHEMA = "arm-dashboard-agi-dispatch-plan"
DISPATCH_PLAN_VERSION = 1
UPSTREAM_REPOSITORY = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
UPSTREAM_REMOTE_URL = (
    "https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm.git"
)
MAX_CONTRACT_OUTPUT_BYTES = 256 * 1024
MAX_PROCESS_OUTPUT_BYTES = 64 * 1024
PROCESS_READ_CHUNK_BYTES = 16 * 1024
CONTRACT_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 120
MAX_LANE_WORKFLOW_BYTES = 512 * 1024

UBUNTU_WORKFLOW_PATH = ".github/workflows/test-libkrun.yml"
AGI_WORKFLOW_PATH = ".github/workflows/agi-libkrun-validation.yml"
APPROVED_OS_DELTA_REASON = (
    "The protected AGI lane intentionally runs Ubuntu 26.04 while the hosted "
    "reference lane runs Ubuntu 24.04."
)

_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z", re.ASCII)
_DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z", re.ASCII)
_OBJECT_ID_RE = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_CONTRACT_PLAN_KEYS = {
    "schema",
    "version",
    "manifest_sha256",
    "referenced_files_sha256",
    "repository_sha",
    "execution_lane",
    "publishable",
    "max_parallel",
    "packages",
}
_CONTRACT_PACKAGE_KEYS = {
    "sequence",
    "slug",
    "adapter",
    "workflow",
    "lockfile",
    "probes",
    "timeout_minutes",
}
_REFERENCE_KEYS = {"path", "sha256"}

_LIBKRUN_ADAPTER = {
    "slug": "libkrun",
    "adapter": "agi-libkrun-v1",
    "workflow": AGI_WORKFLOW_PATH,
    "lockfile": ".github/runner/agi/libkrun-packages.ubuntu-26.04.lock",
    "probes": (
        ".github/runner/agi/libkrun-api-probe.py",
        ".github/runner/agi/libkrun-consumer.c",
    ),
    "timeout_minutes": 45,
}


class DispatchPlanError(ValueError):
    """Input cannot be admitted to the trusted AGI dispatcher."""


def canonical_json(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def build_dispatch_plan(
    *,
    upstream_repository: object,
    reviewed_commit_sha: object,
    manifest_path: Path,
    repository_root: Path,
) -> dict[str, Any]:
    """Validate trusted inputs and return one deterministic libkrun plan."""

    repository = _validate_upstream_repository(upstream_repository)
    reviewed_sha = _validate_sha(reviewed_commit_sha, "reviewed_commit_sha")
    root = _resolve_repository_root(repository_root)

    try:
        manifest = cohort_contract.load_manifest(Path(manifest_path))
    except cohort_contract.ContractError as exc:
        raise DispatchPlanError(f"cohort manifest was rejected: {exc}") from exc
    _validate_static_manifest_adapter(manifest)
    _verify_upstream_provenance(reviewed_sha)

    contract_plan = _run_cohort_contract(
        manifest,
        reviewed_commit_sha=reviewed_sha,
        repository_root=root,
    )
    package = _validate_contract_plan(contract_plan, reviewed_sha)

    _validate_lane_workflow_paths()
    _verify_reviewed_worktree(root, reviewed_sha)
    ubuntu_workflow = _bind_lane_workflow(
        root,
        reviewed_sha,
        UBUNTU_WORKFLOW_PATH,
        "Ubuntu reference workflow",
    )
    agi_workflow = _bind_lane_workflow(
        root,
        reviewed_sha,
        AGI_WORKFLOW_PATH,
        "AGI sidecar workflow",
    )
    _verify_reviewed_worktree(root, reviewed_sha)

    contract_agi_workflow = _validated_reference(
        package["workflow"],
        expected_path=AGI_WORKFLOW_PATH,
        label="AGI workflow",
    )
    if contract_agi_workflow != agi_workflow:
        raise DispatchPlanError(
            "AGI workflow digest does not match the exact cohort contract"
        )
    lockfile = _validated_reference(
        package["lockfile"],
        expected_path=str(_LIBKRUN_ADAPTER["lockfile"]),
        label="lockfile",
    )
    expected_probes = tuple(str(path) for path in _LIBKRUN_ADAPTER["probes"])
    probes = package["probes"]
    if not isinstance(probes, list) or len(probes) != len(expected_probes):
        raise DispatchPlanError("contract plan does not contain the static test scope")
    validated_probes = [
        _validated_reference(reference, expected_path=expected_path, label="probe")
        for reference, expected_path in zip(probes, expected_probes, strict=True)
    ]

    test_scope = [
        {"kind": "lockfile", **lockfile},
        *({"kind": "probe", **probe} for probe in validated_probes),
    ]
    test_scope_sha256 = _sha256(canonical_json(test_scope).encode("ascii"))
    body: dict[str, Any] = {
        "schema": DISPATCH_PLAN_SCHEMA,
        "version": DISPATCH_PLAN_VERSION,
        "upstream_repository": repository,
        "reviewed_commit_sha": reviewed_sha,
        "execution_lane": cohort_contract.EXECUTION_LANE,
        "publishable": False,
        "max_parallel": 1,
        "expected_os_delta": {
            "status": "approved",
            "reason": APPROVED_OS_DELTA_REASON,
        },
        "cohort": {
            "manifest_sha256": contract_plan["manifest_sha256"],
            "referenced_files_sha256": contract_plan[
                "referenced_files_sha256"
            ],
        },
        "dispatch": {
            "sequence": 1,
            "package_slug": _LIBKRUN_ADAPTER["slug"],
            "adapter": _LIBKRUN_ADAPTER["adapter"],
            "ubuntu_workflow": ubuntu_workflow,
            "agi_workflow": agi_workflow,
            "test_scope": test_scope,
            "test_scope_sha256": test_scope_sha256,
            "timeout_minutes": _LIBKRUN_ADAPTER["timeout_minutes"],
        },
    }
    return {**body, "plan_sha256": _sha256(canonical_json(body).encode("ascii"))}


def _validate_upstream_repository(value: object) -> str:
    if value != UPSTREAM_REPOSITORY or not isinstance(value, str):
        raise DispatchPlanError(
            f"upstream_repository must be exactly {UPSTREAM_REPOSITORY}"
        )
    return value


def _validate_sha(value: object, label: str) -> str:
    if not isinstance(value, str) or _SHA_RE.fullmatch(value) is None:
        raise DispatchPlanError(f"{label} must be one full lowercase Git SHA")
    return value


def _resolve_repository_root(repository_root: Path) -> Path:
    root = Path(repository_root)
    try:
        metadata = root.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise DispatchPlanError(
                "repository_root must be a non-symlink directory"
            )
        return root.resolve(strict=True)
    except DispatchPlanError:
        raise
    except OSError as exc:
        raise DispatchPlanError("repository_root is not accessible") from exc


def _validate_lane_workflow_paths() -> None:
    if UBUNTU_WORKFLOW_PATH == AGI_WORKFLOW_PATH:
        raise DispatchPlanError("Ubuntu and AGI workflows must be distinct paths")
    expected = {
        ".github/workflows/test-libkrun.yml",
        ".github/workflows/agi-libkrun-validation.yml",
    }
    if {UBUNTU_WORKFLOW_PATH, AGI_WORKFLOW_PATH} != expected:
        raise DispatchPlanError("lane workflow paths are not statically allowlisted")


def _verify_reviewed_worktree(root: Path, reviewed_commit_sha: str) -> None:
    top_level = _local_git_text(root, "rev-parse", "--show-toplevel")
    try:
        resolved_top_level = Path(top_level).resolve(strict=True)
    except OSError as exc:
        raise DispatchPlanError("Git returned an inaccessible worktree root") from exc
    if resolved_top_level != root:
        raise DispatchPlanError("repository_root must be the Git worktree root")

    head = _local_git_text(root, "rev-parse", "--verify", "HEAD^{commit}")
    if head != reviewed_commit_sha:
        raise DispatchPlanError(
            "repository_root HEAD does not match reviewed_commit_sha"
        )
    status = _run_local_git(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if status.stdout:
        raise DispatchPlanError("repository_root worktree must be completely clean")


def _bind_lane_workflow(
    root: Path,
    reviewed_commit_sha: str,
    relative_path: str,
    label: str,
) -> dict[str, str]:
    first = _read_lane_worktree_file(root, relative_path, label)
    committed = _read_lane_git_blob(
        root, reviewed_commit_sha, relative_path, label
    )
    second = _read_lane_worktree_file(root, relative_path, label)
    if first != committed or second != committed:
        raise DispatchPlanError(
            f"{label} worktree bytes do not match the exact reviewed commit"
        )
    return {"path": relative_path, "sha256": _sha256(committed)}


def _read_lane_worktree_file(root: Path, relative_path: str, label: str) -> bytes:
    try:
        return cohort_contract._read_stable_file(
            lambda: cohort_contract._open_reference_descriptor(
                root, relative_path, label
            ),
            MAX_LANE_WORKFLOW_BYTES,
            label,
        )
    except cohort_contract.ContractError as exc:
        raise DispatchPlanError(f"{label} worktree file was rejected: {exc}") from exc


def _read_lane_git_blob(
    root: Path,
    reviewed_commit_sha: str,
    relative_path: str,
    label: str,
) -> bytes:
    tree = _run_local_git(
        root,
        "ls-tree",
        "-z",
        "--full-tree",
        reviewed_commit_sha,
        "--",
        relative_path,
    ).stdout
    records = tree.split(b"\x00")
    if records and records[-1] == b"":
        records.pop()
    if len(records) != 1:
        raise DispatchPlanError(
            f"{label} is not a unique regular blob in the reviewed commit"
        )
    try:
        metadata, tree_path = records[0].split(b"\t", 1)
        mode_raw, object_type_raw, object_id_raw = metadata.split(b" ", 2)
        mode = mode_raw.decode("ascii")
        object_type = object_type_raw.decode("ascii")
        object_id = object_id_raw.decode("ascii")
    except (UnicodeDecodeError, ValueError) as exc:
        raise DispatchPlanError(
            f"Git returned malformed metadata for {label}"
        ) from exc
    if (
        tree_path != relative_path.encode("ascii")
        or mode not in {"100644", "100755"}
        or object_type != "blob"
        or _OBJECT_ID_RE.fullmatch(object_id) is None
    ):
        raise DispatchPlanError(
            f"{label} is not a regular blob in the reviewed commit"
        )

    size_text = _local_git_text(root, "cat-file", "-s", object_id)
    try:
        size = int(size_text, 10)
    except ValueError as exc:
        raise DispatchPlanError(f"Git returned an invalid size for {label}") from exc
    if size < 1 or size > MAX_LANE_WORKFLOW_BYTES:
        raise DispatchPlanError(f"{label} exceeds the accepted size limit")

    blob = _run_local_git(
        root,
        "cat-file",
        "blob",
        object_id,
        maximum_output_bytes=MAX_LANE_WORKFLOW_BYTES + 1024,
    ).stdout
    if len(blob) != size:
        raise DispatchPlanError(f"Git returned inconsistent bytes for {label}")
    return blob


def _run_local_git(
    root: Path,
    *arguments: str,
    maximum_output_bytes: int = MAX_PROCESS_OUTPUT_BYTES,
) -> subprocess.CompletedProcess[bytes]:
    result = _run_process(
        [
            "/usr/bin/git",
            "--no-replace-objects",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-C",
            str(root),
            *arguments,
        ],
        timeout=GIT_TIMEOUT_SECONDS,
        label="reviewed worktree Git verification",
        maximum_output_bytes=maximum_output_bytes,
    )
    if result.returncode != 0 or result.stderr:
        raise DispatchPlanError("reviewed worktree Git verification failed")
    return result


def _local_git_text(root: Path, *arguments: str) -> str:
    result = _run_local_git(root, *arguments)
    try:
        text = result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DispatchPlanError("Git returned non-UTF-8 worktree metadata") from exc
    value = text.removesuffix("\n")
    if not value or "\n" in value or "\x00" in value:
        raise DispatchPlanError("Git returned malformed worktree metadata")
    return value


def _trusted_upstream_fetch_url() -> str:
    """Return the non-configurable production provenance source."""

    return UPSTREAM_REMOTE_URL


def _verify_upstream_provenance(reviewed_commit_sha: str) -> None:
    """Prove the reviewed commit is in independently fetched upstream main."""

    with tempfile.TemporaryDirectory(prefix="agi-upstream-proof-") as temporary:
        proof_root = Path(temporary)
        home = proof_root / "home"
        bare_repository = proof_root / "upstream.git"
        home.mkdir(mode=0o700)
        environment = _sanitized_environment(home=home)

        init = _run_process(
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "init",
                "--bare",
                "--quiet",
                "--object-format=sha1",
                str(bare_repository),
            ],
            timeout=GIT_TIMEOUT_SECONDS,
            label="trusted upstream proof initialization",
            environment=environment,
        )
        if init.returncode != 0:
            raise DispatchPlanError(
                "trusted upstream proof repository initialization failed"
            )

        fetch = _run_process(
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "credential.helper=",
                "-c",
                "core.askPass=/bin/false",
                "-c",
                "protocol.version=2",
                "-c",
                "fetch.fsckObjects=true",
                "-c",
                "transfer.fsckObjects=true",
                "--git-dir",
                str(bare_repository),
                "fetch",
                "--force",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--filter=blob:none",
                _trusted_upstream_fetch_url(),
                "+refs/heads/main:refs/remotes/trusted/main",
            ],
            timeout=GIT_TIMEOUT_SECONDS,
            label="trusted upstream fetch",
            environment=environment,
        )
        if fetch.returncode != 0:
            raise DispatchPlanError("trusted upstream fetch failed")

        tip = _git_proof_output(
            bare_repository,
            environment,
            "rev-parse",
            "--verify",
            "refs/remotes/trusted/main^{commit}",
        )
        if _SHA_RE.fullmatch(tip) is None:
            raise DispatchPlanError("trusted upstream main returned an invalid SHA")

        commit = _run_proof_git(
            bare_repository,
            environment,
            "cat-file",
            "-e",
            f"{reviewed_commit_sha}^{{commit}}",
        )
        if commit.returncode != 0:
            raise DispatchPlanError(
                "reviewed_commit_sha is not reachable from trusted upstream main"
            )

        ancestor = _run_proof_git(
            bare_repository,
            environment,
            "merge-base",
            "--is-ancestor",
            reviewed_commit_sha,
            tip,
        )
        if ancestor.returncode == 1:
            raise DispatchPlanError(
                "reviewed_commit_sha is not an ancestor of trusted upstream main"
            )
        if ancestor.returncode != 0:
            raise DispatchPlanError("trusted upstream ancestry verification failed")


def _run_proof_git(
    bare_repository: Path,
    environment: Mapping[str, str],
    *arguments: str,
) -> subprocess.CompletedProcess[bytes]:
    return _run_process(
        [
            "/usr/bin/git",
            "--no-replace-objects",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "--git-dir",
            str(bare_repository),
            *arguments,
        ],
        timeout=GIT_TIMEOUT_SECONDS,
        label="trusted upstream proof",
        environment=environment,
    )


def _git_proof_output(
    bare_repository: Path,
    environment: Mapping[str, str],
    *arguments: str,
) -> str:
    result = _run_proof_git(bare_repository, environment, *arguments)
    if result.returncode != 0:
        raise DispatchPlanError("trusted upstream proof query failed")
    try:
        text = result.stdout.decode("ascii")
    except UnicodeDecodeError as exc:
        raise DispatchPlanError(
            "trusted upstream proof returned invalid output"
        ) from exc
    value = text.removesuffix("\n")
    if not value or "\n" in value or "\x00" in value:
        raise DispatchPlanError("trusted upstream proof returned invalid output")
    return value


def _validate_static_manifest_adapter(manifest: Mapping[str, Any]) -> None:
    packages = manifest.get("packages")
    if not isinstance(packages, list) or len(packages) != 1:
        raise DispatchPlanError("dispatcher requires exactly one package")
    package = packages[0]
    if not isinstance(package, Mapping):
        raise DispatchPlanError("dispatcher package must be an object")
    expected = {
        "slug": _LIBKRUN_ADAPTER["slug"],
        "adapter": _LIBKRUN_ADAPTER["adapter"],
        "workflow": _LIBKRUN_ADAPTER["workflow"],
        "lockfile": _LIBKRUN_ADAPTER["lockfile"],
        "probes": list(_LIBKRUN_ADAPTER["probes"]),
        "timeout_minutes": _LIBKRUN_ADAPTER["timeout_minutes"],
    }
    for field, expected_value in expected.items():
        if package.get(field) != expected_value:
            raise DispatchPlanError(
                "cohort does not select the static allowlisted libkrun adapter"
            )


def _run_cohort_contract(
    manifest: Mapping[str, Any], *, reviewed_commit_sha: str, repository_root: Path
) -> dict[str, Any]:
    payload = (cohort_contract.canonical_json(manifest) + "\n").encode("ascii")
    contract_script = Path(__file__).with_name("agi_cohort_contract.py")
    with tempfile.TemporaryDirectory(prefix="agi-dispatch-plan-") as temporary:
        manifest_copy = Path(temporary) / "manifest.json"
        _write_private_file(manifest_copy, payload)
        result = _run_process(
            [
                sys.executable,
                str(contract_script),
                "plan",
                "--manifest",
                str(manifest_copy),
                "--expected-repository-sha",
                reviewed_commit_sha,
                "--repository-root",
                str(repository_root),
            ],
            timeout=CONTRACT_TIMEOUT_SECONDS,
            label="cohort contract validation",
        )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        if len(detail) > 512:
            detail = detail[:512] + "..."
        suffix = f": {detail}" if detail else ""
        raise DispatchPlanError(
            f"cohort contract rejected manifest or repository state{suffix}"
        )
    if result.stderr:
        raise DispatchPlanError("cohort contract emitted unexpected diagnostics")
    if not 0 < len(result.stdout) <= MAX_CONTRACT_OUTPUT_BYTES:
        raise DispatchPlanError("cohort contract output size is invalid")
    try:
        text = result.stdout.decode("ascii")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchPlanError("cohort contract output is not canonical JSON") from exc
    if not isinstance(parsed, dict):
        raise DispatchPlanError("cohort contract output must be an object")
    if text != canonical_json(parsed) + "\n":
        raise DispatchPlanError("cohort contract output is not canonical JSON")
    return parsed


def _write_private_file(path: Path, payload: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        offset = 0
        while offset < len(payload):
            offset += os.write(descriptor, payload[offset:])
        os.fsync(descriptor)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != len(payload):
            raise DispatchPlanError("could not create stable manifest copy")
    finally:
        os.close(descriptor)


def _run_process(
    command: Sequence[str],
    *,
    timeout: float,
    label: str,
    maximum_output_bytes: int = MAX_PROCESS_OUTPUT_BYTES,
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    if timeout <= 0 or maximum_output_bytes < 1:
        raise DispatchPlanError(f"{label} has invalid process limits")
    try:
        process = subprocess.Popen(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            close_fds=True,
            start_new_session=True,
            env=dict(environment or _sanitized_environment()),
        )
    except FileNotFoundError as exc:
        raise DispatchPlanError(f"{label} executable is unavailable") from exc
    except OSError as exc:
        raise DispatchPlanError(f"{label} could not run") from exc

    assert process.stdout is not None
    assert process.stderr is not None
    streams = {"stdout": process.stdout, "stderr": process.stderr}
    buffers = {name: bytearray() for name in streams}
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + timeout
    try:
        for name, stream in streams.items():
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, data=name)

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DispatchPlanError(f"{label} timed out")
            events = selector.select(remaining)
            if not events:
                raise DispatchPlanError(f"{label} timed out")
            for key, _ in events:
                name = key.data
                current_size = sum(len(buffer) for buffer in buffers.values())
                chunk = os.read(
                    key.fileobj.fileno(),
                    min(
                        PROCESS_READ_CHUNK_BYTES,
                        maximum_output_bytes + 1 - current_size,
                    ),
                )
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                buffers[name].extend(chunk)
                output_size = sum(len(buffer) for buffer in buffers.values())
                if output_size > maximum_output_bytes:
                    raise DispatchPlanError(
                        f"{label} output exceeded the accepted limit"
                    )

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DispatchPlanError(f"{label} timed out")
        try:
            return_code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise DispatchPlanError(f"{label} timed out") from exc
    except BaseException:
        _stop_process(process)
        raise
    finally:
        selector.close()
        for stream in streams.values():
            stream.close()

    return subprocess.CompletedProcess(
        list(command),
        return_code,
        bytes(buffers["stdout"]),
        bytes(buffers["stderr"]),
    )


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        process.kill()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _sanitized_environment(*, home: Path = Path("/nonexistent")) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "LANG": "C",
        "LC_ALL": "C",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GCM_INTERACTIVE": "Never",
    }


def _validate_contract_plan(
    plan: Mapping[str, Any], reviewed_commit_sha: str
) -> Mapping[str, Any]:
    _require_exact_keys(plan, _CONTRACT_PLAN_KEYS, "contract plan")
    if plan["schema"] != cohort_contract.PLAN_SCHEMA:
        raise DispatchPlanError("cohort contract plan schema is unsupported")
    if (
        type(plan["version"]) is not int
        or plan["version"] != cohort_contract.PLAN_VERSION
    ):
        raise DispatchPlanError("cohort contract plan version is unsupported")
    if plan["repository_sha"] != reviewed_commit_sha:
        raise DispatchPlanError("cohort contract returned the wrong repository SHA")
    if plan["execution_lane"] != cohort_contract.EXECUTION_LANE:
        raise DispatchPlanError("cohort contract returned the wrong execution lane")
    if plan["publishable"] is not False or plan["max_parallel"] != 1:
        raise DispatchPlanError(
            "cohort contract plan is not serial and non-publishable"
        )
    for field in ("manifest_sha256", "referenced_files_sha256"):
        if (
            not isinstance(plan[field], str)
            or _DIGEST_RE.fullmatch(plan[field]) is None
        ):
            raise DispatchPlanError(f"cohort contract returned an invalid {field}")
    packages = plan["packages"]
    if not isinstance(packages, list) or len(packages) != 1:
        raise DispatchPlanError("cohort contract plan must contain one package")
    package = packages[0]
    if not isinstance(package, Mapping):
        raise DispatchPlanError("cohort contract package must be an object")
    _require_exact_keys(package, _CONTRACT_PACKAGE_KEYS, "contract package")
    expected_scalars = {
        "sequence": 1,
        "slug": _LIBKRUN_ADAPTER["slug"],
        "adapter": _LIBKRUN_ADAPTER["adapter"],
        "timeout_minutes": _LIBKRUN_ADAPTER["timeout_minutes"],
    }
    for field, expected in expected_scalars.items():
        if package[field] != expected or (
            field in {"sequence", "timeout_minutes"} and type(package[field]) is not int
        ):
            raise DispatchPlanError(
                "cohort contract did not return the allowlisted adapter"
            )
    return package


def _validated_reference(
    reference: object, *, expected_path: str, label: str
) -> dict[str, str]:
    if not isinstance(reference, Mapping):
        raise DispatchPlanError(f"{label} reference must be an object")
    _require_exact_keys(reference, _REFERENCE_KEYS, f"{label} reference")
    path = reference["path"]
    digest = reference["sha256"]
    if path != expected_path:
        raise DispatchPlanError(f"{label} reference is not statically allowlisted")
    if not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
        raise DispatchPlanError(f"{label} reference digest is invalid")
    return {"path": path, "sha256": digest}


def _require_exact_keys(
    value: Mapping[str, Any], expected: set[str], label: str
) -> None:
    keys = set(value)
    if keys != expected:
        raise DispatchPlanError(
            f"{label} has missing or unexpected keys: "
            f"missing={sorted(expected - keys)!r}, extra={sorted(keys - expected)!r}"
        )


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create a trusted plan for one reviewed libkrun AGI cohort."
    )
    parser.add_argument("--upstream-repository", required=True)
    parser.add_argument("--reviewed-commit-sha", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--repository-root", type=Path, required=True)
    return parser


def _main(arguments: Sequence[str]) -> int:
    args = _build_parser().parse_args(arguments)
    plan = build_dispatch_plan(
        upstream_repository=args.upstream_repository,
        reviewed_commit_sha=args.reviewed_commit_sha,
        manifest_path=args.manifest,
        repository_root=args.repository_root,
    )
    print(canonical_json(plan))
    return 0


def main() -> int:
    try:
        return _main(sys.argv[1:])
    except DispatchPlanError as exc:
        print(f"AGI dispatch plan rejected input: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
