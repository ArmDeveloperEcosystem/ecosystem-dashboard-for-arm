# Bounded AGI libkrun Operator Procedure

This procedure runs exactly one non-publishable `libkrun` comparison after the
reviewed implementation is merged to upstream `main`. It does not update the
dashboard, package results, batches, or global orchestrator.

Stop if any command, identity, digest, cleanup check, or approval differs from
this procedure. Do not substitute a pull-request SHA, fork, host, workflow,
runner group, or manually edited receipt.

## Roles And One-Time Controls

The run uses three roles:

- an upstream maintainer dispatches the reviewed `main` SHA;
- a CRB administrator prepares the root-owned one-job runner;
- an independent environment reviewer approves `agi-runner-pilot` only after
  the run-bound runner is online and its preparation receipt is preserved.

Before dispatch, an organization administrator must verify:

1. Runner group `ecosystem-dashboard-agi` is restricted to
   `ArmDeveloperEcosystem/ecosystem-dashboard-for-arm` and only:
   - `.github/workflows/agi-cohort-dispatch.yml`
   - `.github/workflows/agi-libkrun-validation.yml`
2. Environment `agi-runner-pilot` permits `main` only, requires an independent
   reviewer, prevents self-review, disables administrator bypass, and contains
   no secrets or variables.
3. Permanent listener `agi-cpu-shared` is online and idle. It is a control and
   recovery listener, not a package-execution identity.
4. No unrelated workload will use the CRB during preparation, execution, or
   cleanup.
5. The approved non-root CRB operator is a member of `agi-runner-admins` and
   can authenticate interactively for the root-only preparation steps. The
   group may read and execute the root-owned reviewed checkout but cannot
   modify it. Generic passwordless `sudo`, `install`, shell, and
   service-management access are forbidden. Confirm the active policy supports
   command digests and no old attester rule remains before dispatch. Preparation
   rejects an existing rule or symlink; the syntax check alone cannot establish
   actual operator access. After preparation, a CRB owner
   must install the exact digest-bound cleanup-attester rule described below;
   no other passwordless command is permitted.
6. The trusted workstation has working `gh`, `git`, `jq`, `python3`, `ssh`, and
   `scp`, organization-runner read/delete permission, and an out-of-band
   verified SSH host key for `10.118.46.33`.

Inspect owner-controlled settings before every run:

```bash
set -euo pipefail
export REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
export RUNNER_GROUP=ecosystem-dashboard-agi
export ENVIRONMENT=agi-runner-pilot

RUNNER_GROUP_ID=$(gh api \
  orgs/ArmDeveloperEcosystem/actions/runner-groups \
  --jq '.runner_groups | map(select(.name == "ecosystem-dashboard-agi")) |
    if length == 1 then .[0].id else error("runner group is not unique") end')
RUNNER_GROUP_JSON=$(gh api \
  "orgs/ArmDeveloperEcosystem/actions/runner-groups/$RUNNER_GROUP_ID")
test "$(jq -r '.visibility' <<< "$RUNNER_GROUP_JSON")" = selected
test "$(jq -r '.restricted_to_workflows' <<< "$RUNNER_GROUP_JSON")" = true
jq -e '
  (.selected_workflows | sort) ==
  ([
    "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main",
    "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-libkrun-validation.yml@refs/heads/main"
  ] | sort)
' <<< "$RUNNER_GROUP_JSON" >/dev/null
RUNNER_GROUP_REPOSITORIES=$(gh api \
  "orgs/ArmDeveloperEcosystem/actions/runner-groups/$RUNNER_GROUP_ID/repositories")
test "$(jq '.total_count' <<< "$RUNNER_GROUP_REPOSITORIES")" -eq 1
test "$(jq -r '.repositories[0].full_name' \
  <<< "$RUNNER_GROUP_REPOSITORIES")" = "$REPOSITORY"

ENVIRONMENT_JSON=$(gh api "repos/$REPOSITORY/environments/$ENVIRONMENT")
test "$(jq -r '.can_admins_bypass' <<< "$ENVIRONMENT_JSON")" = false
REVIEW_RULE=$(jq -c \
  '[.protection_rules[] | select(.type == "required_reviewers")] |
   if length == 1 then .[0] else error("reviewer rule is not unique") end' \
  <<< "$ENVIRONMENT_JSON")
test "$(jq -r '.prevent_self_review' <<< "$REVIEW_RULE")" = true
test "$(jq '.reviewers | length' <<< "$REVIEW_RULE")" -ge 1
test "$(jq -r '.deployment_branch_policy.protected_branches' \
  <<< "$ENVIRONMENT_JSON")" = false
test "$(jq -r '.deployment_branch_policy.custom_branch_policies' \
  <<< "$ENVIRONMENT_JSON")" = true
BRANCH_POLICIES=$(gh api \
  "repos/$REPOSITORY/environments/$ENVIRONMENT/deployment-branch-policies")
test "$(jq '[.branch_policies[] |
  select(.name == "main" and .type == "branch")] | length' \
  <<< "$BRANCH_POLICIES")" -eq 1
test "$(jq '.total_count' <<< "$BRANCH_POLICIES")" -eq 1
test "$(gh api "repos/$REPOSITORY/environments/$ENVIRONMENT/secrets" \
  --jq .total_count)" -eq 0
test "$(gh api "repos/$REPOSITORY/environments/$ENVIRONMENT/variables" \
  --jq .total_count)" -eq 0
```

These checks must pass exactly. A successful API request alone does not prove
that the repository and workflow restrictions are correct.

## Trusted Workstation And Dispatch

Use one trusted shell and a private directory for every local anchor. Never
store a registration token in this directory. Resolve the physical temporary
directory before dispatch: macOS commonly aliases `/tmp` and `/var`.
The token lease, acknowledgment and private preparation log below must use
the same approved non-root login as `AGI_HOST`. If your site requires a separate
administrator for promotion or preparation, stop before dispatch and arrange
a reviewed handoff. Do not share accounts or relax file permissions.

```bash
set -euo pipefail
umask 077
export REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
export AGI_HOST=github-runner-operator@10.118.46.33
export AGI_KNOWN_HOSTS_FILE="$HOME/.ssh/known_hosts"
TEMP_ROOT=$(cd -- "${TMPDIR:-/tmp}" && pwd -P)
TRUST_DIR=$(mktemp -d "${TEMP_ROOT%/}/agi-libkrun.XXXXXXXX")
export TRUST_DIR
chmod 0700 "$TRUST_DIR"

gh auth status
test -r "$AGI_KNOWN_HOSTS_FILE"
ssh-keygen -F 10.118.46.33 -f "$AGI_KNOWN_HOSTS_FILE" >/dev/null
ssh -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes "$AGI_HOST" 'bash -se' <<'CHECK_POLICY'
set -uo pipefail
operator=$(id -un)
[[ "$operator" =~ ^[a-z_][a-z0-9_-]{0,31}$ && "$operator" != root ]]
status=0
python3 -IB - /var/lib/agi-libkrun-evidence /var/lib/agi-libkrun-last-cleanup \
  /var/lib/agi-libkrun-ephemeral /opt/actions-runner-libkrun \
  /usr/local/libexec/agi-libkrun-cleanup-attester \
  /etc/sudoers.d/agi-libkrun-cleanup-attester \
  /run/agi-libkrun-plan-receipt.json /run/agi-libkrun-registration-token <<'PY' || status=1
from pathlib import Path
import stat
import sys

blocked = False
for path in map(Path, sys.argv[1:]):
    for part in (*reversed(path.parents), path):
        try:
            mode = part.lstat().st_mode
        except FileNotFoundError:
            break
        except OSError as error:
            print(f"Cannot check {part}: {error.strerror}", file=sys.stderr)
        else:
            if part != path and stat.S_ISDIR(mode):
                continue
            print(f"Prior runner state or unexpected path: {part}", file=sys.stderr)
        blocked = True
        break
if blocked:
    sys.exit("Preserve prior state for owner review; stop before dispatch.")
PY
printf '%s ALL=(root) NOPASSWD: sha256:%064d %s\n' "$operator" 0 \
  /usr/local/libexec/agi-libkrun-cleanup-attester | /usr/sbin/visudo -cf - || status=1
exit "$status"
CHECK_POLICY
```

Replace `github-runner-operator` only with the approved non-root CRB account.
Never establish host trust from an unverified `ssh-keyscan` result.
The read-only preflight checks both the lifecycle paths above and the active
policy parser. Stop on prior state (even an empty evidence directory), symlinks,
inaccessible paths or a failed probe. Do not delete anything to retry.
This early check does not replace the locked checks during preparation.
This syntax probe sends a placeholder digest to the active validator on stdin.
It installs nothing. If rejected (for example by Ubuntu 26.04's sudo-rs),
stop before dispatch and ask the CRB owner for a digest-capable configuration.
Do not switch providers, drop the checksum, or install the probe rule.

Only after all checks pass, dispatch once from the same trusted shell:

```bash
REVIEWED_SHA=$(gh api "repos/$REPOSITORY/commits/main" --jq .sha)
[[ "$REVIEWED_SHA" =~ ^[0-9a-f]{40}$ ]]
gh workflow run agi-cohort-dispatch.yml \
  --repo "$REPOSITORY" \
  --ref main \
  -f "reviewed_commit_sha=$REVIEWED_SHA"
```

Open the newly created run, confirm it is the only new dispatch for the SHA,
and record its numeric ID. Then bind that ID back to GitHub's immutable run
record:

```bash
export RUN_ID='<numeric-run-id-from-the-new-dispatch>'
[[ "$RUN_ID" =~ ^[1-9][0-9]{0,19}$ ]]
RUN_RECORD=$(gh api "repos/$REPOSITORY/actions/runs/$RUN_ID")
test "$(jq -r .event <<< "$RUN_RECORD")" = workflow_dispatch
test "$(jq -r .head_branch <<< "$RUN_RECORD")" = main
test "$(jq -r .head_sha <<< "$RUN_RECORD")" = "$REVIEWED_SHA"
test "$(jq -r .path <<< "$RUN_RECORD")" = \
  .github/workflows/agi-cohort-dispatch.yml
RUN_ATTEMPT=$(jq -r .run_attempt <<< "$RUN_RECORD")
[[ "$RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]]
```

Wait for the plan and hosted Ubuntu 24.04 reference jobs to pass. Do not create
a token or runner if either fails. The protected AGI job should remain queued.

## Exact Workstation Checkout And Plan Receipt

Create a clean workstation checkout for the exact reviewed SHA before running
any repository script:

```bash
export WORKSTATION_SOURCE="$TRUST_DIR/reviewed"
export CRB_SOURCE_DIR="/var/tmp/ecosystem-dashboard-$REVIEWED_SHA"
git clone --filter=blob:none --no-checkout \
  "https://github.com/$REPOSITORY.git" "$WORKSTATION_SOURCE"
git -C "$WORKSTATION_SOURCE" fetch --no-tags origin \
  "+refs/heads/main:refs/remotes/origin/main"
git -C "$WORKSTATION_SOURCE" fetch --no-tags --depth=1 origin "$REVIEWED_SHA"
git -C "$WORKSTATION_SOURCE" checkout --detach "$REVIEWED_SHA"
test "$(git -C "$WORKSTATION_SOURCE" rev-parse 'HEAD^{commit}')" = \
  "$REVIEWED_SHA"
git -C "$WORKSTATION_SOURCE" merge-base --is-ancestor \
  "$REVIEWED_SHA" refs/remotes/origin/main
test -z "$(git -C "$WORKSTATION_SOURCE" \
  status --porcelain=v1 --untracked-files=all)"
export OPERATOR_TOOL=\
"$WORKSTATION_SOURCE/.github/scripts/agi_operator_contract.py"
```

Download the one-day canonical plan artifact emitted by the successful plan
job and convert it to a closed receipt. Do not transcribe or source summary
text:

```bash
mkdir -m 0700 "$TRUST_DIR/plan-artifact"
gh run download "$RUN_ID" \
  --repo "$REPOSITORY" \
  --name "agi-dispatch-plan-$RUN_ID-$RUN_ATTEMPT" \
  --dir "$TRUST_DIR/plan-artifact"
export PLAN_RECEIPT="$TRUST_DIR/operator-plan-receipt.json"
python3 "$OPERATOR_TOOL" plan \
  --plan "$TRUST_DIR/plan-artifact/agi-dispatch-plan.json" \
  --checksum "$TRUST_DIR/plan-artifact/agi-dispatch-plan.json.sha256" \
  --expected-repository-sha "$REVIEWED_SHA" \
  --expected-run-id "$RUN_ID" \
  --expected-run-attempt "$RUN_ATTEMPT" \
  --runner-group-id "$RUNNER_GROUP_ID" \
  --output "$PLAN_RECEIPT"

operator_field() {
  python3 "$OPERATOR_TOOL" field --receipt "$1" --name "$2"
}
export RUNNER_LABEL=$(operator_field "$PLAN_RECEIPT" runner_label)
export RUNNER_NAME=$(operator_field "$PLAN_RECEIPT" runner_name)
test "$RUNNER_LABEL" = \
  "agi-libkrun-$REVIEWED_SHA-r$RUN_ID-a$RUN_ATTEMPT"
[[ "$RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ ]]
test "${#RUNNER_NAME}" -le 64
```

## Exact CRB Checkout And Token Staging

Open an authenticated shell as the approved non-root CRB administrator. Copy
only the validated `REVIEWED_SHA` value from the workstation, then create the
exact clean checkout:

```bash
set -euo pipefail
umask 077
export REVIEWED_SHA='<validated-40-character-main-sha>'
export SOURCE_DIR="/var/tmp/ecosystem-dashboard-$REVIEWED_SHA"
export AGI_OPERATOR_GROUP=agi-runner-admins
getent group "$AGI_OPERATOR_GROUP" >/dev/null
id -nG | tr ' ' '\n' | grep -Fx "$AGI_OPERATOR_GROUP" >/dev/null
test ! -e "$SOURCE_DIR"
git clone --filter=blob:none --no-checkout \
  https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm.git \
  "$SOURCE_DIR"
git -C "$SOURCE_DIR" fetch --no-tags --depth=1 origin "$REVIEWED_SHA"
git -C "$SOURCE_DIR" checkout --detach "$REVIEWED_SHA"
test "$(git -C "$SOURCE_DIR" rev-parse 'HEAD^{commit}')" = "$REVIEWED_SHA"
test -z "$(git -C "$SOURCE_DIR" \
  status --porcelain=v1 --untracked-files=all)"
sudo chown -R root:"$AGI_OPERATOR_GROUP" "$SOURCE_DIR"
sudo chmod -R u=rwX,g=rX,o= "$SOURCE_DIR"
test "$(stat -c '%U:%G:%a' "$SOURCE_DIR")" = \
  "root:$AGI_OPERATOR_GROUP:750"
WRITABLE_PATH=$(find "$SOURCE_DIR" -xdev -perm /0022 -print -quit)
test -z "$WRITABLE_PATH"
test -x \
  "$SOURCE_DIR/.github/runner/agi/lease-libkrun-registration-token.sh"
test -r \
  "$SOURCE_DIR/.github/runner/agi/stage-libkrun-registration-token.py"
```

Back on the trusted workstation, stage the plan receipt at a randomly created
remote path. It contains no secret. The CRB administrator promotes it to a
fixed root-owned memory path before parsing it:

```bash
REMOTE_PLAN_STAGE=$(ssh -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes "$AGI_HOST" \
  'umask 077; mktemp /dev/shm/agi-plan.XXXXXXXX')
[[ "$REMOTE_PLAN_STAGE" =~ ^/dev/shm/agi-plan\.[A-Za-z0-9]+$ ]]
scp -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes \
  "$PLAN_RECEIPT" "$AGI_HOST:$REMOTE_PLAN_STAGE"
```

In the CRB-administrator shell:

```bash
export REMOTE_PLAN_STAGE='<exact-random-path-returned-by-mktemp>'
[[ "$REMOTE_PLAN_STAGE" =~ ^/dev/shm/agi-plan\.[A-Za-z0-9]+$ ]]
test -f "$REMOTE_PLAN_STAGE" && test ! -L "$REMOTE_PLAN_STAGE"
sudo install -m 0444 -o root -g root -- \
  "$REMOTE_PLAN_STAGE" /run/agi-libkrun-plan-receipt.json
rm -f -- "$REMOTE_PLAN_STAGE"
export CRB_PLAN_RECEIPT=/run/agi-libkrun-plan-receipt.json
export CRB_OPERATOR_TOOL="$SOURCE_DIR/.github/scripts/agi_operator_contract.py"
crb_field() {
  python3 "$CRB_OPERATOR_TOOL" field --receipt "$1" --name "$2"
}
test "$(crb_field "$CRB_PLAN_RECEIPT" repository_sha)" = "$REVIEWED_SHA"
export RUNNER_LABEL=$(crb_field "$CRB_PLAN_RECEIPT" runner_label)
export RUNNER_NAME=$(crb_field "$CRB_PLAN_RECEIPT" runner_name)
export RUN_ID=$(crb_field "$CRB_PLAN_RECEIPT" run_id)
export RUN_ATTEMPT=$(crb_field "$CRB_PLAN_RECEIPT" run_attempt)
export PLAN_DIGEST=$(crb_field "$CRB_PLAN_RECEIPT" plan_digest)
export MANIFEST_DIGEST=$(crb_field "$CRB_PLAN_RECEIPT" manifest_digest)
export AGI_WORKFLOW_DIGEST=$(crb_field \
  "$CRB_PLAN_RECEIPT" agi_workflow_sha256)
export TEST_SCOPE_DIGEST=$(crb_field \
  "$CRB_PLAN_RECEIPT" test_scope_sha256)
export RUNNER_GROUP_ID=$(crb_field "$CRB_PLAN_RECEIPT" runner_group_id)
```

On the trusted workstation, mint one short-lived organization registration
token and stream it into a reviewed remote lease. The lease keeps its cleanup
trap alive until the CRB administrator acknowledges root-owned promotion. The
token never appears in a command argument, file on the workstation, log, or
shared path:

```bash
export TOKEN_LEASE_ID=$(python3 -c \
  'import secrets; print(secrets.token_urlsafe(24))')
[[ "$TOKEN_LEASE_ID" =~ ^[A-Za-z0-9_-]{16,64}$ ]]
export TOKEN_STAGE_OUTPUT="$TRUST_DIR/token-stage-path"
export TOKEN_LEASE_ERROR="$TRUST_DIR/token-lease-error.log"
export TOKEN_LEASE_PID=
cleanup_token_lease_process() {
  local original_status=$? cleanup_status=0
  if [[ -n "${TOKEN_LEASE_PID:-}" ]]; then
    if kill -0 "$TOKEN_LEASE_PID" 2>/dev/null; then
      kill -TERM "$TOKEN_LEASE_PID" 2>/dev/null || cleanup_status=1
    fi
    wait "$TOKEN_LEASE_PID" 2>/dev/null || cleanup_status=1
  fi
  trap - EXIT
  if ((cleanup_status != 0)); then
    echo "Token lease cleanup did not complete successfully." >&2
  fi
  if ((original_status != 0)); then
    exit "$original_status"
  fi
  exit "$cleanup_status"
}
trap cleanup_token_lease_process EXIT
trap 'exit 1' HUP INT TERM
(
  gh api --method POST \
    orgs/ArmDeveloperEcosystem/actions/runners/registration-token | \
    jq -erj '
      if (.token | type) == "string" and
        (.token | test("^[!-~]{20,1023}$"))
      then .token
      else error("invalid runner registration token")
      end
    ' | \
    ssh \
    -o BatchMode=yes -o IdentitiesOnly=yes \
    -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
    -o StrictHostKeyChecking=yes "$AGI_HOST" \
    "'$CRB_SOURCE_DIR/.github/runner/agi/lease-libkrun-registration-token.sh' '$TOKEN_LEASE_ID'"
) > "$TOKEN_STAGE_OUTPUT" 2> "$TOKEN_LEASE_ERROR" &
TOKEN_LEASE_PID=$!
for ((attempt = 0; attempt < 30; attempt += 1)); do
  if [[ -s "$TOKEN_STAGE_OUTPUT" ]]; then
    break
  fi
  if ! kill -0 "$TOKEN_LEASE_PID" 2>/dev/null; then
    set +e
    wait "$TOKEN_LEASE_PID"
    TOKEN_LEASE_STATUS=$?
    set -e
    TOKEN_LEASE_PID=
    cat "$TOKEN_LEASE_ERROR" >&2
    echo "Token lease exited with status $TOKEN_LEASE_STATUS." >&2
    exit 1
  fi
  sleep 1
done
test -s "$TOKEN_STAGE_OUTPUT"
test "$(wc -l < "$TOKEN_STAGE_OUTPUT" | tr -d ' ')" -eq 1
export TOKEN_STAGE=$(cat "$TOKEN_STAGE_OUTPUT")
[[ "$TOKEN_STAGE" =~ \
  ^/dev/shm/agi-libkrun-[0-9]+-[A-Za-z0-9_-]+/registration-token$ ]]
```

Immediately copy `TOKEN_STAGE` and `TOKEN_LEASE_ID` into the CRB-administrator
shell, verify the private lease, and promote the token. The remote lease owns
stage removal; this shell removes it only on a failed promotion:

```bash
export TOKEN_STAGE='<exact-path-returned-by-the-reviewed-staging-helper>'
export TOKEN_LEASE_ID='<exact-random-lease-id-from-the-trusted-workstation>'
[[ "$TOKEN_STAGE" =~ \
  ^/dev/shm/agi-libkrun-[0-9]+-[A-Za-z0-9_-]+/registration-token$ ]]
[[ "$TOKEN_LEASE_ID" =~ ^[A-Za-z0-9_-]{16,64}$ ]]
TOKEN_STAGE_DIR=${TOKEN_STAGE%/registration-token}
TOKEN_LEASE_FILE="/dev/shm/agi-libkrun-lease-$(id -u)-$TOKEN_LEASE_ID"
TOKEN_ACK_FILE="$TOKEN_LEASE_FILE.promoted"
ROOT_TOKEN=/run/agi-libkrun-registration-token
ROOT_TOKEN_ID=
promoted_token_matches() {
  [[ "$ROOT_TOKEN_ID" == 0:0:600:1:* && -f "$ROOT_TOKEN" && ! -L "$ROOT_TOKEN" \
    && "$(stat -c '%u:%g:%a:%h:%d:%i' -- "$ROOT_TOKEN")" == "$ROOT_TOKEN_ID" ]]
}
cleanup_promoted_token() {
  if [[ ! -e "$ROOT_TOKEN" && ! -L "$ROOT_TOKEN" ]]; then
    return 0
  fi
  if ! promoted_token_matches; then
    echo "Unconfirmed root token identity; stop for owner review." >&2
    return 1
  fi
  sudo rm -f -- "$ROOT_TOKEN"
}
cleanup_failed_promotion() {
  local original_status=$? cleanup_status=0
  rm -f -- "$TOKEN_ACK_FILE" || cleanup_status=1
  if ! python3 \
    "$SOURCE_DIR/.github/runner/agi/stage-libkrun-registration-token.py" \
    --cleanup-lease --missing-ok --lease-file "$TOKEN_LEASE_FILE" \
    >/dev/null 2>&1; then
    cleanup_status=1
  fi
  cleanup_promoted_token || cleanup_status=1
  trap - EXIT
  if ((cleanup_status != 0)); then
    echo "Token promotion cleanup did not complete successfully." >&2
  fi
  if ((original_status != 0)); then
    exit "$original_status"
  fi
  exit "$cleanup_status"
}
trap cleanup_failed_promotion EXIT
trap 'exit 1' HUP INT TERM
test -f "$TOKEN_STAGE" && test ! -L "$TOKEN_STAGE"
test "$(stat -c '%u:%a' "$TOKEN_STAGE")" = "$(id -u):600"
test "$(stat -c '%u:%a' "$TOKEN_STAGE_DIR")" = "$(id -u):700"
test -f "$TOKEN_LEASE_FILE" && test ! -L "$TOKEN_LEASE_FILE"
test "$(stat -c '%u:%a' "$TOKEN_LEASE_FILE")" = "$(id -u):600"
test "$(cat "$TOKEN_LEASE_FILE")" = "$TOKEN_STAGE"
test ! -e "$TOKEN_ACK_FILE" && test ! -L "$TOKEN_ACK_FILE"
[[ ! -e "$ROOT_TOKEN" && ! -L "$ROOT_TOKEN" ]]
sudo install -m 0600 -o root -g root -- "$TOKEN_STAGE" "$ROOT_TOKEN"
ROOT_TOKEN_ID=$(stat -c '%u:%g:%a:%h:%d:%i' -- "$ROOT_TOKEN")
promoted_token_matches
printf '%s' promoted > "$TOKEN_ACK_FILE"
chmod 0600 "$TOKEN_ACK_FILE"
test "$(stat -c '%u:%a' "$TOKEN_ACK_FILE")" = "$(id -u):600"
```

Back on the trusted workstation, require the lease to finish successfully:

```bash
set +e
wait "$TOKEN_LEASE_PID"
TOKEN_LEASE_STATUS=$?
set -e
TOKEN_LEASE_PID=
if ((TOKEN_LEASE_STATUS != 0)); then
  cat "$TOKEN_LEASE_ERROR" >&2
  exit 1
fi
test ! -s "$TOKEN_LEASE_ERROR"
trap - EXIT HUP INT TERM
```

Then return to the same CRB-administrator shell, prove that the lease removed
the stage, and narrow the remaining trap to the root-owned copy:

```bash
test ! -e "$TOKEN_STAGE" && test ! -L "$TOKEN_STAGE"
test ! -e "$TOKEN_STAGE_DIR" && test ! -L "$TOKEN_STAGE_DIR"
test ! -e "$TOKEN_LEASE_FILE" && test ! -L "$TOKEN_LEASE_FILE"
test ! -e "$TOKEN_ACK_FILE" && test ! -L "$TOKEN_ACK_FILE"
cleanup_root_token() {
  local original_status=$?
  trap - EXIT
  if ! cleanup_promoted_token; then
    echo "Root-owned registration token cleanup failed." >&2
    exit 1
  fi
  exit "$original_status"
}
trap cleanup_root_token EXIT
trap 'exit 1' HUP INT TERM
unset TOKEN_STAGE TOKEN_STAGE_DIR TOKEN_LEASE_FILE TOKEN_ACK_FILE
```

If promotion fails, the lease cleans the stage. The shell traps remove only
the root copy whose owner, group, mode, link count, device and inode match
the promotion record. If that record is missing or differs, stop for owner
review. Never inspect the token contents, replace the file or reuse the token.

## Prepare And Validate The One-Job Runner

In the CRB-administrator shell, capture all non-secret preparation output to a
private log while preserving the preparation exit status:

```bash
export PREPARATION_LOG=\
"$HOME/agi-libkrun-preparation-$RUN_ID-$RUN_ATTEMPT.log"
( set -o noclobber; : > "$PREPARATION_LOG" )
chmod 0600 "$PREPARATION_LOG"
set -o pipefail
promoted_token_matches
sudo "$SOURCE_DIR/.github/runner/agi/prepare-libkrun-ephemeral-runner.sh" \
  /run/agi-libkrun-registration-token \
  "$RUNNER_LABEL" \
  "$REVIEWED_SHA" \
  "$RUN_ID" \
  "$RUN_ATTEMPT" \
  "$PLAN_DIGEST" \
  "$MANIFEST_DIGEST" \
  "$AGI_WORKFLOW_DIGEST" \
  "$TEST_SCOPE_DIGEST" \
  "$RUNNER_GROUP_ID" | tee "$PREPARATION_LOG"
[[ ! -e "$ROOT_TOKEN" && ! -L "$ROOT_TOKEN" ]]
trap - EXIT HUP INT TERM
unset ROOT_TOKEN ROOT_TOKEN_ID
chmod 0400 "$PREPARATION_LOG"
```

Back on the trusted workstation, retrieve and validate that log against the
plan receipt:

```bash
export PREPARATION_LOG="$TRUST_DIR/preparation.log"
scp -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes \
  "$AGI_HOST:agi-libkrun-preparation-$RUN_ID-$RUN_ATTEMPT.log" \
  "$PREPARATION_LOG"
chmod 0400 "$PREPARATION_LOG"
export PREPARATION_RECEIPT="$TRUST_DIR/operator-preparation-receipt.json"
python3 "$OPERATOR_TOOL" preparation \
  --log "$PREPARATION_LOG" \
  --plan-receipt "$PLAN_RECEIPT" \
  --output "$PREPARATION_RECEIPT"
test "$(operator_field "$PREPARATION_RECEIPT" runner_label)" = \
  "$RUNNER_LABEL"
test "$(operator_field "$PREPARATION_RECEIPT" runner_name)" = \
  "$RUNNER_NAME"
ssh -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes "$AGI_HOST" \
  "rm -f -- 'agi-libkrun-preparation-$RUN_ID-$RUN_ATTEMPT.log'"
```

In the CRB-administrator shell, install one digest-bound sudoers rule for the
reviewed attester. Replace the operator placeholder with the same approved
non-root login used in `AGI_HOST`, not the administrator's login.

```bash
export ATTESTER=/usr/local/libexec/agi-libkrun-cleanup-attester
export ATTESTER_SUDOERS=/etc/sudoers.d/agi-libkrun-cleanup-attester
export OPERATOR_USER='<approved-operator-login>'
[[ "$OPERATOR_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]
test "$(id -u "$OPERATOR_USER")" -gt 0
id -nG "$OPERATOR_USER" | tr ' ' '\n' | grep -Fx agi-runner-admins >/dev/null
test ! -e "$ATTESTER_SUDOERS"
test ! -L "$ATTESTER_SUDOERS"
export SOURCE_ATTESTER=\
"$SOURCE_DIR/.github/runner/agi/attest-agi-cleanup.sh"
test -f "$SOURCE_ATTESTER" && test -f "$ATTESTER"
SOURCE_ATTESTER_SHA256=$(sha256sum "$SOURCE_ATTESTER")
SOURCE_ATTESTER_SHA256=${SOURCE_ATTESTER_SHA256%%[[:space:]]*}
test "$(sha256sum "$ATTESTER" | cut -d ' ' -f 1)" = \
  "$SOURCE_ATTESTER_SHA256"
SUDOERS_CANDIDATE=$(mktemp)
trap 'rm -f -- "$SUDOERS_CANDIDATE"' EXIT HUP INT TERM
chmod 0600 "$SUDOERS_CANDIDATE"
printf '%s ALL=(root) NOPASSWD: sha256:%s %s\n' \
  "$OPERATOR_USER" "$SOURCE_ATTESTER_SHA256" "$ATTESTER" \
  > "$SUDOERS_CANDIDATE"
visudo -cf "$SUDOERS_CANDIDATE"
sudo install -m 0440 -o root -g root -- \
  "$SUDOERS_CANDIDATE" "$ATTESTER_SUDOERS"
rm -f -- "$SUDOERS_CANDIDATE"
trap - EXIT HUP INT TERM
sudo visudo -c
```

From the trusted workstation, verify actual execution in a fresh operator
session without cached credentials. This probe does not create or retire evidence:

```bash
ssh -o BatchMode=yes -o IdentitiesOnly=yes \
  -o UserKnownHostsFile="$AGI_KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes "$AGI_HOST" 'bash -se' <<'CHECK_ATTESTER'
ATTESTER=/usr/local/libexec/agi-libkrun-cleanup-attester
sudo -n -l "$ATTESTER" >/dev/null
check=$(sudo -kn "$ATTESTER" --check-installation)
test "$check" = cleanup_attester_installation=verified
if sudo -kn true >/dev/null 2>&1; then
  echo "Generic passwordless sudo is forbidden for the AGI operator." >&2
  exit 1
fi
CHECK_ATTESTER
```

Only after the preparation receipt and sudoers rule validate, confirm the exact
run-bound runner appears once in the protected group and ask the independent
reviewer to approve the `agi-runner-pilot` deployment. In the CRB-administrator
shell, remove the root-owned plan receipt after its local and preparation
receipts are preserved:

```bash
sudo rm -f -- /run/agi-libkrun-plan-receipt.json
```

## Monitor And Preserve Comparison Inputs

Monitor the exact run. Do not rerun it or substitute another attempt:

```bash
set +e
gh run watch "$RUN_ID" --repo "$REPOSITORY" --exit-status
RUN_RESULT=$?
set -e
RUN_RECORD=$(gh api "repos/$REPOSITORY/actions/runs/$RUN_ID")
test "$(jq -r .run_attempt <<< "$RUN_RECORD")" = "$RUN_ATTEMPT"
export RUN_CONCLUSION=$(jq -r .conclusion <<< "$RUN_RECORD")
case "$RUN_CONCLUSION" in
  success)
    test "$RUN_RESULT" -eq 0
    ;;
  action_required|cancelled|failure|neutral|skipped|stale|timed_out)
    test "$RUN_RESULT" -ne 0
    ;;
  *)
    echo "The exact run has no supported terminal conclusion." >&2
    exit 1
    ;;
esac
```

For a successful run only, copy the comparison-bundle SHA-256 from the
`verify-bindings` job summary and validate its form. It is the independent
expected digest:

```bash
if [[ "$RUN_CONCLUSION" == success ]]; then
  export EXPECTED_BUNDLE_SHA256=\
'<digest-from-protected-verify-bindings-summary>'
  [[ "$EXPECTED_BUNDLE_SHA256" =~ ^[0-9a-f]{64}$ ]]
  mkdir -m 0700 "$TRUST_DIR/comparison-input"
  gh run download "$RUN_ID" \
    --repo "$REPOSITORY" \
    --name "agi-comparison-input-$RUN_ID-$RUN_ATTEMPT" \
    --dir "$TRUST_DIR/comparison-input"
fi
```

Keep the downloaded JSON and checksum sidecar. Do not treat the downloaded
sidecar alone as the independent expected digest. An unsuccessful run has no
comparison bundle and must never be given an expected bundle digest.

## Cleanup And Finalization Receipts

Run the finalizer only from the exact workstation checkout. Read every input
from a validated receipt rather than summary text or shell source files:

```bash
export RUNNER_REGISTRATION_ID=$(operator_field \
  "$PREPARATION_RECEIPT" runner_registration_id)
export ENROLLMENT_RECEIPT_SHA256=$(operator_field \
  "$PREPARATION_RECEIPT" enrollment_receipt_sha256)
export HOST_IDENTITY_DIGEST=$(operator_field \
  "$PREPARATION_RECEIPT" host_identity_digest)
export SOURCE_CLEANUP_CERTIFICATE_ANCHOR=$(operator_field \
  "$PREPARATION_RECEIPT" source_cleanup_certificate_anchor)
export PLAN_DIGEST=$(operator_field "$PLAN_RECEIPT" plan_digest)
export MANIFEST_DIGEST=$(operator_field "$PLAN_RECEIPT" manifest_digest)
export AGI_WORKFLOW_DIGEST=$(operator_field \
  "$PLAN_RECEIPT" agi_workflow_sha256)
export TEST_SCOPE_DIGEST=$(operator_field \
  "$PLAN_RECEIPT" test_scope_sha256)
export AGI_CLEANUP_ATTESTATION_OUTPUT=\
"$TRUST_DIR/agi-cleanup-attestation-$RUN_ID-$RUN_ATTEMPT.json"
export FINALIZATION_LOG="$TRUST_DIR/finalization.log"

set -o pipefail
"$WORKSTATION_SOURCE/.github/runner/agi/finalize-libkrun-ephemeral-runner.sh" \
  "$RUNNER_LABEL" \
  "$RUNNER_REGISTRATION_ID" \
  "$RUNNER_GROUP_ID" \
  "$ENROLLMENT_RECEIPT_SHA256" \
  "$HOST_IDENTITY_DIGEST" \
  "$SOURCE_CLEANUP_CERTIFICATE_ANCHOR" \
  "$RUN_ID" \
  "$RUN_ATTEMPT" \
  "$PLAN_DIGEST" \
  "$MANIFEST_DIGEST" \
  "$AGI_WORKFLOW_DIGEST" \
  "$TEST_SCOPE_DIGEST" \
  "$AGI_HOST" | tee "$FINALIZATION_LOG"
chmod 0400 "$FINALIZATION_LOG"

export FINALIZATION_RECEIPT="$TRUST_DIR/operator-lifecycle-receipt.json"
if [[ "$RUN_CONCLUSION" == success ]]; then
  python3 "$OPERATOR_TOOL" finalization \
    --log "$FINALIZATION_LOG" \
    --plan-receipt "$PLAN_RECEIPT" \
    --preparation-receipt "$PREPARATION_RECEIPT" \
    --cleanup-attestation "$AGI_CLEANUP_ATTESTATION_OUTPUT" \
    --expected-bundle-sha256 "$EXPECTED_BUNDLE_SHA256" \
    --output "$FINALIZATION_RECEIPT"
  test "$(operator_field "$FINALIZATION_RECEIPT" status)" = verified
else
  python3 "$OPERATOR_TOOL" cleanup-only \
    --log "$FINALIZATION_LOG" \
    --plan-receipt "$PLAN_RECEIPT" \
    --preparation-receipt "$PREPARATION_RECEIPT" \
    --cleanup-attestation "$AGI_CLEANUP_ATTESTATION_OUTPUT" \
    --run-conclusion "$RUN_CONCLUSION" \
    --output "$FINALIZATION_RECEIPT"
  test "$(operator_field "$FINALIZATION_RECEIPT" status)" = \
    cleanup-verified-no-comparison
fi
test "$(operator_field "$FINALIZATION_RECEIPT" publishable)" = false
```

The finalizer verifies permanent-listener recovery, obtains root-owned cleanup
attestation through the narrow command, removes or proves automatic removal of
the exact ephemeral registration, and retires remote evidence only after the
attestation is preserved locally. After the receipt validates, the CRB owner
must remove the now-unused sudoers rule and revalidate sudoers:

```bash
sudo rm -f -- /etc/sudoers.d/agi-libkrun-cleanup-attester
sudo visudo -c
```

## Offline Evidence Finalization

Complete this step within 24 hours of cleanup. Create a new output directory;
never reuse or replace an existing one:

```bash
test "$RUN_CONCLUSION" = success
test "$(operator_field "$FINALIZATION_RECEIPT" status)" = verified
export CLEANUP_ATTESTATION_SHA256=$(operator_field \
  "$FINALIZATION_RECEIPT" cleanup_attestation_sha256)
export SOURCE_CLEANUP_CERTIFICATE_SHA256=$(operator_field \
  "$FINALIZATION_RECEIPT" source_cleanup_certificate_sha256)
test "$(operator_field "$FINALIZATION_RECEIPT" expected_bundle_sha256)" = \
  "$EXPECTED_BUNDLE_SHA256"

OUTPUT_PARENT=$(mktemp -d "${TEMP_ROOT%/}/agi-final.XXXXXXXX")
chmod 0700 "$OUTPUT_PARENT"
OUTPUT_DIRECTORY="$OUTPUT_PARENT/evidence"

python3 "$WORKSTATION_SOURCE/.github/scripts/agi_finalize_evidence.py" \
  --bundle "$TRUST_DIR/comparison-input/agi-comparison-input-bundle.json" \
  --bundle-sha256 \
    "$TRUST_DIR/comparison-input/agi-comparison-input-bundle.json.sha256" \
  --cleanup-attestation "$AGI_CLEANUP_ATTESTATION_OUTPUT" \
  --output-directory "$OUTPUT_DIRECTORY" \
  --expected-bundle-sha256 "$EXPECTED_BUNDLE_SHA256" \
  --expected-cleanup-attestation-sha256 "$CLEANUP_ATTESTATION_SHA256" \
  --expected-host-identity-sha256 "$HOST_IDENTITY_DIGEST" \
  --expected-runner-registration-id "$RUNNER_REGISTRATION_ID" \
  --expected-runner-group-id "$RUNNER_GROUP_ID" \
  --expected-enrollment-receipt-sha256 "$ENROLLMENT_RECEIPT_SHA256" \
  --expected-source-cleanup-certificate-anchor \
    "$SOURCE_CLEANUP_CERTIFICATE_ANCHOR" \
  --expected-source-cleanup-certificate-sha256 \
    "$SOURCE_CLEANUP_CERTIFICATE_SHA256" \
  --expected-repository-sha "$REVIEWED_SHA" \
  --expected-run-id "$RUN_ID" \
  --expected-run-attempt "$RUN_ATTEMPT" \
  --expected-plan-sha256 "$PLAN_DIGEST" \
  | tee "$TRUST_DIR/evidence-receipt.json"
```

Require exactly:

- `agi-sidecar-evidence.json`
- `agi-comparison.json`
- `agi-finalization-manifest.json`

The evidence and comparison must remain `publishable:false`. Do not copy them
into dashboard result data or use them to change an Arm compatibility claim.

## Failure Recovery

- **Plan or Ubuntu reference failure:** do not create a token or runner. Fix by
  reviewed code change and start a new run.
- **Token-stage interruption:** remove only the exact private stage returned by
  the reviewed helper. Mint a new token; never reuse the old one.
- **Before registration:** ordinary errors and handled interrupts use local
  rollback. Before the recovery gate is armed, rollback checks that its
  cleanup unit is inactive without stopping it: stopping a required unit can
  also stop the shared listener. After successful rollback, confirm the
  permanent listener is online and idle. If token cleanup, state removal or
  any rollback step fails, stop for CRB owner review. Preserve the private
  log and both service journals.
  Do not approve the deployment or retry preparation.
- **Registration attempted, readiness unconfirmed:** the registration request
  may have succeeded even if the client failed or `.runner` is absent.
  The root-only marker in `/var/lib/agi-libkrun-ephemeral` transitions from
  `before-registration` to `registration-pending` before configuration.
  Only successful readiness reporting permits `restart-shared-runner`.
  Until then automatic cleanup can stop the worker but must retain the gate,
  files and accounts. Preserve the private log, enrollment evidence and journals
  in place. Keep the host isolated. Require separately reviewed recovery by
  the CRB and organization owners to reconcile the exact registration and run
  attempt. Never create or rename a marker, synthesize a receipt, delete a
  registration, or retry preparation to recover a missing receipt.
- **Readiness reported but log or receipt unavailable:** stop for the same
  owner review. A service marker is not an operator receipt. Never approve
  the deployment or run the finalizer without the original validated anchors.
- **Local registration after a job:** the ephemeral listener may remove
  `.runner` itself. Cleanup accepts absence only after readiness, verified
  root admission and enrollment, a matching host and boot, an admitted job's
  completion hook, a clean systemd listener exit and removal of local runner
  credentials. Both completion signals must match the enrollment receipt
  digest. Completion is not a successful test result or proof of remote
  deregistration. A malformed, linked or conflicting file still blocks cleanup.
  Never create or repair these signals by hand.
- **Cancellation or timeout:** do not restart the permanent listener manually.
  Wait for successful `github-actions-runner-libkrun-cleanup.service` completion.
  Only on the original boot, with all original anchors still valid, run the
  finalizer for the exact run attempt and create a `cleanup-only` receipt. Do
  not download, synthesize, compare, or finalize evidence for that run.
- **Cleanup failure:** keep the CRB isolated, preserve `/var/lib` evidence and
  service logs, and do not delete accounts, files, registrations, or evidence
  by hand. Repair through a separately reviewed cleanup change.
- **Finalizer failure:** preserve all local and remote anchors. Do not rerun
  preparation. Only retry finalization if neither the local nor remote attestation
  was written and all original inputs are still valid. Otherwise stop for
  reviewed recovery; never overwrite an attestation or reset a failed service
  to make a check pass. Retain the exact digest-bound sudoers rule
  until a finalization or cleanup-only receipt validates; remove it immediately
  afterward.
- **Any identity, receipt, or digest mismatch:** stop. Never edit evidence or a
  receipt to make it pass.

Useful read-only diagnostics:

```bash
sudo systemctl --no-pager --full status \
  github-actions-runner-libkrun.service \
  github-actions-runner-libkrun-cleanup.service \
  github-actions-runner-agi.service
sudo journalctl --no-pager \
  -u github-actions-runner-libkrun.service \
  -u github-actions-runner-libkrun-cleanup.service \
  -u github-actions-runner-agi.service
```

Do not start `github-actions-runner-agi.service` manually while cleanup is
failed or unverified.

### Cancelled before assignment, previous boot

After a reboot, **stop normal finalization**. The original boot cannot be
attested from this boot, even within the freshness window. Do not replay a
boot ID, move evidence, remove a registration or start a replacement. The
following diagnostic is **not** a cleanup-only receipt or authorization.

From a separate reviewed checkout containing the diagnostic, use the original
private `TRUST_DIR` and its unchanged receipts. Never update the original
checkout. Capture fresh, unmodified responses in a new private directory:

```bash
set -euo pipefail
umask 077
tool=.github/scripts/agi_operator_contract.py
plan="${TRUST_DIR:?}/operator-plan-receipt.json"
prep="$TRUST_DIR/operator-preparation-receipt.json"
field() { python3 -IB "$tool" field --receipt "$plan" --name "$1"; }
run="repos/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/actions/runs/$(field run_id)"
attempt=$(field run_attempt)
org=orgs/ArmDeveloperEcosystem/actions
group="$org/runner-groups/$(field runner_group_id)"
review=$(mktemp -d "$TRUST_DIR/review.XXXXXXXX")
get() { gh api --hostname github.com --method GET "$1" > "$review/$2.json"; }
get "$run" run
get "$run/attempts/$attempt/jobs?per_page=100" jobs
get "$group" group
get "$group/repositories?per_page=100" repositories
get "$group/runners?per_page=100" group-runners
get "$org/runners?per_page=100" org-runners
python3 -IB "$tool" review-cancelled \
  --plan-receipt "$plan" --preparation-receipt "$prep" \
  --run "$review/run.json" --jobs "$review/jobs.json" \
  --group "$review/group.json" --repositories "$review/repositories.json" \
  --group-runners "$review/group-runners.json" --org-runners "$review/org-runners.json"
```

This covers only the four-job libkrun dispatcher with a passed reference,
unassigned cancelled jobs, and a unique offline idle registration. Stop on any
error, including incomplete pages. A match means **owner review required**.
Files cannot prove their own source, freshness or the absence of host activity.
If neither inventory shows the registration, preserve the original records and
ask the owner to reconcile the disappearance using the previous snapshots
and, where available, GitHub audit history. A 404
alone does not distinguish deletion from lost visibility. Do not retry deletion,
start a replacement or treat an absent registration as a cleanup receipt.

1. Have the CRB owner reconcile hardware inventory, boot history and the
   original protected enrollment and cleanup records against the operator
   anchors. Inspect the previous boot's service journals for admission, work
   or failures. Preserve records in place. The certificate anchor is not a
   file checksum.
2. Independently check current services, processes, accounts, groups, mounts,
   credentials and workspace residue. Confirm the permanent listener is unique,
   online and idle. Verify group access and both inventories directly with the
   organization owner. Resolve any ambiguity before considering retirement.
3. Require a separately reviewed recovery change for this exact registration.
   Refresh all checks before action and verify removal in both inventories
   afterward. A cancelled attempt never yields a comparison or dashboard result.
   Resume only with clean state, verified policy and a new approved attempt.
