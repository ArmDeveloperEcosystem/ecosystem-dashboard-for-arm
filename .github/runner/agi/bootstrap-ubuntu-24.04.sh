#!/usr/bin/env bash
set -Eeuo pipefail
umask 027

RUNNER_VERSION="${RUNNER_VERSION:-2.338.2}"
RUNNER_SHA256="${RUNNER_SHA256:-670adb2f268fe21dcbb58b3db0e0aa9d5b3bddfe2c651481336e561ff86de945}"
RUNNER_USER="${RUNNER_USER:-github-runner}"
ADMIN_GROUP="${ADMIN_GROUP:-agi-runner-admins}"
INSTALL_DIR="${INSTALL_DIR:-/opt/actions-runner}"
SERVICE="${SERVICE:-github-actions-runner-agi.service}"
ADMIN_USERS="${ADMIN_USERS:-ranman01,parver01}"
ARCHIVE="/var/tmp/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"
URL="https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"

if [ "$EUID" -ne 0 ]; then
  echo "Run as root." >&2
  exit 1
fi

source /etc/os-release
if [ "$ID" != "ubuntu" ] || [ "$VERSION_ID" != "24.04" ]; then
  echo "Expected Ubuntu 24.04; found ${PRETTY_NAME:-unknown}." >&2
  exit 1
fi

if [ "$(dpkg --print-architecture)" != "arm64" ]; then
  echo "Expected arm64 architecture." >&2
  exit 1
fi

if [ -e "$INSTALL_DIR/.runner" ]; then
  echo "A runner is already registered at $INSTALL_DIR." >&2
  exit 1
fi

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  ca-certificates curl git jq tar gzip

getent group "$ADMIN_GROUP" >/dev/null || groupadd --system "$ADMIN_GROUP"
getent group "$RUNNER_USER" >/dev/null || groupadd --system "$RUNNER_USER"

if ! id "$RUNNER_USER" >/dev/null 2>&1; then
  useradd \
    --system \
    --gid "$RUNNER_USER" \
    --create-home \
    --home-dir "/home/$RUNNER_USER" \
    --shell /usr/sbin/nologin \
    --comment "GitHub Actions runner service" \
    "$RUNNER_USER"
fi

usermod -g "$RUNNER_USER" "$RUNNER_USER"
usermod -aG "$ADMIN_GROUP" "$RUNNER_USER"
if getent group kvm >/dev/null; then
  usermod -aG kvm "$RUNNER_USER"
fi

IFS=',' read -r -a admin_users <<< "$ADMIN_USERS"
for admin_user in "${admin_users[@]}"; do
  if id "$admin_user" >/dev/null 2>&1; then
    usermod -aG "$ADMIN_GROUP" "$admin_user"
  else
    echo "Skipping unavailable admin account: $admin_user" >&2
  fi
done

install -d -m 0750 -o "$RUNNER_USER" -g "$RUNNER_USER" "/home/$RUNNER_USER"
install -d -m 2750 -o "$RUNNER_USER" -g "$ADMIN_GROUP" "$INSTALL_DIR"

curl --fail --silent --show-error --location "$URL" --output "$ARCHIVE"
printf '%s  %s\n' "$RUNNER_SHA256" "$ARCHIVE" | sha256sum --check --strict

tar --extract --gzip --file "$ARCHIVE" --directory "$INSTALL_DIR"
chown -R "$RUNNER_USER:$ADMIN_GROUP" "$INSTALL_DIR"
chmod 2750 "$INSTALL_DIR"

"$INSTALL_DIR/bin/installdependencies.sh"

cat > "/etc/systemd/system/$SERVICE" <<EOF
[Unit]
Description=GitHub Actions Runner - Arm AGI CRB
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$RUNNER_USER
Group=$RUNNER_USER
WorkingDirectory=$INSTALL_DIR
Environment=HOME=/home/$RUNNER_USER
ExecStart=$INSTALL_DIR/run.sh
KillMode=control-group
KillSignal=SIGTERM
TimeoutStopSec=5min
Restart=always
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

cat > "/etc/sudoers.d/$ADMIN_GROUP" <<EOF
Cmnd_Alias AGI_RUNNER_SERVICE = /usr/bin/systemctl status $SERVICE, /usr/bin/systemctl start $SERVICE, /usr/bin/systemctl stop $SERVICE, /usr/bin/systemctl restart $SERVICE, /usr/bin/journalctl -u $SERVICE
%$ADMIN_GROUP ALL=(root) NOPASSWD: AGI_RUNNER_SERVICE
EOF
chmod 0440 "/etc/sudoers.d/$ADMIN_GROUP"
visudo -cf "/etc/sudoers.d/$ADMIN_GROUP"

systemctl daemon-reload
systemctl disable "$SERVICE" >/dev/null 2>&1 || true
rm -f "$ARCHIVE"

echo "bootstrap_status=ready_for_registration"
echo "os=$PRETTY_NAME"
echo "service=$SERVICE"
echo "runner_user=$RUNNER_USER"
echo "admin_group=$ADMIN_GROUP"
echo "install_dir=$INSTALL_DIR"
