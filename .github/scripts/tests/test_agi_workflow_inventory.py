from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml


SCRIPT_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]

sys.path.insert(0, str(SCRIPT_ROOT))

import agi_workflow_inventory as inventory  # noqa: E402


EXPECTED_SHA = "1" * 40


def _system_git(root: Path, *arguments: str) -> bytes:
    environment = os.environ.copy()
    for variable in inventory.GIT_REPOSITORY_ENVIRONMENT_VARIABLES:
        environment.pop(variable, None)
    environment.pop("GIT_NO_REPLACE_OBJECTS", None)
    completed = subprocess.run(
        ("git", "-C", str(root), *arguments),
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )
    return completed.stdout


def _snapshot_workflows(root: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    workflows = root / ".github" / "workflows"
    if not workflows.is_dir():
        return {}, {}
    committed: dict[str, bytes] = {}
    modes: dict[str, str] = {}
    for path in workflows.iterdir():
        relative = path.relative_to(root).as_posix()
        metadata = path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            committed[relative] = os.readlink(path).encode("utf-8")
            modes[relative] = "120000"
        elif stat.S_ISREG(metadata.st_mode):
            committed[relative] = path.read_bytes()
            modes[relative] = (
                "100755" if metadata.st_mode & stat.S_IXUSR else "100644"
            )
    return committed, modes


def _tracked_workflow_bytes(committed_files: dict[str, bytes]) -> bytes:
    paths = sorted(committed_files)
    return ("\x00".join(paths) + ("\x00" if paths else "")).encode("utf-8")


def _git_query(
    root: Path,
    *arguments: str,
    head: str = EXPECTED_SHA,
    status: bytes = b"",
    committed_files: dict[str, bytes] | None = None,
    committed_modes: dict[str, str] | None = None,
) -> bytes:
    if committed_files is None:
        committed_files, snapshot_modes = _snapshot_workflows(root)
        if committed_modes is None:
            committed_modes = snapshot_modes
    if committed_modes is None:
        committed_modes = {}

    if arguments == ("rev-parse", "--show-toplevel"):
        return f"{root.resolve()}\n".encode("utf-8")
    if arguments == ("rev-parse", "--verify", "HEAD^{commit}"):
        return f"{head}\n".encode("ascii")
    if arguments == (
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
    ):
        return status
    if arguments == ("ls-files", "-z", "--", ".github/workflows"):
        return _tracked_workflow_bytes(committed_files)
    if arguments == (
        "ls-tree",
        "-z",
        "--name-only",
        "--full-tree",
        head,
        "--",
        ".github/workflows/",
    ):
        return _tracked_workflow_bytes(committed_files)
    if (
        len(arguments) == 6
        and arguments[:3] == ("ls-tree", "-z", "--full-tree")
        and arguments[4] == "--"
    ):
        repository_sha = arguments[3]
        relative_path = arguments[5]
        if repository_sha != head or relative_path not in committed_files:
            return b""
        raw = committed_files[relative_path]
        object_id = hashlib.sha256(raw).hexdigest()
        mode = committed_modes.get(relative_path, "100644")
        return (
            f"{mode} blob {object_id}\t{relative_path}\x00".encode("utf-8")
        )
    if len(arguments) == 3 and arguments[:2] == ("cat-file", "-s"):
        object_id = arguments[2]
        for raw in committed_files.values():
            if hashlib.sha256(raw).hexdigest() == object_id:
                return f"{len(raw)}\n".encode("ascii")
        raise AssertionError(f"unknown Git object: {object_id}")
    if len(arguments) == 3 and arguments[:2] == ("cat-file", "blob"):
        object_id = arguments[2]
        for raw in committed_files.values():
            if hashlib.sha256(raw).hexdigest() == object_id:
                return raw
        raise AssertionError(f"unknown Git object: {object_id}")
    raise AssertionError(f"unexpected Git query: {arguments!r}")


def build_inventory(
    root: Path,
    *,
    expected_sha: str = EXPECTED_SHA,
    head: str = EXPECTED_SHA,
    status: bytes = b"",
    committed_files: dict[str, bytes] | None = None,
    committed_modes: dict[str, str] | None = None,
) -> dict[str, object]:
    if committed_files is None:
        committed_files, snapshot_modes = _snapshot_workflows(root)
        if committed_modes is None:
            committed_modes = snapshot_modes

    def query(query_root: Path, *arguments: str) -> bytes:
        return _git_query(
            query_root,
            *arguments,
            head=head,
            status=status,
            committed_files=committed_files,
            committed_modes=committed_modes,
        )

    with mock.patch.object(inventory, "_run_git", side_effect=query):
        return inventory.build_inventory(root, expected_sha)


def workflow_document(
    slug: str,
    *,
    run: str = "echo installed",
    runner: object = "ubuntu-24.04-arm",
    lane_kind: str | None = None,
) -> dict[str, object]:
    workflow_outputs = {
        output: {
            "description": output,
            "value": f"${{{{ jobs.package.outputs.{output} }}}}",
        }
        for output in inventory.REQUIRED_OUTPUTS
    }
    job_outputs = {
        output: f"${{{{ steps.summary.outputs.{output} }}}}"
        for output in inventory.REQUIRED_OUTPUTS
    }
    environment = {"LANE_KIND": lane_kind} if lane_kind is not None else {}
    return {
        "name": f"Test {slug}",
        "on": {
            "workflow_dispatch": None,
            "workflow_call": {"outputs": workflow_outputs},
        },
        "jobs": {
            "package": {
                "runs-on": runner,
                "env": environment,
                "outputs": job_outputs,
                "steps": [
                    {"name": "Install package", "id": "install", "run": run},
                    {"name": "Summarize", "id": "summary", "run": "echo done"},
                ],
            }
        },
    }


def workflow_row(document: dict[str, object]) -> dict[str, object]:
    path = Path(".github/workflows/test-alpha.yml")
    return inventory._workflow_row(
        path=path,
        relative_path=path.as_posix(),
        slug="alpha",
        document=document,
        workflow_sha256="1" * 64,
    )


def write_workflow(
    root: Path,
    slug: str,
    *,
    document: object | None = None,
    suffix: str = ".yml",
) -> Path:
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    path = workflows / f"test-{slug}{suffix}"
    payload = workflow_document(slug) if document is None else document
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


class AgiWorkflowInventoryTests(unittest.TestCase):
    def test_git_queries_disable_replacements_and_sanitize_repository_environment(
        self,
    ) -> None:
        hostile = {
            variable: f"/hostile/{variable.lower()}"
            for variable in inventory.GIT_REPOSITORY_ENVIRONMENT_VARIABLES
        }
        hostile["GIT_NO_REPLACE_OBJECTS"] = "0"
        completed = subprocess.CompletedProcess(
            args=(), returncode=0, stdout=b"trusted\n", stderr=b""
        )

        with (
            mock.patch.dict(os.environ, hostile, clear=False),
            mock.patch.object(
                inventory.subprocess, "run", return_value=completed
            ) as run_mock,
        ):
            self.assertEqual(
                b"trusted\n",
                inventory._run_git(Path("/trusted/repository"), "rev-parse", "HEAD"),
            )

        command = run_mock.call_args.args[0]
        environment = run_mock.call_args.kwargs["env"]
        self.assertEqual("git", command[0])
        self.assertEqual("--no-replace-objects", command[1])
        self.assertEqual("1", environment["GIT_NO_REPLACE_OBJECTS"])
        for variable in inventory.GIT_REPOSITORY_ENVIRONMENT_VARIABLES:
            self.assertNotIn(variable, environment)

    def test_replacement_object_cannot_change_expected_commit_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            try:
                _system_git(root, "init", "--quiet")
            except (OSError, subprocess.CalledProcessError) as exc:
                self.skipTest(f"working Git executable is unavailable: {exc}")

            _system_git(root, "config", "user.name", "Inventory Test")
            _system_git(root, "config", "user.email", "inventory@example.invalid")
            original_path = write_workflow(
                root,
                "alpha",
                document=workflow_document("alpha", run="echo original"),
            )
            relative_path = original_path.relative_to(root).as_posix()
            original_bytes = original_path.read_bytes()
            _system_git(root, "add", "--", relative_path)
            _system_git(root, "commit", "--quiet", "-m", "original")
            original_sha = _system_git(root, "rev-parse", "HEAD").decode().strip()

            original_path.write_text(
                yaml.safe_dump(
                    workflow_document("alpha", run="echo replacement"),
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            replacement_bytes = original_path.read_bytes()
            _system_git(root, "add", "--", relative_path)
            _system_git(root, "commit", "--quiet", "-m", "replacement")
            replacement_sha = _system_git(root, "rev-parse", "HEAD").decode().strip()
            _system_git(root, "checkout", "--quiet", "--detach", original_sha)
            _system_git(root, "replace", original_sha, replacement_sha)

            self.assertEqual(
                replacement_bytes,
                _system_git(root, "show", f"{original_sha}:{relative_path}"),
            )
            self.assertEqual(
                original_bytes,
                inventory._read_committed_workflow_bytes(
                    root, original_sha, relative_path
                ),
            )

    def test_category_priority_is_mutually_exclusive(self) -> None:
        cases = (
            (
                "test -e /dev/kvm; xvfb-run true; docker run image; "
                "cmake .; apt-get install demo",
                "hardware/KVM",
            ),
            (
                "xvfb-run true; docker run image; cmake .; apt-get install demo",
                "desktop/manual",
            ),
            ("docker run image; cmake .; apt-get install demo", "service/container"),
            ("cmake .; apt-get install demo", "source build"),
            ("apt-get install demo", "package manager"),
            ("echo no-known-install-signal", "other"),
        )
        for run, expected in cases:
            with self.subTest(expected=expected):
                document = workflow_document("alpha", run=run)
                self.assertEqual(expected, inventory.classify_workflow(document))

    def test_job_container_and_services_require_isolation(self) -> None:
        for fields in (
            {"container": "ubuntu:22.04"},
            {"container": {"image": "ubuntu:22.04"}},
            {"services": {"db": {"image": "postgres"}}},
        ):
            with self.subTest(fields=fields):
                document = workflow_document("alpha", run="apt-get install alpha")
                job = document["jobs"]["package"]  # type: ignore[index]
                job.update(fields)
                row = workflow_row(document)
                self.assertEqual("service/container", row["category"])
                self.assertEqual("medium", row["risk_tier"])
                self.assertIn("service_or_container_isolation", row["blockers"])
                self.assertEqual("package manager", row["install_mode"])
                for run, expected in (
                    ("test -e /dev/kvm", "hardware/KVM"),
                    ("xvfb-run true", "desktop/manual"),
                ):
                    job["steps"][0]["run"] = run
                    row = workflow_row(document)
                    self.assertEqual(expected, row["category"])
                    self.assertIn("service_or_container_isolation", row["blockers"])

    def test_shell_isolation_survives_higher_priority_categories(self) -> None:
        common = {"runner_migration_required", "service_or_container_isolation"}
        for install, test, category, blockers in (
            (
                "cmake .; test -e /dev/kvm",
                "docker run --rm image",
                "hardware/KVM",
                {"specialized_hardware_or_kvm", "source_build_toolchain"},
            ),
            (
                "apt-get install alpha; systemctl start alpha",
                "xvfb-run alpha",
                "desktop/manual",
                {"desktop_or_manual_validation", "manual_review_lane"},
            ),
        ):
            with self.subTest(category=category):
                document = workflow_document("alpha", run=install)
                steps = document["jobs"]["package"]["steps"]  # type: ignore[index]
                steps.insert(1, {"id": "test5", "run": test})
                row = workflow_row(document)
                self.assertEqual(category, row["category"])
                self.assertEqual("high", row["risk_tier"])
                self.assertEqual(sorted(common | blockers), row["blockers"])

    def test_broker_start_is_distinct_from_client_or_help(self) -> None:
        document = workflow_document("alpha", run="apt-get install mosquitto")
        steps = document["jobs"]["package"]["steps"]  # type: ignore[index]
        steps.append({"id": "test2", "run": "mosquitto -h; mosquitto_pub --help"})
        self.assertEqual("package manager", inventory.classify_workflow(document))
        steps.append({"id": "test5", "run": 'mosquitto -p "$PORT" -v > broker.log &'})
        self.assertEqual("service/container", inventory.classify_workflow(document))

    def test_exclusions_precede_baseline_and_install_boundaries(self) -> None:
        for identifier, name in (
            ("test6", "Test 1 - Setup"),
            ("regression", "Test 5 - Setup"),
            ("summary", "Test 2 - Setup"),
            ("test1", "Test 6 - Setup"),
            ("test2", "Regression check"),
            ("test3", "Job summary"),
        ):
            with self.subTest(identifier=identifier, name=name):
                document = workflow_document("alpha", run="apt-get install alpha")
                job = document["jobs"]["package"]  # type: ignore[index]
                job["steps"].insert(
                    0, {"id": identifier, "name": name, "run": "docker run image"}
                )
                job["steps"].append({"name": "Test 1 - Ready", "run": "echo ready"})
                self.assertEqual("package manager", inventory.infer_install_mode(job))
                self.assertEqual(
                    "package manager", inventory.classify_workflow(document)
                )
                self.assertNotIn(
                    "service_or_container_isolation", workflow_row(document)["blockers"]
                )

    def test_declared_appimage_is_an_artifact_not_a_container(self) -> None:
        for mode, expected in (
            ("official_appimage", "binary artifact"),
            ("AppImage", "binary artifact"),
            ("container_image", "container image"),
        ):
            with self.subTest(mode=mode):
                document = workflow_document("alpha", run=f"echo install_mode={mode}")
                job = document["jobs"]["package"]  # type: ignore[index]
                self.assertEqual(expected, inventory.infer_install_mode(job))

    def test_test6_summary_and_output_wording_do_not_change_category(self) -> None:
        document = workflow_document(
            "alpha",
            run=(
                'echo "install_mode=external_artifact"\n'
                "curl --output tool.tar.gz "
                "https://example.invalid/releases/download/v1/tool.tar.gz\n"
                "tar -xf tool.tar.gz"
            ),
        )
        self.assertEqual("other", inventory.classify_workflow(document))

        outputs = document["on"]["workflow_call"]["outputs"]  # type: ignore[index]
        outputs["package_slug"]["description"] = (  # type: ignore[index]
            "package manager server source build"
        )
        job = document["jobs"]["package"]  # type: ignore[index]
        steps = job["steps"]  # type: ignore[index]
        steps.extend(  # type: ignore[union-attr]
            [
                {
                    "name": "Test 6 - package-manager server regression",
                    "id": "test6",
                    "run": "apt-get install candidate; docker run server; cmake .",
                },
                {
                    "name": "Package manager service summary",
                    "id": "summary",
                    "run": "echo server container source-build package-manager",
                },
            ]
        )
        self.assertEqual("other", inventory.classify_workflow(document))

    def test_prebuilt_artifact_with_dependency_bootstrap_is_other(self) -> None:
        document = workflow_document(
            "alpha",
            run=(
                "apt-get install curl ca-certificates\n"
                "curl --output tool.tar.gz "
                "https://example.invalid/releases/download/v1/tool.tar.gz\n"
                'echo "install_mode=external_artifact"'
            ),
        )
        self.assertEqual("binary artifact", inventory.infer_install_mode(
            document["jobs"]["package"]  # type: ignore[index]
        ))
        self.assertEqual("other", inventory.classify_workflow(document))

    def test_malformed_yaml_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            path.write_text("name: broken\non: [\n", encoding="utf-8")
            with self.assertRaisesRegex(inventory.InventoryError, "restricted YAML"):
                build_inventory(root)

    def test_duplicate_yaml_keys_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            text = path.read_text(encoding="utf-8")
            path.write_text("name: first\nname: second\n" + text, encoding="utf-8")
            with self.assertRaisesRegex(
                inventory.InventoryError, "duplicate key 'name'"
            ):
                build_inventory(root)

    def test_yaml_aliases_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            text = path.read_text(encoding="utf-8")
            path.write_text(
                "anchor: &shared value\ncopy: *shared\n" + text,
                encoding="utf-8",
            )
            with self.assertRaisesRegex(inventory.InventoryError, "aliases"):
                build_inventory(root)

    def test_unsafe_yaml_tag_is_rejected_without_execution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "executed"
            path = write_workflow(root, "alpha")
            text = path.read_text(encoding="utf-8")
            path.write_text(
                f"exploit: !!python/object/apply:os.system ['touch {marker}']\n"
                + text,
                encoding="utf-8",
            )
            with self.assertRaisesRegex(inventory.InventoryError, "restricted YAML"):
                build_inventory(root)
            self.assertFalse(marker.exists())

    def test_file_size_and_yaml_depth_are_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha")
            with mock.patch.object(inventory, "MAX_WORKFLOW_BYTES", 64):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "between 1 and 64"
                ):
                    build_inventory(root)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = workflow_document("alpha")
            cursor: dict[str, object] = document
            for _ in range(inventory.MAX_YAML_DEPTH + 2):
                child: dict[str, object] = {}
                cursor["nested"] = child
                cursor = child
            write_workflow(root, "alpha", document=document)
            with self.assertRaisesRegex(inventory.InventoryError, "nesting depth"):
                build_inventory(root)

    def test_oversized_workflow_is_rejected_before_either_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            path.write_bytes(b"x" * 65)
            with (
                mock.patch.object(inventory, "MAX_WORKFLOW_BYTES", 64),
                mock.patch.object(
                    inventory.os,
                    "read",
                    side_effect=AssertionError("oversized worktree was read"),
                ) as read_mock,
            ):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "between 1 and 64"
                ):
                    inventory._read_workflow_bytes(path)
                read_mock.assert_not_called()

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            relative_path = path.relative_to(root).as_posix()
            committed_files = {relative_path: b"x" * 65}

            def reject_blob_read(query_root: Path, *arguments: str) -> bytes:
                if arguments[:2] == ("cat-file", "blob"):
                    raise AssertionError("oversized Git blob was read")
                return _git_query(
                    query_root,
                    *arguments,
                    committed_files=committed_files,
                )

            with (
                mock.patch.object(inventory, "MAX_WORKFLOW_BYTES", 64),
                mock.patch.object(
                    inventory, "_run_git", side_effect=reject_blob_read
                ),
            ):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "between 1 and 64"
                ):
                    inventory._read_committed_workflow_bytes(
                        root, EXPECTED_SHA, relative_path
                    )

    def test_malformed_package_contract_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = workflow_document("alpha")
            workflow_call = document["on"]["workflow_call"]  # type: ignore[index]
            del workflow_call["outputs"]["tests_failed"]  # type: ignore[index]
            write_workflow(root, "alpha", document=document)
            with self.assertRaisesRegex(inventory.InventoryError, "missing outputs"):
                build_inventory(root)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = workflow_document("alpha")
            output = document["on"]["workflow_call"]["outputs"][  # type: ignore[index]
                "tests_passed"
            ]
            output["value"] = (  # type: ignore[index]
                "${{ jobs.package.outputs.tests_failed }}"
            )
            write_workflow(root, "alpha", document=document)
            with self.assertRaisesRegex(inventory.InventoryError, "same job output"):
                build_inventory(root)

    def test_duplicate_slugs_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha", suffix=".yml")
            write_workflow(root, "alpha", suffix=".yaml")
            with self.assertRaisesRegex(
                inventory.InventoryError, "duplicate package slug"
            ):
                build_inventory(root)

    def test_batch_and_orchestration_workflows_are_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha")
            workflows = root / ".github" / "workflows"
            payload = yaml.safe_dump(workflow_document("batch"), sort_keys=False)
            (workflows / "test-all-packages-batch1.yml").write_text(
                payload, encoding="utf-8"
            )
            (workflows / "test-all-packages-orchestrator.yml").write_text(
                payload, encoding="utf-8"
            )
            (workflows / "agi-alpha-validation.yml").write_text(
                payload, encoding="utf-8"
            )
            result = build_inventory(root)
            self.assertEqual(1, result["summary"]["total"])
            self.assertEqual("alpha", result["rows"][0]["slug"])

    def test_rows_and_json_are_deterministically_ordered(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "bravo", document=workflow_document("bravo"))
            write_workflow(
                root,
                "alpha",
                document=workflow_document("alpha", run="apt-get install alpha"),
            )
            first = build_inventory(root)
            second = build_inventory(root)
            self.assertEqual(
                [
                    ".github/workflows/test-alpha.yml",
                    ".github/workflows/test-bravo.yml",
                ],
                [row["path"] for row in first["rows"]],
            )
            self.assertEqual(
                inventory.canonical_json(first), inventory.canonical_json(second)
            )
            self.assertEqual(EXPECTED_SHA, first["repository_sha"])
            self.assertEqual(2, sum(first["summary"]["by_category"].values()))
            self.assertEqual(2, sum(first["summary"]["by_risk_tier"].values()))
            self.assertEqual(
                {
                    "path",
                    "slug",
                    "workflow_sha256",
                    "category",
                    "risk_tier",
                    "runner",
                    "lane_kind",
                    "install_mode",
                    "blockers",
                },
                set(first["rows"][0]),
            )

    def test_exact_workflow_and_aggregate_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            alpha = write_workflow(
                root,
                "alpha",
                document=workflow_document("alpha", run="apt-get install alpha"),
            )
            bravo = write_workflow(
                root,
                "bravo",
                document=workflow_document("bravo", run="cmake ."),
            )
            result = build_inventory(root)
            rows = {row["slug"]: row for row in result["rows"]}
            self.assertEqual(
                hashlib.sha256(alpha.read_bytes()).hexdigest(),
                rows["alpha"]["workflow_sha256"],
            )
            self.assertEqual(
                hashlib.sha256(bravo.read_bytes()).hexdigest(),
                rows["bravo"]["workflow_sha256"],
            )

            aggregate = hashlib.sha256()
            aggregate.update(b"arm-dashboard-agi-workflow-bytes-v1\x00")
            for path in (alpha, bravo):
                relative = path.relative_to(root).as_posix().encode("utf-8")
                raw = path.read_bytes()
                aggregate.update(len(relative).to_bytes(8, "big"))
                aggregate.update(relative)
                aggregate.update(len(raw).to_bytes(8, "big"))
                aggregate.update(raw)
            self.assertEqual(
                aggregate.hexdigest(), result["workflow_bytes_sha256"]
            )

    def test_repository_sha_must_match_clean_git_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha")
            with self.assertRaisesRegex(inventory.InventoryError, "does not match"):
                build_inventory(root, head="2" * 40)
            with self.assertRaisesRegex(inventory.InventoryError, "must be clean"):
                build_inventory(
                    root,
                    status=b" M .github/workflows/test-alpha.yml\x00",
                )

    def test_hidden_index_mutation_and_ignored_workflow_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            relative_path = path.relative_to(root).as_posix()
            committed_files = {relative_path: path.read_bytes()}
            path.write_text(
                yaml.safe_dump(
                    workflow_document("alpha", run="echo mutated"),
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                inventory.InventoryError, "do not match the expected Git blob"
            ):
                build_inventory(root, committed_files=committed_files)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tracked = write_workflow(root, "alpha")
            committed_files = {
                tracked.relative_to(root).as_posix(): tracked.read_bytes()
            }
            write_workflow(root, "ignored")
            with self.assertRaisesRegex(inventory.InventoryError, "not tracked"):
                build_inventory(root, committed_files=committed_files)

    def test_missing_committed_candidate_is_rejected_even_with_clean_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            alpha = write_workflow(root, "alpha")
            committed_files = {
                alpha.relative_to(root).as_posix(): alpha.read_bytes(),
                ".github/workflows/test-absent.yaml": alpha.read_bytes(),
            }
            with self.assertRaisesRegex(inventory.InventoryError, "test-absent.yaml"):
                build_inventory(root, committed_files=committed_files)

    def test_commit_tree_entry_must_be_a_regular_blob(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            relative_path = path.relative_to(root).as_posix()
            committed_files = {relative_path: path.read_bytes()}
            with self.assertRaisesRegex(inventory.InventoryError, "regular blob"):
                build_inventory(
                    root,
                    committed_files=committed_files,
                    committed_modes={relative_path: "120000"},
                )

    def test_symlink_and_file_identity_swaps_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            relative_path = path.relative_to(root).as_posix()
            committed_files = {relative_path: path.read_bytes()}
            target = root / "target.yml"
            target.write_bytes(path.read_bytes())
            path.unlink()
            path.symlink_to(target)
            with self.assertRaisesRegex(inventory.InventoryError, "regular file"):
                build_inventory(root, committed_files=committed_files)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = write_workflow(root, "alpha")
            relative_path = path.relative_to(root).as_posix()
            committed_files = {relative_path: path.read_bytes()}
            replacement = root / "replacement.yml"
            replacement.write_bytes(path.read_bytes())
            resolved_path = path.resolve()
            real_open = os.open
            swapped = False

            def swap_before_open(
                file: os.PathLike[str] | str,
                flags: int,
                *args: object,
                **kwargs: object,
            ) -> int:
                nonlocal swapped
                if Path(file).resolve() == resolved_path and not swapped:
                    os.replace(replacement, path)
                    swapped = True
                return real_open(file, flags, *args, **kwargs)  # type: ignore[arg-type]

            with mock.patch.object(
                inventory.os, "open", side_effect=swap_before_open
            ):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "changed while it was opened"
                ):
                    build_inventory(root, committed_files=committed_files)

    def test_non_git_root_and_untracked_workflow_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha")
            with mock.patch.object(
                inventory.subprocess,
                "run",
                side_effect=FileNotFoundError("git unavailable"),
            ):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "not a readable Git worktree"
                ):
                    inventory.build_inventory(root, EXPECTED_SHA)

            def omit_workflows(query_root: Path, *arguments: str) -> bytes:
                if arguments == (
                    "ls-files",
                    "-z",
                    "--",
                    ".github/workflows",
                ):
                    return b""
                return _git_query(query_root, *arguments)

            with mock.patch.object(
                inventory, "_run_git", side_effect=omit_workflows
            ):
                with self.assertRaisesRegex(inventory.InventoryError, "not tracked"):
                    inventory.build_inventory(root, EXPECTED_SHA)

    def test_repository_root_must_be_worktree_top_level(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            nested = root / "nested"
            nested.mkdir()

            def parent_is_top_level(
                _query_root: Path, *arguments: str
            ) -> bytes:
                if arguments == ("rev-parse", "--show-toplevel"):
                    return f"{root.resolve()}\n".encode("utf-8")
                raise AssertionError(f"unexpected Git query: {arguments!r}")

            with mock.patch.object(
                inventory, "_run_git", side_effect=parent_is_top_level
            ):
                with self.assertRaisesRegex(
                    inventory.InventoryError, "worktree top level"
                ):
                    inventory.build_inventory(nested, EXPECTED_SHA)

    def test_expected_repository_sha_is_required_and_full(self) -> None:
        with self.assertRaises(SystemExit):
            inventory._build_parser().parse_args(["--repo-root", "."])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(root, "alpha")
            with self.assertRaisesRegex(
                inventory.InventoryError, "40 lowercase hex"
            ):
                build_inventory(root, expected_sha="ABC")

    def test_declared_lane_and_install_mode_are_normalized(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            document = workflow_document(
                "alpha",
                lane_kind="github release / source-build-or-tarball",
                run=(
                    'echo "install_mode=external_artifact"\n'
                    'echo "install_mode=github_source"'
                ),
            )
            write_workflow(root, "alpha", document=document)
            row = build_inventory(root)["rows"][0]
            self.assertEqual(
                "github release / source-build-or-tarball", row["lane_kind"]
            )
            self.assertEqual("source build", row["install_mode"])

    def test_only_exact_approved_agi_lane_omits_runner_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            write_workflow(
                root,
                "hosted",
                document=workflow_document(
                    "hosted",
                    runner="ubuntu-24.04-arm",
                    run="apt-get install hosted",
                ),
            )
            write_workflow(
                root,
                "agi",
                document=workflow_document(
                    "agi",
                    runner=inventory.APPROVED_AGI_LANE,
                    run="apt-get install agi",
                ),
            )
            rows = {
                row["slug"]: row for row in build_inventory(root)["rows"]
            }
            self.assertIn("runner_migration_required", rows["hosted"]["blockers"])
            self.assertNotIn(
                "runner_migration_required", rows["agi"]["blockers"]
            )

    def test_review_waves_preserve_blockers_and_group_by_batch_and_category(self):
        rows = [
            {"batch": 1 + i // 45, "category": "source build", "job": f"test-{i:03}",
             "blockers": ["runner_migration_required"]}
            for i in range(966)
        ]
        rows[3]["category"] = "hardware/KVM"
        result = inventory._review_waves({"repository_sha": EXPECTED_SHA, "rows": rows[::-1]})
        self.assertIs(result["execution_enabled"], False)
        self.assertIs(result["publishable"], False)
        self.assertEqual(result["repository_sha"], EXPECTED_SHA)
        waves = result["waves"]
        self.assertEqual(waves[0], [rows[3]])
        self.assertEqual(waves[1], [*rows[:3], *rows[4:6]])
        self.assertCountEqual([r for wave in waves for r in wave], rows)
        for wave in waves:
            self.assertTrue(1 <= len(wave) <= 5)
            self.assertEqual(len({(r["batch"], r["category"]) for r in wave}), 1)

    def test_batch_review_preserves_blockers_and_rejects_inconsistent_batches(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch(
            "orchestration_contract.BATCH_COUNT", 2
        ), mock.patch.object(inventory, "_run_git", side_effect=_git_query):
            root = Path(directory).resolve()
            workflows = write_workflow(root, "gzip").parent
            write_workflow(root, "pigz")

            def batch(number, slug, *, job=None, needs=None, extra=""):
                job = job or f"test-{slug}"
                needs = f"[{job}]" if needs is None else needs
                (workflows / f"test-all-packages-batch{number}.yml").write_text(
                    f"jobs:\n  {job}:\n"
                    f"    uses: ./.github/workflows/test-{slug}.yml\n"
                    f"  summary:\n    needs: {needs}\n{extra}",
                    encoding="utf-8",
                )

            batch(1, "pigz")
            batch(2, "gzip")
            original = inventory.build_inventory(root, EXPECTED_SHA)
            review = inventory.build_batch_review(root, original)
            self.assertIs(review["execution_enabled"], False)
            self.assertIs(review["publishable"], False)
            self.assertEqual(review["rows"][0], {
                **original["rows"][0], "batch": 2, "job": "test-gzip"
            })
            self.assertNotIn("batch", original["rows"][0])
            for needs in ("[]", "[test-pigz]", "[test-gzip, test-gzip]", "test-gzip"):
                with self.subTest(needs=needs):
                    batch(2, "gzip", needs=needs)
                    with self.assertRaisesRegex(inventory.InventoryError, "needs"):
                        inventory.build_batch_review(root, original)
            batch(2, "gzip", extra=(
                "  test-again:\n    uses: ./.github/workflows/test-pigz.yml\n"
            ))
            with self.assertRaises(inventory.InventoryError):
                inventory.build_batch_review(root, original)
            batch(2, "gzip", job="test-pigz")
            with self.assertRaisesRegex(inventory.InventoryError, "duplicate job"):
                inventory.build_batch_review(root, original)
            batch(2, "pigz", job="test-again")
            with self.assertRaisesRegex(inventory.InventoryError, "multiple batches"):
                inventory.build_batch_review(root, original)
            batch(2, "missing")
            with self.assertRaisesRegex(inventory.InventoryError, "coverage mismatch"):
                inventory.build_batch_review(root, original)
            batch(3, "gzip")
            with self.assertRaisesRegex(inventory.InventoryError, "unexpected batch"):
                inventory.build_batch_review(root, original)

    def test_batch_review_parses_only_the_verified_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory, mock.patch(
            "orchestration_contract.BATCH_COUNT", 1
        ), mock.patch.object(inventory, "_run_git", side_effect=_git_query):
            root = Path(directory).resolve()
            workflows = write_workflow(root, "gzip").parent
            batch = workflows / "test-all-packages-batch1.yml"
            batch.write_text(
                "jobs:\n  test-gzip:\n    uses: ./.github/workflows/test-gzip.yml\n"
                "  summary:\n    needs: [test-gzip]\n",
                encoding="utf-8",
            )
            original = inventory.build_inventory(root, EXPECTED_SHA)
            with mock.patch.object(Path, "read_text", side_effect=AssertionError("reopen")):
                review = inventory.build_batch_review(root, original)
            self.assertEqual("test-gzip", review["rows"][0]["job"])
            with mock.patch.object(inventory, "_read_workflow_bytes", return_value=b"changed"):
                with self.assertRaisesRegex(inventory.InventoryError, "differs from its Git blob"):
                    inventory.build_batch_review(root, original)

    def test_snapshot_has_exact_authoritative_package_total(self) -> None:
        result = build_inventory(REPOSITORY_ROOT)
        rows = {row["slug"]: row for row in result["rows"]}
        for slug in ("openshell", "rabbitmq", "librepcb"):
            with self.subTest(slug=slug):
                self.assertEqual("high", rows[slug]["risk_tier"])
                self.assertIn("service_or_container_isolation", rows[slug]["blockers"])
        for slug in ("smcpp", "submarine"):
            with self.subTest(slug=slug):
                self.assertEqual("service/container", rows[slug]["category"])
                self.assertIn("service_or_container_isolation", rows[slug]["blockers"])
                self.assertIn("source_build_toolchain", rows[slug]["blockers"])
        self.assertEqual(966, result["summary"]["total"])
        self.assertEqual(966, len(result["rows"]))
        self.assertEqual(
            966, sum(result["summary"]["by_category"].values())
        )
        self.assertEqual(
            966, sum(result["summary"]["by_risk_tier"].values())
        )
        self.assertEqual(966, result["summary"]["with_blockers"])
        self.assertEqual(0, result["summary"]["without_blockers"])
        self.assertEqual(
            {
                "hardware/KVM": 117,
                "desktop/manual": 17,
                "service/container": 215,
                "source build": 167,
                "package manager": 268,
                "other": 182,
            },
            result["summary"]["by_category"],
        )
        self.assertEqual(
            {"high": 134, "medium": 382, "low": 268, "review": 182},
            result["summary"]["by_risk_tier"],
        )
        self.assertEqual(
            {
                "binary artifact": 231,
                "container image": 59,
                "other": 31,
                "package manager": 334,
                "source build": 311,
            },
            result["summary"]["by_install_mode"],
        )


if __name__ == "__main__":
    unittest.main()
