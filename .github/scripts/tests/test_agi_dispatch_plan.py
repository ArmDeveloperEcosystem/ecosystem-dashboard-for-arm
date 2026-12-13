from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml


SCRIPT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SCRIPT_ROOT / "agi_dispatch_plan.py"
sys.path.insert(0, str(SCRIPT_ROOT))

import agi_cohort_contract as cohort_contract  # noqa: E402
import agi_dispatch_plan as dispatcher  # noqa: E402


def valid_manifest() -> dict[str, object]:
    return {
        "schema": cohort_contract.MANIFEST_SCHEMA,
        "version": cohort_contract.MANIFEST_VERSION,
        "execution_lane": cohort_contract.EXECUTION_LANE,
        "publishable": False,
        "packages": [
            {
                "slug": "libkrun",
                "adapter": "agi-libkrun-v1",
                "workflow": ".github/workflows/agi-libkrun-validation.yml",
                "lockfile": (
                    ".github/runner/agi/libkrun-packages.ubuntu-26.04.lock"
                ),
                "probes": [
                    ".github/runner/agi/libkrun-api-probe.py",
                    ".github/runner/agi/libkrun-consumer.c",
                ],
                "timeout_minutes": 45,
            }
        ],
    }


def package_record(manifest: dict[str, object]) -> dict[str, object]:
    return manifest["packages"][0]  # type: ignore[index,return-value]


def run_git(root: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["/usr/bin/git", "-C", str(root), *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def initialize_repository(root: Path) -> str:
    run_git(root, "init", "--quiet")
    run_git(root, "branch", "--move", "main")
    run_git(root, "config", "user.name", "AGI Dispatch Plan Tests")
    run_git(
        root,
        "config",
        "user.email",
        "agi-dispatch-tests@example.invalid",
    )
    run_git(root, "remote", "add", "origin", dispatcher.UPSTREAM_REMOTE_URL)
    run_git(root, "add", "--all")
    run_git(root, "commit", "--quiet", "-m", "initial fixture")
    return run_git(root, "rev-parse", "HEAD")


def materialize_libkrun_references(root: Path) -> None:
    paths = (
        ".github/workflows/test-libkrun.yml",
        ".github/workflows/agi-libkrun-validation.yml",
        ".github/runner/agi/libkrun-packages.ubuntu-26.04.lock",
        ".github/runner/agi/libkrun-api-probe.py",
        ".github/runner/agi/libkrun-consumer.c",
    )
    for relative_path in paths:
        target = root.joinpath(*relative_path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"fixture:{relative_path}\n", encoding="ascii")


class AgiDispatchPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        self.root = self.base / "repository"
        self.root.mkdir()
        materialize_libkrun_references(self.root)
        self.repository_sha = initialize_repository(self.root)
        self.upstream = self.base / "trusted-upstream.git"
        subprocess.run(
            [
                "/usr/bin/git",
                "clone",
                "--quiet",
                "--bare",
                str(self.root),
                str(self.upstream),
            ],
            check=True,
        )
        run_git(self.upstream, "config", "uploadpack.allowFilter", "true")
        run_git(self.root, "remote", "add", "test-upstream", str(self.upstream))
        self.upstream_url = self.upstream.as_uri()
        self.manifest = valid_manifest()
        self.manifest_path = self.write_manifest()

    def tearDown(self) -> None:
        self.temporary.cleanup()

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

    def commit_and_publish(self, message: str) -> None:
        run_git(self.root, "add", "--all")
        run_git(self.root, "commit", "--quiet", "-m", message)
        self.repository_sha = run_git(self.root, "rev-parse", "HEAD")
        run_git(self.root, "push", "--quiet", "test-upstream", "HEAD:main")
        self.write_manifest()

    def plan(
        self,
        *,
        upstream_repository: object = dispatcher.UPSTREAM_REPOSITORY,
        reviewed_commit_sha: object | None = None,
        manifest_path: Path | None = None,
        repository_root: Path | None = None,
        upstream_url: str | None = None,
    ) -> dict[str, object]:
        with mock.patch.object(
            dispatcher,
            "_trusted_upstream_fetch_url",
            return_value=upstream_url or self.upstream_url,
        ):
            return dispatcher.build_dispatch_plan(
                upstream_repository=upstream_repository,
                reviewed_commit_sha=(
                    self.repository_sha
                    if reviewed_commit_sha is None
                    else reviewed_commit_sha
                ),
                manifest_path=manifest_path or self.manifest_path,
                repository_root=repository_root or self.root,
            )

    def test_plan_is_deterministic_serial_and_credential_free(self) -> None:
        first = self.plan()
        second = self.plan()
        self.assertEqual(first, second)
        self.assertEqual(dispatcher.DISPATCH_PLAN_SCHEMA, first["schema"])
        self.assertEqual(self.repository_sha, first["reviewed_commit_sha"])
        self.assertEqual(1, first["max_parallel"])
        self.assertFalse(first["publishable"])
        self.assertEqual(
            {
                "status": "approved",
                "reason": dispatcher.APPROVED_OS_DELTA_REASON,
            },
            first["expected_os_delta"],
        )

        serialized = dispatcher.canonical_json(first)
        self.assertEqual(serialized, dispatcher.canonical_json(second))
        for forbidden in (
            "credential",
            "github_token",
            "private_key",
            "password",
            "secret",
        ):
            self.assertNotIn(forbidden, serialized.lower())

        body = dict(first)
        plan_digest = body.pop("plan_sha256")
        self.assertEqual(
            hashlib.sha256(
                dispatcher.canonical_json(body).encode("ascii")
            ).hexdigest(),
            plan_digest,
        )

    def test_plan_binds_workflow_and_every_test_scope_blob(self) -> None:
        plan = self.plan()
        dispatch = plan["dispatch"]
        self.assertEqual("agi-libkrun-v1", dispatch["adapter"])
        self.assertNotIn("workflow", dispatch)
        self.assertEqual(
            dispatcher.UBUNTU_WORKFLOW_PATH,
            dispatch["ubuntu_workflow"]["path"],
        )
        self.assertEqual(
            dispatcher.AGI_WORKFLOW_PATH,
            dispatch["agi_workflow"]["path"],
        )
        for lane in ("ubuntu_workflow", "agi_workflow"):
            self.assertEqual({"path", "sha256"}, set(dispatch[lane]))
        self.assertNotEqual(
            dispatch["ubuntu_workflow"]["path"],
            dispatch["agi_workflow"]["path"],
        )
        references = [
            dispatch["ubuntu_workflow"],
            dispatch["agi_workflow"],
            *dispatch["test_scope"],
        ]
        self.assertEqual(5, len(references))
        for reference in references:
            target = self.root.joinpath(*reference["path"].split("/"))
            self.assertEqual(
                hashlib.sha256(target.read_bytes()).hexdigest(),
                reference["sha256"],
            )

        expected_scope_digest = hashlib.sha256(
            dispatcher.canonical_json(dispatch["test_scope"]).encode("ascii")
        ).hexdigest()
        self.assertEqual(expected_scope_digest, dispatch["test_scope_sha256"])

        original_plan_digest = plan["plan_sha256"]
        for lane in ("ubuntu_workflow", "agi_workflow"):
            changed = copy.deepcopy(plan)
            changed.pop("plan_sha256")
            changed["dispatch"][lane]["sha256"] = "0" * 64
            self.assertNotEqual(
                original_plan_digest,
                hashlib.sha256(
                    dispatcher.canonical_json(changed).encode("ascii")
                ).hexdigest(),
            )

    def test_missing_lane_workflow_is_rejected(self) -> None:
        for relative_path in (
            dispatcher.UBUNTU_WORKFLOW_PATH,
            dispatcher.AGI_WORKFLOW_PATH,
        ):
            with self.subTest(relative_path=relative_path):
                with self.subTest(), tempfile.TemporaryDirectory() as temporary:
                    clone = Path(temporary) / "repository"
                    subprocess.run(
                        [
                            "/usr/bin/git",
                            "clone",
                            "--quiet",
                            str(self.upstream),
                            str(clone),
                        ],
                        check=True,
                    )
                    run_git(clone, "config", "user.name", "Missing Lane Test")
                    run_git(
                        clone,
                        "config",
                        "user.email",
                        "missing-lane@example.invalid",
                    )
                    run_git(
                        clone,
                        "remote",
                        "add",
                        "test-upstream",
                        str(self.upstream),
                    )
                    clone.joinpath(*relative_path.split("/")).unlink()
                    run_git(clone, "add", "--all")
                    run_git(clone, "commit", "--quiet", "-m", "remove lane")
                    sha = run_git(clone, "rev-parse", "HEAD")
                    run_git(
                        clone,
                        "push",
                        "--quiet",
                        "test-upstream",
                        "HEAD:main",
                    )
                    manifest = valid_manifest()
                    manifest_path = Path(temporary) / "cohort.yml"
                    manifest_path.write_text(
                        yaml.safe_dump(manifest, sort_keys=False),
                        encoding="utf-8",
                    )
                    with self.assertRaises(dispatcher.DispatchPlanError):
                        self.plan(
                            reviewed_commit_sha=sha,
                            manifest_path=manifest_path,
                            repository_root=clone,
                        )

    def test_symlinked_lane_workflow_is_rejected(self) -> None:
        ubuntu = self.root.joinpath(*dispatcher.UBUNTU_WORKFLOW_PATH.split("/"))
        ubuntu.unlink()
        ubuntu.symlink_to(Path(dispatcher.AGI_WORKFLOW_PATH).name)
        self.commit_and_publish("replace Ubuntu lane with symlink")
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "symbolic link"
        ):
            self.plan()

    def test_dirty_lane_workflow_is_rejected(self) -> None:
        ubuntu = self.root.joinpath(*dispatcher.UBUNTU_WORKFLOW_PATH.split("/"))
        ubuntu.write_text("dirty Ubuntu workflow\n", encoding="ascii")
        with self.assertRaises(dispatcher.DispatchPlanError):
            self.plan()

    def test_hidden_tampered_lane_workflow_is_rejected(self) -> None:
        relative_path = dispatcher.UBUNTU_WORKFLOW_PATH
        target = self.root.joinpath(*relative_path.split("/"))
        run_git(self.root, "update-index", "--skip-worktree", relative_path)
        target.write_text("hidden tampered workflow\n", encoding="ascii")
        self.assertEqual("", run_git(self.root, "status", "--porcelain=v1"))
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "do not match the exact reviewed commit"
        ):
            self.plan()

    def test_lane_workflow_path_swap_during_read_is_rejected(self) -> None:
        target = self.root.joinpath(*dispatcher.UBUNTU_WORKFLOW_PATH.split("/"))
        displaced = target.with_name(f"{target.name}.displaced")
        original_reader = cohort_contract._read_bounded_descriptor
        raced = False

        def swap_path(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            nonlocal raced
            if label == "Ubuntu reference workflow" and not raced:
                raced = True
                target.rename(displaced)
                target.write_text("swapped workflow\n", encoding="ascii")
            return original_reader(descriptor, maximum_bytes, label)

        with mock.patch.object(
            cohort_contract,
            "_read_bounded_descriptor",
            side_effect=swap_path,
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError, "changed while it was being read"
            ):
                self.plan()
        self.assertTrue(raced)

    def test_same_lane_workflow_path_is_rejected(self) -> None:
        with mock.patch.object(
            dispatcher,
            "UBUNTU_WORKFLOW_PATH",
            dispatcher.AGI_WORKFLOW_PATH,
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError, "must be distinct paths"
            ):
                self.plan()

    def test_wrong_agi_workflow_digest_is_rejected(self) -> None:
        manifest = cohort_contract.load_manifest(self.manifest_path)
        contract_plan = dispatcher._run_cohort_contract(
            manifest,
            reviewed_commit_sha=self.repository_sha,
            repository_root=self.root,
        )
        contract_plan["packages"][0]["workflow"]["sha256"] = "0" * 64
        with mock.patch.object(
            dispatcher,
            "_run_cohort_contract",
            return_value=contract_plan,
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError,
                "digest does not match the exact cohort contract",
            ):
                self.plan()

    def test_wrong_or_noncanonical_upstream_repository_is_rejected(self) -> None:
        for repository in (
            "ranimandepudi/ecosystem-dashboard-for-arm",
            dispatcher.UPSTREAM_REPOSITORY.lower(),
            f"https://github.com/{dispatcher.UPSTREAM_REPOSITORY}",
            None,
        ):
            with self.subTest(repository=repository):
                with self.assertRaisesRegex(
                    dispatcher.DispatchPlanError, "upstream_repository must be exactly"
                ):
                    self.plan(upstream_repository=repository)

    def test_fake_repo_with_right_origin_but_absent_commit_is_rejected(self) -> None:
        fake_root = self.base / "fake-repository"
        fake_root.mkdir()
        materialize_libkrun_references(fake_root)
        (fake_root / "fake-marker").write_text("not upstream\n", encoding="ascii")
        fake_sha = initialize_repository(fake_root)
        fake_manifest = valid_manifest()
        fake_manifest_path = self.base / "fake-cohort.yml"
        fake_manifest_path.write_text(
            yaml.safe_dump(fake_manifest, sort_keys=False), encoding="utf-8"
        )
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "not reachable from trusted upstream main"
        ):
            self.plan(
                reviewed_commit_sha=fake_sha,
                manifest_path=fake_manifest_path,
                repository_root=fake_root,
            )

    def test_valid_reviewed_commit_at_upstream_main_tip_is_accepted(self) -> None:
        self.assertEqual(self.repository_sha, self.plan()["reviewed_commit_sha"])

    def test_commit_agnostic_manifest_accepts_a_new_reviewed_main_tip(self) -> None:
        first = self.plan()
        manifest_bytes = self.manifest_path.read_bytes()
        (self.root / "reviewed-main-marker").write_text(
            "new reviewed main commit\n", encoding="ascii"
        )
        self.commit_and_publish("advance reviewed main")
        second = self.plan()
        self.assertEqual(manifest_bytes, self.manifest_path.read_bytes())
        self.assertNotEqual(first["reviewed_commit_sha"], second["reviewed_commit_sha"])
        self.assertEqual(
            first["cohort"]["manifest_sha256"],
            second["cohort"]["manifest_sha256"],
        )
        self.assertEqual(self.repository_sha, second["reviewed_commit_sha"])

    def test_local_origin_is_not_used_as_remote_provenance(self) -> None:
        run_git(
            self.root,
            "remote",
            "set-url",
            "origin",
            "https://github.com/attacker/fake.git",
        )
        self.assertEqual(self.repository_sha, self.plan()["reviewed_commit_sha"])

    def test_production_provenance_url_is_hardcoded(self) -> None:
        self.assertEqual(
            "https://github.com/ArmDeveloperEcosystem/"
            "ecosystem-dashboard-for-arm.git",
            dispatcher._trusted_upstream_fetch_url(),
        )

    def test_provenance_fetch_does_not_write_reviewed_worktree_refs(self) -> None:
        before = run_git(
            self.root,
            "for-each-ref",
            "--format=%(refname):%(objectname)",
        )
        self.plan()
        after = run_git(
            self.root,
            "for-each-ref",
            "--format=%(refname):%(objectname)",
        )
        self.assertEqual(before, after)

    def test_valid_reviewed_commit_behind_upstream_main_is_accepted(self) -> None:
        upstream_worktree = self.base / "upstream-worktree"
        subprocess.run(
            [
                "/usr/bin/git",
                "clone",
                "--quiet",
                str(self.upstream),
                str(upstream_worktree),
            ],
            check=True,
        )
        run_git(upstream_worktree, "config", "user.name", "Upstream Test")
        run_git(
            upstream_worktree,
            "config",
            "user.email",
            "upstream-test@example.invalid",
        )
        (upstream_worktree / "later-main-commit").write_text(
            "after reviewed commit\n", encoding="ascii"
        )
        run_git(upstream_worktree, "add", "--all")
        run_git(
            upstream_worktree,
            "commit",
            "--quiet",
            "-m",
            "advance trusted main",
        )
        run_git(upstream_worktree, "push", "--quiet", "origin", "HEAD:main")
        self.assertEqual(self.repository_sha, self.plan()["reviewed_commit_sha"])

    def test_unmerged_local_commit_is_rejected(self) -> None:
        (self.root / "unmerged-change").write_text(
            "not on trusted main\n", encoding="ascii"
        )
        run_git(self.root, "add", "--all")
        run_git(self.root, "commit", "--quiet", "-m", "unmerged change")
        self.repository_sha = run_git(self.root, "rev-parse", "HEAD")
        self.write_manifest()
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "not reachable from trusted upstream main"
        ):
            self.plan()

    def test_upstream_fetch_failure_has_bounded_diagnostic(self) -> None:
        missing = (self.base / "missing-upstream.git").as_uri()
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, r"\Atrusted upstream fetch failed\Z"
        ):
            self.plan(upstream_url=missing)

    def test_upstream_fetch_timeout_has_bounded_diagnostic(self) -> None:
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, r"\Atrusted upstream fetch timed out\Z"
        ):
            dispatcher._run_process(
                [sys.executable, "-c", "import time; time.sleep(2)"],
                timeout=0.05,
                label="trusted upstream fetch",
            )

    def test_upstream_fetch_oversize_has_bounded_diagnostic(self) -> None:
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError,
            r"\Atrusted upstream fetch output exceeded the accepted limit\Z",
        ):
            dispatcher._run_process(
                [sys.executable, "-c", "print('x' * 4096)"],
                timeout=5,
                label="trusted upstream fetch",
                maximum_output_bytes=128,
            )

    def test_wrong_and_malformed_reviewed_sha_are_rejected(self) -> None:
        for sha, message in (
            ("B" * 40, "full lowercase Git SHA"),
            ("b" * 39, "full lowercase Git SHA"),
            ("b" * 40, "not reachable from trusted upstream main"),
            (None, "full lowercase Git SHA"),
        ):
            with self.subTest(sha=sha):
                with self.assertRaisesRegex(dispatcher.DispatchPlanError, message):
                    with mock.patch.object(
                        dispatcher,
                        "_trusted_upstream_fetch_url",
                        return_value=self.upstream_url,
                    ):
                        dispatcher.build_dispatch_plan(
                            upstream_repository=dispatcher.UPSTREAM_REPOSITORY,
                            reviewed_commit_sha=sha,
                            manifest_path=self.manifest_path,
                            repository_root=self.root,
                        )

    def test_manifest_cannot_supply_its_own_repository_sha(self) -> None:
        self.manifest["repository_sha"] = "b" * 40
        self.write_manifest()
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "cohort manifest was rejected"
        ):
            self.plan()

    def test_non_libkrun_adapter_is_rejected_before_dispatch(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        package = package_record(manifest)
        package.update(
            {
                "slug": "other",
                "adapter": "agi-other-v1",
                "workflow": ".github/workflows/agi-other-validation.yml",
                "lockfile": (
                    ".github/runner/agi/other-packages.ubuntu-26.04.lock"
                ),
                "probes": [".github/runner/agi/other-smoke.py"],
            }
        )
        self.write_manifest(manifest)
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "static allowlisted libkrun adapter"
        ):
            self.plan()

    def test_reordered_static_probe_scope_is_rejected(self) -> None:
        package_record(self.manifest)["probes"].reverse()  # type: ignore[union-attr]
        self.write_manifest()
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "static allowlisted libkrun adapter"
        ):
            self.plan()

    def test_malformed_manifest_is_rejected(self) -> None:
        self.manifest_path.write_text("packages: [\n", encoding="ascii")
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "cohort manifest was rejected"
        ):
            self.plan()

    def test_manifest_symlink_is_rejected(self) -> None:
        target = self.base / "real-cohort.yml"
        self.manifest_path.rename(target)
        self.manifest_path.symlink_to(target)
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "symbolic link"
        ):
            self.plan()

    def test_manifest_path_swap_during_read_is_rejected(self) -> None:
        displaced = self.base / "displaced-cohort.yml"
        original_reader = cohort_contract._read_bounded_descriptor
        raced = False

        def swap_path(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            nonlocal raced
            if label == "manifest" and not raced:
                raced = True
                self.manifest_path.rename(displaced)
                self.manifest_path.write_text("{}\n", encoding="ascii")
            return original_reader(descriptor, maximum_bytes, label)

        with mock.patch.object(
            cohort_contract,
            "_read_bounded_descriptor",
            side_effect=swap_path,
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError, "changed while it was being read"
            ):
                self.plan()
        self.assertTrue(raced)

    def test_oversized_manifest_is_rejected_before_read(self) -> None:
        self.manifest_path.write_bytes(b"x" * 129)

        def unexpected_read(
            descriptor: int, maximum_bytes: int, label: str
        ) -> bytes:
            raise AssertionError("oversized manifest was read")

        with (
            mock.patch.object(cohort_contract, "MAX_MANIFEST_BYTES", 128),
            mock.patch.object(
                cohort_contract,
                "_read_bounded_descriptor",
                side_effect=unexpected_read,
            ),
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError, "maximum accepted size"
            ):
                self.plan()

    def test_symlinked_reference_is_rejected_by_exact_commit_contract(self) -> None:
        probe_path = package_record(self.manifest)["probes"][0]
        other_path = package_record(self.manifest)["probes"][1]
        probe = self.root.joinpath(*probe_path.split("/"))
        other = self.root.joinpath(*other_path.split("/"))
        probe.unlink()
        probe.symlink_to(other)
        run_git(self.root, "add", "--all")
        run_git(self.root, "commit", "--quiet", "-m", "symlink probe")
        self.repository_sha = run_git(self.root, "rev-parse", "HEAD")
        run_git(self.root, "push", "--quiet", "test-upstream", "HEAD:main")
        self.write_manifest()
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "cohort contract rejected"
        ):
            self.plan()

    def test_hostile_git_environment_is_not_forwarded(self) -> None:
        poison = {
            "GIT_DIR": str(self.base / "attacker.git"),
            "GIT_WORK_TREE": str(self.base / "attacker-worktree"),
            "GIT_INDEX_FILE": str(self.base / "attacker-index"),
            "GIT_OBJECT_DIRECTORY": str(self.base / "attacker-objects"),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(
                self.base / "attacker-alternates"
            ),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "core.fsmonitor",
            "GIT_CONFIG_VALUE_0": "attacker-command",
            "GITHUB_TOKEN": "must-not-cross-process-boundary",
        }
        real_popen = subprocess.Popen
        observed_calls = 0

        def inspect_call(*args: object, **kwargs: object) -> object:
            nonlocal observed_calls
            observed_calls += 1
            environment = kwargs.get("env")
            self.assertIsInstance(environment, dict)
            assert isinstance(environment, dict)
            self.assertEqual("1", environment["GIT_NO_REPLACE_OBJECTS"])
            self.assertEqual("0", environment["GIT_CONFIG_COUNT"])
            for variable in poison:
                if variable != "GIT_CONFIG_COUNT":
                    self.assertNotIn(variable, environment)
            self.assertEqual("/bin/false", environment["GIT_ASKPASS"])
            self.assertEqual("/bin/false", environment["SSH_ASKPASS"])
            return real_popen(*args, **kwargs)

        with (
            mock.patch.dict(os.environ, poison, clear=False),
            mock.patch.object(
                dispatcher.subprocess, "Popen", side_effect=inspect_call
            ),
        ):
            self.plan()
        self.assertGreaterEqual(observed_calls, 2)

    def test_repository_root_symlink_is_rejected(self) -> None:
        link = self.base / "repository-link"
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaisesRegex(
            dispatcher.DispatchPlanError, "non-symlink directory"
        ):
            self.plan(repository_root=link)

    def test_tampered_contract_shape_fails_closed(self) -> None:
        valid = self.plan()
        contract_plan = {
            "schema": cohort_contract.PLAN_SCHEMA,
            "version": cohort_contract.PLAN_VERSION,
            "manifest_sha256": valid["cohort"]["manifest_sha256"],
            "referenced_files_sha256": valid["cohort"][
                "referenced_files_sha256"
            ],
            "repository_sha": self.repository_sha,
            "execution_lane": cohort_contract.EXECUTION_LANE,
            "publishable": False,
            "max_parallel": 1,
            "packages": [],
            "unexpected": True,
        }
        with mock.patch.object(
            dispatcher, "_run_cohort_contract", return_value=contract_plan
        ):
            with self.assertRaisesRegex(
                dispatcher.DispatchPlanError, "missing or unexpected keys"
            ):
                self.plan()

    def test_cli_emits_one_canonical_json_document(self) -> None:
        arguments = [
            "--upstream-repository",
            dispatcher.UPSTREAM_REPOSITORY,
            "--reviewed-commit-sha",
            self.repository_sha,
            "--manifest",
            str(self.manifest_path),
            "--repository-root",
            str(self.root),
        ]
        outputs: list[str] = []
        for _ in range(2):
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.object(
                    dispatcher,
                    "_trusted_upstream_fetch_url",
                    return_value=self.upstream_url,
                ),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                self.assertEqual(0, dispatcher._main(arguments))
            self.assertEqual("", stderr.getvalue())
            outputs.append(stdout.getvalue())
        payload = json.loads(outputs[0])
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(
            dispatcher.canonical_json(payload) + "\n", outputs[0]
        )

    def test_cli_rejects_fork_repository_without_output(self) -> None:
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--upstream-repository",
                "attacker/ecosystem-dashboard-for-arm",
                "--reviewed-commit-sha",
                self.repository_sha,
                "--manifest",
                str(self.manifest_path),
                "--repository-root",
                str(self.root),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(1, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("upstream_repository must be exactly", result.stderr)


if __name__ == "__main__":
    unittest.main()
