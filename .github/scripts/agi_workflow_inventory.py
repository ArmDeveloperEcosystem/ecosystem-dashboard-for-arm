#!/usr/bin/env python3
"""Build a deterministic, read-only inventory of package test workflows.

The workflow files are untrusted input.  This module only parses YAML with a
restricted loader and inspects the resulting scalar values; it never executes
workflow expressions, actions, or shell fragments.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any

import yaml


INVENTORY_SCHEMA = "arm-dashboard-agi-workflow-inventory"
INVENTORY_VERSION = 2
APPROVED_AGI_LANE = "agi-ubuntu-26.04"
MAX_WORKFLOW_BYTES = 262_144
MAX_YAML_DEPTH = 48
MAX_YAML_NODES = 50_000
GIT_TIMEOUT_SECONDS = 30
GIT_REPOSITORY_ENVIRONMENT_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
)

REQUIRED_OUTPUTS = ("package_slug", "tests_passed", "tests_failed")
CATEGORY_ORDER = (
    "hardware/KVM",
    "desktop/manual",
    "service/container",
    "source build",
    "package manager",
    "other",
)
RISK_ORDER = ("high", "medium", "low", "review")
RISK_BY_CATEGORY = {
    "hardware/KVM": "high",
    "desktop/manual": "high",
    "service/container": "medium",
    "source build": "medium",
    "package manager": "low",
    "other": "review",
}

_PACKAGE_FILENAME_RE = re.compile(r"\Atest-(.+)\.(?:yml|yaml)\Z", re.ASCII)
_FULL_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z", re.ASCII)
_GIT_OBJECT_ID_RE = re.compile(r"\A(?:[0-9a-f]{40}|[0-9a-f]{64})\Z", re.ASCII)
_ORCHESTRATION_FILENAME_RE = re.compile(
    r"\Atest-all-packages-(?:orchestrator|summary|batch[0-9]+)\.(?:yml|yaml)\Z",
    re.ASCII,
)
_SLUG_RE = re.compile(
    r"\A[A-Za-z0-9](?:[A-Za-z0-9_-]{0,98}[A-Za-z0-9])?\Z", re.ASCII
)
_OUTPUT_REFERENCE_RE = re.compile(
    r"\A\$\{\{\s*jobs\.([A-Za-z0-9_-]+)\.outputs\."
    r"([A-Za-z0-9_-]+)\s*\}\}\Z",
    re.ASCII,
)
_INSTALL_MODE_RE = re.compile(
    r"(?<![A-Za-z0-9_])install_mode\s*=\s*[\"']?"
    r"([A-Za-z0-9][A-Za-z0-9_-]{0,63})",
    re.IGNORECASE | re.ASCII,
)
_BASELINE_STEP_ID_RE = re.compile(r"\Atest([1-5])\Z", re.IGNORECASE | re.ASCII)
_BASELINE_STEP_NAME_RE = re.compile(
    r"\Atest\s*([1-5])(?:\b|\s*[-:])", re.IGNORECASE | re.ASCII
)
_INSTALL_STEP_NAME_RE = re.compile(
    r"\A(?:install|build|compile\s+and\s+install|download\s+and\s+install)\b",
    re.IGNORECASE | re.ASCII,
)
_EXCLUDED_STEP_NAME_RE = re.compile(
    r"(?:\Atest\s*6\b|\bregression\b|\bsummary\b)",
    re.IGNORECASE | re.ASCII,
)


class InventoryError(ValueError):
    """A workflow cannot be safely or unambiguously inventoried."""


def _run_git(root: Path, *arguments: str) -> bytes:
    """Run one bounded, non-interactive Git query against the repository."""

    environment = os.environ.copy()
    for variable in GIT_REPOSITORY_ENVIRONMENT_VARIABLES:
        environment.pop(variable, None)
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    command = (
        "git",
        "--no-replace-objects",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=/dev/null",
        "-C",
        str(root),
        *arguments,
    )
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=GIT_TIMEOUT_SECONDS,
            env=environment,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise InventoryError("repository root is not a readable Git worktree") from exc
    return completed.stdout


def _git_line(root: Path, *arguments: str) -> str:
    try:
        text = _run_git(root, *arguments).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InventoryError("Git returned non-UTF-8 repository metadata") from exc
    if text.endswith("\n"):
        text = text[:-1]
    if not text or "\n" in text or "\x00" in text:
        raise InventoryError("Git returned malformed repository metadata")
    return text


def _verify_repository_state(
    repository_root: Path, expected_repository_sha: str
) -> frozenset[str]:
    """Bind a clean worktree and its tracked files to one trusted commit."""

    if _FULL_SHA_RE.fullmatch(expected_repository_sha) is None:
        raise InventoryError("expected repository SHA must be 40 lowercase hex characters")

    root = repository_root.resolve()
    top_level = Path(_git_line(root, "rev-parse", "--show-toplevel")).resolve()
    if top_level != root:
        raise InventoryError("repository root must be the Git worktree top level")

    actual_sha = _git_line(root, "rev-parse", "--verify", "HEAD^{commit}")
    if _FULL_SHA_RE.fullmatch(actual_sha) is None:
        raise InventoryError("Git HEAD is not a full commit SHA")
    if actual_sha != expected_repository_sha:
        raise InventoryError(
            "repository HEAD does not match the expected repository SHA"
        )

    if _run_git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise InventoryError("repository worktree must be clean")

    tracked_raw = _run_git(root, "ls-files", "-z", "--", ".github/workflows")
    return _git_workflow_paths(tracked_raw)


def _git_workflow_paths(raw: bytes) -> frozenset[str]:
    try:
        tracked = raw.decode("utf-8").split("\x00")
    except UnicodeDecodeError as exc:
        raise InventoryError("Git returned non-UTF-8 tracked paths") from exc
    if tracked and tracked[-1] == "":
        tracked.pop()
    if any(not path or path.startswith("/") or "\x00" in path for path in tracked):
        raise InventoryError("Git returned malformed tracked paths")
    return frozenset(tracked)


def _read_committed_workflow_bytes(
    repository_root: Path, expected_repository_sha: str, relative_path: str
) -> bytes:
    """Read one bounded regular blob directly from the expected commit tree."""

    expected_path = relative_path.encode("utf-8")
    tree_raw = _run_git(
        repository_root,
        "ls-tree",
        "-z",
        "--full-tree",
        expected_repository_sha,
        "--",
        relative_path,
    )
    records = tree_raw.split(b"\x00")
    if records and records[-1] == b"":
        records.pop()
    if len(records) != 1:
        raise InventoryError(
            f"workflow is not a unique entry in the expected Git tree: {relative_path}"
        )

    try:
        header, tree_path = records[0].split(b"\t", 1)
        mode_raw, object_type_raw, object_id_raw = header.split(b" ", 2)
        mode = mode_raw.decode("ascii")
        object_type = object_type_raw.decode("ascii")
        object_id = object_id_raw.decode("ascii")
    except (UnicodeDecodeError, ValueError) as exc:
        raise InventoryError(
            f"Git returned malformed tree metadata for {relative_path}"
        ) from exc

    if tree_path != expected_path:
        raise InventoryError(f"Git returned the wrong tree path for {relative_path}")
    if mode not in {"100644", "100755"} or object_type != "blob":
        raise InventoryError(
            f"workflow must be a regular blob at the expected Git commit: {relative_path}"
        )
    if _GIT_OBJECT_ID_RE.fullmatch(object_id) is None:
        raise InventoryError(f"Git returned a malformed blob ID for {relative_path}")

    size_text = _git_line(repository_root, "cat-file", "-s", object_id)
    try:
        size = int(size_text, 10)
    except ValueError as exc:
        raise InventoryError(
            f"Git returned a malformed blob size for {relative_path}"
        ) from exc
    if size < 1 or size > MAX_WORKFLOW_BYTES:
        raise InventoryError(
            f"{relative_path} must contain between 1 and {MAX_WORKFLOW_BYTES} bytes"
        )

    raw = _run_git(repository_root, "cat-file", "blob", object_id)
    if len(raw) != size:
        raise InventoryError(f"Git blob changed while it was read: {relative_path}")
    return raw


class _InventorySafeLoader(yaml.SafeLoader):
    """SafeLoader with bounded composition and ambiguous YAML disabled."""

    def __init__(self, stream: object) -> None:
        self._inventory_depth = 0
        self._inventory_nodes = 0
        super().__init__(stream)

    def compose_node(self, parent: object, index: object) -> yaml.Node:
        if self.check_event(yaml.AliasEvent):
            raise InventoryError("YAML aliases are not accepted")

        self._inventory_depth += 1
        self._inventory_nodes += 1
        try:
            if self._inventory_depth > MAX_YAML_DEPTH:
                raise InventoryError("YAML nesting depth exceeds the limit")
            if self._inventory_nodes > MAX_YAML_NODES:
                raise InventoryError("YAML node count exceeds the limit")
            return super().compose_node(parent, index)
        finally:
            self._inventory_depth -= 1

    def construct_mapping(
        self, node: yaml.MappingNode, deep: bool = False
    ) -> dict[str, object]:
        if not isinstance(node, yaml.MappingNode):
            raise InventoryError("YAML mapping node is malformed")

        result: dict[str, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise InventoryError("YAML mapping keys must be strings")
            if key in result:
                raise InventoryError(f"YAML mapping contains duplicate key {key!r}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


# GitHub Actions uses "on" as a key.  Keep only JSON-style YAML booleans so
# YAML 1.1 does not silently coerce keys such as "on", "yes", or "no".
_InventorySafeLoader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag != "tag:yaml.org,2002:bool"
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_InventorySafeLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$", re.ASCII),
    list("tTfF"),
)


def _patterns(*expressions: str) -> tuple[re.Pattern[str], ...]:
    return tuple(
        re.compile(expression, re.IGNORECASE | re.ASCII)
        for expression in expressions
    )


_HARDWARE_PATTERNS = _patterns(
    r"/dev/kvm",
    r"\bkvm\b",
    r"\bqemu\b",
    r"\bfirecracker\b",
    r"\bmicrovm\b",
    r"\bhypervisor\b",
    r"\blibvirt\b",
    r"\bvirtuali[sz]ation\b",
    r"\bvfio\b",
    r"\bvhost\b",
    r"\bgpu\b",
    r"\bcuda\b",
    r"\bnvidia\b",
    r"\brocm\b",
    r"\bopencl\b",
    r"\bvulkan\b",
    r"\bfpga\b",
    r"\brdma\b",
    r"\binfiniband\b",
    r"\bdpdk\b",
    r"\bdevice[-_ /]plugin\b",
    r"\bhardware[-_ /]accelerator\b",
)
_DESKTOP_PATTERNS = _patterns(
    r"\bdesktop\b",
    r"\bmanual[-_ /]review\b",
    r"\bgraphical\b",
    r"\bgui\b",
    r"\bxvfb\b",
    r"\bwayland\b",
    r"\bx11\b",
    r"\bvnc\b",
    r"\bappimage\b",
    r"\belectron\b",
    r"\bgtk[0-9+.-]*\b",
    r"\bqt[0-9+.-]*\b",
    r"\bchromium\b",
    r"\bfirefox\b",
    r"\bdisplay[-_ ]server\b",
)
_SERVICE_PATTERNS = _patterns(
    r"\bdocker(?:file)?\b",
    r"\bpodman\b",
    r"\bcontainerd\b",
    r"\bcontainer(?:ized|s)?\b",
    r"\bkubernetes\b",
    r"\bk8s\b",
    r"\bhelm\b",
    r"\bsystemctl\b",
    r"\bmosquitto[ \t]+(?:-v[ \t]+)?-[cdp]\b",
    r"\bdaemon\b",
    r"\bserver\b",
    r"\bcluster\b",
    r"\bdocker[-_ ]compose\b",
)
_SOURCE_PATTERNS = _patterns(
    r"\bgithub[-_ /]source\b",
    r"\bsource[-_ /]build\b",
    r"\bsource[-_ /]archive\b",
    r"codeload\.github\.com",
    r"\bgit\s+clone\b",
    r"\bbuild-essential\b",
    r"(?:^|[\s;&|])\./configure(?:\s|$)",
    r"(?:^|[\s;&|])cmake(?:\s|$)",
    r"(?:^|[\s;&|])meson(?:\s|$)",
    r"(?:^|[\s;&|])ninja(?:\s|$)",
    r"\bcargo\s+build\b",
    r"\bgo\s+build\b",
    r"\bmvn(?:\s+[^\n]+)?\s+package\b",
    r"\bgradle(?:w)?(?:\s+[^\n]+)?\s+(?:build|assemble)\b",
)
_PACKAGE_MANAGER_PATTERNS = _patterns(
    r"\bpackage[-_ /]manager\b",
    r"\bubuntu[-_ /]package\b",
    r"\bapt-bootstrap\b",
    r"\bapt(?:-get)?\s+install\b",
    r"\bdnf\s+install\b",
    r"\byum\s+install\b",
    r"\bapk\s+add\b",
    r"\bpip[0-9]*\s+install\b",
    r"\bpython[0-9.]*\s+-m\s+pip\s+install\b",
    r"\bnpm\s+(?:ci|install)\b",
    r"\byarn\s+(?:add|install)\b",
    r"\bgem\s+install\b",
    r"\bsnap\s+install\b",
    r"\bconda\s+install\b",
    r"\bmamba\s+install\b",
)
_CONTAINER_INSTALL_PATTERNS = _patterns(
    r"\bdocker\s+(?:build|load|pull|run)\b",
    r"\bpodman\s+(?:build|load|pull|run)\b",
    r"\bhelm\s+install\b",
    r"\bkubectl\s+(?:apply|create)\b",
)
_ARTIFACT_INSTALL_PATTERNS = _patterns(
    r"/releases/download/",
    r"\bappimage\b",
    r"\bcurl\b[^\n]*(?:--output|-o\s)",
    r"\bwget\b",
    r"\btar\s+-(?:x|[^\s]*x)",
    r"\bunzip\b",
)


def canonical_json(payload: object) -> str:
    """Return the stable JSON representation used by the command line tool."""

    return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)


def parse_workflow_bytes(raw: object, label: str = "workflow") -> Mapping[str, Any]:
    """Parse one bounded UTF-8 YAML document without resolving aliases."""

    if not isinstance(raw, bytes):
        raise InventoryError(f"{label} input must be bytes")
    if not raw or len(raw) > MAX_WORKFLOW_BYTES:
        raise InventoryError(
            f"{label} must contain between 1 and {MAX_WORKFLOW_BYTES} bytes"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InventoryError(f"{label} is not valid UTF-8") from exc

    try:
        payload = yaml.load(text, Loader=_InventorySafeLoader)
    except InventoryError:
        raise
    except (RecursionError, yaml.YAMLError) as exc:
        raise InventoryError(f"{label} is not valid restricted YAML") from exc
    if not isinstance(payload, Mapping):
        raise InventoryError(f"{label} root must be a mapping")
    return payload


def _read_workflow_bytes(path: Path) -> bytes:
    """Read one bounded regular workflow file without following a symlink."""

    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise InventoryError("secure no-follow file opens are unavailable")

    def signature(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
        return (
            metadata.st_dev,
            metadata.st_ino,
            metadata.st_mode,
            metadata.st_size,
            metadata.st_mtime_ns,
            metadata.st_ctime_ns,
        )

    descriptor: int | None = None
    try:
        before = path.lstat()
        if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
            raise InventoryError(f"{path} must be a regular file")
        if before.st_size < 1 or before.st_size > MAX_WORKFLOW_BYTES:
            raise InventoryError(
                f"{path} must contain between 1 and {MAX_WORKFLOW_BYTES} bytes"
            )

        descriptor = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | no_follow,
        )
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise InventoryError(f"{path} must be a regular file")
        if opened.st_size < 1 or opened.st_size > MAX_WORKFLOW_BYTES:
            raise InventoryError(
                f"{path} must contain between 1 and {MAX_WORKFLOW_BYTES} bytes"
            )
        if signature(before) != signature(opened):
            raise InventoryError(f"workflow changed while it was opened: {path}")

        chunks: list[bytes] = []
        remaining = MAX_WORKFLOW_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(65_536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after_read = os.fstat(descriptor)
        after_path = path.lstat()
    except InventoryError:
        raise
    except OSError as exc:
        raise InventoryError(f"could not read workflow {path}") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) < 1 or len(raw) > MAX_WORKFLOW_BYTES:
        raise InventoryError(
            f"{path} must contain between 1 and {MAX_WORKFLOW_BYTES} bytes"
        )
    if (
        signature(opened) != signature(after_read)
        or signature(opened) != signature(after_path)
        or len(raw) != opened.st_size
    ):
        raise InventoryError(f"workflow changed while it was read: {path}")
    return raw


def load_workflow(path: Path) -> Mapping[str, Any]:
    """Read and parse one regular workflow file."""

    return parse_workflow_bytes(_read_workflow_bytes(path), path.as_posix())


def _mapping(value: object, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise InventoryError(f"{label} must be a mapping")
    return value


def _bounded_text(value: object, label: str, *, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise InventoryError(f"{label} must be non-empty text without outer whitespace")
    if len(value) > maximum or any(ord(character) < 32 for character in value):
        raise InventoryError(f"{label} contains unsupported text")
    return value


def _canonical_runner(value: object, label: str) -> str:
    if isinstance(value, str):
        return _bounded_text(value, label)
    if isinstance(value, list):
        if not 1 <= len(value) <= 16:
            raise InventoryError(f"{label} label list is empty or too large")
        labels = [_bounded_text(item, f"{label} label") for item in value]
        if len(labels) != len(set(labels)):
            raise InventoryError(f"{label} contains duplicate labels")
        return " + ".join(sorted(labels))
    if isinstance(value, Mapping):
        try:
            rendered = canonical_json(value)
        except (TypeError, ValueError) as exc:
            raise InventoryError(f"{label} mapping is not JSON-compatible") from exc
        return _bounded_text(rendered, label, maximum=2_048)
    raise InventoryError(f"{label} must be text, a label list, or a mapping")


def _candidate_slug(path: Path) -> str | None:
    if _ORCHESTRATION_FILENAME_RE.fullmatch(path.name):
        return None
    match = _PACKAGE_FILENAME_RE.fullmatch(path.name)
    if match is None:
        return None
    slug = match.group(1)
    if _SLUG_RE.fullmatch(slug) is None:
        raise InventoryError(f"{path} has a non-canonical package slug in its filename")
    return slug


def _validate_package_contract(
    document: Mapping[str, Any], path: Path
) -> tuple[Mapping[str, Any], str]:
    triggers = _mapping(document.get("on"), f"{path} on")
    workflow_call = _mapping(
        triggers.get("workflow_call"), f"{path} on.workflow_call"
    )
    outputs = _mapping(
        workflow_call.get("outputs"), f"{path} on.workflow_call.outputs"
    )

    missing = sorted(set(REQUIRED_OUTPUTS) - set(outputs))
    if missing:
        raise InventoryError(
            f"{path} package workflow contract is missing outputs {missing!r}"
        )

    referenced_jobs: set[str] = set()
    for output_name in REQUIRED_OUTPUTS:
        descriptor = _mapping(
            outputs[output_name], f"{path} workflow output {output_name}"
        )
        value = _bounded_text(
            descriptor.get("value"), f"{path} workflow output {output_name}.value"
        )
        match = _OUTPUT_REFERENCE_RE.fullmatch(value)
        if match is None or match.group(2) != output_name:
            raise InventoryError(
                f"{path} workflow output {output_name} must reference the "
                "same job output"
            )
        referenced_jobs.add(match.group(1))

    if len(referenced_jobs) != 1:
        raise InventoryError(f"{path} required outputs reference different jobs")
    job_id = next(iter(referenced_jobs))
    jobs = _mapping(document.get("jobs"), f"{path} jobs")
    if job_id not in jobs:
        raise InventoryError(f"{path} references missing package job {job_id!r}")
    job = _mapping(jobs[job_id], f"{path} job {job_id}")
    job_outputs = _mapping(job.get("outputs"), f"{path} job {job_id}.outputs")
    missing_job_outputs = sorted(set(REQUIRED_OUTPUTS) - set(job_outputs))
    if missing_job_outputs:
        raise InventoryError(
            f"{path} package job is missing outputs {missing_job_outputs!r}"
        )
    for output_name in REQUIRED_OUTPUTS:
        _bounded_text(
            job_outputs[output_name], f"{path} job output {output_name}", maximum=2_048
        )
    if "runs-on" not in job:
        raise InventoryError(f"{path} package job is missing runs-on")
    return job, _canonical_runner(job["runs-on"], f"{path} runs-on")


def _flatten_text(value: object) -> str:
    parts: list[str] = []
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            for key, child in current.items():
                parts.append(key)
                stack.append(child)
        elif isinstance(current, list):
            stack.extend(current)
        elif isinstance(current, str):
            parts.append(current)
    return "\n".join(parts).casefold()


def _matches(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(text) is not None for pattern in patterns)


def _baseline_ordinal(step: Mapping[str, Any]) -> int | None:
    identifier = step.get("id")
    if isinstance(identifier, str):
        match = _BASELINE_STEP_ID_RE.fullmatch(identifier.strip())
        if match is not None:
            return int(match.group(1))
    name = step.get("name")
    if isinstance(name, str):
        match = _BASELINE_STEP_NAME_RE.match(name.strip())
        if match is not None:
            return int(match.group(1))
    return None


def _is_install_setup_step(step: Mapping[str, Any]) -> bool:
    identifier = step.get("id")
    name = step.get("name")
    if isinstance(identifier, str) and identifier.casefold() in {"install", "build"}:
        return True
    return isinstance(name, str) and _INSTALL_STEP_NAME_RE.match(name.strip()) is not None


def _is_excluded_step(step: Mapping[str, Any]) -> bool:
    identifier = step.get("id")
    if isinstance(identifier, str) and identifier.strip().casefold() in {
        "test6",
        "regression",
        "summary",
    }:
        return True
    name = step.get("name")
    return (
        isinstance(name, str)
        and _EXCLUDED_STEP_NAME_RE.search(name.strip()) is not None
    )


def _controlled_step_groups(
    job: Mapping[str, Any],
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """Return baseline installation steps and Tests 1-5 only."""

    steps = job.get("steps")
    if not isinstance(steps, list):
        return [], []

    # Exclusions win over a conflicting test number, even for the setup cutoff.
    mapped_steps = [
        step
        for step in steps
        if isinstance(step, Mapping) and not _is_excluded_step(step)
    ]
    ordinals = [_baseline_ordinal(step) for step in mapped_steps]
    baseline_indexes = [
        index for index, ordinal in enumerate(ordinals) if ordinal is not None
    ]
    first_baseline = min(baseline_indexes) if baseline_indexes else None

    installation: list[Mapping[str, Any]] = []
    baseline: list[Mapping[str, Any]] = []
    for index, (step, ordinal) in enumerate(zip(mapped_steps, ordinals)):
        if ordinal is not None:
            baseline.append(step)
        if ordinal == 1:
            installation.append(step)
            continue
        if _is_install_setup_step(step) and (
            first_baseline is None or index <= first_baseline
        ):
            installation.append(step)
    return installation, baseline


def _declared_lane_kind(job: Mapping[str, Any]) -> str | None:
    environment = job.get("env")
    if not isinstance(environment, Mapping) or "LANE_KIND" not in environment:
        return None
    return _bounded_text(environment["LANE_KIND"], "job env.LANE_KIND", maximum=200)


def _classification_job(document: Mapping[str, Any]) -> Mapping[str, Any]:
    jobs = document.get("jobs")
    if not isinstance(jobs, Mapping):
        raise InventoryError("workflow jobs must be a mapping for classification")
    mapped_jobs = [job for job in jobs.values() if isinstance(job, Mapping)]
    if len(mapped_jobs) != 1:
        raise InventoryError(
            "workflow must identify one package job for standalone classification"
        )
    return mapped_jobs[0]


def classify_workflow(
    document: Mapping[str, Any], job: Mapping[str, Any] | None = None
) -> str:
    """Classify controlled baseline evidence using the fixed priority order."""

    package_job = _classification_job(document) if job is None else job
    return _classify_job(package_job)[0]


def _classify_job(job: Mapping[str, Any]) -> tuple[str, str, bool]:
    """Return the primary category, install mode and independent isolation need."""

    installation, baseline = _controlled_step_groups(job)
    lane_text = (_declared_lane_kind(job) or "").casefold()
    install_text = _flatten_text(installation)
    baseline_text = _flatten_text(baseline)
    controlled_text = "\n".join((lane_text, install_text, baseline_text))
    install_mode = _infer_install_mode(install_text)
    needs_isolation = bool(
        job.get("container")
        or job.get("services")
        or _matches(controlled_text, _SERVICE_PATTERNS)
    )

    if _matches(controlled_text, _HARDWARE_PATTERNS):
        category = "hardware/KVM"
    elif _matches(controlled_text, _DESKTOP_PATTERNS):
        category = "desktop/manual"
    elif needs_isolation:
        category = "service/container"
    elif install_mode == "source build" or _matches(lane_text, _SOURCE_PATTERNS):
        category = "source build"
    elif install_mode == "other" and _matches(baseline_text, _SOURCE_PATTERNS):
        category = "source build"
    elif install_mode == "package manager" or _matches(
        lane_text, _PACKAGE_MANAGER_PATTERNS
    ):
        category = "package manager"
    else:
        category = "other"
    return category, install_mode, needs_isolation


def _map_declared_install_mode(mode: str) -> str:
    normalized = mode.casefold()
    if "source" in normalized or "build" in normalized:
        return "source build"
    if "appimage" in normalized:
        return "binary artifact"
    if any(token in normalized for token in ("container", "docker", "image")):
        return "container image"
    if any(
        token in normalized
        for token in ("package", "apt", "pip", "pypi", "npm", "snap", "conda")
    ):
        return "package manager"
    if any(token in normalized for token in ("artifact", "binary", "tar")):
        return "binary artifact"
    if "manual" in normalized:
        return "manual"
    return "other"


def infer_install_mode(job: Mapping[str, Any]) -> str:
    """Infer one stable high-level installation mode from the install step."""

    installation, _ = _controlled_step_groups(job)
    return _infer_install_mode(_flatten_text(installation))


def _infer_install_mode(text: str) -> str:
    declared = {
        _map_declared_install_mode(match.group(1))
        for match in _INSTALL_MODE_RE.finditer(text)
        if match.group(1).casefold() not in {"failed", "failure", "unresolved"}
    }
    priority = (
        "source build",
        "container image",
        "package manager",
        "binary artifact",
        "manual",
    )
    for mode in priority:
        if mode in declared:
            return mode

    if _matches(text, _SOURCE_PATTERNS):
        return "source build"
    if _matches(text, _CONTAINER_INSTALL_PATTERNS):
        return "container image"
    if _matches(text, _ARTIFACT_INSTALL_PATTERNS):
        return "binary artifact"
    if _matches(text, _PACKAGE_MANAGER_PATTERNS):
        return "package manager"
    if _matches(text, _DESKTOP_PATTERNS):
        return "manual"
    return "other"


def _lane_kind(job: Mapping[str, Any], category: str) -> str:
    declared = _declared_lane_kind(job)
    if declared is not None:
        return declared
    return {
        "hardware/KVM": "hardware-specialized",
        "desktop/manual": "manual-review",
        "service/container": "service-container",
    }.get(category, "standard")


def _blockers(
    *, category: str, runner: str, lane_kind: str, install_mode: str, needs_isolation: bool
) -> list[str]:
    blockers: set[str] = set()
    category_blocker = {
        "hardware/KVM": "specialized_hardware_or_kvm",
        "desktop/manual": "desktop_or_manual_validation",
        "other": "manual_classification",
    }.get(category)
    if category_blocker is not None:
        blockers.add(category_blocker)
    # Category priority must not hide independent installation or isolation needs.
    if needs_isolation:
        blockers.add("service_or_container_isolation")
    if category == "source build" or install_mode == "source build":
        blockers.add("source_build_toolchain")
    if runner != APPROVED_AGI_LANE:
        blockers.add("runner_migration_required")
    if "manual" in lane_kind.casefold():
        blockers.add("manual_review_lane")
    if install_mode == "other":
        blockers.add("install_mode_unresolved")
    return sorted(blockers)


def _workflow_row(
    *,
    path: Path,
    relative_path: str,
    slug: str,
    document: Mapping[str, Any],
    workflow_sha256: str,
) -> dict[str, Any]:
    job, runner = _validate_package_contract(document, path)
    category, install_mode, needs_isolation = _classify_job(job)
    lane_kind = _lane_kind(job, category)
    return {
        "path": relative_path,
        "slug": slug,
        "workflow_sha256": workflow_sha256,
        "category": category,
        "risk_tier": RISK_BY_CATEGORY[category],
        "runner": runner,
        "lane_kind": lane_kind,
        "install_mode": install_mode,
        "blockers": _blockers(
            category=category,
            runner=runner,
            lane_kind=lane_kind,
            install_mode=install_mode,
            needs_isolation=needs_isolation,
        ),
    }


def _candidate_paths(workflows_dir: Path) -> list[tuple[Path, str]]:
    try:
        metadata = workflows_dir.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise InventoryError(f"{workflows_dir} must be a regular directory")
        entries = list(workflows_dir.iterdir())
    except InventoryError:
        raise
    except OSError as exc:
        raise InventoryError(f"could not enumerate {workflows_dir}") from exc

    candidates: list[tuple[Path, str]] = []
    for path in sorted(entries, key=lambda item: item.name):
        slug = _candidate_slug(path)
        if slug is not None:
            candidates.append((path, slug))
    return candidates


def _aggregate_workflow_bytes(entries: Sequence[tuple[str, bytes]]) -> str:
    """Hash an ordered, length-framed set of workflow paths and exact bytes."""

    digest = hashlib.sha256()
    digest.update(b"arm-dashboard-agi-workflow-bytes-v1\x00")
    for relative_path, raw in entries:
        path_bytes = relative_path.encode("utf-8")
        digest.update(len(path_bytes).to_bytes(8, "big"))
        digest.update(path_bytes)
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


def build_inventory(
    repository_root: Path, expected_repository_sha: str
) -> dict[str, Any]:
    """Inventory the authoritative workflow directory under a repository root."""

    root = Path(repository_root).resolve()
    tracked_paths = _verify_repository_state(root, expected_repository_sha)
    workflows_dir = root / ".github" / "workflows"
    rows: list[dict[str, Any]] = []
    workflow_bytes: list[tuple[str, bytes]] = []
    slug_paths: dict[str, str] = {}

    # A clean index can still omit a committed workflow from a sparse checkout.
    candidates = _candidate_paths(workflows_dir)
    discovered = {path.relative_to(root).as_posix() for path, _ in candidates}
    untracked = discovered - tracked_paths
    if untracked:
        raise InventoryError(f"workflow is not tracked by Git: {min(untracked)}")
    tree_raw = _run_git(
        root,
        "ls-tree",
        "-z",
        "--name-only",
        "--full-tree",
        expected_repository_sha,
        "--",
        ".github/workflows/",
    )
    committed = {
        path for path in _git_workflow_paths(tree_raw)
        if _candidate_slug(Path(path)) is not None
    }
    if discovered != committed:
        raise InventoryError(
            "workflow candidate set differs from the expected Git tree: "
            f"{min(discovered ^ committed)}"
        )

    for path, slug in candidates:
        relative_path = path.relative_to(root).as_posix()
        if slug in slug_paths:
            raise InventoryError(
                f"duplicate package slug {slug!r} in "
                f"{slug_paths[slug]} and {relative_path}"
            )
        committed_raw = _read_committed_workflow_bytes(
            root, expected_repository_sha, relative_path
        )
        raw = _read_workflow_bytes(path)
        if raw != committed_raw:
            raise InventoryError(
                f"workflow bytes do not match the expected Git blob: {relative_path}"
            )
        document = parse_workflow_bytes(raw, relative_path)
        workflow_sha256 = hashlib.sha256(committed_raw).hexdigest()
        rows.append(
            _workflow_row(
                path=path,
                relative_path=relative_path,
                slug=slug,
                document=document,
                workflow_sha256=workflow_sha256,
            )
        )
        workflow_bytes.append((relative_path, raw))
        slug_paths[slug] = relative_path

    rows.sort(key=lambda row: (row["path"], row["slug"]))
    workflow_bytes.sort(key=lambda entry: entry[0])
    _verify_repository_state(root, expected_repository_sha)
    category_counts = Counter(row["category"] for row in rows)
    risk_counts = Counter(row["risk_tier"] for row in rows)
    lane_counts = Counter(row["lane_kind"] for row in rows)
    install_counts = Counter(row["install_mode"] for row in rows)
    blocked = sum(bool(row["blockers"]) for row in rows)
    return {
        "schema": INVENTORY_SCHEMA,
        "version": INVENTORY_VERSION,
        "repository_sha": expected_repository_sha,
        "workflow_bytes_sha256": _aggregate_workflow_bytes(workflow_bytes),
        "rows": rows,
        "summary": {
            "total": len(rows),
            "with_blockers": blocked,
            "without_blockers": len(rows) - blocked,
            "by_category": {
                category: category_counts[category] for category in CATEGORY_ORDER
            },
            "by_risk_tier": {risk: risk_counts[risk] for risk in RISK_ORDER},
            "by_lane_kind": {
                lane: lane_counts[lane] for lane in sorted(lane_counts)
            },
            "by_install_mode": {
                mode: install_counts[mode] for mode in sorted(install_counts)
            },
        },
    }


def _batch_registrations(raw: bytes, path: str) -> dict[str, str]:
    """Validate the whole jobs mapping using only the verified Git blob."""
    from batch_artifact_attestation import MAX_PACKAGES_PER_BATCH

    document = parse_workflow_bytes(raw, path)
    jobs = _mapping(document.get("jobs"), f"{path} jobs")
    summary = _mapping(jobs.get("summary"), f"{path} summary")
    if next(reversed(jobs)) != "summary" or "uses" in summary:
        raise InventoryError(f"{path} must end with the summary job")
    if not 1 <= len(jobs) - 1 <= MAX_PACKAGES_PER_BATCH:
        raise InventoryError(f"{path} has an invalid package count")

    registrations = {}
    for job, definition in jobs.items():
        if job == "summary":
            continue
        uses = _mapping(definition, f"{path} job {job}").get("uses")
        if (
            not re.fullmatch(r"test-[A-Za-z0-9][A-Za-z0-9_-]{0,99}", job)
            or not isinstance(uses, str)
            or not re.fullmatch(r"\./\.github/workflows/test-[A-Za-z0-9][A-Za-z0-9_-]*\.yml", uses)
        ):
            raise InventoryError(f"{path} has a malformed package job: {job}")
        registrations[job] = uses.removeprefix("./")
    if summary.get("needs") != list(registrations):
        raise InventoryError(f"{path} summary needs must match the ordered package jobs")
    return registrations


def build_batch_review(root: Path, inventory: dict[str, Any]) -> dict[str, Any]:
    """Join the complete inventory to the reviewed batches, never a dispatch plan."""
    from orchestration_contract import BATCH_COUNT, expected_workflow_path

    sha = inventory["repository_sha"]
    batches = {expected_workflow_path(i): i for i in range(1, BATCH_COUNT + 1)}
    tracked = _verify_repository_state(root, sha)
    actual = {
        path for path in tracked
        if re.fullmatch(r"\.github/workflows/test-all-packages-batch[0-9]+\.ya?ml", path)
    }
    if actual != batches.keys():
        raise InventoryError(f"unexpected batch set: {min(actual ^ batches.keys())}")

    registrations = {}
    seen_jobs: set[str] = set()
    for path, batch in batches.items():
        source = root / path
        committed = _read_committed_workflow_bytes(root, sha, path)
        if _read_workflow_bytes(source) != committed:
            raise InventoryError(f"batch differs from its Git blob: {path}")
        for job, package in _batch_registrations(committed, path).items():
            if package in registrations:
                raise InventoryError(f"workflow registered in multiple batches: {package}")
            if job in seen_jobs:
                raise InventoryError(f"duplicate job across batches: {job}")
            seen_jobs.add(job)
            registrations[package] = {"batch": batch, "job": job}
    paths = {row["path"] for row in inventory["rows"]}
    if paths != registrations.keys():
        raise InventoryError(f"batch coverage mismatch: {min(paths ^ registrations.keys())}")
    _verify_repository_state(root, sha)
    return {
        "schema": "arm-dashboard-agi-batch-review",
        "version": 1,
        "repository_sha": sha,
        "batch_count": BATCH_COUNT,
        "execution_enabled": False,
        "publishable": False,
        "rows": [row | registrations[row["path"]] for row in inventory["rows"]],
    }


def _review_waves(review: dict[str, Any]) -> dict[str, Any]:
    """Partition the verified batch map without changing blockers or admission."""
    size = 5
    rows = sorted(review["rows"], key=itemgetter("batch", "category", "job"))
    waves = []
    for _, group in groupby(rows, key=itemgetter("batch", "category")):
        members = list(group)
        waves.extend(members[i:i + size] for i in range(0, len(members), size))
    return {
        "schema": "arm-dashboard-agi-review-waves",
        "version": 1,
        "repository_sha": review["repository_sha"],
        "execution_enabled": False,
        "publishable": False,
        "waves": waves,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Emit a deterministic JSON inventory of package workflows."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="repository root containing .github/workflows",
    )
    parser.add_argument(
        "--expected-repository-sha",
        required=True,
        help="trusted full Git commit SHA expected at repository HEAD",
    )
    reports = parser.add_mutually_exclusive_group()
    reports.add_argument(
        "--batch-review",
        action="store_true",
        help="verify one-to-one batch coverage and include job names for manual review",
    )
    reports.add_argument(
        "--review-waves",
        action="store_true",
        help="group verified rows by batch and category for offline review only",
    )
    return parser


def _main(arguments: Sequence[str]) -> int:
    options = _build_parser().parse_args(arguments)
    root = options.repo_root.resolve()
    inventory = build_inventory(root, options.expected_repository_sha)
    if options.batch_review or options.review_waves:
        try:
            inventory = build_batch_review(root, inventory)
        except (ValueError, OSError) as exc:
            raise InventoryError(f"cannot verify batch registrations: {exc}") from exc
    if options.review_waves:
        inventory = _review_waves(inventory)
    print(canonical_json(inventory))
    return 0


def main() -> int:
    try:
        return _main(sys.argv[1:])
    except InventoryError as exc:
        print(f"AGI workflow inventory rejected input: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
