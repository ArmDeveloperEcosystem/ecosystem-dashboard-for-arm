#!/usr/bin/env bash
# shellcheck disable=SC1091,SC2034
set -Eeuo pipefail
umask 077

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
ATTESTER=$SCRIPT_DIR/attest-agi-cleanup.sh
TMP_BASE=${TMPDIR:-/tmp}
TMP_BASE=${TMP_BASE%/}
FIXTURE=$(mktemp -d "$TMP_BASE/agi-cleanup-attest.XXXXXXXX")
FIXTURE=$(cd -- "$FIXTURE" && pwd -P)
MOCKS=$FIXTURE/mocks
ROOT=$FIXTURE/root
PROC_ROOT=$FIXTURE/proc
OUTPUT_PARENT=$FIXTURE/output
SOURCE_CERTIFICATE=$FIXTURE/root-cleanup.txt
ENROLLMENT_RECEIPT=$FIXTURE/enrollment-receipt.json
EXPECTED_ATTESTATION_OUTPUT=$OUTPUT_PARENT/cleanup-attestation.json
LIFECYCLE_LOCK=$FIXTURE/lifecycle.lock
MACHINE_ID_FILE=$FIXTURE/machine-id
BOOT_ID_FILE=$FIXTURE/boot-id
TEST_UID=$(id -u)

cleanup() {
  chmod -R u+w "$FIXTURE" >/dev/null 2>&1 || true
  rm -rf "$FIXTURE"
}
trap cleanup EXIT HUP INT TERM

mkdir -p "$MOCKS" "$ROOT" "$PROC_ROOT" "$OUTPUT_PARENT"
chmod 0700 "$FIXTURE" "$MOCKS" "$ROOT" "$PROC_ROOT" "$OUTPUT_PARENT"
printf '%s\n' 0123456789abcdef0123456789abcdef > "$MACHINE_ID_FILE"
printf '%s\n' 01234567-89ab-cdef-0123-456789abcdef > "$BOOT_ID_FILE"

cat > "$MOCKS/systemctl" <<'EOF'
#!/usr/bin/env bash
service=${2:-}
if [[ "$service" == github-actions-runner-libkrun-cleanup.service ]]; then
  state=${MOCK_CLEANUP_SERVICE_STATE:-inactive}
else
  state=${MOCK_RUNNER_SERVICE_STATE:-inactive}
fi
[[ "$state" == active ]] && { printf 'active\n'; exit 0; }
printf '%s\n' "$state"
exit 3
EOF

cat > "$MOCKS/findmnt" <<'EOF'
#!/usr/bin/env bash
printf '%s' "${MOCK_MOUNTS:-}"
EOF

cat > "$MOCKS/id" <<'EOF'
#!/usr/bin/env bash
[[ "${MOCK_ACCOUNT_REMAINS:-0}" == 1 ]] || exit 1
printf 'uid=1234(%s) gid=1234(%s)\n' "$1" "$1"
EOF

cat > "$MOCKS/getent" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  passwd) [[ "${MOCK_ACCOUNT_REMAINS:-0}" == 1 ]] || exit 2 ;;
  group) [[ "${MOCK_GROUP_REMAINS:-0}" == 1 ]] || exit 2 ;;
  *) exit 2 ;;
esac
printf '%s:x:1234:\n' "$2"
EOF

cat > "$MOCKS/stat" <<'EOF'
#!/usr/bin/env bash
follow=false
if [[ "$1" == -L ]]; then
  follow=true
  shift
fi
[[ "$1" == -c ]] || exit 2
format=$2
path=$3
if [[ -n "${MOCK_FD_PATH:-}" && "$path" == "$MOCK_FD_PATH" ]]; then
  path=$MOCK_FD_TARGET
  follow=true
fi
emit_stat() {
  if /usr/bin/stat --version >/dev/null 2>&1; then
    if [[ "$follow" == true ]]; then
      /usr/bin/stat -L -c "$format" "$path"
    else
      /usr/bin/stat -c "$format" "$path"
    fi
    return
  fi
  flag=
  [[ "$follow" == true ]] && flag=-L
  case "$format" in
    %u) /usr/bin/stat $flag -f %u "$path" ;;
    %a) /usr/bin/stat $flag -f %Lp "$path" ;;
    '%u:%a') /usr/bin/stat $flag -f '%u:%Lp' "$path" ;;
    '%d:%i') /usr/bin/stat $flag -f '%d:%i' "$path" ;;
    '%u:%a:%d:%i:%s') /usr/bin/stat $flag -f '%u:%Lp:%d:%i:%z' "$path" ;;
    *) exit 2 ;;
  esac
}
result=$(emit_stat)
printf '%s\n' "$result"
if [[ -n "${MOCK_RACE_SOURCE:-}" && "$path" == "$MOCK_RACE_SOURCE" \
  && "$format" == '%u:%a:%d:%i:%s' && ! -e "${MOCK_RACE_MARKER:-}" ]]; then
  : > "$MOCK_RACE_MARKER"
  mv -f "$MOCK_RACE_REPLACEMENT" "$MOCK_RACE_SOURCE"
fi
EOF

cat > "$MOCKS/realpath" <<'EOF'
#!/usr/bin/env bash
[[ "$1" == -e && "$2" == -- && -d "$3" ]] || exit 1
(cd -- "$3" && pwd -P)
EOF

cat > "$MOCKS/sha256sum" <<'EOF'
#!/usr/bin/env bash
if [[ -x /usr/bin/sha256sum ]]; then
  /usr/bin/sha256sum "$@"
elif (($# == 0)); then
  /usr/bin/shasum -a 256
else
  /usr/bin/shasum -a 256 "$@"
fi
EOF

cat > "$MOCKS/chown" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF

cat > "$MOCKS/sync" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF

cat > "$MOCKS/date" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == '-u +%s' ]]; then
  printf '2000000300\n'
elif [[ "$*" == '-u +%Y-%m-%dT%H:%M:%SZ' ]]; then
  printf '2033-05-18T03:38:20Z\n'
elif [[ "$1" == -u && "$2" == -d && "$4" == +%s ]]; then
  if [[ "$3" == 2000-01-01T00:00:00Z ]]; then
    printf '946684800\n'
  else
    printf '2000000000\n'
  fi
else
  exit 2
fi
EOF

cat > "$MOCKS/flock" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF

chmod 0500 "$MOCKS"/*

# shellcheck source=attest-agi-cleanup.sh
source "$ATTESTER"

ATTEST_SYSTEMCTL=$MOCKS/systemctl
ATTEST_FINDMNT=$MOCKS/findmnt
ATTEST_ID=$MOCKS/id
ATTEST_GETENT=$MOCKS/getent
ATTEST_STAT=$MOCKS/stat
ATTEST_REALPATH=$MOCKS/realpath
ATTEST_MKTEMP=/usr/bin/mktemp
ATTEST_SHA256SUM=$MOCKS/sha256sum
ATTEST_CHOWN=$MOCKS/chown
ATTEST_CHMOD=/bin/chmod
ATTEST_LN=/bin/ln
ATTEST_RM=/bin/rm
ATTEST_RMDIR=/bin/rmdir
ATTEST_SYNC=$MOCKS/sync
ATTEST_DATE=$MOCKS/date
ATTEST_FLOCK=$MOCKS/flock
ATTEST_PYTHON=$(command -v python3)
ATTEST_ROOT_PREFIX=$ROOT
ATTEST_PROC_ROOT=$PROC_ROOT
ATTEST_TRUST_ROOT=$FIXTURE
ATTEST_TRUSTED_UID=$TEST_UID
ATTEST_PUBLISHED_UID=$TEST_UID
ATTEST_SOURCE_UID=$TEST_UID
ATTEST_SOURCE_CERTIFICATE=$SOURCE_CERTIFICATE
ATTEST_ENROLLMENT_RECEIPT=$ENROLLMENT_RECEIPT
ATTEST_EXPECTED_OUTPUT=$EXPECTED_ATTESTATION_OUTPUT
ATTEST_INSTALLED_PATH=$ATTESTER
ATTEST_EVIDENCE_ROOT=$FIXTURE
ATTEST_LIFECYCLE_LOCK=$LIFECYCLE_LOCK
ATTEST_PRODUCTION_MODE=false
ATTEST_MACHINE_ID_FILE=$MACHINE_ID_FILE
ATTEST_BOOT_ID_FILE=$BOOT_ID_FILE
ATTEST_FD_ROOT=/dev/fd
MOCK_FD_PATH=/dev/fd/7
MOCK_FD_TARGET=$SOURCE_CERTIFICATE
export MOCK_FD_PATH MOCK_FD_TARGET

REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
SHA=0123456789abcdef0123456789abcdef01234567
STALE_SHA=fedcba9876543210fedcba9876543210fedcba98
RUN_ID=123456789
RUN_ATTEMPT=2
RUNNER_LABEL=agi-libkrun-$SHA-r$RUN_ID-a$RUN_ATTEMPT
STALE_RUNNER_LABEL=agi-libkrun-$STALE_SHA-r$RUN_ID-a$RUN_ATTEMPT
RUNNER_NAME_DIGEST=$(printf \
  'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
  "$REPOSITORY" "$SHA" "$RUN_ID" "$RUN_ATTEMPT" | "$MOCKS/sha256sum")
RUNNER_NAME_DIGEST=${RUNNER_NAME_DIGEST%%[[:space:]]*}
RUNNER_NAME=agi-libkrun-v1-${RUNNER_NAME_DIGEST:0:48}
STALE_RUNNER_NAME_DIGEST=$(printf \
  'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
  "$REPOSITORY" "$STALE_SHA" "$RUN_ID" "$RUN_ATTEMPT" | "$MOCKS/sha256sum")
STALE_RUNNER_NAME_DIGEST=${STALE_RUNNER_NAME_DIGEST%%[[:space:]]*}
STALE_RUNNER_NAME=agi-libkrun-v1-${STALE_RUNNER_NAME_DIGEST:0:48}
REGISTRATION_ID=987654321
RUNNER_GROUP_NAME=ecosystem-dashboard-agi
RUNNER_GROUP_ID=4321
SOURCE_CERTIFICATE_ANCHOR=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
PLAN=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
MANIFEST=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
WORKFLOW=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
TEST_SCOPE=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
COMPLETED_AT=2033-05-18T03:33:20Z

HOST_DIGEST=$(printf 'machine_id=%s\nboot_id=%s\n' \
  "$(< "$MACHINE_ID_FILE")" "$(< "$BOOT_ID_FILE")" | "$MOCKS/sha256sum")
HOST_DIGEST=${HOST_DIGEST%%[[:space:]]*}

write_enrollment_receipt() {
  python3 - \
    "$ENROLLMENT_RECEIPT" "$SOURCE_CERTIFICATE" "$EXPECTED_ATTESTATION_OUTPUT" \
    "$REPOSITORY" "$SHA" "$RUNNER_NAME" "$RUNNER_LABEL" "$REGISTRATION_ID" "$RUNNER_GROUP_NAME" \
    "$RUNNER_GROUP_ID" "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" \
    "$WORKFLOW" "$TEST_SCOPE" "$HOST_DIGEST" "$SOURCE_CERTIFICATE_ANCHOR" <<'PY'
import json
import pathlib
import sys

(
    output, cleanup_certificate_path, cleanup_attestation_path, repository,
    repository_sha, runner_name, runner_label, registration_id, runner_group_name,
    runner_group_id, run_id, run_attempt, plan_digest, manifest_digest,
    workflow_digest, test_scope_digest, host_identity_digest,
    source_certificate_anchor,
) = sys.argv[1:]
payload = {
    "cleanup_attestation_path": cleanup_attestation_path,
    "cleanup_certificate_path": cleanup_certificate_path,
    "enrolled_at": "2033-05-18T03:30:00Z",
    "event_name": "workflow_dispatch",
    "git_ref": "refs/heads/main",
    "host_identity_digest": host_identity_digest,
    "job_name": "test-libkrun",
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
    "workflow_ref": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main",
}
pathlib.Path(output).write_text(
    json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n",
    encoding="ascii",
)
PY
  chmod 0444 "$ENROLLMENT_RECEIPT"
  ENROLLMENT_RECEIPT_SHA256=$("$MOCKS/sha256sum" "$ENROLLMENT_RECEIPT")
  ENROLLMENT_RECEIPT_SHA256=${ENROLLMENT_RECEIPT_SHA256%%[[:space:]]*}
}

write_enrollment_receipt

write_source_certificate() {
  local run_id=${1:-$RUN_ID} attempt=${2:-$RUN_ATTEMPT}
  local plan=${3:-$PLAN} manifest=${4:-$MANIFEST}
  local workflow=${5:-$WORKFLOW} scope=${6:-$TEST_SCOPE}
  local runner_name=${7:-$RUNNER_NAME} runner_label=${8:-$RUNNER_LABEL}
  local host=${9:-$HOST_DIGEST} completed=${10:-$COMPLETED_AT}
  local registration_id=${11:-$REGISTRATION_ID}
  rm -f "$SOURCE_CERTIFICATE"
  {
    printf 'schema=arm-dashboard-agi-root-cleanup\n'
    printf 'version=3\n'
    printf 'repository=%s\n' "$REPOSITORY"
    printf 'repository_sha=%s\n' "$SHA"
    printf 'workflow_ref=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main\n'
    printf 'git_ref=refs/heads/main\n'
    printf 'event_name=workflow_dispatch\n'
    printf 'job_name=test-libkrun\n'
    printf 'runner_name=%s\n' "$runner_name"
    printf 'runner_label=%s\n' "$runner_label"
    printf 'runner_registration_id=%s\n' "$registration_id"
    printf 'runner_group_name=%s\n' "$RUNNER_GROUP_NAME"
    printf 'runner_group_id=%s\n' "$RUNNER_GROUP_ID"
    printf 'run_id=%s\n' "$run_id"
    printf 'run_attempt=%s\n' "$attempt"
    printf 'plan_digest=%s\n' "$plan"
    printf 'manifest_digest=%s\n' "$manifest"
    printf 'workflow_digest=%s\n' "$workflow"
    printf 'test_scope_digest=%s\n' "$scope"
    printf 'host_identity_digest=%s\n' "$host"
    printf 'source_cleanup_certificate_anchor=%s\n' "$SOURCE_CERTIFICATE_ANCHOR"
    printf 'enrollment_receipt_sha256=%s\n' "$ENROLLMENT_RECEIPT_SHA256"
    printf 'completed_at=%s\n' "$completed"
    printf 'job_uid=9876\n'
    printf 'ipc_cleanup=verified\n'
    printf 'permanent_restart=requested\n'
  } > "$SOURCE_CERTIFICATE"
  chmod 0444 "$SOURCE_CERTIFICATE"
}

run_attester() {
  local output=$1
  attest_cleanup \
    --runner-name "$RUNNER_NAME" --runner-label "$RUNNER_LABEL" \
    --runner-registration-id "$REGISTRATION_ID" \
    --runner-group-name "$RUNNER_GROUP_NAME" --runner-group-id "$RUNNER_GROUP_ID" \
    --enrollment-receipt-sha256 "$ENROLLMENT_RECEIPT_SHA256" \
    --host-identity-digest "$HOST_DIGEST" \
    --source-certificate-anchor "$SOURCE_CERTIFICATE_ANCHOR" \
    --run-id "$RUN_ID" --run-attempt "$RUN_ATTEMPT" \
    --plan-digest "$PLAN" --manifest-digest "$MANIFEST" \
    --workflow-digest "$WORKFLOW" --test-scope-digest "$TEST_SCOPE" \
    --repository "$REPOSITORY" --repository-sha "$SHA" --output "$output"
}

expect_failure() {
  local label=$1 status
  shift
  set +e
  FAILURE_OUTPUT=$(set -Eeuo pipefail; "$@" 2>&1)
  status=$?
  set -e
  if [[ "$status" -eq 0 ]]; then
    printf 'expected failure: %s\n' "$label" >&2
    exit 1
  fi
}

write_cmdline() {
  local pid=$1
  shift
  mkdir -p "$PROC_ROOT/$pid"
  printf '%s\0' "$@" > "$PROC_ROOT/$pid/cmdline"
}

# Exercise the same Bash source name that a digest-bound sudo command receives.
check_script_source() (
  local candidate=$1
  ATTEST_INSTALLED_PATH=$FIXTURE/installed
  # shellcheck disable=SC1090
  source "$candidate"
  assert_trusted_script
)
cp "$ATTESTER" "$FIXTURE/installed"
chmod 0755 "$FIXTURE/installed"
check_script_source "$FIXTURE/installed"
ln -s "$FIXTURE/installed" "$FIXTURE/alias"
expect_failure symlink-source check_script_source "$FIXTURE/alias"
if [[ -d /proc/self/fd ]]; then
  check_script_source /proc/self/fd/5 5< "$FIXTURE/installed"
  check_script_source /dev/fd/5 5< "$FIXTURE/installed"
  expect_failure unrelated-descriptor check_script_source /proc/self/fd/5 5< "$ATTESTER"
  chmod 0775 "$FIXTURE/installed"
  expect_failure writable-descriptor check_script_source /proc/self/fd/5 5< "$FIXTURE/installed"
fi

write_source_certificate
OUTPUT_ONE=$OUTPUT_PARENT/cleanup-one.json
run_attester "$OUTPUT_ONE" >/dev/null
[[ "$($ATTEST_STAT -c %a "$OUTPUT_ONE")" == 444 ]]
CERTIFICATE=$(< "$OUTPUT_ONE")
SOURCE_SHA=$("$MOCKS/sha256sum" "$SOURCE_CERTIFICATE")
SOURCE_SHA=${SOURCE_SHA%%[[:space:]]*}
[[ "$CERTIFICATE" == *'"run_id":"123456789"'* ]]
[[ "$CERTIFICATE" == *'"run_attempt":"2"'* ]]
[[ "$CERTIFICATE" == *'"runner_registration_id":"987654321"'* ]]
[[ "$CERTIFICATE" == *'"runner_group_name":"ecosystem-dashboard-agi"'* ]]
[[ "$CERTIFICATE" == *'"runner_group_id":"4321"'* ]]
[[ "$CERTIFICATE" == *'"enrollment_receipt_sha256":"'"$ENROLLMENT_RECEIPT_SHA256"'"'* ]]
[[ "$CERTIFICATE" == *'"source_cleanup_certificate_anchor":"'"$SOURCE_CERTIFICATE_ANCHOR"'"'* ]]
[[ "$CERTIFICATE" == *'"workflow_ref":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main"'* ]]
[[ "$CERTIFICATE" == *'"git_ref":"refs/heads/main"'* ]]
[[ "$CERTIFICATE" == *'"event_name":"workflow_dispatch"'* ]]
[[ "$CERTIFICATE" == *'"job_name":"test-libkrun"'* ]]
[[ "$CERTIFICATE" == *'"source_cleanup_certificate_sha256":"'"$SOURCE_SHA"'"'* ]]
[[ "$CERTIFICATE" == *'"cleanup_completed_at":"'"$COMPLETED_AT"'"'* ]]
[[ "$CERTIFICATE" == *'"attested_at":"2033-05-18T03:38:20Z"'* ]]
[[ "$CERTIFICATE" != *credential* && "$CERTIFICATE" != *'/var/'* ]]
python3 - "$OUTPUT_ONE" <<'PY'
import json
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text(encoding="ascii")
payload = json.loads(text)
expected = {
    "attested_at",
    "cleanup_completed_at",
    "enrollment_receipt_sha256",
    "event_name",
    "evidence",
    "evidence_digest",
    "git_ref",
    "host_identity_digest",
    "job_name",
    "job_uid",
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
    "source_cleanup_certificate_sha256",
    "test_scope_digest",
    "version",
    "workflow_digest",
    "workflow_ref",
}
if set(payload) != expected:
    raise SystemExit("cleanup attestation schema is not closed")
canonical = json.dumps(
    payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True
) + "\n"
if text != canonical:
    raise SystemExit("cleanup attestation is not canonical JSON")
PY
STORED_DIGEST=${CERTIFICATE#*\"evidence_digest\":\"}
STORED_DIGEST=${STORED_DIGEST%%\"*}
CLAIM=${CERTIFICATE/,\"evidence_digest\":\"$STORED_DIGEST\"/}
CALCULATED_DIGEST=$(printf '%s' "$CLAIM" | "$MOCKS/sha256sum")
CALCULATED_DIGEST=${CALCULATED_DIGEST%%[[:space:]]*}
[[ "$STORED_DIGEST" == "$CALCULATED_DIGEST" ]]

expect_failure existing-output run_attester "$OUTPUT_ONE"

WEAK_OUTPUT_PARENT=$FIXTURE/world-writable-output
mkdir "$WEAK_OUTPUT_PARENT"
chmod 0777 "$WEAK_OUTPUT_PARENT"
expect_failure writable-output-parent run_attester "$WEAK_OUTPUT_PARENT/cleanup.json"

rm -f "$SOURCE_CERTIFICATE"
expect_failure missing-source run_attester "$OUTPUT_PARENT/missing.json"

write_source_certificate
chmod 0644 "$SOURCE_CERTIFICATE"
expect_failure writable-source-certificate run_attester "$OUTPUT_PARENT/source-mode.json"

write_source_certificate 111111111 "$RUN_ATTEMPT"
expect_failure old-run-replay run_attester "$OUTPUT_PARENT/old-run.json"
write_source_certificate "$RUN_ID" 3
expect_failure wrong-attempt run_attester "$OUTPUT_PARENT/attempt.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "$WORKFLOW" "$TEST_SCOPE" \
  "$RUNNER_NAME" "$RUNNER_LABEL" "$HOST_DIGEST" "$COMPLETED_AT" 123456789
expect_failure wrong-registration-id run_attester "$OUTPUT_PARENT/registration-id.json"
write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
sed 's/^runner_group_id=4321$/runner_group_id=9999/' \
  "$SOURCE_CERTIFICATE" > "$SOURCE_CERTIFICATE.new"
mv "$SOURCE_CERTIFICATE.new" "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure wrong-runner-group run_attester "$OUTPUT_PARENT/wrong-group.json"
write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
sed '/^source_cleanup_certificate_anchor=/d' \
  "$SOURCE_CERTIFICATE" > "$SOURCE_CERTIFICATE.new"
mv "$SOURCE_CERTIFICATE.new" "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure missing-source-anchor run_attester "$OUTPUT_PARENT/missing-anchor.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "${PLAN/b/e}"
expect_failure wrong-plan-digest run_attester "$OUTPUT_PARENT/plan.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "${MANIFEST/a/e}"
expect_failure wrong-manifest-digest run_attester "$OUTPUT_PARENT/manifest.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "${WORKFLOW/c/e}"
expect_failure wrong-workflow-digest run_attester "$OUTPUT_PARENT/workflow.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "$WORKFLOW" "${TEST_SCOPE/d/e}"
expect_failure wrong-scope-digest run_attester "$OUTPUT_PARENT/scope.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "$WORKFLOW" "$TEST_SCOPE" \
  "$STALE_RUNNER_NAME" "$STALE_RUNNER_LABEL"
expect_failure stale-runner run_attester "$OUTPUT_PARENT/runner.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "$WORKFLOW" "$TEST_SCOPE" \
  "$RUNNER_NAME" "$RUNNER_LABEL" \
  eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee
expect_failure unrelated-clean-host run_attester "$OUTPUT_PARENT/host.json"
write_source_certificate "$RUN_ID" "$RUN_ATTEMPT" "$PLAN" "$MANIFEST" "$WORKFLOW" "$TEST_SCOPE" \
  "$RUNNER_NAME" "$RUNNER_LABEL" "$HOST_DIGEST" \
  2000-01-01T00:00:00Z
expect_failure stale-certificate run_attester "$OUTPUT_PARENT/stale.json"

write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
sed 's#^workflow_ref=.*#workflow_ref=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-libkrun-pilot.yml@refs/heads/agi/runner-pilot#' \
  "$SOURCE_CERTIFICATE" > "$SOURCE_CERTIFICATE.new"
mv "$SOURCE_CERTIFICATE.new" "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure stale-workflow-identity run_attester "$OUTPUT_PARENT/stale-workflow.json"

write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
sed 's/^job_uid=9876$/job_uid=0/' "$SOURCE_CERTIFICATE" > "$SOURCE_CERTIFICATE.new"
mv "$SOURCE_CERTIFICATE.new" "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure invalid-job-uid run_attester "$OUTPUT_PARENT/job-uid.json"

write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
awk -v run_id="$RUN_ID" '
  /^run_attempt=/ { print "run_id=" run_id }
  { print }
' "$SOURCE_CERTIFICATE" > "$SOURCE_CERTIFICATE.new"
mv "$SOURCE_CERTIFICATE.new" "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure duplicate-field run_attester "$OUTPUT_PARENT/duplicate.json"

write_source_certificate
chmod u+w "$SOURCE_CERTIFICATE"
printf 'unexpected_field=value\n' >> "$SOURCE_CERTIFICATE"
chmod 0444 "$SOURCE_CERTIFICATE"
expect_failure extra-field run_attester "$OUTPUT_PARENT/extra.json"

write_source_certificate
SOURCE_TARGET=$FIXTURE/source-target
mv "$SOURCE_CERTIFICATE" "$SOURCE_TARGET"
ln -s "$SOURCE_TARGET" "$SOURCE_CERTIFICATE"
expect_failure source-symlink run_attester "$OUTPUT_PARENT/symlink-source.json"
rm -f "$SOURCE_CERTIFICATE" "$SOURCE_TARGET"

write_source_certificate
RACE_REPLACEMENT=$FIXTURE/race-replacement
cp "$SOURCE_CERTIFICATE" "$RACE_REPLACEMENT"
chmod u+w "$RACE_REPLACEMENT"
sed 's/^run_attempt=2$/run_attempt=3/' "$RACE_REPLACEMENT" > "$RACE_REPLACEMENT.new"
mv "$RACE_REPLACEMENT.new" "$RACE_REPLACEMENT"
chmod 0444 "$RACE_REPLACEMENT"
MOCK_RACE_SOURCE=$SOURCE_CERTIFICATE
MOCK_RACE_REPLACEMENT=$RACE_REPLACEMENT
MOCK_RACE_MARKER=$FIXTURE/race-marker
export MOCK_RACE_SOURCE MOCK_RACE_REPLACEMENT MOCK_RACE_MARKER
expect_failure source-race run_attester "$OUTPUT_PARENT/race.json"
unset MOCK_RACE_SOURCE MOCK_RACE_REPLACEMENT MOCK_RACE_MARKER
rm -f "$FIXTURE/race-marker"

write_source_certificate
mkdir -p "$ROOT/opt/actions-runner-libkrun/_work/job-temp"
expect_failure residual-workspace run_attester "$OUTPUT_PARENT/residual.json"
rm -rf "$ROOT/opt"
MOCK_MOUNTS=$'/\n/opt/actions-runner-libkrun/_work/job-temp\n'
export MOCK_MOUNTS
expect_failure residual-mount run_attester "$OUTPUT_PARENT/mount.json"
unset MOCK_MOUNTS

write_cmdline 4101 /bin/bash /opt/actions-runner-libkrun/run.sh
expect_failure interpreter-prefixed-run-sh run_attester "$OUTPUT_PARENT/process-run.json"
rm -rf "$PROC_ROOT/4101"
write_cmdline 4102 /usr/bin/env bash /opt/actions-runner-libkrun/run-helper.sh
expect_failure interpreter-prefixed-run-helper \
  run_attester "$OUTPUT_PARENT/process-helper.json"
rm -rf "$PROC_ROOT/4102"
write_cmdline 4103 /opt/actions-runner-libkrun/bin/Runner.Listener run
expect_failure runner-listener-process run_attester "$OUTPUT_PARENT/process-listener.json"
rm -rf "$PROC_ROOT/4103"
write_cmdline 4104 /opt/actions-runner-libkrun/bin/Runner.Worker spawnclient 123 456
expect_failure runner-worker-process run_attester "$OUTPUT_PARENT/process-worker.json"
rm -rf "$PROC_ROOT/4104"

write_cmdline 4105 /bin/bash /opt/actions-runner-libkrun-other/run.sh
write_source_certificate
run_attester "$OUTPUT_PARENT/adjacent-path.json" >/dev/null
rm -rf "$PROC_ROOT/4105"

MOCK_RUNNER_SERVICE_STATE=active
export MOCK_RUNNER_SERVICE_STATE
expect_failure active-runner-service run_attester "$OUTPUT_PARENT/active-runner.json"
unset MOCK_RUNNER_SERVICE_STATE
MOCK_CLEANUP_SERVICE_STATE=active
export MOCK_CLEANUP_SERVICE_STATE
expect_failure active-cleanup-service run_attester "$OUTPUT_PARENT/active-cleanup.json"
MOCK_CLEANUP_SERVICE_STATE=failed
expect_failure failed-cleanup-service run_attester "$OUTPUT_PARENT/failed-cleanup.json"
unset MOCK_CLEANUP_SERVICE_STATE

if [[ "$EUID" -ne 0 ]]; then
  expect_failure root-gate "$ATTESTER" \
    --runner-name "$RUNNER_NAME" --runner-label "$RUNNER_LABEL" \
    --runner-registration-id "$REGISTRATION_ID" \
    --runner-group-name "$RUNNER_GROUP_NAME" --runner-group-id "$RUNNER_GROUP_ID" \
    --enrollment-receipt-sha256 "$ENROLLMENT_RECEIPT_SHA256" \
    --host-identity-digest "$HOST_DIGEST" \
    --source-certificate-anchor "$SOURCE_CERTIFICATE_ANCHOR" \
    --run-id "$RUN_ID" --run-attempt "$RUN_ATTEMPT" \
    --plan-digest "$PLAN" --manifest-digest "$MANIFEST" \
    --workflow-digest "$WORKFLOW" --test-scope-digest "$TEST_SCOPE" \
    --repository "$REPOSITORY" --repository-sha "$SHA" \
    --output "$OUTPUT_PARENT/root-gate.json"
fi

# Keep the original enrollment, cleanup and operator anchor; only the live boot changes.
check_prior_boot() (
  local run_dir before output_digest
  ATTEST_PRODUCTION_MODE=true
  DEFAULT_EVIDENCE_ROOT=$ATTEST_EVIDENCE_ROOT
  ATTEST_INSTALLED_PATH=$FIXTURE/installed
  DEFAULT_ATTESTER_PATH=$ATTEST_INSTALLED_PATH
  chmod 0755 "$ATTEST_INSTALLED_PATH"
  run_dir=$ATTEST_EVIDENCE_ROOT/$RUNNER_LABEL-$REGISTRATION_ID
  mkdir "$run_dir"
  SOURCE_CERTIFICATE=$run_dir/root-cleanup.txt
  MOCK_FD_TARGET=$SOURCE_CERTIFICATE
  ENROLLMENT_RECEIPT=$run_dir/enrollment-receipt.json
  EXPECTED_ATTESTATION_OUTPUT=$run_dir/cleanup-attestation.json
  write_enrollment_receipt
  write_source_certificate
  shopt -s dotglob
  before=$("$MOCKS/sha256sum" "$run_dir"/* "$ATTEST_INSTALLED_PATH")

  printf '%s\n' 76543210-89ab-4def-8123-456789abcdef > "$FIXTURE/next-boot-id"
  ATTEST_BOOT_ID_FILE=$FIXTURE/next-boot-id
  expect_failure prior-boot run_attester "$EXPECTED_ATTESTATION_OUTPUT"
  [[ "$FAILURE_OUTPUT" == 'cleanup_attestation_error=root cleanup certificate belongs to an unrelated host or boot' ]]
  [[ ! -e "$EXPECTED_ATTESTATION_OUTPUT" && ! -L "$EXPECTED_ATTESTATION_OUTPUT" ]]

  # Without a published attestation, retirement must leave the evidence in place.
  output_digest=$("$MOCKS/sha256sum" "$OUTPUT_ONE")
  expect_failure prior-boot-retirement retire_attestation \
    --retire-output "$EXPECTED_ATTESTATION_OUTPUT" --expected-output-sha "${output_digest%%[[:space:]]*}" \
    --runner-label "$RUNNER_LABEL" --runner-registration-id "$REGISTRATION_ID" \
    --enrollment-receipt-sha256 "$ENROLLMENT_RECEIPT_SHA256"
  [[ "$FAILURE_OUTPUT" == 'cleanup_attestation_error=attestation output is unavailable' ]]
  [[ "$("$MOCKS/sha256sum" "$run_dir"/* "$ATTEST_INSTALLED_PATH")" == "$before" ]]

  ATTEST_BOOT_ID_FILE=$BOOT_ID_FILE
  run_attester "$EXPECTED_ATTESTATION_OUTPUT" >/dev/null
)
check_prior_boot

printf 'attest_agi_cleanup_tests=passed\n'
