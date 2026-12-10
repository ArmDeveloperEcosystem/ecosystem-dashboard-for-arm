# AGI CRB Ubuntu 24.04 Reimage And Runner Recovery

> Status: deferred recovery option. The current approved approach keeps the CRB
> on Ubuntu 26.04 as an explicitly labelled AGI specialized validation lane.
> Use this recovery only if a future owner-approved Ubuntu 24.04 reimage is
> requested.

The dashboard package contract currently targets GitHub-hosted
`ubuntu-24.04-arm`. The AGI CRB pilot proved the hardware and runner design on
Ubuntu 26.04, but production parity requires an approved Ubuntu 24.04 AGI
image.

## Destructive Boundary

Reimaging the CRB removes local accounts, SSH keys, the existing Pareena-owned
runner, the shared runner, service configuration, and local clones. The Orbit
reservation owner must select the approved Ubuntu 24.04 image or transfer the
required controls. Do not attempt an in-place Ubuntu downgrade.

All reusable source changes and pilot evidence are preserved on the
`agi/runner-pilot` branch before reimaging.

## Recovery Order

1. Reimage the CRB with the approved Ubuntu 24.04 Arm AGI image.
2. Confirm `uname -m` is `aarch64`, `/etc/os-release` reports `24.04`, the AGI
   CPU is visible, networking works, and `/dev/kvm` exists.
3. Restore named personal accounts and SSH public keys. Do not use a shared
   root login for routine runner administration.
4. Run `bootstrap-ubuntu-24.04.sh` as root from a reviewed commit.
5. Create a short-lived repository runner registration token, transfer it as a
   mode-0600 file, and run `register-agi-runner.sh` as root.
6. Confirm `agi-cpu-shared` is online and idle with the `ubuntu-24.04` label.
7. Run the machine identity pilot and then the Flask six-test package pilot.
8. Add Sai only after confirming Sai's actual CRB OS username.
9. Keep the global orchestrator on GitHub-hosted Arm until representative
   package archetypes pass and persistent-host isolation is approved.

## Expected Runner Labels

```text
self-hosted
Linux
ARM64
arm-agi-crb
ubuntu-24.04
neoverse-v3ae
agi-cpu-shared
```

## Registration Token

Create the token from an authenticated workstation and never paste it into
Slack or commit it:

```bash
umask 077
gh api --method POST \
  repos/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/actions/runners/registration-token \
  --jq .token > /tmp/agi-runner-registration-token
```

After transferring the file to the CRB, the registration script consumes and
deletes it.
