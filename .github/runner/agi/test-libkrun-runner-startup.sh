#!/usr/bin/env bash
# shellcheck disable=SC1003,SC2016
set -Eeuo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PREPARE="$SCRIPT_DIR/prepare-libkrun-ephemeral-runner.sh"
WORKFLOW="$SCRIPT_DIR/../../workflows/agi-libkrun-validation.yml"
CALLER_WORKFLOW="$SCRIPT_DIR/../../workflows/agi-libkrun-pilot.yml"
ADMISSION="$SCRIPT_DIR/admit-libkrun-job.sh"
FINALIZER="$SCRIPT_DIR/finalize-libkrun-ephemeral-runner.sh"

bash -n "$PREPARE"
bash -n "$ADMISSION"
bash -n "$FINALIZER"
grep -Fq '      - main' "$CALLER_WORKFLOW"
if grep -Fq 'agi/runner-pilot' "$CALLER_WORKFLOW"; then
  echo "The integrated caller must be bound to protected main." >&2
  exit 1
fi
test "$(grep -Fc 'refs/heads/main' "$ADMISSION")" -eq 3
if grep -Fq 'refs/heads/agi/runner-pilot' "$ADMISSION"; then
  echo "The admission hook must reject the retired pilot branch." >&2
  exit 1
fi
grep -Fq 'EXPECTED_HOST=${AGI_EXPECTED_HOST:-}' "$FINALIZER"
grep -Fq 'KNOWN_HOSTS_FILE=${AGI_KNOWN_HOSTS_FILE:-}' "$FINALIZER"
if grep -Eq '(^|[^0-9])10\.118\.46\.33([^0-9]|$)|ranman01@' "$FINALIZER"; then
  echo "The integrated finalizer must not embed a personal account or CRB address." >&2
  exit 1
fi
FINALIZER_ERROR=$(mktemp)
trap 'rm -f "$FINALIZER_ERROR"' EXIT
if "$FINALIZER" agi-libkrun-0000000000000000000000000000000000000000 \
  >"$FINALIZER_ERROR" 2>&1; then
  echo "The finalizer must reject an implicit AGI host." >&2
  exit 1
fi
grep -Fq 'AGI host and AGI_EXPECTED_HOST must both be supplied explicitly.' \
  "$FINALIZER_ERROR"
if AGI_EXPECTED_HOST=operator@agi.example \
  "$FINALIZER" agi-libkrun-0000000000000000000000000000000000000000 \
    operator@agi.example >"$FINALIZER_ERROR" 2>&1; then
  echo "The finalizer must reject an implicit known-hosts file." >&2
  exit 1
fi
grep -Fq 'Pinned SSH known-hosts file is unavailable:' "$FINALIZER_ERROR"
test "$(grep -c '^TemporaryFileSystem=' "$PREPARE")" -eq 8
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0755,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/_temp:rw,nodev,nosuid,size=2G,nr_inodes=131072,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-temp:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0770,uid=$JOB_UID,gid=$WORK_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-home:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=0700,uid=$JOB_UID,gid=$JOB_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/job-inputs:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0750,uid=$RUNNER_UID,gid=$WORK_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=$INSTALL_DIR/_work/trusted-results:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID' "$PREPARE"
grep -Fq 'TemporaryFileSystem=/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777' "$PREPARE"
grep -Fq 'TemporaryFileSystem=/var/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777' "$PREPARE"
grep -Fq 'ExecStart=$INSTALL_DIR/run.sh' "$PREPARE"

grep -Fq '"$AGI_GUARD" "$AGI_SANDBOX" /usr/bin/mkdir -p \' "$WORKFLOW"
test "$(grep -Fc '/usr/bin/bsdtar \' "$WORKFLOW")" -eq 2
if grep -Fq '/usr/bin/tar \' "$WORKFLOW"; then
  echo "GNU tar must not run inside the RestrictSUIDSGID sandbox." >&2
  exit 1
fi
grep -Fxq 'libarchive-tools=3.8.5-1ubuntu2.3' \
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

grep -Fq 'KillMode=control-group' "$PREPARE"
grep -Fq 'RuntimeMaxSec=45min' "$PREPARE"
grep -Fq 'Restart=no' "$PREPARE"
grep -Fq 'RestrictSUIDSGID=true' "$PREPARE"
grep -Fq 'ExecStopPost=+/usr/bin/systemctl --no-block start $CLEANUP_SERVICE' \
  "$PREPARE"

echo "libkrun_runner_startup_contract=verified"
