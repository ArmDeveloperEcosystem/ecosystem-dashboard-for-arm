#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

RUNNER_VERSION=2.338.2
RUNNER_SHA256=670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945
RUNNER_USER=github-runner-libkrun-control
RUNNER_GROUP=github-runner-libkrun-control
JOB_USER=github-runner-libkrun-job
JOB_GROUP=github-runner-libkrun-job
WORK_GROUP=github-runner-libkrun-work
INSTALL_DIR=/opt/actions-runner-libkrun
SERVICE=github-actions-runner-libkrun.service
CLEANUP_SERVICE=github-actions-runner-libkrun-cleanup.service
CLEANUP_HELPER=/usr/local/libexec/agi-libkrun-cleanup
ATTESTER=/usr/local/libexec/agi-libkrun-cleanup-attester
ATTESTER_SUDOERS=/etc/sudoers.d/agi-libkrun-cleanup-attester
ADMISSION_HOOK=/usr/local/libexec/agi-libkrun-admission-hook.sh
ADMISSION_CONFIG=/etc/agi-libkrun-admission.conf
JOB_SANDBOX=/usr/local/libexec/agi-libkrun-sandbox-exec
COMMAND_GUARD=/usr/local/libexec/agi-libkrun-command-guard
SHARED_SERVICE=github-actions-runner-agi.service
SHARED_DROPIN_DIR="/etc/systemd/system/$SHARED_SERVICE.d"
SHARED_DROPIN="$SHARED_DROPIN_DIR/90-agi-libkrun-cleanup.conf"
ORGANIZATION_URL=https://github.com/ArmDeveloperEcosystem
RUNNER_GROUP_NAME=ecosystem-dashboard-agi
EXPECTED_REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
EXPECTED_WORKFLOW_REF=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main
EXPECTED_REF=refs/heads/main
EXPECTED_EVENT=workflow_dispatch
EXPECTED_JOB=test-libkrun
STATE_DIR=/var/lib/agi-libkrun-ephemeral
EVIDENCE_ROOT=/var/lib/agi-libkrun-evidence
LEGACY_CLEANUP_CERTIFICATE=/var/lib/agi-libkrun-last-cleanup
LIFECYCLE_LOCK=/run/lock/agi-libkrun-lifecycle.lock
EXPECTED_TOKEN_FILE=/run/agi-libkrun-registration-token
MACHINE_ID_FILE=/etc/machine-id
BOOT_ID_FILE=/proc/sys/kernel/random/boot_id
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# Resolve the reviewed repository layout before invoking Git as root.
REPOSITORY_ROOT=$(cd -- "$SCRIPT_DIR/../../.." && pwd -P)
LOCK_FILE="$SCRIPT_DIR/libkrun-packages.ubuntu-26.04.lock"
TOKEN_FILE=${1:-}
EPHEMERAL_LABEL=${2:-}
EXPECTED_SHA=${3:-}
EXPECTED_RUN_ID=${4:-}
EXPECTED_RUN_ATTEMPT=${5:-}
EXPECTED_PLAN_DIGEST=${6:-}
EXPECTED_MANIFEST_DIGEST=${7:-}
EXPECTED_WORKFLOW_DIGEST=${8:-}
EXPECTED_TEST_SCOPE_DIGEST=${9:-}
EXPECTED_RUNNER_GROUP_ID=${10:-}
DOWNLOAD_DIR=
ARCHIVE=
RUNNER_URL="https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this script as root from a reviewed commit." >&2
  exit 1
fi
if [[ "$#" -ne 10 || "$TOKEN_FILE" != "$EXPECTED_TOKEN_FILE" || ! -s "$TOKEN_FILE" \
  || ! -f "$TOKEN_FILE" || -L "$TOKEN_FILE" ]]; then
  printf '%s\n' \
    "Usage: $0 $EXPECTED_TOKEN_FILE agi-libkrun-<40-hex>-r<run-id>-a<attempt> <reviewed-commit-sha> \\" \
    "  <github-run-id> <github-run-attempt> <plan-sha256> <manifest-sha256> \\" \
    '  <workflow-sha256> <test-scope-sha256> <runner-group-id>' >&2
  exit 1
fi
TOKEN_STAT_FORMAT='%u:%g:%a:%h:%d:%i'
TOKEN_FILE_ID=$(stat -c "$TOKEN_STAT_FORMAT" -- "$TOKEN_FILE")
if [[ "$TOKEN_FILE_ID" != 0:0:600:1:* ]]; then
  echo "The registration-token file must be root:root, mode 0600, with one link." >&2
  exit 1
fi

# BEGIN_PREPARATION_TOKEN_CLEANUP
cleanup_token() {
  local status=0
  if [[ -e "$TOKEN_FILE" || -L "$TOKEN_FILE" ]]; then
    if [[ -L "$TOKEN_FILE" || "$(stat -c "$TOKEN_STAT_FORMAT" -- "$TOKEN_FILE")" != "$TOKEN_FILE_ID" ]]; then
      echo "Refusing to remove a substituted registration-token file." >&2
      status=1
    else
      shred --remove "$TOKEN_FILE" 2>/dev/null || rm -f "$TOKEN_FILE" || status=1
    fi
  fi
  if [[ -n "$DOWNLOAD_DIR" && -d "$DOWNLOAD_DIR" ]]; then
    rm -rf --one-file-system "$DOWNLOAD_DIR" || status=1
  fi
  return "$status"
}
# END_PREPARATION_TOKEN_CLEANUP
trap cleanup_token EXIT

if [[ ! "$EXPECTED_SHA" =~ ^[a-f0-9]{40}$ ]]; then
  echo "The reviewed commit must be a full lowercase 40-character Git SHA." >&2
  exit 1
fi
if [[ ! "$EXPECTED_RUN_ID" =~ ^[1-9][0-9]{0,19}$ ]]; then
  echo "The expected GitHub run ID must be a positive decimal integer." >&2
  exit 1
fi
if [[ ! "$EXPECTED_RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]]; then
  echo "The expected GitHub run attempt must be a positive decimal integer." >&2
  exit 1
fi
if [[ ! "$EXPECTED_RUNNER_GROUP_ID" =~ ^[1-9][0-9]{0,19}$ ]]; then
  echo "The protected runner group ID must be a positive decimal integer." >&2
  exit 1
fi
if [[ ! "$EPHEMERAL_LABEL" =~ ^agi-libkrun-[a-f0-9]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}$ \
  || "$EPHEMERAL_LABEL" != "agi-libkrun-$EXPECTED_SHA-r$EXPECTED_RUN_ID-a$EXPECTED_RUN_ATTEMPT" ]]; then
  echo "The ephemeral runner identity must bind the reviewed SHA, GitHub run ID and run attempt." >&2
  exit 1
fi
RUNNER_NAME_DIGEST=$(printf \
  'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
  "$EXPECTED_REPOSITORY" "$EXPECTED_SHA" "$EXPECTED_RUN_ID" \
  "$EXPECTED_RUN_ATTEMPT" | sha256sum)
RUNNER_NAME_DIGEST=${RUNNER_NAME_DIGEST%%[[:space:]]*}
EPHEMERAL_NAME="agi-libkrun-v1-${RUNNER_NAME_DIGEST:0:48}"
if [[ ! "$RUNNER_NAME_DIGEST" =~ ^[a-f0-9]{64}$ \
  || ! "$EPHEMERAL_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ \
  || "${#EPHEMERAL_NAME}" -gt 64 ]]; then
  echo "Unable to derive the bounded one-job runner name." >&2
  exit 1
fi
for digest in \
  "$EXPECTED_PLAN_DIGEST" "$EXPECTED_MANIFEST_DIGEST" \
  "$EXPECTED_WORKFLOW_DIGEST" "$EXPECTED_TEST_SCOPE_DIGEST"; do
  if [[ ! "$digest" =~ ^[a-f0-9]{64}$ ]]; then
    echo "Every expected plan, manifest, workflow and test-scope digest must be lowercase SHA-256." >&2
    exit 1
  fi
done
exec 9>"$LIFECYCLE_LOCK"
if ! flock -w 30 9; then
  echo "The AGI lifecycle lock remained busy for 30 seconds; refusing preparation." >&2
  exit 1
fi
if [[ -e "$LEGACY_CLEANUP_CERTIFICATE" || -L "$LEGACY_CLEANUP_CERTIFICATE" ]]; then
  echo "Legacy unretired cleanup evidence exists; refusing to erase or replace it." >&2
  exit 1
fi
if [[ -e "$EVIDENCE_ROOT" || -L "$EVIDENCE_ROOT" ]]; then
  if [[ ! -d "$EVIDENCE_ROOT" || -L "$EVIDENCE_ROOT" \
    || "$(stat -c '%U:%G:%a' "$EVIDENCE_ROOT")" != root:root:711 ]]; then
    echo "The AGI evidence root is not a trusted root-owned directory." >&2
    exit 1
  fi
  shopt -s nullglob dotglob
  evidence_entries=("$EVIDENCE_ROOT"/*)
  shopt -u nullglob dotglob
  if [[ "${#evidence_entries[@]}" -ne 0 ]]; then
    echo "Unretired AGI lifecycle evidence exists; refusing a new preparation." >&2
    exit 1
  fi
fi
if [[ ! -r "$LOCK_FILE" ]]; then
  echo "Package lock is missing: $LOCK_FILE" >&2
  exit 1
fi

git_command=(git -c "safe.directory=$REPOSITORY_ROOT" -C "$REPOSITORY_ROOT")
if [[ "$("${git_command[@]}" rev-parse HEAD)" != "$EXPECTED_SHA" ]]; then
  echo "The local checkout is not the reviewed commit $EXPECTED_SHA." >&2
  exit 1
fi
if ! "${git_command[@]}" diff --quiet || ! "${git_command[@]}" diff --cached --quiet; then
  echo "The reviewed checkout contains tracked modifications." >&2
  exit 1
fi
if [[ -n "$("${git_command[@]}" status --porcelain=v1 --untracked-files=all)" ]]; then
  echo "The reviewed checkout contains untracked files." >&2
  exit 1
fi

reviewed_paths=(
  .github/AGI_RUNNER_OPERATIONS.md
  .github/runner/agi/attest-agi-cleanup.sh
  .github/runner/agi/admit-libkrun-job.sh
  .github/runner/agi/complete-libkrun-job.sh
  .github/runner/agi/agi-libkrun-config-exec.c
  .github/runner/agi/agi-libkrun-sandbox-exec.c
  .github/runner/agi/agi-libkrun-command-guard.sh
  .github/runner/agi/cleanup-libkrun-ephemeral-runner.sh
  .github/runner/agi/finalize-libkrun-ephemeral-runner.sh
  .github/runner/agi/libkrun-packages.ubuntu-26.04.lock
  .github/runner/agi/libkrun-api-probe.py
  .github/runner/agi/libkrun-consumer.c
  .github/runner/agi/lease-libkrun-registration-token.sh
  .github/runner/agi/prepare-libkrun-ephemeral-runner.sh
  .github/runner/agi/stage-libkrun-registration-token.py
  .github/runner/agi/cohort-manifest.schema.json
  .github/runner/agi/cohorts/canary-001.yml
  .github/runner/agi/test-libkrun-runner-recovery.sh
  .github/runner/agi/test-libkrun-runner-startup.sh
  .github/runner/agi/test-libkrun-sandbox-capabilities.sh
  .github/runner/agi/test-libkrun-systemd-namespace.sh
  .github/runner/agi/test-verify-installed-packages.sh
  .github/runner/agi/verify-installed-packages.sh
  .github/scripts/agi_cohort_contract.py
  .github/scripts/agi_compare_results.py
  .github/scripts/agi_dispatch_plan.py
  .github/scripts/agi_emit_evidence.py
  .github/scripts/agi_operator_contract.py
  .github/scripts/agi_workflow_inventory.py
  .github/scripts/requirements-exact-run.txt
  .github/workflows/agi-cohort-dispatch.yml
  .github/workflows/agi-libkrun-validation.yml
  .github/workflows/test-libkrun.yml
)
for reviewed_path in "${reviewed_paths[@]}"; do
  expected_blob=$("${git_command[@]}" rev-parse "$EXPECTED_SHA:$reviewed_path")
  actual_blob=$("${git_command[@]}" hash-object --no-filters "$REPOSITORY_ROOT/$reviewed_path")
  if [[ "$actual_blob" != "$expected_blob" ]]; then
    echo "Reviewed source mismatch: $reviewed_path" >&2
    exit 1
  fi
done
bash "$SCRIPT_DIR/test-libkrun-runner-startup.sh"

# Check the active parser before stopping the shared listener or registering.
attester_digest=$(sha256sum "$SCRIPT_DIR/attest-agi-cleanup.sh")
if ! printf 'agi-probe ALL=(root) NOPASSWD: sha256:%s %s\n' \
  "${attester_digest%%[[:space:]]*}" "$ATTESTER" | /usr/sbin/visudo -cf - >/dev/null; then
  echo "Active visudo rejected the digest-bound cleanup rule; contact the CRB owner." >&2
  exit 1
fi

read_host_identity_digest() {
  local machine_id boot_id digest
  [[ -f "$MACHINE_ID_FILE" && ! -L "$MACHINE_ID_FILE" && -r "$MACHINE_ID_FILE" ]] \
    || return 1
  [[ -f "$BOOT_ID_FILE" && ! -L "$BOOT_ID_FILE" && -r "$BOOT_ID_FILE" ]] \
    || return 1
  machine_id=$(< "$MACHINE_ID_FILE")
  boot_id=$(< "$BOOT_ID_FILE")
  [[ "$machine_id" =~ ^[a-f0-9]{32}$ \
    && "$boot_id" =~ ^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$ ]] \
    || return 1
  digest=$(printf 'machine_id=%s\nboot_id=%s\n' "$machine_id" "$boot_id" | sha256sum)
  digest=${digest%%[[:space:]]*}
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
  printf '%s' "$digest"
}

# BEGIN_PROCESS_COUNT_HELPER
count_matching_processes() {
  local account=$1 pattern=$2 matches status
  if matches=$(pgrep -u "$account" -f "$pattern"); then
    printf '%s\n' "$matches" | awk 'NF { count++ } END { print count + 0 }'
    return 0
  else
    status=$?
  fi
  if [[ "$status" -eq 1 ]]; then
    printf '0\n'
    return 0
  fi
  echo "Unable to enumerate processes for account $account." >&2
  return "$status"
}
# END_PROCESS_COUNT_HELPER

HOST_IDENTITY_DIGEST=$(read_host_identity_digest) || {
  echo "Unable to bind preparation to the current AGI host and boot." >&2
  exit 1
}

# shellcheck source=/dev/null
source /etc/os-release
if [[ "$ID" != ubuntu || "$VERSION_ID" != 26.04 ]]; then
  echo "Expected Ubuntu 26.04; found ${PRETTY_NAME:-unknown}." >&2
  exit 1
fi
if [[ "$(dpkg --print-architecture)" != arm64 ]]; then
  echo "Expected arm64 architecture." >&2
  exit 1
fi
# BEGIN_PREPARATION_ABSENCE
# Rollback must never remove accounts or files left by a previous attempt.
require_absent() {
  if getent "$1" "$2" >/dev/null; then
    echo "Existing $1 entry for $2; refusing preparation." >&2
    exit 1
  elif [[ $? -ne 2 ]]; then
    echo "Cannot establish absence of $1 entry for $2." >&2
    exit 1
  fi
}
for account in "$RUNNER_USER" "$JOB_USER"; do
  require_absent passwd "$account"
done
for group in "$RUNNER_GROUP" "$JOB_GROUP" "$WORK_GROUP"; do
  require_absent group "$group"
done
for path in "$INSTALL_DIR" "/home/$RUNNER_USER" "/home/$JOB_USER" "$STATE_DIR" "$ATTESTER" \
  "$ATTESTER_SUDOERS" \
  /usr/local/libexec/agi-libkrun-config-exec \
  "$ADMISSION_CONFIG" "$ADMISSION_HOOK" "$CLEANUP_HELPER" "$COMMAND_GUARD" \
  "$JOB_SANDBOX" "$JOB_SANDBOX.new" "$SHARED_DROPIN" \
  "/etc/systemd/system/$SERVICE" "/etc/systemd/system/$CLEANUP_SERVICE"; do
  if [[ -e "$path" || -L "$path" ]]; then
    echo "Existing ephemeral runner path: $path; run the reviewed cleanup first." >&2
    exit 1
  fi
done
# END_PREPARATION_ABSENCE
if systemctl is-active --quiet "$SERVICE"; then
  echo "Ephemeral runner state already exists; run the reviewed cleanup first." >&2
  exit 1
fi
if pgrep -u github-runner -f '/opt/actions-runner/bin/Runner.Worker' >/dev/null 2>&1; then
  echo "The permanent runner is executing a job; refusing to continue." >&2
  exit 1
fi
if ! systemctl is-active --quiet "$SHARED_SERVICE" \
  || ! systemctl is-enabled --quiet "$SHARED_SERVICE"; then
  echo "The permanent AGI runner must be active and enabled before preparation." >&2
  exit 1
fi
shared_listener_count=$(
  trap - ERR
  count_matching_processes \
    github-runner '^/opt/actions-runner/bin/Runner.Listener run$'
)
if [[ "$shared_listener_count" -ne 1 ]]; then
  echo "Expected one permanent AGI runner listener; found $shared_listener_count." >&2
  exit 1
fi

# BEGIN_PREPARATION_RECOVERY
# EXIT also covers explicit validation exits. Only the parent owns rollback.
cleanup_armed=false
registration_attempted=false
configured=false
listener_starting=false
interrupted=false
rollback_failed=false

rollback_error() {
  rollback_failed=true
  printf 'Preparation recovery failed: %s\n' "$*" >&2
}

rollback_step() {
  "$@" || rollback_error "$@"
}

rollback_if_safe() {
  if [[ "$rollback_failed" == false ]]; then
    rollback_step "$@"
  fi
}

stop_unconfirmed_listener() {
  if [[ "$listener_starting" == true ]]; then
    rollback_step systemctl stop "$SERVICE"
  fi
}

early_rollback() {
  local rc=$1 unit state account group cleanup_loaded=false
  if [[ -L "$STATE_DIR" || ( -e "$STATE_DIR" && ! -d "$STATE_DIR" ) \
    || ( "$cleanup_armed" == true && ! -d "$STATE_DIR" ) \
    || -e "$STATE_DIR/registration-pending" || -L "$STATE_DIR/registration-pending" \
    || -e "$STATE_DIR/restart-shared-runner" || -L "$STATE_DIR/restart-shared-runner" ]]; then
    rollback_error "unexpected preparation state path; shared restart withheld"
    exit "$rc"
  fi
  # A unit or account may not have been created yet. Only confirmed absence is benign.
  for unit in "$SERVICE" "$CLEANUP_SERVICE"; do
    if ! state=$(systemctl show --property=LoadState --value "$unit"); then
      rollback_error "cannot inspect $unit"
    elif [[ "$state" == loaded ]]; then
      if [[ "$unit" == "$CLEANUP_SERVICE" ]]; then
        cleanup_loaded=true
      fi
      # Even stopping an idle Requires= dependency can stop the shared runner.
      # Before arming, this attempt has only installed the cleanup unit.
      if [[ "$unit" == "$CLEANUP_SERVICE" && "$cleanup_armed" == false ]]; then
        if ! state=$(systemctl show --property=ActiveState --value "$unit") \
          || [[ "$state" != inactive ]]; then
          rollback_error "cannot confirm inactive cleanup unit before arming"
        fi
      else
        rollback_step systemctl stop "$unit"
      fi
    elif [[ "$state" != not-found ]]; then
      rollback_error "unexpected unit state for $unit: $state"
    fi
  done

  for account in "$JOB_USER" "$RUNNER_USER"; do
    if getent passwd "$account" >/dev/null; then
      pkill -KILL -u "$account" || [[ $? -eq 1 ]] || rollback_error "pkill $account"
      rollback_step userdel "$account"
    else
      [[ $? -eq 2 ]] || rollback_error "cannot inspect account $account"
    fi
  done
  for group in "$WORK_GROUP" "$JOB_GROUP" "$RUNNER_GROUP"; do
    if getent group "$group" >/dev/null; then
      rollback_step groupdel "$group"
    else
      [[ $? -eq 2 ]] || rollback_error "cannot inspect group $group"
    fi
  done

  # Keep the recovery gate and state intact on incomplete teardown.
  if [[ "$rollback_failed" == false ]]; then
    rollback_step rm -rf --one-file-system "$INSTALL_DIR" "/home/${RUNNER_USER:?}"
    rollback_step rm -f "/etc/systemd/system/$SERVICE" "$ADMISSION_HOOK" \
      "$ADMISSION_CONFIG" "$COMMAND_GUARD" "$JOB_SANDBOX" "$JOB_SANDBOX.new"
  fi
  if [[ -e "$EVIDENCE_ROOT" || -L "$EVIDENCE_ROOT" ]]; then
    rollback_if_safe rmdir "$EVIDENCE_ROOT"
  fi
  if [[ -d "$STATE_DIR" && ! -L "$STATE_DIR" ]]; then
    rollback_if_safe rm -f "$STATE_DIR/job-uid" "$STATE_DIR/job-account-created" \
      "$STATE_DIR/before-registration" "$STATE_DIR/restart-shared-runner"
    rollback_if_safe rmdir "$STATE_DIR"
  elif [[ -e "$STATE_DIR" || -L "$STATE_DIR" || "$cleanup_armed" == true ]]; then
    rollback_error "preparation state path changed during rollback"
  fi
  if [[ "$cleanup_loaded" == true ]]; then
    rollback_if_safe systemctl disable "$CLEANUP_SERVICE"
  fi
  rollback_if_safe rm -f "$ATTESTER" "$CLEANUP_HELPER" "/etc/systemd/system/$CLEANUP_SERVICE" "$SHARED_DROPIN"
  if [[ -d "$SHARED_DROPIN_DIR" ]]; then
    rollback_if_safe rmdir --ignore-fail-on-non-empty "$SHARED_DROPIN_DIR"
  fi
  rollback_if_safe systemctl daemon-reload
  if [[ "$cleanup_armed" == true ]]; then
    rollback_if_safe systemctl enable "$SHARED_SERVICE"
  fi
  if [[ "$rollback_failed" == true ]]; then
    echo "Early rollback incomplete; shared restart withheld. Preserve state and journals for review." >&2
  elif [[ "$cleanup_armed" == true ]]; then
    rollback_step systemctl restart "$SHARED_SERVICE"
  elif [[ "$cleanup_loaded" == true ]]; then
    # Restore the preflight state without cycling an already active listener.
    rollback_step systemctl start "$SHARED_SERVICE"
  fi
  exit "$rc"
}

recover_preparation() {
  local rc=$?
  trap - EXIT HUP INT TERM
  ((rc != 0)) || rc=1
  if ! cleanup_token; then
    rollback_error "token or download cleanup; shared restart withheld for owner review"
    stop_unconfirmed_listener
    exit "$rc"
  fi
  # A failed client may already have registered, even without local metadata.
  # Stop a possible listener while we still own the lock; ExecStopPost may
  # enqueue cleanup, but cannot authorize it without the readiness marker.
  if [[ "$registration_attempted" == true && ( "$listener_starting" == false \
    || ! -f "$STATE_DIR/restart-shared-runner" || -L "$STATE_DIR/restart-shared-runner" \
    || -e "$STATE_DIR/registration-pending" || -L "$STATE_DIR/registration-pending" ) ]]; then
    echo "Registration attempted; shared restart withheld. Preserve state for owner review." >&2
    stop_unconfirmed_listener
    exit "$rc"
  fi
  # Only the reviewed service can validate readiness and perform teardown.
  if [[ "$cleanup_armed" == true && ( "$configured" == true \
    || -e "$INSTALL_DIR/.runner" || -L "$INSTALL_DIR/.runner" \
    || ( "$interrupted" == true && ! -f "$STATE_DIR/before-registration" ) ) ]]; then
    if ! flock -u 9; then
      rollback_error "unlock lifecycle lock"
      stop_unconfirmed_listener
      exit "$rc"
    fi
    exec 9>&-
    if ! systemctl start "$CLEANUP_SERVICE"; then
      rollback_error "reviewed runner cleanup; preserve state for owner review"
    fi
    exit "$rc"
  fi
  early_rollback "$rc"
}
trap recover_preparation EXIT
trap 'interrupted=true; exit 129' HUP
trap 'interrupted=true; exit 130' INT
trap 'interrupted=true; exit 143' TERM
# END_PREPARATION_RECOVERY

install -d -m 0755 -o root -g root /usr/local/libexec
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/cleanup-libkrun-ephemeral-runner.sh" "$CLEANUP_HELPER"
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/attest-agi-cleanup.sh" "$ATTESTER"
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/admit-libkrun-job.sh" "$ADMISSION_HOOK"
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/agi-libkrun-command-guard.sh" "$COMMAND_GUARD"
install -d -m 0711 -o root -g root "$EVIDENCE_ROOT"
cat > "/etc/systemd/system/$CLEANUP_SERVICE" <<EOF
[Unit]
Description=Cleanup one-job Arm AGI libkrun runner
After=local-fs.target
Before=$SHARED_SERVICE

[Service]
Type=oneshot
ExecStart=$CLEANUP_HELPER
RemainAfterExit=no

[Install]
WantedBy=multi-user.target
EOF
install -d -m 0755 -o root -g root "$SHARED_DROPIN_DIR"
cat > "$SHARED_DROPIN" <<EOF
[Unit]
Requires=$CLEANUP_SERVICE
After=$CLEANUP_SERVICE
EOF
systemctl daemon-reload
systemctl enable "$CLEANUP_SERVICE"

install -d -m 0711 -o root -g root "$STATE_DIR"
install -m 0600 -o root -g root /dev/null "$STATE_DIR/before-registration"
cleanup_armed=true

systemctl stop "$SHARED_SERVICE"

mapfile -t packages < <(grep -Ev '^[[:space:]]*(#|$)' "$LOCK_FILE")
if [[ "${#packages[@]}" -eq 0 ]]; then
  echo "Package lock is empty." >&2
  exit 1
fi
for package_spec in "${packages[@]}"; do
  if [[ ! "$package_spec" =~ ^[a-z0-9][a-z0-9+.-]*(:[a-z0-9][a-z0-9-]*)?=[^[:space:]]+$ ]]; then
    echo "Invalid locked package specification: $package_spec" >&2
    exit 1
  fi
done

timeout --signal=TERM --kill-after=60s 600s \
  apt-get -o Acquire::Retries=3 update </dev/null
timeout --signal=TERM --kill-after=60s 1800s \
  env DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none \
  apt-get install -y --no-install-recommends "${packages[@]}" </dev/null

groupadd --system "$RUNNER_GROUP"
groupadd --system "$JOB_GROUP"
groupadd --system "$WORK_GROUP"
useradd \
  --system \
  --gid "$RUNNER_GROUP" \
  --groups "$WORK_GROUP" \
  --create-home \
  --home-dir "/home/$RUNNER_USER" \
  --shell /usr/sbin/nologin \
  --comment "One-job libkrun GitHub Actions control account" \
  "$RUNNER_USER"
useradd \
  --system \
  --gid "$JOB_GROUP" \
  --groups "$WORK_GROUP" \
  --no-create-home \
  --home-dir "$INSTALL_DIR/_work/job-home" \
  --shell /usr/sbin/nologin \
  --comment "Credential-free libkrun package execution account" \
  "$JOB_USER"
id -u "$JOB_USER" > "$STATE_DIR/job-uid"
chown root:root "$STATE_DIR/job-uid"
chmod 0600 "$STATE_DIR/job-uid"
touch "$STATE_DIR/job-account-created"
chown root:root "$STATE_DIR/job-account-created"
chmod 0600 "$STATE_DIR/job-account-created"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "/home/$RUNNER_USER"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "$INSTALL_DIR"

cc \
  -std=c11 -O2 -Wall -Wextra -Werror \
  -fPIE -pie -Wl,-z,relro,-z,now,-z,noexecstack \
  "$SCRIPT_DIR/agi-libkrun-sandbox-exec.c" \
  -o "$JOB_SANDBOX.new"
install -m 0755 -o root -g root "$JOB_SANDBOX.new" "$JOB_SANDBOX"
rm -f "$JOB_SANDBOX.new"
setcap cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep "$JOB_SANDBOX"
if [[ "$(getcap "$JOB_SANDBOX")" != \
  "$JOB_SANDBOX cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep" ]]; then
  echo "The package sandbox launcher does not have the exact reviewed capabilities." >&2
  exit 1
fi

DOWNLOAD_DIR=$(mktemp -d -p /var/tmp agi-libkrun-runner.XXXXXXXX)
chmod 0700 "$DOWNLOAD_DIR"
ARCHIVE="$DOWNLOAD_DIR/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"
curl --fail --silent --show-error --location "$RUNNER_URL" --output "$ARCHIVE"
printf '%s  %s\n' "$RUNNER_SHA256" "$ARCHIVE" | sha256sum --check --strict
tar --extract --gzip --file "$ARCHIVE" --directory "$INSTALL_DIR"
chown -R "$RUNNER_USER:$RUNNER_GROUP" "$INSTALL_DIR"
chmod -R u=rwX,go= "$INSTALL_DIR"
chmod 0711 "$INSTALL_DIR"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "$INSTALL_DIR/_work"

# BEGIN_RUNNER_CONFIGURATION
verify_token_descriptor() {
  # Check the opened descriptor, not just the path validated before preparation.
  if [[ ! -f /proc/self/fd/0 \
    || "$(stat -Lc "$TOKEN_STAT_FORMAT" /proc/self/fd/0)" != "$TOKEN_FILE_ID" ]]; then
    echo "The registration-token input changed before configuration." >&2
    return 1
  fi
}

configure_runner() {
  verify_token_descriptor || return 1
  # BEGIN_REGISTRATION_ATTEMPT
  if [[ -e "$STATE_DIR/registration-pending" || -L "$STATE_DIR/registration-pending" \
    || -e "$STATE_DIR/restart-shared-runner" || -L "$STATE_DIR/restart-shared-runner" ]]; then
    echo "Unexpected registration state; refusing configuration." >&2
    return 1
  fi
  registration_attempted=true
  mv -T "$STATE_DIR/before-registration" "$STATE_DIR/registration-pending" 0<&-
  # END_REGISTRATION_ATTEMPT
  /usr/sbin/runuser \
    --user "$RUNNER_USER" \
    --group "$RUNNER_GROUP" \
    --supp-group "$WORK_GROUP" \
    -- \
    /usr/bin/env -i /usr/bin/python3 -I -S -c '
import os
import sys

user, config = sys.argv[1:3]
token = sys.stdin.buffer.read(1024)
if not 20 <= len(token) <= 1023 or any(b < 0x21 or b > 0x7e for b in token):
    raise SystemExit("The organization runner registration token is malformed.")

# Only config.sh receives the token in its environment. Do not pass the file on.
with open(os.devnull, "rb") as empty:
    os.dup2(empty.fileno(), 0)
os.chdir(os.path.dirname(config))
os.execve(config, sys.argv[2:], {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/home/" + user,
    "USER": user,
    "LOGNAME": user,
    "SHELL": "/usr/sbin/nologin",
    "ACTIONS_RUNNER_INPUT_TOKEN": token.decode("ascii"),
})
' "$RUNNER_USER" "$INSTALL_DIR/config.sh" \
      --unattended \
      --ephemeral \
      --disableupdate \
      --no-default-labels \
      --url "$ORGANIZATION_URL" \
      --runnergroup "$RUNNER_GROUP_NAME" \
      --name "$EPHEMERAL_NAME" \
      --labels "$EPHEMERAL_LABEL" \
      --work _work
}
if [[ ! -f "$TOKEN_FILE" || -L "$TOKEN_FILE" ]]; then
  echo "The registration-token file is unavailable." >&2
  exit 1
fi
configure_runner < "$TOKEN_FILE" 9>&-
configured=true
# END_RUNNER_CONFIGURATION
cleanup_token
TOKEN_FILE=
DOWNLOAD_DIR=

chmod 0600 \
  "$INSTALL_DIR/.runner" \
  "$INSTALL_DIR/.credentials" \
  "$INSTALL_DIR/.credentials_rsaparams"
chmod 0711 "$INSTALL_DIR"
chmod 0750 "$INSTALL_DIR/_work"
# BEGIN_PREPARE_RUNNER_METADATA_VALIDATOR
RUNNER_REGISTRATION_ID=$(/usr/bin/python3 - \
  "$INSTALL_DIR/.runner" "$EPHEMERAL_NAME" "$ORGANIZATION_URL" <<'PY'
import json
import os
import stat
import sys

path, expected_name, expected_url = sys.argv[1:]
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != 0o600:
    raise SystemExit("runner registration metadata is not a protected regular file")
if before.st_size <= 0 or before.st_size > 65536:
    raise SystemExit("runner registration metadata has an invalid size")
flags = os.O_RDONLY | os.O_CLOEXEC
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
descriptor = os.open(path, flags)
try:
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino, opened.st_size) != (
        before.st_dev,
        before.st_ino,
        before.st_size,
    ):
        raise SystemExit("runner registration metadata changed before open")
    raw = os.read(descriptor, 65537)
    if len(raw) != opened.st_size:
        raise SystemExit("runner registration metadata changed while being read")
finally:
    os.close(descriptor)

def closed_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=closed_object)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
    raise SystemExit("runner registration metadata is malformed") from error
registration_id = payload.get("agentId")
if isinstance(registration_id, bool) or not isinstance(registration_id, int) or registration_id <= 0:
    raise SystemExit("runner registration ID is invalid")
if payload.get("agentName") != expected_name:
    raise SystemExit("runner registration name does not match the one-time identity")
if payload.get("gitHubUrl") != expected_url or payload.get("workFolder") != "_work":
    raise SystemExit("runner registration organization or work directory is invalid")
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != (
    before.st_dev,
    before.st_ino,
    before.st_size,
):
    raise SystemExit("runner registration metadata was replaced")
print(registration_id)
PY
# END_PREPARE_RUNNER_METADATA_VALIDATOR
)
if [[ ! "$RUNNER_REGISTRATION_ID" =~ ^[1-9][0-9]{0,19}$ ]]; then
  echo "Unable to bind the one-job runner to its GitHub registration ID." >&2
  exit 1
fi

RUN_EVIDENCE_DIR="$EVIDENCE_ROOT/$EPHEMERAL_LABEL-$RUNNER_REGISTRATION_ID"
ENROLLMENT_RECEIPT="$RUN_EVIDENCE_DIR/enrollment-receipt.json"
CLEANUP_CERTIFICATE="$RUN_EVIDENCE_DIR/root-cleanup.txt"
CLEANUP_ATTESTATION="$RUN_EVIDENCE_DIR/cleanup-attestation.json"
if [[ -e "$RUN_EVIDENCE_DIR" || -L "$RUN_EVIDENCE_DIR" ]]; then
  echo "Run-scoped evidence already exists; refusing to replace it." >&2
  exit 1
fi
install -d -m 0710 -o root -g "$RUNNER_GROUP" "$RUN_EVIDENCE_DIR"
SOURCE_CERTIFICATE_ANCHOR=$(dd if=/dev/urandom bs=32 count=1 status=none | sha256sum)
SOURCE_CERTIFICATE_ANCHOR=${SOURCE_CERTIFICATE_ANCHOR%%[[:space:]]*}
[[ "$SOURCE_CERTIFICATE_ANCHOR" =~ ^[a-f0-9]{64}$ ]] || {
  echo "Unable to create the cleanup certificate anchor." >&2
  exit 1
}
ENROLLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
[[ "$ENROLLED_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || {
  echo "Unable to create the enrollment timestamp." >&2
  exit 1
}
/usr/bin/python3 - \
  "$ENROLLMENT_RECEIPT" "$EXPECTED_REPOSITORY" "$EXPECTED_SHA" \
  "$EXPECTED_WORKFLOW_REF" "$EXPECTED_REF" "$EXPECTED_EVENT" "$EXPECTED_JOB" \
  "$EPHEMERAL_NAME" "$EPHEMERAL_LABEL" "$RUNNER_REGISTRATION_ID" \
  "$RUNNER_GROUP_NAME" \
  "$EXPECTED_RUNNER_GROUP_ID" "$EXPECTED_RUN_ID" "$EXPECTED_RUN_ATTEMPT" \
  "$EXPECTED_PLAN_DIGEST" "$EXPECTED_MANIFEST_DIGEST" "$EXPECTED_WORKFLOW_DIGEST" \
  "$EXPECTED_TEST_SCOPE_DIGEST" "$HOST_IDENTITY_DIGEST" "$SOURCE_CERTIFICATE_ANCHOR" \
  "$CLEANUP_CERTIFICATE" "$CLEANUP_ATTESTATION" "$ENROLLED_AT" <<'PY'
import json
import os
import pathlib
import stat
import sys

(
    output,
    repository,
    repository_sha,
    workflow_ref,
    git_ref,
    event_name,
    job_name,
    runner_name,
    runner_label,
    registration_id,
    runner_group_name,
    runner_group_id,
    run_id,
    run_attempt,
    plan_digest,
    manifest_digest,
    workflow_digest,
    test_scope_digest,
    host_identity_digest,
    source_certificate_anchor,
    cleanup_certificate_path,
    cleanup_attestation_path,
    enrolled_at,
) = sys.argv[1:]
payload = {
    "cleanup_attestation_path": cleanup_attestation_path,
    "cleanup_certificate_path": cleanup_certificate_path,
    "enrolled_at": enrolled_at,
    "event_name": event_name,
    "git_ref": git_ref,
    "host_identity_digest": host_identity_digest,
    "job_name": job_name,
    "manifest_digest": manifest_digest,
    "plan_digest": plan_digest,
    "repository": repository,
    "repository_sha": repository_sha,
    "run_attempt": run_attempt,
    "run_id": run_id,
    "runner_group_id": runner_group_id,
    "runner_group_name": runner_group_name,
    "runner_label": runner_label,
    "runner_name": runner_name,
    "runner_registration_id": registration_id,
    "schema": "arm-dashboard-agi-enrollment",
    "source_cleanup_certificate_anchor": source_certificate_anchor,
    "test_scope_digest": test_scope_digest,
    "version": 1,
    "workflow_digest": workflow_digest,
    "workflow_ref": workflow_ref,
}
encoded = (
    json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
).encode("ascii")
destination = pathlib.Path(output)
if destination.exists() or destination.is_symlink():
    raise SystemExit("enrollment receipt already exists")
temporary = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
descriptor = os.open(temporary, flags, 0o600)
try:
    view = memoryview(encoded)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise SystemExit("short write while creating enrollment receipt")
        view = view[written:]
    os.fchmod(descriptor, 0o444)
    os.fsync(descriptor)
    if stat.S_IMODE(os.fstat(descriptor).st_mode) != 0o444:
        raise SystemExit("enrollment receipt mode is invalid")
finally:
    os.close(descriptor)
try:
    os.rename(temporary, destination)
except BaseException:
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    raise
directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(directory)
finally:
    os.close(directory)
PY
ENROLLMENT_RECEIPT_SHA256=$(sha256sum "$ENROLLMENT_RECEIPT")
ENROLLMENT_RECEIPT_SHA256=${ENROLLMENT_RECEIPT_SHA256%%[[:space:]]*}
[[ "$ENROLLMENT_RECEIPT_SHA256" =~ ^[a-f0-9]{64}$ ]] || {
  echo "Unable to digest the enrollment receipt." >&2
  exit 1
}

publish_admission_config() {
  local temporary
  [[ ! -e "$ADMISSION_CONFIG" && ! -L "$ADMISSION_CONFIG" ]] || return 1
  temporary=$(mktemp /etc/agi-libkrun-admission.conf.tmp.XXXXXXXX) || return 1
  if ! {
    {
      printf 'schema=arm-dashboard-agi-admission\n'
      printf 'version=3\n'
      printf 'repository=%s\n' "$EXPECTED_REPOSITORY"
      printf 'repository_sha=%s\n' "$EXPECTED_SHA"
      printf 'workflow_ref=%s\n' "$EXPECTED_WORKFLOW_REF"
      printf 'git_ref=%s\n' "$EXPECTED_REF"
      printf 'event_name=%s\n' "$EXPECTED_EVENT"
      printf 'job_name=%s\n' "$EXPECTED_JOB"
      printf 'runner_name=%s\n' "$EPHEMERAL_NAME"
      printf 'runner_label=%s\n' "$EPHEMERAL_LABEL"
      printf 'runner_registration_id=%s\n' "$RUNNER_REGISTRATION_ID"
      printf 'runner_group_name=%s\n' "$RUNNER_GROUP_NAME"
      printf 'runner_group_id=%s\n' "$EXPECTED_RUNNER_GROUP_ID"
      printf 'run_id=%s\n' "$EXPECTED_RUN_ID"
      printf 'run_attempt=%s\n' "$EXPECTED_RUN_ATTEMPT"
      printf 'plan_digest=%s\n' "$EXPECTED_PLAN_DIGEST"
      printf 'manifest_digest=%s\n' "$EXPECTED_MANIFEST_DIGEST"
      printf 'workflow_digest=%s\n' "$EXPECTED_WORKFLOW_DIGEST"
      printf 'test_scope_digest=%s\n' "$EXPECTED_TEST_SCOPE_DIGEST"
      printf 'host_identity_digest=%s\n' "$HOST_IDENTITY_DIGEST"
      printf 'source_cleanup_certificate_anchor=%s\n' "$SOURCE_CERTIFICATE_ANCHOR"
      printf 'evidence_directory=%s\n' "$RUN_EVIDENCE_DIR"
      printf 'enrollment_receipt_path=%s\n' "$ENROLLMENT_RECEIPT"
      printf 'enrollment_receipt_sha256=%s\n' "$ENROLLMENT_RECEIPT_SHA256"
      printf 'cleanup_certificate_path=%s\n' "$CLEANUP_CERTIFICATE"
      printf 'cleanup_attestation_path=%s\n' "$CLEANUP_ATTESTATION"
    } > "$temporary" \
      && chown "root:$RUNNER_GROUP" "$temporary" \
      && chmod 0640 "$temporary" \
      && sync -f "$temporary" \
      && [[ ! -e "$ADMISSION_CONFIG" && ! -L "$ADMISSION_CONFIG" ]] \
      && mv "$temporary" "$ADMISSION_CONFIG" \
      && sync -f "$ADMISSION_CONFIG"
  }; then
    rm -f "$temporary"
    return 1
  fi
}
publish_admission_config || {
  echo "Unable to atomically publish root-owned admission metadata." >&2
  exit 1
}
RUNNER_UID=$(id -u "$RUNNER_USER")
RUNNER_GID=$(id -g "$RUNNER_USER")
JOB_UID=$(id -u "$JOB_USER")
JOB_GID=$(id -g "$JOB_USER")
WORK_GID=$(getent group "$WORK_GROUP" | cut -d: -f3)

install -m 0755 -o root -g root \
  "$SCRIPT_DIR/complete-libkrun-job.sh" "$STATE_DIR/job-completed.sh"
cat > "/etc/systemd/system/$SERVICE" <<EOF
[Unit]
Description=One-job GitHub Actions Runner - Arm AGI libkrun pilot
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$RUNNER_USER
Group=$RUNNER_GROUP
SupplementaryGroups=$WORK_GROUP
WorkingDirectory=$INSTALL_DIR
Environment=HOME=/home/$RUNNER_USER
Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=$ADMISSION_HOOK
Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=$STATE_DIR/job-completed.sh
TemporaryFileSystem=$INSTALL_DIR/_work:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0755,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$INSTALL_DIR/_work/_temp:rw,nodev,nosuid,size=2G,nr_inodes=131072,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-temp:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0770,uid=$JOB_UID,gid=$WORK_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-home:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=0700,uid=$JOB_UID,gid=$JOB_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-inputs:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0750,uid=$RUNNER_UID,gid=$WORK_GID
TemporaryFileSystem=$INSTALL_DIR/_work/trusted-results:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777
TemporaryFileSystem=/var/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777
# Observe the one-job listener's actual exit status. The upstream restart
# wrappers can translate a listener failure to a successful service exit.
ExecStart=$INSTALL_DIR/bin/Runner.Listener run
KillMode=control-group
KillSignal=SIGTERM
TimeoutStopSec=5min
Restart=no
RuntimeMaxSec=45min
UMask=0027
PrivateDevices=true
PrivateIPC=true
ProtectSystem=strict
ReadWritePaths=$INSTALL_DIR /home/$RUNNER_USER $STATE_DIR
ReadOnlyPaths=$ADMISSION_HOOK $ADMISSION_CONFIG $JOB_SANDBOX $COMMAND_GUARD
ProtectHome=tmpfs
BindPaths=/home/$RUNNER_USER
ProtectProc=invisible
RemoveIPC=true
ProtectHostname=true
RestrictNamespaces=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
ProtectControlGroups=true
ProtectKernelModules=true
ProtectKernelTunables=true
ProtectKernelLogs=true
ProtectClock=true
LockPersonality=true
RestrictSUIDSGID=true
RestrictRealtime=true
SystemCallArchitectures=native
CapabilityBoundingSet=CAP_KILL CAP_SETUID CAP_SETGID CAP_SYS_PTRACE
MemoryMax=64G
TasksMax=4096
LimitNOFILE=65536
CPUQuota=1600%
IOWeight=50
ExecStopPost=-+$CLEANUP_HELPER --record-listener-exit $ENROLLMENT_RECEIPT_SHA256
ExecStopPost=+/usr/bin/systemctl --no-block start $CLEANUP_SERVICE
EOF

systemd-analyze verify "/etc/systemd/system/$SERVICE"
systemctl daemon-reload
listener_starting=true
systemctl start "$SERVICE"
sleep 3

listener_count=$(
  trap - ERR
  count_matching_processes \
    "$RUNNER_USER" "^$INSTALL_DIR/bin/Runner.Listener run$"
)
if [[ "$listener_count" -ne 1 ]]; then
  echo "Unexpected ephemeral runner listener count: $listener_count" >&2
  systemctl --no-pager --full status "$SERVICE" || true
  exit 1
fi

systemctl --no-pager --full status "$SERVICE"
echo "ephemeral_runner_status=ready"
echo "runner_name=$EPHEMERAL_NAME"
echo "runner_label=$EPHEMERAL_LABEL"
echo "runner_registration_id=$RUNNER_REGISTRATION_ID"
echo "runner_group_name=$RUNNER_GROUP_NAME"
echo "runner_group_id=$EXPECTED_RUNNER_GROUP_ID"
echo "host_identity_digest=$HOST_IDENTITY_DIGEST"
echo "source_cleanup_certificate_anchor=$SOURCE_CERTIFICATE_ANCHOR"
echo "enrollment_receipt_path=$ENROLLMENT_RECEIPT"
echo "enrollment_receipt_sha256=$ENROLLMENT_RECEIPT_SHA256"
# Publish restart permission last, under the lifecycle lock. A queued cleanup
# must not treat a partial enrollment or a failed readiness report as success.
if [[ -e "$STATE_DIR/restart-shared-runner" || -L "$STATE_DIR/restart-shared-runner" ]]; then
  echo "Refusing to overwrite the shared restart marker." >&2
  exit 1
fi
mv -T "$STATE_DIR/registration-pending" "$STATE_DIR/restart-shared-runner"
trap cleanup_token EXIT
trap - HUP INT TERM
