from __future__ import annotations

import ast
import copy
import hashlib
import re
import unittest
from pathlib import Path
from typing import Any

import yaml


ROOT = Path(__file__).resolve().parents[3]
DISPATCH_PATH = ROOT / ".github/workflows/agi-cohort-dispatch.yml"
HOSTED_PATH = ROOT / ".github/workflows/test-libkrun.yml"
AGI_PATH = ROOT / ".github/workflows/agi-libkrun-validation.yml"
LEGACY_AGI_PILOT_PATH = ROOT / ".github/workflows/agi-libkrun-pilot.yml"
CHECKOUT_SHA = "d23441a48e516b6c34aea4fa41551a30e30af803"
UPLOAD_ARTIFACT_SHA = "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a"
UPSTREAM = "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"
RUNNER_NAME_RE = re.compile(r"agi-libkrun-v1-[0-9a-f]{48}")
RUNNER_LABEL_RE = re.compile(
    r"agi-libkrun-[0-9a-f]{40}-r[1-9][0-9]*-a[1-9][0-9]*"
)
RESULT_KEYS = {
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


class WorkflowContractError(ValueError):
    pass


def derive_runner_name(repository: str, sha: str, run_id: str, attempt: str) -> str:
    material = (
        b"arm-dashboard-agi-runner-name-v1\0"
        + repository.encode("ascii")
        + b"\0"
        + sha.encode("ascii")
        + b"\0"
        + run_id.encode("ascii")
        + b"\0"
        + attempt.encode("ascii")
    )
    return "agi-libkrun-v1-" + hashlib.sha256(material).hexdigest()[:48]


class _StringKeyLoader(yaml.SafeLoader):
    pass


_StringKeyLoader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern)
        for tag, pattern in resolvers
        if tag != "tag:yaml.org,2002:bool"
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_StringKeyLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$", re.ASCII),
    list("tTfF"),
)


def load_workflow(path: Path) -> dict[str, Any]:
    payload = yaml.load(path.read_text(encoding="utf-8"), Loader=_StringKeyLoader)
    if not isinstance(payload, dict):
        raise WorkflowContractError(f"{path.name} must contain one mapping")
    return payload


def step_by_name(workflow: dict[str, Any], job: str, name: str) -> dict[str, Any]:
    for step in workflow["jobs"][job].get("steps", []):
        if step.get("name") == name:
            return step
    raise WorkflowContractError(f"missing {job!r} step {name!r}")


def assert_pinned_actions(workflow: dict[str, Any]) -> None:
    for job_name, job in workflow.get("jobs", {}).items():
        uses_values = []
        if "uses" in job:
            uses_values.append(job["uses"])
        uses_values.extend(
            step["uses"] for step in job.get("steps", []) if "uses" in step
        )
        for uses in uses_values:
            if uses.startswith("./"):
                continue
            if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}", uses) is None:
                raise WorkflowContractError(
                    f"{job_name} contains a floating external action: {uses}"
                )


def validate_lane_result_contract(
    workflow: dict[str, Any], expected_job_name: str
) -> None:
    call = workflow.get("on", {}).get("workflow_call", {})
    inputs = call.get("inputs", {})
    for name in ("reviewed_commit_sha", "workflow_digest", "test_scope_digest"):
        if name not in inputs:
            raise WorkflowContractError(f"{expected_job_name} lacks {name} input")

    outputs = call.get("outputs", {})
    required_outputs = {
        "repository_sha",
        "workflow_digest",
        "test_scope_digest",
        "test_statuses",
        "job_name",
        "timestamp",
        "started_at",
        "completed_at",
        "run_id",
        "run_attempt",
        "raw_result_json",
        "raw_result_sha256",
    }
    missing_outputs = required_outputs - set(outputs)
    if missing_outputs:
        raise WorkflowContractError(
            f"{expected_job_name} output shape is incomplete: {sorted(missing_outputs)}"
        )

    job = workflow.get("jobs", {}).get("test-libkrun", {})
    if job.get("name") != expected_job_name:
        raise WorkflowContractError(f"{expected_job_name} has a swapped job identity")
    job_outputs = job.get("outputs", {})
    expected_job_outputs = {
        "job_name": expected_job_name,
        "test_statuses": "${{ steps.result.outputs.test_statuses }}",
        "timestamp": "${{ steps.result.outputs.completed_at }}",
        "started_at": "${{ steps.metadata.outputs.started_at }}",
        "completed_at": "${{ steps.result.outputs.completed_at }}",
        "run_id": "${{ github.run_id }}",
        "run_attempt": "${{ github.run_attempt }}",
        "raw_result_json": "${{ steps.result.outputs.raw_result_json }}",
        "raw_result_sha256": "${{ steps.result.outputs.raw_result_sha256 }}",
        "workflow_digest": "${{ steps.trust.outputs.workflow_digest }}",
        "test_scope_digest": "${{ steps.trust.outputs.test_scope_digest }}",
    }
    for name, expected in expected_job_outputs.items():
        if job_outputs.get(name) != expected:
            raise WorkflowContractError(
                f"{expected_job_name} has an untrusted {name} output"
            )

    metadata = step_by_name(workflow, "test-libkrun", "Set test metadata")
    metadata_run = metadata.get("run", "")
    if "started_at=$(date -u" not in metadata_run or "timestamp=$(date -u" in metadata_run:
        raise WorkflowContractError(
            f"{expected_job_name} presents initial metadata as completion"
        )

    steps = job.get("steps", [])
    step_names = [step.get("name") for step in steps]
    result = step_by_name(workflow, "test-libkrun", "Emit canonical raw lane result")
    if step_names.index("Emit canonical raw lane result") <= \
            step_names.index("Create test summary"):
        raise WorkflowContractError(
            f"{expected_job_name} captures completion before summary work finishes"
        )
    if result.get("if") != "always()" or result.get("id") != "result":
        raise WorkflowContractError(
            f"{expected_job_name} raw result is not a fail-closed final step"
        )
    result_env = result.get("env", {})
    for ordinal in range(1, 7):
        expected = f"${{{{ steps.test{ordinal}.outputs.status }}}}"
        if result_env.get(f"TEST{ordinal}_STATUS") != expected:
            raise WorkflowContractError(
                f"{expected_job_name} Test {ordinal} status is missing or forged"
            )

    result_run = result.get("run", "")
    required_result_fragments = (
        "completed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)",
        '"schema": "arm-dashboard-package-comparison-result"',
        '"version": 1',
        "comparator.validate_ubuntu_input(wrapper)",
        '"timestamp": completed_at',
        f'"job_name": "{expected_job_name}"',
        'required("WORKFLOW_DIGEST")',
        'required("TEST_SCOPE_DIGEST")',
        "test_statuses={canonical_statuses}",
        "raw_result_json={canonical}",
        "raw_result_sha256=",
    )
    if any(fragment not in result_run for fragment in required_result_fragments):
        raise WorkflowContractError(
            f"{expected_job_name} canonical raw result contract is incomplete"
        )
    for key in RESULT_KEYS:
        if f'"{key}"' not in result_run:
            raise WorkflowContractError(
                f"{expected_job_name} raw result omits required field {key}"
            )


def validate_dispatch(workflow: dict[str, Any], raw: str) -> None:
    triggers = workflow.get("on")
    if not isinstance(triggers, dict) or set(triggers) != {"workflow_dispatch"}:
        raise WorkflowContractError("dispatch must expose only workflow_dispatch")
    inputs = triggers["workflow_dispatch"].get("inputs", {})
    if set(inputs) != {"reviewed_commit_sha"}:
        raise WorkflowContractError("dispatch accepts only the reviewed SHA")
    if inputs["reviewed_commit_sha"].get("required") is not True:
        raise WorkflowContractError("reviewed SHA must be required")

    if workflow.get("permissions") != {"contents": "read"}:
        raise WorkflowContractError("dispatch permissions must be contents:read")
    concurrency = workflow.get("concurrency", {})
    if concurrency.get("group") != "agi-cohort-canary-001":
        raise WorkflowContractError("dispatch concurrency must be one static cohort")
    if concurrency.get("cancel-in-progress") is not False:
        raise WorkflowContractError("dispatch must never replace an active cohort")
    if "${{ secrets." in raw or re.search(r"\b(?:contents|actions|id-token):\s*write\b", raw):
        raise WorkflowContractError("dispatch must not receive secrets or write access")
    if "agi-cpu-shared" in raw:
        raise WorkflowContractError("persistent AGI labels are forbidden")

    plan = workflow.get("jobs", {}).get("plan", {})
    if plan.get("runs-on") != "ubuntu-24.04-arm":
        raise WorkflowContractError("planning must run on hosted Arm64")
    guard = step_by_name(
        workflow, "plan", "Reject non-upstream, non-main or noncanonical requests"
    ).get("run", "")
    required_guards = (
        'test "$GITHUB_EVENT_NAME" = workflow_dispatch',
        'test "$GITHUB_REPOSITORY" =',
        UPSTREAM,
        'test "$GITHUB_REF" = refs/heads/main',
        '[[ "$REVIEWED_COMMIT_SHA" =~ ^[0-9a-f]{40}$ ]]',
        'test "$REVIEWED_COMMIT_SHA" = "$GITHUB_SHA"',
    )
    if any(fragment not in guard for fragment in required_guards):
        raise WorkflowContractError("upstream main and full-SHA guards are incomplete")

    dispatcher_checkout = step_by_name(
        workflow, "plan", "Check out trusted dispatcher at the triggering main commit"
    )
    reviewed_checkout = step_by_name(
        workflow, "plan", "Check out the exact reviewed commit without credentials"
    )
    expected_checkout = f"actions/checkout@{CHECKOUT_SHA}"
    for checkout in (dispatcher_checkout, reviewed_checkout):
        if checkout.get("uses") != expected_checkout:
            raise WorkflowContractError("checkout must use the pinned Node24 action")
        if checkout.get("with", {}).get("persist-credentials") is not False:
            raise WorkflowContractError("checkout credentials must not persist")
    if dispatcher_checkout.get("with", {}).get("ref") != "${{ github.sha }}":
        raise WorkflowContractError("dispatcher checkout must bind github.sha")
    reviewed_with = reviewed_checkout.get("with", {})
    if reviewed_with.get("repository") != UPSTREAM:
        raise WorkflowContractError("reviewed checkout must name the upstream repository")
    if reviewed_with.get("ref") != "${{ inputs.reviewed_commit_sha }}":
        raise WorkflowContractError("reviewed checkout must bind the exact input SHA")
    reachability = step_by_name(
        workflow, "plan", "Prove the reviewed commit is reachable from upstream main"
    ).get("run", "")
    if "merge-base --is-ancestor" not in reachability or "refs/remotes/origin/main" not in reachability:
        raise WorkflowContractError("reviewed SHA must be proven reachable from main")
    planner = step_by_name(
        workflow, "plan", "Build the canonical trusted dispatch plan"
    ).get("run", "")
    if "agi_dispatch_plan.py" not in planner or \
            "--manifest dispatcher/.github/runner/agi/cohorts/canary-001.yml" not in planner:
        raise WorkflowContractError("dispatch must use the trusted static planner and cohort")
    for fragment in (
        'sha256sum "$RUNNER_TEMP/agi-dispatch-plan.json"',
        "[[ \"$plan_digest\" =~ ^[0-9a-f]{64}$ ]]",
        "agi-dispatch-plan.json.sha256",
    ):
        if fragment not in planner:
            raise WorkflowContractError("dispatch plan lacks its canonical checksum sidecar")
    provenance = step_by_name(
        workflow, "plan", "Prove local reusable workflow provenance"
    ).get("run", "")
    required_comparisons = (
        "dispatcher/.github/workflows/agi-libkrun-validation.yml \\",
        "reviewed/.github/workflows/agi-libkrun-validation.yml",
        "dispatcher/.github/workflows/test-libkrun.yml \\",
        "reviewed/.github/workflows/test-libkrun.yml",
    )
    if provenance.count("cmp --silent") != 2 or any(
        fragment not in provenance for fragment in required_comparisons
    ):
        raise WorkflowContractError(
            "both executed reusable workflows must match the reviewed bytes"
        )
    required_digest_binding = (
        'dispatch = plan["dispatch"]',
        '"ubuntu_workflow": ".github/workflows/test-libkrun.yml"',
        '"agi_workflow": ".github/workflows/agi-libkrun-validation.yml"',
        'if set(planned) != {"path", "sha256"}',
        "hashlib.sha256(",
        'planned["sha256"] != dispatcher_digest',
        "dispatch plan lane schema is not closed",
    )
    if any(fragment not in provenance for fragment in required_digest_binding):
        raise WorkflowContractError(
            "planned workflow digest must bind the dispatcher workflow bytes"
        )
    dispatch_set = re.search(
        r"if set\(dispatch\) != \{(?P<body>.*?)\}:\n",
        provenance,
        flags=re.DOTALL,
    )
    if dispatch_set is None:
        raise WorkflowContractError("dispatch plan lane schema check is missing")
    dispatch_keys = ast.literal_eval("{" + dispatch_set.group("body") + "}")
    expected_dispatch_keys = {
        "sequence",
        "package_slug",
        "adapter",
        "ubuntu_workflow",
        "agi_workflow",
        "test_scope",
        "test_scope_sha256",
        "timeout_minutes",
    }
    if dispatch_keys != expected_dispatch_keys:
        raise WorkflowContractError("dispatch plan lane records are missing or extra")
    lane_map = re.search(
        r"expected = (?P<body>\{.*?\})\n\s*for lane",
        provenance,
        flags=re.DOTALL,
    )
    if lane_map is None:
        raise WorkflowContractError("dispatch plan lane-path map is missing")
    expected_lane_map = {
        "ubuntu_workflow": ".github/workflows/test-libkrun.yml",
        "agi_workflow": ".github/workflows/agi-libkrun-validation.yml",
    }
    if ast.literal_eval(lane_map.group("body")) != expected_lane_map:
        raise WorkflowContractError("dispatch plan lane records are swapped")
    if 'plan["dispatch"]["workflow"]' in provenance:
        raise WorkflowContractError("legacy ambiguous workflow record is forbidden")
    export = step_by_name(
        workflow, "plan", "Export validated canonical operator outputs"
    ).get("run", "")
    required_planned_exports = (
        'dispatch["ubuntu_workflow"]["sha256"]',
        'dispatch["agi_workflow"]["sha256"]',
        'dispatch["test_scope_sha256"]',
        '"runner_group": "ecosystem-dashboard-agi"',
        'b"arm-dashboard-agi-runner-name-v1\\0"',
        '"runner_name": runner_name',
        '"runner_name": r"agi-libkrun-v1-[0-9a-f]{48}"',
        'len(values["runner_name"]) > 64',
        'run_id = os.environ["GITHUB_RUN_ID"]',
        'run_attempt = os.environ["GITHUB_RUN_ATTEMPT"]',
        'r"agi-libkrun-[0-9a-f]{40}-r[1-9][0-9]*-a[1-9][0-9]*"',
        "dispatch plan lane schema changed after provenance",
    )
    if any(fragment not in export for fragment in required_planned_exports):
        raise WorkflowContractError("lane digests must be exported from the closed plan")
    plan_steps = [step.get("name") for step in plan.get("steps", [])]
    if plan_steps.index("Prove local reusable workflow provenance") > \
            plan_steps.index("Export validated canonical operator outputs"):
        raise WorkflowContractError("workflow provenance must be proven before export")
    plan_outputs = plan.get("outputs", {})
    for name in (
        "reviewed_commit_sha",
        "runner_group",
        "runner_name",
        "runner_label",
        "ubuntu_workflow_sha256",
        "agi_workflow_sha256",
        "test_scope_sha256",
        "manifest_digest",
        "cohort_id",
        "plan_digest",
        "expected_os_delta_reason",
    ):
        if name not in plan_outputs:
            raise WorkflowContractError(f"dispatch plan omits {name}")

    plan_upload = step_by_name(
        workflow, "plan", "Upload canonical operator dispatch plan"
    )
    if plan_upload.get("uses") != f"actions/upload-artifact@{UPLOAD_ARTIFACT_SHA}":
        raise WorkflowContractError("operator plan upload action is not pinned")
    plan_upload_with = plan_upload.get("with", {})
    expected_plan_upload = {
        "name": "agi-dispatch-plan-${{ github.run_id }}-${{ github.run_attempt }}",
        "if-no-files-found": "error",
        "retention-days": 1,
        "overwrite": False,
        "include-hidden-files": False,
    }
    for name, expected in expected_plan_upload.items():
        if plan_upload_with.get(name) != expected:
            raise WorkflowContractError(
                f"operator plan artifact has unsafe {name} configuration"
            )
    plan_upload_paths = {
        line.strip()
        for line in str(plan_upload_with.get("path", "")).splitlines()
        if line.strip()
    }
    if plan_upload_paths != {
        "${{ runner.temp }}/agi-dispatch-plan.json",
        "${{ runner.temp }}/agi-dispatch-plan.json.sha256",
    }:
        raise WorkflowContractError("operator plan artifact path is not closed")

    ubuntu = workflow["jobs"].get("ubuntu-reference", {})
    agi = workflow["jobs"].get("agi-validation", {})
    if ubuntu.get("uses") != "./.github/workflows/test-libkrun.yml":
        raise WorkflowContractError("Ubuntu lane must use the static local adapter")
    if agi.get("uses") != "./.github/workflows/agi-libkrun-validation.yml":
        raise WorkflowContractError("AGI lane must use the static local adapter")
    expected_sha = "${{ needs.plan.outputs.reviewed_commit_sha }}"
    if ubuntu.get("with", {}).get("reviewed_commit_sha") != expected_sha:
        raise WorkflowContractError("Ubuntu lane does not use the planned SHA")
    if agi.get("with", {}).get("reviewed_commit_sha") != expected_sha:
        raise WorkflowContractError("AGI lane does not use the planned SHA")
    if ubuntu.get("with", {}).get("workflow_digest") != \
            "${{ needs.plan.outputs.ubuntu_workflow_sha256 }}":
        raise WorkflowContractError("Ubuntu lane uses the wrong workflow digest")
    if agi.get("with", {}).get("workflow_digest") != \
            "${{ needs.plan.outputs.agi_workflow_sha256 }}":
        raise WorkflowContractError("AGI lane uses the wrong workflow digest")
    expected_scope = "${{ needs.plan.outputs.test_scope_sha256 }}"
    if ubuntu.get("with", {}).get("test_scope_digest") != expected_scope or \
            agi.get("with", {}).get("test_scope_digest") != expected_scope:
        raise WorkflowContractError("Ubuntu and AGI do not share one test-scope digest")
    if {"runner_name", "runner_label"} & set(agi.get("with", {})):
        raise WorkflowContractError("callers must not select the AGI runner identity")
    if set(agi.get("needs", [])) != {"plan", "ubuntu-reference"}:
        raise WorkflowContractError("AGI must queue only after planning and Ubuntu")
    for binding in (
        "manifest_digest",
        "plan_digest",
        "cohort_id",
        "expected_os_delta_reason",
    ):
        if agi.get("with", {}).get(binding) != f"${{{{ needs.plan.outputs.{binding} }}}}":
            raise WorkflowContractError(f"AGI is missing trusted {binding}")
    verify = step_by_name(
        workflow, "verify-bindings",
        "Verify lane identities, digests and canonical raw results",
    )
    verify_run = verify.get("run", "")
    if verify.get("id") != "bundle":
        raise WorkflowContractError("comparison-input bundle digest is not exposed")
    verify_env = verify.get("env", {})
    required_output_bindings = {
        "AGI_RAW_RESULT": "${{ needs.agi-validation.outputs.raw_result_json }}",
        "AGI_COHORT_ID": "${{ needs.agi-validation.outputs.cohort_id }}",
        "AGI_MANIFEST_DIGEST": "${{ needs.agi-validation.outputs.manifest_digest }}",
        "AGI_PLAN_DIGEST": "${{ needs.agi-validation.outputs.plan_digest }}",
        "AGI_RUN_ID": "${{ needs.agi-validation.outputs.run_id }}",
        "AGI_RUN_ATTEMPT": "${{ needs.agi-validation.outputs.run_attempt }}",
        "AGI_RUNNER_NAME": "${{ needs.agi-validation.outputs.runner_name }}",
        "AGI_RUNNER_LABEL": "${{ needs.agi-validation.outputs.runner_label }}",
        "AGI_RAW_RESULT_SHA256": (
            "${{ needs.agi-validation.outputs.raw_result_sha256 }}"
        ),
        "UBUNTU_RAW_RESULT": "${{ needs.ubuntu-reference.outputs.raw_result_json }}",
        "UBUNTU_RUN_ID": "${{ needs.ubuntu-reference.outputs.run_id }}",
        "UBUNTU_RUN_ATTEMPT": "${{ needs.ubuntu-reference.outputs.run_attempt }}",
        "UBUNTU_RAW_RESULT_SHA256": (
            "${{ needs.ubuntu-reference.outputs.raw_result_sha256 }}"
        ),
        "PLANNED_RUNNER_GROUP": "${{ needs.plan.outputs.runner_group }}",
        "PLANNED_RUNNER_NAME": "${{ needs.plan.outputs.runner_name }}",
        "AGI_EXPECTED_OS_DELTA_REASON": (
            "${{ needs.agi-validation.outputs.expected_os_delta_reason }}"
        ),
        "PLANNED_EXPECTED_OS_DELTA_REASON": (
            "${{ needs.plan.outputs.expected_os_delta_reason }}"
        ),
    }
    for name, expected in required_output_bindings.items():
        if verify_env.get(name) != expected:
            raise WorkflowContractError(
                f"dispatcher lacks trusted output binding {name}"
            )
    required_verifications = (
        'test "$UBUNTU_JOB_NAME" = ubuntu-libkrun',
        'test "$AGI_JOB_NAME" = agi-libkrun',
        'test "$UBUNTU_WORKFLOW_DIGEST" = "$PLANNED_UBUNTU_WORKFLOW_DIGEST"',
        'test "$AGI_WORKFLOW_DIGEST" = "$PLANNED_AGI_WORKFLOW_DIGEST"',
        'test "$UBUNTU_TEST_SCOPE_DIGEST" = "$PLANNED_TEST_SCOPE_DIGEST"',
        'test "$AGI_TEST_SCOPE_DIGEST" = "$PLANNED_TEST_SCOPE_DIGEST"',
        'test "$AGI_COHORT_ID" = "$PLANNED_COHORT_ID"',
        'test "$AGI_MANIFEST_DIGEST" = "$PLANNED_MANIFEST_DIGEST"',
        'test "$AGI_PLAN_DIGEST" = "$PLANNED_PLAN_DIGEST"',
        'test "$AGI_RUN_ID" = "$GITHUB_RUN_ID"',
        'test "$AGI_RUN_ATTEMPT" = "$GITHUB_RUN_ATTEMPT"',
        'test "$AGI_RUNNER_NAME" = "$PLANNED_RUNNER_NAME"',
        'test "$AGI_RUNNER_LABEL" = "$PLANNED_RUNNER_LABEL"',
        'test "$UBUNTU_RUN_ID" = "$GITHUB_RUN_ID"',
        'test "$UBUNTU_RUN_ATTEMPT" = "$GITHUB_RUN_ATTEMPT"',
        "def reject_duplicate_keys(pairs):",
        "object_pairs_hook=reject_duplicate_keys",
        "raw != canonical_raw",
        '(raw + "\\n").encode("ascii")',
        'observed_raw_digest != os.environ[f"{lane}_RAW_RESULT_SHA256"]',
        'result["run_id"] != os.environ[f"{lane}_RUN_ID"]',
        'result["run_attempt"] != os.environ[f"{lane}_RUN_ATTEMPT"]',
        'result["run_id"] != os.environ["GITHUB_RUN_ID"]',
        "statuses != expected_statuses",
        'set(host_wrapper) != {"schema", "version", "facts"}',
        'facts["runner"] != {',
        '"name": expected_runner_name',
        '"label": expected_runner_label',
        'facts["started_at"] != os.environ["AGI_STARTED_AT"]',
        'agi_result["timestamp"] != facts["completed_at"]',
        'observed_host_digest != os.environ["AGI_HOST_FACTS_SHA256"]',
    )
    if any(fragment not in verify_run for fragment in required_verifications):
        raise WorkflowContractError("dispatcher lane-result verification is incomplete")
    required_bundle_fragments = (
        '"schema": "arm-dashboard-agi-comparison-input-bundle"',
        '"publishable": False',
        '"id": os.environ["GITHUB_RUN_ID"]',
        '"attempt": os.environ["GITHUB_RUN_ATTEMPT"]',
        '"ubuntu_raw_result": lane_results["ubuntu"]',
        '"agi_raw_result": lane_results["agi"]',
        '"agi_host_facts": host_wrapper',
        '"ubuntu_workflow_sha256"',
        '"agi_workflow_sha256"',
        '"test_scope_sha256"',
        '"manifest_sha256"',
        '"plan_sha256"',
        '"runner_group": os.environ["PLANNED_RUNNER_GROUP"]',
        '"runner_name": os.environ["PLANNED_RUNNER_NAME"]',
        '"runner_label": os.environ["PLANNED_RUNNER_LABEL"]',
        '"evidence_window"',
        "comparison-input bundle schema is not closed",
        "bundle_digest = hashlib.sha256(bundle_bytes).hexdigest()",
        "bundle_sha256={bundle_digest}",
    )
    if any(fragment not in verify_run for fragment in required_bundle_fragments):
        raise WorkflowContractError("canonical comparison-input bundle is incomplete")

    upload = step_by_name(
        workflow, "verify-bindings", "Upload canonical comparison-input bundle"
    )
    if upload.get("uses") != f"actions/upload-artifact@{UPLOAD_ARTIFACT_SHA}":
        raise WorkflowContractError("comparison-input upload action is not pinned")
    upload_with = upload.get("with", {})
    expected_upload = {
        "name": "agi-comparison-input-${{ github.run_id }}-${{ github.run_attempt }}",
        "if-no-files-found": "error",
        "retention-days": 7,
        "overwrite": False,
        "include-hidden-files": False,
    }
    for name, expected in expected_upload.items():
        if upload_with.get(name) != expected:
            raise WorkflowContractError(
                f"comparison-input artifact has unsafe {name} configuration"
            )
    upload_paths = {
        line.strip() for line in str(upload_with.get("path", "")).splitlines()
        if line.strip()
    }
    if upload_paths != {
        "${{ runner.temp }}/agi-comparison-input-bundle.json",
        "${{ runner.temp }}/agi-comparison-input-bundle.json.sha256",
    }:
        raise WorkflowContractError("comparison-input artifact path is not closed")
    assert_pinned_actions(workflow)


def validate_hosted(workflow: dict[str, Any], raw: str) -> None:
    if workflow.get("permissions") != {"contents": "read"}:
        raise WorkflowContractError("hosted workflow permissions changed")
    call_inputs = workflow.get("on", {}).get("workflow_call", {}).get("inputs", {})
    for name in ("reviewed_commit_sha", "workflow_digest", "test_scope_digest"):
        if name not in call_inputs:
            raise WorkflowContractError(f"hosted lane lacks {name} input")
    checkout = step_by_name(workflow, "test-libkrun", "Checkout exact repository commit")
    if checkout.get("uses") != f"actions/checkout@{CHECKOUT_SHA}":
        raise WorkflowContractError("hosted lane checkout is not pinned to Node24")
    if checkout.get("with", {}).get("ref") != "${{ inputs.reviewed_commit_sha || github.sha }}":
        raise WorkflowContractError("hosted lane checkout is not exact-SHA bound")
    verifier = step_by_name(
        workflow, "test-libkrun", "Verify exact repository commit"
    ).get("run", "")
    if "actual_sha" not in verifier or "EXPECTED_REPOSITORY_SHA" not in verifier:
        raise WorkflowContractError("hosted lane does not verify checked-out SHA")
    if "actual_workflow_digest" not in verifier or \
            'test "$actual_workflow_digest" = "$EXPECTED_WORKFLOW_DIGEST"' not in verifier:
        raise WorkflowContractError("hosted lane does not bind its workflow digest")
    if "actual_test_scope_digest" not in verifier or \
            'test "$actual_test_scope_digest" = "$EXPECTED_TEST_SCOPE_DIGEST"' not in verifier:
        raise WorkflowContractError("hosted lane does not bind the shared test scope")
    if "agi-cpu-shared" in raw:
        raise WorkflowContractError("hosted lane references a persistent AGI runner")
    validate_lane_result_contract(workflow, "ubuntu-libkrun")
    assert_pinned_actions(workflow)


def validate_agi(workflow: dict[str, Any], raw: str) -> None:
    if workflow.get("permissions") != {"contents": "read"}:
        raise WorkflowContractError("AGI workflow permissions changed")
    call = workflow.get("on", {}).get("workflow_call", {})
    inputs = call.get("inputs", {})
    required_inputs = {
        "reviewed_commit_sha",
        "workflow_digest",
        "test_scope_digest",
        "manifest_digest",
        "plan_digest",
        "cohort_id",
        "expected_os_delta_reason",
    }
    if set(inputs) != required_inputs:
        raise WorkflowContractError("AGI workflow input contract is not closed")
    for name in required_inputs:
        if inputs[name].get("required") is not True or "default" in inputs[name]:
            raise WorkflowContractError(f"AGI workflow input {name} must be required")
    outputs = call.get("outputs", {})
    for name in (
        "repository_sha",
        "workflow_digest",
        "test_scope_digest",
        "manifest_digest",
        "plan_digest",
        "cohort_id",
        "runner_name",
        "runner_label",
        "expected_os_delta_reason",
        "publishable",
        "run_id",
        "run_attempt",
        "raw_result_sha256",
    ):
        if name not in outputs:
            raise WorkflowContractError(f"AGI workflow lacks {name} output")
    for name in ("host_facts_json", "host_facts_sha256"):
        if name not in outputs:
            raise WorkflowContractError(f"AGI workflow lacks trusted {name} output")
    expected_call_outputs = {
        "manifest_digest": "${{ jobs.test-libkrun.outputs.manifest_digest }}",
        "plan_digest": "${{ jobs.test-libkrun.outputs.plan_digest }}",
        "cohort_id": "${{ jobs.test-libkrun.outputs.cohort_id }}",
        "runner_name": "${{ jobs.test-libkrun.outputs.runner_name }}",
        "runner_label": "${{ jobs.test-libkrun.outputs.runner_label }}",
        "expected_os_delta_reason": (
            "${{ jobs.test-libkrun.outputs.expected_os_delta_reason }}"
        ),
        "run_id": "${{ jobs.test-libkrun.outputs.run_id }}",
        "run_attempt": "${{ jobs.test-libkrun.outputs.run_attempt }}",
        "raw_result_sha256": "${{ jobs.test-libkrun.outputs.raw_result_sha256 }}",
    }
    for name, expected in expected_call_outputs.items():
        if outputs[name].get("value") != expected:
            raise WorkflowContractError(f"AGI workflow has mismatched {name} output")

    job = workflow.get("jobs", {}).get("test-libkrun", {})
    expected_runs_on = {
        "group": "ecosystem-dashboard-agi",
        "labels": (
            "agi-libkrun-${{ inputs.reviewed_commit_sha }}-"
            "r${{ github.run_id }}-a${{ github.run_attempt }}"
        ),
    }
    if job.get("runs-on") != expected_runs_on:
        raise WorkflowContractError("AGI runner group or run-bound label is unsafe")
    if "inputs.runner_label" in raw or "agi-cpu-shared" in raw or \
            "reviewed_commit_sha || github.sha" in raw:
        raise WorkflowContractError("AGI runner selection trusts a caller or persistent label")
    if job.get("environment") != "agi-runner-pilot":
        raise WorkflowContractError("AGI environment approval is missing")
    required_admission_env = {
        "AGI_PLAN_DIGEST": "${{ inputs.plan_digest }}",
        "AGI_MANIFEST_DIGEST": "${{ inputs.manifest_digest }}",
        "AGI_WORKFLOW_DIGEST": "${{ inputs.workflow_digest }}",
        "AGI_TEST_SCOPE_DIGEST": "${{ inputs.test_scope_digest }}",
    }
    for name, expected in required_admission_env.items():
        if job.get("env", {}).get(name) != expected:
            raise WorkflowContractError(
                f"AGI pre-job admission lacks trusted {name}"
            )
    checkout = step_by_name(
        workflow, "test-libkrun", "Checkout exact reviewed commit without credentials"
    ).get("run", "")
    if 'origin "$TRUSTED_REPOSITORY_SHA"' not in checkout:
        raise WorkflowContractError("AGI checkout does not fetch the reviewed SHA")
    if 'checkout --detach "$TRUSTED_REPOSITORY_SHA"' not in checkout:
        raise WorkflowContractError("AGI checkout is not detached at the reviewed SHA")
    trust = step_by_name(workflow, "test-libkrun", "Bind trusted dispatch metadata")
    trust_run = trust.get("run", "")
    for binding in (
        "repository_sha",
        "workflow_digest",
        "test_scope_digest",
        "manifest_digest",
        "plan_digest",
        "cohort_id",
        "runner_name",
        "runner_label",
        "expected_os_delta_reason",
    ):
        if f'echo "{binding}=' not in trust_run:
            raise WorkflowContractError(f"trusted AGI metadata omits {binding}")
    expected_job_bindings = {
        "manifest_digest": "${{ steps.trust.outputs.manifest_digest }}",
        "plan_digest": "${{ steps.trust.outputs.plan_digest }}",
        "cohort_id": "${{ steps.trust.outputs.cohort_id }}",
        "runner_name": "${{ steps.trust.outputs.runner_name }}",
        "runner_label": "${{ steps.trust.outputs.runner_label }}",
        "expected_os_delta_reason": (
            "${{ steps.trust.outputs.expected_os_delta_reason }}"
        ),
        "run_id": "${{ github.run_id }}",
        "run_attempt": "${{ github.run_attempt }}",
        "raw_result_sha256": "${{ steps.result.outputs.raw_result_sha256 }}",
    }
    for name, expected in expected_job_bindings.items():
        if job.get("outputs", {}).get(name) != expected:
            raise WorkflowContractError(f"AGI job has mismatched {name} output")
    if job.get("outputs", {}).get("publishable") != "false":
        raise WorkflowContractError("AGI evidence must be explicitly non-publishable")
    validate_lane_result_contract(workflow, "agi-libkrun")
    expected_host_outputs = {
        "host_facts_json": "${{ steps.host.outputs.host_facts_json }}",
        "host_facts_sha256": "${{ steps.host.outputs.host_facts_sha256 }}",
    }
    for name, expected in expected_host_outputs.items():
        if job.get("outputs", {}).get(name) != expected:
            raise WorkflowContractError(f"AGI job has an untrusted {name} output")
    host = step_by_name(workflow, "test-libkrun", "Emit trusted AGI host facts")
    step_names = [step.get("name") for step in job.get("steps", [])]
    if step_names.index("Emit trusted AGI host facts") <= \
            step_names.index("Emit canonical raw lane result"):
        raise WorkflowContractError("AGI host facts are captured before lane completion")
    if host.get("id") != "host" or host.get("if") != "always()":
        raise WorkflowContractError("AGI host facts are not emitted by a final trusted step")
    if host.get("env") != {
        "STARTED_AT": "${{ steps.metadata.outputs.started_at }}",
        "COMPLETED_AT": "${{ steps.result.outputs.completed_at }}",
        "EXPECTED_OS_DELTA_REASON": (
            "${{ steps.trust.outputs.expected_os_delta_reason }}"
        ),
    }:
        raise WorkflowContractError("AGI host facts trust package-controlled values")
    host_run = host.get("run", "")
    forbidden_package_bindings = (
        "steps.test",
        "steps.install",
        "steps.version",
        "steps.summary",
    )
    if any(fragment in str(host) for fragment in forbidden_package_bindings):
        raise WorkflowContractError("AGI host facts trust package-controlled values")
    required_host_fragments = (
        "platform.freedesktop_os_release()",
        "platform.release()",
        "platform.machine()",
        '["uname", "-m"]',
        '["lscpu"]',
        'required("RUNNER_NAME")',
        'required("DERIVED_RUNNER_LABEL")',
        'required("GITHUB_REPOSITORY")',
        'required("TRUSTED_REPOSITORY_SHA")',
        'required("GITHUB_RUN_ID")',
        'required("GITHUB_RUN_ATTEMPT")',
        'b"arm-dashboard-agi-runner-name-v1\\0"',
        'runner_name != expected_runner_name',
        'runner_label != expected_runner_label',
        'required("EXPECTED_OS_DELTA_REASON")',
        '"schema": "arm-dashboard-agi-host-facts"',
        '"infrastructure_status": "passed"',
        '"expected_os_delta": {"status": "approved", "reason": reason}',
        "trusted AGI host facts schema is not closed",
        "host_facts_json={canonical}",
        "host_facts_sha256=",
    )
    if any(fragment not in host_run for fragment in required_host_fragments):
        raise WorkflowContractError("AGI trusted host-facts contract is incomplete")
    forbidden_identity_assumptions = (
        'test "$RUNNER_NAME" = "$DERIVED_RUNNER_LABEL"',
        "runner_name != runner_label",
        "runner_name == runner_label",
        '"name": expected_runner,\n              "label": expected_runner',
    )
    if any(fragment in raw for fragment in forbidden_identity_assumptions):
        raise WorkflowContractError("AGI runner name and label must remain distinct")
    if raw.count('b"arm-dashboard-agi-runner-name-v1\\0"') < 3 or \
            raw.count('hashlib.sha256(material).hexdigest()[:48]') < 3 or \
            raw.count('test "$RUNNER_NAME" = "$expected_runner_name"') < 2 or \
            raw.count('test "$DERIVED_RUNNER_LABEL" = "$expected_runner_label"') < 2:
        raise WorkflowContractError(
            "AGI workflow does not independently recompute both runner identities"
        )
    assert_pinned_actions(workflow)


class AgiCohortDispatchWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dispatch_raw = DISPATCH_PATH.read_text(encoding="utf-8")
        self.hosted_raw = HOSTED_PATH.read_text(encoding="utf-8")
        self.agi_raw = AGI_PATH.read_text(encoding="utf-8")
        self.dispatch = load_workflow(DISPATCH_PATH)
        self.hosted = load_workflow(HOSTED_PATH)
        self.agi = load_workflow(AGI_PATH)

    def test_current_workflows_satisfy_trusted_dispatch_contract(self) -> None:
        validate_dispatch(self.dispatch, self.dispatch_raw)
        validate_hosted(self.hosted, self.hosted_raw)
        validate_agi(self.agi, self.agi_raw)

    def test_runner_name_is_fixed_width_for_maximum_run_identity(self) -> None:
        sha = "f" * 40
        maximum = str((1 << 64) - 1)
        runner_name = derive_runner_name(UPSTREAM, sha, maximum, maximum)
        runner_label = f"agi-libkrun-{sha}-r{maximum}-a{maximum}"

        self.assertEqual(len(runner_name), 63)
        self.assertLessEqual(len(runner_name), 64)
        self.assertIsNotNone(RUNNER_NAME_RE.fullmatch(runner_name))
        self.assertIsNotNone(RUNNER_LABEL_RE.fullmatch(runner_label))
        self.assertGreater(len(runner_label), 64)
        self.assertNotEqual(runner_name, runner_label)
        self.assertEqual(
            runner_name,
            derive_runner_name(UPSTREAM, sha, maximum, maximum),
        )
        self.assertNotEqual(
            runner_name,
            derive_runner_name(UPSTREAM, sha, maximum, str((1 << 64) - 2)),
        )

    def test_superseded_fail_open_pilot_is_retired(self) -> None:
        self.assertFalse(LEGACY_AGI_PILOT_PATH.exists())

    def test_agi_inputs_are_required_and_closed(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["on"]["workflow_call"]["inputs"]["plan_digest"]["required"] = False
        with self.assertRaisesRegex(WorkflowContractError, "must be required"):
            validate_agi(altered, self.agi_raw)

        altered = copy.deepcopy(self.agi)
        altered["on"]["workflow_call"]["inputs"]["runner_label"] = {
            "required": False,
            "type": "string",
        }
        with self.assertRaisesRegex(WorkflowContractError, "not closed"):
            validate_agi(altered, self.agi_raw)

    def test_agi_runner_group_is_required(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"]["runs-on"].pop("group")
        with self.assertRaisesRegex(WorkflowContractError, "runner group"):
            validate_agi(altered, self.agi_raw)

    def test_agi_runner_label_must_bind_run_and_attempt(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"]["runs-on"]["labels"] = \
            "agi-libkrun-${{ inputs.reviewed_commit_sha }}"
        with self.assertRaisesRegex(WorkflowContractError, "run-bound label"):
            validate_agi(altered, self.agi_raw)

    def test_fork_or_ref_execution_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Reject non-upstream, non-main or noncanonical requests"
        )
        step["run"] = 'echo "no repository or ref guard"'
        with self.assertRaisesRegex(WorkflowContractError, "guards are incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_dispatcher_and_reviewed_sha_must_be_identical(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Reject non-upstream, non-main or noncanonical requests"
        )
        step["run"] = step["run"].replace(
            'test "$REVIEWED_COMMIT_SHA" = "$GITHUB_SHA"',
            'echo "reviewed commit may differ from dispatcher"',
        )
        with self.assertRaisesRegex(WorkflowContractError, "guards are incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_caller_supplied_runner_label_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["agi-validation"]["with"]["runner_label"] = "self-hosted"
        with self.assertRaisesRegex(WorkflowContractError, "must not select"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_caller_supplied_runner_name_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["agi-validation"]["with"]["runner_name"] = "self-hosted"
        with self.assertRaisesRegex(WorkflowContractError, "must not select"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_persistent_runner_label_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"]["runs-on"] = "agi-cpu-shared"
        with self.assertRaisesRegex(WorkflowContractError, "runner group"):
            validate_agi(altered, self.agi_raw + "\nagi-cpu-shared\n")

    def test_missing_environment_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"].pop("environment")
        with self.assertRaisesRegex(WorkflowContractError, "environment approval"):
            validate_agi(altered, self.agi_raw)

    def test_write_permission_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["permissions"] = {"contents": "write"}
        with self.assertRaisesRegex(WorkflowContractError, "contents:read"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_floating_action_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Check out trusted dispatcher at the triggering main commit"
        )
        step["uses"] = "actions/checkout@v6"
        with self.assertRaisesRegex(WorkflowContractError, "pinned Node24"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_absent_exact_sha_checkout_is_rejected(self) -> None:
        altered = copy.deepcopy(self.hosted)
        checkout = step_by_name(
            altered, "test-libkrun", "Checkout exact repository commit"
        )
        checkout["with"].pop("ref")
        with self.assertRaisesRegex(WorkflowContractError, "exact-SHA bound"):
            validate_hosted(altered, self.hosted_raw)

    def test_mismatched_ubuntu_and_agi_shas_are_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["agi-validation"]["with"]["reviewed_commit_sha"] = \
            "${{ github.sha }}"
        with self.assertRaisesRegex(WorkflowContractError, "planned SHA"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_digest_binding_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["agi-validation"]["with"].pop("manifest_digest")
        with self.assertRaisesRegex(WorkflowContractError, "trusted manifest_digest"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_plan_digest_binding_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["agi-validation"]["with"].pop("plan_digest")
        with self.assertRaisesRegex(WorkflowContractError, "trusted plan_digest"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_pre_job_digest_environment_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"]["env"].pop("AGI_PLAN_DIGEST")
        with self.assertRaisesRegex(WorkflowContractError, "pre-job admission"):
            validate_agi(altered, self.agi_raw)

    def test_missing_agi_run_binding_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["env"].pop("AGI_RUN_ATTEMPT")
        with self.assertRaisesRegex(WorkflowContractError, "AGI_RUN_ATTEMPT"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_agi_plan_output_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["on"]["workflow_call"]["outputs"].pop("plan_digest")
        with self.assertRaisesRegex(WorkflowContractError, "plan_digest output"):
            validate_agi(altered, self.agi_raw)

    def test_mismatched_agi_plan_output_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["on"]["workflow_call"]["outputs"]["plan_digest"]["value"] = \
            "${{ jobs.test-libkrun.outputs.manifest_digest }}"
        with self.assertRaisesRegex(WorkflowContractError, "mismatched plan_digest"):
            validate_agi(altered, self.agi_raw)

    def test_dispatcher_cannot_substitute_planned_digest_for_agi_output(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["env"]["AGI_PLAN_DIGEST"] = "${{ needs.plan.outputs.plan_digest }}"
        with self.assertRaisesRegex(WorkflowContractError, "AGI_PLAN_DIGEST"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_raw_result_digest_binding_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["env"].pop("AGI_RAW_RESULT_SHA256")
        with self.assertRaisesRegex(WorkflowContractError, "AGI_RAW_RESULT_SHA256"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_noncanonical_raw_result_verifier_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["run"] = verify["run"].replace(
            "if raw != canonical_raw:", "if False:"
        )
        with self.assertRaisesRegex(WorkflowContractError, "verification is incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_duplicate_raw_result_key_guard_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["run"] = verify["run"].replace(
            ", object_pairs_hook=reject_duplicate_keys", ""
        )
        with self.assertRaisesRegex(WorkflowContractError, "verification is incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_called_workflow_byte_comparison_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Prove local reusable workflow provenance"
        )
        step["run"] = step["run"].replace(
            "reviewed/.github/workflows/test-libkrun.yml",
            "reviewed/.github/workflows/missing-libkrun.yml",
        )
        with self.assertRaisesRegex(WorkflowContractError, "both executed reusable"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_dispatcher_workflow_digest_binding_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Prove local reusable workflow provenance"
        )
        step["run"] = step["run"].replace(
            'planned["sha256"] != dispatcher_digest',
            'planned["sha256"] != "0" * 64',
        )
        with self.assertRaisesRegex(WorkflowContractError, "digest must bind"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_missing_real_test_status_is_rejected(self) -> None:
        altered = copy.deepcopy(self.hosted)
        result = step_by_name(
            altered, "test-libkrun", "Emit canonical raw lane result"
        )
        result["env"].pop("TEST6_STATUS")
        with self.assertRaisesRegex(WorkflowContractError, "status is missing or forged"):
            validate_hosted(altered, self.hosted_raw)

    def test_forged_test_status_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        result = step_by_name(
            altered, "test-libkrun", "Emit canonical raw lane result"
        )
        result["env"]["TEST1_STATUS"] = "${{ steps.summary.outputs.overall_status }}"
        with self.assertRaisesRegex(WorkflowContractError, "status is missing or forged"):
            validate_agi(altered, self.agi_raw)

    def test_premature_completion_timestamp_is_rejected(self) -> None:
        altered = copy.deepcopy(self.hosted)
        altered["jobs"]["test-libkrun"]["outputs"]["timestamp"] = \
            "${{ steps.metadata.outputs.started_at }}"
        with self.assertRaisesRegex(WorkflowContractError, "untrusted timestamp"):
            validate_hosted(altered, self.hosted_raw)

    def test_swapped_job_identity_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        altered["jobs"]["test-libkrun"]["name"] = "ubuntu-libkrun"
        with self.assertRaisesRegex(WorkflowContractError, "swapped job identity"):
            validate_agi(altered, self.agi_raw)

    def test_wrong_lane_workflow_digest_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        altered["jobs"]["ubuntu-reference"]["with"]["workflow_digest"] = \
            "${{ needs.plan.outputs.agi_workflow_sha256 }}"
        with self.assertRaisesRegex(WorkflowContractError, "wrong workflow digest"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_incomplete_raw_result_output_shape_is_rejected(self) -> None:
        altered = copy.deepcopy(self.hosted)
        altered["on"]["workflow_call"]["outputs"].pop("raw_result_json")
        with self.assertRaisesRegex(WorkflowContractError, "output shape is incomplete"):
            validate_hosted(altered, self.hosted_raw)

    def test_missing_planned_lane_record_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Prove local reusable workflow provenance"
        )
        step["run"] = step["run"].replace(
            '    "ubuntu_workflow",\n', "", 1
        )
        with self.assertRaisesRegex(WorkflowContractError, "missing or extra"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_swapped_planned_lane_records_are_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Prove local reusable workflow provenance"
        )
        step["run"] = step["run"].replace(
            '"ubuntu_workflow": ".github/workflows/test-libkrun.yml"',
            '"ubuntu_workflow": ".github/workflows/agi-libkrun-validation.yml"',
            1,
        )
        with self.assertRaisesRegex(WorkflowContractError, "digest must bind|swapped"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_extra_planned_lane_record_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        step = step_by_name(
            altered, "plan", "Prove local reusable workflow provenance"
        )
        step["run"] = step["run"].replace(
            '    "timeout_minutes",\n',
            '    "timeout_minutes",\n    "extra_record",\n',
            1,
        )
        with self.assertRaisesRegex(WorkflowContractError, "missing or extra"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_package_output_cannot_forge_host_facts(self) -> None:
        altered = copy.deepcopy(self.agi)
        host = step_by_name(altered, "test-libkrun", "Emit trusted AGI host facts")
        host["env"]["STARTED_AT"] = "${{ steps.test1.outputs.status }}"
        with self.assertRaisesRegex(WorkflowContractError, "package-controlled"):
            validate_agi(altered, self.agi_raw)

    def test_incomplete_host_facts_contract_is_rejected(self) -> None:
        altered = copy.deepcopy(self.agi)
        host = step_by_name(altered, "test-libkrun", "Emit trusted AGI host facts")
        host["run"] = host["run"].replace(
            '"infrastructure_status": "passed"',
            '"infrastructure_status": "unknown"',
        )
        with self.assertRaisesRegex(WorkflowContractError, "host-facts contract"):
            validate_agi(altered, self.agi_raw)

    def test_missing_dispatcher_host_digest_check_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["run"] = verify["run"].replace(
            'observed_host_digest != os.environ["AGI_HOST_FACTS_SHA256"]',
            'observed_host_digest == ""',
        )
        with self.assertRaisesRegex(WorkflowContractError, "verification is incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_open_comparison_bundle_schema_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["run"] = verify["run"].replace(
            '"schema": "arm-dashboard-agi-comparison-input-bundle"',
            '"schema": "unbounded-input-bundle"',
        )
        with self.assertRaisesRegex(WorkflowContractError, "bundle is incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_unbound_comparison_bundle_digest_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        verify = step_by_name(
            altered,
            "verify-bindings",
            "Verify lane identities, digests and canonical raw results",
        )
        verify["run"] = verify["run"].replace(
            "bundle_digest = hashlib.sha256(bundle_bytes).hexdigest()",
            'bundle_digest = "0" * 64',
        )
        with self.assertRaisesRegex(WorkflowContractError, "bundle is incomplete"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_floating_bundle_upload_action_is_rejected(self) -> None:
        altered = copy.deepcopy(self.dispatch)
        upload = step_by_name(
            altered, "verify-bindings", "Upload canonical comparison-input bundle"
        )
        upload["uses"] = "actions/upload-artifact@v7"
        with self.assertRaisesRegex(WorkflowContractError, "upload action is not pinned"):
            validate_dispatch(altered, self.dispatch_raw)

    def test_bundle_upload_cannot_overwrite_or_include_hidden_files(self) -> None:
        for field in ("overwrite", "include-hidden-files"):
            with self.subTest(field=field):
                altered = copy.deepcopy(self.dispatch)
                upload = step_by_name(
                    altered,
                    "verify-bindings",
                    "Upload canonical comparison-input bundle",
                )
                upload["with"][field] = True
                with self.assertRaisesRegex(WorkflowContractError, f"unsafe {field}"):
                    validate_dispatch(altered, self.dispatch_raw)

    def test_bundle_upload_requires_files_and_short_retention(self) -> None:
        for field, value in (
            ("if-no-files-found", "warn"),
            ("retention-days", 90),
        ):
            with self.subTest(field=field):
                altered = copy.deepcopy(self.dispatch)
                upload = step_by_name(
                    altered,
                    "verify-bindings",
                    "Upload canonical comparison-input bundle",
                )
                upload["with"][field] = value
                with self.assertRaisesRegex(WorkflowContractError, f"unsafe {field}"):
                    validate_dispatch(altered, self.dispatch_raw)


if __name__ == "__main__":
    unittest.main()
