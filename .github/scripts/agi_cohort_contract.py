"""Fail-closed manifest contract for serial Arm AGI cohort execution."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml


MANIFEST_SCHEMA = "arm-dashboard-agi-cohort"
MANIFEST_VERSION = 1
PLAN_SCHEMA = "arm-dashboard-agi-cohort-plan"
PLAN_VERSION = 1
EXECUTION_LANE = "agi-ubuntu-26.04"
MAX_MANIFEST_BYTES = 65_536
MAX_REFERENCE_BYTES = 4 * 1024 * 1024
REFERENCE_READ_CHUNK_BYTES = 64 * 1024
MAX_PACKAGES = 1
MAX_PROBES_PER_PACKAGE = 16
MAX_YAML_DEPTH = 48
MAX_YAML_NODES = 10_000
MIN_TIMEOUT_MINUTES = 5
MAX_TIMEOUT_MINUTES = 45
GIT_COMMAND_TIMEOUT_SECONDS = 15

_UNTRUSTED_GIT_ENVIRONMENT = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
    }
)

_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z", re.ASCII)
_SLUG_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z", re.ASCII)
_PATH_SEGMENT_RE = re.compile(
    r"\A(?:\.[A-Za-z0-9][A-Za-z0-9._-]*|[A-Za-z0-9][A-Za-z0-9._-]*)\Z",
    re.ASCII,
)
_MANIFEST_KEYS = {
    "schema",
    "version",
    "repository_sha",
    "execution_lane",
    "publishable",
    "packages",
}
_PACKAGE_KEYS = {
    "slug",
    "adapter",
    "workflow",
    "lockfile",
    "probes",
    "timeout_minutes",
}
_AGI_RUNNER_PREFIX = ".github/runner/agi/"


class ContractError(ValueError):
    """Untrusted cohort data does not satisfy the execution contract."""


class _UniqueSafeLoader(yaml.SafeLoader):
    def __init__(self, stream: object) -> None:
        self._cohort_depth = 0
        self._cohort_nodes = 0
        super().__init__(stream)

    def compose_node(self, parent: object, index: object) -> yaml.Node:
        if self.check_event(yaml.AliasEvent):
            raise ContractError("YAML aliases are not accepted in cohort manifests")

        self._cohort_depth += 1
        self._cohort_nodes += 1
        try:
            if self._cohort_depth > MAX_YAML_DEPTH:
                raise ContractError("YAML nesting depth exceeds the limit")
            if self._cohort_nodes > MAX_YAML_NODES:
                raise ContractError("YAML node count exceeds the limit")
            return super().compose_node(parent, index)
        except RecursionError as exc:
            raise ContractError("YAML recursion exceeds the parser limit") from exc
        finally:
            self._cohort_depth -= 1

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[str, object]:
        if not isinstance(node, yaml.MappingNode):
            raise ContractError("YAML mapping node is malformed")
        result: dict[str, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ContractError("YAML mapping keys must be strings")
            if key in result:
                raise ContractError(f"YAML mapping contains duplicate key {key!r}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


# YAML 1.1 treats values such as "on" and "yes" as booleans. Cohort manifests
# accept only the JSON spellings true and false so path-like strings stay strings.
_UniqueSafeLoader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag != "tag:yaml.org,2002:bool"
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_UniqueSafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$", re.ASCII),
    list("tTfF"),
)


def canonical_json(payload: object) -> str:
    """Return the single canonical JSON representation used for hashing."""

    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def manifest_sha256(manifest: object) -> str:
    """Hash validated manifest semantics, independent of YAML formatting."""

    normalized = validate_manifest(manifest)
    return _sha256_bytes(canonical_json(normalized).encode("ascii"))


def parse_manifest_text(text: object) -> dict[str, Any]:
    if not isinstance(text, str):
        raise ContractError("manifest input must be UTF-8 text")
    try:
        encoded = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ContractError("manifest input is not valid UTF-8") from exc
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ContractError("manifest exceeds the maximum accepted size")
    try:
        payload = yaml.load(text, Loader=_UniqueSafeLoader)
    except ContractError:
        raise
    except RecursionError as exc:
        raise ContractError("YAML recursion exceeds the parser limit") from exc
    except yaml.YAMLError as exc:
        raise ContractError("manifest is not valid YAML") from exc
    return validate_manifest(payload)


def load_manifest(path: Path) -> dict[str, Any]:
    manifest_path = Path(path)
    raw = _read_stable_file(
        lambda: _open_path_descriptor(manifest_path, "manifest"),
        MAX_MANIFEST_BYTES,
        "manifest",
    )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError("manifest input is not valid UTF-8") from exc
    return parse_manifest_text(text)


def validate_manifest(payload: object) -> dict[str, Any]:
    """Validate format and cross-field rules without trusting the checkout."""

    manifest = _require_mapping(payload, "manifest")
    _require_exact_keys(manifest, _MANIFEST_KEYS, "manifest")

    if manifest["schema"] != MANIFEST_SCHEMA:
        raise ContractError("manifest schema is unsupported")
    if type(manifest["version"]) is not int or manifest["version"] != MANIFEST_VERSION:
        raise ContractError("manifest version is unsupported")

    repository_sha = _validate_sha(manifest["repository_sha"], "repository_sha")
    if manifest["execution_lane"] != EXECUTION_LANE:
        raise ContractError("execution_lane is unsupported")
    if manifest["publishable"] is not False:
        raise ContractError("AGI cohort manifests must set publishable to false")

    raw_packages = manifest["packages"]
    if not isinstance(raw_packages, list):
        raise ContractError("packages must be an array")
    if len(raw_packages) != MAX_PACKAGES:
        raise ContractError("cohort must contain exactly one package")

    packages: list[dict[str, Any]] = []
    slugs: set[str] = set()
    for index, raw_package in enumerate(raw_packages, start=1):
        package = _validate_package(raw_package, index=index)
        if package["slug"] in slugs:
            raise ContractError(f"cohort contains duplicate slug {package['slug']!r}")
        slugs.add(package["slug"])
        packages.append(package)

    return {
        "schema": MANIFEST_SCHEMA,
        "version": MANIFEST_VERSION,
        "repository_sha": repository_sha,
        "execution_lane": EXECUTION_LANE,
        "publishable": False,
        "packages": packages,
    }


def validate_cohort(
    manifest: object,
    *,
    expected_repository_sha: object,
    repository_root: Path,
) -> dict[str, Any]:
    """Bind a valid manifest to one trusted commit and exact checkout bytes."""

    normalized = validate_manifest(manifest)
    expected_sha = _validate_sha(
        expected_repository_sha, "expected_repository_sha"
    )
    if normalized["repository_sha"] != expected_sha:
        raise ContractError("manifest repository_sha does not match trusted SHA")

    root = _resolve_repository_root(repository_root)
    _verify_repository_checkout(root, expected_sha)
    references: list[dict[str, Any]] = []
    for index, package in enumerate(normalized["packages"], start=1):
        references.append(
            {
                "slug": package["slug"],
                "workflow": _hash_reference(
                    root,
                    expected_sha,
                    package["workflow"],
                    f"package {index} workflow",
                ),
                "lockfile": _hash_reference(
                    root,
                    expected_sha,
                    package["lockfile"],
                    f"package {index} lockfile",
                ),
                "probes": [
                    _hash_reference(
                        root,
                        expected_sha,
                        probe,
                        f"package {index} probe {probe_index}",
                    )
                    for probe_index, probe in enumerate(
                        package["probes"], start=1
                    )
                ],
            }
        )
    _verify_repository_checkout(root, expected_sha)
    return {"manifest": normalized, "references": references}


def build_plan(
    manifest: object,
    *,
    expected_repository_sha: object,
    repository_root: Path,
) -> dict[str, Any]:
    validated = validate_cohort(
        manifest,
        expected_repository_sha=expected_repository_sha,
        repository_root=repository_root,
    )
    return _build_plan(validated)


def _build_plan(validated: Mapping[str, Any]) -> dict[str, Any]:
    manifest = validated["manifest"]
    references = validated["references"]
    packages = []
    for sequence, (package, reference) in enumerate(
        zip(manifest["packages"], references, strict=True), start=1
    ):
        packages.append(
            {
                "sequence": sequence,
                "slug": package["slug"],
                "adapter": package["adapter"],
                "workflow": reference["workflow"],
                "lockfile": reference["lockfile"],
                "probes": reference["probes"],
                "timeout_minutes": package["timeout_minutes"],
            }
        )
    return {
        "schema": PLAN_SCHEMA,
        "version": PLAN_VERSION,
        "manifest_sha256": manifest_sha256(manifest),
        "referenced_files_sha256": _references_sha256(references),
        "repository_sha": manifest["repository_sha"],
        "execution_lane": EXECUTION_LANE,
        "publishable": False,
        "max_parallel": 1,
        "packages": packages,
    }


def _validate_package(payload: object, *, index: int) -> dict[str, Any]:
    label = f"package {index}"
    package = _require_mapping(payload, label)
    _require_exact_keys(package, _PACKAGE_KEYS, label)

    slug = package["slug"]
    if (
        not isinstance(slug, str)
        or len(slug) > 64
        or not _SLUG_RE.fullmatch(slug)
    ):
        raise ContractError(f"{label} slug is not canonical")

    adapter = package["adapter"]
    expected_adapter = f"agi-{slug}-v1"
    if adapter != expected_adapter:
        raise ContractError(f"{label} adapter must be {expected_adapter}")

    workflow = _validate_repo_path(package["workflow"], f"{label} workflow")
    expected_workflow = f".github/workflows/agi-{slug}-validation.yml"
    if workflow != expected_workflow:
        raise ContractError(f"{label} workflow must be {expected_workflow}")

    lockfile = _validate_agi_path(package["lockfile"], f"{label} lockfile")
    if not lockfile.endswith(".ubuntu-26.04.lock"):
        raise ContractError(
            f"{label} lockfile must end with .ubuntu-26.04.lock"
        )

    raw_probes = package["probes"]
    if (
        not isinstance(raw_probes, list)
        or not 1 <= len(raw_probes) <= MAX_PROBES_PER_PACKAGE
    ):
        raise ContractError(
            f"{label} probes must contain between 1 and "
            f"{MAX_PROBES_PER_PACKAGE} paths"
        )
    probes: list[str] = []
    probe_set: set[str] = set()
    for probe_index, raw_probe in enumerate(raw_probes, start=1):
        probe = _validate_agi_path(
            raw_probe, f"{label} probe {probe_index}"
        )
        if probe == lockfile:
            raise ContractError(f"{label} probe cannot be the package lockfile")
        if probe in probe_set:
            raise ContractError(f"{label} contains duplicate probe path {probe!r}")
        probe_set.add(probe)
        probes.append(probe)

    timeout = package["timeout_minutes"]
    if (
        type(timeout) is not int
        or not MIN_TIMEOUT_MINUTES <= timeout <= MAX_TIMEOUT_MINUTES
    ):
        raise ContractError(
            f"{label} timeout_minutes must be between "
            f"{MIN_TIMEOUT_MINUTES} and {MAX_TIMEOUT_MINUTES}"
        )

    return {
        "slug": slug,
        "adapter": adapter,
        "workflow": workflow,
        "lockfile": lockfile,
        "probes": probes,
        "timeout_minutes": timeout,
    }


def _validate_sha(value: object, label: str) -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
        raise ContractError(f"{label} must be one full lowercase Git SHA")
    return value


def _validate_agi_path(value: object, label: str) -> str:
    path = _validate_repo_path(value, label)
    if not path.startswith(_AGI_RUNNER_PREFIX):
        raise ContractError(f"{label} must stay under {_AGI_RUNNER_PREFIX}")
    return path


def _validate_repo_path(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 240:
        raise ContractError(f"{label} is not a canonical repository path")
    try:
        value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ContractError(f"{label} is not a canonical repository path") from exc
    if value.startswith("/") or "\\" in value:
        raise ContractError(f"{label} is not a canonical repository path")
    parts = value.split("/")
    if any(
        part in {"", ".", ".."}
        or len(part) > 128
        or not _PATH_SEGMENT_RE.fullmatch(part)
        for part in parts
    ):
        raise ContractError(f"{label} is not a canonical repository path")
    return value


def _resolve_repository_root(repository_root: Path) -> Path:
    root = Path(repository_root)
    try:
        metadata = root.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise ContractError("repository_root must be a non-symlink directory")
        return root.resolve(strict=True)
    except ContractError:
        raise
    except OSError as exc:
        raise ContractError("repository_root is not accessible") from exc


def _verify_repository_checkout(root: Path, expected_sha: str) -> None:
    """Require one clean top-level Git worktree at the trusted commit."""

    if _run_git(root, "rev-parse", "--is-inside-work-tree") != "true":
        raise ContractError("repository_root is not a Git worktree")

    top_level_text = _run_git(root, "rev-parse", "--show-toplevel")
    try:
        top_level = Path(top_level_text).resolve(strict=True)
    except OSError as exc:
        raise ContractError("Git reported an inaccessible worktree root") from exc
    if top_level != root:
        raise ContractError("repository_root must be the Git worktree root")

    head = _run_git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if not _SHA_RE.fullmatch(head):
        raise ContractError("Git returned an invalid full HEAD SHA")
    if head != expected_sha:
        raise ContractError(
            "repository_root HEAD does not match expected_repository_sha"
        )

    status = _run_git(
        root,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
        "--ignore-submodules=none",
    )
    if status:
        raise ContractError(
            "repository_root must have no tracked, staged, or untracked changes"
        )


def _run_git(root: Path, *arguments: str) -> str:
    command = ["git", "--no-replace-objects", "-C", str(root), *arguments]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_environment(),
        )
    except FileNotFoundError as exc:
        raise ContractError("Git executable is unavailable") from exc
    except subprocess.TimeoutExpired as exc:
        raise ContractError("Git verification timed out") from exc
    except (OSError, UnicodeError) as exc:
        raise ContractError("Git verification could not be completed") from exc

    if result.returncode != 0:
        raise ContractError("repository_root Git verification failed")
    return result.stdout.strip()


def _run_git_bytes(root: Path, *arguments: str) -> bytes:
    command = ["git", "--no-replace-objects", "-C", str(root), *arguments]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            timeout=GIT_COMMAND_TIMEOUT_SECONDS,
            env=_git_environment(),
        )
    except FileNotFoundError as exc:
        raise ContractError("Git executable is unavailable") from exc
    except subprocess.TimeoutExpired as exc:
        raise ContractError("Git verification timed out") from exc
    except OSError as exc:
        raise ContractError("Git verification could not be completed") from exc

    if result.returncode != 0:
        raise ContractError("repository_root Git verification failed")
    return result.stdout


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for variable in _UNTRUSTED_GIT_ENVIRONMENT:
        environment.pop(variable, None)
    environment["GIT_NO_REPLACE_OBJECTS"] = "1"
    return environment


def _hash_reference(
    root: Path,
    expected_sha: str,
    relative_path: str,
    label: str,
) -> dict[str, str]:
    worktree_bytes = _read_worktree_reference(root, relative_path, label)
    git_blob = _read_expected_git_blob(
        root, expected_sha, relative_path, label
    )
    if worktree_bytes != git_blob:
        raise ContractError(
            f"{label} bytes do not match the blob in expected_repository_sha"
        )
    return {"path": relative_path, "sha256": _sha256_bytes(git_blob)}


def _read_expected_git_blob(
    root: Path,
    expected_sha: str,
    relative_path: str,
    label: str,
) -> bytes:
    record = _run_git(
        root,
        "ls-tree",
        "--full-tree",
        expected_sha,
        "--",
        relative_path,
    )
    try:
        if not record or "\n" in record:
            raise ValueError
        metadata, tree_path = record.split("\t", 1)
        mode, object_type, object_id = metadata.split(" ")
    except ValueError as exc:
        raise ContractError(
            f"{label} is not a regular blob in expected_repository_sha"
        ) from exc

    if (
        tree_path != relative_path
        or object_type != "blob"
        or mode not in {"100644", "100755"}
        or not _SHA_RE.fullmatch(object_id)
    ):
        raise ContractError(
            f"{label} is not a regular blob in expected_repository_sha"
        )

    size_text = _run_git(root, "cat-file", "-s", object_id)
    try:
        blob_size = int(size_text, 10)
    except ValueError as exc:
        raise ContractError(f"Git returned an invalid size for {label}") from exc
    if blob_size < 0 or blob_size > MAX_REFERENCE_BYTES:
        raise ContractError(f"{label} exceeds the maximum accepted size")

    payload = _run_git_bytes(root, "cat-file", "blob", object_id)
    if len(payload) != blob_size:
        raise ContractError(f"Git returned inconsistent blob bytes for {label}")
    return payload


def _read_worktree_reference(
    root: Path, relative_path: str, label: str
) -> bytes:
    return _read_stable_file(
        lambda: _open_reference_descriptor(root, relative_path, label),
        MAX_REFERENCE_BYTES,
        label,
    )


def _read_stable_file(
    open_descriptor: Callable[[], int], maximum_bytes: int, label: str
) -> bytes:
    descriptor = open_descriptor()
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ContractError(f"{label} must be a regular non-symlink file")
        if before.st_size < 0 or before.st_size > maximum_bytes:
            raise ContractError(f"{label} exceeds the maximum accepted size")
        payload = _read_bounded_descriptor(
            descriptor, maximum_bytes, label
        )
        after = os.fstat(descriptor)
    finally:
        os.close(descriptor)

    try:
        current_descriptor = open_descriptor()
    except ContractError as exc:
        raise ContractError(f"{label} changed while it was being read") from exc
    try:
        current = os.fstat(current_descriptor)
    finally:
        os.close(current_descriptor)

    identities = (
        _file_identity(before),
        _file_identity(after),
        _file_identity(current),
    )
    if len(set(identities)) != 1 or len(payload) != before.st_size:
        raise ContractError(f"{label} changed while it was being read")
    return payload


def _open_path_descriptor(path: Path, label: str) -> int:
    absolute_path = Path(os.path.abspath(os.fspath(path)))
    if not absolute_path.is_absolute() or not absolute_path.anchor:
        raise ContractError(f"could not securely open {label}")
    parts = absolute_path.parts[1:]
    if not parts:
        raise ContractError(f"{label} must be a regular non-symlink file")
    return _open_descriptor_components(
        Path(absolute_path.anchor), parts, label
    )


def _open_reference_descriptor(
    root: Path, relative_path: str, label: str
) -> int:
    return _open_descriptor_components(root, relative_path.split("/"), label)


def _open_descriptor_components(
    root: Path, parts: Sequence[str], label: str
) -> int:
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise ContractError("secure no-follow file access is unavailable")

    common_flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        common_flags |= os.O_CLOEXEC
    directory_flags = common_flags | os.O_DIRECTORY

    directory_descriptor: int | None = None
    try:
        directory_descriptor = os.open(root, directory_flags)
        for part in parts[:-1]:
            next_descriptor = os.open(
                part,
                directory_flags,
                dir_fd=directory_descriptor,
            )
            os.close(directory_descriptor)
            directory_descriptor = next_descriptor
        return os.open(
            parts[-1],
            common_flags,
            dir_fd=directory_descriptor,
        )
    except FileNotFoundError as exc:
        raise ContractError(f"{label} does not exist") from exc
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise ContractError(f"{label} traverses a symbolic link") from exc
        raise ContractError(f"could not securely open {label}") from exc
    finally:
        if directory_descriptor is not None:
            os.close(directory_descriptor)


def _read_bounded_descriptor(
    descriptor: int, maximum_bytes: int, label: str
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(
            descriptor,
            min(REFERENCE_READ_CHUNK_BYTES, maximum_bytes + 1 - total),
        )
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > maximum_bytes:
            raise ContractError(f"{label} exceeds the maximum accepted size")
    return b"".join(chunks)


def _file_identity(metadata: os.stat_result) -> tuple[int, ...]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _references_sha256(references: object) -> str:
    return _sha256_bytes(canonical_json(references).encode("ascii"))


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _reference_count(references: Sequence[Mapping[str, Any]]) -> int:
    return sum(2 + len(reference["probes"]) for reference in references)


def _require_mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ContractError(f"{label} must be an object")
    return value


def _require_exact_keys(
    value: Mapping[str, Any], expected: set[str], label: str
) -> None:
    keys = set(value)
    if keys != expected:
        raise ContractError(
            f"{label} has missing or unexpected keys: "
            f"missing={sorted(expected - keys)!r}, extra={sorted(keys - expected)!r}"
        )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate an immutable AGI cohort manifest and emit its serial plan."
        )
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "plan"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--manifest", type=Path, required=True)
        subparser.add_argument("--expected-repository-sha", required=True)
        subparser.add_argument("--repository-root", type=Path, required=True)
    return parser


def _main(arguments: Sequence[str]) -> int:
    args = _build_parser().parse_args(arguments)
    manifest = load_manifest(args.manifest)
    validated = validate_cohort(
        manifest,
        expected_repository_sha=args.expected_repository_sha,
        repository_root=args.repository_root,
    )
    if args.command == "validate":
        result: object = {
            "status": "valid",
            "manifest_sha256": manifest_sha256(validated["manifest"]),
            "referenced_files_sha256": _references_sha256(
                validated["references"]
            ),
            "repository_sha": validated["manifest"]["repository_sha"],
            "package_count": len(validated["manifest"]["packages"]),
            "referenced_file_count": _reference_count(validated["references"]),
        }
    elif args.command == "plan":
        result = _build_plan(validated)
    else:
        raise ContractError("unsupported command")
    print(canonical_json(result))
    return 0


def main() -> int:
    try:
        return _main(sys.argv[1:])
    except ContractError as exc:
        print(f"AGI cohort contract rejected input: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
