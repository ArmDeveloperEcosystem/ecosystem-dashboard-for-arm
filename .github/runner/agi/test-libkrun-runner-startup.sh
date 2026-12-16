#!/usr/bin/env bash
# shellcheck disable=SC1003,SC2016
set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PREPARE="$SCRIPT_DIR/prepare-libkrun-ephemeral-runner.sh"
ADMISSION="$SCRIPT_DIR/admit-libkrun-job.sh"
CLEANUP="$SCRIPT_DIR/cleanup-libkrun-ephemeral-runner.sh"
ATTESTER="$SCRIPT_DIR/attest-agi-cleanup.sh"
FINALIZER="$SCRIPT_DIR/finalize-libkrun-ephemeral-runner.sh"
TOKEN_LEASE="$SCRIPT_DIR/lease-libkrun-registration-token.sh"
WORKFLOW="$SCRIPT_DIR/../../workflows/agi-libkrun-validation.yml"
DISPATCHER="$SCRIPT_DIR/../../workflows/agi-cohort-dispatch.yml"
OPERATIONS="$SCRIPT_DIR/../../AGI_RUNNER_OPERATIONS.md"
SHA=0123456789abcdef0123456789abcdef01234567
RUN_ID=123456789
RUN_ATTEMPT=2
RUNNER_LABEL="agi-libkrun-$SHA-r$RUN_ID-a$RUN_ATTEMPT"
if command -v sha256sum >/dev/null; then
  RUNNER_NAME_DIGEST=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    ArmDeveloperEcosystem/ecosystem-dashboard-for-arm "$SHA" "$RUN_ID" \
    "$RUN_ATTEMPT" | sha256sum)
else
  RUNNER_NAME_DIGEST=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    ArmDeveloperEcosystem/ecosystem-dashboard-for-arm "$SHA" "$RUN_ID" \
    "$RUN_ATTEMPT" | shasum -a 256)
fi
RUNNER_NAME_DIGEST=${RUNNER_NAME_DIGEST%%[[:space:]]*}
RUNNER_NAME=agi-libkrun-v1-${RUNNER_NAME_DIGEST:0:48}
RUNNER=$RUNNER_LABEL
[[ "$RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ ]]
[[ "${#RUNNER_NAME}" -le 64 ]]
MAX_RUN_ID=99999999999999999999
MAX_RUN_ATTEMPT=999999
MAX_RUNNER_LABEL="agi-libkrun-$SHA-r$MAX_RUN_ID-a$MAX_RUN_ATTEMPT"
[[ "${#MAX_RUNNER_LABEL}" -gt 64 ]]
if command -v sha256sum >/dev/null; then
  MAX_RUNNER_NAME_DIGEST=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    ArmDeveloperEcosystem/ecosystem-dashboard-for-arm "$SHA" "$MAX_RUN_ID" \
    "$MAX_RUN_ATTEMPT" | sha256sum)
else
  MAX_RUNNER_NAME_DIGEST=$(printf \
    'arm-dashboard-agi-runner-name-v1\0%s\0%s\0%s\0%s' \
    ArmDeveloperEcosystem/ecosystem-dashboard-for-arm "$SHA" "$MAX_RUN_ID" \
    "$MAX_RUN_ATTEMPT" | shasum -a 256)
fi
MAX_RUNNER_NAME_DIGEST=${MAX_RUNNER_NAME_DIGEST%%[[:space:]]*}
MAX_RUNNER_NAME=agi-libkrun-v1-${MAX_RUNNER_NAME_DIGEST:0:48}
[[ "$MAX_RUNNER_NAME" =~ ^agi-libkrun-v1-[a-f0-9]{48}$ ]]
[[ "${#MAX_RUNNER_NAME}" -eq 63 ]]

for script in \
  "$PREPARE" "$ADMISSION" "$SCRIPT_DIR/complete-libkrun-job.sh" "$CLEANUP" \
  "$ATTESTER" "$FINALIZER" "$TOKEN_LEASE"; do
  bash -n "$script"
done

grep -Fq 'EXPECTED_WORKFLOW_REF=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main' "$PREPARE"
grep -Fq 'EXPECTED_REF=refs/heads/main' "$PREPARE"
grep -Fq 'EXPECTED_EVENT=workflow_dispatch' "$PREPARE"
grep -Fq 'EXPECTED_JOB=test-libkrun' "$PREPARE"
grep -Fq '[[ "$#" -ne 10' "$PREPARE"
for field in \
  runner_registration_id runner_group_name runner_group_id run_id run_attempt \
  plan_digest manifest_digest workflow_digest test_scope_digest \
  host_identity_digest source_cleanup_certificate_anchor enrollment_receipt_sha256; do
  grep -Fq "printf '$field=%s\\n'" "$PREPARE"
done
grep -Fq 'ORGANIZATION_URL=https://github.com/ArmDeveloperEcosystem' "$PREPARE"
grep -Fq 'RUNNER_GROUP_NAME=ecosystem-dashboard-agi' "$PREPARE"
grep -Fq -- '--runnergroup "$RUNNER_GROUP_NAME"' "$PREPARE"
grep -Fq -- '--url "$ORGANIZATION_URL"' "$PREPARE"
grep -Fq -- '--name "$EPHEMERAL_NAME"' "$PREPARE"
grep -Fq -- '--labels "$EPHEMERAL_LABEL"' "$PREPARE"
if grep -Fq -- '--name "$EPHEMERAL_LABEL"' "$PREPARE"; then
  echo "The full routing label must not be reused as GitHub's bounded runner name." >&2
  exit 1
fi
if grep -Fq 'systemctl reset-failed' "$PREPARE"; then
  echo "Preparation must preserve failed-unit diagnostics." >&2
  exit 1
fi
grep -Fq 'rm -rf --one-file-system "$INSTALL_DIR" "/home/${RUNNER_USER:?}"' "$PREPARE"
test "$(grep -Fc 'count_matching_processes \' "$PREPARE")" -eq 2
test "$(awk '
  previous ~ /^[[:space:]]+trap - ERR$/ && $0 ~ /count_matching_processes/ { count++ }
  { previous = $0 }
  END { print count + 0 }
' "$PREPARE")" -eq 2
if grep -Eq 'listener_count=\$\(pgrep .+\| wc -l\)' "$PREPARE"; then
  echo "Listener counts must handle pgrep's no-match status under pipefail." >&2
  exit 1
fi
grep -Fq 'EXPECTED_RUNNER_GROUP_ID=${10:-}' "$PREPARE"
grep -Fq 'payload.get("agentId")' "$PREPARE" "$ADMISSION" "$CLEANUP"
test "$(awk '
  index($0, "raw.decode(\"utf-8-sig\")") { count++ }
  END { print count + 0 }
' "$PREPARE" "$ADMISSION" "$CLEANUP")" -eq 3
if grep -Fq 'raw.decode("utf-8")' "$PREPARE" "$CLEANUP"; then
  echo "Runner metadata readers must accept GitHub's optional UTF-8 BOM." >&2
  exit 1
fi
grep -Fq 'install -m 0755 -o root -g root \' "$PREPARE"
grep -Fq '"$SCRIPT_DIR/attest-agi-cleanup.sh" "$ATTESTER"' "$PREPARE"
for reviewed_path in \
  .github/workflows/agi-cohort-dispatch.yml \
  .github/workflows/agi-libkrun-validation.yml \
  .github/workflows/test-libkrun.yml \
  .github/scripts/agi_cohort_contract.py \
  .github/scripts/agi_compare_results.py \
  .github/scripts/agi_dispatch_plan.py \
  .github/scripts/agi_emit_evidence.py \
  .github/scripts/agi_operator_contract.py \
  .github/scripts/agi_workflow_inventory.py \
  .github/runner/agi/complete-libkrun-job.sh \
  .github/runner/agi/stage-libkrun-registration-token.py \
  .github/runner/agi/lease-libkrun-registration-token.sh \
  .github/runner/agi/cohorts/canary-001.yml; do
  grep -Fq "  $reviewed_path" "$PREPARE"
done
grep -Fq 'trap cleanup EXIT' "$TOKEN_LEASE"
grep -Fq "trap 'exit 1' HUP INT TERM" "$TOKEN_LEASE"
grep -Fq -- '--cleanup-lease --missing-ok' "$TOKEN_LEASE"
grep -Fq 'Token promotion was not acknowledged within 180 seconds.' "$TOKEN_LEASE"

RUNNER_METADATA_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-runner-metadata.XXXXXXXX")
trap 'rm -rf "$RUNNER_METADATA_FIXTURE"' EXIT HUP INT TERM
extract_metadata_validator() {
  local source=$1 marker=$2 target=$3
  awk -v marker="$marker" '
    $0 == marker { section = 1; next }
    section && $0 == "import json" { capture = 1 }
    capture && $0 == "PY" { exit }
    capture { print }
  ' "$source" > "$target"
  test -s "$target"
}
extract_metadata_validator "$PREPARE" \
  '# BEGIN_PREPARE_RUNNER_METADATA_VALIDATOR' \
  "$RUNNER_METADATA_FIXTURE/prepare.py"
extract_metadata_validator "$ADMISSION" \
  '# BEGIN_ADMISSION_RUNNER_METADATA_VALIDATOR' \
  "$RUNNER_METADATA_FIXTURE/admission.py"
extract_metadata_validator "$CLEANUP" \
  '# BEGIN_CLEANUP_RUNNER_METADATA_VALIDATOR' \
  "$RUNNER_METADATA_FIXTURE/cleanup.py"
python3 - "$RUNNER_METADATA_FIXTURE" "$RUNNER_NAME" <<'PY'
import json
import pathlib
import sys

fixture = pathlib.Path(sys.argv[1])
payload = {
    "agentId": 2468,
    "agentName": sys.argv[2],
    "gitHubUrl": "https://github.com/ArmDeveloperEcosystem",
    "workFolder": "_work",
}
encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
fixtures = {
    "plain.runner": encoded,
    "bom.runner": b"\xef\xbb\xbf" + encoded,
    "double-bom.runner": b"\xef\xbb\xbf\xef\xbb\xbf" + encoded,
    "duplicate.runner": b"\xef\xbb\xbf" + encoded.replace(
        b'"agentId":2468', b'"agentId":2468,"agentId":2468', 1
    ),
    "invalid-utf8.runner": b"\xef\xbb\xbf\xff",
}
for name, field, value in (
    ("boolean-id.runner", "agentId", True),
    ("zero-id.runner", "agentId", 0),
    ("wrong-name.runner", "agentName", "unexpected-runner"),
    ("wrong-url.runner", "gitHubUrl", "https://github.com/untrusted"),
    ("wrong-work.runner", "workFolder", "other"),
):
    changed = dict(payload)
    changed[field] = value
    fixtures[name] = json.dumps(changed, separators=(",", ":")).encode("utf-8")
for name, raw in fixtures.items():
    path = fixture / name
    path.write_bytes(raw)
    path.chmod(0o600)
PY
for validator in prepare admission cleanup; do
  arguments=("$RUNNER_NAME")
  if [[ "$validator" == prepare ]]; then
    arguments+=(https://github.com/ArmDeveloperEcosystem)
  elif [[ "$validator" == cleanup ]]; then
    arguments+=("$(id -u)" "$RUNNER_METADATA_FIXTURE" "$(printf '%064d' 0)")
  fi
  for valid in plain bom; do
    test "$(python3 "$RUNNER_METADATA_FIXTURE/$validator.py" \
      "$RUNNER_METADATA_FIXTURE/$valid.runner" "${arguments[@]}")" = 2468
  done
  for invalid in double-bom duplicate invalid-utf8 boolean-id zero-id wrong-name; do
    if python3 "$RUNNER_METADATA_FIXTURE/$validator.py" \
      "$RUNNER_METADATA_FIXTURE/$invalid.runner" "${arguments[@]}" \
      >/dev/null 2>&1; then
      echo "$validator accepted invalid runner metadata: $invalid" >&2
      exit 1
    fi
  done
done
for invalid in wrong-url wrong-work; do
  if python3 "$RUNNER_METADATA_FIXTURE/prepare.py" \
    "$RUNNER_METADATA_FIXTURE/$invalid.runner" "$RUNNER_NAME" \
    https://github.com/ArmDeveloperEcosystem >/dev/null 2>&1; then
    echo "Preparation accepted invalid runner metadata: $invalid" >&2
    exit 1
  fi
done
rm -rf "$RUNNER_METADATA_FIXTURE"
trap - EXIT HUP INT TERM

if grep -Fq 'source "$ADMISSION_CONFIG"' "$ADMISSION" "$CLEANUP"; then
  echo "Root admission state must be parsed as data, never sourced as shell." >&2
  exit 1
fi
for variable in \
  GITHUB_REPOSITORY GITHUB_SHA GITHUB_WORKFLOW_REF GITHUB_REF GITHUB_EVENT_NAME \
  GITHUB_JOB GITHUB_RUN_ID GITHUB_RUN_ATTEMPT AGI_PLAN_DIGEST \
  AGI_MANIFEST_DIGEST AGI_WORKFLOW_DIGEST AGI_TEST_SCOPE_DIGEST; do
  grep -Fq "\${$variable:-}" "$ADMISSION"
done
grep -Fq 'set(inputs) != {"reviewed_commit_sha"}' "$ADMISSION"
grep -Fq 'workflow_dispatch payload' "$ADMISSION"
grep -Fq 'object_pairs_hook=no_duplicates' "$ADMISSION"
grep -Fq 'allowed_top_level = {' "$ADMISSION"
grep -Fq 'consumed dispatch schema is not closed' "$ADMISSION"

PAYLOAD_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-admission-payload.XXXXXXXX")
trap 'rm -rf "$PAYLOAD_FIXTURE"' EXIT HUP INT TERM
awk '
  $0 == "# BEGIN_WORKFLOW_EVENT_VALIDATOR" { marker = 1; next }
  marker && $0 == "import json" { capture = 1 }
  capture && $0 == "PY" { exit }
  capture { print }
' "$ADMISSION" > "$PAYLOAD_FIXTURE/check.py"
cat > "$PAYLOAD_FIXTURE/event.json" <<'JSON'
{"inputs":{"reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567"},"ref":"refs/heads/main","repository":{"full_name":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"},"sender":{"login":"ranimandepudi"}}
JSON
python3 "$PAYLOAD_FIXTURE/check.py" \
  "$PAYLOAD_FIXTURE/event.json" \
  "$RUNNER" "$SHA" "$RUN_ID" "$RUN_ATTEMPT" \
  refs/heads/main ArmDeveloperEcosystem/ecosystem-dashboard-for-arm ranimandepudi

expect_payload_failure() {
  local label=$1 payload=$2
  if python3 "$PAYLOAD_FIXTURE/check.py" \
    "$payload" \
    "$RUNNER" "$SHA" "$RUN_ID" "$RUN_ATTEMPT" \
    refs/heads/main ArmDeveloperEcosystem/ecosystem-dashboard-for-arm ranimandepudi \
    >/dev/null 2>&1; then
    echo "Expected workflow_dispatch payload rejection: $label" >&2
    exit 1
  fi
}
cat > "$PAYLOAD_FIXTURE/push-shaped.json" <<'JSON'
{"after":"0123456789abcdef0123456789abcdef01234567","inputs":{"reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567"},"ref":"refs/heads/main","repository":{"full_name":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"},"sender":{"login":"ranimandepudi"}}
JSON
expect_payload_failure push-shaped "$PAYLOAD_FIXTURE/push-shaped.json"
cat > "$PAYLOAD_FIXTURE/extra-input.json" <<'JSON'
{"inputs":{"extra":"unreviewed","reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567"},"ref":"refs/heads/main","repository":{"full_name":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"},"sender":{"login":"ranimandepudi"}}
JSON
expect_payload_failure extra-input "$PAYLOAD_FIXTURE/extra-input.json"
cat > "$PAYLOAD_FIXTURE/duplicate-nested-key.json" <<'JSON'
{"inputs":{"reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567","reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567"},"ref":"refs/heads/main","repository":{"full_name":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"},"sender":{"login":"ranimandepudi"}}
JSON
expect_payload_failure duplicate-nested-key "$PAYLOAD_FIXTURE/duplicate-nested-key.json"
cat > "$PAYLOAD_FIXTURE/unknown-top-level.json" <<'JSON'
{"inputs":{"reviewed_commit_sha":"0123456789abcdef0123456789abcdef01234567"},"ref":"refs/heads/main","repository":{"full_name":"ArmDeveloperEcosystem/ecosystem-dashboard-for-arm"},"sender":{"login":"ranimandepudi"},"unreviewed":{"value":true}}
JSON
expect_payload_failure unknown-top-level "$PAYLOAD_FIXTURE/unknown-top-level.json"
ln -s "$PAYLOAD_FIXTURE/event.json" "$PAYLOAD_FIXTURE/event-link.json"
expect_payload_failure symlink "$PAYLOAD_FIXTURE/event-link.json"

python3 "$PAYLOAD_FIXTURE/check.py" \
  "$PAYLOAD_FIXTURE/event.json" \
  "agi-libkrun-$SHA-r$RUN_ID-a3" "$SHA" "$RUN_ID" 3 \
  refs/heads/main ArmDeveloperEcosystem/ecosystem-dashboard-for-arm ranimandepudi
python3 "$PAYLOAD_FIXTURE/check.py" \
  "$PAYLOAD_FIXTURE/event.json" \
  "agi-libkrun-$SHA-r987654321-a$RUN_ATTEMPT" "$SHA" 987654321 "$RUN_ATTEMPT" \
  refs/heads/main ArmDeveloperEcosystem/ecosystem-dashboard-for-arm ranimandepudi
if python3 "$PAYLOAD_FIXTURE/check.py" \
  "$PAYLOAD_FIXTURE/event.json" \
  "$RUNNER" "$SHA" "$RUN_ID" 3 \
  refs/heads/main ArmDeveloperEcosystem/ecosystem-dashboard-for-arm ranimandepudi \
  >/dev/null 2>&1; then
  echo "Same-SHA reruns must not reuse a runner identity across attempts." >&2
  exit 1
fi
rm -rf "$PAYLOAD_FIXTURE"
trap - EXIT HUP INT TERM

PROCESS_COUNT_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-process-count.XXXXXXXX")
trap 'rm -rf "$PROCESS_COUNT_FIXTURE"' EXIT HUP INT TERM
awk '
  $0 == "# BEGIN_PROCESS_COUNT_HELPER" { capture = 1; next }
  capture && $0 == "# END_PROCESS_COUNT_HELPER" { exit }
  capture { print }
' "$PREPARE" > "$PROCESS_COUNT_FIXTURE/helper.sh"
bash -c '
  set -Eeuo pipefail
  source "$1"
  ERR_LOG="$1.err-trap"
  trap '\''printf "rollback:%s\n" "$?" >> "$ERR_LOG"'\'' ERR
  pgrep() { return 1; }
  test "$(trap - ERR; count_matching_processes runner pattern)" = 0
  test ! -e "$ERR_LOG"
  pgrep() { printf "101\n"; }
  test "$(trap - ERR; count_matching_processes runner pattern)" = 1
  pgrep() { printf "101\n202\n"; }
  test "$(trap - ERR; count_matching_processes runner pattern)" = 2
  pgrep() { return 2; }
  set +e
  fatal_output=$(trap - ERR; count_matching_processes runner pattern 2>/dev/null)
  fatal_status=$?
  set -e
  test "$fatal_status" -eq 2
  test -z "$fatal_output"
  test "$(wc -l < "$ERR_LOG")" -eq 1
  rm -f "$ERR_LOG"
' _ "$PROCESS_COUNT_FIXTURE/helper.sh"
rm -rf "$PROCESS_COUNT_FIXTURE"
trap - EXIT HUP INT TERM

grep -Fq 'schema=arm-dashboard-agi-root-cleanup' "$CLEANUP"
grep -Fq 'ipc_cleanup=verified' "$CLEANUP"
grep -Fq 'permanent_restart=requested' "$CLEANUP"
grep -Fq 'Refusing to replace an existing cleanup certificate.' "$CLEANUP"
# Exercise the final evidence checks alone, never the destructive cleanup body.
(
  fixture=$(mktemp -d "${TMPDIR:-/tmp}/agi-cleanup-check.XXXXXXXX")
  trap 'rm -rf "$fixture"' EXIT
  EVIDENCE_ROOT=$fixture/evidence
  EXPECTED_EVIDENCE_DIRECTORY=$EVIDENCE_ROOT/run
  EXPECTED_ENROLLMENT_RECEIPT=$EXPECTED_EVIDENCE_DIRECTORY/enrollment-receipt.json
  EXPECTED_CLEANUP_CERTIFICATE=$EXPECTED_EVIDENCE_DIRECTORY/root-cleanup.txt
  mkdir -p "$EXPECTED_EVIDENCE_DIRECTORY"
  touch "$EXPECTED_ENROLLMENT_RECEIPT" "$EXPECTED_CLEANUP_CERTIFICATE"
  # Called indirectly by the extracted production predicate.
  # shellcheck disable=SC2317,SC2329
  stat() {
    case "$2:$3" in
      "%U:%G:%a:$ATTESTER") echo root:root:755 ;;
      "%U:%G:%a:$EVIDENCE_ROOT") echo root:root:711 ;;
      "%u:%a:$EXPECTED_EVIDENCE_DIRECTORY") echo 0:710 ;;
      "%u:%a:$EXPECTED_ENROLLMENT_RECEIPT") echo 0:444 ;;
      "%u:%a:$EXPECTED_CLEANUP_CERTIFICATE") echo "$certificate_owner_mode" ;;
      *) return 1 ;;
    esac
  }
  check_evidence() (
    certificate_owner_mode=$1
    # shellcheck source=/dev/null
    source "$fixture/check-evidence.sh"
  )
  awk '/^if \[\[ ! -f "\$ATTESTER" / { capture=1 }
       capture { print }
       capture && /^fi$/ { exit }' "$CLEANUP" > "$fixture/check-evidence.sh"
  test -s "$fixture/check-evidence.sh"
  check_evidence 0:444
  for invalid in 1:444 0:644; do
    if check_evidence "$invalid" 2>/dev/null; then
      echo "Cleanup accepted invalid certificate ownership or mode: $invalid" >&2
      exit 1
    fi
  done
  rm "$EXPECTED_CLEANUP_CERTIFICATE"
  ln -s "$EXPECTED_ENROLLMENT_RECEIPT" "$EXPECTED_CLEANUP_CERTIFICATE"
  if check_evidence 0:444 2>/dev/null; then
    echo "Cleanup accepted a symlink in place of the certificate." >&2
    exit 1
  fi
)
grep -Fq 'RemainAfterExit=no' "$PREPARE"
grep -Fq 'source_cleanup_certificate_sha256' "$ATTESTER"
grep -Fq 'enrollment_receipt_sha256' "$PREPARE" "$ADMISSION" "$CLEANUP" "$ATTESTER" "$FINALIZER"
grep -Fq 'runner_group_id' "$PREPARE" "$ADMISSION" "$CLEANUP" "$ATTESTER" "$FINALIZER"
grep -Fq 'runner_registration_id' "$ATTESTER" "$FINALIZER"
grep -Fq 'cleanup_attestation_json=' "$ATTESTER"
grep -Fq -- '--retire-output' "$ATTESTER" "$FINALIZER"
grep -Fq 'orgs/$ORGANIZATION/actions/runners/$RUNNER_REGISTRATION_ID' "$FINALIZER"
grep -Fq 'orgs/$ORGANIZATION/actions/runner-groups/$RUNNER_GROUP_ID/runners' "$FINALIZER"
grep -Fq 'orgs/$ORGANIZATION/actions/runner-groups' "$FINALIZER"
grep -Fq 'runner_registration_state=$RUNNER_REGISTRATION_STATE' "$FINALIZER"
grep -Fq 'if [[ "$RUNNER_REGISTRATION_STATE" == present_in_protected_group ]]; then' "$FINALIZER"
grep -Fq 'remote_runner_cleanup=already_absent' "$FINALIZER"
grep -Fq 'remote_runner_absence=verified' "$FINALIZER"
if grep -Fq 'or .name ==' "$FINALIZER"; then
  echo "Finalization must locate and delete the runner only by registration ID." >&2
  exit 1
fi
grep -Fq 'EXPECTED_HOST_ADDRESS=10.118.46.33' "$FINALIZER"
grep -Fq '"$AGI_REMOTE_USER" == root' "$FINALIZER"
if grep -Fq 'ranman01@10.118.46.33' "$FINALIZER"; then
  echo "The finalizer must not depend on a personal SSH identity." >&2
  exit 1
fi
grep -Fq 'EXPECTED_EVENT=workflow_dispatch' "$ATTESTER"
grep -Fq '"workflow_ref": "ArmDeveloperEcosystem/ecosystem-dashboard-for-arm/.github/workflows/agi-cohort-dispatch.yml@refs/heads/main"' "$FINALIZER"
grep -Fq '"event_name": "workflow_dispatch"' "$FINALIZER"
grep -Fq 'descriptor = os.open(output, flags, 0o600)' "$FINALIZER"
grep -Fq 'os.fchmod(descriptor, 0o444)' "$FINALIZER"
grep -Fq 'os.fsync(descriptor)' "$FINALIZER"
grep -Eq '^  test-libkrun:$' "$WORKFLOW"
grep -Fq 'on:' "$DISPATCHER"
grep -Fq 'workflow_dispatch:' "$DISPATCHER"
grep -Fq 'deployment-branch-policies' "$OPERATIONS"
grep -Fq '.restricted_to_workflows' "$OPERATIONS"
grep -Fq '.selected_workflows | sort' "$OPERATIONS"
grep -Fq '.repositories[0].full_name' "$OPERATIONS"
grep -Fq 'git -C "$WORKSTATION_SOURCE" checkout --detach "$REVIEWED_SHA"' \
  "$OPERATIONS"
grep -Fq 'python3 "$OPERATOR_TOOL" plan' "$OPERATIONS"
grep -Fq 'python3 "$OPERATOR_TOOL" preparation' "$OPERATIONS"
grep -Fq 'python3 "$OPERATOR_TOOL" finalization' "$OPERATIONS"
grep -Fq 'python3 "$OPERATOR_TOOL" cleanup-only' "$OPERATIONS"
grep -Fq 'stage-libkrun-registration-token.py' "$OPERATIONS"
grep -Fq "jq -erj '" "$OPERATIONS"
grep -Fq '(.token | test("^[!-~]{20,1023}$"))' "$OPERATIONS"
grep -Fq '.can_admins_bypass' "$OPERATIONS"
grep -Fq '.prevent_self_review' "$OPERATIONS"
grep -Fq 'sha256:%s %s' "$OPERATIONS"
grep -Fq 'sudo -kn "$ATTESTER" --check-installation' "$OPERATIONS"
grep -Fq 'cleanup_attester_installation=verified' "$ATTESTER"
awk '/\/usr\/sbin\/visudo -cf -/ { checked = 1 }
     /gh workflow run agi-cohort-dispatch.yml/ { ready = checked; exit }
     END { exit !ready }' "$OPERATIONS"
awk '/\/usr\/sbin\/visudo -cf -/ { checked = 1 }
     /systemctl stop "\$SHARED_SERVICE"/ { ready = checked; exit }
     END { exit !ready }' "$PREPARE"
grep -Fq 'sudo -n -l "$ATTESTER"' "$OPERATIONS"
grep -Fq 'cleanup-verified-no-comparison' "$OPERATIONS"
grep -Fq 'test "$RUN_CONCLUSION" = success' "$OPERATIONS"
grep -Fq 'Token lease cleanup did not complete successfully.' "$OPERATIONS"
grep -Fq 'Token promotion cleanup did not complete successfully.' "$OPERATIONS"
grep -Fq 'Root-owned registration token cleanup failed.' "$OPERATIONS"
if grep -Fq 'wait "$TOKEN_LEASE_PID" 2>/dev/null || true' "$OPERATIONS"; then
  echo "The workstation trap must not suppress lease cleanup failure." >&2
  exit 1
fi
if grep -Fq '>/dev/null 2>&1 || true' "$OPERATIONS"; then
  echo "The CRB trap must not suppress staged-token cleanup failure." >&2
  exit 1
fi
if grep -Fq 'REGISTRATION_TOKEN=' "$OPERATIONS"; then
  echo "The operator procedure must stream, not retain, the registration token." >&2
  exit 1
fi

TOKEN_STREAM_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-token-stream.XXXXXXXX")
trap 'rm -rf "$TOKEN_STREAM_FIXTURE"' EXIT HUP INT TERM
token_value=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-demo
printf '{"token":"%s"}\n' "$token_value" | \
  jq -erj 'if (.token|type)=="string" and (.token|test("^[!-~]{20,1023}$")) then .token else error("invalid registration token") end' \
  > "$TOKEN_STREAM_FIXTURE/actual"
printf '%s' "$token_value" > "$TOKEN_STREAM_FIXTURE/expected"
cmp -s "$TOKEN_STREAM_FIXTURE/expected" "$TOKEN_STREAM_FIXTURE/actual"

# Exercise the real child program with an execve probe, never runuser or config.sh.
python3 -I - "$PREPARE" "$TOKEN_STREAM_FIXTURE" <<'PY'
import hashlib
import pathlib
import shlex
import subprocess
import sys

source = pathlib.Path(sys.argv[1]).read_text()
fixture = pathlib.Path(sys.argv[2]).resolve()
section = source.split("# BEGIN_RUNNER_CONFIGURATION\n")[1].split("# END_RUNNER_CONFIGURATION")[0]
assert 'configure_runner < "$TOKEN_FILE" 9>&-' in section
assert 'stat -Lc "$TOKEN_STAT_FORMAT" /proc/self/fd/0' in section
assert '"$TOKEN_FILE_ID" != 0:0:600:1:*' in source
assert "REGISTRATION_TOKEN=" not in source
assert "verify_token_descriptor || return 1" in section
if sys.platform == "linux":
    # Equal dummy bytes on distinct inodes. No root ownership or runuser required.
    verify = section.split("configure_runner()")[0]
    assert "/usr/sbin/runuser" not in verify
    stat_format = next(line for line in source.splitlines() if line.startswith("TOKEN_STAT_FORMAT="))
    code = "set -eu\n" + stat_format + "\n" + verify + """
TOKEN_FILE_ID=$(stat -c "$TOKEN_STAT_FORMAT" -- actual)
verify_token_descriptor
"""
    for name, status in (("actual", 0), ("expected", 1)):
        with (fixture / name).open("rb") as stream:
            result = subprocess.run(["bash", "-c", code], cwd=fixture, stdin=stream,
                                    capture_output=True, timeout=5, env={})
        assert result.returncode == status, result
        assert (b"input changed" in result.stderr) == (status == 1)

command = section[section.index("/usr/sbin/runuser"):].split("\n}\n")[0]
argv = shlex.split(command.replace("\\\n", ""))
assert argv[:14] == [
    "/usr/sbin/runuser", "--user", "$RUNNER_USER", "--group", "$RUNNER_GROUP",
    "--supp-group", "$WORK_GROUP", "--", "/usr/bin/env", "-i", "/usr/bin/python3",
    "-I", "-S", "-c",
]
assert argv[15:] == [
    "$RUNNER_USER", "$INSTALL_DIR/config.sh", "--unattended", "--ephemeral",
    "--disableupdate", "--no-default-labels", "--url", "$ORGANIZATION_URL",
    "--runnergroup", "$RUNNER_GROUP_NAME", "--name", "$EPHEMERAL_NAME",
    "--labels", "$EPHEMERAL_LABEL", "--work", "_work",
]
probe = """
import hashlib, os, sys
def check_exec(path, args, env):
    assert path == sys.argv[2] and args == sys.argv[2:]
    assert os.getcwd() == os.path.dirname(path)
    assert os.path.samestat(os.fstat(0), os.stat(os.devnull))
    token = env.pop("ACTIONS_RUNNER_INPUT_TOKEN")
    assert all(token not in arg for arg in args)
    assert env == {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "USER": "fixture", "LOGNAME": "fixture", "HOME": "/home/fixture",
        "SHELL": "/usr/sbin/nologin",
    }
    print(hashlib.sha256(token.encode("ascii")).hexdigest())
os.execve = check_exec
"""
child = [sys.executable, "-I", "-S", "-c", probe + argv[14],
         "fixture", str(fixture / "config.sh"), *argv[17:]]
for token in ((fixture / "actual").read_bytes(), b"x" * 20, b"!" * 1023, b"$'\\;*" * 8,
              b"", b"x" * 19, b"x" * 1024, b"x" * 20 + b"\n", b"x " * 20,
              b"x" * 20 + b"\0", b"x" * 20 + b"\xff"):
    result = subprocess.run(child, input=token, capture_output=True, timeout=5,
                            env={"UNTRUSTED": "must-not-survive"})
    if 20 <= len(token) <= 1023 and all(33 <= b <= 126 for b in token):
        assert result.returncode == 0 and not result.stderr
        assert result.stdout == hashlib.sha256(token).hexdigest().encode() + b"\n"
    else:
        assert result.returncode == 1 and not result.stdout
        assert result.stderr == b"The organization runner registration token is malformed.\n"

# Exercise the exit trap in fresh shells with no external commands on PATH.
handler = source.split("# BEGIN_PREPARATION_RECOVERY\n")[1].split("# END_PREPARATION_RECOVERY")[0]
assert source.index("trap recover_preparation EXIT") < source.index("install -d -m 0755")
assert source.index("cleanup_armed=true") < source.index('systemctl stop "$SHARED_SERVICE"')
assert section.index("configured=true") > section.index("configure_runner <")
disarm = "trap cleanup_token EXIT\ntrap - HUP INT TERM"
assert source.index(disarm) > source.index('echo "enrollment_receipt_sha256=')
assert "early_rollback() {" in handler
stubs = """
set -Eeuo pipefail
PATH=/nonexistent
exec 9</dev/null 3>&1
INSTALL_DIR=$1
failure=$2
SERVICE=worker CLEANUP_SERVICE=cleanup SHARED_SERVICE=shared
RUNNER_USER=control JOB_USER=job WORK_GROUP=work JOB_GROUP=job RUNNER_GROUP=control
STATE_DIR=state EVIDENCE_ROOT=evidence SHARED_DROPIN_DIR=dropin
ADMISSION_HOOK=hook ADMISSION_CONFIG=config COMMAND_GUARD=guard JOB_SANDBOX=sandbox
ATTESTER=attester ATTESTER_SUDOERS=attester-rule CLEANUP_HELPER=helper SHARED_DROPIN=gate
record() {
  if ( : <&9 ) 2>/dev/null; then
    [[ "$*" != "start cleanup" ]] || echo lock-still-open >&3
  else
    [[ "$*" == "start cleanup" ]] || echo lock-lost >&3
  fi
  echo "$*" >&3
  [[ "$*" != "$failure" ]]
}
cleanup_token() { record token; }
flock() { record "flock $*"; }
systemctl() {
  if [[ "$1" == show ]]; then
    if [[ "$2" == --property=ActiveState ]]; then
      [[ "$4" == cleanup && "$failure" != inspect ]] || return 1
      echo "${cleanup_state:-inactive}"
    elif [[ "$4" == worker ]]; then echo not-found; else echo loaded; fi
  else
    record "$@" || return 1
    if [[ "$*" == "stop cleanup" && "${requires_loaded:-false}" == true ]]; then
      record "propagated stop shared"
    fi
  fi
}
getent() { return "$lookup_status"; }
pkill() { return "$kill_status"; }
lookup_status=0 kill_status=1
userdel() { record userdel "$1"; }
groupdel() { record groupdel "$1"; }
rm() { record rm "${!#}"; }
rmdir() { record rmdir "${!#}"; }
"""
absence = source.split("# BEGIN_PREPARATION_ABSENCE\n")[1].split("# END_PREPARATION_ABSENCE")[0]
assert source.index("# BEGIN_PREPARATION_ABSENCE") < source.index("trap recover_preparation EXIT")
def precheck(setup):
    return subprocess.run(
        ["bash", "-c", stubs + setup + "\n" + absence, "fixture", "absent", ""],
        cwd=fixture, capture_output=True, text=True, timeout=5, env={},
    )
assert precheck("lookup_status=2").returncode == 0
assert "ATTESTER_SUDOERS=/etc/sudoers.d/agi-libkrun-cleanup-attester\n" in source
rule = fixture / "attester-rule"
rule.write_text("prior rule")
for existing in ("regular", "dangling"):
    if existing == "dangling":
        rule.symlink_to("missing")
    blocked = precheck("lookup_status=2")
    assert blocked.returncode == 1 and "Existing ephemeral runner path: attester-rule" in blocked.stderr
    assert not blocked.stdout
    rule.unlink()
assert precheck("lookup_status=1").returncode == 1
assert precheck('getent() { [[ "$*" == "group control" ]] || return 2; }').returncode == 1
(fixture / "sandbox.new").symlink_to("missing")
assert precheck("lookup_status=2").returncode == 1
(fixture / ".runner").write_text("dummy")
for directory in ("state", "evidence", "dropin"):
    (fixture / directory).mkdir()

def recover(action, status, present=False, failure=""):
    result = subprocess.run(
        ["bash", "-c", stubs + handler + action, "fixture", "." if present else "absent", failure],
        cwd=fixture, capture_output=True, text=True, timeout=5, env={},
    )
    assert result.returncode == status, (action, result)
    assert ("Preparation recovery failed:" in result.stderr) == bool(failure), result
    return result.stdout.splitlines(), result.stderr

armed = "cleanup_armed=true\n"
reviewed = ["token", "flock -u 9", "start cleanup"]
assert recover(armed + "exit 9", 9, True)[0] == reviewed
assert recover(armed + "value=$(false)", 1, True)[0] == reviewed
assert recover(armed + "exit 10", 10, True, "start cleanup")[0] == reviewed
assert recover(armed + "configured=true; exit 11", 11)[0] == reviewed
assert recover(armed + "kill -TERM $$", 143)[0] == reviewed
assert recover(armed + disarm, 0, True)[0] == ["token"]

# Run the actual rollback, including every removal, with only shell stubs available.
clean = [
    "token", "stop cleanup", "userdel job", "userdel control", "groupdel work",
    "groupdel job", "groupdel control", "rm /home/control", "rm sandbox.new",
    "rmdir evidence", "rm state/restart-shared-runner", "rmdir state",
    "disable cleanup", "rm gate", "rmdir dropin", "daemon-reload",
    "enable shared", "restart shared",
]
# The drop-in has been loaded, but enable, state creation or marker installation
# can still fail. Model systemd's Requires= stop propagation, even for idle units.
assert source.index("Requires=$CLEANUP_SERVICE") < source.index("cleanup_armed=true")
unarmed = "requires_loaded=true\n"
pre_arm = ["token", *clean[2:-2], "start shared"]
assert recover(unarmed + "exit 7", 7)[0] == pre_arm
assert recover(unarmed + "kill -TERM $$", 143)[0] == pre_arm
assert recover(unarmed + "STATE_DIR=missing; exit 8", 8)[0] == [
    call for call in pre_arm if "state" not in call
]
for fault in ("inspect", "active", "activating", "failed", "daemon-reload"):
    state = "inactive" if fault == "daemon-reload" else fault
    calls, errors = recover(unarmed + f"cleanup_state={state}; exit 7", 7, failure=fault)
    assert "shared restart withheld" in errors and not any(call.endswith(" shared") for call in calls)
    if fault != "daemon-reload":
        assert "rm gate" not in calls and "disable cleanup" not in calls
assert recover(armed + "exit 8", 8)[0] == clean
assert recover(armed + "lookup_status=2; exit 8", 8)[0] == clean[:2] + clean[7:]
for action, diagnostic in (("lookup_status=1", "cannot inspect account"), ("kill_status=2", "pkill job")):
    calls, errors = recover(armed + action + "; exit 12", 12, failure=action)
    assert diagnostic in errors and "restart withheld" in errors and "restart shared" not in calls
for failure in clean:
    calls, errors = recover(armed + "exit 42", 42, failure=failure)
    assert failure in calls and set(calls) <= set(clean), (failure, calls)
    if failure != "restart shared":
        assert "restart shared" not in calls and "restart withheld" in errors, (failure, calls)
    if clean.index(failure) < clean.index("rm state/restart-shared-runner"):
        assert "rm state/restart-shared-runner" not in calls, (failure, calls)
    if clean.index(failure) <= clean.index("rmdir state"):
        assert "disable cleanup" not in calls and "rm gate" not in calls, (failure, calls)
    if failure == "rm /home/control":
        assert "rm sandbox.new" in calls and "rm gate" not in calls
PY
rm -rf "$TOKEN_STREAM_FIXTURE"
trap - EXIT HUP INT TERM

bash "$SCRIPT_DIR/test-libkrun-runner-recovery.sh"

awk '
  $0 == "```bash" { capture = 1; next }
  capture && $0 == "```" { capture = 0; next }
  capture { print }
' "$OPERATIONS" | bash -n

SOURCE_ACCESS_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-source-access.XXXXXXXX")
trap 'rm -rf "$SOURCE_ACCESS_FIXTURE"' EXIT HUP INT TERM
awk '
  $0 == "## Exact CRB Checkout And Token Staging" { section = 1; next }
  section && $0 == "```bash" { capture = 1; next }
  capture && $0 == "```" { exit }
  capture { print }
' "$OPERATIONS" > "$SOURCE_ACCESS_FIXTURE/runbook.sh"
python3 - "$SOURCE_ACCESS_FIXTURE/runbook.sh" <<'PY'
import pathlib
import sys

runbook = pathlib.Path(sys.argv[1]).read_text()
required = (
    "export AGI_OPERATOR_GROUP=agi-runner-admins",
    'getent group "$AGI_OPERATOR_GROUP" >/dev/null',
    "id -nG | tr ' ' '\\n' | grep -Fx \"$AGI_OPERATOR_GROUP\" >/dev/null",
    'sudo chown -R root:"$AGI_OPERATOR_GROUP" "$SOURCE_DIR"',
    'sudo chmod -R u=rwX,g=rX,o= "$SOURCE_DIR"',
    'test "$(stat -c \'%U:%G:%a\' "$SOURCE_DIR")" = \\\n'
    '  "root:$AGI_OPERATOR_GROUP:750"',
    'WRITABLE_PATH=$(find "$SOURCE_DIR" -xdev -perm /0022 -print -quit)',
    'test -z "$WRITABLE_PATH"',
    'test -x \\\n'
    '  "$SOURCE_DIR/.github/runner/agi/lease-libkrun-registration-token.sh"',
    'test -r \\\n'
    '  "$SOURCE_DIR/.github/runner/agi/stage-libkrun-registration-token.py"',
)
for statement in required:
    if runbook.count(statement) != 1:
        raise SystemExit(f"required source-access statement missing or repeated: {statement}")
if runbook.count("chmod ") != 1:
    raise SystemExit("source-access block must contain exactly one chmod command")
PY
mkdir -p "$SOURCE_ACCESS_FIXTURE/source/bin"
printf '#!/usr/bin/env bash\nexit 0\n' > \
  "$SOURCE_ACCESS_FIXTURE/source/bin/helper.sh"
printf 'reviewed bytes\n' > "$SOURCE_ACCESS_FIXTURE/source/data.txt"
chmod 700 "$SOURCE_ACCESS_FIXTURE/source" "$SOURCE_ACCESS_FIXTURE/source/bin"
chmod 700 "$SOURCE_ACCESS_FIXTURE/source/bin/helper.sh"
chmod 600 "$SOURCE_ACCESS_FIXTURE/source/data.txt"
chmod -R u=rwX,g=rX,o= "$SOURCE_ACCESS_FIXTURE/source"
python3 - "$SOURCE_ACCESS_FIXTURE/source" <<'PY'
import pathlib
import stat
import sys

source = pathlib.Path(sys.argv[1])
expected_modes = {
    source: 0o750,
    source / "bin": 0o750,
    source / "bin" / "helper.sh": 0o750,
    source / "data.txt": 0o640,
}
for path, expected in expected_modes.items():
    actual = stat.S_IMODE(path.stat().st_mode)
    if actual != expected:
        raise SystemExit(f"{path}: expected {expected:o}, got {actual:o}")
    if actual & 0o022:
        raise SystemExit(f"{path}: group/other write permission remains")
PY
rm -rf "$SOURCE_ACCESS_FIXTURE"
trap - EXIT HUP INT TERM

ARGUMENT_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-finalizer-arguments.XXXXXXXX")
trap 'rm -rf "$ARGUMENT_FIXTURE"' EXIT HUP INT TERM
awk '
  { print }
  $0 == "# END_FINALIZER_ARGUMENT_VALIDATION" { print "exit 0"; exit }
' "$FINALIZER" > "$ARGUMENT_FIXTURE/validate.sh"
digest=$(printf '%064d' 0 | tr 0 a)
bash "$ARGUMENT_FIXTURE/validate.sh" \
  "$RUNNER" 2468 1357 "$digest" "$digest" "$digest" \
  "$RUN_ID" "$RUN_ATTEMPT" "$digest" "$digest" "$digest" "$digest" \
  github-runner-operator@10.118.46.33
if bash "$ARGUMENT_FIXTURE/validate.sh" \
  "$RUNNER" 2468 1357 "$digest" "$digest" "$digest" \
  987654321 "$RUN_ATTEMPT" "$digest" "$digest" "$digest" "$digest" \
  github-runner-operator@10.118.46.33 \
  >/dev/null 2>&1; then
  echo "The finalizer must reject a runner identity bound to another run." >&2
  exit 1
fi
if bash "$ARGUMENT_FIXTURE/validate.sh" \
  "$RUNNER" 2468 1357 "$digest" "$digest" "$digest" \
  "$RUN_ID" "$RUN_ATTEMPT" "$digest" "$digest" "$digest" "$digest" \
  >/dev/null 2>&1; then
  echo "The finalizer must require an explicit operator SSH identity." >&2
  exit 1
fi
awk '
  /^python3 - "\$LOCAL_ATTESTATION_OUTPUT" <</ { capture = 1; next }
  capture && $0 == "PY" { exit }
  capture { print }
' "$FINALIZER" > "$ARGUMENT_FIXTURE/validate-output.py"
physical=$(cd "$ARGUMENT_FIXTURE" && pwd -P)
ln -s "$physical" "$physical/link"
python3 "$physical/validate-output.py" "$physical/new.json"
test ! -e "$physical/new.json"
for invalid in missing/new.json link/new.json validate-output.py; do
  if python3 "$physical/validate-output.py" "$physical/$invalid" 2>/dev/null; then
    echo "Expected local attestation path rejection: $invalid" >&2
    exit 1
  fi
done
rm -rf "$ARGUMENT_FIXTURE"
trap - EXIT HUP INT TERM

HOST_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-finalizer-host.XXXXXXXX")
trap 'rm -rf "$HOST_FIXTURE"' EXIT HUP INT TERM
awk '
  $0 == "# BEGIN_FINALIZER_HOST_VALIDATION" { capture = 1; next }
  capture && $0 == "# END_FINALIZER_HOST_VALIDATION" { exit }
  capture { print }
' "$FINALIZER" > "$HOST_FIXTURE/validate.sh"
bash -c '
  AGI_HOST=github-runner-operator@10.118.46.33
  EXPECTED_HOST_ADDRESS=10.118.46.33
  source "$1"
' _ "$HOST_FIXTURE/validate.sh"
for rejected_host in \
  root@10.118.46.33 \
  github-runner-operator@10.118.46.34 \
  github-runner-operator \
  github-runner-operator@10.118.46.33@unexpected; do
  if bash -c '
    AGI_HOST=$1
    EXPECTED_HOST_ADDRESS=10.118.46.33
    source "$2"
  ' _ "$rejected_host" "$HOST_FIXTURE/validate.sh" >/dev/null 2>&1; then
    echo "Expected finalizer host rejection: $rejected_host" >&2
    exit 1
  fi
done
rm -rf "$HOST_FIXTURE"
trap - EXIT HUP INT TERM

CLASSIFIER_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/agi-registration-classifier.XXXXXXXX")
trap 'rm -rf "$CLASSIFIER_FIXTURE"' EXIT HUP INT TERM
awk '
  $0 == "# BEGIN_EPHEMERAL_REGISTRATION_CLASSIFIER" { capture = 1; next }
  capture && $0 == "# END_EPHEMERAL_REGISTRATION_CLASSIFIER" { exit }
  capture { print }
' "$FINALIZER" > "$CLASSIFIER_FIXTURE/classifier.sh"
present_row=$'2468\t'"$RUNNER_NAME"$'\toffline\tfalse\tself-hosted,linux,arm64,'"$RUNNER_LABEL"
test "$(bash -c 'source "$1"; classify_ephemeral_registration 2468 "$2" "$3" "$4" "$4"' \
  _ "$CLASSIFIER_FIXTURE/classifier.sh" "$RUNNER_NAME" "$RUNNER_LABEL" "$present_row")" \
  = present_in_protected_group
test "$(bash -c 'source "$1"; classify_ephemeral_registration 2468 "$2" "$3" "" ""' \
  _ "$CLASSIFIER_FIXTURE/classifier.sh" "$RUNNER_NAME" "$RUNNER_LABEL")" \
  = automatically_removed
if bash -c 'source "$1"; classify_ephemeral_registration 2468 "$2" "$3" "" "$4"' \
  _ "$CLASSIFIER_FIXTURE/classifier.sh" "$RUNNER_NAME" "$RUNNER_LABEL" "$present_row" \
  >/dev/null 2>&1; then
  echo "A registration outside the protected group must fail closed." >&2
  exit 1
fi
mismatched_row=$'2468\tagi-libkrun-v1-000000000000000000000000000000000000000000000000\toffline\tfalse\tself-hosted,linux,arm64,'"$RUNNER_LABEL"
if bash -c 'source "$1"; classify_ephemeral_registration 2468 "$2" "$3" "$4" "$4"' \
  _ "$CLASSIFIER_FIXTURE/classifier.sh" "$RUNNER_NAME" "$RUNNER_LABEL" "$mismatched_row" \
  >/dev/null 2>&1; then
  echo "A mismatched registration identity must fail closed." >&2
  exit 1
fi
duplicate_rows="$present_row"$'\n'"$present_row"
if bash -c 'source "$1"; classify_ephemeral_registration 2468 "$2" "$3" "$4" "$4"' \
  _ "$CLASSIFIER_FIXTURE/classifier.sh" "$RUNNER_NAME" "$RUNNER_LABEL" "$duplicate_rows" \
  >/dev/null 2>&1; then
  echo "Duplicate runner registrations must fail closed." >&2
  exit 1
fi
rm -rf "$CLASSIFIER_FIXTURE"
trap - EXIT HUP INT TERM

test "$(grep -c '^TemporaryFileSystem=' "$PREPARE")" -eq 8
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0755,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/_temp:rw,nodev,nosuid,size=2G,nr_inodes=131072,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-temp:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0770,uid=$JOB_UID,gid=$WORK_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-home:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=0700,uid=$JOB_UID,gid=$JOB_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-inputs:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0750,uid=$RUNNER_UID,gid=$WORK_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/trusted-results:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777' "$PREPARE"
grep -Fq 'TemporaryFileSystem=/var/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777' "$PREPARE"
grep -Fxq 'ExecStart=$INSTALL_DIR/bin/Runner.Listener run' "$PREPARE"

grep -Fq '"$AGI_GUARD" "$AGI_SANDBOX" /usr/bin/mkdir -p \' "$WORKFLOW"
test "$(grep -Fc '/usr/bin/bsdtar \' "$WORKFLOW")" -eq 2
if grep -Fq '/usr/bin/tar \' "$WORKFLOW"; then
  echo "GNU tar must not run inside the RestrictSUIDSGID sandbox." >&2
  exit 1
fi
grep -Fxq 'binutils=2.46-3ubuntu2.2' \
  "$SCRIPT_DIR/libkrun-packages.ubuntu-26.04.lock"
grep -Fxq 'libarchive-tools=3.8.5-1ubuntu2.4' \
  "$SCRIPT_DIR/libkrun-packages.ubuntu-26.04.lock"
if grep -Fq 'chmod 2770 \' "$WORKFLOW"; then
  echo "The hardened runner must not set SGID bits from workflow code." >&2
  exit 1
fi

if grep -Eq '^ExecStart=[+!]' "$PREPARE"; then
  echo "The runner must not bypass user, capability, or namespace restrictions." >&2
  exit 1
fi

if grep -Eq '^ExecStartPre=.*\$INSTALL_DIR/_work' "$PREPARE"; then
  echo "Private tmpfs directories must be created in ExecStart's namespace." >&2
  exit 1
fi

grep -Fq 'JOB_UID=$(id -u "$JOB_USER")' "$PREPARE"
grep -Fq 'JOB_GID=$(id -g "$JOB_USER")' "$PREPARE"
grep -Fq 'WORK_GID=$(getent group "$WORK_GROUP" | cut -d: -f3)' "$PREPARE"
grep -Fq 'systemd-analyze verify "/etc/systemd/system/$SERVICE"' "$PREPARE"

group_line=$(grep -nF 'groupadd --system "$RUNNER_GROUP"' "$PREPARE" | cut -d: -f1)
temp_line=$(grep -nF 'temporary=$(mktemp /etc/agi-libkrun-admission.conf.tmp.XXXXXXXX)' "$PREPARE" | cut -d: -f1)
chown_line=$(grep -nF '&& chown "root:$RUNNER_GROUP" "$temporary"' "$PREPARE" | cut -d: -f1)
rename_line=$(grep -nF '&& mv "$temporary" "$ADMISSION_CONFIG"' "$PREPARE" | cut -d: -f1)
[[ "$group_line" -lt "$temp_line" && "$temp_line" -lt "$chown_line" \
  && "$chown_line" -lt "$rename_line" ]] || {
  echo "Admission configuration must be published atomically after its group exists." >&2
  exit 1
}
if grep -Fq '> "$ADMISSION_CONFIG"' "$PREPARE"; then
  echo "Admission configuration must never be written directly at its final path." >&2
  exit 1
fi
grep -Fq 'os.open(temporary, flags, 0o600)' "$PREPARE"
grep -Fq 'os.fchmod(descriptor, 0o444)' "$PREPARE"
grep -Fq 'Unretired AGI lifecycle evidence exists' "$PREPARE"

grep -Fq 'KillMode=control-group' "$PREPARE"
grep -Fq 'RuntimeMaxSec=45min' "$PREPARE"
grep -Fq 'Restart=no' "$PREPARE"
grep -Fq 'RestrictSUIDSGID=true' "$PREPARE"
grep -Fxq 'Environment=ACTIONS_RUNNER_HOOK_JOB_COMPLETED=$STATE_DIR/job-completed.sh' "$PREPARE"
grep -Fxq 'ExecStopPost=-+$CLEANUP_HELPER --record-listener-exit $ENROLLMENT_RECEIPT_SHA256' "$PREPARE"
grep -Fq 'ExecStopPost=+/usr/bin/systemctl --no-block start $CLEANUP_SERVICE' \
  "$PREPARE"

grep -Fq 'LIFECYCLE_LOCK=/run/lock/agi-libkrun-lifecycle.lock' "$PREPARE"
grep -Fq 'LOCK_FILE=/run/lock/agi-libkrun-lifecycle.lock' "$CLEANUP"
grep -Fq 'DEFAULT_LIFECYCLE_LOCK=/run/lock/agi-libkrun-lifecycle.lock' "$ATTESTER"
grep -Fq 'flock -w 30 9' "$PREPARE" "$CLEANUP"
grep -Fq '"$ATTEST_FLOCK" -w 30 9' "$ATTESTER"
test "$(grep -Fc 'flock -u 9' "$PREPARE")" -eq 1
if command -v flock >/dev/null 2>&1; then
  LOCK_FIXTURE=$(mktemp "${TMPDIR:-/tmp}/agi-cleanup-lock.XXXXXXXX")
  exec 8>"$LOCK_FIXTURE"
  flock 8
  if flock -w 1 "$LOCK_FIXTURE" true; then
    echo "Cleanup lock contention must fail closed." >&2
    exit 1
  fi
  exec 8>&-
  rm -f "$LOCK_FIXTURE"
else
  LOCK_FIXTURE=$(mktemp "${TMPDIR:-/tmp}/agi-cleanup-lock.XXXXXXXX")
  python3 - "$LOCK_FIXTURE" <<'PY'
import fcntl
import subprocess
import sys

path = sys.argv[1]
with open(path, "w", encoding="ascii") as lock_file:
    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import fcntl,sys; f=open(sys.argv[1],'w'); "
            "\ntry: fcntl.flock(f.fileno(), fcntl.LOCK_EX|fcntl.LOCK_NB)"
            "\nexcept BlockingIOError: raise SystemExit(0)"
            "\nraise SystemExit(1)",
            path,
        ],
        check=False,
    )
    if probe.returncode != 0:
        raise SystemExit("Cleanup lock contention did not fail closed")
PY
  rm -f "$LOCK_FIXTURE"
  echo "lock_contention_fixture=verified_fcntl"
fi

echo "libkrun_runner_startup_contract=verified"
