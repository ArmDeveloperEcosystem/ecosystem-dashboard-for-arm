# Arm AGI CRB Runner Pilot

## Status

The permanent shared runner is installed and validated for bounded pilot work.
It is not yet approved as a replacement for all `ubuntu-24.04-arm` package
jobs or the 22-batch orchestrator.

Current operating decision: use this as an explicitly labelled Ubuntu 26.04
AGI specialized validation lane. GitHub-hosted Ubuntu 24.04 remains the
production comparison lane, and AGI results must not be presented as Ubuntu
24.04 parity.

## Runner Identity

- Repository: `ArmDeveloperEcosystem/ecosystem-dashboard-for-arm`
- Runner name: `agi-cpu-shared`
- Runner labels: `self-hosted`, `Linux`, `ARM64`, `arm-agi-crb`,
  `ubuntu-26.04`, `neoverse-v3ae`, `agi-cpu-shared`
- Service account: `github-runner`
- Admin group: `agi-runner-admins`
- Installation directory: `/opt/actions-runner`
- Systemd service: `github-actions-runner-agi.service`
- Runner version: `2.338.2`

The service is enabled at boot, uses `NoNewPrivileges=true`, has a private
`/tmp`, and terminates the full service control group when stopped. GitHub
runner credentials are readable only by `github-runner`.

## Validated Hardware And Software

- Arm64 architecture: `aarch64`
- CPU: Arm Neoverse-V3AE, 136 cores
- OS: Ubuntu 26.04.1 LTS
- Kernel: `7.1.3-arm-agi-20261104-v1.0.0-g9c226a255e9c`
- Memory: 382 GiB
- Root storage: 1.7 TiB
- KVM access for the runner service: available
- GitHub and GitHub API network access: available
- Docker and Podman: not installed
- Passwordless package-install sudo for workflow jobs: intentionally disabled

## Evidence

- Machine identity and connectivity pilot:
  https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/actions/runs/48447010102
- Flask six-test package pilot, including secured attempt 2:
  https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/actions/runs/48447486157

The Flask workflow installed the pinned package in a temporary Python virtual
environment and passed installation, import, version, functional behavior,
native Arm64, regression-policy, and summary checks.

## Compiled Package Pilot

`libkrun` is the first compiled-package pilot for the Ubuntu 26.04 AGI lane.
It runs on a one-job ephemeral worker whose one-time label is derived from the
full reviewed pilot-branch commit SHA, not the permanent `github-runner`
service account. The label is not stored as a repository or environment
variable. Default runner labels are
disabled. A root-owned pre-job hook admits only the exact reviewed commit of
the push-triggered pilot workflow on `agi/runner-pilot`, merged by an allowlisted
operator. Any other repository, ref, event, workflow, job, actor, triggering
actor, commit, or label fails before package steps begin.

The one-job worker separates its trusted control plane from package execution.
`github-runner-libkrun-control` owns the runner binaries and GitHub registration
credentials and executes only the reviewed inline orchestration from the exact
protected-branch commit. Every compiler, package build, library load, binary
inspection, and native probe crosses a root-owned native launcher into
`github-runner-libkrun-job`. The launcher enters secure-execution mode, passes a
small allowlist of non-GitHub environment variables, drops UID, groups, and all
capabilities, sets no-new-privileges, closes inherited descriptors, and kills
any residual package-account process before returning. The package process
cannot read runner credentials, change runner binaries, use sudo, access
devices, or write GitHub command and output files. Unrelated home directories
are hidden. Reviewed Python and C probe sources are copied before package code
runs into a control-owned, package-readable input directory. The private work
root and reviewed checkout are control-owned and not package-writable, so the
package account cannot rename or replace those input and evidence boundaries.
Package artifacts remain in a package-writable temporary directory, while command evidence is
captured only in a separate control-owned results directory. Trusted steps do
not write to package-controlled paths after the first package process starts.
Every package command also passes through a root-owned output guard. The guard
pauses GitHub workflow-command parsing with a fresh random marker before the
package process starts, keeps package stdout and stderr on one ordered stream,
and resumes parsing only after that process exits. The marker is not placed in
the package environment or inherited descriptors, so package output cannot
forge GitHub output, environment, path, summary, annotation, or masking
commands. The workflow uses no third-party actions; its first trusted step fetches the
exact reviewed commit from the public repository without persisting credentials.

The worker has size-bounded private temporary storage, a read-only system view, no repository
secrets, and an ephemeral GitHub registration. The short-lived registration
token is read only from the root-owned `/run/agi-libkrun-registration-token`
file and destroyed on every preparation
exit. A reviewed native configuration launcher marks the process non-dumpable
before reading the token, drops to the runner-control account, and passes the
token through GitHub runner's supported `ACTIONS_RUNNER_INPUT_TOKEN` input rather
than a process argument. The token is therefore absent from both the root shell
command and the configuration process command line. No second process runs as
the temporary control UID during configuration. The runner consumes and removes
the input immediately. Core dumps are disabled with a hard resource limit that
survives `exec`, and `/run` is memory-backed. It expires quickly and cannot be reused after registration. No unrelated
or untrusted workload may run on the CRB during preparation. The permanent
runner is stopped before host provisioning begins.
The worker has a 45-minute hard lifetime plus CPU, memory, process, I/O, and
file-descriptor limits. Systemd declares the runner work tree and each package
directory as separate bounded tmpfs mounts with exact owners and modes. They
are created directly in the runner's `ExecStart` mount namespace, so no
privileged startup helper or `ExecStartPre` filesystem mutation is required and
the GitHub runner remains unprivileged from its first instruction. The package
scratch mount is limited to 16 GiB; the runner workspace is limited to 16 GiB;
private `/tmp` and `/var/tmp` mounts are limited to 1 GiB each. Package output
therefore cannot consume the host filesystem, and every private mount is
discarded with the worker namespace. The worker also receives a private IPC
namespace. Systemd
automatically launches a root-owned cleanup service after every exit. A
`Requires`/`After` dependency blocks the permanent runner until cleanup succeeds
after an unexpected reboot. Cleanup kills both temporary accounts, verifies that
no System V or POSIX IPC owned by the package UID remains, deletes the temporary
homes, work directory, service, hooks, launchers, and local registration state,
and only then removes the reboot gate and requests the permanent-runner restart.
The same nested-mount and ownership contract is exercised before merge by a
credential-free systemd fixture on a disposable GitHub-hosted Arm64 runner.
The persistent state marker is deleted only after all package residue has been
removed, so a failure or power loss earlier in cleanup leaves the reboot gate in
place. It writes a root-owned, read-only
cleanup certificate containing the one-time runner identity, successful IPC
verification, and the queued permanent-runner restart. The restart is queued
non-blockingly so boot ordering cannot deadlock; actual local and GitHub listener
recovery is certified later by the operator finalizer.

The exact direct Ubuntu packages are locked in
`.github/runner/agi/libkrun-packages.ubuntu-26.04.lock` and installed once by
the reviewed preparation script. Apt still resolves the signed Ubuntu archive's
transitive dependency closure; this pilot does not claim that closure is fully
locked. The package job only verifies the locked literal names and versions; it
cannot invoke apt or sudo. Rust, Cargo, source, build, and generated binaries
live under the dedicated package-account temporary directory. Immutable probe
inputs and trusted results remain under separate control-owned directories; all
three are removed with the worker. Network access remains enabled for the pinned
source, firmware, Rust, and Cargo downloads required by this bounded libkrun
pilot; this is not approval to route arbitrary package workflows to the host.
The verification uses an AGI-only helper under `.github/runner/agi/`; the
shared production apt bootstrap helper remains byte-for-byte unchanged.

The package workflow is gated by the protected `agi-runner-pilot` environment.
The branch is protected separately and the runner is registered only after the
environment deployment has been approved by the named reviewer. Self-review
and administrator bypass are disabled, and the environment contains no secrets
or variables. The one-time registration is checked and removed through the
repository runner API from an authenticated trusted workstation after each
bounded attempt; no GitHub administration credential is stored on the CRB. A
green package job is not, by itself, a completed pilot. The attempt is certified
only after local cleanup, permanent-runner recovery, and remote registration
removal have all been verified.
The production `.github/workflows/test-libkrun.yml` remains unchanged on its
GitHub-hosted Ubuntu 24.04 Arm runner. The AGI pilot uses the separate
`.github/workflows/agi-libkrun-validation.yml` workflow so specialized-lane controls
cannot alter Batch 22 or the production six-test contract.
Its five baseline tests compile pinned libkrun source, verify the native
AArch64 library and firmware, exercise context lifecycle and rejection
behavior, validate ABI/dependency closure, and compile and run a native C API
consumer. Test 6 remains an explicit regression deferral. This lane does not
claim guest boot, KVM execution, newer-version validation, or Ubuntu 24.04
parity.

## Operations

Members of `agi-runner-admins` have narrowly scoped service access:

```bash
sudo systemctl status github-actions-runner-agi.service
sudo systemctl restart github-actions-runner-agi.service
sudo journalctl -u github-actions-runner-agi.service
```

The permanent-runner administration helper
`.github/runner/agi/register-agi-runner.sh` is not invoked by the package pilot.
It records the correct Ubuntu 26.04 label and accepts a registration token only
from `/run/agi-runner-registration-token`; the token is passed through GitHub
runner's supported input environment rather than a process argument.

Do not run the service under a personal account. Do not add broad sudo access
to `github-runner`. Add another operator only after confirming that person's
actual CRB OS username.

After the local cleanup service has completed, run the certification finalizer
from an authenticated trusted workstation. It first verifies the pinned CRB has
no temporary accounts, credentials, installation, hooks, launcher, service, or
state, validates the root cleanup certificate, and checks that exactly one
`agi-cpu-shared` registration is online and idle. It then removes the offline
one-time GitHub registration. It is idempotent and refuses incomplete cleanup:

```bash
AGI_KNOWN_HOSTS_FILE=/path/to/pinned-known-hosts \
  bash .github/runner/agi/finalize-libkrun-ephemeral-runner.sh \
  agi-libkrun-<40-character-reviewed-commit-sha>
```

## Remaining Gates Before Batch Migration

1. Keep GitHub-hosted Ubuntu 24.04 as the comparison lane and reevaluate an AGI
   reimage if Ubuntu 26.04 package-manager behavior changes test semantics.
2. Validate and clean the one-job worker after every third-party package pilot.
3. Extend exact dependency locks package by package. Existing workflows that
   call `sudo apt-get` still cannot run as-is.
4. Validate one package from each execution archetype: user-space package,
   compiled package, container runtime, KVM runtime, and network service.
5. Restrict production use to reviewed workflows and protected branches, then
   migrate batches incrementally with GitHub-hosted Arm as the comparison lane.

Do not switch the global orchestrator to this runner until these gates are
reviewed and the staged parity results are green.
