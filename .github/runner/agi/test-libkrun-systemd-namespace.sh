#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this credential-free systemd fixture through sudo." >&2
  exit 1
fi

for required_command in findmnt mountpoint nsenter setpriv systemctl systemd-analyze; do
  command -v "$required_command" >/dev/null
done

CONTROL_UID=${SUDO_UID:?SUDO_UID is required}
CONTROL_GID=${SUDO_GID:?SUDO_GID is required}
JOB_UID=$(id -u nobody)
JOB_GID=$(id -g nobody)
WORK_GID=$CONTROL_GID
FIXTURE_ID="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$"
ROOT="/run/agi-libkrun-namespace-$FIXTURE_ID"
WORK_ROOT="$ROOT/work"
RUNNER_TEMP="$WORK_ROOT/_temp"
JOB_TEMP="$WORK_ROOT/job-temp"
JOB_HOME="$WORK_ROOT/job-home"
JOB_INPUTS="$WORK_ROOT/job-inputs"
TRUSTED_RESULTS="$WORK_ROOT/trusted-results"
SERVICE="agi-libkrun-namespace-$FIXTURE_ID.service"
UNIT="/etc/systemd/system/$SERVICE"

cleanup() {
  systemctl stop "$SERVICE" >/dev/null 2>&1 || true
  rm -f "$UNIT"
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl reset-failed "$SERVICE" >/dev/null 2>&1 || true
  rm -rf --one-file-system "$ROOT"
}
trap cleanup EXIT HUP INT TERM

install -d -m 0755 -o root -g root "$WORK_ROOT"
cat > "$UNIT" <<EOF
[Unit]
Description=Credential-free AGI libkrun namespace fixture

[Service]
Type=simple
User=$CONTROL_UID
Group=$CONTROL_GID
WorkingDirectory=$ROOT
TemporaryFileSystem=$WORK_ROOT:rw,nodev,nosuid,size=128M,nr_inodes=8192,mode=0755,uid=$CONTROL_UID,gid=$CONTROL_GID
TemporaryFileSystem=$RUNNER_TEMP:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=0700,uid=$CONTROL_UID,gid=$CONTROL_GID
TemporaryFileSystem=$JOB_TEMP:rw,nodev,nosuid,size=32M,nr_inodes=2048,mode=2770,uid=$JOB_UID,gid=$WORK_GID
TemporaryFileSystem=$JOB_HOME:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=0700,uid=$JOB_UID,gid=$JOB_GID
TemporaryFileSystem=$JOB_INPUTS:rw,nodev,nosuid,size=8M,nr_inodes=512,mode=0750,uid=$CONTROL_UID,gid=$WORK_GID
TemporaryFileSystem=$TRUSTED_RESULTS:rw,nodev,nosuid,size=8M,nr_inodes=512,mode=0700,uid=$CONTROL_UID,gid=$CONTROL_GID
ExecStart=/usr/bin/sleep 120
KillMode=control-group
Restart=no
RuntimeMaxSec=2min
EOF

systemd-analyze verify "$UNIT"
systemctl daemon-reload
systemctl start "$SERVICE"

MAIN_PID=$(systemctl show --property MainPID --value "$SERVICE")
if [[ ! "$MAIN_PID" =~ ^[1-9][0-9]*$ || ! -d "/proc/$MAIN_PID" ]]; then
  echo "The namespace fixture did not start." >&2
  systemctl --no-pager --full status "$SERVICE" >&2 || true
  exit 1
fi

inside_namespace() {
  nsenter --target "$MAIN_PID" --mount -- "$@"
}

for private_mount in \
  "$WORK_ROOT" "$RUNNER_TEMP" "$JOB_TEMP" "$JOB_HOME" \
  "$JOB_INPUTS" "$TRUSTED_RESULTS"; do
  inside_namespace mountpoint -q "$private_mount"
  test "$(inside_namespace findmnt --noheadings --output FSTYPE --target "$private_mount")" = \
    tmpfs
done

test "$(inside_namespace stat -c '%u:%g:%a' "$WORK_ROOT")" = \
  "$CONTROL_UID:$CONTROL_GID:755"
test "$(inside_namespace stat -c '%u:%g:%a' "$RUNNER_TEMP")" = \
  "$CONTROL_UID:$CONTROL_GID:700"
test "$(inside_namespace stat -c '%u:%g:%a' "$JOB_TEMP")" = \
  "$JOB_UID:$WORK_GID:2770"
test "$(inside_namespace stat -c '%u:%g:%a' "$JOB_HOME")" = \
  "$JOB_UID:$JOB_GID:700"
test "$(inside_namespace stat -c '%u:%g:%a' "$JOB_INPUTS")" = \
  "$CONTROL_UID:$WORK_GID:750"
test "$(inside_namespace stat -c '%u:%g:%a' "$TRUSTED_RESULTS")" = \
  "$CONTROL_UID:$CONTROL_GID:700"

inside_namespace setpriv \
  --reuid "$JOB_UID" --regid "$JOB_GID" --groups "$WORK_GID" \
  touch "$JOB_TEMP/package-write" "$JOB_HOME/package-write"
if inside_namespace setpriv \
  --reuid "$JOB_UID" --regid "$JOB_GID" --groups "$WORK_GID" \
  touch "$JOB_INPUTS/forbidden" 2>/dev/null; then
  echo "The package identity unexpectedly wrote to reviewed inputs." >&2
  exit 1
fi
if inside_namespace setpriv \
  --reuid "$JOB_UID" --regid "$JOB_GID" --groups "$WORK_GID" \
  touch "$TRUSTED_RESULTS/forbidden" 2>/dev/null; then
  echo "The package identity unexpectedly wrote to trusted results." >&2
  exit 1
fi

systemctl stop "$SERVICE"
if mountpoint -q "$WORK_ROOT"; then
  echo "The private work mount leaked into the host namespace." >&2
  exit 1
fi

echo "libkrun_systemd_namespace_fixture=verified"
