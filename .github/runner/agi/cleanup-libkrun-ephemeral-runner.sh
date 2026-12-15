#!/usr/bin/env bash
set -uo pipefail

CONTROL_USER=github-runner-libkrun-control
CONTROL_GROUP=github-runner-libkrun-control
JOB_USER=github-runner-libkrun-job
JOB_GROUP=github-runner-libkrun-job
WORK_GROUP=github-runner-libkrun-work
INSTALL_DIR=/opt/actions-runner-libkrun
SERVICE=github-actions-runner-libkrun.service
CLEANUP_SERVICE=github-actions-runner-libkrun-cleanup.service
CLEANUP_HELPER=/usr/local/libexec/agi-libkrun-cleanup
ATTESTER=/usr/local/libexec/agi-libkrun-cleanup-attester
ADMISSION_HOOK=/usr/local/libexec/agi-libkrun-admission-hook.sh
ADMISSION_CONFIG=/etc/agi-libkrun-admission.conf
JOB_SANDBOX=/usr/local/libexec/agi-libkrun-sandbox-exec
COMMAND_GUARD=/usr/local/libexec/agi-libkrun-command-guard
CONFIG_EXEC=/usr/local/libexec/agi-libkrun-config-exec
SHARED_SERVICE=github-actions-runner-agi.service
SHARED_DROPIN_DIR="/etc/systemd/system/$SHARED_SERVICE.d"
SHARED_DROPIN="$SHARED_DROPIN_DIR/90-agi-libkrun-cleanup.conf"
STATE_DIR=/var/lib/agi-libkrun-ephemeral
EVIDENCE_ROOT=/var/lib/agi-libkrun-evidence
LOCK_FILE=/run/lock/agi-libkrun-lifecycle.lock
MACHINE_ID_FILE=/etc/machine-id
BOOT_ID_FILE=/proc/sys/kernel/random/boot_id

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this script as root." >&2
  exit 1
fi
if [[ "$INSTALL_DIR" != /opt/actions-runner-libkrun \
  || "$CONTROL_USER" != github-runner-libkrun-control \
  || "$JOB_USER" != github-runner-libkrun-job ]]; then
  echo "Refusing cleanup because the fixed isolation boundary changed." >&2
  exit 1
fi

# BEGIN_LISTENER_EXIT
# systemd supplies these values to ExecStopPost, not to the cleanup unit.
# Never wait for the lifecycle lock here: its owner may be stopping us.
record_listener_exit() {
  local digest=$1 marker=$STATE_DIR/listener-exited
  [[ ${SERVICE_RESULT:-} == success && ${EXIT_CODE:-} == exited && ${EXIT_STATUS:-} == 0 ]] \
    || return 0
  [[ "$digest" =~ ^[a-f0-9]{64}$ && -d "$STATE_DIR" && ! -L "$STATE_DIR" \
    && "$(stat -c '%u:%g:%a' -- "$STATE_DIR")" == 0:0:711 \
    && ! -e "$marker" && ! -L "$marker" ]] || return 1
  ( umask 077; set -C; printf '%s\n' "$digest" > "$marker" )
}
if (( $# )); then
  [[ $# == 2 && $1 == --record-listener-exit ]] || exit 1
  record_listener_exit "$2"
  exit $?
fi
# END_LISTENER_EXIT

exec 9>"$LOCK_FILE"
if ! flock -w 30 9; then
  echo "Cleanup lock remained busy for 30 seconds; refusing to report success." >&2
  exit 1
fi

# BEGIN_PREPARATION_GATE
# ExecStopPost and boot can both request cleanup without the preparing shell.
# An incomplete preparation permits stopping the listener, never teardown.
restart_marker="$STATE_DIR/restart-shared-runner"
if [[ ! -d "$STATE_DIR" || -L "$STATE_DIR" \
  || "$(stat -c '%u:%g:%a' -- "$STATE_DIR")" != 0:0:711 \
  || ! -f "$restart_marker" || -L "$restart_marker" \
  || "$(stat -c '%u:%g:%a:%h:%s' -- "$restart_marker")" != 0:0:600:1:0 \
  || -e "$STATE_DIR/before-registration" || -L "$STATE_DIR/before-registration" \
  || -e "$STATE_DIR/registration-pending" || -L "$STATE_DIR/registration-pending" ]]; then
  systemctl stop "$SERVICE" || echo "Unable to confirm the one-job service stopped." >&2
  echo "Preparation not confirmed; shared restart withheld. Preserve state for owner review." >&2
  exit 1
fi
# END_PREPARATION_GATE

failures=()
claim_failures=()
record_failure() {
  failures+=("$1")
  echo "Cleanup warning: $1" >&2
}

record_claim_failure() {
  claim_failures+=("$1")
  echo "Cleanup attestation warning: $1" >&2
}

load_admission_config() {
  local metadata size line key value index=0
  local -a expected_keys=(
    schema version repository repository_sha workflow_ref git_ref event_name job_name
    runner_name runner_label runner_registration_id runner_group_name runner_group_id
    run_id run_attempt plan_digest manifest_digest workflow_digest test_scope_digest
    host_identity_digest source_cleanup_certificate_anchor evidence_directory
    enrollment_receipt_path enrollment_receipt_sha256 cleanup_certificate_path
    cleanup_attestation_path
  )
  [[ -f "$ADMISSION_CONFIG" && ! -L "$ADMISSION_CONFIG" && -r "$ADMISSION_CONFIG" ]] \
    || return 1
  metadata=$(stat -c '%u:%a:%h:%d:%i:%s' "$ADMISSION_CONFIG") || return 1
  [[ "$metadata" == 0:600:1:* || "$metadata" == 0:640:1:* ]] || return 1
  size=${metadata##*:}
  [[ "$size" =~ ^[0-9]+$ && "$size" -gt 0 && "$size" -le 8192 ]] || return 1

  while IFS= read -r line || [[ -n "$line" ]]; do
    ((index < ${#expected_keys[@]})) || return 1
    [[ "$line" == *=* ]] || return 1
    key=${line%%=*}
    value=${line#*=}
    [[ "$key" == "${expected_keys[$index]}" ]] || return 1
    case "$key" in
      schema) CONFIG_SCHEMA=$value ;;
      version) CONFIG_VERSION=$value ;;
      repository) EXPECTED_REPOSITORY=$value ;;
      repository_sha) EXPECTED_SHA=$value ;;
      workflow_ref) EXPECTED_WORKFLOW_REF=$value ;;
      git_ref) EXPECTED_REF=$value ;;
      event_name) EXPECTED_EVENT=$value ;;
      job_name) EXPECTED_JOB=$value ;;
      runner_name) EXPECTED_RUNNER_NAME=$value ;;
      runner_label) EXPECTED_RUNNER_LABEL=$value ;;
      runner_registration_id) EXPECTED_RUNNER_REGISTRATION_ID=$value ;;
      runner_group_name) EXPECTED_RUNNER_GROUP_NAME=$value ;;
      runner_group_id) EXPECTED_RUNNER_GROUP_ID=$value ;;
      run_id) EXPECTED_RUN_ID=$value ;;
      run_attempt) EXPECTED_RUN_ATTEMPT=$value ;;
      plan_digest) EXPECTED_PLAN_DIGEST=$value ;;
      manifest_digest) EXPECTED_MANIFEST_DIGEST=$value ;;
      workflow_digest) EXPECTED_WORKFLOW_DIGEST=$value ;;
      test_scope_digest) EXPECTED_TEST_SCOPE_DIGEST=$value ;;
      host_identity_digest) EXPECTED_HOST_IDENTITY_DIGEST=$value ;;
      source_cleanup_certificate_anchor) EXPECTED_SOURCE_CERTIFICATE_ANCHOR=$value ;;
      evidence_directory) EXPECTED_EVIDENCE_DIRECTORY=$value ;;
      enrollment_receipt_path) EXPECTED_ENROLLMENT_RECEIPT=$value ;;
      enrollment_receipt_sha256) EXPECTED_ENROLLMENT_RECEIPT_SHA256=$value ;;
      cleanup_certificate_path) EXPECTED_CLEANUP_CERTIFICATE=$value ;;
      cleanup_attestation_path) EXPECTED_CLEANUP_ATTESTATION=$value ;;
      *) return 1 ;;
    esac
    ((index += 1))
  done < "$ADMISSION_CONFIG"
  [[ "$index" -eq "${#expected_keys[@]}" ]] || return 1
  [[ "$(stat -c '%u:%a:%h:%d:%i:%s' "$ADMISSION_CONFIG")" == "$metadata" ]] || return 1
  [[ "$CONFIG_SCHEMA" == arm-dashboard-agi-admission && "$CONFIG_VERSION" == 3 ]] \
    || return 1
  [[ "$EXPECTED_REPOSITORY" == ArmDeveloperEcosystem/ecosystem-dashboard-for-arm \
    && "$EXPECTED_WORKFLOW_REF" == "$EXPECTED_REPOSITORY/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main" \
    && "$EXPECTED_REF" == refs/heads/main && "$EXPECTED_EVENT" == workflow_dispatch \
    && "$EXPECTED_JOB" == test-libkrun \
    && "$EXPECTED_SHA" =~ ^[a-f0-9]{40}$ ]] || return 1
  local runner_name_digest derived_runner_name
  runner_name_digest=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    "$EXPECTED_REPOSITORY" "$EXPECTED_SHA" "$EXPECTED_RUN_ID" \
    "$EXPECTED_RUN_ATTEMPT" | sha256sum) || return 1
  runner_name_digest=${runner_name_digest%%[[:space:]]*}
  derived_runner_name="agi-libkrun-v1-${runner_name_digest:0:48}"
  [[ "$EXPECTED_RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ \
    && "$EXPECTED_RUNNER_NAME" == "$derived_runner_name" \
    && "$EXPECTED_RUNNER_LABEL" =~ ^agi-libkrun-[a-f0-9]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}$ \
    && "$EXPECTED_RUNNER_LABEL" == "agi-libkrun-$EXPECTED_SHA-r$EXPECTED_RUN_ID-a$EXPECTED_RUN_ATTEMPT" \
    && "$EXPECTED_RUNNER_REGISTRATION_ID" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
  [[ "$EXPECTED_RUNNER_GROUP_NAME" == ecosystem-dashboard-agi \
    && "$EXPECTED_RUNNER_GROUP_ID" =~ ^[1-9][0-9]{0,19}$ ]] || return 1
  [[ "$EXPECTED_RUN_ID" =~ ^[1-9][0-9]{0,19}$ \
    && "$EXPECTED_RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]] || return 1
  local digest
  for digest in \
    "$EXPECTED_PLAN_DIGEST" "$EXPECTED_MANIFEST_DIGEST" \
    "$EXPECTED_WORKFLOW_DIGEST" "$EXPECTED_TEST_SCOPE_DIGEST" \
    "$EXPECTED_HOST_IDENTITY_DIGEST" "$EXPECTED_SOURCE_CERTIFICATE_ANCHOR" \
    "$EXPECTED_ENROLLMENT_RECEIPT_SHA256"; do
    [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
  done
  local expected_directory
  expected_directory="$EVIDENCE_ROOT/$EXPECTED_RUNNER_LABEL-$EXPECTED_RUNNER_REGISTRATION_ID"
  [[ "$EXPECTED_EVIDENCE_DIRECTORY" == "$expected_directory" \
    && "$EXPECTED_ENROLLMENT_RECEIPT" == "$expected_directory/enrollment-receipt.json" \
    && "$EXPECTED_CLEANUP_CERTIFICATE" == "$expected_directory/root-cleanup.txt" \
    && "$EXPECTED_CLEANUP_ATTESTATION" == "$expected_directory/cleanup-attestation.json" ]] \
    || return 1
}

if ! load_admission_config; then
  record_claim_failure "root-owned admission metadata is unavailable or invalid"
fi

validate_enrollment_receipt() {
  [[ -d "$EVIDENCE_ROOT" && ! -L "$EVIDENCE_ROOT" \
    && "$(stat -c '%u:%g:%a' -- "$EVIDENCE_ROOT")" == 0:0:711 \
    && -d "$EXPECTED_EVIDENCE_DIRECTORY" && ! -L "$EXPECTED_EVIDENCE_DIRECTORY" \
    && "$(stat -c '%u:%a' -- "$EXPECTED_EVIDENCE_DIRECTORY")" == 0:710 ]] || return 1
  /usr/bin/python3 -I -S - \
    "$EXPECTED_ENROLLMENT_RECEIPT" "$EXPECTED_ENROLLMENT_RECEIPT_SHA256" \
    "$EXPECTED_REPOSITORY" "$EXPECTED_SHA" "$EXPECTED_WORKFLOW_REF" \
    "$EXPECTED_REF" "$EXPECTED_EVENT" "$EXPECTED_JOB" "$EXPECTED_RUNNER_NAME" \
    "$EXPECTED_RUNNER_LABEL" \
    "$EXPECTED_RUNNER_REGISTRATION_ID" "$EXPECTED_RUNNER_GROUP_NAME" \
    "$EXPECTED_RUNNER_GROUP_ID" "$EXPECTED_RUN_ID" "$EXPECTED_RUN_ATTEMPT" \
    "$EXPECTED_PLAN_DIGEST" "$EXPECTED_MANIFEST_DIGEST" "$EXPECTED_WORKFLOW_DIGEST" \
    "$EXPECTED_TEST_SCOPE_DIGEST" "$EXPECTED_HOST_IDENTITY_DIGEST" \
    "$EXPECTED_SOURCE_CERTIFICATE_ANCHOR" "$EXPECTED_CLEANUP_CERTIFICATE" \
    "$EXPECTED_CLEANUP_ATTESTATION" <<'PY'
from datetime import datetime
import hashlib
import json
import os
import stat
import sys

(
    path, expected_digest, repository, repository_sha, workflow_ref, git_ref,
    event_name, job_name, runner_name, runner_label, registration_id, runner_group_name,
    runner_group_id, run_id, run_attempt, plan_digest, manifest_digest,
    workflow_digest, test_scope_digest, host_identity_digest,
    source_certificate_anchor, cleanup_certificate_path,
    cleanup_attestation_path,
) = sys.argv[1:]
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or stat.S_IMODE(before.st_mode) != 0o444:
    raise SystemExit(1)
if before.st_nlink != 1 or before.st_size <= 0 or before.st_size > 32768:
    raise SystemExit(1)
flags = os.O_RDONLY | os.O_CLOEXEC
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
descriptor = os.open(path, flags)
try:
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino, opened.st_size) != (
        before.st_dev, before.st_ino, before.st_size
    ):
        raise SystemExit(1)
    raw = os.read(descriptor, 32769)
    if len(raw) != opened.st_size:
        raise SystemExit(1)
finally:
    os.close(descriptor)

def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(key)
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("ascii"), object_pairs_hook=no_duplicates)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
    raise SystemExit(1)
keys = {
    "cleanup_attestation_path", "cleanup_certificate_path", "enrolled_at",
    "event_name", "git_ref", "host_identity_digest", "job_name",
    "manifest_digest", "plan_digest", "repository", "repository_sha",
    "run_attempt", "run_id", "runner_group_id", "runner_group_name",
    "runner_label", "runner_name", "runner_registration_id", "schema",
    "source_cleanup_certificate_anchor", "test_scope_digest", "version",
    "workflow_digest", "workflow_ref",
}
if not isinstance(payload, dict) or set(payload) != keys:
    raise SystemExit(1)
if type(payload["version"]) is not int:
    raise SystemExit(1)
try:
    enrolled = datetime.strptime(payload["enrolled_at"], "%Y-%m-%dT%H:%M:%SZ")
except (TypeError, ValueError):
    raise SystemExit(1)
if enrolled.strftime("%Y-%m-%dT%H:%M:%SZ") != payload["enrolled_at"]:
    raise SystemExit(1)
canonical = (
    json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
).encode("ascii")
if canonical != raw or hashlib.sha256(raw).hexdigest() != expected_digest:
    raise SystemExit(1)
expected = {
    "cleanup_attestation_path": cleanup_attestation_path,
    "cleanup_certificate_path": cleanup_certificate_path,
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
for key, value in expected.items():
    if payload.get(key) != value:
        raise SystemExit(1)
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != (
    before.st_dev, before.st_ino, before.st_size
):
    raise SystemExit(1)
PY
}

if [[ "${#claim_failures[@]}" -eq 0 ]] && ! validate_enrollment_receipt; then
  record_claim_failure "root-generated enrollment receipt is unavailable or invalid"
fi

read_local_runner_registration_id() {
# BEGIN_CLEANUP_RUNNER_METADATA_VALIDATOR
  /usr/bin/python3 -I -S - "$INSTALL_DIR/.runner" "$EXPECTED_RUNNER_NAME" \
    "$1" "$STATE_DIR" "$EXPECTED_ENROLLMENT_RECEIPT_SHA256" <<'PY'
import json
import os
import stat
import sys

path, expected_name, control_uid, state, digest = sys.argv[1:]
control_uid = int(control_uid)
install = os.path.dirname(path)
parent = os.lstat(install)
if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != control_uid or parent.st_mode & 0o022:
    raise SystemExit(1)

def signal_present(filename, owner):
    try:
        before = os.lstat(filename)
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_uid != owner or before.st_nlink != 1 or before.st_size != 65):
        raise SystemExit(1)
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if (not os.path.samestat(before, os.fstat(fd))
                or os.read(fd, 66) != (digest + "\n").encode("ascii")
                or not os.path.samestat(before, os.lstat(filename))):
            raise SystemExit(1)
    finally:
        os.close(fd)
    return True

exited = signal_present(os.path.join(state, "listener-exited"), os.geteuid())
admitted = signal_present(os.path.join(install, ".agi-admitted"), control_uid)
completed = signal_present(os.path.join(install, ".agi-completed"), control_uid)
if admitted and completed:
    raise SystemExit(1)

try:
    before = os.lstat(path)
except FileNotFoundError:
    # Only ENOENT at the original lookup can be normal self-removal. Never
    # downgrade an invalid file, dangling link, or subsequent read failure.
    if not (exited and completed):
        raise SystemExit(1)
    for name in (".credentials", ".credentials_rsaparams",
                 ".credentials_migrated", ".runner_migrated", ".runner"):
        try:
            os.lstat(os.path.join(install, name))
        except FileNotFoundError:
            continue
        raise SystemExit(1)
    print("completed")
    raise SystemExit(0)

if (not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != 0o600
        or before.st_uid != control_uid or before.st_nlink != 1):
    raise SystemExit(1)
if before.st_size <= 0 or before.st_size > 65536:
    raise SystemExit(1)
flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
descriptor = os.open(path, flags)
try:
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino, opened.st_size) != (
        before.st_dev,
        before.st_ino,
        before.st_size,
    ):
        raise SystemExit(1)
    raw = os.read(descriptor, 65537)
    if len(raw) != opened.st_size:
        raise SystemExit(1)
finally:
    os.close(descriptor)

def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(key)
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=no_duplicates)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
    raise SystemExit(1)
registration_id = payload.get("agentId")
if isinstance(registration_id, bool) or not isinstance(registration_id, int) or registration_id <= 0:
    raise SystemExit(1)
if (payload.get("agentName") != expected_name or payload.get("ephemeral", True) is not True
        or payload.get("gitHubUrl") != "https://github.com/ArmDeveloperEcosystem"
        or payload.get("workFolder") != "_work"):
    raise SystemExit(1)
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != (
    before.st_dev,
    before.st_ino,
    before.st_size,
):
    raise SystemExit(1)
print(registration_id)
PY
# END_CLEANUP_RUNNER_METADATA_VALIDATOR
}

read_host_identity_digest() {
  local machine_id boot_id digest
  [[ -f "$MACHINE_ID_FILE" && ! -L "$MACHINE_ID_FILE" && -r "$MACHINE_ID_FILE" \
    && -f "$BOOT_ID_FILE" && ! -L "$BOOT_ID_FILE" && -r "$BOOT_ID_FILE" ]] \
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

CURRENT_HOST_IDENTITY_DIGEST=$(read_host_identity_digest) || CURRENT_HOST_IDENTITY_DIGEST=
if [[ -z "$CURRENT_HOST_IDENTITY_DIGEST" \
  || "${EXPECTED_HOST_IDENTITY_DIGEST:-}" != "$CURRENT_HOST_IDENTITY_DIGEST" ]]; then
  record_claim_failure "cleanup host or boot does not match preparation"
fi

job_uid=
if id "$JOB_USER" >/dev/null 2>&1; then
  job_uid=$(id -u "$JOB_USER")
elif [[ -r "$STATE_DIR/job-uid" ]]; then
  job_uid=$(< "$STATE_DIR/job-uid")
fi
if [[ -n "$job_uid" && ! "$job_uid" =~ ^[1-9][0-9]{0,9}$ ]]; then
  record_claim_failure "recorded package uid is invalid"
fi
if [[ -z "$job_uid" ]]; then
  record_claim_failure "package job UID is unavailable"
fi

systemctl stop "$SERVICE" >/dev/null 2>&1 || record_failure "cannot confirm one-job service stop"
systemctl disable "$SERVICE" >/dev/null 2>&1 || true
if systemctl is-active --quiet "$SERVICE"; then
  record_failure "ephemeral runner service remains active after stop"
fi

worker_processes_remain=false
for account in "$CONTROL_USER" "$JOB_USER"; do
  if id "$account" >/dev/null 2>&1; then
    pkill -KILL -u "$account" >/dev/null 2>&1 || true
    sleep 1
    if pgrep -u "$account" >/dev/null 2>&1; then
      record_failure "processes remain for $account"
      worker_processes_remain=true
    fi
  fi
done

if [[ "$worker_processes_remain" == true ]]; then
  echo "Refusing filesystem cleanup and permanent-runner restart while worker processes remain." >&2
  exit 1
fi

if [[ -n "$job_uid" ]]; then
  for ipc_table in /proc/sysvipc/msg /proc/sysvipc/shm /proc/sysvipc/sem; do
    if [[ -r "$ipc_table" ]] && awk -v wanted_uid="$job_uid" '
      NR == 1 {
        for (field = 1; field <= NF; field++) {
          if ($field == "uid") {
            uid_field = field
          }
        }
        next
      }
      uid_field > 0 && $uid_field == wanted_uid { found = 1 }
      END { exit found ? 0 : 1 }
    ' "$ipc_table"; then
      record_failure "System V IPC remains for package uid $job_uid in $ipc_table"
    fi
  done
  for ipc_path in /dev/shm /dev/mqueue; do
    if [[ -d "$ipc_path" ]] \
      && find "$ipc_path" -xdev -uid "$job_uid" -print -quit 2>/dev/null | grep -q .; then
      record_failure "POSIX IPC remains for package uid $job_uid in $ipc_path"
    fi
  done
fi

# BEGIN_LOCAL_REGISTRATION_GATE
# Inspect the control-owned files only after stopping the listener. The root
# admission, receipt and same-boot checks remain mandatory for both outcomes.
if (( ${#claim_failures[@]} == 0 && ${#failures[@]} == 0 )); then
  if ! control_uid=$(id -u "$CONTROL_USER") || [[ ! "$control_uid" =~ ^[1-9][0-9]{0,9}$ ]] \
    || ! registration=$(read_local_runner_registration_id "$control_uid") \
    || [[ "$registration" != "$EXPECTED_RUNNER_REGISTRATION_ID" && "$registration" != completed ]]; then
    record_claim_failure "local runner registration or completed-job evidence does not match preparation"
  fi
fi
# END_LOCAL_REGISTRATION_GATE
# BEGIN_CLEANUP_EVIDENCE_GATE
if [[ "${#claim_failures[@]}" -ne 0 ]]; then
  printf 'cleanup_attestation_failure=%s\n' "${claim_failures[@]}" >&2
  echo "Cleanup evidence incomplete; shared restart withheld. Preserve state for owner review." >&2
  exit 1
fi
# END_CLEANUP_EVIDENCE_GATE
if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  echo "The permanent runner remains stopped for manual recovery." >&2
  exit 1
fi

rm -f "/etc/systemd/system/$SERVICE" || record_failure "unable to remove ephemeral service unit"
systemctl daemon-reload || record_failure "systemd daemon-reload failed after service removal"
systemctl reset-failed "$SERVICE" >/dev/null 2>&1 || true
rm -rf --one-file-system "$INSTALL_DIR" || record_failure "unable to remove runner installation"

for account in "$CONTROL_USER" "$JOB_USER"; do
  if id "$account" >/dev/null 2>&1; then
    userdel --remove "$account" >/dev/null 2>&1 \
      || userdel "$account" >/dev/null 2>&1 \
      || record_failure "unable to remove account $account"
  fi
done
for home_path in "/home/$CONTROL_USER" "/home/$JOB_USER"; do
  rm -rf --one-file-system "$home_path" \
    || record_failure "unable to remove temporary home $home_path"
  if [[ -e "$home_path" ]]; then
    record_failure "temporary home remains: $home_path"
  fi
done
for group in "$CONTROL_GROUP" "$JOB_GROUP" "$WORK_GROUP"; do
  if getent group "$group" >/dev/null; then
    groupdel "$group" >/dev/null 2>&1 || record_failure "unable to remove group $group"
  fi
done

rm -f \
  "$ADMISSION_HOOK" "$ADMISSION_CONFIG" "$JOB_SANDBOX" "$COMMAND_GUARD" "$CONFIG_EXEC" \
  || record_failure "unable to remove root-owned runner boundary files"

if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  echo "The permanent runner remains stopped for manual recovery." >&2
  exit 1
fi

if [[ ! -d "$STATE_DIR" || -L "$STATE_DIR" || ! -f "$restart_marker" || -L "$restart_marker" ]]; then
  record_failure "ephemeral state changed during cleanup"
else
  if ! rm -f "$STATE_DIR/job-uid" "$STATE_DIR/job-account-created" \
    "$STATE_DIR/job-completed.sh" "$STATE_DIR/listener-exited" "$restart_marker" \
    || ! rmdir "$STATE_DIR"; then
    record_failure "unable to remove ephemeral state"
  fi
fi
if [[ -e "$STATE_DIR" || -L "$STATE_DIR" ]]; then
  record_failure "ephemeral state remains after cleanup"
fi

if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  echo "The reboot gate remains installed for manual recovery." >&2
  exit 1
fi

systemctl disable "$CLEANUP_SERVICE" >/dev/null 2>&1 || true
rm -f "/etc/systemd/system/$CLEANUP_SERVICE" "$CLEANUP_HELPER" "$SHARED_DROPIN" \
  || record_failure "unable to remove cleanup service files"
rmdir "$SHARED_DROPIN_DIR" >/dev/null 2>&1 || true
systemctl daemon-reload || record_failure "final systemd daemon-reload failed"

if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  exit 1
fi

systemctl --no-block start "$SHARED_SERVICE" \
  || record_failure "unable to enqueue the permanent runner restart"

if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  exit 1
fi

if [[ -e "$EXPECTED_CLEANUP_CERTIFICATE" || -L "$EXPECTED_CLEANUP_CERTIFICATE" ]]; then
  echo "Refusing to replace an existing cleanup certificate." >&2
  exit 1
fi

completed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [[ ! "$completed_at" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
  echo "Unable to create a strict UTC cleanup completion timestamp." >&2
  exit 1
fi

certificate_tmp=
certificate_published=false
certificate_tmp=$(mktemp "$EXPECTED_EVIDENCE_DIRECTORY/.root-cleanup.tmp.XXXXXXXX") \
  || record_failure "unable to create cleanup certificate"
if [[ -n "$certificate_tmp" ]]; then
  if ! {
    printf 'schema=arm-dashboard-agi-root-cleanup\n'
    printf 'version=3\n'
    printf 'repository=%s\n' "$EXPECTED_REPOSITORY"
    printf 'repository_sha=%s\n' "$EXPECTED_SHA"
    printf 'workflow_ref=%s\n' "$EXPECTED_WORKFLOW_REF"
    printf 'git_ref=%s\n' "$EXPECTED_REF"
    printf 'event_name=%s\n' "$EXPECTED_EVENT"
    printf 'job_name=%s\n' "$EXPECTED_JOB"
    printf 'runner_name=%s\n' "$EXPECTED_RUNNER_NAME"
    printf 'runner_label=%s\n' "$EXPECTED_RUNNER_LABEL"
    printf 'runner_registration_id=%s\n' "$EXPECTED_RUNNER_REGISTRATION_ID"
    printf 'runner_group_name=%s\n' "$EXPECTED_RUNNER_GROUP_NAME"
    printf 'runner_group_id=%s\n' "$EXPECTED_RUNNER_GROUP_ID"
    printf 'run_id=%s\n' "$EXPECTED_RUN_ID"
    printf 'run_attempt=%s\n' "$EXPECTED_RUN_ATTEMPT"
    printf 'plan_digest=%s\n' "$EXPECTED_PLAN_DIGEST"
    printf 'manifest_digest=%s\n' "$EXPECTED_MANIFEST_DIGEST"
    printf 'workflow_digest=%s\n' "$EXPECTED_WORKFLOW_DIGEST"
    printf 'test_scope_digest=%s\n' "$EXPECTED_TEST_SCOPE_DIGEST"
    printf 'host_identity_digest=%s\n' "$EXPECTED_HOST_IDENTITY_DIGEST"
    printf 'source_cleanup_certificate_anchor=%s\n' "$EXPECTED_SOURCE_CERTIFICATE_ANCHOR"
    printf 'enrollment_receipt_sha256=%s\n' "$EXPECTED_ENROLLMENT_RECEIPT_SHA256"
    printf 'completed_at=%s\n' "$completed_at"
    printf 'job_uid=%s\n' "$job_uid"
    printf 'ipc_cleanup=verified\n'
    printf 'permanent_restart=requested\n'
  } > "$certificate_tmp"; then
    record_failure "unable to write cleanup certificate"
  fi
  chown root:root "$certificate_tmp" \
    || record_failure "unable to set cleanup certificate ownership"
  chmod 0444 "$certificate_tmp" \
    || record_failure "unable to set cleanup certificate mode"
  if [[ "${#failures[@]}" -eq 0 ]]; then
    sync -f "$certificate_tmp" \
      || record_failure "unable to flush cleanup certificate"
    ln "$certificate_tmp" "$EXPECTED_CLEANUP_CERTIFICATE" \
      || record_failure "unable to publish cleanup certificate"
    if [[ "${#failures[@]}" -eq 0 ]]; then
      certificate_published=true
      rm -f "$certificate_tmp"
      certificate_tmp=
      sync -f "$EXPECTED_CLEANUP_CERTIFICATE" \
        || record_failure "unable to flush published cleanup certificate"
    fi
  fi
fi

if [[ "${#failures[@]}" -ne 0 ]]; then
  [[ -z "$certificate_tmp" ]] || rm -f "$certificate_tmp"
  [[ "$certificate_published" == false ]] \
    || echo "Published cleanup evidence was preserved for investigation." >&2
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  exit 1
fi

if [[ ! -f "$ATTESTER" || -L "$ATTESTER" \
  || "$(stat -c '%U:%G:%a' "$ATTESTER")" != root:root:755 \
  || ! -d "$EVIDENCE_ROOT" || -L "$EVIDENCE_ROOT" \
  || "$(stat -c '%U:%G:%a' "$EVIDENCE_ROOT")" != root:root:711 \
  || ! -d "$EXPECTED_EVIDENCE_DIRECTORY" || -L "$EXPECTED_EVIDENCE_DIRECTORY" \
  || "$(stat -c '%u:%a' "$EXPECTED_EVIDENCE_DIRECTORY")" != 0:710 \
  || ! -f "$EXPECTED_ENROLLMENT_RECEIPT" || -L "$EXPECTED_ENROLLMENT_RECEIPT" \
  || "$(stat -c '%u:%a' "$EXPECTED_ENROLLMENT_RECEIPT")" != 0:444 \
  || ! -f "$EXPECTED_CLEANUP_CERTIFICATE" || -L "$EXPECTED_CLEANUP_CERTIFICATE" \
  || "$(stat -c '%u:%a' "$EXPECTED_CLEANUP_CERTIFICATE")" != 0:444 ]]; then
  echo "The reviewed cleanup attester is not available for finalization." >&2
  exit 1
fi

echo "ephemeral_runner_cleanup=complete"
echo "permanent_runner_restart=requested"
echo "runner_registration_id=$EXPECTED_RUNNER_REGISTRATION_ID"
echo "runner_group_name=$EXPECTED_RUNNER_GROUP_NAME"
echo "runner_group_id=$EXPECTED_RUNNER_GROUP_ID"
echo "host_identity_digest=$EXPECTED_HOST_IDENTITY_DIGEST"
echo "enrollment_receipt_sha256=$EXPECTED_ENROLLMENT_RECEIPT_SHA256"
echo "cleanup_certificate_path=$EXPECTED_CLEANUP_CERTIFICATE"
echo "cleanup_attester=ready"
