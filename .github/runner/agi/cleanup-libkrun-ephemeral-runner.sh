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
ADMISSION_HOOK=/usr/local/libexec/agi-libkrun-admission-hook.sh
ADMISSION_CONFIG=/etc/agi-libkrun-admission.conf
JOB_SANDBOX=/usr/local/libexec/agi-libkrun-sandbox-exec
COMMAND_GUARD=/usr/local/libexec/agi-libkrun-command-guard
CONFIG_EXEC=/usr/local/libexec/agi-libkrun-config-exec
SHARED_SERVICE=github-actions-runner-agi.service
SHARED_DROPIN_DIR="/etc/systemd/system/$SHARED_SERVICE.d"
SHARED_DROPIN="$SHARED_DROPIN_DIR/90-agi-libkrun-cleanup.conf"
STATE_DIR=/var/lib/agi-libkrun-ephemeral
CLEANUP_CERTIFICATE=/var/lib/agi-libkrun-last-cleanup
LOCK_FILE=/run/lock/agi-libkrun-cleanup.lock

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

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  exit 0
fi

failures=()
record_failure() {
  failures+=("$1")
  echo "Cleanup warning: $1" >&2
}

EXPECTED_LABEL=
if [[ -r "$ADMISSION_CONFIG" ]]; then
  # shellcheck source=/dev/null
  source "$ADMISSION_CONFIG"
fi
if [[ ! "${EXPECTED_LABEL:-}" =~ ^agi-libkrun-[a-f0-9]{40}$ \
  && -r "$STATE_DIR/runner-name" ]]; then
  EXPECTED_LABEL=$(< "$STATE_DIR/runner-name")
fi
if [[ ! "${EXPECTED_LABEL:-}" =~ ^agi-libkrun-[a-f0-9]{40}$ ]]; then
  record_failure "reviewed one-time runner label is unavailable"
fi

job_uid=
if id "$JOB_USER" >/dev/null 2>&1; then
  job_uid=$(id -u "$JOB_USER")
elif [[ -r "$STATE_DIR/job-uid" ]]; then
  job_uid=$(< "$STATE_DIR/job-uid")
fi
if [[ -n "$job_uid" && ! "$job_uid" =~ ^[0-9]+$ ]]; then
  record_failure "recorded package uid is invalid"
fi
if [[ -e "$STATE_DIR/job-account-created" && -z "$job_uid" ]]; then
  record_failure "package account was created but its uid is unavailable"
fi

systemctl stop "$SERVICE" >/dev/null 2>&1 || true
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

restart_required=false
if [[ -e "$STATE_DIR/restart-shared-runner" ]]; then
  restart_required=true
fi
if [[ "$restart_required" != true ]]; then
  record_failure "the permanent runner recovery marker is missing"
fi

if [[ "${#failures[@]}" -ne 0 ]]; then
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  echo "The permanent runner remains stopped for manual recovery." >&2
  exit 1
fi

rm -rf --one-file-system "$STATE_DIR" || record_failure "unable to remove ephemeral state"
if [[ -e "$STATE_DIR" ]]; then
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

certificate_tmp=
certificate_tmp=$(mktemp /var/lib/agi-libkrun-last-cleanup.XXXXXXXX) \
  || record_failure "unable to create cleanup certificate"
if [[ -n "$certificate_tmp" ]]; then
  if ! {
    printf 'runner_name=%s\n' "$EXPECTED_LABEL"
    printf 'job_uid=%s\n' "${job_uid:-not_created}"
    printf 'ipc_cleanup=verified\n'
    printf 'permanent_restart=requested\n'
    printf 'completed_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  } > "$certificate_tmp"; then
    record_failure "unable to write cleanup certificate"
  fi
  chown root:root "$certificate_tmp" \
    || record_failure "unable to set cleanup certificate ownership"
  chmod 0444 "$certificate_tmp" \
    || record_failure "unable to set cleanup certificate mode"
  if [[ "${#failures[@]}" -eq 0 ]]; then
    mv -f "$certificate_tmp" "$CLEANUP_CERTIFICATE" \
      || record_failure "unable to publish cleanup certificate"
  fi
fi

if [[ "${#failures[@]}" -ne 0 ]]; then
  [[ -z "$certificate_tmp" ]] || rm -f "$certificate_tmp"
  rm -f "$CLEANUP_CERTIFICATE"
  printf 'ephemeral_runner_cleanup=failure\n' >&2
  printf 'cleanup_failure=%s\n' "${failures[@]}" >&2
  exit 1
fi

echo "ephemeral_runner_cleanup=complete"
echo "permanent_runner_restart=requested"
