#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCHEMA=arm-dashboard-agi-cleanup-attestation
VERSION=3
EXPECTED_WORKFLOW_REF=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main
EXPECTED_REF=refs/heads/main
EXPECTED_EVENT=workflow_dispatch
EXPECTED_JOB=test-libkrun
RUNNER_SERVICE=github-actions-runner-libkrun.service
CLEANUP_SERVICE=github-actions-runner-libkrun-cleanup.service
INSTALL_DIR=/opt/actions-runner-libkrun
STATE_DIR=/var/lib/agi-libkrun-ephemeral
CONTROL_USER=github-runner-libkrun-control
JOB_USER=github-runner-libkrun-job
CONTROL_GROUP=github-runner-libkrun-control
JOB_GROUP=github-runner-libkrun-job
WORK_GROUP=github-runner-libkrun-work
MAX_SOURCE_AGE_SECONDS=86400
MAX_FUTURE_SKEW_SECONDS=300
DEFAULT_ATTESTER_PATH=/usr/local/libexec/agi-libkrun-cleanup-attester
DEFAULT_EVIDENCE_ROOT=/var/lib/agi-libkrun-evidence
DEFAULT_LIFECYCLE_LOCK=/run/lock/agi-libkrun-lifecycle.lock

die() {
  printf 'cleanup_attestation_error=%s\n' "$1" >&2
  return 1
}

usage() {
  printf '%s\n' \
    "Usage: attest-agi-cleanup.sh \\" \
    "  --runner-name agi-libkrun-v1-<48-hex> \\" \
    "  --runner-label agi-libkrun-<40-hex>-r<run-id>-a<attempt> \\" \
    "  --runner-registration-id <positive-integer> \\" \
    "  --runner-group-name ecosystem-dashboard-agi --runner-group-id <positive-integer> \\" \
    "  --enrollment-receipt-sha256 <64-hex> --host-identity-digest <64-hex> \\" \
    "  --source-certificate-anchor <64-hex> \\" \
    "  --run-id <positive-integer> --run-attempt <positive-integer> \\" \
    "  --plan-digest <64-hex> --manifest-digest <64-hex> \\" \
    "  --workflow-digest <64-hex> --test-scope-digest <64-hex> \\" \
    "  --repository <owner/repository> --repository-sha <40-hex> \\" \
    '  --output <absolute-path.json>' >&2
  return 2
}

set_once() {
  local variable=$1 value=$2
  [[ -z "${!variable:-}" ]] || die "duplicate option for $variable"
  printf -v "$variable" '%s' "$value"
}

parse_arguments() {
  RUNNER_NAME=
  RUNNER_LABEL=
  RUNNER_REGISTRATION_ID=
  RUNNER_GROUP_NAME=
  RUNNER_GROUP_ID=
  ENROLLMENT_RECEIPT_SHA256=
  EXPECTED_HOST_IDENTITY_DIGEST=
  SOURCE_CERTIFICATE_ANCHOR=
  RUN_ID=
  RUN_ATTEMPT=
  PLAN_DIGEST=
  MANIFEST_DIGEST=
  WORKFLOW_DIGEST=
  TEST_SCOPE_DIGEST=
  REPOSITORY=
  REPOSITORY_SHA=
  OUTPUT=

  while (($# > 0)); do
    (($# >= 2)) || usage
    case "$1" in
      --runner-name) set_once RUNNER_NAME "$2" ;;
      --runner-label) set_once RUNNER_LABEL "$2" ;;
      --runner-registration-id) set_once RUNNER_REGISTRATION_ID "$2" ;;
      --runner-group-name) set_once RUNNER_GROUP_NAME "$2" ;;
      --runner-group-id) set_once RUNNER_GROUP_ID "$2" ;;
      --enrollment-receipt-sha256) set_once ENROLLMENT_RECEIPT_SHA256 "$2" ;;
      --host-identity-digest) set_once EXPECTED_HOST_IDENTITY_DIGEST "$2" ;;
      --source-certificate-anchor) set_once SOURCE_CERTIFICATE_ANCHOR "$2" ;;
      --run-id) set_once RUN_ID "$2" ;;
      --run-attempt) set_once RUN_ATTEMPT "$2" ;;
      --plan-digest) set_once PLAN_DIGEST "$2" ;;
      --manifest-digest) set_once MANIFEST_DIGEST "$2" ;;
      --workflow-digest) set_once WORKFLOW_DIGEST "$2" ;;
      --test-scope-digest) set_once TEST_SCOPE_DIGEST "$2" ;;
      --repository) set_once REPOSITORY "$2" ;;
      --repository-sha) set_once REPOSITORY_SHA "$2" ;;
      --output) set_once OUTPUT "$2" ;;
      *) usage ;;
    esac
    shift 2
  done

  [[ "$RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ \
    && "$RUNNER_LABEL" =~ ^agi-libkrun-[a-f0-9]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}$ ]] \
    || die "runner identity is invalid"
  [[ "$RUNNER_REGISTRATION_ID" =~ ^[1-9][0-9]{0,19}$ ]] \
    || die "runner registration ID is invalid"
  [[ "$RUNNER_GROUP_NAME" == ecosystem-dashboard-agi \
    && "$RUNNER_GROUP_ID" =~ ^[1-9][0-9]{0,19}$ ]] \
    || die "runner group identity is invalid"
  [[ "$RUN_ID" =~ ^[1-9][0-9]{0,19}$ \
    && "$RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]] || die "GitHub run identity is invalid"
  local digest
  for digest in \
    "$PLAN_DIGEST" "$MANIFEST_DIGEST" "$WORKFLOW_DIGEST" "$TEST_SCOPE_DIGEST" \
    "$ENROLLMENT_RECEIPT_SHA256" "$EXPECTED_HOST_IDENTITY_DIGEST" \
    "$SOURCE_CERTIFICATE_ANCHOR"; do
    [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || die "expected digest is invalid"
  done
  if ((${#REPOSITORY} > 200)) \
    || [[ ! "$REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    die "repository is invalid"
  fi
  [[ "$REPOSITORY_SHA" =~ ^[a-f0-9]{40}$ ]] || die "repository SHA is invalid"
  local runner_name_digest derived_runner_name
  runner_name_digest=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    "$REPOSITORY" "$REPOSITORY_SHA" "$RUN_ID" "$RUN_ATTEMPT" | \
    $ATTEST_SHA256SUM) || die "unable to derive the runner name"
  runner_name_digest=${runner_name_digest%%[[:space:]]*}
  derived_runner_name="agi-libkrun-v1-${runner_name_digest:0:48}"
  [[ "$RUNNER_NAME" == "$derived_runner_name" \
    && "$RUNNER_LABEL" == "agi-libkrun-$REPOSITORY_SHA-r$RUN_ID-a$RUN_ATTEMPT" ]] \
    || die "runner identity must bind the repository SHA, run ID and attempt"
  if ((${#OUTPUT} > 4096)) \
    || [[ ! "$OUTPUT" =~ ^/[A-Za-z0-9._/-]+\.json$ \
      || "$OUTPUT" == */ || "$OUTPUT" == *//* \
      || "$OUTPUT" == */./* || "$OUTPUT" == */../* ]]; then
    die "output must be a normalized absolute JSON path"
  fi
}

configure_run_evidence_paths() {
  if [[ "${ATTEST_PRODUCTION_MODE:-false}" == true ]]; then
    ATTEST_RUN_EVIDENCE_DIR="$ATTEST_EVIDENCE_ROOT/$RUNNER_LABEL-$RUNNER_REGISTRATION_ID"
    ATTEST_ENROLLMENT_RECEIPT="$ATTEST_RUN_EVIDENCE_DIR/enrollment-receipt.json"
    ATTEST_SOURCE_CERTIFICATE="$ATTEST_RUN_EVIDENCE_DIR/root-cleanup.txt"
    ATTEST_EXPECTED_OUTPUT="$ATTEST_RUN_EVIDENCE_DIR/cleanup-attestation.json"
    [[ "$OUTPUT" == "$ATTEST_EXPECTED_OUTPUT" ]] \
      || die "attestation output is outside the run-scoped evidence directory"
  else
    [[ -n "${ATTEST_ENROLLMENT_RECEIPT:-}" \
      && -n "${ATTEST_SOURCE_CERTIFICATE:-}" \
      && -n "${ATTEST_EXPECTED_OUTPUT:-}" ]] \
      || die "test evidence paths are incomplete"
  fi
}

assert_command_backend() {
  local variable
  for variable in \
    ATTEST_SYSTEMCTL ATTEST_FINDMNT ATTEST_ID ATTEST_GETENT ATTEST_STAT \
    ATTEST_REALPATH ATTEST_MKTEMP ATTEST_SHA256SUM ATTEST_CHOWN ATTEST_CHMOD \
    ATTEST_LN ATTEST_RM ATTEST_RMDIR ATTEST_SYNC ATTEST_DATE ATTEST_FLOCK \
    ATTEST_PYTHON; do
    [[ -x "${!variable}" ]] || die "required command is unavailable: $variable"
  done
}

assert_trusted_script() {
  local source_path=${BASH_SOURCE[0]}
  [[ -f "$ATTEST_INSTALLED_PATH" && ! -L "$ATTEST_INSTALLED_PATH" \
    && "$("$ATTEST_STAT" -c '%u:%a' "$ATTEST_INSTALLED_PATH")" == "$ATTEST_TRUSTED_UID:755" ]] \
    || die "installed attester must be a trusted regular file with mode 0755"
  # sudo's digest_only mode can pass the checked file descriptor to Bash.
  if [[ "$source_path" != "$ATTEST_INSTALLED_PATH" ]]; then
    [[ "$source_path" =~ ^/(proc/self|dev)/fd/[0-9]+$ \
      && "$source_path" -ef "$ATTEST_INSTALLED_PATH" ]] \
      || die "attester source does not match the installed command"
  fi
}

assert_output_parent() {
  local parent canonical component current metadata relative trust_root_canonical
  parent=${OUTPUT%/*}
  [[ -n "$parent" ]] || parent=/
  [[ -d "$parent" && ! -L "$parent" ]] || die "output parent must be a real directory"
  canonical=$($ATTEST_REALPATH -e -- "$parent") || die "unable to resolve output parent"
  [[ "$canonical" == "$parent" ]] || die "output parent must not contain aliases"
  trust_root_canonical=$($ATTEST_REALPATH -e -- "$ATTEST_TRUST_ROOT") \
    || die "unable to resolve trusted output root"
  [[ "$trust_root_canonical" == "$ATTEST_TRUST_ROOT" ]] \
    || die "trusted output root must not contain aliases"
  if [[ "$ATTEST_TRUST_ROOT" == / ]]; then
    [[ "$parent" == /* ]] || die "output parent is outside the trusted root"
  else
    case "$parent" in
      "$ATTEST_TRUST_ROOT"|"$ATTEST_TRUST_ROOT"/*) ;;
      *) die "output parent is outside the trusted root" ;;
    esac
  fi
  current=$ATTEST_TRUST_ROOT
  metadata=$($ATTEST_STAT -c '%u:%a' "$current") || die "unable to inspect trusted root"
  [[ "${metadata%%:*}" == "$ATTEST_TRUSTED_UID" ]] \
    || die "trusted output root has the wrong owner"
  (( (8#${metadata#*:} & 0022) == 0 )) || die "trusted output root is writable by others"
  relative=${parent#"$ATTEST_TRUST_ROOT"}
  relative=${relative#/}
  IFS=/ read -r -a components <<< "$relative"
  for component in "${components[@]}"; do
    [[ -n "$component" ]] || continue
    current=${current%/}/$component
    [[ -d "$current" && ! -L "$current" ]] || die "output parent ancestry changed"
    metadata=$($ATTEST_STAT -c '%u:%a' "$current") \
      || die "unable to inspect output parent ancestry"
    [[ "${metadata%%:*}" == "$ATTEST_TRUSTED_UID" ]] \
      || die "output parent ancestry has the wrong owner"
    (( (8#${metadata#*:} & 0022) == 0 )) \
      || die "output parent ancestry is writable by others"
  done
  [[ ! -e "$OUTPUT" && ! -L "$OUTPUT" ]] || die "output already exists"
  OUTPUT_PARENT=$parent
  OUTPUT_PARENT_ID=$($ATTEST_STAT -c '%d:%i' "$parent") \
    || die "unable to bind output parent identity"
}

read_current_host_identity_digest() {
  local machine_id boot_id digest
  [[ -f "$ATTEST_MACHINE_ID_FILE" && ! -L "$ATTEST_MACHINE_ID_FILE" \
    && -f "$ATTEST_BOOT_ID_FILE" && ! -L "$ATTEST_BOOT_ID_FILE" ]] || return 1
  machine_id=$(< "$ATTEST_MACHINE_ID_FILE")
  boot_id=$(< "$ATTEST_BOOT_ID_FILE")
  [[ "$machine_id" =~ ^[a-f0-9]{32}$ \
    && "$boot_id" =~ ^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$ ]] \
    || return 1
  digest=$(printf 'machine_id=%s\nboot_id=%s\n' "$machine_id" "$boot_id" | $ATTEST_SHA256SUM)
  digest=${digest%%[[:space:]]*}
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || return 1
  printf '%s' "$digest"
}

read_enrollment_receipt() {
  "$ATTEST_PYTHON" - \
    "$ATTEST_ENROLLMENT_RECEIPT" "$ENROLLMENT_RECEIPT_SHA256" "$ATTEST_SOURCE_UID" \
    "$REPOSITORY" "$REPOSITORY_SHA" "$EXPECTED_WORKFLOW_REF" "$EXPECTED_REF" \
    "$EXPECTED_EVENT" "$EXPECTED_JOB" "$RUNNER_NAME" "$RUNNER_LABEL" \
    "$RUNNER_REGISTRATION_ID" \
    "$RUNNER_GROUP_NAME" "$RUNNER_GROUP_ID" "$RUN_ID" "$RUN_ATTEMPT" \
    "$PLAN_DIGEST" "$MANIFEST_DIGEST" "$WORKFLOW_DIGEST" "$TEST_SCOPE_DIGEST" \
    "$EXPECTED_HOST_IDENTITY_DIGEST" "$SOURCE_CERTIFICATE_ANCHOR" \
    "$ATTEST_SOURCE_CERTIFICATE" "$ATTEST_EXPECTED_OUTPUT" <<'PY'
import hashlib
import json
import os
import stat
import sys

(
    path, expected_digest, expected_uid, repository, repository_sha, workflow_ref,
    git_ref, event_name, job_name, runner_name, runner_label, registration_id,
    runner_group_name, runner_group_id, run_id, run_attempt, plan_digest,
    manifest_digest, workflow_digest, test_scope_digest, host_identity_digest,
    source_certificate_anchor, cleanup_certificate_path, cleanup_attestation_path,
) = sys.argv[1:]
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or before.st_uid != int(expected_uid) or \
        stat.S_IMODE(before.st_mode) != 0o444:
    raise SystemExit(1)
if before.st_size <= 0 or before.st_size > 32768:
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

read_source_certificate() {
  local before opened after owner mode device inode size line key value index=0 raw=
  local source_digest completed_epoch now_epoch age
  local -a expected_keys=(
    schema version repository repository_sha workflow_ref git_ref event_name job_name
    runner_name runner_label runner_registration_id runner_group_name runner_group_id
    run_id run_attempt plan_digest manifest_digest workflow_digest test_scope_digest
    host_identity_digest source_cleanup_certificate_anchor enrollment_receipt_sha256
    completed_at job_uid ipc_cleanup permanent_restart
  )
  [[ -f "$ATTEST_SOURCE_CERTIFICATE" && ! -L "$ATTEST_SOURCE_CERTIFICATE" \
    && -r "$ATTEST_SOURCE_CERTIFICATE" ]] || die "root cleanup certificate is unavailable"
  before=$($ATTEST_STAT -c '%u:%a:%d:%i:%s' "$ATTEST_SOURCE_CERTIFICATE") \
    || die "unable to inspect root cleanup certificate"
  IFS=: read -r owner mode device inode size <<< "$before"
  [[ "$owner" == "$ATTEST_SOURCE_UID" && "$mode" == 444 \
    && "$device" =~ ^[0-9]+$ && "$inode" =~ ^[0-9]+$ \
    && "$size" =~ ^[0-9]+$ && "$size" -gt 0 && "$size" -le 16384 ]] \
    || die "root cleanup certificate ownership, mode or size is invalid"
  exec 7< "$ATTEST_SOURCE_CERTIFICATE" || die "unable to open root cleanup certificate"
  opened=$($ATTEST_STAT -L -c '%u:%a:%d:%i:%s' "$ATTEST_FD_ROOT/7") \
    || die "unable to bind opened cleanup certificate"
  [[ "$opened" == "$before" ]] || die "root cleanup certificate changed before open"
  while IFS= read -r line <&7 || [[ -n "$line" ]]; do
    raw+="$line"$'\n'
    ((index < ${#expected_keys[@]})) || die "root cleanup certificate has extra fields"
    [[ "$line" == *=* ]] || die "root cleanup certificate line is malformed"
    key=${line%%=*}
    value=${line#*=}
    [[ "$key" == "${expected_keys[$index]}" ]] \
      || die "root cleanup certificate is missing, reordered or duplicated"
    case "$key" in
      schema) SOURCE_SCHEMA=$value ;;
      version) SOURCE_VERSION=$value ;;
      repository) SOURCE_REPOSITORY=$value ;;
      repository_sha) SOURCE_REPOSITORY_SHA=$value ;;
      workflow_ref) SOURCE_WORKFLOW_REF=$value ;;
      git_ref) SOURCE_REF=$value ;;
      event_name) SOURCE_EVENT=$value ;;
      job_name) SOURCE_JOB=$value ;;
      runner_name) SOURCE_RUNNER_NAME=$value ;;
      runner_label) SOURCE_RUNNER_LABEL=$value ;;
      runner_registration_id) SOURCE_RUNNER_REGISTRATION_ID=$value ;;
      runner_group_name) SOURCE_RUNNER_GROUP_NAME=$value ;;
      runner_group_id) SOURCE_RUNNER_GROUP_ID=$value ;;
      run_id) SOURCE_RUN_ID=$value ;;
      run_attempt) SOURCE_RUN_ATTEMPT=$value ;;
      plan_digest) SOURCE_PLAN_DIGEST=$value ;;
      manifest_digest) SOURCE_MANIFEST_DIGEST=$value ;;
      workflow_digest) SOURCE_WORKFLOW_DIGEST=$value ;;
      test_scope_digest) SOURCE_TEST_SCOPE_DIGEST=$value ;;
      host_identity_digest) SOURCE_HOST_IDENTITY_DIGEST=$value ;;
      source_cleanup_certificate_anchor) SOURCE_CERTIFICATE_ANCHOR_OBSERVED=$value ;;
      enrollment_receipt_sha256) SOURCE_ENROLLMENT_RECEIPT_SHA256=$value ;;
      completed_at) SOURCE_COMPLETED_AT=$value ;;
      job_uid) SOURCE_JOB_UID=$value ;;
      ipc_cleanup) SOURCE_IPC_CLEANUP=$value ;;
      permanent_restart) SOURCE_PERMANENT_RESTART=$value ;;
      *) die "root cleanup certificate field is unsupported" ;;
    esac
    ((index += 1))
  done
  exec 7<&-
  [[ "$index" -eq "${#expected_keys[@]}" ]] || die "root cleanup certificate is incomplete"
  after=$($ATTEST_STAT -c '%u:%a:%d:%i:%s' "$ATTEST_SOURCE_CERTIFICATE") \
    || die "unable to revalidate root cleanup certificate"
  [[ "$after" == "$before" && "${#raw}" -eq "$size" ]] \
    || die "root cleanup certificate changed while being consumed"

  [[ "$SOURCE_SCHEMA" == arm-dashboard-agi-root-cleanup && "$SOURCE_VERSION" == 3 ]] \
    || die "root cleanup certificate schema is unsupported"
  [[ "$SOURCE_REPOSITORY" == "$REPOSITORY" \
    && "$SOURCE_REPOSITORY_SHA" == "$REPOSITORY_SHA" ]] \
    || die "root cleanup certificate repository binding is wrong"
  [[ "$SOURCE_WORKFLOW_REF" == "$EXPECTED_WORKFLOW_REF" \
    && "$SOURCE_REF" == "$EXPECTED_REF" && "$SOURCE_EVENT" == "$EXPECTED_EVENT" \
    && "$SOURCE_JOB" == "$EXPECTED_JOB" ]] || die "root cleanup workflow binding is wrong"
  [[ "$SOURCE_RUNNER_NAME" == "$RUNNER_NAME" \
    && "$SOURCE_RUNNER_LABEL" == "$RUNNER_LABEL" \
    && "$SOURCE_RUNNER_REGISTRATION_ID" == "$RUNNER_REGISTRATION_ID" ]] \
    || die "root cleanup runner identity is stale or mismatched"
  [[ "$SOURCE_RUNNER_GROUP_NAME" == "$RUNNER_GROUP_NAME" \
    && "$SOURCE_RUNNER_GROUP_ID" == "$RUNNER_GROUP_ID" ]] \
    || die "root cleanup runner group identity is stale or mismatched"
  [[ "$SOURCE_RUN_ID" == "$RUN_ID" && "$SOURCE_RUN_ATTEMPT" == "$RUN_ATTEMPT" ]] \
    || die "root cleanup run identity is stale or mismatched"
  [[ "$SOURCE_PLAN_DIGEST" == "$PLAN_DIGEST" \
    && "$SOURCE_MANIFEST_DIGEST" == "$MANIFEST_DIGEST" \
    && "$SOURCE_WORKFLOW_DIGEST" == "$WORKFLOW_DIGEST" \
    && "$SOURCE_TEST_SCOPE_DIGEST" == "$TEST_SCOPE_DIGEST" ]] \
    || die "root cleanup digest binding is stale or mismatched"
  [[ "$SOURCE_CERTIFICATE_ANCHOR_OBSERVED" == "$SOURCE_CERTIFICATE_ANCHOR" \
    && "$SOURCE_ENROLLMENT_RECEIPT_SHA256" == "$ENROLLMENT_RECEIPT_SHA256" ]] \
    || die "root cleanup enrollment binding is stale or mismatched"
  [[ "$SOURCE_HOST_IDENTITY_DIGEST" =~ ^[a-f0-9]{64}$ \
    && "$SOURCE_JOB_UID" =~ ^[1-9][0-9]{0,9}$ \
    && "$SOURCE_IPC_CLEANUP" == verified \
    && "$SOURCE_PERMANENT_RESTART" == requested ]] \
    || die "root cleanup verification fields are invalid"
  [[ "$SOURCE_COMPLETED_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \
    || die "root cleanup completion timestamp is invalid"
  CURRENT_HOST_IDENTITY_DIGEST=$(read_current_host_identity_digest) \
    || die "unable to identify the current host and boot"
  [[ "$SOURCE_HOST_IDENTITY_DIGEST" == "$CURRENT_HOST_IDENTITY_DIGEST" ]] \
    || die "root cleanup certificate belongs to an unrelated host or boot"
  [[ "$CURRENT_HOST_IDENTITY_DIGEST" == "$EXPECTED_HOST_IDENTITY_DIGEST" ]] \
    || die "operator host identity anchor does not match the cleanup host"
  completed_epoch=$($ATTEST_DATE -u -d "$SOURCE_COMPLETED_AT" +%s) \
    || die "root cleanup completion timestamp cannot be parsed"
  now_epoch=$($ATTEST_DATE -u +%s) || die "current UTC time is unavailable"
  [[ "$completed_epoch" =~ ^[0-9]+$ && "$now_epoch" =~ ^[0-9]+$ ]] \
    || die "cleanup certificate time values are invalid"
  age=$((now_epoch - completed_epoch))
  ((age <= MAX_SOURCE_AGE_SECONDS && age >= -MAX_FUTURE_SKEW_SECONDS)) \
    || die "root cleanup certificate is stale or from the future"
  source_digest=$(printf '%s' "$raw" | $ATTEST_SHA256SUM) \
    || die "unable to digest root cleanup certificate"
  SOURCE_CERTIFICATE_DIGEST=${source_digest%%[[:space:]]*}
  [[ "$SOURCE_CERTIFICATE_DIGEST" =~ ^[a-f0-9]{64}$ ]] \
    || die "root cleanup certificate digest is invalid"
}

service_state() {
  local service=$1 state
  state=$($ATTEST_SYSTEMCTL is-active "$service" 2>/dev/null || true)
  if [[ "$state" != inactive && "$state" != unknown ]]; then
    die "one-job service is not inactive: $service"
    return 1
  fi
  printf 'inactive'
}

assert_services_inactive() {
  RUNNER_SERVICE_STATE=$(service_state "$RUNNER_SERVICE") || return 1
  CLEANUP_SERVICE_STATE=$(service_state "$CLEANUP_SERVICE") || return 1
}

argument_references_install_dir() {
  local argument=$1 prefix preceding
  [[ "$argument" == "$INSTALL_DIR" || "$argument" == "$INSTALL_DIR/"* ]] && return 0
  [[ "$argument" == *"$INSTALL_DIR/"* ]] || return 1
  prefix=${argument%%"$INSTALL_DIR/"*}
  preceding=${prefix: -1}
  case "$preceding" in
    [A-Za-z0-9._/+~-]) return 1 ;;
    *) return 0 ;;
  esac
}

assert_no_runner_processes() (
  local process_dir cmdline argument pid count=0 bytes=0
  [[ -d "$ATTEST_PROC_ROOT" && ! -L "$ATTEST_PROC_ROOT" ]] \
    || die "process filesystem is unavailable or untrusted"
  for process_dir in "$ATTEST_PROC_ROOT"/[0-9]*; do
    [[ -d "$process_dir" && ! -L "$process_dir" ]] || continue
    pid=${process_dir##*/}
    [[ "$pid" =~ ^[0-9]+$ ]] || continue
    ((count += 1))
    ((count <= 1000000)) || die "process inventory exceeds safety bound"
    cmdline=$process_dir/cmdline
    [[ ! -e "$cmdline" ]] && continue
    [[ -f "$cmdline" && ! -L "$cmdline" && -r "$cmdline" ]] \
      || die "process command line is unreadable or untrusted"
    if ! exec 8< "$cmdline"; then
      [[ ! -d "$process_dir" ]] && continue
      die "process command line could not be opened"
    fi
    while IFS= read -r -d '' argument || [[ -n "$argument" ]]; do
      ((bytes += ${#argument} + 1))
      ((bytes <= 16777216)) || die "process inventory exceeds safety bound"
      argument_references_install_dir "$argument" && die "one-job runner process remains"
    done <&8
    exec 8<&-
  done
)

assert_accounts_groups_paths_mounts_absent() {
  local account group path mounts target count=0
  for account in "$CONTROL_USER" "$JOB_USER"; do
    ! $ATTEST_ID "$account" >/dev/null 2>&1 || die "one-time account remains"
    ! $ATTEST_GETENT passwd "$account" >/dev/null 2>&1 || die "one-time passwd entry remains"
  done
  for group in "$CONTROL_GROUP" "$JOB_GROUP" "$WORK_GROUP"; do
    ! $ATTEST_GETENT group "$group" >/dev/null 2>&1 || die "one-time group remains"
  done
  for path in \
    "$ATTEST_ROOT_PREFIX$INSTALL_DIR" "$ATTEST_ROOT_PREFIX$STATE_DIR" \
    "$ATTEST_ROOT_PREFIX/home/$CONTROL_USER" "$ATTEST_ROOT_PREFIX/home/$JOB_USER" \
    "$ATTEST_ROOT_PREFIX/etc/systemd/system/$RUNNER_SERVICE" \
    "$ATTEST_ROOT_PREFIX/etc/systemd/system/$CLEANUP_SERVICE" \
    "$ATTEST_ROOT_PREFIX/etc/systemd/system/github-actions-runner-agi.service.d/90-agi-libkrun-cleanup.conf" \
    "$ATTEST_ROOT_PREFIX/usr/local/libexec/agi-libkrun-cleanup" \
    "$ATTEST_ROOT_PREFIX/usr/local/libexec/agi-libkrun-admission-hook.sh" \
    "$ATTEST_ROOT_PREFIX/usr/local/libexec/agi-libkrun-sandbox-exec" \
    "$ATTEST_ROOT_PREFIX/usr/local/libexec/agi-libkrun-command-guard" \
    "$ATTEST_ROOT_PREFIX/usr/local/libexec/agi-libkrun-config-exec" \
    "$ATTEST_ROOT_PREFIX/etc/agi-libkrun-admission.conf"; do
    [[ ! -e "$path" && ! -L "$path" ]] || die "one-job runner path remains"
  done
  mounts=$($ATTEST_FINDMNT -rn -o TARGET) || die "unable to inspect mounted filesystems"
  ((${#mounts} <= 1048576)) || die "mount inventory exceeds safety bound"
  while IFS= read -r target; do
    [[ -n "$target" ]] || continue
    ((count += 1))
    ((count <= 8192)) || die "mount inventory exceeds safety bound"
    case "$target" in
      "$INSTALL_DIR"|"$INSTALL_DIR"/*) die "one-job workspace or temporary mount remains" ;;
    esac
  done <<< "$mounts"
}

canonical_claim() {
  printf '%s' \
    '{"attested_at":"' "$ATTESTED_AT" '","cleanup_completed_at":"' "$SOURCE_COMPLETED_AT" \
    '","enrollment_receipt_sha256":"' "$ENROLLMENT_RECEIPT_SHA256" \
    '","event_name":"' "$EXPECTED_EVENT" '","evidence":{"accounts_absent":true,"cleanup_service":"' "$CLEANUP_SERVICE_STATE" \
    '","groups_absent":true,"ipc_cleanup":"verified","listener_absent":true,"matching_processes_absent":true,"permanent_restart":"requested","runner_service":"' \
    "$RUNNER_SERVICE_STATE" '","workspace_mounts_absent":true,"workspace_paths_absent":true},"git_ref":"' \
    "$EXPECTED_REF" '","host_identity_digest":"' "$CURRENT_HOST_IDENTITY_DIGEST" \
    '","job_name":"' "$EXPECTED_JOB" '","job_uid":"' "$SOURCE_JOB_UID" \
    '","manifest_digest":"' "$MANIFEST_DIGEST" '","plan_digest":"' "$PLAN_DIGEST" \
    '","repository":"' "$REPOSITORY" '","repository_sha":"' "$REPOSITORY_SHA" \
    '","run_attempt":"' "$RUN_ATTEMPT" '","run_id":"' "$RUN_ID" \
    '","runner_group_id":"' "$RUNNER_GROUP_ID" '","runner_group_name":"' "$RUNNER_GROUP_NAME" \
    '","runner_label":"' "$RUNNER_LABEL" '","runner_name":"' "$RUNNER_NAME" \
    '","runner_registration_id":"' "$RUNNER_REGISTRATION_ID" \
    '","schema":"' "$SCHEMA" '","source_cleanup_certificate_anchor":"' \
    "$SOURCE_CERTIFICATE_ANCHOR" '","source_cleanup_certificate_sha256":"' \
    "$SOURCE_CERTIFICATE_DIGEST" '","test_scope_digest":"' "$TEST_SCOPE_DIGEST" \
    '","version":' "$VERSION" ',"workflow_digest":"' "$WORKFLOW_DIGEST" \
    '","workflow_ref":"' "$EXPECTED_WORKFLOW_REF" '"}'
}

publish_certificate() (
  local claim evidence_digest certificate certificate_digest observed_digest
  local temporary parent_id mode owner
  ATTESTED_AT=$($ATTEST_DATE -u +%Y-%m-%dT%H:%M:%SZ) \
    || die "unable to create attestation timestamp"
  [[ "$ATTESTED_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] \
    || die "attestation timestamp is invalid"
  claim=$(canonical_claim)
  evidence_digest=$(printf '%s' "$claim" | $ATTEST_SHA256SUM) \
    || die "unable to digest cleanup evidence"
  evidence_digest=${evidence_digest%%[[:space:]]*}
  [[ "$evidence_digest" =~ ^[a-f0-9]{64}$ ]] || die "cleanup evidence digest is invalid"
  certificate=${claim/,\"git_ref\"/,\"evidence_digest\":\"$evidence_digest\",\"git_ref\"}
  ((${#certificate} <= 32768)) || die "cleanup certificate exceeds safety bound"
  certificate_digest=$(printf '%s\n' "$certificate" | $ATTEST_SHA256SUM) \
    || die "unable to digest cleanup certificate"
  certificate_digest=${certificate_digest%%[[:space:]]*}
  [[ "$certificate_digest" =~ ^[a-f0-9]{64}$ ]] || die "cleanup certificate digest is invalid"

  temporary=
  trap '[[ -z "${temporary:-}" ]] || "$ATTEST_RM" -f -- "$temporary"' EXIT HUP INT TERM
  temporary=$($ATTEST_MKTEMP "$OUTPUT_PARENT/.${OUTPUT##*/}.tmp.XXXXXXXX") \
    || die "unable to create atomic output"
  [[ -f "$temporary" && ! -L "$temporary" ]] || die "atomic output is not a regular file"
  printf '%s\n' "$certificate" > "$temporary" || die "unable to write cleanup certificate"
  $ATTEST_CHOWN 0:0 "$temporary" || die "unable to set cleanup certificate ownership"
  $ATTEST_CHMOD 0444 "$temporary" || die "unable to set cleanup certificate mode"
  owner=$($ATTEST_STAT -c %u "$temporary") || die "unable to verify certificate owner"
  mode=$($ATTEST_STAT -c %a "$temporary") || die "unable to verify certificate mode"
  [[ "$owner" == "$ATTEST_PUBLISHED_UID" && "$mode" == 444 ]] \
    || die "cleanup certificate ownership or mode is invalid"
  $ATTEST_SYNC -f "$temporary" || die "unable to flush cleanup certificate"
  parent_id=$($ATTEST_STAT -c '%d:%i' "$OUTPUT_PARENT") \
    || die "unable to revalidate output parent"
  [[ "$parent_id" == "$OUTPUT_PARENT_ID" && ! -e "$OUTPUT" && ! -L "$OUTPUT" ]] \
    || die "output parent or destination changed"
  $ATTEST_LN -- "$temporary" "$OUTPUT" \
    || die "unable to publish cleanup certificate without replacement"
  $ATTEST_RM -f -- "$temporary"
  temporary=
  $ATTEST_SYNC -f "$OUTPUT" || die "unable to flush published certificate"
  observed_digest=$($ATTEST_SHA256SUM "$OUTPUT") || die "unable to verify published certificate"
  observed_digest=${observed_digest%%[[:space:]]*}
  [[ "$observed_digest" == "$certificate_digest" ]] || die "published certificate changed"
  printf 'cleanup_attestation=verified\ncleanup_attestation_sha256=%s\ncleanup_attestation_json=%s\n' \
    "$certificate_digest" "$certificate"
)

acquire_lifecycle_lock() {
  exec 9>"$ATTEST_LIFECYCLE_LOCK"
  "$ATTEST_FLOCK" -w 30 9 \
    || die "AGI lifecycle lock remained busy for 30 seconds"
}

attest_cleanup() {
  parse_arguments "$@"
  configure_run_evidence_paths
  assert_command_backend
  acquire_lifecycle_lock
  assert_output_parent
  read_enrollment_receipt \
    || die "root-generated enrollment receipt is unavailable or invalid"
  read_source_certificate
  assert_services_inactive
  assert_no_runner_processes
  assert_accounts_groups_paths_mounts_absent
  publish_certificate
}

retire_attestation() {
  local output expected_digest runner_label registration_id enrollment_digest
  local metadata observed_digest run_directory source_certificate enrollment_receipt
  output=
  expected_digest=
  runner_label=
  registration_id=
  enrollment_digest=
  local -a entries
  while (($# > 0)); do
    (($# >= 2)) || die "retirement arguments are incomplete"
    case "$1" in
      --retire-output) set_once output "$2" ;;
      --expected-output-sha) set_once expected_digest "$2" ;;
      --runner-label) set_once runner_label "$2" ;;
      --runner-registration-id) set_once registration_id "$2" ;;
      --enrollment-receipt-sha256) set_once enrollment_digest "$2" ;;
      *) die "retirement option is unsupported" ;;
    esac
    shift 2
  done
  [[ "$runner_label" =~ ^agi-libkrun-[a-f0-9]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}$ \
    && "$registration_id" =~ ^[1-9][0-9]{0,19}$ ]] \
    || die "retirement runner identity is invalid"
  [[ "$expected_digest" =~ ^[a-f0-9]{64}$ ]] \
    || die "retirement output digest is invalid"
  [[ "$enrollment_digest" =~ ^[a-f0-9]{64}$ ]] \
    || die "retirement enrollment digest is invalid"
  run_directory="$ATTEST_EVIDENCE_ROOT/$runner_label-$registration_id"
  source_certificate="$run_directory/root-cleanup.txt"
  enrollment_receipt="$run_directory/enrollment-receipt.json"
  [[ "$output" == "$run_directory/cleanup-attestation.json" ]] \
    || die "retirement output path is invalid"
  [[ "$ATTEST_INSTALLED_PATH" == "$DEFAULT_ATTESTER_PATH" \
    && "$ATTEST_EVIDENCE_ROOT" == "$DEFAULT_EVIDENCE_ROOT" ]] \
    || die "retirement boundary changed"
  acquire_lifecycle_lock
  [[ -f "$output" && ! -L "$output" ]] || die "attestation output is unavailable"
  metadata=$($ATTEST_STAT -c '%u:%a' "$output") \
    || die "unable to inspect attestation output"
  [[ "$metadata" == 0:444 ]] || die "attestation output ownership or mode is invalid"
  observed_digest=$($ATTEST_SHA256SUM "$output") \
    || die "unable to digest attestation output"
  observed_digest=${observed_digest%%[[:space:]]*}
  [[ "$observed_digest" == "$expected_digest" ]] \
    || die "attestation output digest changed before retirement"
  [[ -f "$source_certificate" && ! -L "$source_certificate" \
    && "$($ATTEST_STAT -c '%u:%a' "$source_certificate")" == 0:444 ]] \
    || die "source cleanup certificate is unavailable for retirement"
  [[ -f "$enrollment_receipt" && ! -L "$enrollment_receipt" \
    && "$($ATTEST_STAT -c '%u:%a' "$enrollment_receipt")" == 0:444 ]] \
    || die "enrollment receipt is unavailable for retirement"
  observed_digest=$($ATTEST_SHA256SUM "$enrollment_receipt") \
    || die "unable to digest enrollment receipt before retirement"
  observed_digest=${observed_digest%%[[:space:]]*}
  [[ "$observed_digest" == "$enrollment_digest" ]] \
    || die "enrollment receipt digest changed before retirement"
  [[ -f "$ATTEST_INSTALLED_PATH" && ! -L "$ATTEST_INSTALLED_PATH" \
    && "$($ATTEST_STAT -c '%u:%a' "$ATTEST_INSTALLED_PATH")" == 0:755 ]] \
    || die "installed cleanup attester is unavailable for retirement"
  shopt -s nullglob dotglob
  entries=("$run_directory"/*)
  shopt -u nullglob dotglob
  [[ "${#entries[@]}" -eq 3 ]] \
    || die "unexpected files exist in the run-scoped evidence directory"
  $ATTEST_RM -f -- \
    "$output" "$source_certificate" "$enrollment_receipt" "$ATTEST_INSTALLED_PATH" \
    || die "unable to retire cleanup evidence"
  $ATTEST_RMDIR -- "$run_directory" \
    || die "unable to retire run-scoped evidence directory"
  $ATTEST_RMDIR -- "$ATTEST_EVIDENCE_ROOT" \
    || die "unretired lifecycle evidence remains"
  $ATTEST_SYNC -f /var/lib || die "unable to flush cleanup evidence retirement"
  [[ ! -e "$output" && ! -L "$output" \
    && ! -e "$source_certificate" && ! -L "$source_certificate" \
    && ! -e "$enrollment_receipt" && ! -L "$enrollment_receipt" \
    && ! -e "$ATTEST_INSTALLED_PATH" && ! -L "$ATTEST_INSTALLED_PATH" \
    && ! -e "$run_directory" && ! -L "$run_directory" \
    && ! -e "$ATTEST_EVIDENCE_ROOT" && ! -L "$ATTEST_EVIDENCE_ROOT" ]] \
    || die "cleanup evidence retirement is incomplete"
  printf 'cleanup_attestation_retired=verified\n'
}

production_main() {
  [[ "$EUID" -eq 0 ]] || die "run this command as root"
  readonly ATTEST_SYSTEMCTL=/usr/bin/systemctl
  readonly ATTEST_FINDMNT=/usr/bin/findmnt
  readonly ATTEST_ID=/usr/bin/id
  readonly ATTEST_GETENT=/usr/bin/getent
  readonly ATTEST_STAT=/usr/bin/stat
  readonly ATTEST_REALPATH=/usr/bin/realpath
  readonly ATTEST_MKTEMP=/usr/bin/mktemp
  readonly ATTEST_SHA256SUM=/usr/bin/sha256sum
  readonly ATTEST_CHOWN=/usr/bin/chown
  readonly ATTEST_CHMOD=/usr/bin/chmod
  readonly ATTEST_LN=/usr/bin/ln
  readonly ATTEST_RM=/usr/bin/rm
  readonly ATTEST_RMDIR=/usr/bin/rmdir
  readonly ATTEST_SYNC=/usr/bin/sync
  readonly ATTEST_DATE=/usr/bin/date
  readonly ATTEST_FLOCK=/usr/bin/flock
  readonly ATTEST_PYTHON=/usr/bin/python3
  readonly ATTEST_ROOT_PREFIX=
  readonly ATTEST_PROC_ROOT=/proc
  readonly ATTEST_TRUST_ROOT=/
  readonly ATTEST_TRUSTED_UID=0
  readonly ATTEST_PUBLISHED_UID=0
  readonly ATTEST_SOURCE_UID=0
  readonly ATTEST_INSTALLED_PATH=$DEFAULT_ATTESTER_PATH
  readonly ATTEST_EVIDENCE_ROOT=$DEFAULT_EVIDENCE_ROOT
  readonly ATTEST_LIFECYCLE_LOCK=$DEFAULT_LIFECYCLE_LOCK
  readonly ATTEST_PRODUCTION_MODE=true
  readonly ATTEST_MACHINE_ID_FILE=/etc/machine-id
  readonly ATTEST_BOOT_ID_FILE=/proc/sys/kernel/random/boot_id
  readonly ATTEST_FD_ROOT=/proc/$$/fd
  assert_trusted_script
  assert_command_backend
  if [[ "$#" -eq 1 && "$1" == --check-installation ]]; then
    printf 'cleanup_attester_installation=verified\n'
  elif [[ "${1:-}" == --retire-output ]]; then
    retire_attestation "$@"
  else
    attest_cleanup "$@"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  production_main "$@"
fi
