#!/usr/bin/env bash
set -Eeuo pipefail

REPOSITORY=ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
RUNNER_NAME=${1:-}
AGI_HOST=${2:-}
EXPECTED_HOST=${AGI_EXPECTED_HOST:-}
KNOWN_HOSTS_FILE=${AGI_KNOWN_HOSTS_FILE:-}

if [[ ! "$RUNNER_NAME" =~ ^agi-libkrun-[a-f0-9]{40}$ ]]; then
  echo "Usage: AGI_EXPECTED_HOST=user@host AGI_KNOWN_HOSTS_FILE=/path/to/pinned-known-hosts $0 agi-libkrun-<40-character reviewed commit SHA> user@host" >&2
  exit 1
fi
if [[ -z "$AGI_HOST" || -z "$EXPECTED_HOST" ]]; then
  echo "AGI host and AGI_EXPECTED_HOST must both be supplied explicitly." >&2
  exit 1
fi
command -v gh >/dev/null || {
  echo "GitHub CLI is required on the trusted operator workstation." >&2
  exit 1
}
command -v ssh >/dev/null || {
  echo "SSH is required on the trusted operator workstation." >&2
  exit 1
}
if [[ "$AGI_HOST" != "$EXPECTED_HOST" ]]; then
  echo "Refusing to certify an unexpected AGI host: $AGI_HOST" >&2
  exit 1
fi
if [[ -z "$KNOWN_HOSTS_FILE" || ! -r "$KNOWN_HOSTS_FILE" ]]; then
  echo "Pinned SSH known-hosts file is unavailable: $KNOWN_HOSTS_FILE" >&2
  exit 1
fi

ssh \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  -o ConnectTimeout=10 \
  -o UserKnownHostsFile="$KNOWN_HOSTS_FILE" \
  -o StrictHostKeyChecking=yes \
  "$AGI_HOST" \
  "bash -s -- '$RUNNER_NAME'" <<'REMOTE'
set -euo pipefail
expected_runner=$1
test ! -e /opt/actions-runner-libkrun
test ! -e /var/lib/agi-libkrun-ephemeral
test ! -e /home/github-runner-libkrun-control
test ! -e /home/github-runner-libkrun-job
test ! -e /usr/local/libexec/agi-libkrun-sandbox-exec
test ! -e /usr/local/libexec/agi-libkrun-config-exec
test ! -e /usr/local/libexec/agi-libkrun-command-guard
test ! -e /usr/local/libexec/agi-libkrun-cleanup
test ! -e /usr/local/libexec/agi-libkrun-admission-hook.sh
test ! -e /etc/agi-libkrun-admission.conf
test ! -e /etc/systemd/system/github-actions-runner-libkrun.service
test ! -e /etc/systemd/system/github-actions-runner-libkrun-cleanup.service
test ! -e /etc/systemd/system/github-actions-runner-agi.service.d/90-agi-libkrun-cleanup.conf
! id github-runner-libkrun-control >/dev/null 2>&1
! id github-runner-libkrun-job >/dev/null 2>&1
! getent group github-runner-libkrun-control >/dev/null 2>&1
! getent group github-runner-libkrun-job >/dev/null 2>&1
! getent group github-runner-libkrun-work >/dev/null 2>&1
systemctl is-active --quiet github-actions-runner-agi.service
systemctl is-enabled --quiet github-actions-runner-agi.service
test "$(pgrep -u github-runner -f '^/opt/actions-runner/bin/Runner.Listener run$' | wc -l)" -eq 1
certificate=/var/lib/agi-libkrun-last-cleanup
test "$(stat -c '%U:%G:%a' "$certificate")" = root:root:444
grep -Fqx "runner_name=$expected_runner" "$certificate"
awk -F= '$1 == "job_uid" && $2 ~ /^[0-9]+$/ { found = 1 } END { exit found ? 0 : 1 }' "$certificate"
grep -Fqx 'ipc_cleanup=verified' "$certificate"
grep -Fqx 'permanent_restart=requested' "$certificate"
REMOTE
echo "host_cleanup=verified"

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

matches=()
if ! runner_rows=$(
  gh api "repos/$REPOSITORY/actions/runners" --paginate \
    --jq ".runners[] | select(.name == \"$RUNNER_NAME\") | [.id, .status, .busy] | @tsv"
); then
  echo "Unable to query repository runner registrations; no cleanup claim was made." >&2
  exit 1
fi
while IFS= read -r match; do
  [[ -n "$match" ]] && matches[${#matches[@]}]="$match"
done <<< "$runner_rows"

if [[ "${#matches[@]}" -eq 0 ]]; then
  echo "remote_runner_cleanup=already_absent"
  exit 0
fi
if [[ "${#matches[@]}" -ne 1 ]]; then
  echo "Expected one runner named $RUNNER_NAME; found ${#matches[@]}." >&2
  exit 1
fi

IFS=$'\t' read -r runner_id runner_status runner_busy <<< "${matches[0]}"
if [[ "$runner_status" == online || "$runner_busy" == true ]]; then
  echo "Runner $RUNNER_NAME is still status=$runner_status busy=$runner_busy; refusing remote deletion." >&2
  exit 1
fi

gh api --method DELETE "repos/$REPOSITORY/actions/runners/$runner_id"
echo "remote_runner_cleanup=deleted"
echo "runner_name=$RUNNER_NAME"
