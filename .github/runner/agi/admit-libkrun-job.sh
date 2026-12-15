#!/usr/bin/env bash
set -Eeuo pipefail

CONFIG=${1:-/etc/agi-libkrun-admission.conf}
MACHINE_ID_FILE=/etc/machine-id
BOOT_ID_FILE=/proc/sys/kernel/random/boot_id
RUNNER_METADATA=/opt/actions-runner-libkrun/.runner

fail() {
  printf 'AGI runner admission denied: %s\n' "$1" >&2
  exit 1
}

[[ "$CONFIG" == /etc/agi-libkrun-admission.conf ]] \
  || fail "unexpected admission configuration path"
[[ -f "$CONFIG" && ! -L "$CONFIG" && -r "$CONFIG" ]] \
  || fail "missing root-owned admission configuration"
[[ "$(/usr/bin/stat -c '%u:%a' "$CONFIG")" == 0:640 ]] \
  || fail "admission configuration ownership or mode is invalid"
CONFIG_ID=$(/usr/bin/stat -c '%d:%i:%s' "$CONFIG") \
  || fail "unable to bind admission configuration identity"
CONFIG_SIZE=${CONFIG_ID##*:}
[[ "$CONFIG_SIZE" =~ ^[0-9]+$ && "$CONFIG_SIZE" -gt 0 && "$CONFIG_SIZE" -le 8192 ]] \
  || fail "admission configuration size is invalid"

expected_keys=(
  schema version repository repository_sha workflow_ref git_ref event_name job_name
  runner_name runner_label runner_registration_id runner_group_name runner_group_id
  run_id run_attempt plan_digest manifest_digest workflow_digest test_scope_digest
  host_identity_digest source_cleanup_certificate_anchor evidence_directory
  enrollment_receipt_path enrollment_receipt_sha256 cleanup_certificate_path
  cleanup_attestation_path
)
index=0
while IFS= read -r line || [[ -n "$line" ]]; do
  ((index < ${#expected_keys[@]})) || fail "admission configuration has extra fields"
  [[ "$line" == *=* ]] || fail "admission configuration line is malformed"
  key=${line%%=*}
  value=${line#*=}
  [[ "$key" == "${expected_keys[$index]}" ]] \
    || fail "admission configuration is missing, reordered or duplicated"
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
    *) fail "admission configuration field is unsupported" ;;
  esac
  ((index += 1))
done < "$CONFIG"
[[ "$index" -eq "${#expected_keys[@]}" ]] \
  || fail "admission configuration is incomplete"
[[ "$(/usr/bin/stat -c '%d:%i:%s' "$CONFIG")" == "$CONFIG_ID" ]] \
  || fail "admission configuration changed while being read"

[[ "$CONFIG_SCHEMA" == arm-dashboard-agi-admission && "$CONFIG_VERSION" == 3 ]] \
  || fail "admission configuration schema is unsupported"
[[ "$EXPECTED_REPOSITORY" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] \
  || fail "configured repository is invalid"
[[ "$EXPECTED_SHA" =~ ^[a-f0-9]{40}$ ]] || fail "configured SHA is invalid"
runner_name_digest=$(printf \
  'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
  "$EXPECTED_REPOSITORY" "$EXPECTED_SHA" "$EXPECTED_RUN_ID" \
  "$EXPECTED_RUN_ATTEMPT" | /usr/bin/sha256sum)
runner_name_digest=${runner_name_digest%%[[:space:]]*}
derived_runner_name="agi-libkrun-v1-${runner_name_digest:0:48}"
[[ "$EXPECTED_RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ \
  && "$EXPECTED_RUNNER_NAME" == "$derived_runner_name" \
  && "$EXPECTED_RUNNER_LABEL" =~ ^agi-libkrun-[a-f0-9]{40}-r[1-9][0-9]{0,19}-a[1-9][0-9]{0,5}$ \
  && "$EXPECTED_RUNNER_LABEL" == "agi-libkrun-$EXPECTED_SHA-r$EXPECTED_RUN_ID-a$EXPECTED_RUN_ATTEMPT" \
  && "$EXPECTED_RUNNER_REGISTRATION_ID" =~ ^[1-9][0-9]{0,19}$ ]] \
  || fail "configured runner identity is invalid"
[[ "$EXPECTED_RUNNER_GROUP_NAME" == ecosystem-dashboard-agi \
  && "$EXPECTED_RUNNER_GROUP_ID" =~ ^[1-9][0-9]{0,19}$ ]] \
  || fail "configured runner group identity is invalid"
[[ "$EXPECTED_RUN_ID" =~ ^[1-9][0-9]{0,19}$ \
  && "$EXPECTED_RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]] \
  || fail "configured GitHub run identity is invalid"
for digest in \
  "$EXPECTED_PLAN_DIGEST" "$EXPECTED_MANIFEST_DIGEST" \
  "$EXPECTED_WORKFLOW_DIGEST" "$EXPECTED_TEST_SCOPE_DIGEST" \
  "$EXPECTED_HOST_IDENTITY_DIGEST" "$EXPECTED_SOURCE_CERTIFICATE_ANCHOR" \
  "$EXPECTED_ENROLLMENT_RECEIPT_SHA256"; do
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || fail "configured digest is invalid"
done
RUN_EVIDENCE_DIRECTORY="/var/lib/agi-libkrun-evidence/$EXPECTED_RUNNER_LABEL-$EXPECTED_RUNNER_REGISTRATION_ID"
[[ "$EXPECTED_EVIDENCE_DIRECTORY" == "$RUN_EVIDENCE_DIRECTORY" \
  && "$EXPECTED_ENROLLMENT_RECEIPT" == "$RUN_EVIDENCE_DIRECTORY/enrollment-receipt.json" \
  && "$EXPECTED_CLEANUP_CERTIFICATE" == "$RUN_EVIDENCE_DIRECTORY/root-cleanup.txt" \
  && "$EXPECTED_CLEANUP_ATTESTATION" == "$RUN_EVIDENCE_DIRECTORY/cleanup-attestation.json" ]] \
  || fail "configured lifecycle evidence paths are invalid"

/usr/bin/python3 - \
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
import hashlib
import json
import os
import stat
import sys

(
    path,
    expected_digest,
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
) = sys.argv[1:]

before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or stat.S_IMODE(before.st_mode) != 0o444:
    raise SystemExit("AGI runner admission denied: enrollment receipt is untrusted")
if before.st_size <= 0 or before.st_size > 32768:
    raise SystemExit("AGI runner admission denied: enrollment receipt size is invalid")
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
        raise SystemExit("AGI runner admission denied: enrollment receipt changed")
    raw = os.read(descriptor, 32769)
    if len(raw) != opened.st_size:
        raise SystemExit("AGI runner admission denied: enrollment receipt read is incomplete")
finally:
    os.close(descriptor)

def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("ascii"), object_pairs_hook=no_duplicates)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
    raise SystemExit("AGI runner admission denied: enrollment receipt is malformed") from error
expected_keys = {
    "cleanup_attestation_path",
    "cleanup_certificate_path",
    "enrolled_at",
    "event_name",
    "git_ref",
    "host_identity_digest",
    "job_name",
    "manifest_digest",
    "plan_digest",
    "repository",
    "repository_sha",
    "run_attempt",
    "run_id",
    "runner_group_id",
    "runner_group_name",
    "runner_label",
    "runner_name",
    "runner_registration_id",
    "schema",
    "source_cleanup_certificate_anchor",
    "test_scope_digest",
    "version",
    "workflow_digest",
    "workflow_ref",
}
if not isinstance(payload, dict) or set(payload) != expected_keys:
    raise SystemExit("AGI runner admission denied: enrollment receipt schema is not closed")
canonical = (
    json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n"
).encode("ascii")
if canonical != raw or hashlib.sha256(raw).hexdigest() != expected_digest:
    raise SystemExit("AGI runner admission denied: enrollment receipt is not canonical or digest-bound")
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
    "workflow_digest": workflow_digest,
    "workflow_ref": workflow_ref,
}
for key, expected_value in expected.items():
    if payload.get(key) != expected_value:
        raise SystemExit(f"AGI runner admission denied: enrollment receipt mismatch: {key}")
if payload.get("version") != 1:
    raise SystemExit("AGI runner admission denied: enrollment receipt version is unsupported")
enrolled_at = payload.get("enrolled_at")
if not isinstance(enrolled_at, str) or len(enrolled_at) != 20 or not enrolled_at.endswith("Z"):
    raise SystemExit("AGI runner admission denied: enrollment receipt timestamp is invalid")
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != (
    before.st_dev,
    before.st_ino,
    before.st_size,
):
    raise SystemExit("AGI runner admission denied: enrollment receipt was replaced")
PY

[[ -f "$MACHINE_ID_FILE" && ! -L "$MACHINE_ID_FILE" \
  && -f "$BOOT_ID_FILE" && ! -L "$BOOT_ID_FILE" ]] \
  || fail "host identity inputs are unavailable"
machine_id=$(< "$MACHINE_ID_FILE")
boot_id=$(< "$BOOT_ID_FILE")
[[ "$machine_id" =~ ^[a-f0-9]{32}$ \
  && "$boot_id" =~ ^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$ ]] \
  || fail "host identity inputs are invalid"
host_identity_digest=$(printf 'machine_id=%s\nboot_id=%s\n' \
  "$machine_id" "$boot_id" | /usr/bin/sha256sum)
host_identity_digest=${host_identity_digest%%[[:space:]]*}
[[ "$host_identity_digest" == "$EXPECTED_HOST_IDENTITY_DIGEST" ]] \
  || fail "job is running on an unrelated host or boot"

[[ "${GITHUB_REPOSITORY:-}" == "$EXPECTED_REPOSITORY" ]] || fail "unexpected repository"
[[ "${GITHUB_SHA:-}" == "$EXPECTED_SHA" ]] || fail "workflow SHA is not the reviewed commit"
[[ "${GITHUB_WORKFLOW_REF:-}" == "$EXPECTED_WORKFLOW_REF" ]] \
  || fail "unexpected caller workflow or ref"
[[ "${GITHUB_REF:-}" == "$EXPECTED_REF" ]] || fail "unexpected Git ref"
[[ "${GITHUB_EVENT_NAME:-}" == "$EXPECTED_EVENT" ]] || fail "unexpected event"
[[ "${GITHUB_JOB:-}" == "$EXPECTED_JOB" ]] || fail "unexpected job"
[[ "${GITHUB_RUN_ID:-}" == "$EXPECTED_RUN_ID" ]] || fail "unexpected GitHub run ID"
[[ "${GITHUB_RUN_ATTEMPT:-}" == "$EXPECTED_RUN_ATTEMPT" ]] \
  || fail "unexpected GitHub run attempt"
[[ "${AGI_PLAN_DIGEST:-}" == "$EXPECTED_PLAN_DIGEST" ]] || fail "unexpected plan digest"
[[ "${AGI_MANIFEST_DIGEST:-}" == "$EXPECTED_MANIFEST_DIGEST" ]] \
  || fail "unexpected manifest digest"
[[ "${AGI_WORKFLOW_DIGEST:-}" == "$EXPECTED_WORKFLOW_DIGEST" ]] \
  || fail "unexpected workflow digest"
[[ "${AGI_TEST_SCOPE_DIGEST:-}" == "$EXPECTED_TEST_SCOPE_DIGEST" ]] \
  || fail "unexpected test-scope digest"
[[ "${GITHUB_ACTOR:-}" =~ ^(ranimandepudi|pareenaverma)$ ]] \
  || fail "actor is not allowlisted"
[[ "${GITHUB_TRIGGERING_ACTOR:-}" =~ ^(ranimandepudi|pareenaverma)$ ]] \
  || fail "triggering actor is not allowlisted"
[[ "${RUNNER_NAME:-}" == "$EXPECTED_RUNNER_NAME" ]] \
  || fail "runner name does not match one-time identity"
[[ "${RUNNER_OS:-}" == Linux ]] || fail "unexpected runner OS"
[[ "${RUNNER_ARCH:-}" == ARM64 ]] || fail "unexpected runner architecture"
# BEGIN_ADMISSION_RUNNER_METADATA_VALIDATOR
ACTUAL_RUNNER_REGISTRATION_ID=$(/usr/bin/python3 - \
  "$RUNNER_METADATA" "$EXPECTED_RUNNER_NAME" <<'PY'
import json
import os
import stat
import sys

path, expected_name = sys.argv[1:]
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != 0o600:
    raise SystemExit("AGI runner admission denied: runner metadata is untrusted")
if before.st_size <= 0 or before.st_size > 65536:
    raise SystemExit("AGI runner admission denied: runner metadata size is invalid")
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
        raise SystemExit("AGI runner admission denied: runner metadata changed")
    raw = os.read(descriptor, 65537)
finally:
    os.close(descriptor)

def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=no_duplicates)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
    raise SystemExit("AGI runner admission denied: runner metadata is malformed") from error
registration_id = payload.get("agentId")
if isinstance(registration_id, bool) or not isinstance(registration_id, int) or registration_id <= 0:
    raise SystemExit("AGI runner admission denied: runner registration ID is invalid")
if payload.get("agentName") != expected_name:
    raise SystemExit("AGI runner admission denied: runner metadata name is stale")
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != (
    before.st_dev,
    before.st_ino,
    before.st_size,
):
    raise SystemExit("AGI runner admission denied: runner metadata was replaced")
print(registration_id)
PY
# END_ADMISSION_RUNNER_METADATA_VALIDATOR
) || fail "unable to bind the local runner registration"
[[ "$ACTUAL_RUNNER_REGISTRATION_ID" == "$EXPECTED_RUNNER_REGISTRATION_ID" ]] \
  || fail "runner registration ID does not match preparation"
[[ -f "${GITHUB_EVENT_PATH:-}" && ! -L "$GITHUB_EVENT_PATH" \
  && -r "$GITHUB_EVENT_PATH" ]] || fail "workflow event payload is unavailable"

# BEGIN_WORKFLOW_EVENT_VALIDATOR
/usr/bin/python3 - "$GITHUB_EVENT_PATH" "$EXPECTED_RUNNER_LABEL" "$EXPECTED_SHA" \
  "$EXPECTED_RUN_ID" "$EXPECTED_RUN_ATTEMPT" "$EXPECTED_REF" \
  "$EXPECTED_REPOSITORY" "$GITHUB_ACTOR" <<'PY'
import json
import os
import stat
import sys

path, runner, reviewed_sha, run_id, run_attempt, expected_ref, repository, actor = sys.argv[1:]
maximum_bytes = 1024 * 1024
before = os.lstat(path)
if not stat.S_ISREG(before.st_mode) or before.st_size <= 0 or before.st_size > maximum_bytes:
    raise SystemExit("AGI runner admission denied: workflow_dispatch payload is invalid")
flags = os.O_RDONLY | os.O_CLOEXEC
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
descriptor = os.open(path, flags)
try:
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino, opened.st_size) != \
            (before.st_dev, before.st_ino, before.st_size):
        raise SystemExit("AGI runner admission denied: workflow_dispatch payload changed")
    raw = os.read(descriptor, maximum_bytes + 1)
    if len(raw) != opened.st_size or len(raw) > maximum_bytes:
        raise SystemExit("AGI runner admission denied: workflow_dispatch payload size changed")
finally:
    os.close(descriptor)
after = os.lstat(path)
if (after.st_dev, after.st_ino, after.st_size) != \
        (before.st_dev, before.st_ino, before.st_size):
    raise SystemExit("AGI runner admission denied: workflow_dispatch payload was replaced")
def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result

try:
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates)
except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
    raise SystemExit(
        "AGI runner admission denied: workflow_dispatch payload is malformed"
    ) from error
allowed_top_level = {
    "enterprise",
    "inputs",
    "installation",
    "organization",
    "ref",
    "repository",
    "sender",
    "workflow",
}
required_top_level = {"inputs", "ref", "repository", "sender"}
if not isinstance(payload, dict) or not required_top_level.issubset(payload) or \
        not set(payload).issubset(allowed_top_level) or payload.get("ref") != expected_ref:
    raise SystemExit("AGI runner admission denied: workflow_dispatch ref is unexpected")
inputs = payload.get("inputs")
if not isinstance(inputs, dict) or set(inputs) != {"reviewed_commit_sha"} or \
        inputs["reviewed_commit_sha"] != reviewed_sha:
    raise SystemExit("AGI runner admission denied: reviewed dispatch input is unexpected")
repository_payload = payload.get("repository")
if not isinstance(repository_payload, dict) or \
        repository_payload.get("full_name") != repository:
    raise SystemExit("AGI runner admission denied: dispatch repository is unexpected")
sender = payload.get("sender")
if not isinstance(sender, dict) or sender.get("login") != actor:
    raise SystemExit("AGI runner admission denied: dispatch sender is unexpected")
consumed = {
    "inputs": inputs,
    "ref": payload["ref"],
    "repository": {"full_name": repository_payload.get("full_name")},
    "sender": {"login": sender.get("login")},
}
if set(consumed) != {"inputs", "ref", "repository", "sender"} or \
        set(consumed["repository"]) != {"full_name"} or \
        set(consumed["sender"]) != {"login"}:
    raise SystemExit("AGI runner admission denied: consumed dispatch schema is not closed")
if runner != f"agi-libkrun-{reviewed_sha}-r{run_id}-a{run_attempt}":
    raise SystemExit(
        "AGI runner admission denied: runner label is not bound to SHA, run and attempt"
    )
PY
# END_WORKFLOW_EVENT_VALIDATOR

# The control account can record admission, but cannot authorize a restart.
# Only the completed-job hook advances this receipt-bound signal.
# BEGIN_JOB_ADMISSION_SIGNAL
for signal in "${RUNNER_METADATA%/*}/.agi-admitted" "${RUNNER_METADATA%/*}/.agi-completed"; do
  [[ ! -e "$signal" && ! -L "$signal" ]] || fail "existing job lifecycle signal"
done
(
  umask 077
  set -C
  printf '%s\n' "$EXPECTED_ENROLLMENT_RECEIPT_SHA256" > "${RUNNER_METADATA%/*}/.agi-admitted"
) || fail "unable to record job admission"
# END_JOB_ADMISSION_SIGNAL
echo "agi_runner_admission=approved"
