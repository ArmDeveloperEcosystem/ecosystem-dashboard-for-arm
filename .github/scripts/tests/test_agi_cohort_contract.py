from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml


SCRIPT_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = SCRIPT_ROOT / "agi_cohort_contract.py"
CANARY = REPOSITORY_ROOT / ".github/runner/agi/cohorts/canary-001.yml"
SCHEMA = REPOSITORY_ROOT / ".github/runner/agi/cohort-manifest.schema.json"
INTEGRATION_SHA = "e4b4827cd0b9201c14bbfb4f7b92d3c16bbc6616"
sys.path.insert(0, str(SCRIPT_ROOT))

import agi_cohort_contract as contract  # noqa: E402


def valid_manifest(slug: str = "alpha") -> dict[str, object]:
    return {
        "schema": contract.MANIFEST_SCHEMA,
        "version": contract.MANIFEST_VERSION,
        "repository_sha": INTEGRATION_SHA,
        "execution_lane": contract.EXECUTION_LANE,
        "publishable": False,
        "packages": [
            {
                "slug": slug,
                "adapter": f"agi-{slug}-v1",
                "workflow": f".github/workflows/agi-{slug}-validation.yml",
                "lockfile": (
                    f".github/runner/agi/{slug}-packages.ubuntu-26.04.lock"
                ),
                "probes": [
                    f".github/runner/agi/{slug}-smoke.py",
                    f".github/runner/agi/{slug}-consumer.c",
                ],
                "timeout_minutes": 30,
            }
        ],
    }


def package_record(manifest: dict[str, object]) -> dict[str, object]:
    return manifest["packages"][0]  # type: ignore[index,return-value]


def materialize_references(root: Path, manifest: dict[str, object]) -> None:
    for package in manifest["packages"]:  # type: ignore[union-attr]
        paths = [
            package["workflow"],
            package["lockfile"],
            *package["probes"],
        ]
        for raw_path in paths:
            path = root.joinpath(*raw_path.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"fixture:{raw_path}\n".encode("ascii"))


def run_git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def initialize_repository(root: Path) -> str:
    run_git(root, "init", "--quiet")
    run_git(root, "config", "user.name", "AGI Cohort Contract Tests")
    run_git(root, "config", "user.email", "agi-contract-tests@example.invalid")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--quiet", "-m", "initial fixture")
    return run_git(root, "rev-parse", "HEAD")


class AgiCohortContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "repository"
        self.root.mkdir()
        self.manifest = valid_manifest()
        materialize_references(self.root, self.manifest)
        self.repository_sha = initialize_repository(self.root)
        self.manifest["repository_sha"] = self.repository_sha

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def assert_rejected(self, manifest: object, message: str) -> None:
        with self.assertRaisesRegex(contract.ContractError, message):
            contract.validate_manifest(manifest)

    def assert_context_rejected(
        self,
        manifest: object,
        message: str,
        *,
        expected_sha: str | None = None,
    ) -> None:
        with self.assertRaisesRegex(contract.ContractError, message):
            contract.validate_cohort(
                manifest,
                expected_repository_sha=expected_sha or self.repository_sha,
                repository_root=self.root,
            )

    def plan(self, manifest: object | None = None) -> dict[str, object]:
        return contract.build_plan(
            self.manifest if manifest is None else manifest,
            expected_repository_sha=self.repository_sha,
            repository_root=self.root,
        )

    def commit_changes(self, message: str = "fixture change") -> str:
        run_git(self.root, "add", "--all")
        run_git(self.root, "commit", "--quiet", "-m", message)
        self.repository_sha = run_git(self.root, "rev-parse", "HEAD")
        self.manifest["repository_sha"] = self.repository_sha
        return self.repository_sha

    def write_manifest(self, manifest: object | None = None) -> Path:
        path = self.base / "cohort.yml"
        path.write_text(
            yaml.safe_dump(
                self.manifest if manifest is None else manifest,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        return path

    def test_checked_in_canary_names_one_versioned_adapter_and_real_files(self) -> None:
        manifest = contract.load_manifest(CANARY)
        self.assertEqual(INTEGRATION_SHA, manifest["repository_sha"])
        self.assertEqual(1, len(manifest["packages"]))
        package = manifest["packages"][0]
        self.assertEqual("agi-libkrun-v1", package["adapter"])
        self.assertEqual(
            ".github/runner/agi/libkrun-packages.ubuntu-26.04.lock",
            package["lockfile"],
        )
        for relative_path in (
            package["workflow"],
            package["lockfile"],
            *package["probes"],
        ):
            reference = REPOSITORY_ROOT / relative_path
            self.assertTrue(reference.is_file())
            self.assertFalse(reference.is_symlink())
            self.assertRegex(
                hashlib.sha256(reference.read_bytes()).hexdigest(),
                r"\A[0-9a-f]{64}\Z",
            )

    def test_schema_describes_executable_checks_and_uniqueness(self) -> None:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        description = schema["description"]
        for phrase in (
            "trusted caller-supplied SHA",
            "clean top-level Git worktree",
            "regular non-symlink",
            "SHA-256 digests",
        ):
            self.assertIn(phrase, description)
        packages = schema["properties"]["packages"]
        self.assertEqual(1, packages["minItems"])
        self.assertEqual(1, packages["maxItems"])
        self.assertTrue(packages["uniqueItems"])
        self.assertTrue(
            packages["items"]["properties"]["probes"]["uniqueItems"]
        )
        self.assertIn("adapter", packages["items"]["required"])

    def test_schema_and_validator_share_path_adversarial_fixtures(self) -> None:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        properties = schema["properties"]["packages"]["items"]["properties"]
        fixtures = (
            (
                "lockfile",
                ".github/runner/agi/alpha-packages.ubuntu-26.04.lock",
                True,
            ),
            (
                "lockfile",
                ".github/runner/agi/../alpha-packages.ubuntu-26.04.lock",
                False,
            ),
            ("probes", ".github/runner/agi/alpha-smoke.py", True),
            ("probes", ".github/runner/agi/alpha/../secret.py", False),
            ("probes", ".github/runner/agi/alpha//smoke.py", False),
        )
        for field, path, accepted in fixtures:
            with self.subTest(field=field, path=path):
                pattern = (
                    properties[field]["items"]["pattern"]
                    if field == "probes"
                    else properties[field]["pattern"]
                )
                self.assertEqual(accepted, re.fullmatch(pattern, path) is not None)
                manifest = valid_manifest()
                package = package_record(manifest)
                package[field] = [path] if field == "probes" else path
                if accepted:
                    contract.validate_manifest(manifest)
                else:
                    message = field[:-1] if field == "probes" else field
                    self.assert_rejected(manifest, message)

    def test_manifest_hash_uses_canonical_validated_json(self) -> None:
        expected = hashlib.sha256(
            contract.canonical_json(
                contract.validate_manifest(self.manifest)
            ).encode("ascii")
        ).hexdigest()
        self.assertEqual(expected, contract.manifest_sha256(self.manifest))

    def test_mapping_order_does_not_change_plan(self) -> None:
        second = dict(reversed(list(self.manifest.items())))
        package = package_record(self.manifest)
        second["packages"] = [dict(reversed(list(package.items())))]
        plans = {
            contract.canonical_json(self.plan(candidate))
            for candidate in (
                self.manifest,
                second,
                copy.deepcopy(self.manifest),
                copy.deepcopy(second),
            )
        }
        self.assertEqual(1, len(plans))

    def test_plan_is_serial_and_binds_every_file_digest(self) -> None:
        plan = self.plan()
        self.assertEqual(1, plan["max_parallel"])
        self.assertFalse(plan["publishable"])
        self.assertEqual(
            contract.manifest_sha256(self.manifest), plan["manifest_sha256"]
        )
        package = plan["packages"][0]
        self.assertEqual(1, package["sequence"])
        self.assertEqual("agi-alpha-v1", package["adapter"])
        references = (
            package["workflow"],
            package["lockfile"],
            *package["probes"],
        )
        self.assertEqual(4, len(references))
        for reference in references:
            self.assertRegex(reference["sha256"], r"\A[0-9a-f]{64}\Z")

    def test_valid_but_wrong_repository_sha_is_rejected(self) -> None:
        self.assert_context_rejected(
            self.manifest,
            "does not match trusted SHA",
            expected_sha="b" * 40,
        )

    def test_invalid_expected_repository_sha_is_rejected(self) -> None:
        self.assert_context_rejected(
            self.manifest,
            "expected_repository_sha must be one full lowercase Git SHA",
            expected_sha="B" * 40,
        )

    def test_missing_reference_is_rejected(self) -> None:
        probe = package_record(self.manifest)["probes"][0]
        self.root.joinpath(*probe.split("/")).unlink()
        self.commit_changes("remove required probe")
        self.assert_context_rejected(self.manifest, "probe 1 does not exist")

    def test_reference_symlink_is_rejected(self) -> None:
        package = package_record(self.manifest)
        probe = self.root.joinpath(*package["probes"][0].split("/"))
        target = self.root.joinpath(*package["probes"][1].split("/"))
        probe.unlink()
        probe.symlink_to(target)
        self.commit_changes("replace probe with symlink")
        self.assert_context_rejected(self.manifest, "symbolic link")

    def test_git_replacement_object_cannot_change_commit_binding(self) -> None:
        original_sha = self.repository_sha
        relative_path = package_record(self.manifest)["probes"][0]
        target = self.root.joinpath(*relative_path.split("/"))
        original_bytes = target.read_bytes()

        target.write_text("replacement-object bytes\n", encoding="ascii")
        replacement_sha = self.commit_changes("replacement object fixture")
        run_git(self.root, "reset", "--hard", original_sha)
        self.repository_sha = original_sha
        self.manifest["repository_sha"] = original_sha
        run_git(self.root, "replace", original_sha, replacement_sha)

        self.assertEqual(
            "replacement-object bytes",
            run_git(self.root, "show", f"{original_sha}:{relative_path}"),
        )
        self.assertEqual(original_bytes, target.read_bytes())
        plan = self.plan()
        self.assertEqual(
            hashlib.sha256(original_bytes).hexdigest(),
            plan["packages"][0]["probes"][0]["sha256"],
        )

    def test_inherited_git_context_is_removed_from_every_git_call(self) -> None:
        poison = {
            "GIT_DIR": str(self.base / "attacker.git"),
            "GIT_WORK_TREE": str(self.base / "attacker-worktree"),
            "GIT_INDEX_FILE": str(self.base / "attacker-index"),
            "GIT_OBJECT_DIRECTORY": str(self.base / "attacker-objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(
                self.base / "attacker-alternates"
            ),
            "GIT_COMMON_DIR": str(self.base / "attacker-common"),
        }
        real_run = subprocess.run
        observed_calls = 0

        def inspect_git_call(*args: object, **kwargs: object) -> object:
            nonlocal observed_calls
            command = args[0]
            if isinstance(command, list) and command[0] == "git":
                observed_calls += 1
                self.assertEqual("--no-replace-objects", command[1])
                environment = kwargs.get("env")
                self.assertIsInstance(environment, dict)
                assert isinstance(environment, dict)
                self.assertEqual("1", environment["GIT_NO_REPLACE_OBJECTS"])
                for variable in poison:
                    self.assertNotIn(variable, environment)
            return real_run(*args, **kwargs)

        with (
            mock.patch.dict(os.environ, poison, clear=False),
            mock.patch.object(
                contract.subprocess, "run", side_effect=inspect_git_call
            ),
        ):
            self.plan()
        self.assertGreater(observed_calls, 0)

    def test_ignored_reference_must_exist_in_expected_git_tree(self) -> None:
        ignored_path = ".github/runner/agi/ignored-smoke.py"
        (self.root / ".gitignore").write_text(
            f"/{ignored_path}\n", encoding="ascii"
        )
        ignored = self.root.joinpath(*ignored_path.split("/"))
        ignored.write_text("ignored bytes\n", encoding="ascii")
        self.commit_changes("ignore adversarial reference")
        package_record(self.manifest)["probes"] = [ignored_path]
        self.assertEqual("", run_git(self.root, "status", "--porcelain=v1"))
        self.assert_context_rejected(
            self.manifest, "not a regular blob in expected_repository_sha"
        )

    def test_skip_worktree_cannot_hide_reference_byte_changes(self) -> None:
        relative_path = package_record(self.manifest)["probes"][0]
        target = self.root.joinpath(*relative_path.split("/"))
        run_git(self.root, "update-index", "--skip-worktree", relative_path)
        target.write_text("skip-worktree replacement\n", encoding="ascii")
        self.assertEqual("", run_git(self.root, "status", "--porcelain=v1"))
        self.assert_context_rejected(
            self.manifest, "bytes do not match the blob"
        )

    def test_assume_unchanged_cannot_hide_reference_byte_changes(self) -> None:
        relative_path = package_record(self.manifest)["probes"][0]
        target = self.root.joinpath(*relative_path.split("/"))
        run_git(self.root, "update-index", "--assume-unchanged", relative_path)
        target.write_text("assume-unchanged replacement\n", encoding="ascii")
        self.assertEqual("", run_git(self.root, "status", "--porcelain=v1"))
        self.assert_context_rejected(
            self.manifest, "bytes do not match the blob"
        )

    def test_reference_path_swap_during_read_is_rejected(self) -> None:
        relative_path = package_record(self.manifest)["probes"][0]
        target = self.root.joinpath(*relative_path.split("/"))
        displaced = target.with_name(f"{target.name}.displaced")
        original_reader = contract._read_bounded_descriptor
        raced = False

        def swap_path(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            nonlocal raced
            if label == "package 1 probe 1" and not raced:
                raced = True
                target.rename(displaced)
                target.write_text("replacement bytes\n", encoding="ascii")
            return original_reader(descriptor, maximum_bytes, label)

        with mock.patch.object(
            contract, "_read_bounded_descriptor", side_effect=swap_path
        ):
            self.assert_context_rejected(
                self.manifest, "changed while it was being read"
            )
        self.assertTrue(raced)

    def test_oversized_reference_is_rejected_before_read(self) -> None:
        relative_path = package_record(self.manifest)["probes"][0]
        target = self.root.joinpath(*relative_path.split("/"))
        run_git(self.root, "update-index", "--skip-worktree", relative_path)
        target.write_bytes(b"x" * 129)
        original_reader = contract._read_bounded_descriptor

        def reject_target_read(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            if label == "package 1 probe 1":
                raise AssertionError("oversized file was read")
            return original_reader(descriptor, maximum_bytes, label)

        with (
            mock.patch.object(contract, "MAX_REFERENCE_BYTES", 128),
            mock.patch.object(
                contract,
                "_read_bounded_descriptor",
                side_effect=reject_target_read,
            ),
        ):
            self.assert_context_rejected(
                self.manifest, "exceeds the maximum accepted size"
            )

    def test_parent_symlink_escape_is_rejected(self) -> None:
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "probe.py").write_text("outside\n", encoding="ascii")
        link = self.root / ".github/runner/agi/escape"
        link.symlink_to(outside, target_is_directory=True)
        package_record(self.manifest)["probes"] = [
            ".github/runner/agi/escape/probe.py"
        ]
        self.commit_changes("add escaping parent symlink")
        self.assert_context_rejected(self.manifest, "symbolic link")

    def test_non_regular_reference_is_rejected(self) -> None:
        package = package_record(self.manifest)
        probe = self.root.joinpath(*package["probes"][0].split("/"))
        probe.unlink()
        probe.mkdir()
        (probe / "tracked-sentinel").write_text("directory\n", encoding="ascii")
        self.commit_changes("replace probe with directory")
        self.assert_context_rejected(self.manifest, "regular non-symlink file")

    def test_committed_file_change_updates_bound_file_digest(self) -> None:
        first = self.plan()
        self.assertEqual(first, self.plan())
        package = package_record(self.manifest)
        probe = self.root.joinpath(*package["probes"][0].split("/"))
        probe.write_text("changed bytes\n", encoding="ascii")
        self.commit_changes("change probe bytes")
        second = self.plan()
        self.assertNotEqual(first["repository_sha"], second["repository_sha"])
        self.assertNotEqual(
            first["referenced_files_sha256"],
            second["referenced_files_sha256"],
        )
        self.assertNotEqual(
            first["packages"][0]["probes"][0]["sha256"],
            second["packages"][0]["probes"][0]["sha256"],
        )

    def test_wrong_clean_head_is_rejected(self) -> None:
        original_sha = self.repository_sha
        run_git(
            self.root,
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            "different head",
        )
        self.assert_context_rejected(
            self.manifest,
            "HEAD does not match expected_repository_sha",
            expected_sha=original_sha,
        )

    def test_dirty_tracked_worktree_is_rejected(self) -> None:
        package = package_record(self.manifest)
        probe = self.root.joinpath(*package["probes"][0].split("/"))
        probe.write_text("dirty tracked bytes\n", encoding="ascii")
        self.assert_context_rejected(self.manifest, "no tracked, staged, or untracked")

    def test_dirty_staged_worktree_is_rejected(self) -> None:
        package = package_record(self.manifest)
        probe = self.root.joinpath(*package["probes"][0].split("/"))
        probe.write_text("dirty staged bytes\n", encoding="ascii")
        run_git(self.root, "add", str(probe.relative_to(self.root)))
        self.assert_context_rejected(self.manifest, "no tracked, staged, or untracked")

    def test_dirty_untracked_worktree_is_rejected(self) -> None:
        (self.root / "untracked.txt").write_text("untrusted\n", encoding="ascii")
        self.assert_context_rejected(self.manifest, "no tracked, staged, or untracked")

    def test_non_git_repository_root_is_rejected_cleanly(self) -> None:
        plain_root = self.base / "plain-directory"
        plain_root.mkdir()
        materialize_references(plain_root, self.manifest)
        with self.assertRaisesRegex(contract.ContractError, "Git verification failed"):
            contract.validate_cohort(
                self.manifest,
                expected_repository_sha=self.repository_sha,
                repository_root=plain_root,
            )

    def test_missing_git_executable_is_rejected_cleanly(self) -> None:
        with mock.patch.object(
            contract.subprocess, "run", side_effect=FileNotFoundError
        ):
            self.assert_context_rejected(self.manifest, "Git executable is unavailable")

    def test_duplicate_yaml_key_is_rejected(self) -> None:
        text = yaml.safe_dump(self.manifest, sort_keys=False)
        text = text.replace("version: 1\n", "version: 1\nversion: 1\n", 1)
        with self.assertRaisesRegex(contract.ContractError, "duplicate key 'version'"):
            contract.parse_manifest_text(text)

    def test_yaml_alias_is_rejected(self) -> None:
        text = """schema: arm-dashboard-agi-cohort
version: 1
repository_sha: e4b4827cd0b9201c14bbfb4f7b92d3c16bbc6616
execution_lane: agi-ubuntu-26.04
publishable: false
packages:
  - &package
    slug: alpha
    workflow: .github/workflows/agi-alpha-validation.yml
    lockfile: .github/runner/agi/alpha-packages.ubuntu-26.04.lock
    probes:
      - .github/runner/agi/alpha-smoke.py
    timeout_minutes: 30
  - *package
"""
        with self.assertRaisesRegex(contract.ContractError, "aliases are not accepted"):
            contract.parse_manifest_text(text)

    def test_yaml_nesting_depth_is_bounded(self) -> None:
        text = "[" * (contract.MAX_YAML_DEPTH + 2) + "0" + "]" * (
            contract.MAX_YAML_DEPTH + 2
        )
        with self.assertRaisesRegex(contract.ContractError, "nesting depth"):
            contract.parse_manifest_text(text)

    def test_yaml_node_count_is_bounded(self) -> None:
        text = "[" + ",".join("0" for _ in range(contract.MAX_YAML_NODES + 1)) + "]"
        self.assertLess(len(text.encode("utf-8")), contract.MAX_MANIFEST_BYTES)
        with self.assertRaisesRegex(contract.ContractError, "node count"):
            contract.parse_manifest_text(text)

    def test_yaml_recursion_failure_is_wrapped_as_contract_error(self) -> None:
        with mock.patch.object(
            contract.yaml, "load", side_effect=RecursionError("adversarial YAML")
        ):
            with self.assertRaisesRegex(contract.ContractError, "recursion"):
                contract.parse_manifest_text("schema: value\n")

    def test_manifest_symlink_is_rejected(self) -> None:
        target = self.write_manifest()
        link = self.base / "cohort-link.yml"
        link.symlink_to(target)
        with self.assertRaisesRegex(contract.ContractError, "symbolic link"):
            contract.load_manifest(link)

    def test_manifest_path_swap_during_read_is_rejected(self) -> None:
        path = self.write_manifest()
        displaced = path.with_name("cohort-displaced.yml")
        original_reader = contract._read_bounded_descriptor
        raced = False

        def swap_path(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            nonlocal raced
            if label == "manifest" and not raced:
                raced = True
                path.rename(displaced)
                path.write_text("{}\n", encoding="ascii")
            return original_reader(descriptor, maximum_bytes, label)

        with mock.patch.object(
            contract, "_read_bounded_descriptor", side_effect=swap_path
        ):
            with self.assertRaisesRegex(contract.ContractError, "changed while"):
                contract.load_manifest(path)
        self.assertTrue(raced)

    def test_manifest_truncation_during_read_is_rejected(self) -> None:
        path = self.write_manifest()
        original_reader = contract._read_bounded_descriptor
        raced = False

        def truncate_path(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            nonlocal raced
            if label == "manifest" and not raced:
                raced = True
                path.write_bytes(b"{}\n")
            return original_reader(descriptor, maximum_bytes, label)

        with mock.patch.object(
            contract, "_read_bounded_descriptor", side_effect=truncate_path
        ):
            with self.assertRaisesRegex(contract.ContractError, "changed while"):
                contract.load_manifest(path)
        self.assertTrue(raced)

    def test_oversized_manifest_is_rejected_before_read(self) -> None:
        path = self.base / "oversized.yml"
        path.write_bytes(b"x" * 129)

        def reject_read(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            raise AssertionError("oversized manifest was read")

        with (
            mock.patch.object(contract, "MAX_MANIFEST_BYTES", 128),
            mock.patch.object(
                contract, "_read_bounded_descriptor", side_effect=reject_read
            ),
        ):
            with self.assertRaisesRegex(
                contract.ContractError, "exceeds the maximum accepted size"
            ):
                contract.load_manifest(path)

    def test_unknown_manifest_and_package_fields_are_rejected(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        manifest["surprise"] = True
        self.assert_rejected(manifest, "unexpected keys")

        manifest = copy.deepcopy(self.manifest)
        package_record(manifest)["surprise"] = True
        self.assert_rejected(manifest, "unexpected keys")

    def test_wrong_contract_identity_is_rejected(self) -> None:
        mutations = (
            ("schema", "other", "schema"),
            ("version", 2, "version"),
            ("repository_sha", "A" * 40, "lowercase Git SHA"),
            ("repository_sha", "a" * 39, "lowercase Git SHA"),
            ("execution_lane", "ubuntu-24.04-arm", "execution_lane"),
            ("publishable", True, "publishable"),
            ("publishable", 0, "publishable"),
        )
        for key, value, message in mutations:
            with self.subTest(key=key, value=value):
                manifest = copy.deepcopy(self.manifest)
                manifest[key] = value
                self.assert_rejected(manifest, message)

    def test_adapter_must_be_versioned_and_match_slug(self) -> None:
        for adapter in (
            "agi-alpha-v2",
            "agi-other-v1",
            "alpha-v1",
            "AGI-alpha-v1",
            1,
            None,
        ):
            with self.subTest(adapter=adapter):
                manifest = copy.deepcopy(self.manifest)
                package_record(manifest)["adapter"] = adapter
                self.assert_rejected(manifest, "adapter must be agi-alpha-v1")

    def test_exactly_one_package_and_timeout_are_enforced(self) -> None:
        empty = copy.deepcopy(self.manifest)
        empty["packages"] = []
        self.assert_rejected(empty, "exactly one package")

        oversized = copy.deepcopy(self.manifest)
        oversized["packages"] = [
            valid_manifest(f"package-{index}")["packages"][0]
            for index in range(1, 3)
        ]
        self.assert_rejected(oversized, "exactly one package")

        for timeout in (4, 46, True, 10.0, "10"):
            with self.subTest(timeout=timeout):
                manifest = copy.deepcopy(self.manifest)
                package_record(manifest)["timeout_minutes"] = timeout
                self.assert_rejected(manifest, "timeout_minutes")

    def test_cli_requires_trusted_sha_and_repository_root(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "validate", "--manifest", str(CANARY)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("--expected-repository-sha", result.stderr)
        self.assertIn("--repository-root", result.stderr)

    def test_cli_validate_and_plan_emit_canonical_json(self) -> None:
        manifest_path = self.write_manifest()
        common = [
            "--manifest",
            str(manifest_path),
            "--expected-repository-sha",
            self.repository_sha,
            "--repository-root",
            str(self.root),
        ]
        validate = subprocess.run(
            [sys.executable, str(SCRIPT), "validate", *common],
            check=True,
            capture_output=True,
            text=True,
        )
        plan = subprocess.run(
            [sys.executable, str(SCRIPT), "plan", *common],
            check=True,
            capture_output=True,
            text=True,
        )
        validation_payload = json.loads(validate.stdout)
        plan_payload = json.loads(plan.stdout)
        self.assertEqual("valid", validation_payload["status"])
        self.assertEqual(self.repository_sha, validation_payload["repository_sha"])
        self.assertEqual(1, validation_payload["package_count"])
        self.assertEqual(4, validation_payload["referenced_file_count"])
        self.assertEqual(1, plan_payload["max_parallel"])
        self.assertEqual(
            contract.canonical_json(validation_payload) + "\n", validate.stdout
        )
        self.assertEqual(contract.canonical_json(plan_payload) + "\n", plan.stdout)

    def test_cli_fails_closed_for_wrong_trusted_sha(self) -> None:
        manifest_path = self.write_manifest()
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "plan",
                "--manifest",
                str(manifest_path),
                "--expected-repository-sha",
                "b" * 40,
                "--repository-root",
                str(self.root),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(1, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("does not match trusted SHA", result.stderr)


if __name__ == "__main__":
    unittest.main()
