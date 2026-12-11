#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

RUNNER_VERSION=2.338.2
RUNNER_SHA256=670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945
RUNNER_USER=github-runner-nginx-control
RUNNER_GROUP=github-runner-nginx-control
JOB_USER=github-runner-nginx-job
JOB_GROUP=github-runner-nginx-job
WORK_GROUP=github-runner-nginx-work
INSTALL_DIR=/opt/actions-runner-nginx
SERVICE=github-actions-runner-nginx.service
CLEANUP_SERVICE=github-actions-runner-nginx-cleanup.service
CLEANUP_HELPER=/usr/local/libexec/agi-nginx-cleanup
ADMISSION_HOOK=/usr/local/libexec/agi-nginx-admission-hook.sh
ADMISSION_CONFIG=/etc/agi-nginx-admission.conf
JOB_SANDBOX=/usr/local/libexec/agi-nginx-sandbox-exec
COMMAND_GUARD=/usr/local/libexec/agi-nginx-command-guard
CONFIG_EXEC=/usr/local/libexec/agi-nginx-config-exec
SHARED_SERVICE=github-actions-runner-agi.service
SHARED_DROPIN_DIR="/etc/systemd/system/$SHARED_SERVICE.d"
SHARED_DROPIN="$SHARED_DROPIN_DIR/90-agi-nginx-cleanup.conf"
REPOSITORY_URL=https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm
STATE_DIR=/var/lib/agi-nginx-ephemeral
CLEANUP_CERTIFICATE=/var/lib/agi-nginx-last-cleanup
EXPECTED_TOKEN_FILE=/run/agi-nginx-registration-token
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
# Resolve the reviewed repository layout before invoking Git as root.
REPOSITORY_ROOT=$(cd -- "$SCRIPT_DIR/../../.." && pwd -P)
LOCK_FILE="$SCRIPT_DIR/nginx-packages.ubuntu-26.04.lock"
TOKEN_FILE=${1:-}
EPHEMERAL_LABEL=${2:-}
EXPECTED_SHA=${3:-}
DOWNLOAD_DIR=
ARCHIVE=
RUNNER_URL="https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this script as root from a reviewed commit." >&2
  exit 1
fi
if [[ "$TOKEN_FILE" != "$EXPECTED_TOKEN_FILE" || ! -s "$TOKEN_FILE" \
  || ! -f "$TOKEN_FILE" || -L "$TOKEN_FILE" ]]; then
  echo "Usage: $0 $EXPECTED_TOKEN_FILE agi-nginx-<40-hex> <reviewed-commit-sha>" >&2
  exit 1
fi
if [[ "$(stat -c %u "$TOKEN_FILE")" != 0 || "$(stat -c %a "$TOKEN_FILE")" != 600 ]]; then
  echo "The registration-token file must be a root-owned regular file with mode 0600." >&2
  exit 1
fi

cleanup_token() {
  if [[ -e "$TOKEN_FILE" ]]; then
    shred --remove "$TOKEN_FILE" 2>/dev/null || rm -f "$TOKEN_FILE"
  fi
  if [[ -n "$DOWNLOAD_DIR" && -d "$DOWNLOAD_DIR" ]]; then
    rm -rf --one-file-system "$DOWNLOAD_DIR"
  fi
}
trap cleanup_token EXIT

if [[ ! "$EPHEMERAL_LABEL" =~ ^agi-nginx-[a-f0-9]{40}$ ]]; then
  echo "The ephemeral runner label must be agi-nginx- followed by the full reviewed commit SHA." >&2
  exit 1
fi
if [[ ! "$EXPECTED_SHA" =~ ^[a-f0-9]{40}$ ]]; then
  echo "The reviewed commit must be a full lowercase 40-character Git SHA." >&2
  exit 1
fi
if [[ "$EPHEMERAL_LABEL" != "agi-nginx-$EXPECTED_SHA" ]]; then
  echo "The ephemeral runner label must be derived from the reviewed commit SHA." >&2
  exit 1
fi
if [[ ! -r "$LOCK_FILE" ]]; then
  echo "Package lock is missing: $LOCK_FILE" >&2
  exit 1
fi

git_command=(git -c "safe.directory=$REPOSITORY_ROOT" -C "$REPOSITORY_ROOT")
if [[ "$("${git_command[@]}" rev-parse HEAD)" != "$EXPECTED_SHA" ]]; then
  echo "The local checkout is not the reviewed commit $EXPECTED_SHA." >&2
  exit 1
fi
if ! "${git_command[@]}" diff --quiet || ! "${git_command[@]}" diff --cached --quiet; then
  echo "The reviewed checkout contains tracked modifications." >&2
  exit 1
fi
if [[ -n "$("${git_command[@]}" status --porcelain=v1 --untracked-files=all)" ]]; then
  echo "The reviewed checkout contains untracked files." >&2
  exit 1
fi

reviewed_paths=(
  .github/runner/agi/admit-nginx-job.sh
  .github/runner/agi/agi-nginx-config-exec.c
  .github/runner/agi/agi-nginx-sandbox-exec.c
  .github/runner/agi/agi-nginx-command-guard.sh
  .github/runner/agi/cleanup-nginx-ephemeral-runner.sh
  .github/runner/agi/finalize-nginx-ephemeral-runner.sh
  .github/runner/agi/nginx-packages.ubuntu-26.04.lock
  .github/runner/agi/nginx-http-smoke.py
  .github/runner/agi/build-nginx-baseline.sh
  .github/runner/agi/nginx-pilot-summary.py
  .github/runner/agi/test-nginx-pilot.py
  .github/runner/agi/prepare-nginx-ephemeral-runner.sh
  .github/runner/agi/test-nginx-runner-startup.sh
  .github/runner/agi/test-nginx-sandbox-capabilities.sh
  .github/runner/agi/test-nginx-systemd-namespace.sh
  .github/runner/agi/test-verify-installed-packages.sh
  .github/runner/agi/verify-installed-packages.sh
  .github/workflows/agi-nginx-pilot.yml
  .github/workflows/agi-nginx-validation.yml
)
for reviewed_path in "${reviewed_paths[@]}"; do
  expected_blob=$("${git_command[@]}" rev-parse "$EXPECTED_SHA:$reviewed_path")
  actual_blob=$("${git_command[@]}" hash-object "$REPOSITORY_ROOT/$reviewed_path")
  if [[ "$actual_blob" != "$expected_blob" ]]; then
    echo "Reviewed source mismatch: $reviewed_path" >&2
    exit 1
  fi
done
bash "$SCRIPT_DIR/test-nginx-runner-startup.sh"

# shellcheck source=/dev/null
source /etc/os-release
if [[ "$ID" != ubuntu || "$VERSION_ID" != 26.04 ]]; then
  echo "Expected Ubuntu 26.04; found ${PRETTY_NAME:-unknown}." >&2
  exit 1
fi
if [[ "$(dpkg --print-architecture)" != arm64 ]]; then
  echo "Expected arm64 architecture." >&2
  exit 1
fi
if [[ -e /var/lib/agi-libkrun-ephemeral || -e /opt/actions-runner-libkrun ]]; then
  echo "The libkrun pilot has active or residual state; finish its cleanup first." >&2
  exit 1
fi
if systemctl is-active --quiet "$SERVICE" \
  || id "$RUNNER_USER" >/dev/null 2>&1 \
  || id "$JOB_USER" >/dev/null 2>&1 \
  || getent group "$WORK_GROUP" >/dev/null \
  || [[ -e "$INSTALL_DIR" ]]; then
  echo "Ephemeral runner state already exists; run the reviewed cleanup first." >&2
  exit 1
fi
if pgrep -u github-runner -f '/opt/actions-runner/bin/Runner.Worker' >/dev/null 2>&1; then
  echo "The permanent runner is executing a job; refusing to continue." >&2
  exit 1
fi
if ! systemctl is-active --quiet "$SHARED_SERVICE" \
  || ! systemctl is-enabled --quiet "$SHARED_SERVICE"; then
  echo "The permanent AGI runner must be active and enabled before preparation." >&2
  exit 1
fi
shared_listener_count=$(pgrep -u github-runner -f '^/opt/actions-runner/bin/Runner.Listener run$' | wc -l)
if [[ "$shared_listener_count" -ne 1 ]]; then
  echo "Expected one permanent AGI runner listener; found $shared_listener_count." >&2
  exit 1
fi

early_rollback() {
  local rc=$?
  if [[ $# -eq 1 ]]; then
    rc=$1
  fi
  trap - ERR HUP INT TERM
  systemctl disable "$CLEANUP_SERVICE" >/dev/null 2>&1 || true
  rm -f \
    "/etc/systemd/system/$CLEANUP_SERVICE" \
    "$CLEANUP_HELPER" \
    "$ADMISSION_HOOK" \
    "$ADMISSION_CONFIG" \
    "$COMMAND_GUARD" \
    "$SHARED_DROPIN"
  rmdir "$SHARED_DROPIN_DIR" >/dev/null 2>&1 || true
  rm -rf --one-file-system "$STATE_DIR"
  systemctl daemon-reload >/dev/null 2>&1 || true
  exit "$rc"
}
trap early_rollback ERR
trap 'early_rollback 129' HUP
trap 'early_rollback 130' INT
trap 'early_rollback 143' TERM

install -d -m 0755 -o root -g root /usr/local/libexec
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/cleanup-nginx-ephemeral-runner.sh" "$CLEANUP_HELPER"
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/admit-nginx-job.sh" "$ADMISSION_HOOK"
install -m 0755 -o root -g root \
  "$SCRIPT_DIR/agi-nginx-command-guard.sh" "$COMMAND_GUARD"
rm -f "$CLEANUP_CERTIFICATE"
{
  printf 'EXPECTED_LABEL=%q\n' "$EPHEMERAL_LABEL"
  printf 'EXPECTED_SHA=%q\n' "$EXPECTED_SHA"
} > "$ADMISSION_CONFIG"
chown root:root "$ADMISSION_CONFIG"
chmod 0600 "$ADMISSION_CONFIG"
cat > "/etc/systemd/system/$CLEANUP_SERVICE" <<EOF
[Unit]
Description=Cleanup one-job Arm AGI nginx runner
After=local-fs.target
Before=$SHARED_SERVICE
ConditionPathExists=$STATE_DIR

[Service]
Type=oneshot
ExecStart=$CLEANUP_HELPER
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
install -d -m 0755 -o root -g root "$SHARED_DROPIN_DIR"
cat > "$SHARED_DROPIN" <<EOF
[Unit]
Requires=$CLEANUP_SERVICE
After=$CLEANUP_SERVICE
EOF
systemctl daemon-reload
systemctl enable "$CLEANUP_SERVICE"

install -d -m 0711 -o root -g root "$STATE_DIR"
printf '%s\n' "$EPHEMERAL_LABEL" > "$STATE_DIR/runner-name"
chown root:root "$STATE_DIR/runner-name"
chmod 0600 "$STATE_DIR/runner-name"
touch "$STATE_DIR/restart-shared-runner"
chown root:root "$STATE_DIR/restart-shared-runner"
chmod 0600 "$STATE_DIR/restart-shared-runner"
on_error() {
  local rc=$?
  trap - ERR HUP INT TERM
  systemctl start "$CLEANUP_SERVICE" || true
  exit "$rc"
}
on_signal() {
  local signal_number=$1
  trap - ERR HUP INT TERM
  systemctl start "$CLEANUP_SERVICE" || true
  exit "$((128 + signal_number))"
}
trap on_error ERR
trap 'on_signal 1' HUP
trap 'on_signal 2' INT
trap 'on_signal 15' TERM

systemctl stop "$SHARED_SERVICE"

mapfile -t packages < <(grep -Ev '^[[:space:]]*(#|$)' "$LOCK_FILE")
if [[ "${#packages[@]}" -eq 0 ]]; then
  echo "Package lock is empty." >&2
  exit 1
fi
for package_spec in "${packages[@]}"; do
  if [[ ! "$package_spec" =~ ^[a-z0-9][a-z0-9+.-]*(:[a-z0-9][a-z0-9-]*)?=[^[:space:]]+$ ]]; then
    echo "Invalid locked package specification: $package_spec" >&2
    exit 1
  fi
done

timeout --signal=TERM --kill-after=60s 600s \
  apt-get -o Acquire::Retries=3 update </dev/null
timeout --signal=TERM --kill-after=60s 1800s \
  env DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none \
  apt-get install -y --no-install-recommends "${packages[@]}" </dev/null

groupadd --system "$RUNNER_GROUP"
groupadd --system "$JOB_GROUP"
groupadd --system "$WORK_GROUP"
chown "root:$RUNNER_GROUP" "$ADMISSION_CONFIG"
chmod 0640 "$ADMISSION_CONFIG"
useradd \
  --system \
  --gid "$RUNNER_GROUP" \
  --groups "$WORK_GROUP" \
  --create-home \
  --home-dir "/home/$RUNNER_USER" \
  --shell /usr/sbin/nologin \
  --comment "One-job nginx GitHub Actions control account" \
  "$RUNNER_USER"
useradd \
  --system \
  --gid "$JOB_GROUP" \
  --groups "$WORK_GROUP" \
  --no-create-home \
  --home-dir "$INSTALL_DIR/_work/job-home" \
  --shell /usr/sbin/nologin \
  --comment "Credential-free nginx package execution account" \
  "$JOB_USER"
id -u "$JOB_USER" > "$STATE_DIR/job-uid"
chown root:root "$STATE_DIR/job-uid"
chmod 0600 "$STATE_DIR/job-uid"
touch "$STATE_DIR/job-account-created"
chown root:root "$STATE_DIR/job-account-created"
chmod 0600 "$STATE_DIR/job-account-created"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "/home/$RUNNER_USER"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "$INSTALL_DIR"

cc \
  -std=c11 -O2 -Wall -Wextra -Werror \
  -fPIE -pie -Wl,-z,relro,-z,now,-z,noexecstack \
  "$SCRIPT_DIR/agi-nginx-config-exec.c" \
  -o "$CONFIG_EXEC.new"
install -m 0700 -o root -g root "$CONFIG_EXEC.new" "$CONFIG_EXEC"
rm -f "$CONFIG_EXEC.new"

cc \
  -std=c11 -O2 -Wall -Wextra -Werror \
  -fPIE -pie -Wl,-z,relro,-z,now,-z,noexecstack \
  "$SCRIPT_DIR/agi-nginx-sandbox-exec.c" \
  -o "$JOB_SANDBOX.new"
install -m 0755 -o root -g root "$JOB_SANDBOX.new" "$JOB_SANDBOX"
rm -f "$JOB_SANDBOX.new"
setcap cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep "$JOB_SANDBOX"
if [[ "$(getcap "$JOB_SANDBOX")" != \
  "$JOB_SANDBOX cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep" ]]; then
  echo "The package sandbox launcher does not have the exact reviewed capabilities." >&2
  exit 1
fi

DOWNLOAD_DIR=$(mktemp -d -p /var/tmp agi-nginx-runner.XXXXXXXX)
chmod 0700 "$DOWNLOAD_DIR"
ARCHIVE="$DOWNLOAD_DIR/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"
curl --fail --silent --show-error --location "$RUNNER_URL" --output "$ARCHIVE"
printf '%s  %s\n' "$RUNNER_SHA256" "$ARCHIVE" | sha256sum --check --strict
tar --extract --gzip --file "$ARCHIVE" --directory "$INSTALL_DIR"
chown -R "$RUNNER_USER:$RUNNER_GROUP" "$INSTALL_DIR"
chmod -R u=rwX,go= "$INSTALL_DIR"
chmod 0711 "$INSTALL_DIR"
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "$INSTALL_DIR/_work"

"$CONFIG_EXEC" "$TOKEN_FILE" "$INSTALL_DIR" "$REPOSITORY_URL" "$EPHEMERAL_LABEL"
rm -f "$CONFIG_EXEC"

chmod 0600 \
  "$INSTALL_DIR/.runner" \
  "$INSTALL_DIR/.credentials" \
  "$INSTALL_DIR/.credentials_rsaparams"
chmod 0711 "$INSTALL_DIR"
chmod 0750 "$INSTALL_DIR/_work"
RUNNER_UID=$(id -u "$RUNNER_USER")
RUNNER_GID=$(id -g "$RUNNER_USER")
JOB_UID=$(id -u "$JOB_USER")
JOB_GID=$(id -g "$JOB_USER")
WORK_GID=$(getent group "$WORK_GROUP" | cut -d: -f3)

cat > "/etc/systemd/system/$SERVICE" <<EOF
[Unit]
Description=One-job GitHub Actions Runner - Arm AGI nginx pilot
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$RUNNER_USER
Group=$RUNNER_GROUP
SupplementaryGroups=$WORK_GROUP
WorkingDirectory=$INSTALL_DIR
Environment=HOME=/home/$RUNNER_USER
Environment=ACTIONS_RUNNER_HOOK_JOB_STARTED=$ADMISSION_HOOK
TemporaryFileSystem=$INSTALL_DIR/_work:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0755,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$INSTALL_DIR/_work/_temp:rw,nodev,nosuid,size=2G,nr_inodes=131072,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-temp:rw,nodev,nosuid,size=16G,nr_inodes=524288,mode=0770,uid=$JOB_UID,gid=$WORK_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-home:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=0700,uid=$JOB_UID,gid=$JOB_GID
TemporaryFileSystem=$INSTALL_DIR/_work/job-inputs:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0750,uid=$RUNNER_UID,gid=$WORK_GID
TemporaryFileSystem=$INSTALL_DIR/_work/trusted-results:rw,nodev,nosuid,size=64M,nr_inodes=4096,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777
TemporaryFileSystem=/var/tmp:rw,nodev,nosuid,size=1G,nr_inodes=65536,mode=1777
ExecStart=$INSTALL_DIR/run.sh
KillMode=control-group
KillSignal=SIGTERM
TimeoutStopSec=5min
Restart=no
RuntimeMaxSec=45min
UMask=0027
PrivateDevices=true
PrivateIPC=true
ProtectSystem=strict
ReadWritePaths=$INSTALL_DIR /home/$RUNNER_USER $STATE_DIR
ReadOnlyPaths=$ADMISSION_HOOK $ADMISSION_CONFIG $JOB_SANDBOX $COMMAND_GUARD
ProtectHome=tmpfs
BindPaths=/home/$RUNNER_USER
ProtectProc=invisible
RemoveIPC=true
ProtectHostname=true
RestrictNamespaces=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
ProtectControlGroups=true
ProtectKernelModules=true
ProtectKernelTunables=true
ProtectKernelLogs=true
ProtectClock=true
LockPersonality=true
RestrictSUIDSGID=true
RestrictRealtime=true
SystemCallArchitectures=native
CapabilityBoundingSet=CAP_KILL CAP_SETUID CAP_SETGID CAP_SYS_PTRACE
MemoryMax=64G
TasksMax=4096
LimitNOFILE=65536
CPUQuota=1600%
IOWeight=50
ExecStopPost=+/usr/bin/systemctl --no-block start $CLEANUP_SERVICE
EOF

systemd-analyze verify "/etc/systemd/system/$SERVICE"
systemctl daemon-reload
systemctl start "$SERVICE"
sleep 3

listener_count=$(pgrep -u "$RUNNER_USER" -f "^$INSTALL_DIR/bin/Runner.Listener run$" | wc -l)
if [[ "$listener_count" -ne 1 ]]; then
  echo "Unexpected ephemeral runner listener count: $listener_count" >&2
  systemctl --no-pager --full status "$SERVICE" || true
  exit 1
fi

systemctl --no-pager --full status "$SERVICE"
trap - ERR HUP INT TERM
echo "ephemeral_runner_status=ready"
echo "runner_name=$EPHEMERAL_LABEL"
echo "runner_label=$EPHEMERAL_LABEL"
