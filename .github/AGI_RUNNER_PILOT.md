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

## Environment

- Architecture: `aarch64`
- CPU: Arm Neoverse-V3AE
- OS: Ubuntu 26.04.1 LTS
- Kernel: `7.1.3-arm-agi-20261104-v1.0.0-g9c226a255e9c`
- Permanent runner: `agi-cpu-shared`
- Runner service account: `github-runner`
- Systemd service: `github-actions-runner-agi.service`
- Runner version: `2.338.2`

The permanent listener is only a control point. Third-party package code does
not execute under its account.

## Execution Boundary

The libkrun workflow uses a one-job runner whose unique label is derived from
the full reviewed `main` commit SHA. A root-owned pre-job hook rejects any
unexpected repository, ref, event, workflow, job, actor, triggering actor,
commit, architecture, or runner label before package steps begin.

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

`.github/workflows/agi-libkrun-pilot.yml` is bound to protected `main`. Pull
requests run only the credential-free foundation checks on GitHub-hosted Arm64.
The AGI package job runs only after a push to `main`, successful foundation
checks, protected `agi-runner-pilot` environment approval, and registration of
the exact one-time runner label.

`.github/workflows/agi-libkrun-validation.yml` preserves the dashboard result
contract. Tests 1-5 compile pinned source, validate the native library and
firmware, exercise API lifecycle and rejection behavior, inspect native ABI and
dependency closure, and run a native C consumer. Test 6 remains an honest,
explicit specialized-runtime deferral.

The production `.github/workflows/test-libkrun.yml`, package batches, global
orchestrator, summaries, Markdown, and dashboard result data remain unchanged.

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

1. The protected `agi-runner-pilot` environment must allow only `main`, require
   an independent reviewer, disallow self-review and admin bypass, and contain
   no secrets or variables.
2. The one-time runner must be registered only after environment approval and
   must use the exact `agi-libkrun-<40-character-main-sha>` identity.
3. No unrelated workload may run on the CRB during preparation or execution.
4. The operator must verify local cleanup, permanent-listener recovery, and
   removal of the one-time GitHub registration after every attempt.
5. A green package job is not publishable dashboard evidence until those
   cleanup checks are complete.

The cleanup finalizer runs only from an authenticated trusted workstation. The
operator supplies the expected `user@host` identity explicitly through both the
`AGI_EXPECTED_HOST` environment variable and command argument, plus a dedicated
`AGI_KNOWN_HOSTS_FILE` containing the pinned host key. The finalizer rejects a
mismatch and contains no personal username, CRB address, or GitHub credential.

## Remaining Gates Before Migration

1. Keep GitHub-hosted Ubuntu 24.04 as the comparison lane.
2. Introduce a signed cohort manifest and deterministic result comparator.
3. Validate one package from each execution archetype: user-space,
   compiled, service, container, and KVM/runtime.
4. Use an immutable or resettable AGI worker baseline before broad execution.
5. Migrate in small reviewed cohorts; stop the cohort on cleanup, identity, or
   infrastructure failure.
6. Keep all AGI sidecar evidence non-publishable until a human reviews parity
   and any OS-specific differences.

Do not switch the global orchestrator or existing package workflows to AGI
until these gates are reviewed and staged parity evidence is green.
