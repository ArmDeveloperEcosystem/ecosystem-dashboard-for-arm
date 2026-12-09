from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_ROOT))

import package_observation_migration_audit as audit  # noqa: E402


class PackageObservationMigrationAuditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(__file__).resolve().parents[3]
        cls.report = audit.audit_repository(cls.root)

    def test_inventory_matches_the_registered_repository(self) -> None:
        self.assertEqual(
            {'batches': 22,
             'packages': 966,
             'custom_summary_workflows': 925,
             'emitter_workflows': 41,
             'shared_smoke_workflows': 13,
             'package_manager_workflows': 428},
            self.report["totals"],
        )
        self.assertEqual(
            {'baseline_failed': 7,
             'baseline_install_failed': 2,
             'next_install_failed': 1,
             'next_regression_failed': 9,
             'not_applicable_package_manager': 7,
             'not_configured': 940},
            self.report["fallback_counts"],
        )
        self.assertEqual(
            {'shared_smoke': 13,
             'emitter_only': 28,
             'generic_source': 90,
             'fully_custom': 835},
            {
                key: len(value)
                for key, value in self.report["migration_cohorts"].items()
            },
        )
        cohort_members = [
            slug
            for cohort in self.report["migration_cohorts"].values()
            for slug in cohort
        ]
        self.assertEqual(966, len(cohort_members))
        self.assertEqual(966, len(set(cohort_members)))

    def test_structural_observation_inputs_are_present(self) -> None:
        remediation = self.report["remediation"]
        self.assertEqual({}, remediation["missing_test_steps"])
        # The advisory scan cannot follow EXIT traps. Executable workflow tests
        # verify Chef's sourced finalizer, Xen's outputs and Garden Linux's
        # Test 5 finalizer separately. NVIDIA's trap and BenchmarkSQL's Python
        # outputs and cuDNN's helper are covered by executable tests, not this literal scan.
        self.assertEqual(
            {'test1': ['anthropic-sandbox-runtime', 'bubblewrap', 'chef-infra', 'firecraker', 'gVisor', 'libkrun', 'microsandbox', 'openshell', 'xen-hypervisor'],
             'test2': ['anthropic-sandbox-runtime', 'bubblewrap', 'chef-infra', 'firecraker', 'gVisor', 'libkrun', 'microsandbox', 'openshell', 'xen-hypervisor'],
             'test3': ['anthropic-sandbox-runtime', 'bubblewrap', 'chef-infra', 'firecraker', 'gVisor', 'libkrun', 'microsandbox', 'openshell', 'xen-hypervisor'],
             'test4': ['anthropic-sandbox-runtime', 'bubblewrap', 'chef-infra', 'firecraker', 'gVisor', 'libkrun', 'microsandbox', 'openshell', 'xen-hypervisor'],
             'test5': ['anthropic-sandbox-runtime',
                       'bubblewrap',
                       'chef-infra',
                       'firecraker',
                       'gVisor',
                       'garden-linux',
                       'libkrun',
                       'microsandbox',
                       'nvidia-gpu-driver-container',
                       'openshell',
                       'xen-hypervisor'],
             'test6': ['anthropic-sandbox-runtime',
                       'benchmarksql',
                       'chef-infra',
                       'cudnn-fe',
                       'gVisor',
                       'openshell']},
            remediation["missing_test_status"],
        )
        self.assertEqual({}, remediation["invalid_test_names"])
        self.assertEqual([], remediation["missing_summary_step"])
        self.assertEqual([], remediation["unapproved_decision_tokens"])
        self.assertEqual([], remediation["emitter_contract_violations"])
        self.assertEqual([], remediation["emitter_slug_mismatch"])
        self.assertEqual([], remediation["shared_contract_violations"])
        self.assertEqual(
            [], remediation["shared_smoke_literal_pair_contradictions"]
        )
        self.assertEqual({}, remediation["baseline_dynamic_skip"])

    def test_remediation_counts_are_explicit_and_reproducible(self) -> None:
        remediation = self.report["remediation"]
        self.assertEqual(17, len(remediation["emitter_missing_slug"]))
        self.assertEqual(
            {'test1': 9, 'test2': 9, 'test3': 9, 'test4': 12, 'test5': 53, 'test6': 13},
            {
                key: len(value)
                for key, value in remediation["missing_test_duration"].items()
            },
        )
        # Duration writes share the same EXIT-trap reachability limitation.
        for number in range(1, 7):
            self.assertIn(
                "chef-infra", remediation["missing_test_duration"][f"test{number}"]
            )
        for number in range(1, 6):
            self.assertIn(
                "xen-hypervisor", remediation["missing_test_duration"][f"test{number}"]
            )
        self.assertNotIn("backstage", remediation["missing_test_duration"]["test4"])
        self.assertIn("garden-linux", remediation["missing_test_duration"]["test5"])
        # Chef, Garden Linux and BenchmarkSQL bind through step env, outside this
        # advisory scan's literal run-script reference analysis.
        self.assertEqual(
            {"test1": 8, "test2": 8, "test3": 9, "test4": 9, "test5": 10, "test6": 324},
            {
                key: len(value)
                for key, value in remediation[
                    "summary_missing_duration_reference"
                ].items()
            },
        )
        self.assertEqual(
            {'overall_status': 6,
             'badge_status': 6,
             'core_failed': 378,
             'passed': 6,
             'failed': 6,
             'skipped': 690,
             'duration': 9},
            {
                key: len(value)
                for key, value in remediation["missing_summary_outputs"].items()
            },
        )
        self.assertEqual(
            394,
            len(remediation["package_manager_missing_explicit_skip_counter"]),
        )
        self.assertEqual(75, len(remediation["package_manager_non_skipped_status"]))
        self.assertEqual(274, len(remediation["literal_pair_contradictions"]))
        self.assertNotIn(
            "repeatmasker",
            [item["package_slug"] for item in remediation["literal_pair_contradictions"]],
        )
        self.assertNotIn(
            "jmeter",
            [item["package_slug"] for item in remediation["literal_pair_contradictions"]],
        )
        # Samba and Xen write runtime-selected decisions; the advisory scan does
        # not infer their branches from literal output records.
        self.assertEqual(32, len(remediation["no_literal_decision"]))
        self.assertIn("samba", remediation["no_literal_decision"])
        self.assertIn("xen-hypervisor", remediation["no_literal_decision"])
        self.assertEqual(
            301, len(remediation["package_manager_summary_omits_test6"])
        )
        # The audit flags every default except not_configured, including Chef's
        # Garden's, Chiaki's and these repairs' failure defaults; runtime tests prove they stay red.
        self.assertEqual(26, len(remediation["unsafe_fallback_workflows"]))
        self.assertIn("chef-infra", remediation["unsafe_fallback_workflows"])
        self.assertIn("chiaki-ng", remediation["unsafe_fallback_workflows"])
        self.assertIn("garden-linux", remediation["unsafe_fallback_workflows"])
        self.assertIn("jmeter", remediation["unsafe_fallback_workflows"])
        self.assertIn("proj", remediation["unsafe_fallback_workflows"])
        self.assertEqual(["freecad"], remediation["package_manager_missing_decision"])
        self.assertEqual(
            {'test1': 24, 'test2': 32, 'test3': 33, 'test4': 26, 'test5': 29},
            {
                key: len(value)
                for key, value in remediation["baseline_literal_skip"].items()
            },
        )
        self.assertNotIn("signalfx-agent", remediation["baseline_literal_skip"]["test2"])
        self.assertNotIn("jmeter", remediation["baseline_literal_skip"]["test1"])
        baseline_skip_workflows = {
            slug
            for workflows in remediation["baseline_literal_skip"].values()
            for slug in workflows
        }
        self.assertEqual(35, len(baseline_skip_workflows))
        self.assertEqual(
            13, len(remediation["shared_smoke_baseline_skip_callers"])
        )
        self.assertEqual(
            90, len(remediation["generic_source_missing_baseline_facts"])
        )
        self.assertEqual(
            402, len(remediation["package_manager_missing_baseline_guard"])
        )
        self.assertEqual(
            966, len(remediation["missing_package_observation_output"])
        )
        self.assertEqual(
            966, len(remediation["missing_package_observation_step"])
        )
        self.assertEqual([], remediation["invalid_package_observation_contract"])
        self.assertEqual(
            [], remediation["invalid_package_observation_input_bindings"]
        )
        self.assertEqual(
            966,
            len(remediation["missing_workflow_call_observation_output"]),
        )
        self.assertEqual(
            [], remediation["invalid_workflow_call_observation_output"]
        )
        self.assertEqual(
            371,
            len(remediation["non_package_manager_missing_baseline_guard"]),
        )
        self.assertIn(
            "xen-hypervisor", remediation["non_package_manager_missing_baseline_guard"]
        )
        self.assertEqual(325, len(remediation["summary_omits_test6_status"]))
        self.assertIn("garden-linux", remediation["summary_omits_test6_status"])
        self.assertEqual(
            954, len(remediation["unsafe_package_version_fallback"])
        )
        self.assertEqual(
            958, len(remediation["unsafe_regression_narrative_fallback"])
        )
        self.assertEqual(
            22, len(remediation["legacy_batch_collector_workflows"])
        )
        self.assertEqual(
            22, len(remediation["missing_strict_batch_collector"])
        )
        self.assertEqual([], remediation["invalid_strict_batch_collector"])
        self.assertEqual(
            ['all_registered_workflows_emit_strict_observations',
             'strict_collector_shadow_validation',
             'native_arm64_shadow_validation',
             'supply_chain_lock_reseal_after_workflow_bytes_stabilize'],
            self.report["required_activation_gates"],
        )
        self.assertEqual(12, len(self.report["audited_source_digests"]))
        self.assertTrue(
            all(
                len(digest) == 64
                for digest in self.report["audited_source_digests"].values()
            )
        )
        self.assertTrue(audit.report_has_findings(self.report))
        self.assertFalse(self.report["cutover_authorized"])
        self.assertFalse(audit.report_is_activation_ready(self.report))
        candidate = {**self.report, "cutover_authorized": True}
        with self.assertRaises(audit.AuditError):
            audit.report_is_activation_ready(candidate)

    def test_report_is_canonical_json_without_absolute_paths(self) -> None:
        encoded = audit.canonical_json(self.report)
        self.assertEqual(self.report, json.loads(encoded))
        self.assertNotIn(str(self.root), encoded)
        self.assertNotIn("/Users/", encoded)
        self.assertNotIn("/private/tmp/", encoded)
        digest = hashlib.sha256((encoded + "\n").encode("ascii")).hexdigest()
        self.assertEqual(
            'cc89c92c3a69391e140a44c8297af12245b5368356755ead7f23f32dea795690',
            digest,
        )

    def test_bubblewrap_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_summary_outputs.badge_status',
         'missing_summary_outputs.core_failed',
         'missing_summary_outputs.duration',
         'missing_summary_outputs.failed',
         'missing_summary_outputs.overall_status',
         'missing_summary_outputs.passed',
         'missing_summary_outputs.skipped',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_workflow_call_observation_output',
         'summary_missing_duration_reference.test1',
         'summary_missing_duration_reference.test2',
         'summary_missing_duration_reference.test3',
         'summary_missing_duration_reference.test4',
         'summary_missing_duration_reference.test5',
         'summary_missing_duration_reference.test6',
         'summary_omits_test6_status',
         'unsafe_fallback_workflows'}
        actual = set()
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if "bubblewrap" in members
                )
            elif "bubblewrap" in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == "bubblewrap"
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_anthropic_sandbox_runtime_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_summary_outputs.badge_status',
         'missing_summary_outputs.core_failed',
         'missing_summary_outputs.duration',
         'missing_summary_outputs.failed',
         'missing_summary_outputs.overall_status',
         'missing_summary_outputs.passed',
         'missing_summary_outputs.skipped',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_duration.test6',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_test_status.test6',
         'missing_workflow_call_observation_output',
         'no_literal_decision',
         'non_package_manager_missing_baseline_guard',
         'summary_missing_duration_reference.test1',
         'summary_missing_duration_reference.test2',
         'summary_missing_duration_reference.test3',
         'summary_missing_duration_reference.test4',
         'summary_missing_duration_reference.test5',
         'summary_missing_duration_reference.test6',
         'summary_omits_test6_status',
         'unsafe_fallback_workflows'}
        actual = set()
        slug = "anthropic-sandbox-runtime"
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if slug in members
                )
            elif slug in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == slug
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_openshell_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_summary_outputs.badge_status',
         'missing_summary_outputs.core_failed',
         'missing_summary_outputs.duration',
         'missing_summary_outputs.failed',
         'missing_summary_outputs.overall_status',
         'missing_summary_outputs.passed',
         'missing_summary_outputs.skipped',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_duration.test6',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_test_status.test6',
         'missing_workflow_call_observation_output',
         'no_literal_decision',
         'non_package_manager_missing_baseline_guard',
         'summary_missing_duration_reference.test1',
         'summary_missing_duration_reference.test2',
         'summary_missing_duration_reference.test3',
         'summary_missing_duration_reference.test4',
         'summary_missing_duration_reference.test5',
         'summary_missing_duration_reference.test6',
         'summary_omits_test6_status',
         'unsafe_fallback_workflows'}
        actual = set()
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if "openshell" in members
                )
            elif "openshell" in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == "openshell"
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_firecracker_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_summary_outputs.badge_status',
         'missing_summary_outputs.core_failed',
         'missing_summary_outputs.duration',
         'missing_summary_outputs.failed',
         'missing_summary_outputs.overall_status',
         'missing_summary_outputs.passed',
         'missing_summary_outputs.skipped',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_workflow_call_observation_output',
         'summary_missing_duration_reference.test1',
         'summary_missing_duration_reference.test2',
         'summary_missing_duration_reference.test3',
         'summary_missing_duration_reference.test4',
         'summary_missing_duration_reference.test5',
         'summary_missing_duration_reference.test6',
         'summary_omits_test6_status',
         'unsafe_fallback_workflows',
         'unsafe_package_version_fallback'}
        actual = set()
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if "firecraker" in members
                )
            elif "firecraker" in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == "firecraker"
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_libkrun_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_workflow_call_observation_output',
         'no_literal_decision',
         'non_package_manager_missing_baseline_guard',
         'unsafe_fallback_workflows'}
        actual = set()
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if "libkrun" in members
                )
            elif "libkrun" in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == "libkrun"
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_microsandbox_advisory_classifications_are_exact(self) -> None:
        expected = {'missing_package_observation_output',
         'missing_package_observation_step',
         'missing_test_duration.test1',
         'missing_test_duration.test2',
         'missing_test_duration.test3',
         'missing_test_duration.test4',
         'missing_test_duration.test5',
         'missing_test_status.test1',
         'missing_test_status.test2',
         'missing_test_status.test3',
         'missing_test_status.test4',
         'missing_test_status.test5',
         'missing_workflow_call_observation_output',
         'no_literal_decision',
         'non_package_manager_missing_baseline_guard',
         'unsafe_fallback_workflows',
         'unsafe_package_version_fallback'}
        actual = set()
        for key, entries in self.report["remediation"].items():
            if isinstance(entries, dict):
                actual.update(
                    f"{key}.{field}"
                    for field, members in entries.items()
                    if "microsandbox" in members
                )
            elif "microsandbox" in entries or any(
                isinstance(entry, dict)
                and entry.get("package_slug") == "microsandbox"
                for entry in entries
            ):
                actual.add(key)
        self.assertEqual(expected, actual)

    def test_shell_output_detection_requires_a_real_github_output_write(self) -> None:
        step = {
            "run": """
                # echo "status=passed" >> "$GITHUB_OUTPUT"
                echo "status=passed"
                echo "duration=1" >> "$NOT_GITHUB_OUTPUT"
                echo prefix "note=not-a-record" >> "$GITHUB_OUTPUT"
                echo "status=failed" >> "$GITHUB_OUTPUT"
                echo "decision=$decision" >> "$GITHUB_OUTPUT"
            """
        }
        self.assertTrue(audit._step_emits_output(self.root, step, "status"))
        self.assertFalse(audit._step_emits_output(self.root, step, "duration"))
        self.assertFalse(audit._step_emits_output(self.root, step, "note"))
        self.assertEqual(
            ("failed",), audit._step_literal_outputs(self.root, step, "status")
        )
        self.assertEqual(
            (), audit._step_literal_outputs(self.root, step, "decision")
        )
        self.assertTrue(audit._step_has_dynamic_output(self.root, step, "decision"))

    def test_grouped_github_output_writes_are_traced(self) -> None:
        step = {
            "run": """
                {
                  echo "decision=not_applicable_package_manager"
                  echo "status=skipped"
                  echo "duration=0"
                } >> "$GITHUB_OUTPUT"
            """
        }
        self.assertEqual(
            ("not_applicable_package_manager",),
            audit._step_literal_outputs(self.root, step, "decision"),
        )
        self.assertTrue(audit._step_emits_output(self.root, step, "duration"))

    def test_uncalled_shell_function_outputs_are_not_counted(self) -> None:
        uncalled = {
            "run": """
                emit_result() {
                  echo "decision=next_install_failed" >> "$GITHUB_OUTPUT"
                  echo "status=failed" >> "$GITHUB_OUTPUT"
                }
                echo "duration=0" >> "$GITHUB_OUTPUT"
            """
        }
        self.assertFalse(audit._step_emits_output(self.root, uncalled, "status"))
        self.assertEqual((), audit._step_literal_pairs(self.root, uncalled))

        called = {"run": uncalled["run"] + "\nemit_result\n"}
        self.assertTrue(audit._step_emits_output(self.root, called, "status"))
        self.assertEqual(
            (("next_install_failed", "failed"),),
            audit._step_literal_pairs(self.root, called),
        )

    def test_decision_status_pairs_preserve_branch_correlation(self) -> None:
        step = {
            "run": """
                if condition; then
                  echo "decision=next_install_validated" >> "$GITHUB_OUTPUT"
                  echo "status=passed" >> "$GITHUB_OUTPUT"
                else
                  echo "decision=next_install_failed" >> "$GITHUB_OUTPUT"
                  echo "status=passed" >> "$GITHUB_OUTPUT"
                fi
                echo "decision=manual_review_needed" >> "$GITHUB_OUTPUT"
                echo "status=skipped" >> "$GITHUB_OUTPUT"
            """
        }
        self.assertEqual(
            (
                ("manual_review_needed", "skipped"),
                ("next_install_failed", "passed"),
                ("next_install_validated", "passed"),
            ),
            audit._step_literal_pairs(self.root, step),
        )

        status_first = {
            "run": """
                echo "status=passed" >> "$GITHUB_OUTPUT"
                echo "decision=next_install_failed" >> "$GITHUB_OUTPUT"
            """
        }
        self.assertEqual(
            (("next_install_failed", "passed"),),
            audit._step_literal_pairs(self.root, status_first),
        )

    def test_all_strict_placeholder_fallbacks_are_detected(self) -> None:
        for placeholder in ("", "unknown", "n/a", "na", "none", "null"):
            expression = f"${{{{ steps.version.outputs.version || '{placeholder}' }}}}"
            self.assertTrue(audit._has_placeholder_fallback(expression))
        for placeholder in (
            "",
            "Regression result unavailable.",
            "Regression comparison summary unavailable.",
            "No regression note recorded.",
        ):
            expression = f"${{{{ steps.test6.outputs.comparison || '{placeholder}' }}}}"
            self.assertTrue(
                audit._has_placeholder_fallback(expression, narrative=True)
            )

    def test_shared_smoke_variable_pairs_detect_mutated_status(self) -> None:
        source = """
            set_test() { true; }
            run_lane() {
              regression_decision=next_install_failed
              set_test 6 passed "$start"
            }
            run_lane
        """
        self.assertEqual(
            (("next_install_failed", "passed"),),
            audit._shell_variable_decision_status_pairs(
                source, "regression_decision", "test6_status"
            ),
        )

    def test_exact_observation_binding_requires_a_real_producer(self) -> None:
        steps = [
            {
                "id": "version",
                "run": 'echo "version=1.2.3" >> "$GITHUB_OUTPUT"',
            }
        ]
        self.assertTrue(
            audit._exact_step_output_is_produced(
                self.root,
                steps,
                "${{ steps.version.outputs.version }}",
                ("steps.version.outputs.version",),
            )
        )
        self.assertFalse(
            audit._exact_step_output_is_produced(
                self.root,
                steps,
                "${{ steps.version.outputs.version || 'unknown' }}",
                ("steps.version.outputs.version",),
            )
        )
        self.assertFalse(
            audit._exact_step_output_is_produced(
                self.root,
                steps,
                "${{ steps.version.outputs.status }}",
                ("steps.version.outputs.status",),
            )
        )
        self.assertFalse(
            audit._exact_step_output_is_produced(
                self.root,
                steps,
                "${{ steps.missing.outputs.version }}",
                ("steps.missing.outputs.version",),
            )
        )

    def test_local_action_declaration_must_trace_to_a_real_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            action_dir = root / ".github" / "actions" / "sample"
            action_dir.mkdir(parents=True)
            action_path = action_dir / "action.yml"
            action_template = """\
name: Sample
outputs:
  status:
    value: ${{{{ steps.emit.outputs.status }}}}
runs:
  using: composite
  steps:
    - id: emit
      shell: bash
      run: {command}
"""
            action_path.write_text(
                action_template.format(command='echo "status=passed"'),
                encoding="utf-8",
            )
            caller = {"uses": "./.github/actions/sample"}
            self.assertFalse(audit._step_emits_output(root, caller, "status"))

            action_path.write_text(
                action_template.format(
                    command='echo "status=passed" >> "$GITHUB_OUTPUT"'
                ),
                encoding="utf-8",
            )
            self.assertTrue(audit._step_emits_output(root, caller, "status"))
            self.assertEqual(
                ("passed",),
                audit._step_literal_outputs(root, caller, "status"),
            )


if __name__ == "__main__":
    unittest.main()
