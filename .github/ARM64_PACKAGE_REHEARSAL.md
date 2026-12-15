# Arm64 package rehearsal

Use [Arm64 package rehearsal](workflows/arm64-package-rehearsal.yml) to
diagnose a small selection of apt packages on Ubuntu 24.04 and 26.04.
Each package and OS pair runs in its own GitHub-hosted `ubuntu-24.04-arm`
job. The Ubuntu 24.04 and 26.04 Arm64 containers provide different user
spaces, but each shares its hosted runner's kernel. A 26.04 result does
not test a native Ubuntu 26.04 kernel.

The only supported packages are the 50 baseline entries in the locked
[package manifest](scripts/rehearsal/packages.json). Enter exact, case-sensitive
slugs only. The manifest fixes the apt packages for each check, including
any `extra` tools or development headers, such as `g++` for `fltk` and
`libprotobuf-dev` for `gRPC`. These are check dependencies, not additional
baseline entries. You cannot supply arbitrary apt names, versions or extras.

This workflow does not dispatch reference batches, publish results, update
the dashboard, or establish compatibility claims.

## Run after merge

The OpenSSL entry is pinned to the corrected workflow in #1178. Until
that revision is on main, OpenSSL selection will fail the digest check.

You need permission to dispatch Actions workflows in
`ArmDeveloperEcosystem/ecosystem-dashboard-for-arm`. Wait until the workflow,
manifest and checker are merged to `main`.

**Submit one dispatch at a time.** Check Actions for an active or pending
rehearsal and wait for it to finish before starting another, including a
retry. All requests share one concurrency group. A new dispatch can replace
a pending request without cancelling the active run.

1. Open **Actions > Arm64 package rehearsal > Run workflow** upstream.
2. Select **main**. Forks, tags and other branches are excluded.
3. Enter one to five distinct slugs in **packages**, separated by single
   spaces, for example `gzip expat`. Do not include commas or quotes in the UI.
4. Select **Run workflow**. The plan validates the selection before any
   checks run. Each slug gets both OS versions, so this example creates
   four checks. At most two run at once; a failure does not cancel the others.

The equivalent CLI request is:

```bash
gh workflow run arm64-package-rehearsal.yml \
  --repo ArmDeveloperEcosystem/ecosystem-dashboard-for-arm \
  --ref main -f packages='gzip expat'
```

## Diagnose and retry

If **Validate package selection** fails, check the input against the manifest
at the run's commit. No matrix artifacts are expected for a rejected plan.
The plan verifies the SHA-256 digest of every selected workflow. Each job
rechecks its own workflow before building the image. An unreviewed change
to a selected workflow rejects the whole plan, but changes to unselected
workflows do not block the run. The safeguard tests use isolated fixtures.

For a failed check, open its package and OS job, then download the matching
artifact from the run summary within seven days:
`arm64-rehearsal-<run-id>-<attempt>-<slug>-ubuntu-<os>`. Start with
`workflow.log` for the commit and step outcomes. Check `rehearsal-setup.log`
for dependency failures and `rehearsal-check.log` alongside the package
report for check failures. Only steps that started can produce logs. If the
runner stopped before upload, use the job log in Actions.

**Duplicate status is a failure.** Each baseline check must emit exactly
one `status` value. For example, `figtree` can write `status=failed` and
then `status=passed` in the same step. Do not take the last value as a pass.
Review the step output before attributing the failure to the package or OS.

**`probe-review-required` is a failed check.** The following workflows can
report five passes without proving the named condition. Inspect `package.log`
for the evidence below. Retrying the same revision will not clear the flag.

- [gmp](workflows/test-gmp.yml): verify Test 5 found the C++ header
  `gmpxx.h`. The step also passes when the header is missing.
- [in-toto](workflows/test-in-toto.yml): verify Test 5 ran `in-toto-keygen`
  and created the key file. It also passes when the command is absent.
- [memtester](workflows/test-memtester.yml): verify the invalid argument was
  rejected. Both branches of the usage check report a pass.
- [mopac](workflows/test-mopac.yml): check the calculation output for
  `FINAL HEAT OF FORMATION`. The step can pass without that result.
- [gromacs](workflows/test-gromacs.yml): verify linkage to `libgromacs` or
  confirm a static build. The linkage check passes even when no match is found.

For a retryable failure, **start a new dispatch with only the failed
slug**. For example, if only `expat` failed, enter `expat` instead of
`gzip expat`. Both OS checks run again. Do not use **Re-run jobs**. Compare
the commit SHAs because a new dispatch uses the current upstream `main`.

## Find reference batches

The separate 966-package reference suite uses 22 workflows named
**Test All Packages (Batch N) on Arm64**. To find the batch for a package,
search the batch files for its reusable workflow, for example:

```bash
rg -n -F 'uses: ./.github/workflows/test-gzip.yml' .github/workflows/test-all-packages-batch*.yml
```

Open the corresponding batch in **Actions** to inspect existing runs.
For example, [batch 10](workflows/test-all-packages-batch10.yml) contains
`gzip` and [batch 6](workflows/test-all-packages-batch6.yml) contains `expat`.
For full-suite history, see **Test All Packages (Orchestrator) on Arm64**
and **Global Test Summary (All Batches)** separately.
