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

## Operations

Members of `agi-runner-admins` have narrowly scoped service access:

```bash
sudo systemctl status github-actions-runner-agi.service
sudo systemctl restart github-actions-runner-agi.service
sudo journalctl -u github-actions-runner-agi.service
```

Do not run the service under a personal account. Do not add broad sudo access
to `github-runner`. Add another operator only after confirming that person's
actual CRB OS username.

## Remaining Gates Before Batch Migration

1. Decide whether package parity requires an Ubuntu 24.04 image or an approved
   Ubuntu 26.04 specialized lane. The existing dashboard workflow contract
   currently targets Ubuntu 24.04 Arm.
2. Define clean job isolation for this persistent host before running broad or
   externally influenced workflows.
3. Pre-provision approved build dependencies or design a constrained install
   mechanism. Existing workflows that call `sudo apt-get` cannot run as-is.
4. Validate one package from each execution archetype: user-space package,
   compiled package, container runtime, KVM runtime, and network service.
5. Restrict production use to reviewed workflows and protected branches, then
   migrate batches incrementally with GitHub-hosted Arm as the comparison lane.

Do not switch the global orchestrator to this runner until these gates are
reviewed and the staged parity results are green.
