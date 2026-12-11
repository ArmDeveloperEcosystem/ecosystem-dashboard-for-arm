#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this credential-free sandbox fixture through sudo." >&2
  exit 1
fi

for required_command in \
  cc getcap setcap systemctl systemd-analyze useradd userdel groupadd groupdel; do
  command -v "$required_command" >/dev/null
done

RUNNER_USER=github-runner-nginx-control
RUNNER_GROUP=github-runner-nginx-control
JOB_USER=github-runner-nginx-job
JOB_GROUP=github-runner-nginx-job
WORK_GROUP=github-runner-nginx-work
INSTALL_DIR=/opt/actions-runner-nginx
WORK_ROOT=$INSTALL_DIR/_work
JOB_TEMP=$WORK_ROOT/job-temp
JOB_HOME=$WORK_ROOT/job-home
SANDBOX=/usr/local/libexec/agi-nginx-sandbox-exec
STATE_DIR=/var/lib/agi-nginx-ephemeral
FIXTURE_ID="${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$$"
SERVICE="agi-nginx-capability-$FIXTURE_ID.service"
UNIT="/etc/systemd/system/$SERVICE"
RESULT="/run/agi-nginx-capability-$FIXTURE_ID.result"
DRIVER="/run/agi-nginx-capability-$FIXTURE_ID.sh"
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

cleanup() {
  systemctl stop "$SERVICE" >/dev/null 2>&1 || true
  rm -f "$UNIT" "$RESULT" "$DRIVER" "$SANDBOX"
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl reset-failed "$SERVICE" >/dev/null 2>&1 || true
  userdel "$RUNNER_USER" >/dev/null 2>&1 || true
  userdel "$JOB_USER" >/dev/null 2>&1 || true
  groupdel "$RUNNER_GROUP" >/dev/null 2>&1 || true
  groupdel "$JOB_GROUP" >/dev/null 2>&1 || true
  groupdel "$WORK_GROUP" >/dev/null 2>&1 || true
  rm -rf --one-file-system \
    "$INSTALL_DIR" "/home/${RUNNER_USER:?}" "$STATE_DIR"
}
if [[ -e "$INSTALL_DIR" || -e "$SANDBOX" || -e "$STATE_DIR" \
  || -e "/home/$RUNNER_USER" ]] \
  || id "$RUNNER_USER" >/dev/null 2>&1 \
  || id "$JOB_USER" >/dev/null 2>&1 \
  || getent group "$RUNNER_GROUP" >/dev/null \
  || getent group "$JOB_GROUP" >/dev/null \
  || getent group "$WORK_GROUP" >/dev/null; then
  echo "The sandbox fixture requires a clean disposable host." >&2
  exit 1
fi

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

groupadd --system "$RUNNER_GROUP"
groupadd --system "$JOB_GROUP"
groupadd --system "$WORK_GROUP"
useradd \
  --system \
  --gid "$RUNNER_GROUP" \
  --groups "$WORK_GROUP" \
  --create-home \
  --home-dir "/home/$RUNNER_USER" \
  --shell /usr/sbin/nologin \
  "$RUNNER_USER"
useradd \
  --system \
  --gid "$JOB_GROUP" \
  --groups "$WORK_GROUP" \
  --no-create-home \
  --home-dir "$JOB_HOME" \
  --shell /usr/sbin/nologin \
  "$JOB_USER"

install -d -m 0755 -o root -g root /usr/local/libexec
install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_GROUP" \
  "/home/$RUNNER_USER"
install -d -m 0711 -o "$RUNNER_USER" -g "$RUNNER_GROUP" \
  "$INSTALL_DIR"
install -d -m 0755 -o "$RUNNER_USER" -g "$RUNNER_GROUP" "$WORK_ROOT"
install -d -m 0711 -o root -g root "$STATE_DIR"

cc \
  -std=c11 -O2 -Wall -Wextra -Werror \
  -fPIE -pie -Wl,-z,relro,-z,now,-z,noexecstack \
  "$SCRIPT_DIR/agi-nginx-sandbox-exec.c" \
  -o "$SANDBOX"
chown root:root "$SANDBOX"
chmod 0755 "$SANDBOX"
setcap cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep "$SANDBOX"
test "$(getcap "$SANDBOX")" = \
  "$SANDBOX cap_kill,cap_setgid,cap_setuid,cap_sys_ptrace=ep"

RUNNER_UID=$(id -u "$RUNNER_USER")
RUNNER_GID=$(id -g "$RUNNER_USER")
JOB_UID=$(id -u "$JOB_USER")
JOB_GID=$(id -g "$JOB_USER")
WORK_GID=$(getent group "$WORK_GROUP" | cut -d: -f3)

cat > "$DRIVER" <<EOF
#!/usr/bin/env bash
set -Eeuo pipefail
"$SANDBOX" /usr/bin/mkdir -p \
  "$JOB_TEMP/nginx-source" \
  "$JOB_TEMP/nginx-install"
"$SANDBOX" /usr/bin/stat -c 'build-root=%U:%G:%a' "$JOB_TEMP/nginx-source"
"$SANDBOX" /usr/bin/id
"$SANDBOX" /usr/bin/touch \
  "$JOB_TEMP/nginx-source/package-write" \
  "$JOB_TEMP/nginx-install/package-write"
"$SANDBOX" /usr/bin/install -m 0600 /dev/null \
  "$JOB_TEMP/nginx-source/private-marker"
if /usr/bin/cat "$JOB_TEMP/nginx-source/private-marker" >/dev/null 2>&1; then
  echo "The control account unexpectedly read a private package artifact." >&2
  exit 1
fi
echo control_private_marker=unreadable
"$SANDBOX" /usr/bin/id -un
EOF
chown root:root "$DRIVER"
chmod 0755 "$DRIVER"

cat > "$UNIT" <<EOF
[Unit]
Description=Credential-free AGI nginx capability fixture

[Service]
Type=oneshot
User=$RUNNER_USER
Group=$RUNNER_GROUP
SupplementaryGroups=$WORK_GROUP
WorkingDirectory=$JOB_TEMP
Environment=HOME=/home/$RUNNER_USER
TemporaryFileSystem=$WORK_ROOT:rw,nodev,nosuid,size=128M,nr_inodes=8192,mode=0755,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$WORK_ROOT/_temp:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=$JOB_TEMP:rw,nodev,nosuid,size=32M,nr_inodes=2048,mode=0770,uid=$JOB_UID,gid=$WORK_GID
TemporaryFileSystem=$JOB_HOME:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=0700,uid=$JOB_UID,gid=$JOB_GID
TemporaryFileSystem=$WORK_ROOT/job-inputs:rw,nodev,nosuid,size=8M,nr_inodes=512,mode=0750,uid=$RUNNER_UID,gid=$WORK_GID
TemporaryFileSystem=$WORK_ROOT/trusted-results:rw,nodev,nosuid,size=8M,nr_inodes=512,mode=0700,uid=$RUNNER_UID,gid=$RUNNER_GID
TemporaryFileSystem=/tmp:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=1777
TemporaryFileSystem=/var/tmp:rw,nodev,nosuid,size=16M,nr_inodes=1024,mode=1777
ExecStart=$DRIVER
StandardOutput=append:$RESULT
StandardError=append:$RESULT
UMask=0027
PrivateDevices=true
PrivateIPC=true
ProtectSystem=strict
ReadWritePaths=$INSTALL_DIR /home/$RUNNER_USER $STATE_DIR
ReadOnlyPaths=$SANDBOX $DRIVER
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
EOF

systemd-analyze verify "$UNIT"
systemctl daemon-reload
if ! systemctl start "$SERVICE"; then
  systemctl --no-pager --full status "$SERVICE" >&2 || true
  if [[ -r "$RESULT" ]]; then
    sed 's/^/sandbox-output: /' "$RESULT" >&2
  fi
  exit 1
fi

grep -Fx "build-root=$JOB_USER:$JOB_GROUP:770" "$RESULT"
grep -Eq "^uid=[0-9]+\\($JOB_USER\\).*groups=.*\\($WORK_GROUP\\)" "$RESULT"
grep -Fx 'control_private_marker=unreadable' "$RESULT"
test "$(tail -n 1 "$RESULT")" = "$JOB_USER"
echo "nginx_sandbox_capability_fixture=verified"
