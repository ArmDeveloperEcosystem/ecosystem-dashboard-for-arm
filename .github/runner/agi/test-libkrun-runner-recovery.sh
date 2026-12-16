#!/usr/bin/env bash
# Exercise the lifecycle decisions only. Never execute a runner or service.
set -euo pipefail
umask 077
scripts=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
prepare="$scripts/prepare-libkrun-ephemeral-runner.sh"
cleanup="$scripts/cleanup-libkrun-ephemeral-runner.sh"
operations="$scripts/../../AGI_RUNNER_OPERATIONS.md"
fixture=$(mktemp -d "${TMPDIR:-/tmp}/agi-recovery.XXXXXXXX")
trap 'rm -rf -- "$fixture"' EXIT
trap 'exit 1' HUP INT TERM

extract() {
  awk -v name="$2" '
    $1 == "#" && $2 == "BEGIN_" name { active = 1; next }
    $1 == "#" && $2 == "END_" name { if (active) done = 1; exit }
    active { print }
    END { exit !done }
  ' "$1" > "$fixture/$2"
}

# Root preflight must never source the runbook. Compare it with the tested code below.
extract "${BASH_SOURCE[0]}" PROMOTED_TOKEN_MATCHES
if ! awk '/^promoted_token_matches\(\)/,/^}/' "$operations" | cmp -s - "$fixture/PROMOTED_TOKEN_MATCHES"; then
  echo "The runbook must contain exactly one copy of the reviewed promoted_token_matches function." >&2
  exit 1
fi

extract "$prepare" PREPARATION_RECOVERY
extract "$prepare" PREPARATION_TOKEN_CLEANUP
extract "$prepare" REGISTRATION_ATTEMPT
extract "$scripts/admit-libkrun-job.sh" JOB_ADMISSION_SIGNAL
extract "$scripts/complete-libkrun-job.sh" JOB_COMPLETION_SIGNAL
extract "$cleanup" LISTENER_EXIT
extract "$cleanup" PREPARATION_GATE
extract "$cleanup" CLEANUP_RUNNER_METADATA_VALIDATOR
extract "$cleanup" LOCAL_REGISTRATION_GATE
extract "$cleanup" CLEANUP_EVIDENCE_GATE
awk '/^import json$/ { capture=1 } /^PY$/ { exit } capture { print }' \
  "$fixture/CLEANUP_RUNNER_METADATA_VALIDATOR" > "$fixture/metadata.py"
test "$(grep -Fc 'cleanup_promoted_token' "$operations")" -eq 3
if grep -Fq 'rm -f -- /run/agi-libkrun-registration-token' "$operations"; then
  echo "The operator must never unlink a promoted token by pathname alone." >&2
  exit 1
fi

# The fixture must follow the real registration and publication boundaries.
awk '
  /# BEGIN_REGISTRATION_ATTEMPT/ { attempt = NR }
  /^  \/usr\/sbin\/runuser / { client = NR }
  /^listener_starting=true$/ { starting = NR }
  /^systemctl start "\$SERVICE"/ { start = NR }
  /^echo "enrollment_receipt_sha256=/ { reported = NR }
  /^mv -T .*restart-shared-runner"/ { ready = NR }
  END { exit !(attempt && attempt < client && client < starting &&
               starting < start && start < reported && reported < ready) }
' "$prepare"
awk '
  /# BEGIN_PREPARATION_GATE/ { gate = NR }
  /^if ! load_admission_config/ { config = NR }
  /! validate_enrollment_receipt;/ { receipt = NR }
  /^CURRENT_HOST_IDENTITY_DIGEST=/ { host = NR }
  /^systemctl stop "\$SERVICE"/ { stop = NR }
  /# BEGIN_LOCAL_REGISTRATION_GATE/ { registration = NR }
  /# BEGIN_CLEANUP_EVIDENCE_GATE/ { evidence = NR }
  /^rm -f "\/etc\/systemd\/system\// { teardown = NR; exit }
  END { exit !(gate && gate < config && config < receipt && receipt < host &&
               host < stop && stop < registration && registration < evidence && evidence < teardown) }
' "$cleanup"

mkdir "$fixture/before" "$fixture/pending" "$fixture/ready" "$fixture/conflict"
touch "$fixture/before/before-registration" "$fixture/pending/registration-pending" \
  "$fixture/ready/restart-shared-runner" "$fixture/conflict/restart-shared-runner" \
  "$fixture/conflict/registration-pending" "$fixture/file" "$fixture/input"
ln -s ready "$fixture/link"
ln -s input "$fixture/input-link"
ln -s missing "$fixture/dangling"
mkdir "$fixture/install"
metadata='{"agentId":2468,"agentName":"fixture","gitHubUrl":"https://github.com/ArmDeveloperEcosystem","workFolder":"_work"}'
printf '%s\n' "$metadata" > "$fixture/install/.runner"
python=$(command -v python3)

run_case() {
  env -i "$BASH" --noprofile --norc -s -- "$fixture" "$1" "$2" "$python" <<'CASE'
set -Eeuo pipefail
cd "$1"
PATH=/nonexistent
scenario=$2 STATE_DIR=$3 python=$4
EXPECTED_ENROLLMENT_RECEIPT_SHA256=$(printf '%064d' 1)
EXPECTED_RUNNER_REGISTRATION_ID=2468
SERVICE=worker CLEANUP_SERVICE=cleanup SHARED_SERVICE=shared
INSTALL_DIR=absent EVIDENCE_ROOT=evidence SHARED_DROPIN_DIR=dropin
JOB_USER=job RUNNER_USER=control JOB_GROUP=job RUNNER_GROUP=control WORK_GROUP=work
ADMISSION_HOOK=hook ADMISSION_CONFIG=config COMMAND_GUARD=guard JOB_SANDBOX=sandbox
ATTESTER=attester CLEANUP_HELPER=helper SHARED_DROPIN=gate
TOKEN_FILE=input TOKEN_STAT_FORMAT=fixture TOKEN_FILE_ID=0:0:600:1:1:1 DOWNLOAD_DIR=
exec 9</dev/null
systemctl() {
  if [[ $1 == show ]]; then echo not-found; else echo "service $*"; fi
}
flock() { echo unlock; }
getent() { return 2; }
rm() { echo "UNLINK ${!#}"; }
rmdir() { echo "rmdir $1"; }
shred() { echo shred; }
mv() {
  [[ $* == "-T before/before-registration before/registration-pending" ]] || return 1
  STATE_DIR=pending
}
stat() {
  case "${!#}" in
    input|input-link) echo 0:0:600:1:1:2 ;;
    */restart-shared-runner)
      if [[ $scenario == bad-mode ]]; then echo 0:0:644:1:0; else echo 0:0:600:1:0; fi ;;
    *) echo 0:0:711 ;;
  esac
}
# BEGIN_PROMOTED_TOKEN_MATCHES
promoted_token_matches() {
  [[ "$ROOT_TOKEN_ID" == 0:0:600:1:* && -f "$ROOT_TOKEN" && ! -L "$ROOT_TOKEN" \
    && "$(stat -c '%u:%g:%a:%h:%d:%i' -- "$ROOT_TOKEN")" == "$ROOT_TOKEN_ID" ]]
}
# END_PROMOTED_TOKEN_MATCHES
case "$scenario" in
  admit)
    RUNNER_METADATA=install/.runner
    fail() { exit 1; }
    . ./JOB_ADMISSION_SIGNAL
    exit 0 ;;
  complete)
    install_dir=install
    mv() {
      [[ "$*" == "-T -- install/.agi-admitted install/.agi-completed" ]] || return 1
      /bin/mv "$3" "$4"
    }
    . ./JOB_COMPLETION_SIGNAL
    exit 0 ;;
  exit-ok|exit-failed|exit-killed|exit-timeout)
    SERVICE_RESULT=success EXIT_CODE=exited EXIT_STATUS=0
    case "$scenario" in
      exit-failed) EXIT_STATUS=1 ;;
      exit-killed) EXIT_CODE=killed ;;
      exit-timeout) SERVICE_RESULT=timeout ;;
    esac
    set -- --record-listener-exit "$EXPECTED_ENROLLMENT_RECEIPT_SHA256"
    . ./LISTENER_EXIT
    exit 2 ;;
  boot|claim|bad-mode|admission-invalid|receipt-invalid|boot-changed)
    . ./PREPARATION_GATE
    claim_failures=() failures=()
    CONTROL_USER=control INSTALL_DIR=install
    id() { echo 1234; }
    record_claim_failure() { claim_failures+=("$1"); }
    read_local_runner_registration_id() {
      [[ $1 == 1234 && $scenario == boot ]] || exit 2
      # Fixture files belong to the test process, including during root preflight.
      "$python" -I -S ./metadata.py install/.runner fixture "$EUID" "$STATE_DIR" \
        "$EXPECTED_ENROLLMENT_RECEIPT_SHA256"
    }
    if [[ $scenario != boot ]]; then claim_failures=("$scenario"); fi
    . ./LOCAL_REGISTRATION_GATE
    . ./CLEANUP_EVIDENCE_GATE
    echo "authorized $registration"
    exit 0 ;;
  promotion)
    ROOT_TOKEN=input ROOT_TOKEN_ID=$TOKEN_FILE_ID
    if promoted_token_matches; then exit 2; fi
    ROOT_TOKEN_ID=0:0:600:1:1:2
    promoted_token_matches
    ROOT_TOKEN=input-link
    if promoted_token_matches; then exit 3; fi
    echo matched
    exit 0 ;;
esac
. ./PREPARATION_TOKEN_CLEANUP
. ./PREPARATION_RECOVERY
cleanup_armed=true
if [[ $scenario != substitute ]]; then TOKEN_FILE=; fi
case "$scenario" in
  interrupted) kill -TERM "$$" ;;
  failed-client|signal-client|configured|substitute|startup|committed)
    . ./REGISTRATION_ATTEMPT
    if [[ $scenario == failed-client ]]; then exit 32; fi
    if [[ $scenario == signal-client ]]; then kill -HUP "$$"; fi
    configured=true
    if [[ $scenario == startup || $scenario == committed ]]; then listener_starting=true; fi
    if [[ $scenario == committed ]]; then STATE_DIR=ready; fi ;;
esac
exit 42
CASE
}
check() {
  local scenario=$1 state=$2 expected=$3 pattern=$4 output status=0
  output=$(run_case "$scenario" "$state" 2>&1) || status=$?
  if [[ $status != "$expected" || $output != *"$pattern"* ]]; then
    printf 'Unexpected %s/%s result (%s): %s\n' "$scenario" "$state" "$status" "$output" >&2
    exit 1
  fi
  if [[ $scenario != interrupted && ( $output == *UNLINK* || $output == *rmdir* \
    || $output == *shred* || $output == *"service restart"* || $output == *authorized* && $expected != 0 ) ]]; then
    printf 'Unsafe recovery %s/%s: %s\n' "$scenario" "$state" "$output" >&2
    exit 1
  fi
  if [[ $scenario != committed && ( $output == *"service start cleanup"* || $output == *unlock* ) ]]; then
    printf 'Unexpected cleanup handoff: %s\n' "$output" >&2
    exit 1
  fi
}
check interrupted before 143 "service restart shared"
check failed-client before 32 "Registration attempted"
check signal-client before 129 "Registration attempted"
check configured before 42 "Registration attempted"
check substitute before 42 "substituted registration-token"
check startup before 42 "service stop worker"
check committed before 42 "service start cleanup"
for state in file link dangling missing pending ready; do
  check rollback "$state" 42 "unexpected preparation state path"
done
for state in before pending conflict file link dangling missing; do
  check boot "$state" 1 "service stop worker"
done
check claim ready 1 "shared restart withheld"
check bad-mode ready 1 "service stop worker"
check boot ready 0 "authorized 2468"
check promotion before 0 matched

# Replay an admitted job followed by the listener's normal local self-removal.
install=$fixture/install
check complete ready 1 "Missing or conflicting"
check admit ready 0 ""
rm "$install/.runner"
check boot ready 1 "local runner registration"
check complete ready 0 ""
for result in exit-failed exit-killed exit-timeout; do
  check "$result" ready 0 ""
  test ! -e "$fixture/ready/listener-exited"
  check boot ready 1 "local runner registration"
done
check exit-ok ready 0 ""
check boot ready 0 "authorized completed"
for prior_failure in admission-invalid receipt-invalid boot-changed; do
  check "$prior_failure" ready 1 "cleanup_attestation_failure=$prior_failure"
done
for marker in "$install/.agi-completed" "$fixture/ready/listener-exited"; do
  mv "$marker" "$marker.saved"
  check boot ready 1 "local runner registration"
  ln -s "$marker.saved" "$marker"
  check boot ready 1 "local runner registration"
  rm "$marker"
  printf '%064d\n' 2 > "$marker"
  check boot ready 1 "local runner registration"
  mv -f "$marker.saved" "$marker"
done
for conflict in .agi-admitted .credentials .credentials_rsaparams .runner_migrated; do
  touch "$install/$conflict"
  check boot ready 1 "local runner registration"
  rm "$install/$conflict"
done
# Even valid completion signals cannot override a conflicting local identity.
printf '%s\n' "$metadata" > "$install/.runner"
cp "$install/.agi-completed" "$install/.agi-admitted"
check boot ready 1 "local runner registration"
rm "$install/.agi-admitted"
chmod 0644 "$fixture/ready/listener-exited"
check boot ready 1 "local runner registration"
chmod 0600 "$fixture/ready/listener-exited"
for invalid in malformed "${metadata/2468/9876}" "${metadata/fixture/other}"; do
  printf '%s\n' "$invalid" > "$install/.runner"
  check boot ready 1 "local runner registration"
done
printf '%s\n' "$metadata" > "$fixture/valid"
rm "$install/.runner"
ln "$fixture/valid" "$install/.runner"
check boot ready 1 "local runner registration"
rm "$install/.runner"
ln -s "$fixture/valid" "$install/.runner"
check boot ready 1 "local runner registration"
rm "$fixture/valid"
check boot ready 1 "local runner registration"
rm "$install/.runner"
check boot ready 0 "authorized completed"
echo "Runner recovery checks passed."
