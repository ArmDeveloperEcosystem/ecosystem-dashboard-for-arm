# Arm AGI Specialized Validation Lane

## Status

The Arm AGI CRB is approved only as a bounded, explicitly labelled Ubuntu
26.04 specialized validation lane. It is not a replacement for the
`ubuntu-24.04-arm` package workflows or the 22-batch production orchestrator.
GitHub-hosted Ubuntu 24.04 remains the comparison lane, and AGI evidence must
not be presented as Ubuntu 24.04 parity.

The first compiled-package pilot validated `libkrun` 1.19.7 on native Arm64:

- successful run: https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/actions/runs/48668779268
- reviewed commit: `8bd9c3420398b8f133c13fdab6831411b49663e1`
- Tests 1-5: passed
- Test 6: explicitly deferred as `runtime_validation_not_automated`
- cleanup: temporary runner, accounts, credentials, IPC, mounts, and work tree
  removed; permanent `agi-cpu-shared` listener restored

This proves the exact version and behavior exercised on that AGI environment.
It does not establish Ubuntu 24.04 parity, guest boot, KVM execution, a
historical minimum version, or broad package-workflow compatibility.

Operators must follow
[`AGI_RUNNER_OPERATIONS.md`](AGI_RUNNER_OPERATIONS.md) for the exact bounded
dispatch, preparation, approval, cleanup, evidence-finalization, and recovery
procedure. The policy summary below is not a substitute for that procedure.

## Environment

- Architecture: `aarch64`
- CPU: Arm Neoverse-V3AE
- OS: Ubuntu 26.04.1 LTS
- Kernel: `7.1.3-arm-agi-20261104-v1.0.0-g9c226a255e9c`
- Permanent runner: `agi-cpu-shared`
- Runner service account: `github-runner`
- Systemd service: `github-actions-runner-agi.service`
- Runner version: `2.338.2`

The permanent listener is only a control and recovery point. Third-party
package code must run on a one-job registration, never under its account.

## Execution Boundary

The libkrun lane uses a one-job organization runner in the protected
`ecosystem-dashboard-agi` runner group. Its unique routing label binds the full
reviewed `main` commit SHA, GitHub run ID, and run attempt:
`agi-libkrun-<40-character-sha>-r<run-id>-a<attempt>`. Its GitHub runner name is
the separate 63-character `agi-libkrun-v1-<48-hex>` identity deterministically
derived from the repository, commit, run, and attempt. A root-owned pre-job hook
rejects an unexpected
repository, ref, event, workflow, job, actor, triggering actor, commit, run,
attempt, architecture, runner label, plan, manifest, workflow digest, or test
scope before package steps begin.

Preparation also captures GitHub's numeric runner registration ID. Admission,
cleanup, remote deletion, attestation, and offline finalization must all match
that exact ID and independently verify the derived name and routing label; no
name or label alone is accepted as identity proof. The
operator also supplies the protected runner group's numeric ID, and preparation
creates a canonical root-owned enrollment receipt that binds both IDs, the host
identity, the run, the reviewed digests, and a fresh cleanup-certificate anchor.
Those values are returned to the trusted operator and must be retained outside
the worker for finalization.

The one-job worker separates trusted orchestration from package execution:

- `github-runner-libkrun-control` owns runner credentials and reviewed inputs.
- `github-runner-libkrun-job` runs package downloads, builds, and probes.
- A native launcher drops UID, groups, capabilities, inherited descriptors,
  GitHub command variables, and access to runner credentials.
- Package output passes through a root-owned guard so it cannot forge GitHub
  workflow commands, outputs, environment changes, paths, or annotations.
- Work, home, inputs, trusted results, `/tmp`, and `/var/tmp` use bounded private
  tmpfs mounts.
- The job has no sudo access and no repository or environment secrets.
- The worker has a 45-minute hard lifetime and bounded CPU, memory, process,
  I/O, and file-descriptor limits.

The registration token is read from a root-owned memory-backed file, passed by
the runner's supported input environment, and destroyed after registration.
The worker uses an ephemeral GitHub registration. A root-owned cleanup service
runs after every exit, removes temporary identities and files, verifies IPC
cleanup, and only then requests restoration of the permanent listener.

## Workflow Contract

`.github/workflows/agi-cohort-dispatch.yml` is a manual dispatcher on protected
upstream `main`. Its requested reviewed SHA must equal the triggering `main`
commit. The planner independently fetches public upstream `main`, proves the
commit is reachable, and binds the exact manifest, hosted workflow, AGI
workflow, and six-test scope by SHA-256.

The cohort manifest is deliberately commit-agnostic. The trusted dispatcher
injects the triggering protected-main SHA and proves the manifest and every
referenced byte against that checkout. This avoids a self-referential commit
pin while preserving exact-SHA execution.

The GitHub-hosted Ubuntu 24.04 reference runs first. Only after it succeeds can
the protected AGI job queue on the commit-derived one-job label. The AGI job
still requires independent approval through `agi-runner-pilot`; self-review and
administrator bypass remain disabled.

`.github/workflows/agi-libkrun-validation.yml` preserves the dashboard result
contract. Tests 1-5 compile pinned source, validate the native library and
firmware, exercise API lifecycle and rejection behavior, inspect native ABI and
dependency closure, and run a native C consumer. Test 6 remains an honest,
explicit specialized-runtime deferral.

The hosted `.github/workflows/test-libkrun.yml` retains its production Ubuntu
24.04 behavior and also exposes the same reviewed comparison contract. Package
batches, the global orchestrator, summaries, Markdown, and dashboard result
data remain unchanged.

## Evidence And Cleanup

The dispatcher emits a comparison-input artifact only after both lanes return
canonical, digest-verified exact six-test result contracts and all AGI-returned
run, attempt, plan, manifest, workflow, and cohort bindings match the trusted
plan. Its bundle digest is retained outside the artifact as a protected-run
trust anchor. The artifact is explicitly
`publishable:false` and has no dashboard-write path.

Cleanup produces a root-owned certificate bound to the repository, commit,
workflow, job, run, attempt, runner, host boot, plan, manifest, workflow digest,
and test scope. The trusted-workstation finalizer rejects stale, replayed,
incomplete, substituted, or mismatched cleanup evidence. It accepts exactly two
post-job registration states:

- The one-job registration is still present and offline in the protected
  runner group. The finalizer verifies its exact registration ID, deterministic
  name, routing label, and group before explicitly deleting it.
- GitHub has already automatically removed the ephemeral registration. The
  finalizer verifies that the immutable registration ID is absent from all
  organization runners and performs no deletion.

Any duplicate, mismatched, online, or wrong-group registration fails closed.

The offline evidence builder requires independent trusted digests for the exact
comparison bundle and root cleanup attestation, plus the expected host,
certificate anchor, enrollment receipt, protected runner-group ID, runner
registration ID, repository, run, attempt, and plan bindings. The OS difference
is approved by the reviewed dispatch plan; host-generated evidence cannot
approve or replace that policy.

Final evidence is staged in a unique sibling directory beneath a caller-owned
mode-0700 parent. Each file and the staging directory are flushed, the manifest
is written last, and the complete directory is published with an atomic
no-replace rename before the parent is flushed:

- `agi-sidecar-evidence.json`
- `agi-comparison.json`
- `agi-finalization-manifest.json`

The comparison binds the exact sidecar SHA-256. The manifest binds both output
digests, all independent lifecycle anchors, and the protected input digests.
Consumers must reject a directory that lacks a valid finalization manifest.

It has no network, token, publication, dashboard-write, or activation
capability.

## Supply-Chain Boundary

Direct Ubuntu dependencies are locked in
`.github/runner/agi/libkrun-packages.ubuntu-26.04.lock`. Source, firmware, Rust,
and Cargo inputs are pinned and verified by the reviewed workflow. Ubuntu apt
still resolves the signed archive's transitive dependency closure, so this lane
does not claim a fully immutable host image. Host packages installed during
preparation are not removed by per-job cleanup.

That limitation is acceptable for this bounded pilot but blocks treating the
current shared CRB as a generic 966-package execution platform. Broader cohorts
require a reimaged, snapshotted, or otherwise immutable worker baseline.

## Required Controls

1. Create the organization runner group `ecosystem-dashboard-agi`, restrict it
   to this repository, and allow only the approved coordinator and adapter
   workflows. Keep `agi-cpu-shared` as a coordinator/recovery listener only.
2. Change the protected `agi-runner-pilot` environment branch policy from the
   retired pilot branch to `main`; retain independent review, prevent
   self-review, disable administrator bypass, and keep it credential-free.
3. Register the one-job runner in that protected group only for an approved
   dispatcher attempt, using the exact run-bound identity documented above.
4. Run no unrelated workload on the CRB during preparation or execution.
5. Verify local cleanup, permanent-listener recovery, one-job registration
   removal, and the run-bound attestation after every attempt.
6. Keep all AGI evidence non-publishable until a human reviews parity and any
   expected OS difference.

## Package review before migration

From a clean checkout, use the same pinned YAML parser as foundation CI:

```bash
python3 -B .github/scripts/agi_workflow_inventory.py --batch-review \
  --repo-root . --expected-repository-sha "$(git rev-parse HEAD)" \
  | jq '.rows[] | select(.slug == "gzip" or .slug == "openssl")'
```

The report checks the full package-to-batch mapping before filtering. Use
the slug, source digest, batch, job and blockers to assign one reviewer per
package. Risk categories are for triage, not permission to run. This file is
not a cohort manifest or evidence.

Use `--review-waves` instead of `--batch-review` to group the same rows
into review sets of up to five, sorted by batch, category and job. Each
set stays within one batch and one category. Blocked packages remain in
the report. These groups are for planning only, not dispatch inputs.

On a disposable test system with preinstalled tools, a non-root user can run
`python3 -B .github/scripts/agi_user_space_probe.py --package gzip`
or substitute `openssl`. These offline diagnostics do not install packages,
run Test 6, or certify a runner. A host-only result is not Linux Arm64 evidence;
even a Linux Arm64 result does not identify AGI hardware.

## Remaining Gates Before Migration

1. Complete the runner-group and protected-environment controls above.
2. Use an immutable or resettable AGI worker baseline before broad execution.
3. Validate one package from each execution archetype: user-space, compiled,
   service, container, and KVM/runtime.
4. Migrate in small reviewed cohorts and stop on cleanup, identity,
   infrastructure, or parity failure.
5. Keep GitHub-hosted Ubuntu 24.04 as the comparison lane while AGI remains on
   Ubuntu 26.04.

Do not switch the global orchestrator or existing package workflows to AGI
until these gates are reviewed and staged parity evidence is green.
