#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

RUNNER_USER="${RUNNER_USER:-github-runner}"
ADMIN_GROUP="${ADMIN_GROUP:-agi-runner-admins}"
INSTALL_DIR="${INSTALL_DIR:-/opt/actions-runner}"
SERVICE="${SERVICE:-github-actions-runner-agi.service}"
REPOSITORY_URL="${REPOSITORY_URL:-https://github.com/ArmDeveloperEcosystem/ecosystem-dashboard-for-arm}"
RUNNER_NAME="${RUNNER_NAME:-agi-cpu-shared}"
RUNNER_LABELS="${RUNNER_LABELS:-arm-agi-crb,ubuntu-24.04,neoverse-v3ae,agi-cpu-shared}"
TOKEN_FILE="${1:-}"

if [ "$EUID" -ne 0 ]; then
  echo "Run as root." >&2
  exit 1
fi

if [ -z "$TOKEN_FILE" ] || [ ! -s "$TOKEN_FILE" ]; then
  echo "Usage: $0 /path/to/short-lived-registration-token" >&2
  exit 1
fi

if [ -e "$INSTALL_DIR/.runner" ]; then
  echo "A runner is already registered at $INSTALL_DIR." >&2
  exit 1
fi

token="$(tr -d '\r\n' < "$TOKEN_FILE")"
cleanup() {
  unset token
  if [ -e "$TOKEN_FILE" ]; then
    shred --remove "$TOKEN_FILE" 2>/dev/null || rm -f "$TOKEN_FILE"
  fi
}
trap cleanup EXIT

runuser -u "$RUNNER_USER" -- bash -c '
  set -euo pipefail
  install_dir="$1"
  shift
  cd "$install_dir"
  exec ./config.sh "$@"
' bash "$INSTALL_DIR" \
  --unattended \
  --url "$REPOSITORY_URL" \
  --token "$token" \
  --name "$RUNNER_NAME" \
  --labels "$RUNNER_LABELS" \
  --work _work

chown "$RUNNER_USER:$ADMIN_GROUP" \
  "$INSTALL_DIR/.runner" \
  "$INSTALL_DIR/.credentials" \
  "$INSTALL_DIR/.credentials_rsaparams"
chmod 0640 "$INSTALL_DIR/.runner"
chmod 0600 "$INSTALL_DIR/.credentials" "$INSTALL_DIR/.credentials_rsaparams"

systemctl enable --now "$SERVICE"
sleep 3

listener_count="$( (pgrep -u "$RUNNER_USER" -f "^$INSTALL_DIR/bin/Runner.Listener run$" || true) | wc -l)"
if [ "$listener_count" -ne 1 ]; then
  echo "Unexpected runner listener count: $listener_count" >&2
  systemctl --no-pager --full status "$SERVICE" || true
  exit 1
fi

systemctl --no-pager --full status "$SERVICE"
echo "runner_listener_count=$listener_count"
echo "registration_status=complete"
