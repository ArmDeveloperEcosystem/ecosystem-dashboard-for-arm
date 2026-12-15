#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

ORGANIZATION=ArmDeveloperEcosystem
REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
RUNNER_LABEL=${1:-}
RUNNER_REGISTRATION_ID=${2:-}
RUNNER_GROUP_NAME=ecosystem-dashboard-agi
RUNNER_GROUP_ID=${3:-}
ENROLLMENT_RECEIPT_SHA256=${4:-}
EXPECTED_HOST_IDENTITY_DIGEST=${5:-}
SOURCE_CERTIFICATE_ANCHOR=${6:-}
RUN_ID=${7:-}
RUN_ATTEMPT=${8:-}
PLAN_DIGEST=${9:-}
MANIFEST_DIGEST=${10:-}
WORKFLOW_DIGEST=${11:-}
TEST_SCOPE_DIGEST=${12:-}
AGI_HOST=${13:-}
EXPECTED_HOST_ADDRESS=10.118.46.33
KNOWN_HOSTS_FILE=${AGI_KNOWN_HOSTS_FILE:-$HOME/.ssh/known_hosts}
LOCAL_ATTESTATION_OUTPUT=${AGI_CLEANUP_ATTESTATION_OUTPUT:-"$(pwd -P)/agi-cleanup-attestation-$RUN_ID-$RUN_ATTEMPT.json"}

usage() {
  printf '%s\n' \
    "Usage: $0 agi-libkrun-<40-hex>-r<run-id>-a<attempt> <registration-id> \\" \
    "  <runner-group-id> <enrollment-receipt-sha256> <host-identity-sha256> \\" \
    "  <source-certificate-anchor> <run-id> <run-attempt> <plan-sha256> <manifest-sha256> \\" \
    '  <workflow-sha256> <test-scope-sha256> <non-root-user@10.118.46.33>' >&2
}

# BEGIN_FINALIZER_ARGUMENT_VALIDATION
if [[ "$#" -ne 13 ]]; then
  usage
  exit 1
fi
if [[ ! "$RUNNER_LABEL" =~ ^agi-libkrun-([a-f0-9]{40})-r([1-9][0-9]{0,19})-a([1-9][0-9]{0,5})$ ]]; then
  usage
  exit 1
fi
REPOSITORY_SHA=${BASH_REMATCH[1]}
RUNNER_BOUND_RUN_ID=${BASH_REMATCH[2]}
RUNNER_BOUND_RUN_ATTEMPT=${BASH_REMATCH[3]}
if [[ ! "$RUNNER_REGISTRATION_ID" =~ ^[1-9][0-9]{0,19}$ \
  || ! "$RUNNER_GROUP_ID" =~ ^[1-9][0-9]{0,19}$ \
  || ! "$RUN_ID" =~ ^[1-9][0-9]{0,19}$ \
  || ! "$RUN_ATTEMPT" =~ ^[1-9][0-9]{0,5}$ ]]; then
  usage
  exit 1
fi
if [[ "$RUNNER_BOUND_RUN_ID" != "$RUN_ID" \
  || "$RUNNER_BOUND_RUN_ATTEMPT" != "$RUN_ATTEMPT" ]]; then
  echo "The runner identity is not bound to this GitHub run and attempt." >&2
  exit 1
fi
RUNNER_NAME=$(python3 - "$REPOSITORY" "$REPOSITORY_SHA" "$RUN_ID" "$RUN_ATTEMPT" <<'PY'
import hashlib
import sys

repository, repository_sha, run_id, run_attempt = sys.argv[1:]
digest = hashlib.sha256(
    b"\0".join(
        value.encode("ascii")
        for value in (
            "arm-dashboard-agi-runner-name-v1",
            repository,
            repository_sha,
            run_id,
            run_attempt,
        )
    )
).hexdigest()
print(f"agi-libkrun-v1-{digest[:48]}")
PY
)
if [[ ! "$RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ \
  || "${#RUNNER_NAME}" -gt 64 ]]; then
  echo "The deterministic GitHub runner name is invalid." >&2
  exit 1
fi
for digest in \
  "$ENROLLMENT_RECEIPT_SHA256" "$EXPECTED_HOST_IDENTITY_DIGEST" \
  "$SOURCE_CERTIFICATE_ANCHOR" "$PLAN_DIGEST" "$MANIFEST_DIGEST" \
  "$WORKFLOW_DIGEST" "$TEST_SCOPE_DIGEST"; do
  [[ "$digest" =~ ^[a-f0-9]{64}$ ]] || {
    echo "Every finalization digest must be lowercase SHA-256." >&2
    exit 1
  }
done
# END_FINALIZER_ARGUMENT_VALIDATION
if [[ ! "$LOCAL_ATTESTATION_OUTPUT" =~ ^/[A-Za-z0-9._/-]+\.json$ \
  || "$LOCAL_ATTESTATION_OUTPUT" == */../* || "$LOCAL_ATTESTATION_OUTPUT" == */./* \
  || "$LOCAL_ATTESTATION_OUTPUT" == *//* ]]; then
  echo "The local cleanup attestation output must be a normalized absolute JSON path." >&2
  exit 1
fi
for command_name in gh ssh python3 mktemp; do
  command -v "$command_name" >/dev/null || {
    echo "$command_name is required on the trusted operator workstation." >&2
    exit 1
  }
done
# BEGIN_FINALIZER_HOST_VALIDATION
if [[ "$AGI_HOST" != *@* || "$AGI_HOST" == *@*@* ]]; then
  echo "The AGI host must use an explicit non-root user and pinned address." >&2
  exit 1
fi
AGI_REMOTE_USER=${AGI_HOST%@*}
AGI_REMOTE_ADDRESS=${AGI_HOST#*@}
if [[ ! "$AGI_REMOTE_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ \
  || "$AGI_REMOTE_USER" == root \
  || "$AGI_REMOTE_ADDRESS" != "$EXPECTED_HOST_ADDRESS" ]]; then
  echo "Refusing to certify an unexpected AGI operator or host: $AGI_HOST" >&2
  exit 1
fi
# END_FINALIZER_HOST_VALIDATION
if [[ ! -r "$KNOWN_HOSTS_FILE" ]]; then
  echo "Pinned SSH known-hosts file is unavailable: $KNOWN_HOSTS_FILE" >&2
  exit 1
fi

# Catch local path mistakes before requesting a one-time remote attestation.
# The exclusive create and path checks at publication still guard against races.
python3 - "$LOCAL_ATTESTATION_OUTPUT" <<'PY'
from pathlib import Path
import sys

output = Path(sys.argv[1])
if not output.parent.is_dir() or output.parent.resolve() != output.parent:
    raise SystemExit("local attestation parent is not a trusted canonical directory")
if output.exists() or output.is_symlink():
    raise SystemExit("local attestation output already exists")
PY

shared_matches=()
if ! shared_rows=$(
  gh api "repos/$REPOSITORY/actions/runners" --paginate \
    --jq '.runners[] | select(.name == "agi-cpu-shared") | [.id, .status, .busy, (.labels | map(.name) | join(","))] | @tsv'
); then
  echo "Unable to query the permanent AGI runner registration." >&2
  exit 1
fi
while IFS= read -r match; do
  [[ -n "$match" ]] && shared_matches[${#shared_matches[@]}]="$match"
done <<< "$shared_rows"
if [[ "${#shared_matches[@]}" -ne 1 ]]; then
  echo "Expected one permanent runner named agi-cpu-shared; found ${#shared_matches[@]}." >&2
  exit 1
fi
IFS=$'\t' read -r _ shared_status shared_busy shared_labels <<< "${shared_matches[0]}"
if [[ "$shared_status" != online || "$shared_busy" != false \
  || ",$shared_labels," != *,agi-cpu-shared,* ]]; then
  echo "Permanent AGI runner recovery is incomplete: status=$shared_status busy=$shared_busy labels=$shared_labels" >&2
  exit 1
fi
echo "permanent_runner_recovery=verified"

group_matches=()
if ! group_rows=$(
  gh api "orgs/$ORGANIZATION/actions/runner-groups" --paginate \
    --jq ".runner_groups[] | select(.name == \"$RUNNER_GROUP_NAME\") | [.id, .name] | @tsv"
); then
  echo "Unable to query the protected organization runner group." >&2
  exit 1
fi
while IFS= read -r match; do
  [[ -n "$match" ]] && group_matches[${#group_matches[@]}]="$match"
done <<< "$group_rows"
if [[ "${#group_matches[@]}" -ne 1 ]]; then
  echo "Expected exactly one protected runner group named $RUNNER_GROUP_NAME; found ${#group_matches[@]}." >&2
  exit 1
fi
IFS=$'\t' read -r observed_group_id observed_group_name <<< "${group_matches[0]}"
if [[ "$observed_group_id" != "$RUNNER_GROUP_ID" \
  || "$observed_group_name" != "$RUNNER_GROUP_NAME" ]]; then
  echo "Protected runner group identity does not match the preparation anchor." >&2
  exit 1
fi
echo "runner_group_identity=verified"

# BEGIN_EPHEMERAL_REGISTRATION_CLASSIFIER
classify_ephemeral_registration() {
  local expected_id=$1
  local expected_name=$2
  local expected_label=$3
  local protected_group_rows=$4
  local organization_rows=$5
  local row
  local -a protected_group_matches=()
  local -a organization_matches=()

  while IFS= read -r row; do
    [[ -n "$row" ]] && protected_group_matches[${#protected_group_matches[@]}]="$row"
  done <<< "$protected_group_rows"
  while IFS= read -r row; do
    [[ -n "$row" ]] && organization_matches[${#organization_matches[@]}]="$row"
  done <<< "$organization_rows"

  if [[ "${#protected_group_matches[@]}" -eq 0 \
    && "${#organization_matches[@]}" -eq 0 ]]; then
    printf '%s\n' automatically_removed
    return 0
  fi
  if [[ "${#protected_group_matches[@]}" -ne 1 \
    || "${#organization_matches[@]}" -ne 1 ]]; then
    echo "Runner registration is duplicated, mismatched, or outside the protected group." >&2
    return 1
  fi

  local group_id group_name group_status group_busy group_labels
  local organization_id organization_name organization_status organization_busy organization_labels
  IFS=$'\t' read -r group_id group_name group_status group_busy group_labels \
    <<< "${protected_group_matches[0]}"
  IFS=$'\t' read -r organization_id organization_name organization_status organization_busy organization_labels \
    <<< "${organization_matches[0]}"
  if [[ "$group_id" != "$expected_id" || "$group_name" != "$expected_name" \
    || "$organization_id" != "$expected_id" || "$organization_name" != "$expected_name" ]]; then
    echo "Protected runner registration does not match the prepared name and registration ID." >&2
    return 1
  fi
  if [[ "$group_status" != offline || "$group_busy" != false \
    || "$organization_status" != offline || "$organization_busy" != false ]]; then
    echo "Runner $expected_name has not reached the required offline, idle state." >&2
    return 1
  fi
  if [[ ",$group_labels," != *,$expected_label,* \
    || ",$organization_labels," != *,$expected_label,* ]]; then
    echo "Protected runner registration does not contain the planned routing label." >&2
    return 1
  fi
  printf '%s\n' present_in_protected_group
}
# END_EPHEMERAL_REGISTRATION_CLASSIFIER

if ! protected_group_runner_rows=$(
  gh api "orgs/$ORGANIZATION/actions/runner-groups/$RUNNER_GROUP_ID/runners" --paginate \
    --jq ".runners[] | select(.id == $RUNNER_REGISTRATION_ID) | [.id, .name, .status, .busy, (.labels | map(.name) | join(\",\"))] | @tsv"
); then
  echo "Unable to query the prepared registration in the protected runner group." >&2
  exit 1
fi
if ! organization_runner_rows=$(
  gh api "orgs/$ORGANIZATION/actions/runners" --paginate \
    --jq ".runners[] | select(.id == $RUNNER_REGISTRATION_ID) | [.id, .name, .status, .busy, (.labels | map(.name) | join(\",\"))] | @tsv"
); then
  echo "Unable to query the prepared registration across organization runners." >&2
  exit 1
fi
if ! RUNNER_REGISTRATION_STATE=$(
  classify_ephemeral_registration \
    "$RUNNER_REGISTRATION_ID" "$RUNNER_NAME" "$RUNNER_LABEL" \
    "$protected_group_runner_rows" "$organization_runner_rows"
); then
  exit 1
fi
echo "runner_registration_state=$RUNNER_REGISTRATION_STATE"

REMOTE_EVIDENCE_DIR="/var/lib/agi-libkrun-evidence/$RUNNER_LABEL-$RUNNER_REGISTRATION_ID"
REMOTE_ATTESTATION_OUTPUT="$REMOTE_EVIDENCE_DIR/cleanup-attestation.json"
CAPTURE=$(mktemp "${TMPDIR:-/tmp}/agi-cleanup-attestation.XXXXXXXX")
trap 'rm -f -- "$CAPTURE"' EXIT HUP INT TERM
ssh \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  -o ConnectTimeout=10 \
  -o UserKnownHostsFile="$KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes \
  "$AGI_HOST" \
  "bash -s -- '$RUNNER_NAME' '$RUNNER_LABEL' '$RUNNER_REGISTRATION_ID' '$RUNNER_GROUP_NAME' '$RUNNER_GROUP_ID' '$ENROLLMENT_RECEIPT_SHA256' '$EXPECTED_HOST_IDENTITY_DIGEST' '$SOURCE_CERTIFICATE_ANCHOR' '$RUN_ID' '$RUN_ATTEMPT' '$PLAN_DIGEST' '$MANIFEST_DIGEST' '$WORKFLOW_DIGEST' '$TEST_SCOPE_DIGEST' '$REPOSITORY_SHA' '$REMOTE_ATTESTATION_OUTPUT'" \
  > "$CAPTURE" <<'REMOTE'
set -euo pipefail
runner_name=$1
runner_label=$2
registration_id=$3
runner_group_name=$4
runner_group_id=$5
enrollment_receipt_sha256=$6
host_identity_digest=$7
source_certificate_anchor=$8
run_id=$9
run_attempt=${10}
plan_digest=${11}
manifest_digest=${12}
workflow_digest=${13}
test_scope_digest=${14}
repository_sha=${15}
output=${16}
sudo -n /usr/local/libexec/agi-libkrun-cleanup-attester \
  --runner-name "$runner_name" \
  --runner-label "$runner_label" \
  --runner-registration-id "$registration_id" \
  --runner-group-name "$runner_group_name" \
  --runner-group-id "$runner_group_id" \
  --enrollment-receipt-sha256 "$enrollment_receipt_sha256" \
  --host-identity-digest "$host_identity_digest" \
  --source-certificate-anchor "$source_certificate_anchor" \
  --run-id "$run_id" \
  --run-attempt "$run_attempt" \
  --plan-digest "$plan_digest" \
  --manifest-digest "$manifest_digest" \
  --workflow-digest "$workflow_digest" \
  --test-scope-digest "$test_scope_digest" \
  --repository ArmDeveloperEcosystem/ecosystem-dashboard-for-arm \
  --repository-sha "$repository_sha" \
  --output "$output"
REMOTE

ATTESTATION_RESULT=$(python3 - \
  "$CAPTURE" "$LOCAL_ATTESTATION_OUTPUT" "$RUNNER_NAME" "$RUNNER_LABEL" "$RUNNER_REGISTRATION_ID" \
  "$RUNNER_GROUP_NAME" "$RUNNER_GROUP_ID" "$ENROLLMENT_RECEIPT_SHA256" \
  "$EXPECTED_HOST_IDENTITY_DIGEST" "$SOURCE_CERTIFICATE_ANCHOR" \
  "$RUN_ID" "$RUN_ATTEMPT" "$PLAN_DIGEST" "$MANIFEST_DIGEST" \
  "$WORKFLOW_DIGEST" "$TEST_SCOPE_DIGEST" "$REPOSITORY_SHA" <<'PY'
import hashlib
import json
import os
import pathlib
import stat
import sys

(
    capture_path,
    output_path,
    runner_name,
    runner_label,
    registration_id,
    runner_group_name,
    runner_group_id,
    enrollment_receipt_sha256,
    expected_host_identity_digest,
    source_certificate_anchor,
    run_id,
    run_attempt,
    plan_digest,
    manifest_digest,
    workflow_digest,
    test_scope_digest,
    repository_sha,
) = sys.argv[1:]
lines = pathlib.Path(capture_path).read_text(encoding="ascii").splitlines()
expected_prefixes = {
    "cleanup_attestation=": None,
    "cleanup_attestation_sha256=": None,
    "cleanup_attestation_json=": None,
}
for line in lines:
    for prefix in expected_prefixes:
        if line.startswith(prefix):
            if expected_prefixes[prefix] is not None:
                raise SystemExit(f"duplicate attester output: {prefix}")
            expected_prefixes[prefix] = line[len(prefix):]
            break
    else:
        raise SystemExit("unexpected output from cleanup attester")
if expected_prefixes["cleanup_attestation="] != "verified":
    raise SystemExit("cleanup attester did not report verification")
reported_digest = expected_prefixes["cleanup_attestation_sha256="]
raw_json = expected_prefixes["cleanup_attestation_json="]
if reported_digest is None or raw_json is None:
    raise SystemExit("cleanup attester output is incomplete")

def no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result

try:
    payload = json.loads(raw_json, object_pairs_hook=no_duplicates)
except (json.JSONDecodeError, ValueError) as error:
    raise SystemExit("cleanup attestation JSON is malformed") from error
expected_keys = {
    "attested_at", "cleanup_completed_at", "enrollment_receipt_sha256",
    "event_name", "evidence",
    "evidence_digest", "git_ref", "host_identity_digest", "job_name",
    "job_uid", "manifest_digest", "plan_digest", "repository",
    "repository_sha", "run_attempt", "run_id", "runner_group_id",
    "runner_group_name", "runner_label", "runner_name",
    "runner_registration_id", "schema", "source_cleanup_certificate_anchor",
    "source_cleanup_certificate_sha256", "test_scope_digest", "version",
    "workflow_digest", "workflow_ref",
}
if set(payload) != expected_keys:
    raise SystemExit("cleanup attestation schema is not closed")
canonical = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
if canonical != raw_json:
    raise SystemExit("cleanup attestation JSON is not canonical")
canonical_bytes = (canonical + "\n").encode("ascii")
observed_digest = hashlib.sha256(canonical_bytes).hexdigest()
if reported_digest != observed_digest:
    raise SystemExit("cleanup attestation digest does not match its canonical bytes")
claim = dict(payload)
evidence_digest = claim.pop("evidence_digest", None)
claim_bytes = json.dumps(
    claim, ensure_ascii=True, separators=(",", ":"), sort_keys=True
).encode("ascii")
if evidence_digest != hashlib.sha256(claim_bytes).hexdigest():
    raise SystemExit("cleanup evidence digest is invalid")
expected_values = {
    "event_name": "workflow_dispatch",
    "git_ref": "refs/heads/main",
    "job_name": "test-libkrun",
    "enrollment_receipt_sha256": enrollment_receipt_sha256,
    "manifest_digest": manifest_digest,
    "plan_digest": plan_digest,
    "repository": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm",
    "repository_sha": repository_sha,
    "run_attempt": run_attempt,
    "run_id": run_id,
    "runner_group_id": runner_group_id,
    "runner_group_name": runner_group_name,
    "runner_label": runner_label,
    "runner_name": runner_name,
    "runner_registration_id": registration_id,
    "schema": "arm-dashboard-agi-cleanup-attestation",
    "source_cleanup_certificate_anchor": source_certificate_anchor,
    "test_scope_digest": test_scope_digest,
    "workflow_digest": workflow_digest,
    "workflow_ref": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main",
}
for key, expected in expected_values.items():
    if payload.get(key) != expected:
        raise SystemExit(f"cleanup attestation binding mismatch: {key}")
if payload.get("version") != 3:
    raise SystemExit("cleanup attestation version is unsupported")
for key in (
    "enrollment_receipt_sha256",
    "host_identity_digest",
    "source_cleanup_certificate_anchor",
    "source_cleanup_certificate_sha256",
):
    value = payload.get(key)
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise SystemExit(f"cleanup attestation digest is invalid: {key}")
if payload.get("host_identity_digest") != expected_host_identity_digest:
    raise SystemExit("cleanup attestation host identity does not match the operator anchor")
expected_evidence = {
    "accounts_absent": True,
    "cleanup_service": "inactive",
    "groups_absent": True,
    "ipc_cleanup": "verified",
    "listener_absent": True,
    "matching_processes_absent": True,
    "permanent_restart": "requested",
    "runner_service": "inactive",
    "workspace_mounts_absent": True,
    "workspace_paths_absent": True,
}
if payload.get("evidence") != expected_evidence:
    raise SystemExit("cleanup attestation evidence is incomplete")

output = pathlib.Path(output_path)
parent = output.parent
if not parent.is_dir() or parent.is_symlink() or parent.resolve() != parent:
    raise SystemExit("local attestation parent is not a trusted canonical directory")
if output.exists() or output.is_symlink():
    raise SystemExit("local attestation output already exists")
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
descriptor = os.open(output, flags, 0o600)
try:
    view = memoryview(canonical_bytes)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise SystemExit("short write while preserving cleanup attestation")
        view = view[written:]
    os.fchmod(descriptor, 0o444)
    os.fsync(descriptor)
    mode = stat.S_IMODE(os.fstat(descriptor).st_mode)
    if mode != 0o444:
        raise SystemExit("local cleanup attestation mode is invalid")
finally:
    os.close(descriptor)
print(
    "\t".join(
        (
            observed_digest,
            payload["source_cleanup_certificate_sha256"],
            payload["host_identity_digest"],
        )
    )
)
PY
)
IFS=$'\t' read -r ATTESTATION_SHA SOURCE_CLEANUP_CERTIFICATE_SHA256 \
  OBSERVED_HOST_IDENTITY_DIGEST <<< "$ATTESTATION_RESULT"
[[ "$ATTESTATION_SHA" =~ ^[a-f0-9]{64}$ ]] || {
  echo "The preserved cleanup attestation digest is invalid." >&2
  exit 1
}
[[ "$SOURCE_CLEANUP_CERTIFICATE_SHA256" =~ ^[a-f0-9]{64}$ \
  && "$OBSERVED_HOST_IDENTITY_DIGEST" == "$EXPECTED_HOST_IDENTITY_DIGEST" ]] || {
  echo "The preserved cleanup attestation operator anchors are invalid." >&2
  exit 1
}
echo "host_cleanup=verified"

if [[ "$RUNNER_REGISTRATION_STATE" == present_in_protected_group ]]; then
  if gh api --method DELETE \
    "orgs/$ORGANIZATION/actions/runners/$RUNNER_REGISTRATION_ID"; then
    echo "remote_runner_cleanup=deleted"
  else
    echo "Runner deletion did not complete; verifying whether GitHub removed the ephemeral registration concurrently." >&2
  fi
else
  echo "remote_runner_cleanup=already_absent"
fi
remaining_runner_rows=unverified
for query_attempt in 1 2 3 4 5; do
  if ! remaining_runner_rows=$(
    gh api "orgs/$ORGANIZATION/actions/runners" --paginate \
      --jq ".runners[] | select(.id == $RUNNER_REGISTRATION_ID) | [.id, .name] | @tsv"
  ); then
    echo "Unable to verify final organization-wide runner absence." >&2
    exit 1
  fi
  [[ -z "$remaining_runner_rows" ]] && break
  [[ "$query_attempt" -eq 5 ]] || sleep 2
done
if [[ -n "$remaining_runner_rows" ]]; then
  echo "The ephemeral runner registration still exists after finalization." >&2
  exit 1
fi
echo "remote_runner_absence=verified"

ssh \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  -o ConnectTimeout=10 \
  -o UserKnownHostsFile="$KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes \
  "$AGI_HOST" \
  "bash -s -- '$REMOTE_ATTESTATION_OUTPUT' '$ATTESTATION_SHA' '$RUNNER_LABEL' '$RUNNER_REGISTRATION_ID' '$ENROLLMENT_RECEIPT_SHA256'" <<'REMOTE'
set -euo pipefail
output=$1
digest=$2
runner_label=$3
registration_id=$4
enrollment_digest=$5
sudo -n /usr/local/libexec/agi-libkrun-cleanup-attester \
  --retire-output "$output" \
  --expected-output-sha "$digest" \
  --runner-label "$runner_label" \
  --runner-registration-id "$registration_id" \
  --enrollment-receipt-sha256 "$enrollment_digest"
test ! -e /usr/local/libexec/agi-libkrun-cleanup-attester
test ! -e "$output"
test ! -e "/var/lib/agi-libkrun-evidence/$runner_label-$registration_id"
test ! -e /var/lib/agi-libkrun-evidence
REMOTE

echo "cleanup_attestation_retirement=verified"
echo "runner_name=$RUNNER_NAME"
echo "runner_label=$RUNNER_LABEL"
echo "runner_registration_id=$RUNNER_REGISTRATION_ID"
echo "runner_group_name=$RUNNER_GROUP_NAME"
echo "runner_group_id=$RUNNER_GROUP_ID"
echo "host_identity_digest=$OBSERVED_HOST_IDENTITY_DIGEST"
echo "source_cleanup_certificate_sha256=$SOURCE_CLEANUP_CERTIFICATE_SHA256"
echo "source_cleanup_certificate_anchor=$SOURCE_CERTIFICATE_ANCHOR"
echo "enrollment_receipt_sha256=$ENROLLMENT_RECEIPT_SHA256"
echo "cleanup_attestation_path=$LOCAL_ATTESTATION_OUTPUT"
echo "cleanup_attestation_sha256=$ATTESTATION_SHA"
