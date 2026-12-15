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
extract "$prepare" PREPARATION_RECOVERY
extract "$prepare" PREPARATION_TOKEN_CLEANUP
extract "$prepare" REGISTRATION_ATTEMPT
extract "$cleanup" PREPARATION_GATE
extract "$cleanup" CLEANUP_EVIDENCE_GATE
awk '/^promoted_token_matches\(\)/ { capture = 1 }
     capture { print }
     capture && /^}/ { exit }' "$operations" > "$fixture/promoted"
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
  /# BEGIN_CLEANUP_EVIDENCE_GATE/ { evidence = NR }
  /^rm -f "\/etc\/systemd\/system\// { teardown = NR; exit }
  END { exit !(gate && gate < evidence && evidence < teardown) }
' "$cleanup"

mkdir "$fixture/before" "$fixture/pending" "$fixture/ready" "$fixture/conflict"
touch "$fixture/before/before-registration" "$fixture/pending/registration-pending" \
  "$fixture/ready/restart-shared-runner" "$fixture/conflict/restart-shared-runner" \
  "$fixture/conflict/registration-pending" "$fixture/file" "$fixture/input"
ln -s ready "$fixture/link"
ln -s missing "$fixture/dangling"

run_case() {
  env -i "$BASH" --noprofile --norc -s -- "$fixture" "$1" "$2" <<'CASE'
set -Eeuo pipefail
cd "$1"
PATH=/nonexistent
scenario=$2 STATE_DIR=$3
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
    input) echo 0:0:600:1:1:2 ;;
    */restart-shared-runner)
      if [[ $scenario == bad-mode ]]; then echo 0:0:644:1:0; else echo 0:0:600:1:0; fi ;;
    *) echo 0:0:711 ;;
  esac
}
case "$scenario" in
  boot|claim|bad-mode)
    . ./PREPARATION_GATE
    claim_failures=()
    if [[ $scenario == claim ]]; then claim_failures=(mismatch); fi
    . ./CLEANUP_EVIDENCE_GATE
    echo authorized
    exit 0 ;;
  promotion)
    . ./promoted
    ROOT_TOKEN=input ROOT_TOKEN_ID=$TOKEN_FILE_ID
    if promoted_token_matches; then exit 2; fi
    ROOT_TOKEN_ID=0:0:600:1:1:2
    promoted_token_matches
    ROOT_TOKEN=link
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
check boot ready 0 authorized
check promotion before 0 matched
echo "Runner recovery checks passed."
