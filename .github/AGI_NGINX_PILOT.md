# NGINX 1.20.1 AGI pilot

This pilot tests one package on the existing Ubuntu 26.04 Arm AGI host. It follows
the isolated one-job runner pattern from the libkrun pilot on `agi/runner-pilot`.
It is separate from `.github/workflows/test-nginx.yml` and does not update catalog
metadata, publish dashboard results, or run the other packages.

## Scope and expected result

The workflow builds NGINX **1.20.1** and runs these checks:

1. The installed binary exists and is executable.
2. `nginx -v` reports exactly `nginx/1.20.1`.
3. `nginx -h` supplies command-line help.
4. The built ELF binary is AArch64 on the expected Arm host.
5. NGINX validates its configuration, starts on an unused loopback port, serves
   an exact per-run HTTP response through a regex location, and shuts down cleanly.
6. The newer-version build/runtime check is **explicitly deferred**.

Success means **5 passed, 0 failed, 1 skipped**. Missing or failed baseline checks
fail the job. No TLS handshake, production configuration, load, performance, or
newer-version compatibility is claimed. OpenSSL support is compiled in, matching
the existing workflow's configure options.

Ubuntu 26.04's inspected package candidates do not include `libpcre3-dev`.
NGINX 1.20.1 predates PCRE2 support, so this pilot builds pinned PCRE **8.45** from
source using NGINX's `--with-pcre` option. See the [NGINX build documentation](https://nginx.org/en/docs/configure.html).
The NGINX and PCRE archives are verified against fixed SHA-256 values before
package execution. The PCRE digest matches the [upstream archive listing](https://sourceforge.net/projects/pcre/files/pcre/8.45/pcre-8.45.tar.bz2/download?use_mirror=cytranet).
This is a compatibility check for the chosen old baseline, not an upgrade proposal.

## Files and reuse

| File | Purpose |
| --- | --- |
| `workflows/agi-nginx-pilot.yml` | PR checks and the protected push caller |
| `workflows/agi-nginx-validation.yml` | Exact checkout, host verification, build, five checks and deferred sixth check |
| `runner/agi/build-nginx-baseline.sh` | Unprivileged source extraction, configure, build (at most eight jobs), install into temporary storage |
| `runner/agi/nginx-http-smoke.py` | Bounded HTTP startup, exact response and shutdown check |
| `runner/agi/nginx-pilot-summary.py` | Fail-closed result calculation |
| `runner/agi/nginx-packages.ubuntu-26.04.lock` | Exact host dependency versions |
| `runner/agi/*nginx*runner*.sh`, `agi-nginx-*.c`, `admit-nginx-job.sh` | Package-specific copies of the existing runner lifecycle and isolation controls |
| `runner/agi/test-nginx-*.sh`, `test-nginx-pilot.py` | Startup, namespace, capability, admission, HTTP and reporting checks |

Paths above are relative to `.github/`. The existing package version verifier is
reused unchanged. NGINX gets its own account names, directories, service names,
workflow admission rule and one-time runner label. The existing libkrun pilot and
production NGINX workflow remain unchanged.

## First AGI run

1. **Confirm the target using your own SSH login.** Read-only checks:

   ```bash
   whoami
   uname -m
   cat /etc/os-release
   lscpu
   systemctl is-active github-actions-runner-agi.service
   ```

   This implementation expects Ubuntu 26.04, `aarch64`, Neoverse-V3AE and the
   existing shared runner. If your IP points to another machine, adapt and review
   the host contract before trying preparation. SSH access alone does not grant
   runner administration or GitHub environment approval.

2. **Have maintainers review the NGINX change against `agi/runner-pilot`.** The
   PR runs foundation tests on GitHub-hosted `ubuntu-24.04-arm`; it does not run
   third-party package code on AGI. Preserve the protected `agi-runner-pilot`
   environment. Admission currently allows `ranimandepudi` and `pareenaverma`;
   your GitHub username would need a reviewed allowlist change before you can
   initiate an admitted run. Your SSH username and GitHub username are separate.

3. **Coordinate one exclusive host slot with the runner administrator.** Finish
   any libkrun job and cleanup first. Confirm the exact locked Ubuntu dependency
   versions are available on the host, its shared runner is idle, and no other
   administrator is preparing a pilot. Package installation changes host packages;
   it belongs to administrator preparation, not the package test account.

4. **Use the exact reviewed push commit.** A relevant push to `agi/runner-pilot`
   starts the caller workflow. The administrator checks out that exact full SHA
   into a clean checkout and securely provisions a short-lived registration token
   in `/run/agi-nginx-registration-token`, a root-owned regular file with mode
   `0600`. Do not put tokens into chat, command arguments, Git or logs. Following
   the existing operator process, the administrator runs:

   ```bash
   REVIEWED_SHA=<full-40-character-push-commit-sha>
   sudo bash .github/runner/agi/prepare-nginx-ephemeral-runner.sh \
     /run/agi-nginx-registration-token "agi-nginx-$REVIEWED_SHA" "$REVIEWED_SHA"
   ```

   Preparation verifies the reviewed files, stops the idle shared runner,
   installs locked dependencies, creates separate control/package accounts,
   registers the one-job runner and starts its constrained service. The token is
   removed on preparation exit. This script is not intended for an arbitrary
   machine or an unreviewed working tree.

5. **Approve and observe that exact workflow run.** The configured environment
   reviewer releases the protected job. It uses `agi-nginx-<reviewed SHA>`;
   it never targets the permanent runner directly. Record the GitHub run URL,
   attempt, commit, CPU/OS/kernel output, installed dependency versions, source
   hashes, build logs and each check result. A 35-minute job timeout and a
   45-minute service limit are ceilings, not run-time estimates.

6. **Verify cleanup before starting another package.** The existing cleanup
   pattern terminates package processes, checks IPC, removes temporary users,
   credentials and files, and requests the shared runner restart. The trusted
   operator then runs `finalize-nginx-ephemeral-runner.sh` with the same one-time
   runner name and pinned SSH known-hosts file, as described in
   [the existing pilot runbook](AGI_RUNNER_PILOT.md). This copied finalizer still
   pins the existing operator/host identity; it is not a general-purpose SSH
   command for a new personal account. It verifies recovery and removes only the
   matching offline ephemeral GitHub registration. If cleanup fails, keep the
   host out of service until the administrator resolves it.

7. **Review the result and open any evidence-backed metadata follow-up.** A
   passing Actions run does not by itself change dashboard compatibility data.
   Report failures with their stage and logs; an install or runner failure is not
   proof of an NGINX Arm incompatibility. Fix the code/dependencies through review,
   then prepare a fresh one-job runner for a retry.

## When it runs

There is no schedule or manual-dispatch trigger in this pilot. Related PRs run
foundation checks; related pushes to `agi/runner-pilot` additionally request the
protected NGINX job. A rerun still needs an admitted operator and a fresh temporary
runner for the matching SHA. This workflow does not loop over the package catalog.

## Validation and remaining target checks

The local development check built NGINX 1.20.1 with PCRE 8.45 on an Arm64 Ubuntu
26.04 Docker environment, verified the executable/version/help/ELF checks, and
ran the HTTP probe successfully as an unprivileged user. All nine Python tests
(including native HTTP integration), 43 existing package supply-chain tests,
shell checks, YAML/embedded-shell checks and C launcher compilation passed locally.

That is not an AGI hardware result. The systemd namespace and capability fixtures
must pass on the GitHub foundation runner; the exact AGI service, environment
approval, admission, workload and cleanup still require an actual protected run.
Do not run the privileged fixtures on a shared AGI machine: they are for disposable
test hosts. The new NGINX capability fixture refuses pre-existing pilot state
before registering its cleanup trap.

For local Python checks (standard library only):

```bash
python3 -B .github/runner/agi/test-nginx-pilot.py
```

Set `NGINX_TEST_BINARY` to a built NGINX binary to include the real HTTP integration
case. Without it, that one case is explicitly skipped.
